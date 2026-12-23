"""Flight path on the route for the 3D Synoptic view (#1089)."""

from __future__ import annotations

import pytest

from weatherbrief.analysis.flight_path import PRESETS, compute_flight_path, geo_samples
from weatherbrief.api.packs import build_route_3d

# A fictional straight route: 10 points 10 nm apart going east along 50°N.
ROUTE = [(50.0, 0.0 + i * 0.2593, i * 10.0) for i in range(11)]  # 0.2593° lon ≈ 10 nm at 50°N


def _path(cruise_ft=6000, preset="turbo_piston", duration_h=None):
    return compute_flight_path([d for _, _, d in ROUTE], cruise_ft, PRESETS[preset], 100.0, 200.0,
                               planned_duration_h=duration_h)


def test_samples_cover_route_points_and_profile_in_order():
    path = _path()
    s = geo_samples(path, ROUTE)
    dists = [q[4] for q in s]
    assert dists == sorted(dists)
    for _, _, d in ROUTE:
        assert any(abs(q[4] - d) < 1e-6 for q in s)
    # TOC and TOD are sampled (the profile's breakpoints).
    assert any(abs(q[4] - path.toc_nm) < 0.01 for q in s)
    assert any(abs(q[4] - path.tod_nm) < 0.01 for q in s)
    assert s[0][2] == pytest.approx(100, abs=1) and s[-1][2] == pytest.approx(200, abs=1)
    assert max(q[2] for q in s) == pytest.approx(6000, abs=1)


def test_position_is_interpolated_between_route_points():
    path = _path()
    for lat, lon, alt, t, d in geo_samples(path, ROUTE):
        assert lat == pytest.approx(50.0)
        assert lon == pytest.approx(d / 10.0 * 0.2593, abs=3e-4)  # d is rounded to 0.01 nm
        assert alt == pytest.approx(path.altitude_at(d), abs=5)  # ~500 ft/nm climb
        assert t == pytest.approx(path.time_at_s(d), abs=0.5)


def test_times_follow_the_planned_duration():
    path = _path(duration_h=1.5)
    s = geo_samples(path, ROUTE)
    assert s[-1][3] == pytest.approx(5400, abs=1)
    assert all(b[3] >= a[3] for a, b in zip(s, s[1:]))


def test_build_route_3d_payload_and_missing_path():
    path = _path()
    manifest = {
        "departure_time": "2026-12-14T09:00:00Z", "cruise_altitude_ft": 6000, "flight_path_mode": "live",
        "flight_path": path.model_dump(mode="json"),
        "analyses": [{"lat": la, "lon": lo, "distance_from_origin_nm": d,
                      "waypoint_icao": ("ZZAA" if i == 0 else "ZZBB" if i == len(ROUTE) - 1 else None)}
                     for i, (la, lo, d) in enumerate(ROUTE)],
    }
    out = build_route_3d(manifest)
    assert out["preset"] == "turbo_piston" and out["note"] is None
    assert (out["origin"], out["destination"]) == ("ZZAA", "ZZBB")
    assert out["samples"] and out["duration_s"] == out["samples"][-1][3]
    assert out["toc_nm"] == path.toc_nm
    del manifest["flight_path"]
    old = build_route_3d(manifest)
    assert old["samples"] == [] and old["note"]


def test_too_short_route_gives_nothing():
    assert geo_samples(_path(), ROUTE[:1]) == []


