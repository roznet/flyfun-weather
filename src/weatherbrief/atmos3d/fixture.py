"""Static 3D fixture for talks and demos: one run, a few hours, a flight's route.

    python -m weatherbrief.atmos3d export-fixture --model icon --init 2026-12-19T00Z \\
        --hours 9,12,15 [--archive RUN.tar.gz] [--flight ID --pack TS] [--airports] --out DIR

The 3D view reads it with no server (``atmos3d-embed.html?fixture=<url of DIR>``):

    DIR/fixture.json             what is in it (model, init, hours, route, airports)
    DIR/<model>/manifest.json    the API's manifest answer, this run and these hours only
    DIR/<model>/fHHH.a3d         the step files, byte for byte
    DIR/route-3d.json            the flight's /route-3d answer (optional)
    DIR/airports/<HHH>.json      the forecast map's answer at each step's valid time
                                 (optional, best effort: the snapshot rows may be gone)

A run is read from the served directory (prod keeps 48 h, or more with
``WB_ATMOS3D_KEEP_GB``) or from a NAS archive tar (``<init>/`` inside).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tarfile
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from weatherbrief.atmos3d.build import (
    MANIFEST_NAME,
    init_to_iso_z,
    parse_iso_z,
    run_dir,
    step_name,
)

logger = logging.getLogger(__name__)

FIXTURE_NAME = "fixture.json"
FIXTURE_FORMAT = 1


@dataclass
class FixtureResult:
    out: Path
    hours: list[int]
    bytes: int = 0
    route: bool = False
    airports: list[int] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _source_dir(model: str, init: datetime, archive: Path | None, tmp: Path, output_dir) -> Path:
    if archive is None:
        d = run_dir(init, output_dir, model=model)
        if not (d / MANIFEST_NAME).is_file():
            raise FileNotFoundError(f"no complete 3D run {model} {init_to_iso_z(init)} in {d.parent}")
        return d
    name = init_to_iso_z(init)
    with tarfile.open(archive) as tar:
        members = [m for m in tar.getmembers()
                   if m.isfile() and Path(m.name).parts[:1] == (name,) and len(Path(m.name).parts) == 2]
        if not any(Path(m.name).name == MANIFEST_NAME for m in members):
            raise FileNotFoundError(f"{archive} has no {name}/{MANIFEST_NAME}")
        for m in members:
            tar.extract(m, tmp, filter="data")
    return tmp / name


def export_fixture(
    *,
    model: str,
    init: datetime,
    hours: list[int],
    out: Path,
    archive: Path | None = None,
    route_payload: dict | None = None,
    airports: bool = False,
    title: str | None = None,
    output_dir=None,
) -> FixtureResult:
    """Write the fixture to ``out`` (replaced if it exists).

    The fixture is built in a sibling staging directory and swapped in only
    once complete, so a failed export leaves the previous fixture intact. An
    existing ``out`` that is not empty and has no ``fixture.json`` is refused:
    a mistyped ``--out`` must not wipe an unrelated directory.
    """
    out = Path(out).expanduser().resolve()
    if out.exists() and (not out.is_dir() or (any(out.iterdir()) and not (out / FIXTURE_NAME).is_file())):
        raise ValueError(f"{out} exists and is not a fixture (no {FIXTURE_NAME}); "
                         "pick an empty or new directory")
    stage = out.with_name(f".{out.name}.export-{os.getpid()}")
    if stage.exists():
        shutil.rmtree(stage)
    try:
        res = _build_fixture(model=model, init=init, hours=hours, out=out, stage=stage,
                             archive=archive, route_payload=route_payload, airports=airports,
                             title=title, output_dir=output_dir)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    if out.exists():
        shutil.rmtree(out)
    stage.rename(out)
    return res


def _build_fixture(*, model, init, hours, out, stage, archive, route_payload, airports,
                   title, output_dir) -> FixtureResult:
    with tempfile.TemporaryDirectory() as td:
        src = _source_dir(model, init, Path(archive) if archive else None, Path(td), output_dir)
        manifest = json.loads((src / MANIFEST_NAME).read_text())
        by_hour = {int(s["hour"]): s for s in manifest.get("steps", [])}
        missing = [h for h in hours if h not in by_hour]
        if missing:
            raise ValueError(f"run {manifest.get('init')} has no step at +{missing} h "
                             f"(it has {sorted(by_hour)})")
        mdir = stage / model
        mdir.mkdir(parents=True)
        res = FixtureResult(out=out, hours=sorted(hours))
        for h in res.hours:
            name = step_name(h)
            shutil.copyfile(src / name, mdir / name)
            res.bytes += (mdir / name).stat().st_size
        run = {**manifest, "steps": [by_hour[h] for h in res.hours]}
        (mdir / MANIFEST_NAME).write_text(json.dumps({"model": model, "runs": [run]}, indent=1))

    if route_payload is not None:
        (stage / "route-3d.json").write_text(json.dumps(route_payload))
        res.route = bool(route_payload.get("samples"))
        if not res.route:
            res.notes.append(f"route has no samples: {route_payload.get('note')}")
    if airports:
        res.airports, notes = _export_airports(stage, run)
        res.notes += notes
    meta = {
        "format": FIXTURE_FORMAT, "title": title, "model": model, "init": run["init"],
        "hours": res.hours, "valid": {str(s["hour"]): s["valid"] for s in run["steps"]},
        "route": res.route, "airports": res.airports, "exported_at": init_to_iso_z(datetime.now(init.tzinfo)),
    }
    (stage / FIXTURE_NAME).write_text(json.dumps(meta, indent=1))
    return res


def _export_airports(out: Path, run: dict) -> tuple[list[int], list[str]]:
    """The forecast map's answer at each step's valid time, from the DB."""
    import os

    from weatherbrief.tasks.map_queries import get_forecast_map_data

    done, notes = [], []
    adir = out / "airports"
    adir.mkdir(exist_ok=True)
    airports_db = os.environ.get("AIRPORTS_DB", "")
    with _db_session() as db:
        for s in run["steps"]:
            valid = parse_iso_z(s["valid"])
            try:
                data = get_forecast_map_data(db, valid, airports_db)
            except Exception as e:  # noqa: BLE001 — best effort, the scene works without dots
                notes.append(f"airports +{s['hour']} h: {e}")
                continue
            rows = data.get("airports") if isinstance(data, dict) else None
            if not rows:
                notes.append(f"airports +{s['hour']} h: no forecast rows at {s['valid']}")
                continue
            (adir / f"{int(s['hour']):03d}.json").write_text(json.dumps(data, default=str))
            done.append(int(s["hour"]))
    return done, notes


@contextmanager
def _db_session():
    from weatherbrief.db import SessionLocal, init_shared_db

    init_shared_db()
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def route_payload_for_pack(flight_id: str, pack_ts: str) -> dict:
    """``/route-3d`` for a flight's pack, read from disk (no viewer check:
    this is an operator export)."""
    from weatherbrief.api.packs import build_route_3d
    from weatherbrief.storage.flights import _resolve_artifact_path, load_pack_meta

    with _db_session() as db:
        try:
            meta = load_pack_meta(db, flight_id, pack_ts)
        except KeyError:
            meta = None
    if meta is None or not meta.artifact_path:
        raise FileNotFoundError(f"no pack {flight_id}/{pack_ts}")
    ra = Path(_resolve_artifact_path(meta.artifact_path)) / "route_analyses.json"
    if not ra.is_file():
        raise FileNotFoundError(f"{ra} missing (pack stripped? pin the flight)")
    return build_route_3d(json.loads(ra.read_text()))
