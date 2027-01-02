"""ICON-EU steps of the 3D atmosphere snapshot (#1077).

Same scene as ECMWF (``build.Scene``), from DWD's native-grid v1 feed
(``WB_ICON_FEED=v1``): one file per field, each lattice point taking its
nearest native cell (``hewson.grib_source.read_native_field_on_lattice``), the
model's own value and not an interpolation, like the ICON Hewson grid.

Files come from the ICON-EU GRIB cache (``<DATA_DIR>/.cache/grib/icon-eu/``)
under the briefing/snapshot cache keys (``icon_pressure_cache_key``,
``icon_surface_cache_key``), so what the forecast-map prefetch already pulled
is reused and only the rest is downloaded. Per step (0–117 h every 3 h):

* pressure levels: ``T``, ``RELHUM``, ``U``, ``V``, ``FI`` on the 13 column
  levels; ``CLC`` on the 10 drawn levels; ``OMEGA`` at 700 hPa;
* single level: ``PMSL``, ``PS``, ``HZEROCL``, ``TOT_PREC``, ``RAIN_CON``,
  ``SNOW_CON``, ``HTOP_CON``, ``HBAS_CON``, ``WW``;
* the accumulations of the step before (hourly to 78 h, 3-hourly after), so
  rates use the same 1 h window as ECMWF wherever ICON has it.

Differences from ECMWF, each recorded in the step header:

* ``HZEROCL``, ``HTOP_CON``, ``HBAS_CON`` are already m MSL. A negative
  ``HZEROCL`` is DWD's "no 0 °C level above ground" fill: the level is put on
  the model's ground, as ECMWF's ``deg0l`` of 0 m AGL would be.
* ``degm10l`` is derived from the ``T``/``FI`` column (highest −10 °C
  crossing above the model's ground); ICON publishes no such field.
* **Cloud water from model levels** (#1100): ``QC``, ``QI`` and ``P`` on the
  briefing's model-level slice (levels 35–74, about 300–1000 hPa), as the
  briefing's whole-column blobs (same cache keys, so hours a briefing
  already pulled are reused), sampled at the nearest native cell and put on
  the 13 column levels with the briefing's log-pressure interpolation
  (``icon_eu_levels.interpolate_columns_to_pressure_levels``). With them
  ICON goes through ECMWF's code: phase from condensate (with the proxy
  bit), SFIP-paper ``icing_<p>`` without the ω term (``full_no_vv``, as
  briefings) and ``shade_<p>``. Nothing above the slice's top (about
  300 hPa): cirrus up there does not darken the shade.
* A step without those blobs (``WB_ATMOS3D_ICON_CONDENSATE=0``, a failed
  download, or past the model-level horizon) keeps the #1077 rules:
  ``phase_<p>`` from temperature where ``CLC`` ≥ 30 % (liquid above 0 °C,
  ice below −20 °C, mixed between), no icing-proxy bit (on temperature
  alone it would tint nearly all mid-level cloud), no ``icing_<p>`` and no
  ``shade_<p>``; ``rules.condensate`` says which.
* ``ptype`` maps the ``WW`` weather code onto WMO 4.201 (ECMWF's codes).
* ``wide_msl`` is ICON's own ``PMSL`` wherever ICON-EU reaches, nodata
  outside it (the far north-west of the wide frame). Never ECMWF's.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from weatherbrief.atmos3d import frame
from weatherbrief.atmos3d.clouds import (
    SFIP_RULE,
    SHADE_RULE,
    column_shade,
    CLOUD_MIN_PCT,
    cloud_phase,
    icing_proxy,
    icing_severity,
    PHASE_ICE,
    PHASE_LIQUID,
    PHASE_MIXED,
    PHASE_NONE,
    cloud_pct_for_scene,
    phase_byte,
    phase_on_cover,
)
from weatherbrief.atmos3d.fields import IncompleteStepError, StepFields
from weatherbrief.atmos3d.heights import model_orography_m
from weatherbrief.atmos3d.rates import rate_mm_h
from weatherbrief.hewson.grib_source import read_native_levels_on_lattice

logger = logging.getLogger(__name__)

G0 = 9.80665
SOURCE = "icon-eu-dwd"
WIDE_SOURCE = "icon-eu"
# ICON-EU reaches 70.5°N; the Europe lattice 71.5°N (#1086). Rows up to here
# must be inside the grid (else the field is refused); the rows above may be
# NaN. One row short of 70.5 so a lattice row on the edge, which the native
# footprint test may or may not count as inside, never refuses a real file.
ICON_REQUIRED_LAT_MAX = 70.0
# ICON-EU main runs reaching 117 h that the snapshot is built from; the same
# cycles as ECMWF and as the ICON Hewson snapshots (08Z/20Z precompute).
CYCLES: tuple[int, ...] = (0, 12)
# Hours from init until DWD has the whole 120 h run up (grib_source uses the
# same 5 h for its ICON resolver).
PUBLISHED_AFTER_H = 5.0
MAX_STEP_BACK = 2

PL_COLUMN_VARS: tuple[str, ...] = ("t", "relhum", "u", "v", "fi")
SFC_VARS: tuple[str, ...] = (
    "pmsl", "ps", "hzerocl", "tot_prec", "rain_con", "snow_con",
    "htop_con", "hbas_con", "ww",
)
ACCUM_VARS: tuple[str, ...] = ("tot_prec", "rain_con", "snow_con")
_REQUIRED_SFC = ("pmsl", "ps")
# Model-level cloud water (#1100): the briefing's whole-column blobs.
ML_VARS: tuple[str, ...] = ("qc", "qi", "p")
CONDENSATE_ENV = "WB_ATMOS3D_ICON_CONDENSATE"
# Column downloads in flight at once, and each one's level pool: 4 × 5 = 20,
# the per-session connection budget the briefing prefetch keeps to.
ML_OUTER_WORKERS = 4
ML_INNER_WORKERS = 5


def condensate_enabled() -> bool:
    """Model-level ``QC``/``QI``/``P`` fetched for 3D (default on; ``=0`` is the rollback)."""
    return os.environ.get(CONDENSATE_ENV, "1").strip().lower() not in ("0", "false", "no", "off")


def model_levels() -> list[int]:
    """The briefing's model-level slice (35–74, about 300–1000 hPa)."""
    from weatherbrief.fetch.grib.icon_eu_fetch import ICON_EU

    return list(range(ICON_EU.level_min, ICON_EU.level_max + 1))

