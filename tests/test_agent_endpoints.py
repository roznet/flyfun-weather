"""Smoke tests for the ChatGPT / OpenAPI front-door (``/agent/v1``).

The shared response *shaping* (``connectors.views``) is covered by
``test_connectors_views`` and the MCP tool path by ``test_mcp_advisory_detail``.
This file covers the part unique to ``api.agent``: the in-process route wiring —
the ownership gate ordering, the status envelopes, and the two error paths the
PR #282 review flagged and fixed (the private-flight info leak and the
``", ".join(None)`` 404→500 TypeError). Modelled on ``test_digest_context_api``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from flyfun_common.db import DEV_USER_ID, current_user_id, get_db
from flyfun_common.db.models import UserPreferencesRow, UserRow
from weatherbrief.api.app import create_app
from weatherbrief.models import BriefingPackMeta, Flight
from weatherbrief.storage.flights import pack_dir_for, save_flight, save_pack_meta

_NOW = datetime.now(timezone.utc)
_DEP = (_NOW + timedelta(days=2)).replace(hour=9, minute=0, second=0, microsecond=0)
_OTHER_USER = "someone-else"


@pytest.fixture
def app_db():
    from conftest import make_app_engine

    engine = make_app_engine()
    TestSession = sessionmaker(bind=engine)
    session = TestSession()
    session.add(UserRow(
        id=DEV_USER_ID, provider="local", provider_sub="dev",
        email="dev@localhost", display_name="Dev", approved=True,
    ))
    session.flush()
    session.add(UserPreferencesRow(user_id=DEV_USER_ID))
    session.commit()
    session.close()
    yield TestSession
    engine.dispose()


@pytest.fixture
def client(app_db, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JWT_SECRET", "test-secret")
    app = create_app()

    def _override_get_db():
        session = app_db()
        try:
            yield session
            session.commit()
        finally:
            session.close()

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[current_user_id] = lambda: DEV_USER_ID
    # raise_server_exceptions=False so an unhandled 500 surfaces as a response
    # to assert on, rather than bubbling out of the test as an exception.
    return TestClient(app, raise_server_exceptions=False)


def _seed_flight(app_db, *, owner: str = DEV_USER_ID, private: bool = False,
                 suffix: str = "ok") -> Flight:
    fid = "egtk_lsgs-" + hashlib.sha256(suffix.encode()).hexdigest()[:6]
    session = app_db()
    if owner != DEV_USER_ID and session.get(UserRow, owner) is None:
        # flights.user_id is an FK — the owner row must exist before insert.
        session.add(UserRow(
            id=owner, provider="local", provider_sub=owner,
            email=f"{owner}@localhost", display_name=owner, approved=True,
        ))
        session.flush()
    flight = Flight(
        id=fid, user_id=owner, route_name="egtk_lsgs",
        waypoints=["EGTK", "LSGS"], departure_time=_DEP, private=private,
        cruise_altitude_ft=8000, flight_ceiling_ft=18000,
        flight_duration_hours=4.5, created_at=_NOW - timedelta(days=1),
    )
    save_flight(session, flight, owner)
    session.commit()
    session.close()
    return flight


def _seed_pack(app_db, flight: Flight, *, owner: str = DEV_USER_ID) -> str:
    """Add a pack meta and return its ISO timestamp."""
    session = app_db()
    meta = BriefingPackMeta(
        flight_id=flight.id, fetch_timestamp=_NOW - timedelta(hours=1),
        days_out=2, has_gramet=False, has_skewt=False, has_digest=True,
        assessment="RED", assessment_reason="convective",
    )
    save_pack_meta(session, meta)
    session.commit()
    session.close()
    return meta.fetch_timestamp.isoformat()


def _pack_dir(flight: Flight, ts: str, *, owner: str = DEV_USER_ID) -> Path:
    d = Path(pack_dir_for(owner, flight.id, ts))
    d.mkdir(parents=True, exist_ok=True)
    return d


# A minimal route_advisories.json the shared shapers understand. The second
# advisory deliberately omits ``advisory_id`` (→ None) to exercise the
# None-filter on the "not found" 404 path.
_ADVISORIES = {
    "advisories": [
        {
            "advisory_id": "convective",
            "aggregate_status": "red",
            "aggregate_detail": "High CAPE along route",
            "per_model": [
                {"model": "gfs", "status": "red", "detail": "CAPE 2500",
                 "affected_pct": 40, "cross_check": {"note": "scheme quiet"}},
                {"model": "ecmwf", "status": "amber", "detail": "CAPE 1200",
                 "affected_pct": 15},
            ],
            "parameters_used": {"cape_threshold_jkg": 1000},
        },
        {"aggregate_status": "amber"},  # no advisory_id -> None in the available list
    ],
    "catalog": [
        {"id": "convective", "name": "Convection", "category": "thunderstorm",
         "description": "Convective activity along the route."},
    ],
}


# A minimal serialized RouteAlternates block, as it sits under the "alternates"
# key of briefing.json. Exercises the snapshot-extraction + shaper wiring.
_ALTERNATES = {
    "destination_icao": "LSGS",
    "destination_category": "MVFR",
    "destination_crosswind_kt": 12.0,
    "corridor_nm": 20.0,
    "radius_nm": 50.0,
    "candidates_evaluated": 40,
    "approach_filter_relaxed": False,
    "nearest_improving": [
        {"axis": "category", "icao": "LFLP", "distance_from_dest_nm": 18.0,
         "position": "before"},
    ],
    "alternates": [
        {"icao": "LFLP", "name": "Annecy", "lat": 45.9, "lon": 6.1,
         "distance_from_dest_nm": 18.0, "position": "before", "flight_category": "VFR",
         "best_approach_type": "RNP", "point_of_entry": True, "is_major": False,
         "dominates_destination": True,
         "faa": {"verdict": "likely", "source": "nwp"},
         "easa": {"verdict": "likely", "source": "nwp"}},
    ],
    "alternate_requirement": {
        "destination_icao": "LSGS",
        "faa": {"regime": "faa", "status": "not_required", "reason": "ok",
                "source": "nwp",
                "ceiling": {"label": "ceiling", "unit": "ft", "forecast": 1500.0,
                            "required_min": 600.0, "required_max": 600.0,
                            "verdict": "not_required"},
                "visibility": {"label": "visibility", "unit": "m", "forecast": 8000.0,
                               "required_min": 1600.0, "required_max": 1600.0,
                               "verdict": "not_required"}},
        "easa": {"regime": "easa", "status": "required", "reason": "low",
                 "source": "nwp",
                 "ceiling": {"label": "ceiling", "unit": "ft", "forecast": 900.0,
                             "required_min": 600.0, "required_max": 800.0,
                             "verdict": "required"},
                 "visibility": {"label": "visibility", "unit": "m", "forecast": 8000.0,
                                "required_min": 1600.0, "required_max": 3200.0,
                                "verdict": "required"}},
        "caveats": ["estimated minima"],
    },
}


def test_get_alternates_happy_path(client, app_db):
    flight = _seed_flight(app_db, suffix="alt")
    ts = _seed_pack(app_db, flight)
    pd = _pack_dir(flight, ts)
    (pd / "briefing.json").write_text(json.dumps({"alternates": _ALTERNATES}))

    resp = client.get(f"/agent/v1/flights/{flight.id}/alternates")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ready"
    assert body["flight_id"] == flight.id
    assert body["destination"]["icao"] == "LSGS"
    assert body["requirement"]["faa"]["status"] == "not_required"
    assert body["requirement"]["easa"]["status"] == "required"
    assert body["candidates"][0]["icao"] == "LFLP"
    assert body["candidates"][0]["point_of_entry"] is True
    # The weather-vs-operational caveat must ship in the payload.
    assert "operational" in body["note"].lower()
    assert body["web_url"].endswith(f"flight={flight.id}")


def test_get_alternates_none_when_not_computed(client, app_db):
    """A pack whose snapshot has no alternates returns a 200 'none' envelope."""
    flight = _seed_flight(app_db, suffix="altnone")
    ts = _seed_pack(app_db, flight)
    pd = _pack_dir(flight, ts)
    (pd / "briefing.json").write_text(json.dumps({"route": {"waypoints": []}}))

    resp = client.get(f"/agent/v1/flights/{flight.id}/alternates")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "none"


def test_get_alternates_404_for_private_other_user(client, app_db):
    """Ownership gate runs first — no leak of a private flight's alternates."""
    flight = _seed_flight(app_db, owner=_OTHER_USER, private=True, suffix="altleak")
    ts = _seed_pack(app_db, flight, owner=_OTHER_USER)
    pd = _pack_dir(flight, ts, owner=_OTHER_USER)
    (pd / "briefing.json").write_text(json.dumps({"alternates": _ALTERNATES}))

    resp = client.get(f"/agent/v1/flights/{flight.id}/alternates")
    assert resp.status_code == 404, resp.text


