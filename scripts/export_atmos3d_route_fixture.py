"""Write the 3D route fixture (#1089) read by the web, iOS and Android tests.

``web/tests/fixtures/atmos3d/route.json`` holds a ``route-3d`` payload built by
the server's own ``build_route_3d`` on a fictional route (ZZAA → ZZBB, 60 nm,
turbo piston at 6,000 ft, planned 30 min) and the values every client must
agree on: the aircraft position at given times (interpolation between
samples), the step chosen for a departure (nearest, ties earlier), the run
and step the route view opens on among kept runs (``departure``, #1142, the
server's own ``atmos3d.departure_step``) and the aircraft line of the route
chip. ``tests/test_route_3d.py`` fails when the
file drifts from the server: rerun this script then.

Usage:
    python scripts/export_atmos3d_route_fixture.py
"""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "web" / "tests" / "fixtures" / "atmos3d" / "route.json"


def route_payload() -> dict:
    from weatherbrief.analysis.flight_path import PRESETS, compute_flight_path
    from weatherbrief.api.packs import build_route_3d

    route = [(50.0, 1.0 + i * 0.2593, i * 10.0) for i in range(7)]  # 60 nm east along 50°N
    path = compute_flight_path([d for _, _, d in route], 6000, PRESETS["turbo_piston"], 100.0, 300.0,
                               planned_duration_h=0.5)
    manifest = {
        "departure_time": "2026-12-15T10:00:00Z", "cruise_altitude_ft": 6000, "flight_path_mode": "live",
        "flight_path": path.model_dump(mode="json"),
        "analyses": [{"lat": la, "lon": lo, "distance_from_origin_nm": d,
                      "waypoint_icao": "ZZAA" if i == 0 else "ZZBB" if i == len(route) - 1 else None}
                     for i, (la, lo, d) in enumerate(route)],
    }
    return build_route_3d(manifest)


def position_at(samples, t):
    """The clients' rule: linear in time between neighbouring samples."""
    if len(samples) < 2 or t < samples[0][3] or t > samples[-1][3]:
        return None
    for a, b in zip(samples, samples[1:]):
        if b[3] < t:
            continue
        f = 0.0 if b[3] == a[3] else (t - a[3]) / (b[3] - a[3])
        return {"lat": a[0] + (b[0] - a[0]) * f, "lon": a[1] + (b[1] - a[1]) * f,
                "alt_ft": a[2] + (b[2] - a[2]) * f}
    return None


def departure_cases() -> dict:
    """Three kept runs (newest first, a day's gap then four days) and the
    (init, hour) the route view opens on for each departure, by the server."""
    from datetime import datetime, timedelta, timezone

    from weatherbrief.api.atmos3d import departure_step

    def iso(dt):
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    def run(init):
        t0 = datetime.fromisoformat(init.replace("Z", "+00:00"))
        steps = [{"hour": h, "valid": iso(t0 + timedelta(hours=h)), "file": f"f{h:03d}.a3d"}
                 for h in range(0, 118, 3)]
        return {"format": 1, "model": "ecmwf", "init": init, "levels": [], "steps": steps}

    runs = [run("2026-12-15T00:00:00Z"), run("2026-12-14T00:00:00Z"), run("2026-12-10T00:00:00Z")]
    as_server = [(r["init"], [(s["hour"], datetime.fromisoformat(s["valid"].replace("Z", "+00:00")).timestamp())
                              for s in r["steps"]]) for r in runs]
    departures = [
        "2026-12-15T10:30:00Z",  # newest run, tie between +9 and +12 -> +9
        "2026-12-15T01:00:00Z",  # newest run's +0 h only (never opened on): the day before's +24
        "2026-12-14T09:00:00Z",  # a past flight: the last run before it left
        "2026-12-14T23:00:00Z",  # before the newest run's first step: +24 of the day before
        "2026-12-11T13:00:00Z",  # only the oldest kept run: +36 (1 h) over +39 (2 h)
        "2026-12-19T22:00:00Z",  # the newest run's last step, +117
        "2026-12-20T00:00:00Z",  # beyond every run
        "2026-12-09T12:00:00Z",  # older than the kept runs
    ]
    cases = []
    for dep in departures:
        hit = departure_step(as_server, datetime.fromisoformat(dep.replace("Z", "+00:00")).replace(
            tzinfo=timezone.utc).timestamp())
        cases.append({"departure": dep, "init": hit[0] if hit else None, "hour": hit[1] if hit else None})
    return {"manifest": {"model": "ecmwf", "runs": runs}, "cases": cases}


def build() -> dict:
    R = route_payload()
    s = R["samples"]
    times = [-60.0, 0.0, 300.0, s[len(s) // 2][3], 1500.0, s[-1][3], s[-1][3] + 1]
    init = "2026-12-15T00:00:00Z"
    return {
        "route": R,
        "positions": [{"t": t, "at": position_at(s, t)} for t in times],
        # (init, target, stride h, max h) → step hour; 10:30Z is a tie between 9 and 12 → 9.
        "steps": [
            {"init": init, "target": "2026-12-15T10:00:00Z", "stride": 3, "max": 117, "hour": 9},
            {"init": init, "target": "2026-12-15T10:30:00Z", "stride": 3, "max": 117, "hour": 9},
            {"init": init, "target": "2026-12-15T10:31:00Z", "stride": 3, "max": 117, "hour": 12},
            {"init": init, "target": "2026-12-14T22:00:00Z", "stride": 3, "max": 117, "hour": None},
            {"init": init, "target": "2026-12-20T00:00:00Z", "stride": 3, "max": 117, "hour": None},
        ],
        "departure": departure_cases(),
        "aircraft": [
            {"valid": "2026-12-15T09:00:00Z", "text": "aircraft not yet departed (1:00 to go)"},
            {"valid": "2026-12-15T10:15:00Z", "text": "aircraft at +0:15"},
            {"valid": "2026-12-15T12:00:00Z", "text": "aircraft landed 1:30 ago"},
        ],
    }


if __name__ == "__main__":
    OUT.write_text(json.dumps(build(), indent=1) + "\n")
    print(f"wrote {OUT}")
