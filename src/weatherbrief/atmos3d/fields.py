"""Read one ECMWF step's a1/a2 fields on the Europe lattice.

A thin call of the library reader (``hewson.grib_source.read_lattice_vars``):
exact slices of the delivered 0.25° Europe and Nordic sub-grids, stitched
(``partial=True``, #1086), never interpolated. Lattice points in neither grid
(the north-west corner) are NaN.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from weatherbrief.atmos3d.frame import COLUMN_LEVELS, EUROPE_LAT, EUROPE_LON
from weatherbrief.fetch.grib.grib_reader import ECMWF_LEGACY_UNIT_SCALE
from weatherbrief.hewson.grib_source import read_lattice_vars

logger = logging.getLogger(__name__)

# The one part of the lattice no ECMWF grid covers (#1086): north of the
# Europe grid's 60°N top row, west of the Nordic grid's 2.5°E.
CORNER_MIN_LAT = 60.0
CORNER_MAX_LON = 2.5

# a1 (single level). ``cp``/``tp`` are metres accumulated since init.
A1_VARS: tuple[str, ...] = (
    "msl", "tcc", "deg0l", "degm10l", "hcct", "cbh", "mlcape100", "cp", "tp",
    "ptype", "sp",
    # Tower strength (optional: a step without them gets towers without strength).
    "mucape", "litoti", "litota1",
)
# a2 (pressure levels). ``r`` is only for the orography column.
A2_VARS: tuple[str, ...] = ("cc", "t", "gh", "u", "v", "w", "clwc", "ciwc", "r")
# Needed at every column level to place the model's ground; the rest only on
# the drawn levels, but reading them everywhere costs nothing extra.
_A2_REQUIRED: tuple[str, ...] = ("gh", "t")
_A1_REQUIRED: tuple[str, ...] = ("msl", "sp")


class IncompleteStepError(RuntimeError):
    """A required field is missing from the step's GRIB."""


@dataclass
class StepFields:
    """One step on the Europe lattice: ``surface[var]``, ``levels[p][var]``."""

    surface: dict[str, np.ndarray] = field(default_factory=dict)
    levels: dict[int, dict[str, np.ndarray]] = field(default_factory=dict)

    def level(self, p: int, var: str) -> np.ndarray | None:
        return self.levels.get(p, {}).get(var)


def read_step_fields(
    a1: Path | bytes,
    a2: Path | bytes,
    *,
    lat: np.ndarray = EUROPE_LAT,
    lon: np.ndarray = EUROPE_LON,
    levels: Sequence[int] = COLUMN_LEVELS,
) -> StepFields:
    """Read a1 + a2 for one step; raise if a field the build needs is absent."""
    # a1 units: IFS 50r2 full GRIB2 moves tp/cp to kg m-2 and tcc to % (#1126).
    surface = read_lattice_vars(
        a1, A1_VARS, None, lat, lon, partial=True, unit_scale=ECMWF_LEGACY_UNIT_SCALE,
    )[0]
    lv = read_lattice_vars(a2, A2_VARS, levels, lat, lon, partial=True)
    missing = [v for v in _A1_REQUIRED if v not in surface]
    missing += [f"{v}@{p}" for p in levels for v in _A2_REQUIRED if v not in lv[p]]
    if missing:
        raise IncompleteStepError(f"missing {', '.join(missing[:8])}")
    _warn_gaps(surface["msl"], lat, lon, source=a1)
    return StepFields(surface=surface, levels=lv)


def corner_mask(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    """The lattice's expected nodata corner, ``(n_lat, n_lon)``."""
    la, lo = np.meshgrid(lat, lon, indexing="ij")
    return (la > CORNER_MIN_LAT + 1e-6) & (lo < CORNER_MAX_LON - 1e-6)


def _warn_gaps(
    msl: np.ndarray, lat: np.ndarray, lon: np.ndarray, *, source: Path | bytes | None = None,
) -> None:
    """Log nodata outside the expected corner: a sub-grid seam or a domain change.

    A Europe grid delivered to 59.5°N again (before ECPDS order 28831) would
    leave the 59.75°N row empty across Scandinavia; this is how it shows.
    Only ``msl`` is checked: a1 and a2 come in the same Europe and Nordic
    sub-grids, so a gap in the level fields (``cc``, wind) is in the same rows.
    ``read_accumulations`` is not checked: it reads an a1 file that was itself
    checked as the current step of its own read. A persistent gap logs once per
    step; the line names the a1 file so steps can be told apart.
    """
    gap = ~np.isfinite(msl) & ~corner_mask(lat, lon)
    if gap.any():
        rows = np.unique(np.asarray(lat)[np.nonzero(gap)[0]])
        where = Path(source).name if isinstance(source, (str, Path)) else "a1"
        logger.warning(
            "atmos3d: %s: msl has %d nodata points outside the north-west corner (rows %s): "
            "sub-grid seam or domain change?",
            where, int(gap.sum()), ", ".join(f"{r:g}" for r in rows[:6]),
        )


def read_accumulations(a1: Path | bytes, *, lat=EUROPE_LAT, lon=EUROPE_LON) -> dict[str, np.ndarray]:
    """Only ``cp``/``tp`` of an a1 file: the previous step of a rate."""
    return read_lattice_vars(
        a1, ("cp", "tp"), None, lat, lon, partial=True, unit_scale=ECMWF_LEGACY_UNIT_SCALE,
    )[0]