def test_get_briefing_includes_alternates_hook(client, app_db):
    """get_briefing carries the compact alternates hook (not the full list)."""
    flight = _seed_flight(app_db, suffix="althook")
    ts = _seed_pack(app_db, flight)
    pd = _pack_dir(flight, ts)
    (pd / "route_advisories.json").write_text(json.dumps(_ADVISORIES))
    (pd / "briefing.json").write_text(json.dumps({"alternates": _ALTERNATES}))

    resp = client.get(f"/agent/v1/flights/{flight.id}/briefing")
    assert resp.status_code == 200, resp.text
    hook = resp.json()["alternates"]
    assert hook["detail_tool"] == "get_alternates"
    assert hook["candidate_count"] == 1
    assert hook["alternate_required"] == {"faa": "not_required", "easa": "required"}
    assert "candidates" not in hook  # hook stays lean


def test_get_briefing_happy_path(client, app_db):
    flight = _seed_flight(app_db, suffix="happy")
    ts = _seed_pack(app_db, flight)
    pd = _pack_dir(flight, ts)
    (pd / "route_advisories.json").write_text(json.dumps(_ADVISORIES))
    (pd / "digest.json").write_text(json.dumps({"summary": "VFR with afternoon build-ups"}))

    resp = client.get(f"/agent/v1/flights/{flight.id}/briefing")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # Envelope + assessment passthrough.
    assert body["status"] in ("ready", "stale")
    assert body["assessment"] == "RED"
    assert body["flight_id"] == flight.id
    assert body["web_url"].endswith(f"flight={flight.id}")
    # Advisories went through the shared shaper (neutral cross-check hint flag,
    # not a valenced "disagreement" signal).
    conv = next(a for a in body["advisories"] if a["id"] == "convective")
    assert conv["status"] == "red"
    assert conv["cross_check_present"] is True
    assert conv["name"] == "Convection"
    assert body["digest"] == {"summary": "VFR with afternoon build-ups"}


