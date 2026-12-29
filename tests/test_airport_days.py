"""Airport Days view (#1158): projection, per-mode slots and summaries, endpoint, fixture."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from weatherbrief.analysis.airport_consensus import consensus as map_consensus
from weatherbrief.tasks import airport_days as ad

ROOT = Path(__file__).parent.parent
NOW = datetime(2026, 6, 20, 10, 15, tzinfo=timezone.utc)


def _model(cat="VFR", ceiling=4000.0, vis=20000.0, wind=8.0, wdir=240.0, gust=None,
           xwind=5.0, risk="none", temp=12.0, fzl=6000.0, alt=False):
    return {
        "flight_category": cat, "ceiling_ft": ceiling, "visibility_m": vis,
        "wind_speed_kt": wind, "wind_dir_deg": wdir, "wind_gust_kt": gust,
        "crosswind_kt": xwind, "convective_risk": risk, "temperature_c": temp,
        "freezing_level_ft": fzl, "alt_required": {"faa": alt, "easa": False},
        "cape_jkg": 0.0, "cloud_cover_pct": 50.0,
    }


def _entry(icao="ZZBA", models=None):
    models = models if models is not None else {m: _model() for m in ad.MODELS}
    return {
        "icao": icao, "lat": 51.0, "lon": 0.0, "approach_type": None, "models": models,
        "consensus": map_consensus(models, "worst") if models else None,
        "consensus_majority": map_consensus(models, "majority") if models else None,
    }


def _slot(entry):
    return ad.project_days_slot({"model_init_times": {"gfs": "x"}, "airports": [entry]})


def _build(slot_by_key, grid=None, stale=()):
    grid = grid or [(0, [6, 9, 12, 15, 18])]
    valid = {(d, h): datetime(2026, 6, 20 + d, h, tzinfo=timezone.utc) for d, hs in grid for h in hs}
    return ad.compute_airport_days(
        "ZZBA", grid, valid, slot_by_key, {"stale": list(stale)}, NOW,
        lambda lat, lon, t: "night" if t.hour < 7 else "day",
    )


def test_every_mode_per_slot_matches_the_map_blocks():
    models = {
        "gfs": _model("VFR", 4000, wind=10, gust=18, temp=14),
        "icon": _model("IFR", 800, wind=14, gust=24, temp=10),
        "ecmwf": _model("MVFR", 2000, wind=12, gust=20, temp=12),
    }
    out = _build({(0, 12): _slot(_entry(models=models))})
    day = out["days"][0]
    i = day["hours"].index(12)
    worst = day["modes"]["worst"]["slots"][i]
    major = day["modes"]["majority"]["slots"][i]
    assert worst["flight_category"] == map_consensus(models, "worst")["flight_category"] == "IFR"
    assert worst["ceiling_ft"] == 800
    # The consensus blocks carry no gust: worst = max of the models, majority = median.
    assert worst["wind_gust_kt"] == 24 and major["wind_gust_kt"] == 20
    assert day["modes"]["icon"]["slots"][i]["flight_category"] == "IFR"
    assert day["slots"][i]["agreement"] == "divergent"
    # Slots without data are None per mode, and listed as missing.
    assert day["modes"]["worst"]["slots"][0] is None
    assert "D+0 06Z" in out["missing_slots"]


def test_day_summary_lowest_ceiling_with_hour_and_strongest_wind():
    def slot(ceiling, wind, gust, risk="none", temp=10.0, fzl=5000.0):
        return _slot(_entry(models={"gfs": _model(ceiling=ceiling, wind=wind, gust=gust, risk=risk,
                                                  temp=temp, fzl=fzl, xwind=wind / 2)}))

    out = _build({
        (0, 6): slot(None, 5, None, temp=4.0),       # no ceiling at all
        (0, 9): slot(900, 18, 30, temp=8.0),
        (0, 12): slot(700, 22, 28, risk="low", temp=12.0, fzl=4200.0),
        (0, 15): slot(700, 22, 35),                  # ties: earliest hour wins
        (0, 18): slot(3000, 10, None),
    })
    s = out["days"][0]["modes"]["gfs"]["summary"]
    assert (s["lowest_ceiling_ft"], s["lowest_ceiling_hour"]) == (700, 12)
    assert s["max_wind"] == {"dir_deg": 240, "speed_kt": 22, "hour": 12, "gust_kt": 35}
    assert s["max_crosswind_kt"] == 11
    assert s["convective"] == {"risk": "low", "hour": 12}
    assert (s["temp_min_c"], s["temp_max_c"]) == (4, 12)
    assert s["lowest_freezing_level_ft"] == 4200


def test_no_ceiling_day_and_quiet_convection():
    out = _build({(0, h): _slot(_entry(models={"gfs": _model(ceiling=None)})) for h in (6, 9, 12, 15, 18)})
    s = out["days"][0]["modes"]["gfs"]["summary"]
    assert s["lowest_ceiling_ft"] is None and s["lowest_ceiling_hour"] is None
    assert s["convective"] is None


def test_model_that_does_not_reach_a_day_is_absent():
    grid = [(0, [6, 9, 12, 15, 18]), (6, [6, 12, 18])]
    two = {"gfs": _model(), "ecmwf": _model()}
    slots = {(0, h): _slot(_entry()) for h in grid[0][1]}
    slots |= {(6, h): _slot(_entry(models=two)) for h in grid[1][1]}
    out = _build(slots, grid=grid)
    d6 = out["days"][1]
    assert d6["hours"] == [6, 12, 18]
    assert d6["models"] == ["gfs", "ecmwf"] and "icon" not in d6["modes"]
    assert out["days"][0]["models"] == ["gfs", "icon", "ecmwf"]
    assert out["hours"] == [6, 9, 12, 15, 18]


def test_slot_meta_past_phase_and_stale():
    slots = {(0, h): _slot(_entry()) for h in (6, 9, 12, 15, 18)}
    out = _build(slots, stale=[(0, 15)])
    meta = out["days"][0]["slots"]
    # NOW is 10:15: 06Z and 09Z have passed (an hour of grace, as area outlook).
    assert [m["past"] for m in meta] == [True, True, False, False, False]
    assert meta[0]["phase"] == "night" and meta[2]["phase"] == "day"
    assert [m["stale"] for m in meta] == [False, False, False, True, False]


def test_projection_is_compact_and_skips_other_airports():
    p = ad.project_days_slot({"model_init_times": {}, "airports": [_entry("ZZBA"), _entry("ZZOT")]})
    assert set(p["airports"]) == {"ZZBA", "ZZOT"}
    lat, lon, sources, agr = p["airports"]["ZZBA"]
    assert set(sources) == set(ad.MODES) and agr == "consistent"
    assert all(isinstance(v, tuple) for v in sources.values())
    out = _build({(0, 12): p})
    assert out["icao"] == "ZZBA" and out["lat"] == 51.0


def test_unknown_airport_has_no_coordinates():
    out = _build({(0, 12): _slot(_entry("ZZOT"))})
    assert out["lat"] is None


def test_build_uses_the_bounded_loader_with_its_own_projection(monkeypatch):
    from weatherbrief.tasks import map_queries

    seen = {}

    def fake(db, targets, airports_db, *, project, project_id, max_live=1):
        seen["n"], seen["pid"] = len(targets), project_id
        data = project({"model_init_times": {}, "airports": [_entry()]})
        return {k: data for k in targets}, {"stale": [], "live": [], "missing": []}

    monkeypatch.setattr(map_queries, "load_forecast_slots", fake)
    from weatherbrief.tasks.forecast_grid import day_hour_pairs

    out = ad.build_airport_days(None, "ZZBA", "/fake", now=NOW)
    assert seen == {"n": len(day_hour_pairs()), "pid": ad.PROJECT_ID}
    assert len(out["days"]) == len({d for d, _ in day_hour_pairs()})
    assert "missing_slots" not in out


@pytest.fixture
def api(monkeypatch):
    from fastapi.testclient import TestClient

    from flyfun_common.db import DEV_USER_ID, current_user_id, get_db
    from weatherbrief.api import maps
    from weatherbrief.api.app import create_app
    from weatherbrief.tasks import map_queries

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JWT_SECRET", "test-secret")

    def resolve(codes, _db):
        c = codes[0].upper()
        if c == "ZZBA":
            return [{"icao": "ZZBA"}], []
        if c == "ZZXX":
            return [{"icao": "ZZBA", "requested_icao": "ZZXX", "resolution_distance_nm": 3.2}], []
        if c == "ZZNO":
            return [{"icao": "ZZNO"}], []
        return [], [c]

    monkeypatch.setattr(maps, "_resolve_airports", resolve)

    def loader(db, targets, airports_db, *, project, project_id, max_live=1):
        data = project({"model_init_times": {}, "airports": [_entry("ZZBA")]})
        return {k: data for k in targets}, {"stale": [], "live": [], "missing": []}

    monkeypatch.setattr(map_queries, "load_forecast_slots", loader)
    app = create_app()
    app.dependency_overrides[get_db] = lambda: iter([None])
    app.dependency_overrides[current_user_id] = lambda: DEV_USER_ID
    app.state.db_path = "/fake/db"
    return TestClient(app, raise_server_exceptions=False)


def test_endpoint(api):
    r = api.get("/api/maps/airport-days", params={"icao": "ZZBA"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["icao"] == "ZZBA" and body["modes"] == list(ad.MODES)
    assert body["days"][0]["modes"]["majority"]["summary"]["worst_category"] == "VFR"

    r = api.get("/api/maps/airport-days", params={"icao": "ZZXX"})
    assert r.json()["requested_icao"] == "ZZXX" and r.json()["icao"] == "ZZBA"

    assert api.get("/api/maps/airport-days", params={"icao": "KJFK"}).status_code == 400
    # The map has data, but not for this airport: 404, not "being rebuilt".
    r = api.get("/api/maps/airport-days", params={"icao": "ZZNO"})
    assert r.status_code == 404 and "not on the forecast map" in r.json()["detail"]


@pytest.mark.parametrize("slots", ["none", "empty"])
def test_endpoint_without_map_data(api, monkeypatch, slots):
    """No slot, or slots without airports (cache rebuilding): 503, not an empty view."""
    from weatherbrief.tasks import map_queries

    def loader(db, targets, airports_db, *, project, project_id, max_live=1):
        data = {} if slots == "none" else {k: project({"airports": []}) for k in targets}
        return data, {"stale": [], "live": [], "missing": []}

    monkeypatch.setattr(map_queries, "load_forecast_slots", loader)
    assert api.get("/api/maps/airport-days", params={"icao": "ZZBA"}).status_code == 503


def test_fixture_matches_the_server():
    sys.path.insert(0, str(ROOT / "scripts"))
    from export_airport_days_fixture import OUT, build

    assert OUT.read_text() == build(), (
        "app/fixtures/api/airport-days.json drifted from the server: "
        "run python scripts/export_airport_days_fixture.py"
    )


def test_projection_memory_stays_small():
    """A full slot is ~620 airports; the projection must stay around 1 MB."""
    import tracemalloc

    entries = [_entry(f"Z{i:03d}") for i in range(620)]
    tracemalloc.start()
    p = ad.project_days_slot({"model_init_times": {}, "airports": entries})
    size, _ = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert len(p["airports"]) == 620
    assert size < 2_000_000, size


def test_valid_times_cover_the_grid_once():
    grid = ad.day_grid()
    assert [d for d, _ in grid] == sorted({d for d, _ in grid})
    assert all(hs == sorted(hs) for _, hs in grid)


def test_alternate_flag_follows_the_map_marker_rule():
    """Worst = any model; majority = modal per regime with the worse value
    breaking a tie (web aggAltRequired), so Days and the map agree."""
    from weatherbrief.tasks.airport_days import _alt_consensus

    yes, no = {"faa": True, "easa": False}, {"faa": False, "easa": False}
    # Two-model day split 1-1: the tie goes to "required", as on the map.
    assert _alt_consensus([yes, no], "majority") is True
    # FAA in one model, EASA in another: neither regime has a majority.
    assert _alt_consensus([yes, {"faa": False, "easa": True}, no], "majority") is False
    assert _alt_consensus([yes, {"faa": False, "easa": True}, no], "worst") is True
    assert _alt_consensus([no, no, yes], "majority") is False
    assert _alt_consensus([], "worst") is None