# Temperature phase (no condensate fields on pressure levels).
PHASE_LIQUID_ABOVE_C = 0.0
PHASE_ICE_BELOW_C = -20.0
DEGM10_C = -10.0


# ---------------------------------------------------------------------------
# WW (WMO 4677, as ICON's WW uses it) → ptype (WMO 4.201, ECMWF's codes)
# ---------------------------------------------------------------------------

PTYPE_NONE, PTYPE_RAIN, PTYPE_FZRA, PTYPE_SNOW = 0, 1, 3, 5
PTYPE_RASN, PTYPE_PELLETS, PTYPE_FZDZ = 7, 8, 12

_WW_TO_PTYPE: dict[int, int] = {
    **{c: PTYPE_RAIN for c in (50, 51, 52, 53, 54, 55, 58, 59)},   # drizzle, drizzle and rain
    56: PTYPE_FZDZ, 57: PTYPE_FZDZ,
    **{c: PTYPE_RAIN for c in (60, 61, 62, 63, 64, 65)},
    66: PTYPE_FZRA, 67: PTYPE_FZRA,
    68: PTYPE_RASN, 69: PTYPE_RASN,
    **{c: PTYPE_SNOW for c in (70, 71, 72, 73, 74, 75, 76, 77, 78)},
    79: PTYPE_PELLETS,
    80: PTYPE_RAIN, 81: PTYPE_RAIN, 82: PTYPE_RAIN,
    83: PTYPE_RASN, 84: PTYPE_RASN,
    85: PTYPE_SNOW, 86: PTYPE_SNOW, 87: PTYPE_PELLETS, 88: PTYPE_PELLETS,
    # Thunderstorm codes: the precipitation that falls is rain. Hail (96, 99)
    # is not ice pellets (8), and the scene's set has no hail code, so it is
    # drawn as rain too; the header's rules["ptype"] says so.
    **{c: PTYPE_RAIN for c in range(89, 100)},
}


def ww_to_ptype(ww: np.ndarray) -> np.ndarray:
    """WMO 4.201 code per cell; 0 for no precipitation, NaN where WW is missing."""
    ww = np.asarray(ww, np.float64)
    out = np.zeros(ww.shape)
    codes = np.where(np.isfinite(ww), np.rint(ww), -1).astype(int)
    for code, ptype in _WW_TO_PTYPE.items():
        out[codes == code] = ptype
    out[~np.isfinite(ww)] = np.nan
    return out