def test_get_briefing_none_when_no_pack(client, app_db):
    """A flight with no pack returns a 200 'none' envelope, not an error."""
    flight = _seed_flight(app_db, suffix="nopack")
    resp = client.get(f"/agent/v1/flights/{flight.id}/briefing")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "none"
    assert body["flight_id"] == flight.id


def test_get_briefing_404_for_private_other_user(client, app_db):
    """The ownership gate runs first: a private flight owned by another user
    must 404 before any pack state is touched (the leak PR #282 fixed)."""
    flight = _seed_flight(app_db, owner=_OTHER_USER, private=True, suffix="leak")
    # Pack exists on disk for the real owner — must NOT be observable.
    ts = _seed_pack(app_db, flight, owner=_OTHER_USER)
    _pack_dir(flight, ts, owner=_OTHER_USER)

    resp = client.get(f"/agent/v1/flights/{flight.id}/briefing")
    assert resp.status_code == 404, resp.text


def test_get_digest_context_404_for_private_other_user(client, app_db):
    """Same gate on the specifically-flagged get_digest_context front-door."""
    flight = _seed_flight(app_db, owner=_OTHER_USER, private=True, suffix="leak2")
    resp = client.get(f"/agent/v1/flights/{flight.id}/digest-context")
    assert resp.status_code == 404, resp.text


def test_advisory_detail_unknown_id_is_404_not_500(client, app_db):
    """Requesting a missing advisory returns a clean 404 listing the available
    ids — and does NOT 500 even when an advisory dict has no advisory_id
    (the ", ".join(None) TypeError the review fixed)."""
    flight = _seed_flight(app_db, suffix="notfound")
    ts = _seed_pack(app_db, flight)
    pd = _pack_dir(flight, ts)
    (pd / "route_advisories.json").write_text(json.dumps(_ADVISORIES))

    resp = client.get(f"/agent/v1/flights/{flight.id}/advisories/does_not_exist")
    assert resp.status_code == 404, resp.text
    detail = resp.json()["detail"]
    # The real id is listed; the None-id advisory was filtered, not crashed on.
    assert "convective" in detail


def test_advisory_detail_injects_cross_check_guardrail(client, app_db):
    """The load-bearing CROSS_CHECK_NOTE guardrail is present at the agent
    endpoint, and a convective drill-down attaches the convective note."""
    flight = _seed_flight(app_db, suffix="detail")
    ts = _seed_pack(app_db, flight)
    pd = _pack_dir(flight, ts)
    (pd / "route_advisories.json").write_text(json.dumps(_ADVISORIES))
    # Empty analyses still exercises the convective enrichment wiring + note.
    (pd / "route_analyses.json").write_text(json.dumps({"analyses": []}))

    resp = client.get(f"/agent/v1/flights/{flight.id}/advisories/convective")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["advisory_id"] == "convective"
    assert body["aggregate_status"] == "red"
    assert body["name"] == "Convection"
    assert "downgrade signal" in body["cross_check_note"]
    assert "per_model" in body and len(body["per_model"]) == 2
    assert "convective_note" in body
    assert body["flight_id"] == flight.id


