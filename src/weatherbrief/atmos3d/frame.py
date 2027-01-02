"""Grids, levels and steps of the 3D atmosphere snapshot (#1071).

Two lattices, both exact 0.25° multiples so every field is a slice of the
model grid, never an interpolation:

* **Europe** (volumes, surface fields, towers): 35–71.5°N × 17.5°W–39.5°E,
  147 × 229 (#1086). The name stays (it is the step header's ``frame.europe``
  key) but it is now the ECMWF Europe delivery sub-grid (35–60°N) stitched with
  the Nordic one (60–71.5°N, 2.5–40°E), which share the 60°N row. The
  north-west corner (60–71.5°N west of 2.5°E) is in no ECMWF grid and stays
  nodata; ICON-EU stops at 70.5°N, NaN above. Readers take the shape from
  the header, so older 59.5°N runs read as they are.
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


EUROPE_LAT = _axis(35.0, 71.5)
EUROPE_LON = _axis(-17.5, 39.5)
WIDE_LAT = _axis(35.0, 72.0)
WIDE_LON = _axis(-45.0, 40.0)

# Volume levels drawn by the scene (P0 used all ten).
LEVELS: tuple[int, ...] = (1000, 925, 850, 700, 600, 500, 400, 300, 250, 200)
# Extra levels read only to locate the model's ground on the gh column.
COLUMN_EXTRA_LEVELS: tuple[int, ...] = (950, 900, 800)
COLUMN_LEVELS: tuple[int, ...] = tuple(sorted(LEVELS + COLUMN_EXTRA_LEVELS, reverse=True))
# Extra cloud levels (#1162): their ``gh``/``cc``/``phase``/``icing``/``shade``
# arrays go in the step and their list under the header's ``cloud_levels``,
# which only clients from #1162 read. Installed apps draw ``levels`` alone:
# adding these there would push ECMWF at 50 % from ~30k to ~46k puffs, over
# their 40k cap, and halve what they show.
CLOUD_EXTRA_LEVELS: tuple[int, ...] = COLUMN_EXTRA_LEVELS
# Every level a #1162 client draws as cloud, bottom up.
CLOUD_LEVELS: tuple[int, ...] = COLUMN_LEVELS
# Levels carrying the SFIP icing severity (#1087): the drawn levels that can
# be in the icing band (+0.8 to −28 °C). 300 hPa and above are colder.
ICING_LEVELS: tuple[int, ...] = (1000, 925, 850, 700, 600, 500, 400)
# The extra cloud levels are all in that band too (#1162).
ICING_EXTRA_LEVELS: tuple[int, ...] = CLOUD_EXTRA_LEVELS
# Wind ribbons: low levels, mid level and the jet.
WIND_LEVELS: tuple[int, ...] = (925, 850, 700, 500, 300, 250)
# Hewson front levels.
FRONT_LEVELS: tuple[int, ...] = (925, 850, 700)

FORECAST_DAYS = 5
STRIDE_HOURS = 3
# 0, 3, …, 117 h: the Hewson steps, so fronts exist at every scene step.
STEP_HOURS: tuple[int, ...] = tuple(forecast_step_hours(FORECAST_DAYS, STRIDE_HOURS))

RETENTION_HOURS = 48
#: Optional disk budget (decimal GB, all models) for runs older than
#: RETENTION_HOURS, kept newest first: ~98 MB raw a run before #1162 (about a
#: quarter more with its extra cloud levels, estimate), two runs a day per
#: model, so 10 GB keeps about 25 days (about 20 after #1162). Unset: the
#: window only.
KEEP_GB_ENV = "WB_ATMOS3D_KEEP_GB"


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
