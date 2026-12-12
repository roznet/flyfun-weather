"""Heights of the 3D snapshot: the model's own ground and AGL → MSL.

``deg0l``, ``degm10l``, ``hcct`` and ``cbh`` are metres above the MODEL's
ground. They become MSL with ``z(sp)`` from the model's own ``gh`` column
(``decode.model_surface_height_m_grid``), never SRTM: at ~9 km the model's
orography differs from real terrain by hundreds of metres in mountains, and an
AGL field is only right on the ground it was computed over (#487).

Sentinels (P0, #807): ``deg0l`` / ``degm10l`` / ``cbh`` at or above 9999 m mean
none; for ``hcct`` only the literal 9999 does, because real towers top out
above 9999 m AGL. A negative ``deg0l`` is kept (0 °C below the model's ground).
"""

from __future__ import annotations

import numpy as np

from weatherbrief.atmos3d.fields import StepFields
from weatherbrief.atmos3d.frame import COLUMN_LEVELS
from weatherbrief.fetch.grib.decode import model_surface_height_m_grid

SENTINEL_M = 9999.0
_HCCT_SENTINEL_TOL_M = 0.5
# Fields whose sentinel is "≥ 9999".
_CAPPED = frozenset({"deg0l", "degm10l", "cbh"})


def model_orography_m(fields: StepFields) -> np.ndarray:
    """The model's ground (m MSL) on the lattice, NaN where undefined."""
    levels = [p for p in COLUMN_LEVELS if fields.level(p, "gh") is not None]
    gh = np.stack([fields.levels[p]["gh"] for p in levels])
    t = np.stack([fields.levels[p]["t"] - 273.15 for p in levels])
    r_all = [fields.level(p, "r") for p in levels]
    rh = np.stack(r_all) if all(r is not None for r in r_all) else None
    return model_surface_height_m_grid(
        levels, gh, fields.surface["sp"] / 100.0,
        temperature_c=t, relative_humidity_pct=rh,
    )


def drop_sentinels(name: str, agl_m: np.ndarray) -> np.ndarray:
    """NaN where the AGL field says "none"."""
    a = np.asarray(agl_m, dtype=np.float64).copy()
    if name == "hcct":
        a[np.abs(a - SENTINEL_M) <= _HCCT_SENTINEL_TOL_M] = np.nan
    elif name in _CAPPED:
        a[a >= SENTINEL_M] = np.nan
    return a


def agl_to_msl(name: str, agl_m: np.ndarray | None, ground_m: np.ndarray) -> np.ndarray:
    """An AGL height field in metres MSL, NaN for none / missing."""
    if agl_m is None:
        return np.full(ground_m.shape, np.nan)
    return drop_sentinels(name, agl_m) + ground_m
