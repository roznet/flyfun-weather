"""The wide pressure frame: ``msl`` over 35–72°N × 45°W–40°E.

Our ECPDS delivery stops at 17.5°W and, west of 2.5°E, at 60°N, which is where
the parent low of a westerly regime usually sits (P0: 981–994 hPa on the frame
edge). Source, decision A of #1071: **ECMWF open data**, the same IFS cycle at
0.25° (CC-BY-4.0), one ``msl`` message per step fetched by byte range through
its ``.index`` file. The index entry's date/time must equal the ECPDS run's
init; otherwise it is not used.

Mirrors are tried in order, a short retry each: Google Cloud, ECMWF's own
server, then AWS. AWS alone answered 503 SlowDown to most requests on
2026-12-12/13 (29 of 40 steps of a run fell back) while the other two answered
every time; the same paths and byte offsets hold on all three.

When open data is missing, late or from another run, the frame is filled from
the a1 Europe + Nordic sub-grids we already have (the rest stays nodata) and
``source`` says so; H/L then marks lows on the edge as "centre outside".
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import requests

from weatherbrief.atmos3d.frame import WIDE_LAT, WIDE_LON
from weatherbrief.hewson.grib_source import read_lattice_vars

logger = logging.getLogger(__name__)

OPEN_DATA_BASE_ENV = "WB_ATMOS3D_OPEN_DATA_BASE"
DEFAULT_OPEN_DATA_BASES: tuple[str, ...] = (
    "https://storage.googleapis.com/ecmwf-open-data",
    "https://data.ecmwf.int/forecasts",
    "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com",
)
SOURCE_OPEN_DATA = "ecmwf-open-data"
SOURCE_ECPDS = "ecpds-europe+nordic"
_ATTEMPTS = 2  # per mirror: a throttling mirror is left for the next one
_RETRY_S = 2.0
_TIMEOUT_S = 30
# The Nordic delivery box (35–60 Europe is read on the main lattice).
_NORDIC_LAT = (60.0, 71.5)
_NORDIC_LON = (2.5, 40.0)
_EUROPE_LAT = (35.0, 59.5)
_EUROPE_LON = (-17.5, 39.5)


@dataclass
class WideMsl:
    msl_pa: np.ndarray   # (WIDE_LAT, WIDE_LON), NaN outside the source
    source: str


def open_data_bases() -> list[str]:
    """Mirrors in the order tried; the env var (comma-separated) replaces them."""
    env = os.environ.get(OPEN_DATA_BASE_ENV, "").strip()
    bases = [b for b in env.split(",") if b.strip()] if env else DEFAULT_OPEN_DATA_BASES
    return [b.strip().rstrip("/") for b in bases]


def open_data_stem(init: datetime, step: int, base: str | None = None) -> str:
    """``…/20261212/00z/ifs/0p25/oper/20261212000000-24h-oper-fc`` (no suffix)."""
    stream = "oper" if init.hour in (0, 12) else "scda"
    day = init.strftime("%Y%m%d")
    return (
        f"{base or open_data_bases()[0]}/{day}/{init.hour:02d}z/ifs/0p25/{stream}/"
        f"{day}{init.hour:02d}0000-{step}h-{stream}-fc"
    )


def _get(session: requests.Session, url: str, headers: dict | None = None) -> bytes | None:
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            r = session.get(url, headers=headers, timeout=_TIMEOUT_S)
            if r.status_code in (200, 206):
                return r.content
            if r.status_code == 404:
                return None
            logger.info("atmos3d open data %s: HTTP %d (attempt %d)", url, r.status_code, attempt)
        except requests.RequestException as exc:
            logger.info("atmos3d open data %s: %s (attempt %d)", url, exc, attempt)
        if attempt < _ATTEMPTS:
            time.sleep(_RETRY_S * attempt)
    return None


def msl_index_entry(index_text: str, init: datetime, step: int) -> dict | None:
    """The ``msl`` line of an open-data ``.index``, only for this run and step."""
    want_date, want_time = init.strftime("%Y%m%d"), init.strftime("%H%M")
    for line in index_text.splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("param") != "msl" or e.get("levtype") != "sfc":
            continue
        if e.get("date") != want_date or e.get("time") != want_time or str(e.get("step")) != str(step):
            logger.warning(
                "atmos3d open data: msl entry is %s %s +%s, wanted %s %s +%d — not used",
                e.get("date"), e.get("time"), e.get("step"), want_date, want_time, step,
            )
            return None
        return e
    return None


def _fetch_from(
    session: requests.Session, base: str, init: datetime, step: int,
) -> np.ndarray | None:
    stem = open_data_stem(init, step, base)
    index = _get(session, stem + ".index")
    if index is None:
        return None
    entry = msl_index_entry(index.decode("utf-8", "replace"), init, step)
    if entry is None:
        return None
    off, length = int(entry["_offset"]), int(entry["_length"])
    blob = _get(session, stem + ".grib2", headers={"Range": f"bytes={off}-{off + length - 1}"})
    if blob is None or len(blob) != length:
        return None
    got = read_lattice_vars(blob, ("msl",), None, WIDE_LAT, WIDE_LON)[0].get("msl")
    return None if got is None else got.astype(np.float64)


def fetch_open_data_msl(
    init: datetime, step: int, session: requests.Session | None = None,
) -> np.ndarray | None:
    """Wide-frame ``msl`` (Pa) from the first ECMWF open-data mirror that has it, or None."""
    session = session or requests.Session()
    for base in open_data_bases():
        got = _fetch_from(session, base, init, step)
        if got is not None:
            return got
        logger.info("atmos3d open data msl +%d: nothing from %s", step, base)
    logger.warning("atmos3d open data msl +%d: no mirror answered, ECPDS fallback", step)
    return None


def _box(axis: np.ndarray, lo: float, hi: float) -> np.ndarray:
    return np.nonzero((axis >= lo - 1e-6) & (axis <= hi + 1e-6))[0]


def ecpds_msl(a1: Path | bytes) -> np.ndarray:
    """Wide-frame ``msl`` (Pa) from the a1 Europe + Nordic sub-grids, NaN elsewhere."""
    out = np.full((WIDE_LAT.size, WIDE_LON.size), np.nan)
    for (la0, la1), (lo0, lo1) in ((_EUROPE_LAT, _EUROPE_LON), (_NORDIC_LAT, _NORDIC_LON)):
        ri, ci = _box(WIDE_LAT, la0, la1), _box(WIDE_LON, lo0, lo1)
        if ri.size == 0 or ci.size == 0:
            continue
        got = read_lattice_vars(a1, ("msl",), None, WIDE_LAT[ri], WIDE_LON[ci])[0].get("msl")
        if got is not None:
            out[np.ix_(ri, ci)] = got
    return out


def wide_msl(
    init: datetime, step: int, a1: Path | bytes, *, use_open_data: bool = True,
    session: requests.Session | None = None,
) -> WideMsl:
    """Open data when it is there and of the same run, else the ECPDS fallback."""
    if use_open_data:
        try:
            got = fetch_open_data_msl(init, step, session)
        except Exception:
            logger.warning("atmos3d open data msl +%d failed", step, exc_info=True)
            got = None
        if got is not None:
            return WideMsl(got, SOURCE_OPEN_DATA)
    return WideMsl(ecpds_msl(a1), SOURCE_ECPDS)
