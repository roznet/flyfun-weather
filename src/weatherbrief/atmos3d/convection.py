"""Convective towers for the 3D scene (replaces the P0 rule).

P0 drew a column where ``hcct`` was set and (``cp`` ≥ 0.3 mm/h or
``mlcape100`` ≥ 300): 75–154 groups per step, median top FL90–110 (shallow
maritime showers), and only half of the native firing area. P1 uses the
briefing's own native firing gate instead:

* a cell **fires** when the convective precipitation rate exceeds
  ``_FIRING_PRECIP_MM_H`` (imported from the convective analysis, not copied),
  with or without ``hcct`` (Phase 3). CAPE is not a firing signal here;
* firing cells group 8-connected; groups larger than :data:`TILE_MAX_KM2`
  are cut into ~5 × 5-cell tiles, so one column never stands for a sea of
  showers;
* a group (or tile) gets a **column** only when its highest ``hcct`` top
  (MSL) reaches :data:`COLUMN_MIN_TOP_FT` (FL180, proposal, to tune on a
  summer run). Base = median ``cbh`` (MSL) of its cells. Groups with ``cp``
  but no ``hcct`` get no column, only precipitation.

Each column carries the briefing's own native strength tier (:func:`tower_risk`):
the tower-top ladder, one level up when the convective rain corroborates (capped
at HIGH, so only an overshooting ≥FL380 top is EXTREME). The scene shades the
cumulonimbus by it, so the 3D view never grades convection itself.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy import ndimage

from weatherbrief.analysis.sounding.convective import (
    _CORROB_PRECIP_MM_H,
    _FIRING_PRECIP_MM_H,
    _RISK_LEVELS,
    _risk_from_conv_top,
    _up_one,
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
        }


def tower_risk(top_m: float, cp_max_mm_h: float) -> ConvectiveRisk:
    """The briefing's native tier for a firing tower: tower top (primary scale),
    up one level when its convective rain exceeds the corroboration rate, never
    past HIGH that way (``convective._nwp_risk`` rules, same constants). A
    column always fires, so there is no hold-down here."""
    risk = _risk_from_conv_top(top_m * FT_PER_M)
    if cp_max_mm_h > _CORROB_PRECIP_MM_H and _RISK_LEVELS.index(risk) < _RISK_LEVELS.index(ConvectiveRisk.HIGH):
        risk = _up_one(risk)
    return risk


def cell_area_km2(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    """Area of each lattice cell, ``(n_lat, n_lon)``."""
    dlat = abs(float(lat[1] - lat[0])) if lat.size > 1 else 0.25
    dlon = abs(float(lon[1] - lon[0])) if lon.size > 1 else 0.25
    row = (dlat * _KM_PER_DEG) * (dlon * _KM_PER_DEG) * np.cos(np.radians(lat))
    return np.repeat(row[:, None], lon.size, axis=1)


def firing_cells(cp_mm_h: np.ndarray) -> np.ndarray:
    """The native firing gate on the convective precipitation rate."""
    with np.errstate(invalid="ignore"):
        return np.nan_to_num(np.asarray(cp_mm_h, np.float64), nan=0.0) > _FIRING_PRECIP_MM_H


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
        ))
    return towers