# ---------------------------------------------------------------------------
# Derived fields
# ---------------------------------------------------------------------------


def isotherm_height_m(
    t_c: np.ndarray, gh_m: np.ndarray, ground_m: np.ndarray, target_c: float,
) -> np.ndarray:
    """Height (m MSL) of the highest ``target_c`` crossing above the ground.

    ``t_c``/``gh_m`` are ``(n_levels, …)`` ordered from the bottom up. Only
    levels at or above the model's ground count. Linear in height between the
    two levels that bracket the crossing (warmer below). No crossing: the
    ground where the lowest level above it is already at or below
    ``target_c`` (ECMWF's 0 m AGL), NaN where the column never gets that cold.
    A crossing between the ground and the lowest level above it is not
    interpolated (no 2 m temperature is read): it lands on the ground, at most
    one level spacing (~700 m at 925 hPa) too low.
    """
    t = np.asarray(t_c, np.float64)
    z = np.asarray(gh_m, np.float64)
    ground = np.asarray(ground_m, np.float64)
    with np.errstate(invalid="ignore"):
        above = z >= ground[None]
    out = np.full(ground.shape, np.nan)
    found = np.zeros(ground.shape, dtype=bool)
    for k in range(t.shape[0] - 2, -1, -1):
        lo_t, hi_t, lo_z, hi_z = t[k], t[k + 1], z[k], z[k + 1]
        with np.errstate(invalid="ignore", divide="ignore"):
            cross = (
                ~found & above[k] & above[k + 1]
                & (lo_t > target_c) & (hi_t <= target_c)
            )
            frac = (lo_t - target_c) / (lo_t - hi_t)
        out = np.where(cross, lo_z + frac * (hi_z - lo_z), out)
        found |= cross
    # Lowest level at or above the ground, per cell.
    with np.errstate(invalid="ignore"):
        idx = np.argmax(above, axis=0)
        has = above.any(axis=0)
        lowest_t = np.take_along_axis(t, idx[None], axis=0)[0]
        cold = ~found & has & (lowest_t <= target_c)
    out = np.where(cold, ground, out)
    return out


def temperature_phase(t_k: np.ndarray, cc_pct: np.ndarray) -> np.ndarray:
    """Phase code from temperature, only in cells drawn as cloud."""
    t_c = np.asarray(t_k, np.float64) - 273.15
    out = np.full(t_c.shape, PHASE_MIXED, dtype=np.uint8)
    with np.errstate(invalid="ignore"):
        out[t_c > PHASE_LIQUID_ABOVE_C] = PHASE_LIQUID
        out[t_c < PHASE_ICE_BELOW_C] = PHASE_ICE
        cloud = np.nan_to_num(np.asarray(cc_pct, np.float64), nan=0.0) >= CLOUD_MIN_PCT
    out[~cloud | ~np.isfinite(t_c)] = PHASE_NONE
    return out


def _msl_height(name: str, a: np.ndarray | None, ground: np.ndarray) -> np.ndarray:
    """An ICON height already in m MSL; "none" fills become NaN."""
    if a is None:
        return np.full(ground.shape, np.nan)
    a = np.asarray(a, np.float64).copy()
    with np.errstate(invalid="ignore"):
        if name == "hzerocl":
            # Negative: no 0 °C level above ground → on the ground.
            a = np.where(a < 0, ground, a)
        else:  # htop_con / hbas_con: 0 (or less) where the scheme is off
            a[a <= 0] = np.nan
    return a


# ---------------------------------------------------------------------------
# Run: which init, which files
# ---------------------------------------------------------------------------


def _cache_name(kind: str, var: str, hour: int, level: int | None = None) -> str:
    from weatherbrief.fetch.grib.cache import cache_key
    from weatherbrief.fetch.grib.icon_eu_fetch import (
        ICON_EU,
        icon_pressure_cache_key,
        icon_surface_cache_key,
    )

    if kind == "pl":
        return cache_key(hour, icon_pressure_cache_key(var, level, ICON_EU))
    return cache_key(hour, icon_surface_cache_key(var, ICON_EU))


