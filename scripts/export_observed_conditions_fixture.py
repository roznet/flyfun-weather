"""Write the observed-conditions payload the Android decode test reads (#1139).

The Android observed models had drifted from the server (``inner_nm`` /
``max`` where the server sends ``radius_nm`` / ``max_value``), so every value
decoded as null and nobody noticed. This writes a payload the server's own
builder produces, from the synthetic granules the observed tests use
(``tests/observed/data``: radar, rain rate, cloud tops and lightning around Le
Touquet), so the client decodes exactly what the server sends.
tests/test_observed_conditions_fixture.py fails when the file drifts: rerun
this script then.

Usage:
    python scripts/export_observed_conditions_fixture.py
"""

from __future__ import annotations

import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from weatherbrief.models.analysis import RouteConfig, Waypoint
from weatherbrief.observed.frames import (
    SOURCE_EUMETSAT_CTTH,
    SOURCE_EUMETSAT_LI,
    SOURCE_OPERA_DBZH,
    SOURCE_OPERA_RATE,
    FrameStore,
)
from weatherbrief.observed.payload import build_observed_conditions

ROOT = Path(__file__).parent.parent
DATA = ROOT / "tests" / "observed" / "data"
OUT = ROOT / "app" / "fixtures" / "api" / "observed-conditions.json"

ROUTE = RouteConfig(
    name="LFAT-LFAC",
    waypoints=[
        Waypoint(icao="LFAT", name="Le Touquet", lat=50.517, lon=1.627),
        Waypoint(icao="LFAC", name="Calais", lat=50.962, lon=1.955),
    ],
    cruise_altitude_ft=6000,
)
NOW = datetime(2026, 8, 25, 14, 10, tzinfo=timezone.utc)
RADAR_TIME = datetime(2026, 8, 25, 14, 5, tzinfo=timezone.utc)
SAT_TIME = datetime(2026, 8, 25, 14, 0, tzinfo=timezone.utc)


def build() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        store = FrameStore(Path(tmp) / "observed")
        store.write(SOURCE_OPERA_DBZH, RADAR_TIME, (DATA / "opera_dbzh.h5").read_bytes(), {})
        store.write(SOURCE_OPERA_RATE, RADAR_TIME, (DATA / "opera_rate.h5").read_bytes(), {})
        store.write(SOURCE_EUMETSAT_CTTH, SAT_TIME, (DATA / "ctth.nc").read_bytes(), {})
        store.write(SOURCE_EUMETSAT_LI, SAT_TIME, (DATA / "li_flashes.nc").read_bytes(), {})
        conditions = build_observed_conditions(ROUTE, store=store, now=NOW)
    payload = {"observed_conditions": conditions.model_dump(mode="json")}
    return json.dumps(payload, indent=1, sort_keys=True) + "\n"


if __name__ == "__main__":
    OUT.write_text(build())
    print(f"wrote {OUT}")
