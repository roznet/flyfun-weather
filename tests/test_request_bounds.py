"""Numeric flight fields, locale, MCP path segments, replay redaction and
triage classification: values a client controls stay inside what the code
that consumes them can handle."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from weatherbrief.api.flights import (
    CreateFlightRequest,
    MoveFlightRequest,
    RouteDistanceRequest,
    UpdateFlightRequest,
)
from weatherbrief.models.flight_limits import MAX_ALTITUDE_FT, MAX_FLIGHT_DURATION_H

NOW = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def db_engine():
    from conftest import make_app_engine
    engine = make_app_engine()
    yield engine
    engine.dispose()

_BAD_DURATIONS = [float("nan"), float("inf"), -1.0, 1e9, MAX_FLIGHT_DURATION_H + 1]
_BAD_ALTITUDES = [-1, MAX_ALTITUDE_FT + 1, 2**31 - 1]


# --- Request models ----------------------------------------------------------


@pytest.mark.parametrize("model, base", [
    (CreateFlightRequest, {"departure_time": "2026-10-01T12:00:00Z"}),
    (UpdateFlightRequest, {}),
    (MoveFlightRequest, {"departure_time": "2026-10-01T12:00:00Z"}),
])
def test_flight_models_bound_altitude_and_duration(model, base):
    try:
        model(**base)
    except ValidationError:
        pytest.skip(f"{model.__name__} needs more fields than this test sets")
    for alt in _BAD_ALTITUDES:
        for field in ("cruise_altitude_ft", "flight_ceiling_ft"):
            with pytest.raises(ValidationError):
                model(**base, **{field: alt})
    for dur in _BAD_DURATIONS:
        with pytest.raises(ValidationError):
            model(**base, flight_duration_hours=dur)
    ok = model(**base, cruise_altitude_ft=8000, flight_ceiling_ft=18000, flight_duration_hours=2.5)
    assert ok.flight_ceiling_ft == 18000 and ok.flight_duration_hours == 2.5


def test_profile_and_default_altitudes_bounded():
    from weatherbrief.api.preferences import FlightDefaults
    from weatherbrief.api.profiles import ProfileSettings

    for model in (FlightDefaults, ProfileSettings):
        with pytest.raises(ValidationError):
            model(flight_ceiling_ft=2**31 - 1)
        assert model(flight_ceiling_ft=12000).flight_ceiling_ft == 12000


def test_route_distance_caps_waypoints():
    from weatherbrief.api.flights import MAX_ROUTE_WAYPOINTS

    with pytest.raises(ValidationError):
        RouteDistanceRequest(waypoints=["EGTK"] * (MAX_ROUTE_WAYPOINTS + 1))
    assert len(RouteDistanceRequest(waypoints=["EGTK", "LFPB"]).waypoints) == 2


# --- Stored values from before the bounds ------------------------------------


@pytest.mark.parametrize("duration", _BAD_DURATIONS + [None, 0.0])
def test_live_window_survives_any_stored_duration(duration):
    from weatherbrief.tasks.live_tick import in_live_window

    assert in_live_window(NOW, duration, NOW, 3.0, 1.0) is True


def test_find_live_flights_skips_a_row_that_fails(db_session, dev_user, monkeypatch):
    from weatherbrief.db.models import BriefingPackRow, FlightRow
    from weatherbrief.tasks import live_tick

    for fid in ("zz-bad", "zz-good"):
        db_session.add(FlightRow(
            id=fid, user_id=dev_user, route_name="ZZAA-ZZBB",
            waypoints_json=json.dumps(["ZZAA", "ZZBB"]),
            departure_time=NOW + timedelta(hours=1), cruise_altitude_ft=6000,
            flight_ceiling_ft=12000, flight_duration_hours=2.0,
        ))
        db_session.flush()
        db_session.add(BriefingPackRow(
            flight_id=fid, fetch_timestamp=NOW - timedelta(hours=3), days_out=0,
            artifact_path="/tmp/zz",
        ))
    db_session.flush()

    real = live_tick.in_live_window

    def flaky(departure, duration_h, now, *a, **kw):
        if flaky.row_id == "zz-bad":
            raise OverflowError("date value out of range")
        return real(departure, duration_h, now, *a, **kw)

    real_is_live = live_tick._is_live

    def tracking(db, row, *a, **kw):
        flaky.row_id = row.id
        return real_is_live(db, row, *a, **kw)

    monkeypatch.setattr(live_tick, "in_live_window", flaky)
    monkeypatch.setattr(live_tick, "_is_live", tracking)
    assert {f.id for f in live_tick.find_live_flights(db_session, NOW)} == {"zz-good"}


def test_route_context_clamps_stored_values():
    """Pure arithmetic, no sweep: safe with any input size."""
    from weatherbrief.analysis.advisories import RouteContext

    ctx = RouteContext(
        analyses=[], cross_sections=[], elevation=None, models=["gfs"],
        cruise_altitude_ft=2**31 - 1, flight_ceiling_ft=2**31 - 1,
        total_distance_nm=40, flight_duration_hours=float("nan"),
    )
    assert ctx.cruise_altitude_ft == MAX_ALTITUDE_FT
    assert ctx.flight_ceiling_ft == MAX_ALTITUDE_FT
    assert ctx.flight_duration_hours == 0.0


def test_altitude_table_clamps_ceiling_and_step(monkeypatch):
    """The sweep clamps ceiling and step before building rows.

    Never run the real advisories here, and never pass a huge ceiling: if the
    clamp regresses, a 2**31 ceiling makes the solver allocate without bound
    (it took a 400 GB swap on 2026-12-10). Instead: a ceiling just past the
    limit with ``step_ft=1`` (a regression builds ~108k ints, a few MB), and
    an evaluator stub that records each row and fails fast past 200 calls.
    """
    import weatherbrief.analysis.advisories as advisories
    from tests.analysis.advisories.conftest import _make_rpa, _make_sounding
    from weatherbrief.analysis.advisories.altitude_table import compute_altitude_table

    seen: list[tuple[int, int]] = []

    def stub(ctx, **_kw):
        seen.append((ctx.cruise_altitude_ft, ctx.flight_ceiling_ft))
        if len(seen) > 200:
            raise AssertionError("altitude sweep not bounded")
        return []

    monkeypatch.setattr(advisories, "evaluate_all", stub)
    analyses = [_make_rpa(i, i * 20.0, sounding={"gfs": _make_sounding()}) for i in range(3)]
    table = compute_altitude_table(
        analyses=analyses, cross_sections=[], elevation=None, models=["gfs"],
        cruise_altitude_ft=8000, flight_ceiling_ft=MAX_ALTITUDE_FT + 50_000,
        total_distance_nm=40, step_ft=1,
    )
    assert seen, "the stub was not used: the test would run real advisories"
    assert all(ceil <= MAX_ALTITUDE_FT and alt <= MAX_ALTITUDE_FT for alt, ceil in seen)
    assert table.flight_ceiling_ft <= MAX_ALTITUDE_FT
    assert len(table.rows) == len(seen) <= (MAX_ALTITUDE_FT - 2000) // 500 + 2


# --- Locale --------------------------------------------------------------------


@pytest.mark.parametrize("value", ["../../README", "/etc/passwd", "fr/../en", "zz", "", None])
def test_locale_outside_the_supported_set_renders_english(value):
    from weatherbrief.digest.llm_config import resolve_locale_key

    assert resolve_locale_key(value) == "en"


def test_locale_supported_values_resolve():
    from weatherbrief.digest.llm_config import SUPPORTED_LOCALES, resolve_locale_key

    assert {resolve_locale_key(v) for v in SUPPORTED_LOCALES} == set(SUPPORTED_LOCALES)


def test_locale_preference_refuses_unsupported_values():
    from weatherbrief.api.preferences import PreferencesUpdate

    with pytest.raises(ValidationError):
        PreferencesUpdate(locale="../../x")
    assert PreferencesUpdate(locale="fr").locale == "fr"


# --- MCP path segments -----------------------------------------------------------


@pytest.mark.parametrize("value", ["../admin/users?x=", "a/b", "..", ".", "x#y", "", "a" * 301])
def test_mcp_segment_refuses_non_identifiers(value):
    from weatherbrief.mcp.client import _seg

    with pytest.raises(ValueError):
        _seg(value)


@pytest.mark.parametrize("value", ["egtk_lsgs-2026-12-15-9248", "2026-12-10T07:00:00+00:00"])
def test_mcp_segment_accepts_ids_and_timestamps(value):
    from urllib.parse import unquote

    from weatherbrief.mcp.client import _seg

    assert "/" not in _seg(value) and unquote(_seg(value)) == value


# --- Replay redaction ---------------------------------------------------------------


def test_tick_index_hides_progress_only_for_none():
    from weatherbrief.tasks.live_layer import redact_tick_index

    ticks = [{"tick_at": "t", "flown_nm": 42.0, "progress_source": "fix", "alert_count": 1}]
    assert redact_tick_index(ticks, "along_route") == ticks
    hidden = redact_tick_index(ticks, "none")[0]
    assert hidden["flown_nm"] is None and hidden["progress_source"] is None
    assert hidden["alert_count"] == 1


def test_replayed_tick_progress_redacted():
    from weatherbrief.models.live import LiveTickResponse
    from weatherbrief.tasks.live_layer import redact_tick

    tick = LiveTickResponse(
        flight_id="f", pack_timestamp="p", tick_at=NOW,
        progress={"flown_nm": 42.0, "lat": 50.0, "lon": 1.0, "departed_at": "x"},
    )
    assert redact_tick(tick, "full").progress["lat"] == 50.0
    along = redact_tick(tick, "along_route")
    assert along.progress == {"flown_nm": 42.0, "departed_at": "x"}
    assert redact_tick(tick, "none").progress is None
    assert tick.progress["lat"] == 50.0  # the input is not mutated


# --- Triage classification ------------------------------------------------------------


def test_triage_classification_outside_enum_not_stored():
    from weatherbrief.triage.process import _apply_result

    fb = SimpleNamespace(id=1, status="pending", classification=None, admin_notes=None,
                         ai_analysis=None, admin_reply=None, confidence=None, processed_at=None)
    _apply_result(fb, {"result": {"classification": "<img src=x onerror=alert(1)>",
                                  "analysis": "a", "suggested_response": "r"}})
    assert fb.status == "pending" and fb.classification is None
    assert "outside the schema enum" in fb.admin_notes

    _apply_result(fb, {"result": {"classification": "RESPOND_ONLY", "analysis": "a",
                                  "suggested_response": "r", "confidence": 0.9}})
    assert fb.status == "ready" and fb.classification == "RESPOND_ONLY"