def _url(kind: str, var: str, init: datetime, hour: int, level: int | None = None) -> str:
    from weatherbrief.fetch.grib.icon_eu_fetch import (
        icon_eu_pressure_level_url,
        icon_eu_single_level_url,
    )

    d, c = init.strftime("%Y%m%d"), init.hour
    if kind == "pl":
        return icon_eu_pressure_level_url(d, c, hour, level, var)
    return icon_eu_single_level_url(d, c, hour, var)


def step_keys() -> list[tuple]:
    """Every ``(kind, var, level)`` one step reads (the same for every hour)."""
    keys: list[tuple] = [
        ("pl", v, L) for L in frame.COLUMN_LEVELS for v in PL_COLUMN_VARS
    ]
    # Cover on the extra cloud levels too (#1162): 3 more files a step.
    keys += [("pl", "clc", L) for L in frame.CLOUD_LEVELS]
    keys.append(("pl", "omega", 700))
    keys += [("sfc", v, None) for v in SFC_VARS]
    return keys


def previous_hour(hour: int) -> int | None:
    from weatherbrief.fetch.grib.icon_eu_fetch import ICON_EU, icon_eu_previous_step

    return icon_eu_previous_step(hour, ICON_EU)


@dataclass
class IconRun:
    init: datetime
    cache_dir: Path
    # hour -> {(kind, var, level): (url, cache filename)}
    files: dict[int, dict[tuple, tuple[str, str]]] = field(default_factory=dict)
    # hour -> {model-level var: cache filename of its whole-column blob} (#1100)
    ml_files: dict[int, dict[str, str]] = field(default_factory=dict)

    def all_files(self) -> list[tuple[str, str]]:
        return [f for by_key in self.files.values() for f in by_key.values()]

    def ml_path(self, hour: int, var: str) -> Path | None:
        from weatherbrief.fetch.grib.cache import is_cached

        name = self.ml_files.get(hour, {}).get(var)
        if name is None or not is_cached(self.cache_dir, name):
            return None
        return self.cache_dir / name

    def ml_missing(self) -> list[tuple[int, str]]:
        return [
            (h, v) for h, by_var in self.ml_files.items() for v in by_var
            if self.ml_path(h, v) is None
        ]

    def path(self, hour: int, key: tuple) -> Path | None:
        from weatherbrief.fetch.grib.cache import is_cached

        entry = self.files.get(hour, {}).get(key)
        if entry is None or not is_cached(self.cache_dir, entry[1]):
            return None
        return self.cache_dir / entry[1]


def plan_run(init: datetime, hours, data_dir: Path) -> IconRun:
    """The files of every step (and each step's predecessor accumulations)."""
    from weatherbrief.fetch.grib.cache import cache_dir_for_run, cache_key
    from weatherbrief.fetch.grib.icon_eu_fetch import (
        ICON_EU,
        icon_eu_model_level_max_hour,
        icon_model_level_var_legacy_label,
    )

    run = IconRun(init, cache_dir_for_run(data_dir, init.strftime("%Y%m%d"), init.hour, model=ICON_EU.slug))
    ml_max = icon_eu_model_level_max_hour(init.hour, ICON_EU)
    for h in hours:
        if condensate_enabled() and h <= ml_max:
            run.ml_files[h] = {
                v: cache_key(h, icon_model_level_var_legacy_label(ICON_EU, v)) for v in ML_VARS
            }
        run.files.setdefault(h, {}).update({
            k: (_url(k[0], k[1], init, h, k[2]), _cache_name(k[0], k[1], h, k[2]))
            for k in step_keys()
        })
        prev = previous_hour(h)
        if prev is not None:
            run.files.setdefault(prev, {}).update({
                ("sfc", v, None): (_url("sfc", v, init, prev), _cache_name("sfc", v, prev))
                for v in ACCUM_VARS
            })
    return run


def candidate_inits(now: datetime) -> list[datetime]:
    """Newest first: the 00Z/12Z inits DWD should have finished by ``now``."""
    t = now.astimezone(timezone.utc) - timedelta(hours=PUBLISHED_AFTER_H)
    init = t.replace(minute=0, second=0, microsecond=0)
    while init.hour not in CYCLES:
        init -= timedelta(hours=1)
    return [init - timedelta(hours=12 * k) for k in range(MAX_STEP_BACK + 1)]


