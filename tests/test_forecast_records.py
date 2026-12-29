"""Forecast vs observed records for calibration (#792 step 2).

Rows per route bin × model (convection) and per airport (TAF), written at
window close from the debrief report, tallied by ``verify debrief-score``.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from test_debrief_api import app_db, client, past_flight  # noqa: F401  (fixtures)

from weatherbrief.analysis.forecast_compare import (
    airport_records,
    convection_records,
    records_from_report,
)

UTC = timezone.utc

LANE = {
    "advisories": [{"advisory_id": "convective", "per_model": [
        {"model": "gfs", "ribbon": [[0, 30, "green"], [30, 50, "amber"], [50, 100, "green"]]},
        {"model": "ecmwf", "ribbon": [[0, 100, "green"]]},
        {"model": "icon", "ribbon": [[0, 100, "unavailable"]]},
    ]}],
}


def seg(lo, hi, observed, **kw):
    return {"from_nm": lo, "to_nm": hi, "at": "2026-11-20T10:30:00+00:00", "observed": observed,
            "radar_max_dbz": kw.get("dbz"), "on_track": kw.get("on_track"), "lightning": kw.get("lightning")}


def _by(rows):
    return {(r["from_nm"], r["model"]): r for r in rows}


def test_hit_false_alarm_miss_and_correct_negative():
    strip = [seg(30, 40, "heavy", dbz=46), seg(40, 50, "clear"), seg(80, 90, "heavy", dbz=44),
             seg(0, 10, "rain", dbz=25)]
    rows = _by(convection_records(strip, LANE))
    assert rows[(30, "gfs")]["outcome"] == "as_forecast" and rows[(30, "gfs")]["forecast"] == "convection"
    assert rows[(30, "ecmwf")]["outcome"] == "not_forecast"
    assert rows[(40, "gfs")]["outcome"] == "better"  # forecast, nothing seen
    assert rows[(80, "any")]["outcome"] == "not_forecast"  # no model had it
    assert rows[(0, "any")]["outcome"] == "as_forecast" and rows[(0, "any")]["forecast"] == "none"
    # ICON had no sounding: no row for it, and the any row names who graded.
    assert (30, "icon") not in rows
    assert rows[(30, "any")]["raw"]["models_graded"] == ["gfs", "ecmwf"]
    assert rows[(30, "any")]["raw"]["models_forecast"] == ["gfs"]
    assert rows[(30, "gfs")]["raw"]["radar_max_dbz"] == 46


def test_no_radar_is_unverifiable_never_clear():
    rows = _by(convection_records([seg(30, 40, "no_data"), seg(40, 50, "not_recorded")], LANE))
    assert {r["outcome"] for r in rows.values()} == {"unverifiable"}


def test_without_a_lane_one_unknown_row_per_bin():
    rows = convection_records([seg(30, 40, "heavy", dbz=50)], None)
    assert [(r["model"], r["forecast"], r["outcome"]) for r in rows] == [("any", "unknown", "unverifiable")]


def test_airport_rows_follow_the_reports_match():
    rows = airport_records([
        {"role": "departure", "icao": "ZZDP", "at": "2026-11-20T10:00:00+00:00", "metar_category": "MVFR",
         "taf_category": "VFR", "taf_temporary_category": "MVFR", "taf_temporary_type": "TEMPO", "match": "within"},
        {"role": "arrival", "icao": "ZZDS", "metar_category": "IFR", "taf_category": "VFR", "match": "worse"},
        {"role": "arrival", "icao": "ZZAL", "match": "unverifiable"},
    ], 120.0)
    assert [(r["place"], r["from_nm"], r["forecast"], r["observed"], r["outcome"]) for r in rows] == [
        ("ZZDP", 0.0, "VFR/TEMPO MVFR", "MVFR", "as_forecast"),
        ("ZZDS", 120.0, "VFR", "IFR", "worse"),
        ("ZZAL", 120.0, "unknown", "unknown", "unverifiable"),
    ]


def test_a_report_without_observations_has_no_records():
    assert records_from_report({"status": "no_live_window"}, LANE) == []


# --- Window close and the score ------------------------------------------------


REPORT = {
    "status": "ok", "cancelled": False, "time_base": "observed",
    "forecast_pack": "2026-11-20T06:00:00+00:00", "route_nm": 100.0,
    "strip": [seg(30, 40, "heavy", dbz=46), seg(40, 50, "clear"), seg(80, 90, "no_data")],
    "airports": [{"role": "arrival", "icao": "ZZDS", "at": "2026-11-20T11:00:00+00:00",
                  "metar_category": "VFR", "taf_category": "VFR", "match": "within"}],
    "questions": [], "summary": {"headline": "h", "differs_from_forecast": False},
    "interest": {"interesting": False, "reasons": []},
}


@pytest.fixture
def report_with_strip(monkeypatch):
    from weatherbrief.debriefs import report as report_mod

    monkeypatch.setattr(report_mod, "report_and_lane", lambda db, flight_id, now=None: (dict(REPORT), LANE))


def test_close_flight_writes_the_records_and_the_score_reads_them(app_db, past_flight, report_with_strip):  # noqa: F811
    from weatherbrief.db.models import FlightForecastRecordRow, FlightRow
    from weatherbrief.tasks import debrief_close
    from weatherbrief.tasks.debrief_score import format_score, score

    class _P:
        start_fix = None
        takeoff_at = None

    s = app_db()
    flight = s.get(FlightRow, past_flight.id)
    debrief_close.close_flight(s, flight, _P(), datetime(2026, 11, 20, 12, tzinfo=UTC))
    rows = s.query(FlightForecastRecordRow).all()
    # 3 bins × (gfs, ecmwf, any) + 1 airport
    assert len(rows) == 10
    hit = next(r for r in rows if r.model == "gfs" and r.from_nm == 30)
    assert hit.outcome == "as_forecast" and hit.lead_h == 4.5 and hit.time_base == "observed"
    assert hit.rules_version == "1" and json.loads(hit.raw_json)["radar_max_dbz"] == 46

    result = score(s)
    assert result["flights"] == 1 and result["rows"] == 10
    gfs = result["convection"]["gfs"]
    assert (gfs["hit"], gfs["false_alarm"], gfs["unverifiable"], gfs["pod"], gfs["far"]) == (1, 1, 1, 1.0, 0.5)
    assert result["convection"]["ecmwf"]["miss"] == 1
    assert result["airports"] == {"as_forecast": 1}
    assert result["decisions"] == {"no_debrief": 1}
    assert "gfs" in format_score(result)

    # A second write replaces, never duplicates.
    from weatherbrief.storage.forecast_records import write_records

    write_records(s, past_flight.id, dict(REPORT), LANE, datetime(2026, 11, 20, 13, tzinfo=UTC))
    s.commit()
    assert s.query(FlightForecastRecordRow).count() == 10
    s.close()


def test_score_can_leave_out_cancelled_flights(app_db, past_flight, monkeypatch):  # noqa: F811
    from weatherbrief.debriefs.taxonomy import Decision
    from weatherbrief.storage.debriefs import upsert_debrief
    from weatherbrief.storage.forecast_records import write_records
    from weatherbrief.tasks.debrief_score import score

    s = app_db()
    write_records(s, past_flight.id, dict(REPORT), LANE, datetime(2026, 11, 20, 12, tzinfo=UTC))
    upsert_debrief(s, flight_id=past_flight.id, decision=Decision.CANCELLED)
    s.commit()
    assert score(s)["decisions"] == {"cancelled": 1}
    assert score(s, include_cancelled=False)["flights"] == 0
    assert score(s, time_base="planned")["flights"] == 0
    s.close()


def test_answers_follow_the_flight_filters(app_db, past_flight):  # noqa: F811
    from weatherbrief.db.models import FlightDebriefAnswerRow
    from weatherbrief.storage.forecast_records import write_records
    from weatherbrief.tasks.debrief_score import score

    s = app_db()
    write_records(s, past_flight.id, dict(REPORT), LANE, datetime(2026, 11, 20, 12, tzinfo=UTC))
    s.add(FlightDebriefAnswerRow(
        flight_id=past_flight.id, question_id="icing-40-80", kind="icing", answer="light", avoided=False,
        answered_at=datetime(2026, 11, 20, 13, tzinfo=UTC), rules_version="1", question_json="{}",
        forecast_json="{}"))
    s.commit()
    assert "icing" in score(s, time_base="observed")["answers"]
    assert score(s, time_base="planned")["answers"] == {}
    # The dates pick flights by when the records were written, and an answer
    # given later stays with its flight.
    noon, half_past = datetime(2026, 11, 20, 12, tzinfo=UTC), datetime(2026, 11, 20, 12, 30, tzinfo=UTC)
    assert "icing" in score(s, since=noon, until=half_past)["answers"]
    assert score(s, since=half_past)["answers"] == {}
    s.close()


def test_missing_observed_class_is_unknown_not_none():
    rows = convection_records([{"from_nm": 30, "to_nm": 40}], LANE)
    assert {r["observed"] for r in rows} == {"unknown"} and {r["outcome"] for r in rows} == {"unverifiable"}


def test_answers_are_tallied_against_each_models_forecast(app_db, past_flight):  # noqa: F811
    from weatherbrief.db.models import FlightDebriefAnswerRow
    from weatherbrief.tasks.debrief_score import score

    s = app_db()
    s.add(FlightDebriefAnswerRow(
        flight_id=past_flight.id, question_id="icing-40-80", kind="icing", answer="light", avoided=False,
        answered_at=datetime(2026, 11, 20, 13, tzinfo=UTC), rules_version="1", question_json="{}",
        forecast_json=json.dumps({"ecmwf": {"severity": "amber"}, "gfs": {"severity": "green"}})))
    s.commit()
    a = score(s)["answers"]["icing"]
    assert a["answers"] == {"light": 1}
    assert a["by_model"] == {"ecmwf": {"amber->light": 1}, "gfs": {"green->light": 1}}
    s.close()