def test_list_flights_does_not_leak_query_sentinels(client, app_db):
    """The connector calls ``flights.list_all_flights`` directly, not via DI.

    Any ``Query()``-defaulted parameter that the call site forgets to pass binds
    to the ``fastapi.params.Query`` sentinel instead of its default. The
    sentinel is truthy, so it sails past ``if not q`` guards and only blows up
    deeper in — ``past_q`` reached ``parse_query`` and raised
    ``AttributeError: 'Query' object has no attribute 'split'``, taking down
    ``listFlights`` on every call (PR #547 review).

    This is the ``Depends()`` footgun from CLAUDE.md wearing a ``Query()`` hat.
    The endpoint had no test at all, which is why the regression shipped —
    so this guards the whole call, not just ``past_q``.
    """
    flight = _seed_flight(app_db, suffix="agent-list")

    resp = client.get("/agent/v1/flights")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    ids = [f["id"] for f in body["flights"]]
    assert flight.id in ids


def test_list_flights_returns_all_sections(client, app_db):
    """past_q must not be applied when the connector omits it.

    Guards the inverse mistake of the fix: passing something truthy (or letting
    a stray default through) would silently filter the connector's list.
    """
    _seed_flight(app_db, suffix="agent-list-a")
    _seed_flight(app_db, suffix="agent-list-b")

    resp = client.get("/agent/v1/flights")

    assert resp.status_code == 200, resp.text
    assert len(resp.json()["flights"]) == 2


# --- Flight-day live block (#641) -------------------------------------------


def _commit_live(flight: Flight, ts: str) -> None:
    """Write a live layer for the pack with one new SIGMET at the destination."""
    from weatherbrief.models.observations import RouteSigmets, SigmetAlongRoute
    from weatherbrief.tasks.live_layer import commit_live_update

    pd = _pack_dir(flight, ts)
    briefing = {
        "route": {
            "name": "zz",
            "waypoints": [
                {"icao": "EGTK", "name": "Dep", "lat": 51.8, "lon": -1.3},
                {"icao": "LSGS", "name": "Dest", "lat": 46.2, "lon": 7.3},
            ],
            "cruise_altitude_ft": 8000, "flight_duration_hours": 4.5,
        },
        "departure_time": _DEP.isoformat(),
        "route_sigmets": RouteSigmets(corridor_nm=30.0, fetch_time=_NOW).model_dump(mode="json"),
    }
    (pd / "briefing.json").write_text(json.dumps(briefing))
    sig = SigmetAlongRoute(
        fir_id="LSAS", hazard="TS", qualifier="EMBD", raw_text="LSAS SIGMET 2 VALID",
        valid_from=_NOW, valid_to=_NOW + timedelta(hours=4),
        coords=[(7.0, 46.0), (7.6, 46.0), (7.6, 46.5), (7.0, 46.5)],
        enroute_distance_from_nm=380.0, enroute_distance_to_nm=420.0,
    )
    layer = commit_live_update(
        pd, briefing_data=briefing, observations=None,
        sigmets=RouteSigmets(corridor_nm=30.0, fetch_time=_NOW, sigmets=[sig]),
        observed=None, started_at=_NOW, pack_timestamp=ts, flight_id=flight.id, now=_NOW,
    )
    assert layer is not None


def test_get_briefing_live_is_null_without_a_layer(client, app_db):
    flight = _seed_flight(app_db, suffix="nolive")
    _pack_dir(flight, _seed_pack(app_db, flight))
    resp = client.get(f"/agent/v1/flights/{flight.id}/briefing")
    assert resp.status_code == 200, resp.text
    assert "live" in resp.json() and resp.json()["live"] is None


def test_get_briefing_carries_live_block(client, app_db):
    flight = _seed_flight(app_db, suffix="live")
    ts = _seed_pack(app_db, flight)
    _commit_live(flight, ts)

    resp = client.get(f"/agent/v1/flights/{flight.id}/briefing")
    assert resp.status_code == 200, resp.text
    live = resp.json()["live"]
    assert live["alert_count"] == 1
    assert live["changes"][0]["kind"] == "sigmet_issued"
    assert live["changes"][0]["tier"] == "alert"
    assert live["sigmets"][0]["label"] == "LSAS 2: EMBD TS"
    assert "coords" not in live["sigmets"][0]
    assert "digest" in live["note"]


