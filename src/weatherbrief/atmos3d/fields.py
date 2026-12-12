"""Read one ECMWF step's a1/a2 fields on the Europe lattice.

A thin call of the library reader (``hewson.grib_source.read_lattice_vars``):
exact slices of the delivered 0.25° Europe sub-grid, never interpolated.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from weatherbrief.atmos3d.frame import COLUMN_LEVELS, EUROPE_LAT, EUROPE_LON
from weatherbrief.hewson.grib_source import read_lattice_vars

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
    surface = read_lattice_vars(a1, A1_VARS, None, lat, lon)[0]
    lv = read_lattice_vars(a2, A2_VARS, levels, lat, lon)
    missing = [v for v in _A1_REQUIRED if v not in surface]
    missing += [f"{v}@{p}" for p in levels for v in _A2_REQUIRED if v not in lv[p]]
    if missing:
        raise IncompleteStepError(f"missing {', '.join(missing[:8])}")
    return StepFields(surface=surface, levels=lv)


def read_accumulations(a1: Path | bytes, *, lat=EUROPE_LAT, lon=EUROPE_LON) -> dict[str, np.ndarray]:
    """Only ``cp``/``tp`` of an a1 file: the previous step of a rate."""
    return read_lattice_vars(a1, ("cp", "tp"), None, lat, lon)[0]
