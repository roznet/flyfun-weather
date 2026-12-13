"""The Now tab's airport card: the briefing card (#880) with no flight, built
from the map's own stored rows."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from weatherbrief.api.app import create_app  # noqa: F401  must import first (circular import)
from weatherbrief.db.models import VerificationObservationRow
from weatherbrief.models.runway_wind import RunwayEndInfo, RunwayInfo
from weatherbrief.tasks import historical_map as hm
from weatherbrief.tasks.now_airport import build_now_airport_card

from test_historical_map import _client, app_db  # noqa: F401  (fixture)

NOW = datetime(2026, 4, 5, 10, 59, tzinfo=timezone.utc)
# Base VFR; TEMPO 12-14Z brings 4000 m and BKN008 (IFR).
TAF = (
    "TAF LFPG 050500Z 0506/0612 27010KT 9999 SCT030 "
    "TEMPO 0512/0514 25020G32KT 4000 SHRA BKN008"
)
R0927 = RunwayInfo(
    id="09/27", length_ft=8000, surface="ASPH", hard=True,
    ends=[RunwayEndInfo(ident="09", heading_true=90), RunwayEndInfo(ident="27", heading_true=270)],
)


@pytest.fixture(autouse=True)
def _no_navdb():
    """No airports DB in tests: runways from the test, nav.db lookups fail softly."""
    with patch("weatherbrief.airports.get_runways", return_value={"LFPG": [R0927]}), \
         patch("weatherbrief.airports._load_airport_model", side_effect=FileNotFoundError):
        yield


def _obs(db, *, time, raw=None, ceiling=None, vis=9999, wind=(300, 18, 28),
         taf=None, report_type="METAR"):
    db.add(VerificationObservationRow(
        icao="LFPG", observation_time=time, collected_at=time,
        metar_raw=raw or f"METAR LFPG {time:%d%H%M}Z 30018G28KT 270V330 9999 -RA BKN012 10/05 Q1015",
        report_type=report_type, ceiling_ft=ceiling, visibility_m=vis,
        wind_dir=wind[0], wind_speed_kt=wind[1], wind_gust_kt=wind[2],
        temperature_c=10, dewpoint_c=5, qnh=1015.0, weather=json.dumps(["-RA"]),
        taf_raw=taf, taf_issue_time=datetime(2026, 4, 5, 5, 0, tzinfo=timezone.utc) if taf else None,
    ))
    db.flush()


def test_the_card_is_the_maps_metar_with_the_card_readings(db_session):
    _obs(db_session, time=NOW - timedelta(minutes=9), ceiling=1200, vis=6000, taf=TAF)
    card = build_now_airport_card(db_session, "lfpg", "/fake/airports.db", now=NOW)
    assert card is not None and card.icao == "LFPG"
    # Same category the marker shows: the Now map's own classification.
    marker = hm.select_observed(db_session, NOW, NOW)["LFPG"]["metar"]
    assert card.metar_flight_category == marker["flight_category"] == "MVFR"
    assert card.metar_ceiling_ft == 1200 and card.metar_visibility_text == "6 km"
    assert card.metar_wind_short == "300/18G28"
    assert (card.metar_wind_variable_from, card.metar_wind_variable_to) == (270, 330)
    assert [w.text for w in card.metar_weather_words] == ["Light rain"]
    # Runway picture with the METAR wind only (no flight, no TAF-at-ETA sample).
    assert card.runway_wind is not None
    assert [w.wind.source for w in card.runway_wind.winds] == ["metar"]
    assert card.metar_best_runway_id is not None and card.metar_crosswind is not None
    # No ETA: the at-ETA TAF reading stays empty.
    assert card.taf_flight_category_at_eta is None and card.taf_valid_at_eta is None


def test_the_taf_strip_is_the_next_eight_hours_with_no_hour_marked(db_session):
    _obs(db_session, time=NOW - timedelta(minutes=9), taf=TAF)
    card = build_now_airport_card(db_session, "LFPG", "/fake/airports.db", now=NOW)
    hours = card.taf_hours
    assert [h.time.hour for h in hours] == list(range(10, 18))
    assert not any(h.is_eta for h in hours)
    tempo = [h.time.hour for h in hours if h.temporary_category == "IFR"]
    assert tempo == [12, 13, 14]  # read_taf_at: the group's end hour still reads TEMPO
    assert card.has_taf and card.taf_valid_to is not None


def test_trend_from_the_report_before(db_session):
    _obs(db_session, time=NOW - timedelta(minutes=39), ceiling=800)  # IFR
    _obs(db_session, time=NOW - timedelta(minutes=9), report_type="SPECI")  # VFR
    card = build_now_airport_card(db_session, "LFPG", "/fake/airports.db", now=NOW)
    assert card.metar_previous_flight_category == "IFR"
    assert card.metar_trend == "better"
    assert card.metar_report_type == "SPECI"


def test_report_before_outside_the_window_gives_no_trend(db_session):
    _obs(db_session, time=NOW - timedelta(hours=3, minutes=30), ceiling=800)
    _obs(db_session, time=NOW - timedelta(minutes=9))
    card = build_now_airport_card(db_session, "LFPG", "/fake/airports.db", now=NOW)
    assert card.metar_previous_flight_category is None and card.metar_trend is None


def test_no_current_metar_is_no_card(db_session):
    _obs(db_session, time=NOW - hm.METAR_MAX_AGE - timedelta(minutes=1))
    assert build_now_airport_card(db_session, "LFPG", "/fake/airports.db", now=NOW) is None
    assert build_now_airport_card(db_session, "EDDF", "/fake/airports.db", now=NOW) is None


def test_no_runways_no_dial(db_session):
    _obs(db_session, time=NOW - timedelta(minutes=9))
    with patch("weatherbrief.airports.get_runways", return_value={}):
        card = build_now_airport_card(db_session, "LFPG", "/fake/airports.db", now=NOW)
    assert card.runway_wind is None and card.metar_wind_short == "300/18G28"


def test_unparseable_taf_keeps_the_text_and_drops_the_strip(db_session):
    _obs(db_session, time=NOW - timedelta(minutes=9), taf="TAF garbage")
    card = build_now_airport_card(db_session, "LFPG", "/fake/airports.db", now=NOW)
    assert card.has_taf and card.taf_raw == "TAF garbage" and card.taf_hours == []


class TestEndpoint:

    def test_card_and_404(self, app_db, tmp_path, monkeypatch):
        client = _client(app_db, tmp_path, monkeypatch)
        session = app_db()
        _obs(session, time=datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5))
        session.commit()
        session.close()
        resp = client.get("/api/maps/now/airports/lfpg")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["icao"] == "LFPG" and body["metar_wind_short"] == "300/18G28"
        assert "metar_ceiling_meter" in body and "runway_wind" in body
        assert "max-age=60" in resp.headers["cache-control"]
        assert client.get("/api/maps/now/airports/EDDF").status_code == 404
        assert client.get("/api/maps/now/airports/L$PG").status_code == 400