def test_live_summary_endpoint_matches_agent_block(client, app_db):
    """The MCP server reads the same helper through /api/.../live/summary."""
    flight = _seed_flight(app_db, suffix="livesum")
    ts = _seed_pack(app_db, flight)

    resp = client.get(f"/api/flights/{flight.id}/live/summary")
    assert resp.status_code == 200, resp.text
    assert resp.json()["live"] is None

    _commit_live(flight, ts)
    api_live = client.get(f"/api/flights/{flight.id}/live/summary").json()["live"]
    agent_live = client.get(f"/agent/v1/flights/{flight.id}/briefing").json()["live"]
    assert api_live == agent_live
    assert api_live["changes"][0]["kind"] == "sigmet_issued"

    # Pinned to an explicit pack (what the MCP server sends).
    pinned = client.get(f"/api/flights/{flight.id}/live/summary", params={"pack_timestamp": ts}).json()
    assert pinned["pack_timestamp"] == ts
    assert pinned["live"] == api_live
    # An unknown pack is "no live", never a 500.
    missing = client.get(
        f"/api/flights/{flight.id}/live/summary", params={"pack_timestamp": "2020-01-01T00:00:00+00:00"}
    )
    assert missing.status_code == 200 and missing.json()["live"] is None


def test_live_summary_endpoint_404_for_private_other_user(client, app_db):
    flight = _seed_flight(app_db, owner=_OTHER_USER, private=True, suffix="livepriv")
    _seed_pack(app_db, flight, owner=_OTHER_USER)
    resp = client.get(f"/api/flights/{flight.id}/live/summary")
    assert resp.status_code == 404


def test_agent_operation_descriptions_fit_gpt_limit(client):
    """Custom GPT Actions truncate descriptions past 300 chars."""
    schema = client.get("/agent/v1/openapi.json").json()
    for path in schema["paths"].values():
        for op in path.values():
            assert len(op.get("description", "")) <= 300, (op["operationId"], len(op["description"]))


# ---------------------------------------------------------------------------
# createFlight: one route string, interpreted in-process (#749, mirrors the
# MCP cases in test_mcp_create_flight.py)
# ---------------------------------------------------------------------------

@pytest.fixture
def create_env(client, monkeypatch):
    """Real RouteResolver over the mock airport set; briefing refresh stubbed."""
    from airport_mocks import TEST_AIRPORTS, mock_model

    from weatherbrief.api import packs as packs_api

    monkeypatch.setattr(
        "weatherbrief.airports._load_airport_model",
        lambda *a, **k: mock_model(TEST_AIRPORTS),
    )
    client.app.state.db_path = "/fake/db"
    refresh_calls: list[str] = []

    async def _fake_refresh(*, flight_id, **kwargs):
        refresh_calls.append(flight_id)
        return {"status": "processing"}

    monkeypatch.setattr(packs_api, "refresh_briefing", _fake_refresh)
    return refresh_calls


def _create(client, route: str):
    return client.post("/agent/v1/flights", json={
        "route": route,
        "departure_time": _DEP.isoformat(),
        "flight_duration_hours": 1.5,
    })


def _stored(app_db, flight_id: str) -> Flight:
    from weatherbrief.storage.flights import load_flight

    session = app_db()
    try:
        return load_flight(session, flight_id)
    finally:
        session.close()


def test_create_flight_from_route_string(client, app_db, create_env):
    resp = _create(client, "EGTK DCT LFPB")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["flight"]["waypoints"] == ["EGTK", "LFPB"]
    assert data["route"] == {"interpreted": ["EGTK", "LFPB"], "skipped": [], "off_route": []}
    assert "warning" not in data
    assert data["briefing"]["status"] == "processing"
    assert create_env == [data["flight"]["id"]]

    stored = _stored(app_db, data["flight"]["id"])
    assert stored.waypoints == ["EGTK", "LFPB"]
    assert stored.raw_route == "EGTK DCT LFPB"


def test_create_flight_reports_dropped_points(client, app_db, create_env):
    """Unknown (skipped) and off-leg (off_route) points are listed and warned."""
    resp = _create(client, "EGBJ ZZQX 4629N01541E LFOV")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["flight"]["waypoints"] == ["EGBJ", "LFOV"]
    assert data["route"]["skipped"] == ["ZZQX"]
    assert data["route"]["off_route"] == ["4629N01541E"]
    assert "ZZQX" in data["warning"] and "4629N01541E" in data["warning"]


