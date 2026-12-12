"""Grids, levels and steps of the 3D atmosphere snapshot (#1071).

Two lattices, both exact 0.25° multiples so every field is a slice of the
model grid, never an interpolation:

* **Europe** (volumes, surface fields, towers): 35–59.5°N × 17.5°W–39.5°E,
  99 × 229. The ECMWF Europe delivery sub-grid. P0 saw that grid reach 60°N on
  the 2026-12-12 run, but #911 found it stopping at 59.5°N; 59.5 is inside
  both, so the reader never misses a row whichever it is.
* **Wide** (``msl`` only, isobars and H/L): 35–72°N × 45°W–40°E, 149 × 341,
  so the parent low near Iceland shows its centre (P0 finding 1).

Latitudes ascend (south → north), like the Hewson grid.
"""

from __future__ import annotations

import numpy as np

from weatherbrief.hewson.grib_source import forecast_step_hours

MODEL = "ecmwf"
# ICON-EU (#1077), on DWD's native grid sampled at the nearest cell. Named
# like the Hewson snapshots (``hewson/icon/<init>.npz``), so fronts match.
ICON = "icon"
# Every model the snapshot is built for; the default (``MODEL``) first.
MODELS: tuple[str, ...] = (MODEL, ICON)
RESOLUTION_DEG = 0.25


def _axis(first: float, last: float) -> np.ndarray:
    n = int(round((last - first) / RESOLUTION_DEG)) + 1
    return np.round(first + RESOLUTION_DEG * np.arange(n), 4)


EUROPE_LAT = _axis(35.0, 59.5)
EUROPE_LON = _axis(-17.5, 39.5)
WIDE_LAT = _axis(35.0, 72.0)
WIDE_LON = _axis(-45.0, 40.0)

# Volume levels drawn by the scene (P0 used all ten).
LEVELS: tuple[int, ...] = (1000, 925, 850, 700, 600, 500, 400, 300, 250, 200)
# Extra levels read only to locate the model's ground on the gh column.
COLUMN_EXTRA_LEVELS: tuple[int, ...] = (950, 900, 800)
COLUMN_LEVELS: tuple[int, ...] = tuple(sorted(LEVELS + COLUMN_EXTRA_LEVELS, reverse=True))
# Wind ribbons: low levels, mid level and the jet.
WIND_LEVELS: tuple[int, ...] = (925, 850, 700, 500, 300, 250)
# Hewson front levels.
FRONT_LEVELS: tuple[int, ...] = (925, 850, 700)

FORECAST_DAYS = 5
STRIDE_HOURS = 3
# 0, 3, …, 117 h: the Hewson steps, so fronts exist at every scene step.
STEP_HOURS: tuple[int, ...] = tuple(forecast_step_hours(FORECAST_DAYS, STRIDE_HOURS))

RETENTION_HOURS = 48


def frame_dict() -> dict:
    """The two lattices as the step header describes them."""
    return {
        "europe": {
            "lat0": float(EUROPE_LAT[0]), "lon0": float(EUROPE_LON[0]),
            "dlat": RESOLUTION_DEG, "dlon": RESOLUTION_DEG,
            "n_lat": int(EUROPE_LAT.size), "n_lon": int(EUROPE_LON.size),
        },
        "wide": {
            "lat0": float(WIDE_LAT[0]), "lon0": float(WIDE_LON[0]),
            "dlat": RESOLUTION_DEG, "dlon": RESOLUTION_DEG,
            "n_lat": int(WIDE_LAT.size), "n_lon": int(WIDE_LON.size),
        },
    }