def is_published(init: datetime, session, hours) -> bool:
    """Whether DWD serves ``init``'s last wanted step (``T`` at 850 hPa).

    One HEAD, not a check of every file: a run published only in part still
    passes, and the build then records what it could not fetch
    (``files_missing`` in the manifest, ``missing`` per step).
    """
    last = max(hours)
    try:
        ok = session.head(_url("pl", "t", init, last, 850), timeout=10).status_code == 200
    except Exception:
        ok = False
    if not ok:
        logger.info("atmos3d icon: %s has no f%03d yet", init.isoformat(), last)
    return ok


def resolve_init(now: datetime, session, hours) -> datetime | None:
    """Newest 00Z/12Z ICON-EU run whose last wanted step is on DWD's server."""
    for init in candidate_inits(now):
        if is_published(init, session, hours):
            return init
    return None


def fetch_run(run: IconRun, session, data_dir: Path) -> int:
    """Download what the cache lacks (grid first); the number of files still missing.

    Model-level blobs count one per (hour, variable): the column is cached
    whole or not at all (``fetch_icon_eu_per_variable``).
    """
    from weatherbrief.fetch.grib.cache import is_cached
    from weatherbrief.fetch.grib.icon_eu_fetch import ICON_EU
    from weatherbrief.tasks.standalone_grib import (
        _download_icon_files,
        _icon_native_grid_ready,
    )

    files = run.all_files()
    missing = [f for f in files if not is_cached(run.cache_dir, f[1])]
    ml_missing = run.ml_missing()
    if not missing and not ml_missing:
        return 0
    d, c = run.init.strftime("%Y%m%d"), run.init.hour
    if not _icon_native_grid_ready(ICON_EU, d, c, session, data_dir):
        logger.error("atmos3d icon: native grid of %s%02dz not available", d, c)
        return len(missing) + len(ml_missing)
    run.cache_dir.mkdir(parents=True, exist_ok=True)
    if missing:
        _download_icon_files(
            run.cache_dir, missing, session,
            f"atmos3d ICON-EU {d}{c:02d}z ({len(run.files)} steps)",
        )
    if ml_missing:
        fetch_model_levels(run, ml_missing, session)
    return (
        sum(1 for f in files if not is_cached(run.cache_dir, f[1]))
        + len(run.ml_missing())
    )


def fetch_model_level_column(init: datetime, hour: int, var: str, session) -> bytes | None:
    """One variable's whole model-level column at ``hour`` (all levels or None)."""
    from weatherbrief.fetch.grib.icon_eu_fetch import ICON_EU, fetch_icon_eu_per_variable

    got = fetch_icon_eu_per_variable(
        init.strftime("%Y%m%d"), init.hour, hour, levels=model_levels(),
        variables=[var], session=session, max_workers=ML_INNER_WORKERS, variant=ICON_EU,
    )
    return got.get(var)


def fetch_model_levels(run: IconRun, wanted: list[tuple[int, str]], session) -> int:
    """Download and cache the ``(hour, var)`` columns; bytes stored.

    Logged with volume and time, the numbers ``designs/atmos3d.md`` records
    from the mini (#1100).
    """
    from concurrent.futures import ThreadPoolExecutor

    from weatherbrief.fetch.grib.cache import put_cached

    t0 = time.monotonic()

    def one(item: tuple[int, str]) -> int:
        hour, var = item
        try:
            data = fetch_model_level_column(run.init, hour, var, session)
            if not data:   # DWD has no file (yet, or purged): this column only
                logger.warning("atmos3d icon: f%03d %s column empty", hour, var)
                return 0
            put_cached(run.cache_dir, run.ml_files[hour][var], data)
            return len(data)
        except Exception:  # a full disk, a dropped connection: this column only
            logger.warning("atmos3d icon: f%03d %s column failed", hour, var, exc_info=True)
            return 0

    with ThreadPoolExecutor(max_workers=ML_OUTER_WORKERS) as pool:
        sizes = list(pool.map(one, wanted))
    stored = sum(sizes)
    failed = sum(1 for n in sizes if n == 0)
    (logger.warning if failed else logger.info)(
        "atmos3d icon %s: model-level QC/QI/P %d/%d columns (%d levels each), "
        "%.1f MB in %.0fs",
        run.init.strftime("%Y%m%d%Hz"), len(wanted) - failed, len(wanted),
        len(model_levels()), stored / 1e6, time.monotonic() - t0,
    )
    return stored


