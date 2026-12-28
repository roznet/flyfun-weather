"""Per-user limits, the daily LLM budget, and the flight-ID format.

See ``weatherbrief.api.limits`` and designs/multi-user-deployment.md →
"Per-user limits".
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from flyfun_common.db import DEV_USER_ID, current_user_id, get_db
from flyfun_common.db.models import CostLedgerRow, UserPreferencesRow, UserRow
from weatherbrief.api import limits
from weatherbrief.api.app import create_app
from weatherbrief.db.models import (
    BriefingRefreshJobRow,
    DeviceTokenRow,
    FlightProfileRow,
    FlightRow,
    FlightTripRow,
)
from weatherbrief.models import BriefingPackMeta, Flight
from weatherbrief.storage.flights import save_flight, save_pack_meta

_NOW = datetime.now(timezone.utc)
OTHER_USER = "other-user"


@pytest.fixture
def app_db():
    from conftest import make_app_engine

    engine = make_app_engine()
    Session = sessionmaker(bind=engine)
    s = Session()
    s.add(UserRow(
        id=DEV_USER_ID, provider="local", provider_sub="dev",
        email="pilot@example.com", display_name="Pilot", approved=True,
    ))
    s.add(UserRow(
        id=OTHER_USER, provider="local", provider_sub="other",
        email="other@example.com", display_name="Other", approved=True,
    ))
    s.flush()
    s.add(UserPreferencesRow(user_id=DEV_USER_ID))
    s.add(UserPreferencesRow(user_id=OTHER_USER))
    s.commit()
    s.close()
    yield Session
    engine.dispose()


@pytest.fixture
def client(app_db, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JWT_SECRET", "test")
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)
    app = create_app()

    def _override_get_db():
        s = app_db()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[current_user_id] = lambda: DEV_USER_ID
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def as_admin(monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "pilot@example.com")


def _flight(
    session, *, user=DEV_USER_ID, days=3, fid=None, route="egtf_lfat",
    created_days_ago=1.0, auto_refresh=False, private=False,
) -> Flight:
    dep = (_NOW + timedelta(days=days)).replace(minute=0, second=0, microsecond=0)
    flight = Flight(
        id=fid or f"{route}-{dep:%Y-%m-%d}-{abs(hash((user, days, route, fid))) % 0xFFFF:04x}",
        user_id=user, route_name=route, waypoints=["EGTF", "LFAT"],
        departure_time=dep, created_at=_NOW - timedelta(days=created_days_ago),
        auto_refresh=auto_refresh, private=private,
    )
    save_flight(session, flight, user)
    session.commit()
    return flight


def _create_body(days=3, hour=9, alt=None, route="egtf_lfat"):
    dep = (_NOW + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)
    body = {"waypoints": ["EGTF", "LFAT"], "route_name": route, "departure_time": dep.isoformat()}
    if alt is not None:
        body["cruise_altitude_ft"] = alt
    return body


# ---------------------------------------------------------------------------
# Flight IDs
# ---------------------------------------------------------------------------


class TestFlightIds:
    def test_new_id_has_a_long_random_suffix(self, client):
        a = client.post("/api/flights", json=_create_body(alt=6000)).json()["id"]
        b = client.post("/api/flights", json=_create_body(alt=7000)).json()["id"]
        pattern = re.compile(r"^egtf_lfat-\d{4}-\d{2}-\d{2}-[0-9a-f]{16}$")
        assert pattern.match(a) and pattern.match(b)
        assert a != b

    def test_prefix_is_origin_and_destination_only(self, client):
        body = _create_body(route="egtf_lfoz_lsgs")
        body["waypoints"] = ["EGTF", "LFOZ", "LSGS"]
        resp = client.post("/api/flights", json=body)
        assert resp.status_code == 201, resp.text
        dep = datetime.fromisoformat(body["departure_time"])
        assert re.match(rf"^egtf_lsgs-{dep:%Y-%m-%d}-[0-9a-f]{{16}}$", resp.json()["id"])
        assert resp.json()["route_name"] == "egtf_lfoz_lsgs"

    def test_move_takes_the_new_origin_and_destination(self, client):
        created = client.post("/api/flights", json=_create_body()).json()
        new_dep = datetime.fromisoformat(created["departure_time"]) + timedelta(days=1)
        moved = client.post(
            f"/api/flights/{created['id']}/move",
            json={"waypoints": ["LFAT", "LFOZ", "EGTF"], "departure_time": new_dep.isoformat()},
        )
        assert moved.status_code == 200, moved.text
        assert re.match(rf"^lfat_egtf-{new_dep:%Y-%m-%d}-[0-9a-f]{{16}}$", moved.json()["id"])

    def test_no_waypoints_falls_back_to_route_name(self):
        from weatherbrief.api.flights import _new_flight_id

        fid = _new_flight_id(waypoints=[], route_name="my/trip", departure_time=_NOW)
        assert re.match(rf"^my_trip-{_NOW:%Y-%m-%d}-[0-9a-f]{{16}}$", fid)

    def test_same_parameters_are_still_a_duplicate(self, client):
        assert client.post("/api/flights", json=_create_body()).status_code == 201
        resp = client.post("/api/flights", json=_create_body())
        assert resp.status_code == 409

    def test_duplicate_of_a_legacy_id_flight_is_detected(self, client, app_db):
        s = app_db()
        dep = (_NOW + timedelta(days=3)).replace(hour=9, minute=0, second=0, microsecond=0)
        save_flight(s, Flight(
            id=f"egtf_lfat-{dep:%Y-%m-%d}-ab12", user_id=DEV_USER_ID, route_name="egtf_lfat",
            waypoints=["EGTF", "LFAT"], departure_time=dep, created_at=_NOW,
        ), DEV_USER_ID)
        s.commit()
        s.close()
        resp = client.post("/api/flights", json=_create_body())
        assert resp.status_code == 409
        assert "-ab12" in resp.json()["detail"]

    def test_legacy_id_keeps_working(self, client, app_db):
        s = app_db()
        legacy = _flight(s, fid="egtf_lfat-2026-12-20-9f3c")
        s.close()
        assert client.get(f"/api/flights/{legacy.id}").status_code == 200
        moved = client.post(
            f"/api/flights/{legacy.id}/move",
            json={"departure_time": (legacy.departure_time + timedelta(days=1)).isoformat()},
        )
        assert moved.status_code == 200, moved.text
        assert re.search(r"-[0-9a-f]{16}$", moved.json()["id"])
        assert client.get(f"/api/flights/{legacy.id}").status_code == 404

    def test_move_without_change_is_refused(self, client):
        created = client.post("/api/flights", json=_create_body()).json()
        resp = client.post(f"/api/flights/{created['id']}/move", json={})
        assert resp.status_code == 422

    def test_long_route_name_gives_a_bounded_id(self, client):
        from weatherbrief.api.flights import FLIGHT_ID_ROUTE_MAX

        body = _create_body(route="x" * 250)
        resp = client.post("/api/flights", json=body)
        assert resp.status_code == 201, resp.text
        fid = resp.json()["id"]
        assert len(fid) <= FLIGHT_ID_ROUTE_MAX + 1 + 10 + 1 + 16
        assert client.get(f"/api/flights/{fid}").status_code == 200

    def test_longest_valid_route_fits_the_column(self, client):
        """32 DMS coordinates (2026-12-28: 17 of them failed on MySQL with a 500)."""
        from weatherbrief.api.flights import MAX_ROUTE_WAYPOINTS, ROUTE_NAME_MAX
        from weatherbrief.api.validation import is_valid_waypoint
        from weatherbrief.db.models import FlightRow

        coords = [f"47{i:02d}24N0094500E" for i in range(MAX_ROUTE_WAYPOINTS)]
        assert all(is_valid_waypoint(c) for c in coords)
        expected = "_".join(coords).lower()
        # SQLite does not enforce the width, so compare with the declared one.
        assert len(expected) <= ROUTE_NAME_MAX == FlightRow.route_name.type.length

        body = _create_body()
        del body["route_name"]
        body["waypoints"] = coords
        created = client.post("/api/flights", json=body)
        assert created.status_code == 201, created.text
        assert created.json()["route_name"] == expected
        # Same route except one point near the end: a different flight, not a 409.
        body["waypoints"] = [*coords[:-2], "480000N0100000E", coords[-1]]
        assert client.post("/api/flights", json=body).status_code == 201

    def test_overlong_derived_name_is_a_422(self):
        """The backstop behind waypoint validation: a refusal, never a cut name."""
        from fastapi import HTTPException

        from weatherbrief.api.flights import _route_name_from_waypoints

        with pytest.raises(HTTPException) as exc:
            _route_name_from_waypoints(["X" * 300, "Y" * 300])
        assert exc.value.status_code == 422


# ---------------------------------------------------------------------------
# Flights
# ---------------------------------------------------------------------------


class TestFlightCaps:
    def test_upcoming_flight_cap(self, client, app_db, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_FUTURE_FLIGHTS", "2")
        s = app_db()
        _flight(s, days=2, route="a_b")
        _flight(s, days=4, route="c_d")
        _flight(s, days=-10, route="e_f")  # history never counts
        s.close()
        resp = client.post("/api/flights", json=_create_body())
        assert resp.status_code == 429
        assert "upcoming flights" in resp.json()["detail"]

    def test_daily_creation_cap(self, client, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_FLIGHTS_PER_DAY", "2")
        assert client.post("/api/flights", json=_create_body(alt=5000)).status_code == 201
        assert client.post("/api/flights", json=_create_body(alt=6000)).status_code == 201
        resp = client.post("/api/flights", json=_create_body(alt=7000))
        assert resp.status_code == 429
        assert "today" in resp.json()["detail"]

    def test_flights_created_on_earlier_days_do_not_count(self, client, app_db, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_FLIGHTS_PER_DAY", "1")
        s = app_db()
        _flight(s, route="a_b", created_days_ago=2)
        s.close()
        assert client.post("/api/flights", json=_create_body()).status_code == 201

    def test_admin_is_exempt(self, client, as_admin, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_FLIGHTS_PER_DAY", "1")
        assert client.post("/api/flights", json=_create_body(alt=5000)).status_code == 201
        assert client.post("/api/flights", json=_create_body(alt=6000)).status_code == 201

    def test_zero_disables_a_limit(self, client, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_FLIGHTS_PER_DAY", "0")
        monkeypatch.setenv("WB_LIMIT_FUTURE_FLIGHTS", "0")
        for alt in (5000, 6000, 7000):
            assert client.post("/api/flights", json=_create_body(alt=alt)).status_code == 201


class TestAutoRefreshCap:
    def test_enabling_past_the_cap_is_refused(self, client, app_db, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_AUTO_REFRESH_FLIGHTS", "1")
        s = app_db()
        _flight(s, route="a_b", auto_refresh=True)
        other = _flight(s, route="c_d")
        past = _flight(s, route="e_f", days=-3, auto_refresh=True)  # not counted
        s.close()
        resp = client.patch(f"/api/flights/{other.id}/auto-refresh", json={"auto_refresh": True})
        assert resp.status_code == 429
        assert "Auto-refresh is limited" in resp.json()["detail"]
        # Turning it off, or re-sending "on" for one already on, is never refused.
        assert client.patch(f"/api/flights/{other.id}/auto-refresh", json={"auto_refresh": False}).status_code == 200
        assert past.id

    def test_trip_auto_refresh_counts_its_upcoming_legs(self, client, app_db, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_AUTO_REFRESH_FLIGHTS", "2")
        s = app_db()
        legs = [_flight(s, route=f"r{i}_x", days=2 + i) for i in range(3)]
        s.close()
        trip = client.post("/api/trips", json={"flight_ids": [f.id for f in legs]}).json()
        resp = client.patch(f"/api/trips/{trip['id']}", json={"auto_refresh": True})
        assert resp.status_code == 429

    def test_admin_is_exempt(self, client, app_db, as_admin, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_AUTO_REFRESH_FLIGHTS", "1")
        s = app_db()
        _flight(s, route="a_b", auto_refresh=True)
        other = _flight(s, route="c_d")
        s.close()
        resp = client.patch(f"/api/flights/{other.id}/auto-refresh", json={"auto_refresh": True})
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Profiles, trips, devices
# ---------------------------------------------------------------------------


class TestProfileAndTripCaps:
    def test_profile_cap(self, client, app_db, monkeypatch):
        s = app_db()
        existing = s.query(FlightProfileRow).filter_by(user_id=DEV_USER_ID).count()
        s.close()
        monkeypatch.setenv("WB_LIMIT_PROFILES", str(existing + 1))
        assert client.post("/api/user/profiles", json={"name": "One"}).status_code == 201
        resp = client.post("/api/user/profiles", json={"name": "Two"})
        assert resp.status_code == 429
        assert "profiles" in resp.json()["detail"]

    def test_profile_cap_admin_exempt(self, client, app_db, as_admin, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_PROFILES", "1")
        assert client.post("/api/user/profiles", json={"name": "One"}).status_code == 201
        assert client.post("/api/user/profiles", json={"name": "Two"}).status_code == 201

    def test_trip_cap(self, client, app_db, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_TRIPS", "1")
        s = app_db()
        a = _flight(s, route="a_b")
        b = _flight(s, route="c_d")
        s.close()
        assert client.post("/api/trips", json={"flight_ids": [a.id]}).status_code == 201
        resp = client.post("/api/trips", json={"flight_ids": [b.id]})
        assert resp.status_code == 429
        assert "trips" in resp.json()["detail"]


class TestPushDeviceCap:
    def test_oldest_device_makes_way(self, client, app_db, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_PUSH_DEVICES", "2")
        tokens = [f"{i:x}" * 64 for i in range(1, 4)]
        for t in tokens:
            assert client.post("/api/devices", json={"token": t}).status_code == 204
        s = app_db()
        kept = {r.token for r in s.query(DeviceTokenRow).filter_by(user_id=DEV_USER_ID)}
        s.close()
        assert kept == {tokens[1], tokens[2]}

    def test_reregistering_does_not_drop_anything(self, client, app_db, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_PUSH_DEVICES", "2")
        tokens = [f"{i:x}" * 64 for i in range(1, 3)]
        for t in tokens + tokens:
            client.post("/api/devices", json={"token": t})
        s = app_db()
        assert s.query(DeviceTokenRow).filter_by(user_id=DEV_USER_ID).count() == 2
        s.close()


# ---------------------------------------------------------------------------
# Refresh runs
# ---------------------------------------------------------------------------


def _job(session, flight_id, *, user=DEV_USER_ID, status="succeeded", hours_ago=1.0):
    session.add(BriefingRefreshJobRow(
        flight_id=flight_id, user_id=user, status=status, triggered_by="user",
        created_at=_NOW - timedelta(hours=hours_ago),
    ))
    session.commit()


class TestRefreshQuota:
    @pytest.fixture(autouse=True)
    def _prod(self, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.delenv("ADMIN_EMAILS", raising=False)

    def test_counts_runs_reserved_today(self, app_db, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_REFRESHES_PER_DAY", "3")
        s = app_db()
        _job(s, "f1", status="succeeded")
        _job(s, "f2", status="failed")  # a failed run still counts
        assert limits.refresh_quota_message(s, DEV_USER_ID, "f3") is None
        _job(s, "f3", status="queued")  # reserved before it runs
        assert "today's 3 briefing refreshes" in limits.refresh_quota_message(s, DEV_USER_ID, "f4")
        s.close()

    def test_skipped_runs_and_earlier_days_are_free(self, app_db, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_REFRESHES_PER_DAY", "1")
        s = app_db()
        _job(s, "f1", status="skipped")
        _job(s, "f1", hours_ago=30)
        _job(s, "f1", user=OTHER_USER)
        assert limits.refresh_quota_message(s, DEV_USER_ID, "f1") is None
        s.close()

    def test_per_flight_cap(self, app_db, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_REFRESHES_PER_FLIGHT_PER_DAY", "2")
        s = app_db()
        _job(s, "f1")
        _job(s, "f1", user=OTHER_USER)
        assert "This flight" in limits.refresh_quota_message(s, DEV_USER_ID, "f1")
        assert limits.refresh_quota_message(s, DEV_USER_ID, "f2") is None
        s.close()

    def test_admin_is_exempt(self, app_db, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_REFRESHES_PER_DAY", "1")
        monkeypatch.setenv("ADMIN_EMAILS", "pilot@example.com")
        s = app_db()
        _job(s, "f1")
        assert limits.refresh_quota_message(s, DEV_USER_ID, "f2") is None
        s.close()

    def test_refresh_endpoint_answers_429(self, client, app_db, monkeypatch):
        monkeypatch.setenv("WB_LIMIT_REFRESHES_PER_DAY", "1")
        client.app.state.db_path = "/nonexistent/nav.db"
        s = app_db()
        flight = _flight(s, days=2)
        _job(s, "another-flight")
        s.close()
        resp = client.post(f"/api/flights/{flight.id}/packs/refresh")
        assert resp.status_code == 429, resp.text
        assert "briefing refreshes" in resp.json()["detail"]

    def test_scheduler_skips_a_flight_over_quota(self, monkeypatch):
        from unittest.mock import MagicMock

        from weatherbrief import scheduler as scheduler_mod
        from weatherbrief.api import trip_refresh

        row = SimpleNamespace(
            id="f1", user_id="u1", trip_id=None,
            departure_time=_NOW + timedelta(days=2),
        )
        ran: list[str] = []
        monkeypatch.setattr(scheduler_mod, "SessionLocal", MagicMock())
        monkeypatch.setattr(scheduler_mod, "_find_due_flights", lambda db: [row])
        monkeypatch.setattr(scheduler_mod, "_auto_refresh_one", lambda *a, **k: ran.append("x"))
        monkeypatch.setattr(trip_refresh, "open_scheduler_run", lambda db, rows: None)
        monkeypatch.setattr(limits, "refresh_quota_message", lambda db, u, f: "over")
        import asyncio

        asyncio.run(scheduler_mod.process_auto_refreshes(SimpleNamespace(db_path="/x")))
        assert ran == []


# ---------------------------------------------------------------------------
# Emailing a briefing
# ---------------------------------------------------------------------------


class TestEmailLimit:
    def test_burst_limit(self, client, app_db, monkeypatch, tmp_path):
        from weatherbrief.notify import email as email_mod

        sent: list = []
        monkeypatch.setattr(email_mod, "send_briefing_email", lambda *a, **k: sent.append(1))
        s = app_db()
        flight = _flight(s, days=5)
        meta = BriefingPackMeta(
            flight_id=flight.id, fetch_timestamp=_NOW - timedelta(hours=1), days_out=5,
            artifact_path=str(tmp_path),
        )
        save_pack_meta(s, meta)
        s.commit()
        s.close()
        url = f"/api/flights/{flight.id}/packs/{meta.fetch_timestamp.isoformat()}/email"
        codes = [client.post(url).status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]
        assert len(sent) == 3


# ---------------------------------------------------------------------------
# Flight lookups that miss
# ---------------------------------------------------------------------------


class TestLookupMissThrottle:
    def test_misses_past_the_limit_answer_429(self, client, app_db):
        from weatherbrief.api.throttle import flight_lookup_miss_limiter as lim

        s = app_db()
        mine = _flight(s, route="mine_x")
        theirs = _flight(s, user=OTHER_USER, route="theirs_x")  # public
        s.close()
        assert client.get(f"/api/flights/{theirs.id}").status_code == 200
        for i in range(lim.max_requests):
            assert client.get(f"/api/flights/nope-{i}").status_code == 404
        assert client.get("/api/flights/nope-more").status_code == 429
        # Others' flights are held back too, the caller's own are not.
        assert client.get(f"/api/flights/{theirs.id}").status_code == 429
        assert client.get(f"/api/flights/{mine.id}").status_code == 200

    def test_private_flights_count_as_misses(self, client, app_db):
        from weatherbrief.api.throttle import flight_lookup_miss_limiter as lim

        s = app_db()
        private = _flight(s, user=OTHER_USER, route="p_x", private=True)
        s.close()
        for _ in range(lim.max_requests):
            assert client.get(f"/api/flights/{private.id}").status_code == 404
        assert client.get(f"/api/flights/{private.id}").status_code == 429


# ---------------------------------------------------------------------------
# Daily LLM budget
# ---------------------------------------------------------------------------


def _ledger(session, *, category, cost, detail=None, user=DEV_USER_ID, hours_ago=1.0):
    session.add(CostLedgerRow(
        user_id=user, service="flyfun-weather", action=category, category=category,
        cost=cost, detail_json=json.dumps(detail) if detail is not None else None,
        created_at=_NOW - timedelta(hours=hours_ago),
    ))
    session.commit()


class TestLlmBudget:
    @pytest.fixture(autouse=True)
    def _prod(self, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.delenv("ADMIN_EMAILS", raising=False)
        self.alerts: list = []
        from weatherbrief.notify import admin_email

        monkeypatch.setattr(
            admin_email, "send_llm_budget_alert", lambda s, b: self.alerts.append((s, b)),
        )

        class _Inline:
            def __init__(self, target, **_):
                self._target = target

            def start(self):
                self._target()

        monkeypatch.setattr(limits.threading, "Thread", _Inline)

    def test_spend_is_llm_tokens_only(self, app_db):
        s = app_db()
        # Briefing rows: only the token part is LLM spend, not infra/margin.
        _ledger(s, category="briefing", cost=0.60, detail={"token_cost_usd": 0.10})
        _ledger(s, category="trip_summary", cost=0.01)
        _ledger(s, category="live_highlight", cost=0.02)
        _ledger(s, category="node", cost=5.0)
        _ledger(s, category="topup", cost=0.0)
        _ledger(s, category="trip_summary", cost=9.0, hours_ago=30)  # yesterday
        assert limits.compute_llm_spend_today(s) == pytest.approx(0.13)
        s.close()

    def test_exhausted_alerts_once_and_exempts_admins(self, app_db, monkeypatch):
        monkeypatch.setenv("WB_LLM_DAILY_BUDGET_USD", "0.05")
        s = app_db()
        _ledger(s, category="briefing", cost=1.0, detail={"token_cost_usd": 0.06})
        assert limits.llm_budget_exhausted(s, user_id=DEV_USER_ID) is True
        assert limits.llm_budget_exhausted(s, user_id=DEV_USER_ID) is True
        assert len(self.alerts) == 1
        monkeypatch.setenv("ADMIN_EMAILS", "pilot@example.com")
        assert limits.llm_budget_exhausted(s, user_id=DEV_USER_ID) is False
        s.close()

    def test_under_budget_or_disabled(self, app_db, monkeypatch):
        s = app_db()
        _ledger(s, category="trip_summary", cost=1.0)
        monkeypatch.setenv("WB_LLM_DAILY_BUDGET_USD", "2")
        assert limits.llm_budget_exhausted(s, user_id=DEV_USER_ID) is False
        limits._reset_llm_budget_state()
        monkeypatch.setenv("WB_LLM_DAILY_BUDGET_USD", "0")
        assert limits.llm_budget_exhausted(s, user_id=DEV_USER_ID) is False
        assert self.alerts == []
        s.close()

    def test_on_demand_digest_answers_429(self, client, app_db, monkeypatch, tmp_path):
        from weatherbrief.api import packs as packs_mod

        monkeypatch.setattr(limits, "llm_budget_exhausted", lambda db=None, *, user_id=None: True)
        monkeypatch.setattr(packs_mod, "_build_snapshot_from_pack", lambda *a: object())
        from weatherbrief.tasks import artifacts

        monkeypatch.setattr(artifacts, "load_briefing", lambda p: {"x": 1})
        s = app_db()
        flight = _flight(s, days=2)
        meta = BriefingPackMeta(
            flight_id=flight.id, fetch_timestamp=_NOW - timedelta(hours=1), days_out=2,
            artifact_path=str(tmp_path), has_digest=False,
        )
        save_pack_meta(s, meta)
        s.commit()
        s.close()
        resp = client.post(
            f"/api/flights/{flight.id}/packs/{meta.fetch_timestamp.isoformat()}/digest/generate",
        )
        assert resp.status_code == 429
        assert resp.json()["detail"] == limits.LLM_BUDGET_MESSAGE


# ---------------------------------------------------------------------------
# Trip AI summary
# ---------------------------------------------------------------------------


class TestTripSummaryQuota:
    def _call(self, session, monkeypatch, generated: list):
        from weatherbrief.digest import trip_summary as mod

        monkeypatch.setattr(mod, "legs_allow_ai", lambda *a, **k: True)
        monkeypatch.setattr(
            mod, "generate",
            lambda _s: (generated.append(1), (None, {}))[1],
        )
        monkeypatch.setattr("weatherbrief.api.trips.ai_summary_key", lambda inputs: "k-new")
        row = SimpleNamespace(id="t1", ai_summary_text=None, ai_summary_key=None, ai_summary_at=None)
        member = Flight(
            id="a", user_id=DEV_USER_ID, route_name="a_b", waypoints=["EGTF", "LFAT"],
            departure_time=_NOW + timedelta(days=2), created_at=_NOW,
        )
        return mod.ensure_trip_ai_summary(
            session, row, SimpleNamespace(), [member], user_id=DEV_USER_ID, leg_inputs=[],
        ), row

    def test_quota_reached_means_no_call_and_no_key(self, app_db, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.setenv("WB_LIMIT_TRIP_SUMMARIES_PER_DAY", "1")
        s = app_db()
        _ledger(s, category="trip_summary", cost=0.001)
        generated: list = []
        result, row = self._call(s, monkeypatch, generated)
        assert result.unavailable_reason == "limit_reached"
        assert generated == []
        assert row.ai_summary_key is None
        s.close()

    def test_budget_reached_means_no_call(self, app_db, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.setattr(limits, "llm_budget_exhausted", lambda db=None, *, user_id=None: True)
        s = app_db()
        generated: list = []
        result, _ = self._call(s, monkeypatch, generated)
        assert result.unavailable_reason == "limit_reached"
        assert generated == []
        s.close()

    def test_session_is_released_before_the_model_call(self, app_db, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "production")
        s = app_db()
        events: list[str] = []
        real_commit = s.commit
        monkeypatch.setattr(s, "commit", lambda: (events.append("commit"), real_commit())[1])
        from weatherbrief.digest import trip_summary as mod

        monkeypatch.setattr(mod, "_charge", lambda *a, **k: None)
        generated: list = []
        orig_append = generated.append
        generated_append = lambda x: (events.append("llm"), orig_append(x))  # noqa: E731
        monkeypatch.setattr(mod, "legs_allow_ai", lambda *a, **k: True)
        self._call(s, monkeypatch, SimpleNamespace(append=generated_append))
        assert events[:2] == ["commit", "llm"]
        s.close()


# ---------------------------------------------------------------------------
# LIMIT_HIT log line
# ---------------------------------------------------------------------------


def test_limit_reached_logs_limit_user_and_context(caplog):
    import logging

    from weatherbrief.api.limits import limit_reached

    with caplog.at_level(logging.INFO, logger="weatherbrief.api.limits"):
        exc = limit_reached("Too many.", limit="refresh_quota", user_id="u-1", flight="f-1")
    assert exc.status_code == 429
    line = next(r.getMessage() for r in caplog.records if "LIMIT_HIT" in r.getMessage())
    assert "limit=refresh_quota" in line and "user=u-1" in line and "flight=f-1" in line


def test_rate_limiter_refusal_logs_its_name(caplog):
    import logging

    from fastapi import HTTPException

    from weatherbrief.api.throttle import SlidingWindowRateLimiter

    limiter = SlidingWindowRateLimiter(max_requests=1, window_seconds=60, name="pirep_burst")
    limiter.check("u-2")
    with caplog.at_level(logging.INFO, logger="weatherbrief.api.limits"):
        with pytest.raises(HTTPException):
            limiter.check("u-2")
    assert any("limit=pirep_burst user=u-2" in r.getMessage() for r in caplog.records)
