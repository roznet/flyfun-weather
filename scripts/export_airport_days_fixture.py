"""Write the airport Days-view fixture shared by web, iOS and Android (#1158).

``app/fixtures/api/airport-days.json`` is what mock mode serves for
``GET /maps/airport-days`` on the phones, what their unit tests decode, and
what the web tests render. It is built by the server's own path: invented
per-model values (the weather is made up; the coordinates are a real airport's
so day and night fall at real hours) go through ``classify_flight_category``,
``enrich_wind`` and the map's ``consensus``, into the forecast-map airport
shape, then ``project_days_slot`` and ``compute_airport_days``, exactly as the
endpoint does. tests/test_airport_days_fixture.py fails when the file drifts:
rerun this script then.

Usage:
    python scripts/export_airport_days_fixture.py
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from weatherbrief.analysis.airport_conditions import classify_flight_category
from weatherbrief.analysis.airport_consensus import consensus, enrich_wind
from weatherbrief.models.airport_conditions import RunwayEnd
from weatherbrief.tasks.airport_days import compute_airport_days, project_days_slot
from weatherbrief.tasks.area_outlook import sun_phase
from weatherbrief.tasks.forecast_grid import forecast_hour_for

OUT = Path(__file__).parent.parent / "app" / "fixtures" / "api" / "airport-days.json"
NOW = datetime(2026, 12, 29, 10, 15, tzinfo=timezone.utc)
ICAO, LAT, LON = "EGTF", 51.348, -0.559
RUNWAYS = [RunwayEnd(id="06", heading_deg=58.0), RunwayEnd(id="24", heading_deg=238.0)]
H5, H3 = [6, 9, 12, 15, 18], [6, 12, 18]

# Per day: hours, per-model (ceiling ft or None, visibility m) per hour, shared
# wind (dir, speed, gust) per hour with a per-model speed offset, temperature
# and freezing level. ICON stops after D+4, as on the real grid.
DAYS = [
    (H5, {"ecmwf": ([400, 700, 1600, 2800, 4000], [1800, 4000, 7000, 20000, 20000]),
          "gfs": ([600, 900, 2200, 3500, 5000], [2500, 5000, 9000, 20000, 20000]),
          "icon": ([300, 500, 1200, 2600, 3800], [1200, 3000, 6000, 9000, 20000])},
     [(230, 8, None), (230, 10, None), (240, 12, 18), (240, 12, None), (230, 9, None)], 4, 3500),
    (H5, {"ecmwf": ([5000, 4500, 3800, 3600, 3200], [20000] * 5),
          "gfs": ([4800, 4200, 4000, 3400, 2800], [20000, 20000, 20000, 20000, 9000]),
          "icon": ([None, 5000, 4200, 3800, 3500], [20000] * 5)},
     [(250, 9, None), (260, 11, None), (260, 13, 20), (250, 12, None), (240, 8, None)], 6, 4200),
    (H5, {"ecmwf": ([2600, 1800, 1100, 800, 700], [8000, 6000, 4000, 3000, 3500]),
          "gfs": ([3200, 2400, 1500, 1100, 900], [20000, 8000, 6000, 5000, 4500]),
          "icon": ([2000, 1200, 700, 450, 600], [6000, 4000, 2500, 1500, 2500])},
     [(190, 14, 24), (200, 18, 30), (210, 22, 36), (220, 20, 32), (230, 15, 26)], 9, 5500),
    (H5, {"ecmwf": ([1500, 2400, 3500, 4200, 4500], [6000, 9000, 20000, 20000, 20000]),
          "gfs": ([900, 1800, 3200, 3800, 4400], [5000, 8000, 20000, 20000, 20000]),
          "icon": ([1800, 2800, 3600, 4000, 4600], [8000, 20000, 20000, 20000, 20000])},
     [(280, 15, 26), (290, 14, 25), (290, 13, 22), (300, 11, None), (300, 8, None)], 5, 3000),
    (H5, {"ecmwf": ([600, 500, 900, 1400, 1200], [800, 1200, 3000, 5000, 4000]),
          "gfs": ([400, 400, 700, 1200, 1000], [600, 1000, 2500, 4500, 3500]),
          "icon": ([900, 800, 1500, 2200, 1800], [2000, 3000, 6000, 8000, 6000])},
     [(90, 4, None), (100, 5, None), (110, 6, None), (100, 6, None), (90, 5, None)], 0, 1500),
    (H5, {"ecmwf": ([3500, 4000, 5000, None, 4500], [20000] * 5),
          "gfs": ([2500, 3200, 4500, 5000, 4000], [9000, 20000, 20000, 20000, 20000])},
     [(60, 10, None), (60, 12, None), (70, 13, None), (70, 12, None), (60, 9, None)], 2, 2500),
    (H3, {"ecmwf": ([2200, 2800, 3000], [9000, 20000, 20000]),
          "gfs": ([1400, 2000, 2600], [7000, 9000, 20000])},
     [(200, 12, None), (210, 16, 26), (220, 14, None)], 6, 4000),
]
SPEED_OFFSET = {"ecmwf": 0, "gfs": 2, "icon": -1}
RISK = {(3, 12): {"gfs": "low", "ecmwf": "marginal"}}  # a shower risk on D+3 12Z


def _model(ceiling, vis, wind, offset, temp, fzl, risk):
    wdir, wspd, gust = wind
    d = {
        "ceiling_ft": ceiling, "visibility_m": vis,
        "wind_speed_kt": max(0, wspd + offset), "wind_dir_deg": wdir,
        "wind_gust_kt": None if gust is None else gust + offset,
        "cloud_cover_pct": 80.0 if ceiling else 20.0, "cape_jkg": 50.0 if risk != "none" else 0.0,
        "convective_risk": risk, "temperature_c": temp, "dewpoint_c": temp - 2,
        "freezing_level_ft": fzl,
        "flight_category": classify_flight_category(ceiling, visibility_m=vis).value,
    }
    enrich_wind(d, RUNWAYS)
    d["alt_required"] = {"faa": bool(ceiling and ceiling < 2000) or vis < 5000,
                         "easa": bool(ceiling and ceiling < 1000) or vis < 3000}
    return d


def slot_payloads() -> tuple[list, dict, dict]:
    grid, valid, slots = [], {}, {}
    for day, (hours, per_model, winds, temp, fzl) in enumerate(DAYS):
        grid.append((day, hours))
        for i, h in enumerate(hours):
            valid[(day, h)] = forecast_hour_for(day, h, now=NOW)
            models = {
                m: _model(c[i], v[i], winds[i], SPEED_OFFSET[m], temp + (i - 2) * (1 if day < 3 else -1),
                          fzl, RISK.get((day, h), {}).get(m, "none"))
                for m, (c, v) in per_model.items()
            }
            entry = {
                "icao": ICAO, "lat": LAT, "lon": LON, "approach_type": "NPA",
                "models": models,
                "consensus": consensus(models, "worst"),
                "consensus_majority": consensus(models, "majority"),
            }
            slots[(day, h)] = project_days_slot({
                "forecast_time": valid[(day, h)].isoformat(),
                "model_init_times": {"gfs": "2026-12-29T00:00:00+00:00", "icon": "2026-12-29T00:00:00+00:00",
                                     "ecmwf": "2026-12-29T00:00:00+00:00"},
                "airports": [entry],
            })
    return grid, valid, slots


def build() -> str:
    grid, valid, slots = slot_payloads()
    payload = compute_airport_days(ICAO, grid, valid, slots, {"stale": []}, NOW, sun_phase)
    return json.dumps(payload, indent=1, sort_keys=True) + "\n"


if __name__ == "__main__":
    OUT.write_text(build())
    print(f"wrote {OUT}")