# ---------------------------------------------------------------------------
# One step
# ---------------------------------------------------------------------------


@dataclass
class IconStepJob:
    init: datetime
    hour: int
    files: dict[tuple, Path]       # (kind, var, level) -> cached file
    prev_files: dict[str, Path]    # accumulated var -> file of the step before
    prev_hour: int | None
    fronts: dict
    fronts_status: str
    hewson_name: str | None
    #: Model-level var -> its cached whole-column blob (#1100).
    ml_files: dict[str, Path] = field(default_factory=dict)
    #: Whether the run planned model levels for this hour (else the step is
    #: past the horizon or condensate is switched off: not "missing").
    ml_planned: bool = False


def step_job(run: IconRun, hour: int, fronts: dict, status: str, hewson: str | None) -> IconStepJob:
    files = {k: p for k in step_keys() if (p := run.path(hour, k)) is not None}
    ml_files = {v: p for v in ML_VARS if (p := run.ml_path(hour, v)) is not None}
    prev = previous_hour(hour)
    prev_files: dict[str, Path] = {}
    if prev is not None:
        prev_files = {
            v: p for v in ACCUM_VARS if (p := run.path(prev, ("sfc", v, None))) is not None
        }
    return IconStepJob(
        init=run.init, hour=hour, files=files, prev_files=prev_files,
        prev_hour=prev, fronts=fronts, fronts_status=status, hewson_name=hewson,
        ml_files=ml_files, ml_planned=hour in run.ml_files,
    )


def _read(path: Path | None, lat=frame.EUROPE_LAT, lon=frame.EUROPE_LON, *, partial_top=True):
    """A one-field file on the lattice; NaN north of ICON-EU's top.

    The Europe lattice reaches 71.5°N, ICON-EU 70.5°N (#1086), so the rows
    above :data:`ICON_REQUIRED_LAT_MAX` may be NaN rather than the whole field dropped;
    a point missing south of it still drops the field with a warning ("skip,
    don't shift": a wrong or truncated grid is refused). ``partial_top=False``
    allows any point to be outside (the wide frame, wider than the model).
    None means the file or its grid is missing, or the grid is refused,
    which is what the required-field checks of ``read_icon_fields`` test.
    """
    from weatherbrief.hewson.grib_source import read_native_field_on_lattice

    if path is None:
        return None
    return read_native_field_on_lattice(
        path, lat, lon, require_all=False,
        require_lat_max=ICON_REQUIRED_LAT_MAX if partial_top else None,
    )


def read_icon_fields(job: IconStepJob) -> StepFields:
    """The step on the Europe lattice, in ECMWF's names and units."""
    surface: dict[str, np.ndarray] = {}
    for v in SFC_VARS:
        a = _read(job.files.get(("sfc", v, None)))
        if a is not None:
            surface[v] = a
    levels: dict[int, dict[str, np.ndarray]] = {L: {} for L in frame.COLUMN_LEVELS}
    names = {"t": "t", "relhum": "r", "u": "u", "v": "v", "fi": "gh", "clc": "cc", "omega": "w"}
    for (kind, var, L), path in job.files.items():
        if kind != "pl":
            continue
        a = _read(path)
        if a is None:
            continue
        if var == "fi":
            a = a / G0
        elif var == "clc":
            a = a / 100.0      # % → fraction, ECMWF's cc
        levels[L][names[var]] = a
    missing = [v for v in _REQUIRED_SFC if v not in surface]
    missing += [
        f"{v}@{L}" for L in frame.COLUMN_LEVELS for v in ("gh", "t") if v not in levels[L]
    ]
    if missing:
        raise IncompleteStepError(f"icon f{job.hour:03d} missing {', '.join(missing[:8])}")
    # model_orography_m reads ECMWF's surface pressure name.
    surface["sp"] = surface["ps"]
    surface["msl"] = surface["pmsl"]
    return StepFields(surface=surface, levels=levels)