def test_create_flight_unresolvable_route_creates_nothing(client, app_db, create_env):
    resp = _create(client, "EGTK ZZQX")
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["route"]["interpreted"] == ["EGTK"]
    assert detail["route"]["skipped"] == ["ZZQX"]
    assert "departure and a destination" in detail["error"]
    assert create_env == []
    assert client.get("/agent/v1/flights").json()["flights"] == []


def test_create_flight_bad_departure_time_is_422_not_500(client, app_db, create_env):
    resp = client.post("/agent/v1/flights", json={
        "route": "EGTK LFPB",
        "departure_time": "tomorrow morning",
        "flight_duration_hours": 1.5,
    })
    assert resp.status_code == 422, resp.text
    assert create_env == []


def test_create_flight_schema_takes_route_not_waypoints(client):
    """The GPT Action contract: one ``route`` string (re-import after changing)."""
    schema = client.get("/agent/v1/openapi.json").json()
    props = schema["components"]["schemas"]["CreateFlightInput"]["properties"]
    assert "route" in props and "waypoints" not in props
    assert props["route"]["maxLength"] == 2000


def test_create_flight_stores_description(client, app_db, create_env):
    resp = client.post("/agent/v1/flights", json={
        "route": "EGTK DCT LFPB",
        "departure_time": _DEP.isoformat(),
        "flight_duration_hours": 1.5,
        "description": "Family visit",
    })
    assert resp.status_code == 200, resp.text
    assert _stored(app_db, resp.json()["flight"]["id"]).description == "Family visit"


def test_create_flight_beyond_horizon_is_pending_not_refreshed(
    client, app_db, create_env, monkeypatch,
):
    """Mirrors MCP: a pending-coverage flight reports when briefing starts."""
    from weatherbrief.api import flights as flights_api

    monkeypatch.setattr(flights_api, "_compute_coverage", lambda dep: flights_api.CoveragePending(
        available_date="2099-01-01", full_briefing_date="2099-01-03", days_until_available=9,
    ))
    resp = _create(client, "EGTK DCT LFPB")
    assert resp.status_code == 200, resp.text
    briefing = resp.json()["briefing"]
    assert briefing["status"] == "pending_coverage"
    assert briefing["available_date"] == "2099-01-01"
    assert briefing["full_briefing_date"] == "2099-01-03"
    assert create_env == []


def test_create_flight_reuses_the_pilots_matching_flight(client, app_db, create_env):
    """#1103: the GPT re-creating the same trip gets the existing flight back."""
    first = _create(client, "EGTK DCT LFPB").json()
    again = client.post("/agent/v1/flights", json={
        "route": "EGTK DCT LFPB",
        "departure_time": (_DEP + timedelta(minutes=10)).isoformat(),
        "flight_duration_hours": 1.2,
    }).json()
    assert first["reused"] is False
    assert again["reused"] is True
    assert again["flight"]["id"] == first["flight"]["id"]
    assert "already had this flight" in again["note"]
    assert len(client.get("/agent/v1/flights").json()["flights"]) == 1


def test_refresh_already_fresh_tells_the_gpt_what_to_do(client, app_db, monkeypatch):
    from weatherbrief.api import packs as packs_api

    flight = _seed_flight(app_db)

    async def _fresh(*, flight_id, **kwargs):
        return packs_api.RefreshAccepted(
            status="already_fresh", flight_id=flight_id,
            message="only 1 of 2 covering models updated",
        )

    monkeypatch.setattr(packs_api, "refresh_briefing", _fresh)
    data = client.post(f"/agent/v1/flights/{flight.id}/briefing/refresh").json()
    assert data["status"] == "already_fresh"
    assert "Do not create a new flight" in data["message"]


# --- Debrief replay and recap (#711) -------------------------------------------


def _seed_pack_at(app_db, flight: Flight, fetched: datetime) -> str:
    session = app_db()
    meta = BriefingPackMeta(
        flight_id=flight.id, fetch_timestamp=fetched, days_out=1,
        has_gramet=False, has_skewt=False, has_digest=True, assessment="GREEN",
    )
    save_pack_meta(session, meta)
    session.commit()
    session.close()
    return meta.fetch_timestamp.isoformat()


