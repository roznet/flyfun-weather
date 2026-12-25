"""Tests for the admin daily digest data builder and its rendering."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from flyfun_common.db.models import DonationRow, UserRow

from weatherbrief.db.models import (
    BriefingUsageRow,
    FeedbackRow,
    FlightDebriefRow,
    FlightRow,
)
from weatherbrief.notify.admin_digest_email import _build_html, _build_plain
from weatherbrief.tasks.admin_digest_stats import get_admin_digest_data

_SERVICE = "flyfun-weather"


def _mk_user(db, user_id="u1", email="pilot@example.com"):
    db.add(UserRow(
        id=user_id, provider="local", provider_sub=user_id,
        email=email, display_name="Pilot", approved=True,
    ))
    db.flush()


def _mk_flight(db, flight_id, user_id="u1", route_name="LFAT-EGKA", dep=None,
               created_at=None):
    db.add(FlightRow(
        id=flight_id, user_id=user_id, route_name=route_name, waypoints_json="[]",
        departure_time=dep or datetime.now(timezone.utc),
        cruise_altitude_ft=8000, flight_ceiling_ft=18000, flight_duration_hours=2.0,
        **({"created_at": created_at} if created_at else {}),
    ))
    db.flush()


def _mk_usage(db, flight_id, triggered_by, timestamp, user_id="u1"):
    db.add(BriefingUsageRow(
        user_id=user_id, flight_id=flight_id, timestamp=timestamp,
        triggered_by=triggered_by,
    ))
    db.flush()


def _mk_thumb(db, target, sentiment, created_at=None, user_id="u1"):
    db.add(FeedbackRow(
        user_id=user_id, flight_id="f1", category="rating", comment="",
        sentiment=sentiment, target=target,
        created_at=created_at or datetime.now(timezone.utc),
    ))
    db.flush()


def _mk_debrief(db, flight_id, decision, *, reasons_json=None, outcomes_json=None,
                note=None, created_at=None):
    db.add(FlightDebriefRow(
        flight_id=flight_id, decision=decision,
        reasons_json=reasons_json, outcomes_json=outcomes_json, note=note,
        created_at=created_at or datetime.now(timezone.utc),
        updated_at=created_at or datetime.now(timezone.utc),
    ))
    db.flush()


def _mk_donation(db, amount_usd, *, user_id="u1", provider_ref="pi_1",
                 status="succeeded", currency="USD", amount=None, recurring=False,
                 created_at=None):
    db.add(DonationRow(
        user_id=user_id, service=_SERVICE,
        amount=amount if amount is not None else amount_usd, currency=currency,
        amount_usd=amount_usd, fx_rate=1.0, recurring=recurring, status=status,
        provider="stripe", provider_ref=provider_ref,
        created_at=created_at or datetime.now(timezone.utc),
    ))
    db.flush()


def _window(db):
    now = datetime.now(timezone.utc)
    return get_admin_digest_data(db, now - timedelta(days=1), now + timedelta(minutes=1))


# --- Donations -------------------------------------------------------------


def test_donations_counted_and_totalled(db_session):
    _mk_user(db_session)
    _mk_donation(db_session, 25.0, provider_ref="pi_a")
    _mk_donation(db_session, 10.0, provider_ref="pi_b", recurring=True)

    don = _window(db_session).donations
    assert don.count == 2
    assert don.total_usd == 35.0
    assert {d.donor for d in don.donations} == {"pilot@example.com"}
    assert any(d.recurring for d in don.donations)


def test_donations_exclude_refunded_and_out_of_window(db_session):
    _mk_user(db_session)
    _mk_donation(db_session, 25.0, provider_ref="pi_ok")
    _mk_donation(db_session, 99.0, provider_ref="pi_refund", status="refunded")
    _mk_donation(db_session, 50.0, provider_ref="pi_old",
                 created_at=datetime.now(timezone.utc) - timedelta(days=10))

    don = _window(db_session).donations
    assert don.count == 1
    assert don.total_usd == 25.0


def test_anonymous_donation_labelled(db_session):
    _mk_donation(db_session, 5.0, user_id=None, provider_ref="pi_anon")

    don = _window(db_session).donations
    assert don.count == 1
    assert don.donations[0].donor == "anonymous"


# --- Debriefs --------------------------------------------------------------


def test_debriefs_counts_by_decision(db_session):
    _mk_user(db_session)
    _mk_flight(db_session, "f1")
    _mk_flight(db_session, "f2", route_name="LFMD-LIMJ")
    _mk_flight(db_session, "f3", route_name="EGKB-LFAT")
    _mk_debrief(db_session, "f1", "cancelled", reasons_json='["WIND", "IMC"]',
                note="gusting 30kt")
    _mk_debrief(db_session, "f2", "flown",
                outcomes_json='{"ICE": "worse", "WIND": "consistent"}')
    _mk_debrief(db_session, "f3", "monitoring")

    deb = _window(db_session).debriefs
    assert deb.total_count == 3
    assert deb.flown_count == 1
    assert deb.cancelled_count == 1
    assert deb.monitoring_count == 1


def test_debrief_summaries(db_session):
    _mk_user(db_session)
    _mk_flight(db_session, "f1")
    _mk_flight(db_session, "f2", route_name="LFMD-LIMJ")
    _mk_debrief(db_session, "f1", "cancelled", reasons_json='["WIND", "IMC"]')
    _mk_debrief(db_session, "f2", "flown",
                outcomes_json='{"ICE": "worse", "VIS": "better"}')

    by_route = {d.route_name: d for d in _window(db_session).debriefs.recent}
    assert by_route["LFAT-EGKA"].summary == "WIND, IMC"
    assert "worse: ICE" in by_route["LFMD-LIMJ"].summary
    assert "better: VIS" in by_route["LFMD-LIMJ"].summary


def test_debriefs_recent_capped_at_five_newest_first(db_session):
    _mk_user(db_session)
    base = datetime.now(timezone.utc) - timedelta(hours=12)
    for i in range(7):
        _mk_flight(db_session, f"f{i}", route_name=f"RTE{i}")
        _mk_debrief(db_session, f"f{i}", "flown",
                    outcomes_json='{"WIND": "consistent"}',
                    created_at=base + timedelta(minutes=i))

    deb = _window(db_session).debriefs
    assert deb.total_count == 7
    assert len(deb.recent) == 5
    # newest first → RTE6 then RTE5 ...
    assert deb.recent[0].route_name == "RTE6"
    assert deb.recent[-1].route_name == "RTE2"


# --- End-to-end render (no verification section) ---------------------------


def test_render_has_new_sections_and_no_verification(db_session):
    _mk_user(db_session)
    _mk_flight(db_session, "f1")
    _mk_debrief(db_session, "f1", "cancelled", reasons_json='["WIND"]')
    _mk_donation(db_session, 25.0, provider_ref="pi_a")

    data = _window(db_session)
    h = _build_html(data)
    pl = _build_plain(data)

    assert "Donations" in h and "Flight Debriefs" in h
    assert "DONATIONS" in pl and "FLIGHT DEBRIEFS" in pl
    # verification section fully removed
    assert "Verification" not in h and "VERIFICATION" not in pl
    assert "LFAT-EGKA" in h and "pilot@example.com" in h


# --- 24h / 7d activity windows -----------------------------------------------


def test_users_and_flights_split_into_24h_and_7d(db_session):
    now = datetime.now(timezone.utc)
    _mk_user(db_session)
    _mk_flight(db_session, "f1", created_at=now - timedelta(hours=2))
    _mk_flight(db_session, "f2", created_at=now - timedelta(days=3))
    _mk_flight(db_session, "f3", created_at=now - timedelta(days=10))
    _mk_usage(db_session, "f1", "user", now - timedelta(hours=1))
    _mk_usage(db_session, "f2", "scheduler", now - timedelta(days=2))
    _mk_usage(db_session, "f2", "user", now - timedelta(days=4))
    _mk_usage(db_session, "f3", "scheduler", now - timedelta(days=9))

    # The period only drives the other sections; the windows hang off `until`.
    data = get_admin_digest_data(db_session, now - timedelta(hours=1), now)

    assert data.flights_briefings.new_flights == 1
    assert data.flights_briefings_7d.new_flights == 2
    assert (data.flights_briefings.manual_briefings,
            data.flights_briefings.auto_briefings) == (1, 0)
    assert (data.flights_briefings_7d.manual_briefings,
            data.flights_briefings_7d.auto_briefings) == (2, 1)
    assert data.users.active_user_count == 1
    assert data.users_7d.active_user_count == 1
    assert data.users_7d.total_user_count == 1


# --- Thumb ratings -----------------------------------------------------------


def test_thumbs_counted_by_target_in_period(db_session):
    _mk_user(db_session)
    _mk_thumb(db_session, "digest", "up")
    _mk_thumb(db_session, "digest", "up")
    _mk_thumb(db_session, "digest", "down")
    _mk_thumb(db_session, "live_highlight", "down")
    _mk_thumb(db_session, "digest", "down",
              created_at=datetime.now(timezone.utc) - timedelta(days=3))
    _mk_thumb(db_session, None, None)  # a traditional feedback form

    ratings = {r.target: (r.up, r.down) for r in _window(db_session).debriefs.ratings}

    assert ratings == {"digest": (2, 1), "live_highlight": (0, 1)}


def test_render_order_and_window_tables(db_session):
    _mk_user(db_session)
    _mk_thumb(db_session, "digest", "up")

    data = _window(db_session)
    h = _build_html(data)
    pl = _build_plain(data)

    order = ["USERS", "FLIGHTS & BRIEFINGS", "DONATIONS", "EDGE BANS (LAST 24H)",
             "FLIGHT DEBRIEFS",
             "PERFORMANCE & RESOURCES"]
    assert [pl.index(s_) for s_ in order] == sorted(pl.index(s_) for s_ in order)
    assert "Last 24h" in h and "Last 7 days" in h
    assert "Last 24h" in pl and "Last 7 days" in pl
    assert "Thumbs: Digest up 1 down 0" in pl


def test_subject_hearts_only_when_donated(db_session):
    from weatherbrief.notify.admin_digest_email import _subject

    _mk_user(db_session)
    assert "💙" not in _subject(_window(db_session))
    _mk_donation(db_session, 10.0, provider_ref="pi_h")
    assert "💙" in _subject(_window(db_session))


# --- Edge bans -------------------------------------------------------------


def _write_bans(tmp_path, monkeypatch, records):
    import json as _json

    monkeypatch.setenv("AUTOBAN_DIR", str(tmp_path))
    (tmp_path / "bans.jsonl").write_text(
        "".join(_json.dumps(r) + "\n" for r in records) + "not json\n"
    )
    (tmp_path / "alerts.jsonl").write_text("")  # the checks ran, nothing found


def _ban(ip, hours_ago, hours=1, repeat=False, sites=None):
    ts = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).timestamp()
    return {"ts": ts, "ip": ip, "hours": hours, "requests": 75, "errors": 70,
            "repeat": repeat, "sites": sites or {"weather.flyfun.aero": 75}}


def test_edge_bans_last_24h_merged_per_ip(db_session, tmp_path, monkeypatch):
    from weatherbrief.notify.admin_digest_email import _subject

    _write_bans(tmp_path, monkeypatch, [
        _ban("194.169.54.41", 3),
        _ban("194.169.54.41", 2.9, hours=24, repeat=True,
             sites={"weather.flyfun.aero": 70, "mcp.flyfun.aero": 5}),
        _ban("203.0.113.50", 30),  # outside the 24h window
    ])
    _mk_user(db_session)
    data = _window(db_session)

    assert data.edge_bans.available
    [b] = data.edge_bans.bans
    assert (b.ip, b.hours, b.repeat) == ("194.169.54.41", 24, True)
    assert "⚠️" not in _subject(data)  # one IP is background noise
    pl = _build_plain(data)
    assert "194.169.54.41 (repeat): 24 h" in pl and "weather 70, mcp 5" in pl
    assert "203.0.113.50" not in pl
    assert "194.169.54.41" in _build_html(data)


def test_many_bans_are_routine(db_session, tmp_path, monkeypatch):
    """Autoban doing its job is no reason to look: only alerts are."""
    from weatherbrief.notify.admin_digest_email import _subject

    _mk_user(db_session)
    _write_bans(tmp_path, monkeypatch, [_ban(f"203.0.113.{i}", 2) for i in range(30)])
    data = _window(db_session)
    assert len(data.edge_bans.bans) == 30
    assert "⚠️" not in _subject(data)
    assert "TO CHECK" not in _build_plain(data)


def test_edge_bans_none_and_unavailable(db_session, tmp_path, monkeypatch):
    from weatherbrief.notify.admin_digest_email import _subject

    _mk_user(db_session)
    monkeypatch.setenv("AUTOBAN_DIR", str(tmp_path))
    (tmp_path / "bans.jsonl").write_text("")  # autoban ran, nothing banned
    (tmp_path / "alerts.jsonl").write_text("")
    data = _window(db_session)
    assert data.edge_bans.available and not data.edge_bans.bans
    assert "⚠️" not in _subject(data)
    assert "No IPs banned." in _build_plain(data)

    (tmp_path / "bans.jsonl").unlink()  # not mounted / autoban not running
    data = _window(db_session)
    assert not data.edge_bans.available
    assert "Ban log not available." in _build_plain(data)
    assert "⚠️" in _subject(data)

# --- Signup watch (#1065) ----------------------------------------------------


def _mk_signup(db, email, ip, outcome="created", reason=None):
    from flyfun_common.db.models import SignupEventRow

    db.add(SignupEventRow(
        created_at=datetime.now(timezone.utc), ip=ip, email=email,
        email_domain=email.rsplit("@", 1)[-1], provider="email",
        outcome=outcome, reason=reason,
    ))
    db.flush()


def test_signup_watch_groups_by_ip_and_domain(db_session):
    _mk_user(db_session, "u1", "scan1765200000@catchall.example")
    _mk_signup(db_session, "scan1765200000@catchall.example", "203.0.113.9")
    _mk_signup(db_session, "probe2@catchall.example", "203.0.113.9")
    _mk_signup(db_session, "probe3@catchall.example", "203.0.113.9", "refused", "ip_limit")
    _mk_signup(db_session, "solo@gmail.com", "198.51.100.1")

    data = _window(db_session)
    sg = data.signups
    assert [g.key for g in sg.by_ip] == ["203.0.113.9"]
    assert sg.by_ip[0].refused == ["probe3@catchall.example"]
    assert [g.key for g in sg.by_domain] == ["catchall.example"]
    assert sg.scripted == ["scan1765200000@catchall.example"]
    assert sg.refused_count == 1

    h, pl = _build_html(data), _build_plain(data)
    assert "Signup watch" in h and "SIGNUP WATCH" in pl
    assert "203.0.113.9: 2 created, 1 refused" in pl
    assert "probe3@catchall.example (refused)" in h


def test_signup_watch_hidden_when_quiet(db_session):
    _mk_user(db_session)
    _mk_signup(db_session, "pilot@gmail.com", "198.51.100.1")
    data = _window(db_session)
    assert data.signups.is_empty
    assert "Signup watch" not in _build_html(data)
    assert "SIGNUP WATCH" not in _build_plain(data)


def test_signup_watch_unavailable_is_shown(db_session, monkeypatch):
    from sqlalchemy.exc import OperationalError

    import weatherbrief.tasks.admin_digest_stats as stats

    def boom(*a, **k):
        raise OperationalError("SELECT", {}, Exception("no such table: signup_events"))

    monkeypatch.setattr(stats, "signup_activity", boom)
    _mk_user(db_session)
    data = _window(db_session)
    assert not data.signups.available and not data.signups.is_empty
    assert "Signup log not available" in _build_plain(data)
    assert "Signup log not available" in _build_html(data)