def read_condensate(job: IconStepJob) -> tuple[dict[int, np.ndarray], dict[int, np.ndarray]] | None:
    """``(clwc, ciwc)`` in kg/kg on the column levels, or None.

    From the hour's ``QC``/``QI``/``P`` whole-column blobs, each lattice
    point at its nearest native cell, every column interpolated in log
    pressure by the briefing's ``interpolate_columns_to_pressure_levels``
    (non-negative bound, no extrapolation: a level below the model's lowest
    or above its top is NaN). None when a blob is missing or unreadable, or
    the three do not hold the same full set of levels.
    """
    from weatherbrief.fetch.grib.icon_eu_levels import (
        bounds_for_field,
        interpolate_columns_to_pressure_levels,
    )

    if any(v not in job.ml_files for v in ML_VARS):
        return None
    lat, lon = frame.EUROPE_LAT, frame.EUROPE_LON
    cols: dict[str, dict[int, np.ndarray]] = {}
    for v in ML_VARS:
        got = read_native_levels_on_lattice(
            job.ml_files[v], lat, lon, require_lat_max=ICON_REQUIRED_LAT_MAX,
        )
        if got is None:
            logger.warning("atmos3d icon f%03d: %s column unreadable, no condensate", job.hour, v)
            return None
        cols[v] = got
    want = set(model_levels())
    if any(set(c) != want for c in cols.values()):
        logger.warning(
            "atmos3d icon f%03d: model-level columns hold %s levels, want %d; no condensate",
            job.hour, {v: len(c) for v, c in cols.items()}, len(want),
        )
        return None
    order = sorted(want)
    p_pa = np.stack([cols["p"][k].ravel() for k in order], axis=1)
    targets = list(frame.COLUMN_LEVELS)
    bounds = bounds_for_field("cloud_liquid_water_kg_kg")
    out: list[dict[int, np.ndarray]] = []
    for v in ("qc", "qi"):
        q = np.stack([cols[v][k].ravel() for k in order], axis=1)
        rows = interpolate_columns_to_pressure_levels(p_pa, q, targets, bounds=bounds)
        out.append({
            L: np.array([r.get(L, np.nan) for r in rows], np.float64).reshape(lat.size, lon.size)
            for L in targets
        })
    return out[0], out[1]


def condensate_phase(clwc: np.ndarray, ciwc: np.ndarray, t_k: np.ndarray, cc_pct: np.ndarray) -> np.ndarray:
    """ECMWF's phase from condensate; the temperature rule where it is NaN."""
    known = np.isfinite(clwc) | np.isfinite(ciwc)
    return np.where(known, cloud_phase(clwc, ciwc), temperature_phase(t_k, cc_pct)).astype(np.uint8)


def _rate(curr: dict, prev: dict, var_sets: tuple[tuple[str, ...], ...], gap: int, shape) -> np.ndarray:
    """mm/h of the sum of ``vars`` (kg/m² ≡ mm accumulated); NaN if any is missing."""
    for vars_ in var_sets:
        if all(v in curr and v in prev for v in vars_):
            c = sum(curr[v] for v in vars_) / 1000.0
            p = sum(prev[v] for v in vars_) / 1000.0
            return rate_mm_h(c, p, gap)
    return np.full(shape, np.nan)