def _lane(pack_dir: Path, status: str) -> None:
    (pack_dir / "forecast_lane.json").write_text(json.dumps({
        "v": 1, "route_nm": 400.0, "models": ["gfs"], "aggregation": "worst",
        "advisories": [{"advisory_id": "icing", "aggregate_status": status, "representative_model": "gfs",
                        "per_model": [{"model": "gfs", "status": status, "ribbon": [[0, 400, status]]}]}],
    }))


def test_live_ticks_and_live_at(client, app_db):
    flight = _seed_flight(app_db, suffix="ticks")
    ts = _seed_pack(app_db, flight)

    assert client.get(f"/api/flights/{flight.id}/live/ticks").json()["ticks"] == []
    _commit_live(flight, ts)

    ticks = client.get(f"/api/flights/{flight.id}/live/ticks").json()["ticks"]
    assert len(ticks) == 1 and ticks[0]["pack_timestamp"] == ts
    resp = client.get(f"/api/flights/{flight.id}/live/at", params={"tick": ticks[0]["tick_at"]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    from weatherbrief.tasks.live_layer import load_live

    live = load_live(_pack_dir(flight, ts).parent).model_dump(mode="json")
    for key in ("route_sigmets", "glance", "ribbon", "storms", "live_updated_at"):
        assert body[key] == live[key], key
    assert body["changes"]["changes"][0]["message"] == live["changes"]["changes"][0]["message"]
    assert datetime.fromisoformat(body["tick_at"]) == datetime.fromisoformat(ticks[0]["tick_at"])

    before = (_NOW - timedelta(hours=2)).isoformat()
    assert client.get(f"/api/flights/{flight.id}/live/at", params={"tick": before}).status_code == 404


def test_live_ticks_segments_for_the_grid(client, app_db):
    """#769: ``segments=1`` adds each tick's radar lane; without it the tick
    rows stay small (the chips row reads them on every poll)."""
    flight = _seed_flight(app_db, suffix="tickseg")
    ts = _seed_pack(app_db, flight)
    _commit_live(flight, ts)
    plain = client.get(f"/api/flights/{flight.id}/live/ticks").json()["ticks"]
    assert plain[0]["segments"] is None
    ticks = client.get(f"/api/flights/{flight.id}/live/ticks", params={"segments": 1}).json()["ticks"]
    from weatherbrief.tasks.live_layer import load_live

    ribbon = load_live(_pack_dir(flight, ts).parent).ribbon
    assert len(ticks[0]["segments"]) == len(ribbon.segments)
    assert set(ticks[0]["segments"][0]) == {"from_nm", "to_nm", "radar_status", "radar_max_dbz", "lightning"}


def test_replay_endpoints_follow_flight_visibility(client, app_db):
    flight = _seed_flight(app_db, owner=_OTHER_USER, private=True, suffix="tickspriv")
    _seed_pack(app_db, flight, owner=_OTHER_USER)
    for path in ("live/ticks", "recap", "recap/summary"):
        assert client.get(f"/api/flights/{flight.id}/{path}").status_code == 404, path
    resp = client.get(f"/api/flights/{flight.id}/live/at", params={"tick": _NOW.isoformat()})
    assert resp.status_code == 404


def test_recap_pack_picker_and_stripped_pack(client, app_db):
    flight = _seed_flight(app_db, suffix="recap")
    old = _seed_pack_at(app_db, flight, _NOW - timedelta(hours=20))
    new = _seed_pack(app_db, flight)
    after = _seed_pack_at(app_db, flight, _DEP + timedelta(minutes=30))
    _commit_live(flight, new)
    _lane(_pack_dir(flight, old), "red")
    _lane(_pack_dir(flight, new), "green")
    # The older pack as T1 leaves it: no cross-section, no forecasts.
    assert not (_pack_dir(flight, old) / "cross_section.json").exists()
    briefing = json.loads((_pack_dir(flight, new) / "briefing.json").read_text())
    (_pack_dir(flight, after) / "briefing.json").write_text(json.dumps(briefing))

    recap = client.get(f"/api/flights/{flight.id}/recap").json()
    assert recap["status"] == "ok" and recap["time_base"] == "planned"
    assert recap["cancelled"] is False
    # Default: the newest pack before departure, not the one after it.
    assert recap["forecast"]["pack_timestamp"] == new and recap["forecast"]["chosen_by"] == "default"
    assert recap["forecast"]["planned_departure"] == _DEP.isoformat()
    assert recap["forecast"]["advisories"][0]["aggregate_status"] == "green"
    assert set(recap["packs"]) == {old, new, after}
    # #769: the typed response keeps the base ribbon's scales for the client.
    assert recap["segment_nm"] is not None and "weather_corridor_nm" in recap
    assert recap["segments"] and recap["segments"][0]["status"] in {
        "observed", "not_reached", "before_recording", "untimed"}

    picked = client.get(f"/api/flights/{flight.id}/recap", params={"pack": old}).json()
    assert picked["forecast"]["pack_timestamp"] == old and picked["forecast"]["chosen_by"] == "request"
    assert picked["forecast"]["advisories"][0]["aggregate_status"] == "red"
    assert picked["segments"] == recap["segments"]

    missing = client.get(f"/api/flights/{flight.id}/recap", params={"pack": "2020-01-01T00:00:00+00:00"})
    assert missing.status_code == 404

    # A lane file the model cannot read drops the forecast row, not the recap.
    (_pack_dir(flight, old) / "forecast_lane.json").write_text(json.dumps({
        "v": 9, "advisories": [{"advisory_id": "icing", "per_model": [{"model": "gfs", "ribbon": [["x"]]}]}],
    }))
    bad = client.get(f"/api/flights/{flight.id}/recap", params={"pack": old})
    assert bad.status_code == 200 and bad.json()["forecast"] is None
    assert bad.json()["segments"] == recap["segments"]


def test_recap_of_cancelled_flight_is_planned(client, app_db):
    from weatherbrief.debriefs.taxonomy import Decision
    from weatherbrief.storage.debriefs import upsert_debrief

    flight = _seed_flight(app_db, suffix="recapcnl")
    ts = _seed_pack(app_db, flight)
    _commit_live(flight, ts)
    session = app_db()
    upsert_debrief(session, flight_id=flight.id, decision=Decision.CANCELLED)
    session.commit()
    session.close()

    recap = client.get(f"/api/flights/{flight.id}/recap").json()
    assert recap["cancelled"] is True and recap["time_base"] == "planned"


def test_recap_without_recording_says_so(client, app_db):
    flight = _seed_flight(app_db, suffix="recapnone")
    _pack_dir(flight, _seed_pack(app_db, flight))
    recap = client.get(f"/api/flights/{flight.id}/recap").json()
    assert recap["status"] == "no_live_window"
    assert recap["segments"] == [] and "No observations recorded" in recap["message"]
    # Agents get nothing rather than an empty "clear".
    assert client.get(f"/api/flights/{flight.id}/recap/summary").json()["recap"] is None
    assert client.get(f"/agent/v1/flights/{flight.id}/briefing").json()["recap"] is None


def test_recap_capped_and_no_packs(client, app_db, monkeypatch):
    from weatherbrief.tasks import live_snapshots

    flight = _seed_flight(app_db, suffix="recapcap")
    # No packs: the same "no observations" answer as /recap/summary, not a 404.
    empty = client.get(f"/api/flights/{flight.id}/recap")
    assert empty.status_code == 200 and empty.json()["status"] == "no_live_window"

    ts = _seed_pack(app_db, flight)
    _commit_live(flight, ts)
    assert client.get(f"/api/flights/{flight.id}/recap").json()["capped"] is False
    monkeypatch.setattr(live_snapshots, "SNAPSHOT_MAX_BYTES", 1)
    recap = client.get(f"/api/flights/{flight.id}/recap").json()
    assert recap["capped"] is True and "size cap" in recap["message"]


def _set_position_sharing(app_db, flight_id: str, sharing: str) -> None:
    from weatherbrief.db.models import FlightRow

    session = app_db()
    session.get(FlightRow, flight_id).position_sharing = sharing
    session.commit()
    session.close()


def test_recap_hidden_from_viewer_when_owner_shares_no_progress(client, app_db):
    flight = _seed_flight(app_db, owner=_OTHER_USER, suffix="recapnone")
    _seed_pack(app_db, flight, owner=_OTHER_USER)
    _set_position_sharing(app_db, flight.id, "none")

    recap = client.get(f"/api/flights/{flight.id}/recap")
    assert recap.status_code == 200
    body = recap.json()
    assert body["status"] == "not_shared"
    assert body["departed_at"] is None and body["segments"] == []
    assert client.get(f"/api/flights/{flight.id}/recap/summary").json()["recap"] is None


def test_recap_served_to_viewer_with_along_route_sharing(client, app_db):
    flight = _seed_flight(app_db, owner=_OTHER_USER, suffix="recapalong")
    _seed_pack(app_db, flight, owner=_OTHER_USER)
    _set_position_sharing(app_db, flight.id, "along_route")
    assert client.get(f"/api/flights/{flight.id}/recap").json()["status"] != "not_shared"
