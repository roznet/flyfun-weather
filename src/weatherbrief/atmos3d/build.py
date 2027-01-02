"""Build the 3D atmosphere snapshot of one ECMWF run.

Runs on the compute node right after the Hewson precompute of the same init
(it reads that NPZ for the fronts and the same a1/a2 files)::

    python -m weatherbrief.atmos3d build            # newest complete run
    python -m weatherbrief.atmos3d build --init 2026-12-12T00Z

Output: ``<DATA_DIR>/atmos3d/ecmwf/<init>/fHHH.a3d`` for the 40 steps 0–117 h
and ``manifest.json``, written last, so a run directory with a manifest is
complete. Every file lands under a dot-prefixed temp name and is
``os.replace``-d into place. Runs older than 48 h (by init) are purged.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from weatherbrief.atmos3d import frame
from weatherbrief.atmos3d.centres import find_centres
from weatherbrief.atmos3d.clouds import (
    CLOUD_MIN_PCT,
    cloud_pct_for_scene,
    SFIP_RULE,
    SHADE_RULE,
    cloud_phase,
    column_shade,
    icing_proxy,
    icing_severity,
    phase_byte,
    phase_on_cover,
)
from weatherbrief.atmos3d.convection import COLUMN_MIN_TOP_FT, find_towers
from weatherbrief.atmos3d.encode import FORMAT_VERSION, Quant, decode_header, encode_step
from weatherbrief.atmos3d.fields import read_accumulations, read_step_fields
from weatherbrief.atmos3d.fronts import DEFAULT_GATE, fronts_payload, step_front_lines
from weatherbrief.atmos3d.heights import agl_to_msl, model_orography_m
from weatherbrief.atmos3d.rates import previous_step, rate_mm_h
from weatherbrief.atmos3d.wide_msl import SOURCE_ECPDS, wide_msl

if TYPE_CHECKING:
    from weatherbrief.atmos3d.icon import IconStepJob

logger = logging.getLogger(__name__)

MANIFEST_NAME = "manifest.json"
DEFAULT_WORKERS = 4

# Quantisation of every array (designs/atmos3d.md, "Format").
Q_MSL = Quant("int16", 0.1)          # hPa
Q_HEIGHT = Quant("uint8", 25.0, relative=True)  # m, above the array's minimum
Q_CLOUD = Quant("uint8", 1.0)        # %
Q_CODE = Quant("uint8", 1.0)         # phase byte, ptype
Q_WIND = Quant("int8", 0.5)          # m/s, clamps at ±63.5
Q_RATE = Quant("uint8", 0.1)         # mm/h, clamps at 25.4
Q_OMEGA = Quant("int8", 0.05)        # Pa/s
Q_SHADE = Quant("uint8", 0.004)      # 0 lit – 1 darkest (codes 0–250)



# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def resolve_output_dir(output_dir: Path | str | None = None) -> Path:
    if output_dir is not None:
        return Path(output_dir)
    from weatherbrief.paths import data_dir

    return data_dir() / "atmos3d"


def init_to_iso_z(init: datetime) -> str:
    return init.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_z(text: str) -> datetime:
    dt = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    return dt.replace(tzinfo=timezone.utc)


def step_name(hour: int) -> str:
    return f"f{hour:03d}.a3d"


def run_dir(init: datetime, output_dir: Path | str | None = None, model: str = frame.MODEL) -> Path:
    return resolve_output_dir(output_dir) / model / init_to_iso_z(init)


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Run discovery
# ---------------------------------------------------------------------------


@dataclass
class RunFiles:
    init: datetime
    a1: dict[int, Path] = field(default_factory=dict)
    a2: dict[int, Path] = field(default_factory=dict)

    def missing(self, hours) -> list[int]:
        return [h for h in hours if h not in self.a1 or h not in self.a2]


def discover_runs(data_dir: Path | None = None) -> dict[datetime, RunFiles]:
    """Ready ECMWF runs on disk (``ECMWF_GRIB_DIR``), as the Hewson resolver sees them."""
    from weatherbrief.fetch.grib.ecmwf_fetch import (
        ecmwf_grib_dir,
        filter_ready_runs,
        scan_ecmwf_files,
    )

    data_dir = data_dir or ecmwf_grib_dir()
    files = filter_ready_runs(scan_ecmwf_files(data_dir), data_dir)
    runs: dict[datetime, RunFiles] = {}
    for f in files:
        run = runs.setdefault(f.base_time, RunFiles(f.base_time))
        if f.is_surface:
            run.a1[f.step_hours] = f.path
        elif f.is_pressure_level:
            run.a2[f.step_hours] = f.path
    return runs


def pick_run(
    runs: dict[datetime, RunFiles], init: datetime | None = None,
    hours=frame.STEP_HOURS,
) -> RunFiles | None:
    """The newest run holding every step in a1 and a2 (or exactly ``init``)."""
    candidates = sorted(runs, reverse=True)
    if init is not None:
        candidates = [i for i in candidates if i == init]
    for i in candidates:
        miss = runs[i].missing(hours)
        if not miss:
            return runs[i]
        logger.info("atmos3d: run %s lacks steps %s", init_to_iso_z(i), miss[:5])
    return None


# ---------------------------------------------------------------------------
# One step
# ---------------------------------------------------------------------------


@dataclass
class StepJob:
    init: datetime
    hour: int
    a1: Path
    a2: Path
    prev_a1: Path | None
    prev_hour: int | None
    fronts: dict  # {level: [FrontPolyline]}
    fronts_status: str
    hewson_name: str | None
    use_open_data: bool = True


@dataclass
class Scene:
    """One step's fields on the lattices, ready to encode; model-agnostic.

    Heights are m MSL on the model's own ground, rates mm/h, pressures hPa.
    ``phase[L]`` is the stored byte (``clouds.phase_byte``), present only for
    the levels the model gives a phase for. ``rules``/``provenance`` add to
    the header (ECMWF's stay exactly what P1 wrote).
    """

    msl_hpa: np.ndarray
    wide_msl_hpa: np.ndarray
    wide_source: str
    ground: np.ndarray
    deg0l: np.ndarray
    degm10l: np.ndarray
    hcct: np.ndarray
    cbh: np.ndarray
    tp_rate: np.ndarray
    cp_rate: np.ndarray
    rate_gap: int | None
    ptype: np.ndarray
    #: Per level: every drawn level, the extra cloud levels (#1162) too; an
    #: extra level is encoded only when it is also in ``cc_pct``.
    gh: dict[int, np.ndarray]
    #: The drawn levels always; an extra cloud level only when the model has
    #: its cover (a missing one is not written).
    cc_pct: dict[int, np.ndarray]
    phase: dict[int, np.ndarray]
    wind: dict[tuple[str, int], np.ndarray]
    w700: np.ndarray | None
    provenance: dict
    rules: dict = field(default_factory=dict)
    #: Tower shading inputs (``find_towers``); None when the model has none.
    mucape: np.ndarray | None = None
    lightning: np.ndarray | None = None
    #: SFIP-paper severity 0–3 per level (``clouds.icing_severity``); empty
    #: when the model has no cloud water (ICON).
    icing: dict[int, np.ndarray] = field(default_factory=dict)
    #: Cloud shade 0–1 per drawn level (``clouds.cloud_shade``); empty when
    #: the step has no condensate.
    shade: dict[int, np.ndarray] = field(default_factory=dict)


def ecmwf_scene(job: StepJob) -> Scene:
    """Read and derive one ECMWF step (a1/a2 + open-data wide msl)."""
    f = read_step_fields(job.a1, job.a2)
    s = f.surface
    ground = model_orography_m(f)
    nan = np.full(ground.shape, np.nan)
    cp_rate, tp_rate, gap = nan, nan, None
    if job.prev_a1 is not None and job.prev_hour is not None:
        prev = read_accumulations(job.prev_a1)
        gap = job.hour - job.prev_hour
        if "cp" in s and "cp" in prev:
            cp_rate = rate_mm_h(s["cp"], prev["cp"], gap)
        if "tp" in s and "tp" in prev:
            tp_rate = rate_mm_h(s["tp"], prev["tp"], gap)

    # ECMWF lightning: the larger of the instantaneous and last-hour densities.
    lights = [s[k] for k in ("litoti", "litota1") if k in s]
    lightning = np.fmax.reduce(lights) if lights else None
    wide = wide_msl(job.init, job.hour, job.a1, use_open_data=job.use_open_data)
    cc_pct: dict[int, np.ndarray] = {}
    phase: dict[int, np.ndarray] = {}
    for L in frame.CLOUD_LEVELS:
        cc = f.level(L, "cc")
        if cc is None and L not in frame.LEVELS:
            continue    # an extra cloud level (#1162) the files lack: not written
        cc_pct[L] = cloud_pct_for_scene(cc) if cc is not None else nan
        clwc, ciwc = f.level(L, "clwc"), f.level(L, "ciwc")
        if clwc is not None or ciwc is not None:
            ph = cloud_phase(clwc, ciwc)
            ice = icing_proxy(ph, f.levels[L]["t"], np.nan_to_num(cc_pct[L], nan=0.0))
            phase[L] = phase_on_cover(phase_byte(ph, ice), cc_pct[L])
    # Deliberately not tied to the phase gate above: a level with clwc but no
    # ciwc scores with no glaciation factor, as the scalar SFIP does for None.
    icing = {
        L: icing_severity(
            lv["t"], lv.get("r"), lv.get("clwc"), lv.get("ciwc"), lv.get("w"),
            lv["gh"], cc_pct[L],
        )
        for L in frame.ICING_LEVELS + frame.ICING_EXTRA_LEVELS
        if L in cc_pct and "clwc" in (lv := f.levels[L])
    }
    wind = {
        (comp, L): arr
        for L in frame.WIND_LEVELS for comp in ("u", "v")
        if (arr := f.level(L, comp)) is not None
    }
    shade = column_shade(f, cc_pct, ground.shape)
    rules: dict = {}
    if icing:
        rules["icing"] = SFIP_RULE
    if shade:
        rules["shade"] = SHADE_RULE
    return Scene(
        msl_hpa=s["msl"] / 100.0,
        wide_msl_hpa=wide.msl_pa / 100.0,
        wide_source=wide.source,
        ground=ground,
        deg0l=agl_to_msl("deg0l", s.get("deg0l"), ground),
        degm10l=agl_to_msl("degm10l", s.get("degm10l"), ground),
        hcct=agl_to_msl("hcct", s.get("hcct"), ground),
        cbh=agl_to_msl("cbh", s.get("cbh"), ground),
        tp_rate=tp_rate,
        cp_rate=cp_rate,
        rate_gap=gap,
        ptype=s.get("ptype", nan),
        gh={L: f.levels[L]["gh"] for L in frame.CLOUD_LEVELS},
        cc_pct=cc_pct,
        phase=phase,
        wind=wind,
        w700=f.level(700, "w"),
        provenance={
            "a1": job.a1.name,
            "a2": job.a2.name,
            "prev_a1": job.prev_a1.name if job.prev_a1 else None,
        },
        mucape=s.get("mucape"),
        lightning=lightning,
        icing=icing,
        shade=shade,
        rules=rules,
    )


def build_step(job: StepJob | IconStepJob) -> bytes:
    """Read, derive and encode one step. Pure function of its inputs."""
    if isinstance(job, StepJob):
        model, scene = frame.MODEL, ecmwf_scene(job)
    else:
        from weatherbrief.atmos3d.icon import icon_scene

        model, scene = frame.ICON, icon_scene(job)
    return encode_scene(model, job, scene)


def encode_scene(model: str, job: StepJob | IconStepJob, scene: Scene) -> bytes:
    """Towers, centres, fronts and the ``.a3d`` bytes of one step.

    ``job`` gives ``init``, ``hour``, ``fronts``, ``fronts_status`` and
    ``hewson_name``. The array and header order is P1's, so an ECMWF step is
    byte-identical to what it was before ICON was added.
    """
    lat, lon = frame.EUROPE_LAT, frame.EUROPE_LON
    towers = find_towers(
        scene.cp_rate, scene.hcct, scene.cbh, lat, lon,
        mucape_jkg=scene.mucape, lightning=scene.lightning,
    )
    centres = find_centres(scene.wide_msl_hpa, frame.WIDE_LAT, frame.WIDE_LON)
    gh = {L: scene.gh[L] for L in frame.FRONT_LEVELS}
    fronts = fronts_payload(job.fronts, gh, lat, lon)
    fronts["status"] = job.fronts_status
    fronts["gate"] = DEFAULT_GATE
    fronts["experimental"] = True

    arrays: list[tuple[str, np.ndarray, Quant]] = [
        ("msl", scene.msl_hpa, Q_MSL),
        ("wide_msl", scene.wide_msl_hpa, Q_MSL),
        ("zs", scene.ground, Q_HEIGHT),
        ("deg0l", scene.deg0l, Q_HEIGHT),
        ("degm10l", scene.degm10l, Q_HEIGHT),
        ("tp", scene.tp_rate, Q_RATE),
        ("cp", scene.cp_rate, Q_RATE),
        ("ptype", scene.ptype, Q_CODE),
    ]
    for L in frame.LEVELS:
        arrays.append((f"gh_{L}", scene.gh[L], Q_HEIGHT))
        arrays.append((f"cc_{L}", scene.cc_pct[L], Q_CLOUD))
        if L in scene.phase:
            arrays.append((f"phase_{L}", scene.phase[L], Q_CODE))
    for L in frame.WIND_LEVELS:
        for comp in ("u", "v"):
            arr = scene.wind.get((comp, L))
            if arr is not None:
                arrays.append((f"{comp}_{L}", arr, Q_WIND))
    if scene.w700 is not None:
        arrays.append(("w_700", scene.w700, Q_OMEGA))
    # Last, so the arrays before keep the layout they had before #1087.
    for L in frame.ICING_LEVELS:
        if L in scene.icing:
            arrays.append((f"icing_{L}", scene.icing[L], Q_CODE))
    # After icing, for the same reason (#1100).
    for L in frame.LEVELS:
        if L in scene.shade:
            arrays.append((f"shade_{L}", scene.shade[L], Q_SHADE))
    # Extra cloud levels (#1162), last again. Listed under ``cloud_levels``,
    # not ``levels``: installed apps draw ``levels`` and ignore these arrays.
    cloud_levels = [L for L in frame.CLOUD_EXTRA_LEVELS if L in scene.cc_pct]
    if len(cloud_levels) < len(frame.CLOUD_EXTRA_LEVELS):
        logger.warning("atmos3d: %s f%03d without cloud at %s hPa", model, job.hour,
                       [L for L in frame.CLOUD_EXTRA_LEVELS if L not in cloud_levels])
    for L in cloud_levels:
        arrays.append((f"gh_{L}", scene.gh[L], Q_HEIGHT))
        arrays.append((f"cc_{L}", scene.cc_pct[L], Q_CLOUD))
        if L in scene.phase:
            arrays.append((f"phase_{L}", scene.phase[L], Q_CODE))
        if L in scene.icing:
            arrays.append((f"icing_{L}", scene.icing[L], Q_CODE))
        if L in scene.shade:
            arrays.append((f"shade_{L}", scene.shade[L], Q_SHADE))

    valid = job.init + timedelta(hours=job.hour)
    header = {
        "model": model,
        "init": init_to_iso_z(job.init),
        "valid": init_to_iso_z(valid),
        "step": job.hour,
        "frame": frame.frame_dict(),
        "levels": list(frame.LEVELS),
        **({"cloud_levels": cloud_levels} if cloud_levels else {}),
        "wind_levels": list(frame.WIND_LEVELS),
        "front_levels": list(frame.FRONT_LEVELS),
        "centres": [c.to_dict() for c in centres],
        "towers": [t.to_dict() for t in towers],
        "fronts": fronts,
        "rules": {
            "cloud_min_pct": CLOUD_MIN_PCT,
            "column_min_top_ft": COLUMN_MIN_TOP_FT,
            "heights": "m MSL on the model's own ground (z at sp)",
            "rate_gap_h": scene.rate_gap,
            **scene.rules,
        },
        "provenance": {
            **scene.provenance,
            "hewson": job.hewson_name,
            "wide_msl": scene.wide_source,
        },
    }
    return encode_step(header, arrays)


def _init_worker_logging(level: int, fmt: str | None) -> None:
    """Give a pool worker the parent's root logging (spawned workers have none).

    Without it a worker's messages (open-data retries and fallbacks) never
    reach the node's runner log.
    """
    if not logging.getLogger().handlers:
        logging.basicConfig(level=level, format=fmt or logging.BASIC_FORMAT)


def _parent_logging() -> tuple[int, str | None]:
    root = logging.getLogger()
    fmt = next((h.formatter._fmt for h in root.handlers if h.formatter is not None), None)
    return root.getEffectiveLevel(), fmt


def _wide_source(data: bytes) -> str | None:
    try:
        return decode_header(data)[0].get("provenance", {}).get("wide_msl")
    except Exception:
        return None


def _build_step_safe(job: StepJob) -> tuple[int, bytes | None, str | None]:
    try:
        return job.hour, build_step(job), None
    except Exception as exc:  # reported per step, the run fails as a whole
        logger.exception("atmos3d: step f%03d failed", job.hour)
        return job.hour, None, f"{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------


@dataclass
class BuildResult:
    init: datetime | None = None
    run_dir: Path | None = None
    written: int = 0
    total_bytes: int = 0
    max_step_bytes: int = 0
    failed: dict[int, str] = field(default_factory=dict)
    skipped_reason: str | None = None
    purged: int = 0
    elapsed_s: float = 0.0
    #: Steps whose wide ``msl`` fell back to the ECPDS Europe + Nordic box.
    wide_fallback: list[int] = field(default_factory=list)


def _load_fronts(
    init: datetime, hours, hewson_dir: Path | None, model: str = frame.MODEL,
) -> tuple[dict, str, str | None]:
    from weatherbrief.hewson.precompute import snapshot_path

    path = snapshot_path(model, int(init.timestamp()), hewson_dir)
    if not path.exists():
        logger.warning("atmos3d: no Hewson snapshot %s, fronts left empty", path)
        return {}, "no-hewson-snapshot", None
    try:
        return (
            step_front_lines(path, list(hours), hewson_dir=hewson_dir, model=model),
            "ok", path.name,
        )
    except Exception:
        logger.warning("atmos3d: fronts from %s failed", path, exc_info=True)
        return {}, "error", path.name


def build_run(
    *,
    model: str = frame.MODEL,
    init: datetime | None = None,
    output_dir: Path | str | None = None,
    ecmwf_dir: Path | None = None,
    hewson_dir: Path | None = None,
    hours=frame.STEP_HOURS,
    workers: int = DEFAULT_WORKERS,
    use_open_data: bool = True,
    force: bool = False,
    retention_hours: int = frame.RETENTION_HOURS,
    now: datetime | None = None,
    icon_data_dir: Path | None = None,
    session=None,
) -> BuildResult:
    """Build every step of one run, then the manifest, then purge old runs.

    ``model`` is ``ecmwf`` (local ECPDS files) or ``icon`` (ICON-EU from the
    GRIB cache under ``icon_data_dir``, default ``DATA_DIR``, downloading
    what it lacks; see ``atmos3d.icon``).
    """
    if model not in frame.MODELS:
        raise ValueError(f"model must be one of {frame.MODELS}, got {model!r}")
    with ExitStack() as stack:
        if model == frame.ICON and session is None:
            from weatherbrief.fetch.grib import _grib_session

            session = stack.enter_context(_grib_session())
        return _build_run(
            model=model, init=init, output_dir=output_dir, ecmwf_dir=ecmwf_dir,
            hewson_dir=hewson_dir, hours=hours, workers=workers,
            use_open_data=use_open_data, force=force,
            retention_hours=retention_hours, now=now,
            icon_data_dir=icon_data_dir, session=session,
        )


def _build_run(
    *, model, init, output_dir, ecmwf_dir, hewson_dir, hours, workers,
    use_open_data, force, retention_hours, now, icon_data_dir, session,
) -> BuildResult:
    t0 = time.monotonic()
    result = BuildResult()
    icon_run = None
    files_missing = None
    if model == frame.ICON:
        icon_run, run_init, session = _resolve_icon(init, hours, icon_data_dir, session, now)
    else:
        run = pick_run(discover_runs(ecmwf_dir), init, hours)
        run_init = run.init if run is not None else None
    if run_init is None:
        result.skipped_reason = "no-complete-run"
        logger.warning("atmos3d: no complete %s run%s", model, f" for {init}" if init else "")
        return result
    result.init = run_init
    out = run_dir(run_init, output_dir, model)
    result.run_dir = out
    if (out / MANIFEST_NAME).exists() and not force:
        result.skipped_reason = "exists"
        result.purged = purge_old_runs(output_dir, retention_hours, now=now, model=model)
        return result
    if icon_run is not None:
        from weatherbrief.atmos3d.icon import fetch_run

        files_missing = fetch_run(icon_run, session, icon_run_data_dir(icon_data_dir))
        if files_missing:
            # Required inputs fail their steps one by one; optional ones leave
            # NaN fields, listed in each step's provenance and counted in the
            # manifest. Say why once.
            logger.error(
                "atmos3d icon %s: %d files still missing after the download",
                init_to_iso_z(run_init), files_missing,
            )
    out.mkdir(parents=True, exist_ok=True)
    # A forced rebuild drops the old manifest first, so a mirror taken mid-way
    # never pairs a valid manifest with a mix of old and new steps.
    (out / MANIFEST_NAME).unlink(missing_ok=True)

    fronts, fronts_status, hewson_name = _load_fronts(run_init, hours, hewson_dir, model)
    jobs = []
    if icon_run is not None:
        from weatherbrief.atmos3d.icon import step_job

        jobs = [
            step_job(icon_run, h, fronts.get(h, {}), fronts_status, hewson_name)
            for h in hours
        ]
    else:
        a1_hours = sorted(run.a1)
        for h in hours:
            prev = previous_step(a1_hours, h)
            jobs.append(StepJob(
                init=run.init, hour=h, a1=run.a1[h], a2=run.a2[h],
                prev_a1=run.a1.get(prev) if prev is not None else None, prev_hour=prev,
                fronts=fronts.get(h, {}), fronts_status=fronts_status,
                hewson_name=hewson_name, use_open_data=use_open_data,
            ))
    if workers <= 1:
        outcomes = map(_build_step_safe, jobs)
    else:
        pool = ProcessPoolExecutor(
            max_workers=workers, initializer=_init_worker_logging, initargs=_parent_logging(),
        )
        outcomes = pool.map(_build_step_safe, jobs)
    steps = []
    try:
        for hour, data, err in outcomes:
            if data is None:
                result.failed[hour] = err or "failed"
                continue
            _write_atomic(out / step_name(hour), data)
            result.written += 1
            result.total_bytes += len(data)
            result.max_step_bytes = max(result.max_step_bytes, len(data))
            if model == frame.MODEL and _wide_source(data) == SOURCE_ECPDS:
                result.wide_fallback.append(hour)
            steps.append({
                "hour": hour,
                "valid": init_to_iso_z(run_init + timedelta(hours=hour)),
                "file": step_name(hour),
                "bytes": len(data),
            })
    finally:
        if workers > 1:
            pool.shutdown()
    if result.failed:
        # No manifest: an incomplete run is never served or shipped. Its steps
        # are removed too, so the node's mirror does not carry a half run;
        # the next `build` (the CLI exits 1) rebuilds it from scratch.
        logger.error("atmos3d: %d steps failed, no manifest: %s", len(result.failed), result.failed)
        for step in steps:
            (out / step["file"]).unlink(missing_ok=True)
    else:
        manifest = {
            "format": FORMAT_VERSION,
            "model": model,
            "init": init_to_iso_z(run_init),
            "built_at": init_to_iso_z(datetime.now(timezone.utc).replace(microsecond=0)),
            "frame": frame.frame_dict(),
            "levels": list(frame.LEVELS),
            "fronts": {"status": fronts_status, "hewson": hewson_name, "gate": DEFAULT_GATE},
            "steps": steps,
        }
        if files_missing is not None:
            manifest["files_missing"] = files_missing
        _write_atomic(out / MANIFEST_NAME, json.dumps(manifest, indent=1).encode())
    result.purged = purge_old_runs(output_dir, retention_hours, now=now, model=model)
    result.elapsed_s = time.monotonic() - t0
    logger.info(
        "atmos3d: %s %s %d steps, %.1f MB, largest %.0f KB, %d failed, "
        "%d wide-msl fallback, %.1fs",
        model, init_to_iso_z(run_init), result.written, result.total_bytes / 1e6,
        result.max_step_bytes / 1e3, len(result.failed), len(result.wide_fallback),
        result.elapsed_s,
    )
    if result.wide_fallback and use_open_data:
        logger.warning(
            "atmos3d: %s %s wide msl from ECPDS (no open data) on %d steps: %s",
            model, init_to_iso_z(run_init), len(result.wide_fallback),
            " ".join(f"f{h:03d}" for h in sorted(result.wide_fallback)),
        )
    return result


def icon_run_data_dir(icon_data_dir: Path | None) -> Path:
    if icon_data_dir is not None:
        return Path(icon_data_dir)
    from weatherbrief.paths import data_dir

    return data_dir()


def _resolve_icon(init, hours, icon_data_dir, session, now):
    """``(IconRun | None, init | None, session)`` for an ICON build.

    A pinned ``--init`` is used if DWD serves its last step; otherwise the newest 00Z/12Z run
    whose last step DWD has published. Refused unless the native-grid feed is
    on (``WB_ICON_FEED=v1``): the legacy lat-lon feed ended 2026-11-30.
    """
    from weatherbrief.atmos3d.icon import is_published, plan_run, resolve_init
    from weatherbrief.fetch.grib.icon_eu_fetch import icon_native_feed

    if not icon_native_feed():
        logger.error("atmos3d icon: needs WB_ICON_FEED=v1 (DWD native-grid feed)")
        return None, None, session
    if init is None:
        init = resolve_init(now or datetime.now(timezone.utc), session, hours)
        if init is None:
            return None, None, session
    elif not is_published(init, session, hours):
        # A pinned init DWD does not serve yet: fail now, not after a full
        # download attempt.
        return None, None, session
    return plan_run(init, hours, icon_run_data_dir(icon_data_dir)), init, session


def retention_budget_bytes() -> int | None:
    """Disk budget for 3D runs older than the retention window, all models
    together (``WB_ATMOS3D_KEEP_GB``, decimal GB); None when unset or invalid,
    which keeps only the retention window."""
    raw = os.environ.get(frame.KEEP_GB_ENV, "").strip()
    if not raw:
        return None
    try:
        gb = float(raw)
    except ValueError:
        logger.warning("atmos3d: %s=%r is not a number; keeping %d h only",
                       frame.KEEP_GB_ENV, raw, frame.RETENTION_HOURS)
        return None
    return int(gb * 1e9) if gb > 0 else None


def _dir_bytes(d: Path) -> int:
    total = 0
    for p in d.rglob("*"):
        try:
            if p.is_file() and not p.is_symlink():
                total += p.stat().st_size
        except OSError:
            continue
    return total


_BUDGET_FROM_ENV = object()  # purge_old_runs default: read WB_ATMOS3D_KEEP_GB


def purge_old_runs(
    output_dir: Path | str | None = None, retention_hours: int = frame.RETENTION_HOURS,
    *, now: datetime | None = None, model: str = frame.MODEL,
    budget_bytes: int | None | object = _BUDGET_FROM_ENV,
) -> int:
    """Remove run directories whose init is older than the retention window.

    With a disk budget (``budget_bytes``, in bytes; None for no budget; left
    out, ``retention_budget_bytes()``), complete runs older than the window are kept
    newest first while this model's runs, the window's included, fit its share
    of the budget (the budget over ``frame.MODELS``). Partial runs (no
    manifest, or a dot-prefixed build directory) are never kept past the window.
    """
    root = resolve_output_dir(output_dir) / model
    if not root.is_dir():
        return 0
    if budget_bytes is _BUDGET_FROM_ENV:
        budget_bytes = retention_budget_bytes()
    share = int(budget_bytes / len(frame.MODELS)) if budget_bytes else 0
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(hours=retention_hours)
    used = 0
    old: list[tuple[datetime, Path, bool]] = []
    for d in root.iterdir():
        if d.is_symlink() or not d.is_dir():
            continue
        name = d.name.lstrip(".").split(".")[0]
        try:
            init = parse_iso_z(name)
        except ValueError:
            continue
        complete = not d.name.startswith(".") and (d / MANIFEST_NAME).is_file()
        if init >= cutoff:
            if share:
                used += _dir_bytes(d)
            continue
        old.append((init, d, complete))
    n = 0
    for _init, d, complete in sorted(old, key=lambda t: t[0], reverse=True):
        if share and complete:
            size = _dir_bytes(d)
            if used + size <= share:
                used += size
                continue
            share = 0  # the budget is spent: every older run goes too
        shutil.rmtree(d, ignore_errors=True)
        n += 1
    return n


def list_runs(output_dir: Path | str | None = None, model: str = frame.MODEL) -> list[dict]:
    """Manifests of the complete runs on disk, newest first."""
    root = resolve_output_dir(output_dir) / model
    if not root.is_dir():
        return []
    out = []
    for d in sorted(root.iterdir(), reverse=True):
        if d.name.startswith(".") or d.is_symlink() or not d.is_dir():
            continue
        mf = d / MANIFEST_NAME
        if not mf.is_file():
            continue
        try:
            out.append(json.loads(mf.read_text()))
        except (OSError, ValueError):
            logger.warning("atmos3d: unreadable manifest %s", mf)
    return out