def icon_scene(job: IconStepJob):
    """Read and derive one ICON-EU step as a ``build.Scene``."""
    from weatherbrief.atmos3d.build import Scene

    f = read_icon_fields(job)
    s = f.surface
    ground = model_orography_m(f)
    nan = np.full(ground.shape, np.nan)

    cp_rate, tp_rate, gap = nan, nan, None
    if job.prev_hour is not None:
        gap = job.hour - job.prev_hour
        prev = {v: a for v, p in job.prev_files.items() if (a := _read(p)) is not None}
        tp_rate = _rate(s, prev, (("tot_prec",),), gap, ground.shape)
        cp_rate = _rate(s, prev, (("rain_con", "snow_con"),), gap, ground.shape)

    order = [L for L in frame.COLUMN_LEVELS]  # pressure descending = bottom up
    t_c = np.stack([f.levels[L]["t"] - 273.15 for L in order])
    gh = np.stack([f.levels[L]["gh"] for L in order])
    degm10l = isotherm_height_m(t_c, gh, ground, DEGM10_C)

    wide = _read(job.files.get(("sfc", "pmsl", None)), frame.WIDE_LAT, frame.WIDE_LON, partial_top=False)
    wide_hpa = wide / 100.0 if wide is not None else np.full(
        (frame.WIDE_LAT.size, frame.WIDE_LON.size), np.nan,
    )

    cond = read_condensate(job)
    if cond is not None:
        for L in frame.COLUMN_LEVELS:
            f.levels[L]["clwc"], f.levels[L]["ciwc"] = cond[0][L], cond[1][L]
    cc_pct: dict[int, np.ndarray] = {}
    phase: dict[int, np.ndarray] = {}
    for L in frame.CLOUD_LEVELS:
        cc = f.level(L, "cc")
        if cc is None and L not in frame.LEVELS:
            continue    # an extra cloud level (#1162) not downloaded: not written
        cc_pct[L] = cloud_pct_for_scene(cc) if cc is not None else nan
        if cc is None:
            continue
        t = f.levels[L]["t"]
        if cond is not None:
            ph = condensate_phase(cond[0][L], cond[1][L], t, cc_pct[L])
            ice = icing_proxy(ph, t, np.nan_to_num(cc_pct[L], nan=0.0))
        else:
            ph = temperature_phase(t, cc_pct[L])
            ice = np.zeros(ph.shape, dtype=bool)
        phase[L] = phase_on_cover(phase_byte(ph, ice), cc_pct[L])
    icing: dict[int, np.ndarray] = {}
    shade: dict[int, np.ndarray] = {}
    if cond is not None:
        # No ω: briefings score ICON SFIP without it (``full_no_vv``).
        icing = {
            L: icing_severity(
                lv["t"], lv.get("r"), lv["clwc"], lv["ciwc"], None, lv["gh"], cc_pct[L],
            )
            for L in frame.ICING_LEVELS + frame.ICING_EXTRA_LEVELS
            if L in cc_pct
            for lv in (f.levels[L],)
        }
        shade = column_shade(f, cc_pct, ground.shape)
    wind = {
        (comp, L): arr
        for L in frame.WIND_LEVELS for comp in ("u", "v")
        if (arr := f.level(L, comp)) is not None
    }
    ptype = ww_to_ptype(s["ww"]) if "ww" in s else nan
    # Optional inputs this step lacks (its fields are NaN, not "none"): a run
    # published or downloaded only in part is visible in every step header.
    missing = [
        "_".join(str(x) for x in k if x is not None)
        for k in step_keys() if k not in job.files
    ]
    if job.prev_hour is not None:
        missing += [f"{v}_prev" for v in ACCUM_VARS if v not in job.prev_files]
    if job.ml_planned:
        missing += [f"ml_{v}" for v in ML_VARS if v not in job.ml_files]
    if cond is not None:
        cond_rules = {
            "condensate": "model-level QC/QI (levels 35-74, top about 300 hPa) on pressure levels",
            "phase": "condensate (clwc/ciwc), as ECMWF; temperature where the level has none",
            "icing": SFIP_RULE,
            "icing_omega": "none (SFIP without the vertical-motion term, as briefings: full_no_vv)",
            "shade": {**SHADE_RULE, "top": "ICON model level 35 (about 300 hPa); nothing above"},
        }
    else:
        cond_rules = {
            "condensate": "none" if not job.ml_planned else "missing",
            "phase": "temperature (liquid > 0 °C, ice < -20 °C, mixed between)",
            "icing_proxy": False,
        }
    return Scene(
        msl_hpa=s["pmsl"] / 100.0,
        wide_msl_hpa=wide_hpa,
        wide_source=WIDE_SOURCE if wide is not None else "none",
        ground=ground,
        deg0l=_msl_height("hzerocl", s.get("hzerocl"), ground),
        degm10l=degm10l,
        hcct=_msl_height("htop_con", s.get("htop_con"), ground),
        cbh=_msl_height("hbas_con", s.get("hbas_con"), ground),
        tp_rate=tp_rate,
        cp_rate=cp_rate,
        rate_gap=gap,
        ptype=ptype,
        gh={L: f.levels[L]["gh"] for L in frame.CLOUD_LEVELS},
        cc_pct=cc_pct,
        phase=phase,
        wind=wind,
        w700=f.level(700, "w"),
        provenance={
            "source": SOURCE,
            "files": len(job.files),
            "prev_hour": job.prev_hour,
            "missing": missing,
        },
        icing=icing,
        shade=shade,
        rules={
            **cond_rules,
            "degm10l": (
                "derived from the T/FI column; none if the column never reaches "
                "-10 °C below its top level (not distinguishable from no cold air)"
            ),
            "ptype": "WW mapped to WMO 4.201; thunderstorm with hail (96, 99) drawn as rain",
        },
    )