def test_shared_route_fixture_is_current():
    """web/tests/fixtures/atmos3d/route.json (read by web, iOS, Android) matches
    the server; rerun scripts/export_atmos3d_route_fixture.py when it drifts."""
    import importlib.util
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("exp", root / "scripts" / "export_atmos3d_route_fixture.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    on_disk = json.loads((root / "web" / "tests" / "fixtures" / "atmos3d" / "route.json").read_text())
    assert json.loads(json.dumps(mod.build())) == on_disk


def _write_run(root, model, init, valids):
    import json

    d = root / model / init
    d.mkdir(parents=True)
    steps = [{"hour": i * 3, "valid": v, "file": f"f{i * 3:03d}.a3d", "bytes": 1} for i, v in enumerate(valids)]
    (d / "manifest.json").write_text(json.dumps({"model": model, "init": init, "steps": steps}))


def test_coverage_from_served_runs(tmp_path, monkeypatch):
    from weatherbrief.api.atmos3d import NOT_KEPT_NOTE, NOT_YET_NOTE, UPDATE_APP_NOTE
    from weatherbrief.api.packs import route_3d_coverage

    import weatherbrief.api.atmos3d as a3
    import weatherbrief.atmos3d.build as b
    monkeypatch.setattr(b, "resolve_output_dir", lambda output_dir=None: tmp_path)
    monkeypatch.setattr(a3, "_cover_cache", {})
    _write_run(tmp_path, "ecmwf", "2026-12-14T12:00:00Z",
               ["2026-12-14T12:00:00Z", "2026-12-14T15:00:00Z", "2026-12-14T18:00:00Z", "2026-12-14T21:00:00Z",
                "2026-12-15T00:00:00Z"])
    _write_run(tmp_path, "ecmwf", "2026-12-15T00:00:00Z",
               ["2026-12-15T00:00:00Z", "2026-12-15T03:00:00Z", "2026-12-15T06:00:00Z"])
    now = b.parse_iso_z("2026-12-15T05:00:00Z").timestamp()

    def cov(dep):
        return route_3d_coverage(dep, now_s=now)

    # The newest run: covered for every client.
    for dep in ("2026-12-15T07:30:00Z", "2026-12-15T04:00:00+00:00"):  # 1.5 h from 06Z; naive offset
        assert cov(dep) == {"atmos3d_covered": True, "atmos3d_kept_covered": True, "atmos3d_note": None}
    # Only an older kept run (#1142): new clients open it, old ones are told to update.
    past = cov("2026-12-14T21:00:00Z")
    assert past == {"atmos3d_covered": False, "atmos3d_kept_covered": True, "atmos3d_note": UPDATE_APP_NOTE}
    # 12-15 00Z is the newest run's +0 h: never opened on, so the older run's +12 h (same time).
    assert cov("2026-12-15T00:30:00Z")["atmos3d_kept_covered"] is True
    # Out of every run: past -> no longer kept, ahead -> not there yet.
    gone = cov("2026-12-11T09:00:00Z")
    assert gone == {"atmos3d_covered": False, "atmos3d_kept_covered": False, "atmos3d_note": NOT_KEPT_NOTE}
    ahead = cov("2026-12-15T07:31:00Z")
    assert ahead == {"atmos3d_covered": False, "atmos3d_kept_covered": False, "atmos3d_note": NOT_YET_NOTE}
    # The older run's +0 h alone does not cover (the view never opens on +0 h).
    assert cov("2026-12-14T10:31:00Z")["atmos3d_kept_covered"] is False
    assert cov(None)["atmos3d_kept_covered"] is False
    assert "days" not in NOT_KEPT_NOTE  # retention follows the disk budget (#1113)


def test_old_field_never_covers_what_the_new_one_does_not(tmp_path, monkeypatch):
    """Only the newest run's +0 h near departure, no older run: neither field
    covers it (old apps would open on +3 h, not at departure)."""
    from weatherbrief.api.atmos3d import NOT_KEPT_NOTE
    from weatherbrief.api.packs import route_3d_coverage

    import weatherbrief.api.atmos3d as a3
    import weatherbrief.atmos3d.build as b
    monkeypatch.setattr(b, "resolve_output_dir", lambda output_dir=None: tmp_path)
    monkeypatch.setattr(a3, "_cover_cache", {})
    _write_run(tmp_path, "ecmwf", "2026-12-15T00:00:00Z",
               ["2026-12-15T00:00:00Z", "2026-12-15T03:00:00Z", "2026-12-15T06:00:00Z"])
    now = b.parse_iso_z("2026-12-15T09:00:00Z").timestamp()
    assert route_3d_coverage("2026-12-14T23:30:00Z", now_s=now) == {
        "atmos3d_covered": False, "atmos3d_kept_covered": False, "atmos3d_note": NOT_KEPT_NOTE}


def test_departure_step_prefers_the_newest_run_and_the_earlier_step():
    from weatherbrief.api.atmos3d import departure_step

    h = 3600.0
    newest = ("N", [(0, 100 * h), (3, 103 * h), (6, 106 * h)])
    older = ("O", [(0, 76 * h), (24, 100 * h), (27, 103 * h), (30, 106 * h)])
    runs = [newest, older]
    assert departure_step(runs, 104.5 * h) == ("N", 3)  # tie between +3 and +6
    assert departure_step(runs, 103.2 * h) == ("N", 3)  # the older run has it too: newest wins
    assert departure_step(runs, 100.5 * h) == ("O", 24)  # newest only has +0 h within 1.5 h
    assert departure_step(runs, 107.5 * h) == ("N", 6)
    assert departure_step(runs, 107.6 * h) is None
    assert departure_step([], 100 * h) is None


def test_corrupt_flight_path_gives_a_note_not_an_error():
    out = build_route_3d({"departure_time": "2026-12-14T09:00:00Z", "flight_path": {"profile": "bad"},
                          "analyses": [{"lat": 50.0, "lon": 1.0, "distance_from_origin_nm": 0.0}]})
    assert out["samples"] == [] and "could not be read" in out["note"]
