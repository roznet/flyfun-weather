"""Convective towers for the 3D scene (replaces the P0 rule).

P0 drew a column where ``hcct`` was set and (``cp`` ≥ 0.3 mm/h or
``mlcape100`` ≥ 300): 75–154 groups per step, median top FL90–110 (shallow
maritime showers), and only half of the native firing area. P1 uses the
briefing's own native firing gate instead:

* a cell **fires** when the convective precipitation rate exceeds
  ``FIRING_PRECIP_MM_H`` (imported from the convective analysis, not copied),
  with or without ``hcct`` (Phase 3). CAPE is not a firing signal here;
* firing cells group 8-connected; groups larger than :data:`TILE_MAX_KM2`
  are cut into ~5 × 5-cell tiles, so one column never stands for a sea of
  showers;
* a group (or tile) gets a **column** only when its highest ``hcct`` top
  (MSL) reaches :data:`COLUMN_MIN_TOP_FT` (FL180, proposal, to tune on a
  summer run). Base = median ``cbh`` (MSL) of its cells. Groups with ``cp``
  but no ``hcct`` get no column, only precipitation.

Each column carries the briefing's own native tier (:func:`tower_risk`: the
tower-top ladder, one level up when the convective rain corroborates, capped at
HIGH), and the scene's **strength** (:func:`tower_strength`), which the drawn
cumulonimbus is shaded by: the group's highest ``mucape`` on the briefing's CAPE
ladder, and ECMWF's own lightning forecast (``litoti`` / ``litota1``, flashes
km⁻² day⁻¹). The top-based tier alone over-reads cold-air winter showers: a
single grid point of deep ``hcct`` makes an FL300 "high" column with no CAPE
and no lightning (12 Dec 2026, NW Scotland), while the eastern-Med storms of
the same step have 300–700 J/kg and lightning.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy import ndimage

from weatherbrief.analysis.sounding.convective import (
    FIRING_PRECIP_MM_H,
    cape_tier,
    native_tower_tier,
)
from weatherbrief.models.analysis import ConvectiveRisk

FT_PER_M = 3.28084
COLUMN_MIN_TOP_FT = 18000.0
TILE_MAX_KM2 = 20000.0
TILE_CELLS = 5
_EIGHT = np.ones((3, 3), dtype=bool)
_KM_PER_DEG = math.pi / 180.0 * 6371.0


@dataclass
class Tower:
    lat: float
    lon: float
    base_m: float | None
    top_m: float
    n_cells: int
    area_km2: float
    cp_max_mm_h: float
    #: Highest most-unstable CAPE in the group, J/kg; None when the step lacks it.
    mucape_max_jkg: float | None = None
    #: Highest ECMWF lightning flash density (max of litoti, litota1), km⁻² day⁻¹.
    lightning_max: float | None = None

    @property
    def risk(self) -> ConvectiveRisk:
        return tower_risk(self.top_m, self.cp_max_mm_h)

    def to_dict(self) -> dict:
        return {
            "lat": round(self.lat, 3),
            "lon": round(self.lon, 3),
            "base_m": None if self.base_m is None else round(self.base_m),
            "top_m": round(self.top_m),
            "n_cells": self.n_cells,
            "area_km2": round(self.area_km2),
            "cp_max_mm_h": round(self.cp_max_mm_h, 1),
            "risk": self.risk.value,
            "mucape_max_jkg": None if self.mucape_max_jkg is None else round(self.mucape_max_jkg),
            "lightning_max": None if self.lightning_max is None else round(self.lightning_max, 2),
            "lightning": None if self.lightning_max is None else has_lightning(self.lightning_max),
            "strength": tower_strength(self.mucape_max_jkg, self.lightning_max),
        }


#: Flash density at or above which a column is marked with lightning: anything
#: the model forecasts once rounded to the stored precision (0.01 km⁻² day⁻¹).
LIGHTNING_MIN = 0.01


def has_lightning(flash_density: float) -> bool:
    """Forecast lightning, judged on the stored value (rounded to 0.01), so the
    flag and the ``lightning_max`` in the file never disagree."""
    return round(flash_density, 2) >= LIGHTNING_MIN


def tower_strength(mucape_jkg: float | None, lightning: float | None) -> str | None:
    """How strong the drawn cumulonimbus looks: ``weak`` / ``moderate`` /
    ``strong``, or None when the step carries neither CAPE nor lightning.

    On the briefing's CAPE ladder (:func:`cape_tier`): HIGH or EXTREME
    (≥ 1000 J/kg) is strong; MODERATE (≥ 300 J/kg) or any forecast lightning is
    moderate; otherwise weak (shallow-CAPE winter showers). Tuned for ECMWF's
    0.25° ``mucape`` and ``litoti``/``litota1``, the only model the scene draws.
    A step with lightning but no CAPE field counts the CAPE as nothing: at most
    moderate, weak without lightning. Neither field (an older a1 order): None,
    and the client draws a neutral grey with no flashes."""
    if mucape_jkg is None and lightning is None:
        return None
    tier = cape_tier(mucape_jkg)
    if tier in (ConvectiveRisk.HIGH, ConvectiveRisk.EXTREME):
        return "strong"
    if tier == ConvectiveRisk.MODERATE or (lightning is not None and has_lightning(lightning)):
        return "moderate"
    return "weak"


def tower_risk(top_m: float, cp_max_mm_h: float) -> ConvectiveRisk:
    """The briefing's native tier for a firing tower: tower top (primary scale),
    up one level when its convective rain exceeds the corroboration rate, never
    past HIGH that way (:func:`~weatherbrief.analysis.sounding.convective.native_tower_tier`). A
    column always fires, so there is no hold-down here."""
    return native_tower_tier(top_m * FT_PER_M, cp_max_mm_h)


def cell_area_km2(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    """Area of each lattice cell, ``(n_lat, n_lon)``."""
    dlat = abs(float(lat[1] - lat[0])) if lat.size > 1 else 0.25
    dlon = abs(float(lon[1] - lon[0])) if lon.size > 1 else 0.25
    row = (dlat * _KM_PER_DEG) * (dlon * _KM_PER_DEG) * np.cos(np.radians(lat))
    return np.repeat(row[:, None], lon.size, axis=1)


def firing_cells(cp_mm_h: np.ndarray) -> np.ndarray:
    """The native firing gate on the convective precipitation rate."""
    with np.errstate(invalid="ignore"):
        return np.nan_to_num(np.asarray(cp_mm_h, np.float64), nan=0.0) > FIRING_PRECIP_MM_H


def _groups(firing: np.ndarray, area: np.ndarray) -> list[np.ndarray]:
    """Boolean masks of the groups, big ones cut into tiles."""
    labels, n = ndimage.label(firing, structure=_EIGHT)
    out: list[np.ndarray] = []
    for k in range(1, n + 1):
        mask = labels == k
        if area[mask].sum() <= TILE_MAX_KM2:
            out.append(mask)
            continue
        rows, cols = np.nonzero(mask)
        tiles: dict[tuple[int, int], list[tuple[int, int]]] = {}
        for r, c in zip(rows, cols):
            tiles.setdefault((r // TILE_CELLS, c // TILE_CELLS), []).append((r, c))
        for cells in tiles.values():
            m = np.zeros_like(mask)
            rr, cc = zip(*cells)
            m[list(rr), list(cc)] = True
            out.append(m)
    return out


def find_towers(
    cp_mm_h: np.ndarray,
    hcct_msl_m: np.ndarray,
    cbh_msl_m: np.ndarray,
    lat: np.ndarray,
    lon: np.ndarray,
    *,
    min_top_ft: float = COLUMN_MIN_TOP_FT,
    mucape_jkg: np.ndarray | None = None,
    lightning: np.ndarray | None = None,
) -> list[Tower]:
    """Tower columns of one step (heights already MSL, sentinels NaN)."""
    area = cell_area_km2(lat, lon)
    firing = firing_cells(cp_mm_h)
    cp = np.nan_to_num(np.asarray(cp_mm_h, np.float64), nan=0.0)
    top = np.asarray(hcct_msl_m, np.float64)
    base = np.asarray(cbh_msl_m, np.float64)
    la, lo = np.meshgrid(lat, lon, indexing="ij")
    towers: list[Tower] = []
    for mask in _groups(firing, area):
        topped = mask & np.isfinite(top)
        if not topped.any():
            continue
        top_m = float(top[topped].max())
        if top_m * FT_PER_M < min_top_ft:
            continue
        bases = base[mask & np.isfinite(base)]
        w = area[topped]
        towers.append(Tower(
            lat=float(np.average(la[topped], weights=w)),
            lon=float(np.average(lo[topped], weights=w)),
            base_m=float(np.median(bases)) if bases.size else None,
            top_m=top_m,
            n_cells=int(mask.sum()),
            area_km2=float(area[mask].sum()),
            cp_max_mm_h=float(cp[mask].max()),
            mucape_max_jkg=_group_max(mucape_jkg, mask),
            lightning_max=_group_max(lightning, mask),
        ))
    return towers


def _group_max(field: np.ndarray | None, mask: np.ndarray) -> float | None:
    """Highest finite value of ``field`` over the group, 0 when all NaN; None
    when the step has no such field."""
    if field is None:
        return None
    vals = np.asarray(field, np.float64)[mask]
    vals = vals[np.isfinite(vals)]
    return float(vals.max()) if vals.size else 0.0
