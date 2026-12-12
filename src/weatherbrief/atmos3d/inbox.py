"""Ingest 3D atmosphere runs built off-box (the Hewson inbox pattern).

The compute node mirrors its ``<DATA_DIR>/atmos3d/`` tree (``rsync --delete``)
into an inbox the serving box mounts read-only (``ATMOS3D_INBOX_DIR``). A run
is copied into the serving box's own ``<DATA_DIR>/atmos3d`` only when it is
complete and every file validates:

* only regular files and directories are read, never a symlink (security
  audit 12-M14 found the cells inbox following them);
* every file is size-capped **before** it is read (12-M13: the Hewson inbox
  loads NPZ members before any size check). ``.a3d`` files are not
  compressed, so the size on disk is the size in memory;
* the manifest must name this init and list every step; every listed step must
  exist, parse (``decode_header``), and carry the same init and step;
* the run is assembled in a dot-prefixed temp directory and renamed into place
  in one ``os.replace``, so readers never see half a run.

A run whose manifest is not there yet is left for the next pass; a run that
fails validation is reported in ``rejected`` (the caller keeps a skip set).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import stat
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from weatherbrief.atmos3d import frame
from weatherbrief.atmos3d.build import (
    MANIFEST_NAME,
    init_to_iso_z,
    parse_iso_z,
    purge_old_runs,
    resolve_output_dir,
    step_name,
)
from weatherbrief.atmos3d.encode import A3DFormatError, decode_header

logger = logging.getLogger(__name__)

INBOX_ENV = "ATMOS3D_INBOX_DIR"
DEFAULT_INBOX = "/app/atmos3d_inbox"
MAX_STEP_BYTES = 4 * 1024 * 1024
MAX_MANIFEST_BYTES = 256 * 1024
# A run is 40 steps (0–117 h every 3 h); the bounds leave room for a longer
# run without letting a manifest make validate_run read thousands of files.
MAX_MANIFEST_STEPS = 128
MAX_STEP_HOUR = 384  # the /api/atmos3d/step bound
_INIT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class RunValidationError(ValueError):
    """An inbox run is unreadable or inconsistent."""


class RunIncomplete(RunValidationError):
    """A step the manifest lists is not in the inbox yet: try again next pass."""


@dataclass
class IngestResult:
    ingested: list[str] = field(default_factory=list)
    rejected: list[Path] = field(default_factory=list)
    # What a caller keeps in its skip set: (run dir, manifest mtime), so a run
    # the node rebuilds (new manifest) is looked at again.
    rejected_keys: list[tuple[Path, int]] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)
    purged: int = 0


def inbox_dir() -> Path | None:
    """The mounted inbox, or None when it is not there."""
    raw = os.environ.get(INBOX_ENV, DEFAULT_INBOX).strip()
    if not raw:
        return None
    p = Path(raw)
    return p if p.is_dir() and not p.is_symlink() else None


def _read_capped(path: Path, cap: int) -> bytes:
    """Read a regular, non-symlink file of at most ``cap`` bytes."""
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise RunValidationError(f"{path.name}: {exc}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise RunValidationError(f"{path.name}: not a regular file")
    if st.st_size > cap:
        raise RunValidationError(f"{path.name}: {st.st_size} bytes > cap {cap}")
    with open(path, "rb") as fh:
        data = fh.read(cap + 1)
    if len(data) > cap:
        raise RunValidationError(f"{path.name}: grew past the cap while reading")
    return data


def _manifest_steps(manifest: dict, init: str) -> list[tuple[int, str, int | None]]:
    """``[(hour, file name, bytes or None)]``; any malformed entry is a
    :class:`RunValidationError`, never a bare ``ValueError``/``AttributeError``
    that would abort the whole ingest pass."""
    steps = manifest.get("steps")
    if not isinstance(steps, list) or not steps:
        raise RunValidationError(f"{init}: manifest lists no steps")
    if len(steps) > MAX_MANIFEST_STEPS:
        raise RunValidationError(f"{init}: manifest lists {len(steps)} steps > {MAX_MANIFEST_STEPS}")

    def _int(value) -> int:
        # JSON ints only: no bool (an int subclass), float or numeric string.
        if type(value) is not int:
            raise TypeError(f"{value!r} is not an integer")
        return value

    out = []
    seen: set[int] = set()
    for entry in steps:
        try:
            if not isinstance(entry, dict):
                raise TypeError("not an object")
            hour = _int(entry["hour"])
            size = entry.get("bytes")
            size = None if size is None else _int(size)
        except (KeyError, TypeError, ValueError) as exc:
            raise RunValidationError(f"{init}: bad step entry {entry!r}") from exc
        if not 0 <= hour <= MAX_STEP_HOUR or hour in seen:
            raise RunValidationError(f"{init}: step hour {hour} out of range or repeated")
        seen.add(hour)
        name = step_name(hour)
        if entry.get("file") != name:
            raise RunValidationError(f"{init}: step {hour} names {entry.get('file')!r}")
        out.append((hour, name, size))
    return out


def validate_run(
    src: Path, init: str, sink: Path | None = None, model: str = frame.MODEL,
) -> tuple[dict, dict[str, int]]:
    """``(manifest, {file name: size})`` of a complete, consistent run.

    Each file is read once, checked, and (with ``sink``) written there at once,
    so at most one step is held in memory and what is copied is exactly what
    was checked.
    """
    manifest_bytes = _read_capped(src / MANIFEST_NAME, MAX_MANIFEST_BYTES)
    try:
        manifest = json.loads(manifest_bytes)
    except ValueError as exc:
        raise RunValidationError(f"{init}: manifest is not JSON") from exc
    if not isinstance(manifest, dict):
        raise RunValidationError(f"{init}: manifest is not an object")
    if manifest.get("init") != init or manifest.get("model") != model:
        raise RunValidationError(f"{init}: manifest names {manifest.get('model')} {manifest.get('init')}")
    files: dict[str, int] = {}
    for hour, name, expected_bytes in _manifest_steps(manifest, init):
        if not os.path.lexists(src / name):
            raise RunIncomplete(f"{init}: {name} not there yet")
        data = _read_capped(src / name, MAX_STEP_BYTES)
        try:
            header, _ = decode_header(data)
        except A3DFormatError as exc:
            raise RunValidationError(f"{init}/{name}: {exc}") from exc
        if header.get("init") != init or header.get("step") != hour or header.get("model") != model:
            raise RunValidationError(f"{init}/{name}: header is {header.get('init')} +{header.get('step')}")
        if expected_bytes is not None and expected_bytes != len(data):
            raise RunValidationError(f"{init}/{name}: {len(data)} bytes, manifest says {expected_bytes}")
        files[name] = len(data)
        if sink is not None:
            (sink / name).write_bytes(data)
    files[MANIFEST_NAME] = len(manifest_bytes)
    if sink is not None:
        (sink / MANIFEST_NAME).write_bytes(manifest_bytes)
    return manifest, files


def ingest_inbox(
    inbox: Path | str,
    output_dir: Path | str | None = None,
    *,
    skip: set[tuple[Path, int]] | None = None,
    retention_hours: int = frame.RETENTION_HOURS,
    now: datetime | None = None,
) -> IngestResult:
    """Copy every complete, valid inbox run the serving box does not have yet.

    Each model of ``frame.MODELS`` has its own subtree (``<inbox>/<model>/``);
    a run must name the model of the directory it sits in.
    """
    inbox = Path(inbox)
    skip = skip or set()
    now = now or datetime.now(timezone.utc)
    result = IngestResult()
    for model in frame.MODELS:
        _ingest_model(inbox, model, output_dir, skip, retention_hours, now, result)
        result.purged += purge_old_runs(output_dir, retention_hours, now=now, model=model)
    return result


def _ingest_model(
    inbox: Path, model: str, output_dir, skip, retention_hours: int, now: datetime,
    result: "IngestResult",
) -> None:
    cutoff = now - timedelta(hours=retention_hours)
    src_model = inbox / model
    dest_model = resolve_output_dir(output_dir) / model
    if src_model.is_symlink() or not src_model.is_dir():
        return
    for src in sorted(src_model.iterdir()):
        name = src.name
        if not _INIT_RE.match(name):
            continue
        if src.is_symlink() or not src.is_dir():
            continue
        if parse_iso_z(name) < cutoff:
            continue
        dest = dest_model / name
        if (dest / MANIFEST_NAME).exists():
            continue
        try:
            key = (src, os.lstat(src / MANIFEST_NAME).st_mtime_ns)
        except OSError:
            result.waiting.append(name)
            continue
        if key in skip:
            continue
        dest_model.mkdir(parents=True, exist_ok=True)
        tmp = dest_model / f".{name}.ingest-tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        try:
            _manifest, files = validate_run(src, name, sink=tmp, model=model)
        except RunIncomplete:
            shutil.rmtree(tmp, ignore_errors=True)
            result.waiting.append(name)
            continue
        except Exception:
            # RunValidationError, or anything unforeseen in a node-written
            # file: reject this run and go on with the others, never abort
            # the pass (one bad run would otherwise block every later one).
            shutil.rmtree(tmp, ignore_errors=True)
            logger.warning("atmos3d inbox: rejected %s %s", model, name, exc_info=True)
            result.rejected.append(src)
            result.rejected_keys.append(key)
            continue
        if dest.exists():
            shutil.rmtree(dest)
        os.replace(tmp, dest)
        result.ingested.append(name if model == frame.MODEL else f"{model}/{name}")
        logger.info(
            "atmos3d inbox: ingested %s %s (%d files, %.1f MB)",
            model, name, len(files), sum(files.values()) / 1e6,
        )


__all__ = [
    "DEFAULT_INBOX",
    "INBOX_ENV",
    "IngestResult",
    "MAX_STEP_BYTES",
    "RunIncomplete",
    "RunValidationError",
    "ingest_inbox",
    "inbox_dir",
    "init_to_iso_z",
    "validate_run",
]
