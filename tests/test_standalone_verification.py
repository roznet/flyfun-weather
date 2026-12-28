"""Tests for the standalone airport verification pipeline.

Covers:
- Airport watchlist: discover, save, load, load_with_coords
- Snapshot to HourlyForecast adapter
- Forecast snapshot storage (Phase B)
- Observation fetch + store (Phase C, reuses existing infra)
- Scoring against stored snapshots (Phase D)
- Pruning old snapshots (Phase E)
- Scheduler helper: _seconds_until_next_sample_hour
- Full cycle orchestration (run_standalone_cycle)
- Verification stats source filtering
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import responses
from sqlalchemy import select


@pytest.fixture
def db_engine():
    """Per-test engine — functions under test call session.commit()."""
    from conftest import make_app_engine
    engine = make_app_engine()
    yield engine
    engine.dispose()

from weatherbrief.db.models import (
    AirportForecastSnapshotRow,
    TafVerificationScoreRow,
    VerificationCycleRow,
    VerificationObservationRow,
    VerificationScoreRow,
    snapshot_insert_ignore,
)
from weatherbrief.tasks.airport_watchlist import (
    DEFAULT_PREFIXES,
    WatchlistAirport,
    discover_airports,
    load_watchlist,
    load_watchlist_with_coords,
    save_watchlist,
)
from weatherbrief.tasks.standalone_verification import (
    SAMPLE_HOURS_UTC,
    STANDALONE_MODELS,
    _fetch_and_store_observations,
    _prune_old_snapshots,
    _score_cycle,
    _snapshot_to_hourly,
    _store_snapshots,
)


def _utc(*args) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


NOW = _utc(2026, 4, 2, 12, 0)
GFS_INIT = _utc(2026, 4, 2, 6, 0)
ICON_INIT = _utc(2026, 4, 2, 6, 0)


# ---------------------------------------------------------------------------
# Airport watchlist
# ---------------------------------------------------------------------------


class TestSaveLoadWatchlist:

    def test_save_and_load_roundtrip(self, tmp_path):
        airports = {"LF": ["LFPG", "LFBO"], "ED": ["EDDF"]}
        save_watchlist(airports, tmp_path)
        loaded = load_watchlist(tmp_path)
        assert loaded == airports

    def test_load_missing_file_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="watchlist not found"):
            load_watchlist(tmp_path)

    def test_save_includes_generated_at(self, tmp_path):
        save_watchlist({"LF": ["LFPG"]}, tmp_path)
        data = json.loads((tmp_path / "airport_watchlist.json").read_text())
        assert "generated_at" in data

    def test_load_with_coords_filters_missing(self, tmp_path):
        save_watchlist({"LF": ["LFPG", "XXXX"]}, tmp_path)

        mock_airport = SimpleNamespace(ident="LFPG", latitude_deg=49.01, longitude_deg=2.55)
        mock_model = MagicMock()
        mock_model.find_airport_by_code.side_effect = lambda k: mock_airport if k == "LFPG" else None

        with patch("weatherbrief.airports._load_airport_model", return_value=mock_model):
            result = load_watchlist_with_coords(tmp_path, "/fake/db")

        assert len(result) == 1
        assert result[0].icao == "LFPG"
        assert result[0].lat == pytest.approx(49.01)

    def test_load_with_coords_uses_current_code(self, tmp_path):
        """A watchlist saved under Logroño's previous code (LELO) loads as LERJ, once."""
        save_watchlist({"LE": ["LELO", "LERJ"]}, tmp_path)

        logrono = SimpleNamespace(ident="LERJ", latitude_deg=42.46, longitude_deg=-2.32)
        mock_model = MagicMock()
        mock_model.find_airport_by_code.side_effect = (
            lambda k: logrono if k in ("LELO", "LERJ") else None
        )

        with patch("weatherbrief.airports._load_airport_model", return_value=mock_model):
            result = load_watchlist_with_coords(tmp_path, "/fake/db")

        assert [a.icao for a in result] == ["LERJ"]


class TestDiscoverAirports:

    @responses.activate
    def test_discover_filters_to_reporting(self):
        """Airports in DB but not returning METARs are excluded."""
        mock_model = MagicMock()
        mock_model.airports.__iter__ = MagicMock(
            return_value=iter([
                SimpleNamespace(ident="LSGG"),
                SimpleNamespace(ident="LSZH"),
                SimpleNamespace(ident="LSGE"),  # no METAR
            ])
        )

        # aviationweather returns METARs only for LSGG and LSZH
        responses.add(
            responses.GET,
            "https://aviationweather.gov/api/data/metar",
            json=[
                {"icaoId": "LSGG", "temp": 10},
                {"icaoId": "LSZH", "temp": 12},
            ],
            status=200,
        )

        with patch("weatherbrief.airports._load_airport_model", return_value=mock_model):
            result = discover_airports(["LS"], "/fake/db")

        assert result["LS"] == ["LSGG", "LSZH"]

    @responses.activate
    def test_discover_handles_204_no_content(self):
        """aviationweather returns 204 for empty results."""
        mock_model = MagicMock()
        mock_model.airports.__iter__ = MagicMock(
            return_value=iter([SimpleNamespace(ident="XXXX")])
        )

        responses.add(
            responses.GET,
            "https://aviationweather.gov/api/data/metar",
            body="",
            status=204,
        )

        with patch("weatherbrief.airports._load_airport_model", return_value=mock_model):
            result = discover_airports(["XX"], "/fake/db")

        assert result["XX"] == []

    @responses.activate
    def test_discover_counts_metar_under_previous_code(self):
        """Logroño is LERJ in the DB, but its METAR is still issued as LELO."""
        mock_model = MagicMock()
        mock_model.airports.__iter__ = MagicMock(
            return_value=iter([
                SimpleNamespace(ident="LERJ", alt_ident="LELO"),
                SimpleNamespace(ident="LEMD", alt_ident=None),
            ])
        )

        responses.add(
            responses.GET,
            "https://aviationweather.gov/api/data/metar",
            json=[{"icaoId": "LELO"}, {"icaoId": "LEMD"}],
            status=200,
        )

        with patch("weatherbrief.airports._load_airport_model", return_value=mock_model):
            result = discover_airports(["LE"], "/fake/db")

        assert result["LE"] == ["LEMD", "LERJ"]
        assert "LELO" in responses.calls[0].request.url


# ---------------------------------------------------------------------------
# Snapshot → HourlyForecast adapter
# ---------------------------------------------------------------------------


class TestSnapshotToHourly:

    def test_basic_conversion(self):
        snap = SimpleNamespace(
            forecast_hour=NOW,
            temperature_2m_c=12.5,
            dewpoint_2m_c=7.2,
            visibility_m=9999.0,
            wind_speed_10m_kt=15.0,
            wind_direction_10m_deg=270.0,
            wind_gusts_10m_kt=22.0,
            precipitation_mm=0.0,
            snowfall_cm=0.0,
            cape_jkg=50.0,
            cloud_cover_pct=75.0,
            cloud_cover_low_pct=40.0,
            nwp_ceiling_ft=3500.0,
        )

        hourly = _snapshot_to_hourly(snap)

        assert hourly.time == NOW
        assert hourly.temperature_2m_c == 12.5
        assert hourly.visibility_m == 9999.0
        assert hourly.wind_speed_10m_kt == 15.0
        assert hourly.nwp_cloud_diagnostics is not None
        assert hourly.nwp_cloud_diagnostics.ceiling_ft == 3500.0

    def test_no_ceiling(self):
        snap = SimpleNamespace(
            forecast_hour=NOW,
            temperature_2m_c=12.5,
            dewpoint_2m_c=7.2,
            visibility_m=9999.0,
            wind_speed_10m_kt=15.0,
            wind_direction_10m_deg=270.0,
            wind_gusts_10m_kt=None,
            precipitation_mm=0.0,
            snowfall_cm=0.0,
            cape_jkg=None,
            cloud_cover_pct=None,
            cloud_cover_low_pct=None,
            nwp_ceiling_ft=None,
        )

        hourly = _snapshot_to_hourly(snap)
        assert hourly.nwp_cloud_diagnostics is None

    def test_pressure_levels_empty(self):
        snap = SimpleNamespace(
            forecast_hour=NOW,
            temperature_2m_c=10.0, dewpoint_2m_c=5.0,
            visibility_m=5000.0, wind_speed_10m_kt=8.0,
            wind_direction_10m_deg=180.0, wind_gusts_10m_kt=None,
            precipitation_mm=0.0, snowfall_cm=0.0,
            cape_jkg=None,
            cloud_cover_pct=None, cloud_cover_low_pct=None,
            nwp_ceiling_ft=1200.0,
        )
        hourly = _snapshot_to_hourly(snap)
        assert hourly.pressure_levels == []


# ---------------------------------------------------------------------------
# Phase B: Store snapshots
# ---------------------------------------------------------------------------


class TestStoreSnapshots:

    def test_stores_new_snapshots(self, db_session):
        snaps = [
            {
                "icao": "LFPG", "model": "gfs",
                "model_init_time": GFS_INIT,
                "forecast_hour": _utc(2026, 4, 2, 12, 0),
                "temperature_2m_c": 12.0, "dewpoint_2m_c": 7.0,
                "visibility_m": 9999.0, "wind_speed_10m_kt": 10.0,
                "wind_direction_10m_deg": 270.0, "wind_gusts_10m_kt": None,
                "precipitation_mm": 0.0, "snowfall_cm": 0.0,
                "cape_jkg": None,
                "cloud_cover_pct": 50.0, "cloud_cover_low_pct": 20.0,
                "nwp_ceiling_ft": 3000.0, "cloud_base_ft": 2800.0,
                "lcl_ft": 2000.0,
            },
        ]

        stored = _store_snapshots(snaps, db_session)
        assert stored == 1

        rows = db_session.execute(select(AirportForecastSnapshotRow)).scalars().all()
        assert len(rows) == 1
        assert rows[0].icao == "LFPG"
        assert rows[0].nwp_ceiling_ft == 3000.0
        assert rows[0].lcl_ft == 2000.0

    def test_duplicate_is_skipped(self, db_session):
        snap = {
            "icao": "EDDF", "model": "icon",
            "model_init_time": ICON_INIT,
            "forecast_hour": _utc(2026, 4, 2, 9, 0),
            "temperature_2m_c": 8.0, "dewpoint_2m_c": 4.0,
            "visibility_m": 15000.0,
        }

        assert _store_snapshots([snap], db_session) == 1
        assert _store_snapshots([snap], db_session) == 0  # duplicate

        rows = db_session.execute(select(AirportForecastSnapshotRow)).scalars().all()
        assert len(rows) == 1

    def test_empty_list(self, db_session):
        assert _store_snapshots([], db_session) == 0

    def test_mid_and_high_cover_are_stored(self, db_session):
        """#793: mid/high bulk cover reach the table (and so the archive)."""
        snap = {
            "icao": "LFPG", "model": "ecmwf",
            "model_init_time": GFS_INIT,
            "forecast_hour": _utc(2026, 4, 2, 12, 0),
            "cloud_cover_low_pct": 10.0,
            "cloud_cover_mid_pct": 55.0,
            "cloud_cover_high_pct": 80.0,
        }
        assert _store_snapshots([snap], db_session) == 1
        row = db_session.execute(select(AirportForecastSnapshotRow)).scalar_one()
        assert row.cloud_cover_mid_pct == 55.0
        assert row.cloud_cover_high_pct == 80.0

    def test_region_is_tagged_on_stored_rows(self, db_session):
        snap = {
            "icao": "KJFK", "model": "gfs",
            "model_init_time": GFS_INIT,
            "forecast_hour": _utc(2026, 4, 2, 12, 0),
            "temperature_2m_c": 20.0,
        }
        assert _store_snapshots([snap], db_session, region="us") == 1
        row = db_session.execute(select(AirportForecastSnapshotRow)).scalar_one()
        assert row.region == "us"

    def test_store_snapshots_defaults_region_eu(self, db_session):
        snap = {
            "icao": "LFPG", "model": "gfs",
            "model_init_time": GFS_INIT,
            "forecast_hour": _utc(2026, 4, 2, 12, 0),
        }
        assert _store_snapshots([snap], db_session) == 1
        assert db_session.execute(
            select(AirportForecastSnapshotRow)
        ).scalar_one().region == "eu"

    def test_insert_ignore_no_raise_on_conflict(self, db_session):
        """The shared INSERT-OR-IGNORE swallows a uq_afs_key collision (the Q9
        concurrent-writer guarantee), rather than raising IntegrityError."""
        row = {
            "icao": "LFPG", "region": "eu", "model": "gfs",
            "model_init_time": GFS_INIT,
            "forecast_hour": _utc(2026, 4, 2, 12, 0),
            "fetched_at": GFS_INIT,
        }
        snapshot_insert_ignore(db_session, [row])
        db_session.commit()
        # Same natural key again, bypassing any pre-filter — must NOT raise.
        snapshot_insert_ignore(db_session, [dict(row, temperature_2m_c=99.0)])
        db_session.commit()
        rows = db_session.execute(select(AirportForecastSnapshotRow)).scalars().all()
        assert len(rows) == 1  # second insert ignored, no duplicate, no crash


# ---------------------------------------------------------------------------
# Phase D: Scoring
# ---------------------------------------------------------------------------


def _insert_snapshot(db_session, **overrides):
    defaults = dict(
        icao="LFPG", model="gfs",
        model_init_time=GFS_INIT,
        forecast_hour=NOW,
        fetched_at=NOW,
        temperature_2m_c=12.0, dewpoint_2m_c=7.0,
        visibility_m=9999.0, wind_speed_10m_kt=10.0,
        wind_direction_10m_deg=270.0, wind_gusts_10m_kt=None,
        precipitation_mm=0.0, snowfall_cm=0.0,
        cape_jkg=None,
        cloud_cover_pct=50.0, cloud_cover_low_pct=20.0,
        nwp_ceiling_ft=3000.0, cloud_base_ft=2800.0,
        lcl_ft=2000.0,
    )
    defaults.update(overrides)
    row = AirportForecastSnapshotRow(**defaults)
    db_session.add(row)
    db_session.flush()
    return row


def _insert_observation(db_session, **overrides):
    defaults = dict(
        icao="LFPG",
        observation_time=NOW,
        collected_at=NOW,
        flight_category="VFR",
        ceiling_ft=3500,
        visibility_m=9999,
        wind_dir=260,
        wind_speed_kt=8,
        wind_gust_kt=None,
        temperature_c=11,
        dewpoint_c=6,
        weather=json.dumps([]),
    )
    defaults.update(overrides)
    row = VerificationObservationRow(**defaults)
    db_session.add(row)
    db_session.flush()
    return row


class TestScoreCycle:

    @patch("weatherbrief.airports.get_runway_ends", return_value={})
    def test_scores_snapshot_against_observation(self, mock_rwy, db_session):
        _insert_snapshot(db_session)
        _insert_observation(db_session)

        scores = _score_cycle(NOW, [], "/fake/db", db_session)

        assert scores >= 1
        rows = db_session.execute(select(VerificationScoreRow)).scalars().all()
        assert len(rows) == 1
        assert rows[0].source == "standalone"
        assert rows[0].model == "gfs"
        assert rows[0].days_out == 0  # same day as init

    @patch("weatherbrief.airports.get_runway_ends", return_value={})
    def test_scores_d1_snapshot(self, mock_rwy, db_session):
        """Snapshot from yesterday's init scores as D-1."""
        yesterday_init = GFS_INIT - timedelta(days=1)
        _insert_snapshot(db_session, model_init_time=yesterday_init)
        _insert_observation(db_session)

        _score_cycle(NOW, [], "/fake/db", db_session)

        row = db_session.execute(select(VerificationScoreRow)).scalar_one()
        assert row.days_out == 1

    @patch("weatherbrief.airports.get_runway_ends", return_value={})
    def test_lowest_base_delta_scores_few_sct_days(self, mock_rwy, db_session):
        """#793: a FEW-only report has no ceiling, but its base is scored."""
        _insert_snapshot(db_session, model="ecmwf", cloud_base_ft=2800.0)
        _insert_observation(
            db_session, ceiling_ft=None, lowest_cloud_base_ft=2000,
            cloud_layers='[{"amount":"FEW","base_ft":2000,"type":null}]',
        )

        _score_cycle(NOW, [], "/fake/db", db_session)

        row = db_session.execute(select(VerificationScoreRow)).scalar_one()
        assert row.cloud_base_delta_ft is None
        assert row.lowest_base_delta_ft == pytest.approx(800.0)

    @patch("weatherbrief.airports.get_runway_ends", return_value={})
    def test_no_double_scoring(self, mock_rwy, db_session):
        _insert_snapshot(db_session)
        _insert_observation(db_session)

        _score_cycle(NOW, [], "/fake/db", db_session)
        _score_cycle(NOW, [], "/fake/db", db_session)

        rows = db_session.execute(select(VerificationScoreRow)).scalars().all()
        assert len(rows) == 1

    @patch("weatherbrief.airports.get_runway_ends", return_value={})
    def test_no_scores_without_observations(self, mock_rwy, db_session):
        _insert_snapshot(db_session)
        # No observations

        scores = _score_cycle(NOW, [], "/fake/db", db_session)
        assert scores == 0

    @patch("weatherbrief.airports.get_runway_ends", return_value={})
    def test_cloud_base_and_lcl_deltas(self, mock_rwy, db_session):
        _insert_snapshot(db_session, cloud_base_ft=2800.0, lcl_ft=2000.0)
        _insert_observation(db_session, ceiling_ft=3000)

        _score_cycle(NOW, [], "/fake/db", db_session)

        row = db_session.execute(select(VerificationScoreRow)).scalar_one()
        # No elevation available (the fake db path fails the lookup) — legacy
        # datum-naive deltas.
        assert row.cloud_base_delta_ft == pytest.approx(-200.0)  # 2800 - 3000
        assert row.lcl_delta_ft == pytest.approx(-1000.0)  # 2000 - 3000

    @patch("weatherbrief.airports.get_airport_elevations", return_value={"LFPG": 1500.0})
    @patch("weatherbrief.airports.get_runway_ends", return_value={})
    def test_cloud_base_delta_converts_msl_model_to_agl(self, mock_rwy, mock_elev, db_session):
        """GFS cloud_base_ft is MSL; the METAR ceiling is AGL. (#441 #3)"""
        _insert_snapshot(db_session, model="gfs", cloud_base_ft=2800.0, lcl_ft=2000.0)
        _insert_observation(db_session, ceiling_ft=3000)

        _score_cycle(NOW, [], "/fake/db", db_session)

        row = db_session.execute(select(VerificationScoreRow)).scalar_one()
        # 2800 MSL - 1500 field = 1300 AGL, against a 3000 AGL METAR ceiling.
        assert row.cloud_base_delta_ft == pytest.approx(-1700.0)
        # lcl_ft is the Espy surface approximation — already AGL, so the field
        # elevation must NOT be subtracted a second time.
        assert row.lcl_delta_ft == pytest.approx(-1000.0)

    @patch("weatherbrief.airports.get_airport_elevations", return_value={"LFPG": 1500.0})
    @patch("weatherbrief.airports.get_runway_ends", return_value={})
    def test_cloud_base_delta_leaves_ecmwf_agl_alone(self, mock_rwy, mock_elev, db_session):
        """ECMWF cloud base is already AGL — it passes through unconverted."""
        _insert_snapshot(
            db_session, model="ecmwf", model_init_time=GFS_INIT,
            cloud_base_ft=2800.0, lcl_ft=2000.0,
        )
        _insert_observation(db_session, ceiling_ft=3000)

        _score_cycle(NOW, [], "/fake/db", db_session)

        row = db_session.execute(select(VerificationScoreRow)).scalar_one()
        assert row.cloud_base_delta_ft == pytest.approx(-200.0)  # 2800 - 3000
        assert row.lcl_delta_ft == pytest.approx(-1000.0)

    @patch("weatherbrief.airports.get_runway_ends", return_value={})
    def test_multiple_models_scored_independently(self, mock_rwy, db_session):
        _insert_snapshot(db_session, model="gfs")
        _insert_snapshot(db_session, model="icon", model_init_time=ICON_INIT)
        _insert_observation(db_session)

        _score_cycle(NOW, [], "/fake/db", db_session)

        rows = db_session.execute(select(VerificationScoreRow)).scalars().all()
        models = {r.model for r in rows}
        assert models == {"gfs", "icon"}

    @patch("weatherbrief.airports.get_runway_ends", return_value={})
    def test_taf_scoring(self, mock_rwy, db_session):
        _insert_snapshot(db_session)
        _insert_observation(
            db_session,
            taf_issue_time=NOW - timedelta(hours=1),
            taf_flight_category="VFR",
            taf_ceiling_ft=4000,
            taf_visibility_m=9999,
            taf_wind_dir=260,
            taf_wind_speed_kt=10,
            taf_wind_gust_kt=None,
        )

        _score_cycle(NOW, [], "/fake/db", db_session)

        taf_rows = db_session.execute(select(TafVerificationScoreRow)).scalars().all()
        assert len(taf_rows) == 1
        assert taf_rows[0].source == "standalone"


# ---------------------------------------------------------------------------
# Phase E: Prune
# ---------------------------------------------------------------------------


class TestPruneOldSnapshots:

    @patch("weatherbrief.tasks.standalone_verification.datetime")
    def test_prunes_old(self, mock_dt, db_session):
        mock_dt.now.return_value = NOW
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        old_time = NOW - timedelta(days=15)
        _insert_snapshot(db_session, fetched_at=old_time, forecast_hour=old_time)
        _insert_snapshot(
            db_session, fetched_at=NOW, icao="EDDF",
            forecast_hour=NOW,
        )

        pruned = _prune_old_snapshots(db_session)
        assert pruned == 1

        remaining = db_session.execute(select(AirportForecastSnapshotRow)).scalars().all()
        assert len(remaining) == 1
        assert remaining[0].icao == "EDDF"

    @patch("weatherbrief.tasks.standalone_verification.datetime")
    def test_nothing_to_prune(self, mock_dt, db_session):
        mock_dt.now.return_value = NOW
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        _insert_snapshot(db_session)
        assert _prune_old_snapshots(db_session) == 0


# ---------------------------------------------------------------------------
# Scheduler helper
# ---------------------------------------------------------------------------


class TestSecondsUntilNextSampleHour:

    def test_before_first_sample(self):
        from weatherbrief.scheduler import _seconds_until_next_sample_hour

        with patch("weatherbrief.scheduler.datetime") as mock_dt:
            mock_dt.now.return_value = _utc(2026, 4, 2, 4, 30)
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            secs = _seconds_until_next_sample_hour([6, 9, 12, 15, 18])

        # 04:30 → 06:00 = 1.5h = 5400s
        assert secs == pytest.approx(5400.0)

    def test_between_samples(self):
        from weatherbrief.scheduler import _seconds_until_next_sample_hour

        with patch("weatherbrief.scheduler.datetime") as mock_dt:
            mock_dt.now.return_value = _utc(2026, 4, 2, 10, 0)
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            secs = _seconds_until_next_sample_hour([6, 9, 12, 15, 18])

        # 10:00 → 12:00 = 2h = 7200s
        assert secs == pytest.approx(7200.0)

    def test_after_last_sample_wraps_to_tomorrow(self):
        from weatherbrief.scheduler import _seconds_until_next_sample_hour

        with patch("weatherbrief.scheduler.datetime") as mock_dt:
            mock_dt.now.return_value = _utc(2026, 4, 2, 19, 0)
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            secs = _seconds_until_next_sample_hour([6, 9, 12, 15, 18])

        # 19:00 → tomorrow 06:00 = 11h = 39600s
        assert secs == pytest.approx(39600.0)


# ---------------------------------------------------------------------------
# Verification stats source filtering
# ---------------------------------------------------------------------------


class TestVerificationStatsSourceFilter:

    def _insert_scores(self, db_session):
        """Insert observations and scores for both sources."""
        obs = _insert_observation(db_session)

        for source in ("flight", "standalone"):
            db_session.add(VerificationScoreRow(
                observation_id=obs.id,
                icao="LFPG",
                observation_time=NOW,
                model="gfs",
                model_init_time=GFS_INIT,
                lead_hours=6,
                days_out=0,
                source=source,
                obs_flight_category="VFR",
                model_flight_category="VFR",
                category_match=True,
                advisory_match=True,
                ceiling_delta_ft=100.0,
                visibility_delta_m=500.0,
                wind_speed_delta_kt=2.0,
                temperature_delta_c=1.0,
            ))
        db_session.flush()

    def test_category_accuracy_filters_by_source(self, db_session):
        from weatherbrief.tasks.verification_daily_rollup import rollup_day
        from weatherbrief.tasks.verification_stats import get_category_accuracy

        self._insert_scores(db_session)
        # The stats query reads from verification_daily_stats — roll up
        # the test date so the SUMs are present (post-#154).
        rollup_day(db_session, NOW.date())
        since = NOW - timedelta(hours=1)
        until = NOW + timedelta(hours=1)

        flight_rows = get_category_accuracy(db_session, since, until, source="flight")
        standalone_rows = get_category_accuracy(db_session, since, until, source="standalone")

        # Each source should have exactly 1 row (gfs D-0)
        assert len(flight_rows) == 1
        assert len(standalone_rows) == 1
        assert flight_rows[0].sample_count == 1
        assert standalone_rows[0].sample_count == 1

    def test_activity_summary_cycles_filtered(self, db_session):
        from weatherbrief.tasks.verification_stats import get_activity_summary

        # Insert cycle rows for both sources
        db_session.add(VerificationCycleRow(
            started_at=NOW, duration_ms=5000, source="flight",
        ))
        db_session.add(VerificationCycleRow(
            started_at=NOW, duration_ms=30000, source="standalone",
        ))
        db_session.flush()

        since = NOW - timedelta(hours=1)
        until = NOW + timedelta(hours=1)

        flight_summary = get_activity_summary(db_session, since, until, source="flight")
        standalone_summary = get_activity_summary(db_session, since, until, source="standalone")

        assert flight_summary.cycles_run == 1
        assert flight_summary.avg_cycle_duration_ms == pytest.approx(5000.0)
        assert standalone_summary.cycles_run == 1
        assert standalone_summary.avg_cycle_duration_ms == pytest.approx(30000.0)

    def test_activity_summary_obs_filtered_by_source(self, db_session):
        """Observation and airport counts only include obs with scores for that source.

        Unfiltered activity reads the daily rollups (#522), so roll the day up
        first — as the sibling category test does and as every cycle does in
        production. Before the read gate was removed this test passed only
        because the gate defaulted to the raw path.
        """
        from weatherbrief.tasks.verification_daily_rollup import rollup_day
        from weatherbrief.tasks.verification_stats import get_activity_summary

        self._insert_scores(db_session)
        rollup_day(db_session, NOW.date())

        since = NOW - timedelta(hours=1)
        until = NOW + timedelta(hours=1)

        flight_summary = get_activity_summary(db_session, since, until, source="flight")
        standalone_summary = get_activity_summary(db_session, since, until, source="standalone")

        # Both sources share the same observation, so each sees 1
        assert flight_summary.observations_collected == 1
        assert standalone_summary.observations_collected == 1
        assert flight_summary.airports_observed == 1
        assert standalone_summary.airports_observed == 1


# ---------------------------------------------------------------------------
# Full cycle (integration-level, mocked externals)
# ---------------------------------------------------------------------------


class TestRunStandaloneCycle:

    @patch("weatherbrief.tasks.standalone_verification._prune_old_snapshots", return_value=0)
    @patch("weatherbrief.tasks.standalone_verification._score_cycle", return_value=5)
    @patch("weatherbrief.tasks.standalone_verification._store_snapshots", return_value=100)
    @patch("weatherbrief.tasks.standalone_verification._fetch_grib_diagnostics", return_value=None)
    @patch("weatherbrief.tasks.standalone_verification._fetch_forecasts_for_model", return_value=([{"dummy": True}], 1))
    @patch("weatherbrief.fetch.model_status.fetch_model_metadata")
    @patch("flyfun_common.db.SessionLocal")
    def test_full_cycle_orchestration(
        self, mock_session_local, mock_meta, mock_fetch, mock_grib,
        mock_store_snap, mock_score, mock_prune,
    ):
        from weatherbrief.tasks.standalone_verification import run_standalone_cycle

        # Mock DB session
        mock_db = MagicMock()
        mock_session_local.return_value = mock_db
        mock_db.execute.return_value.scalar_one_or_none.return_value = None  # no existing snapshots

        # Mock model metadata
        mock_meta.return_value = {
            "gfs": SimpleNamespace(last_init_time=int(GFS_INIT.timestamp())),
        }

        airports = [WatchlistAirport(icao="LFPG", lat=49.01, lon=2.55)]
        result = run_standalone_cycle(airports, "/fake/db")

        assert result["models_fetched"] == 1
        assert result["snapshots_stored"] == 100
        # METAR fetch is no longer the cycle's job — owned by metar_ingest loop
        assert result["observations_stored"] == 0
        assert result["scores_created"] == 5
        assert result["duration_ms"] >= 0
        assert mock_db.commit.call_count >= 1

    def test_rejects_unonboarded_region(self):
        """The region guard lives in the library, not just the CLI: any caller
        passing an unonboarded region raises before fetching/storing anything, so
        EU data can't be silently tagged as another region."""
        from weatherbrief.tasks.standalone_verification import run_standalone_cycle

        with pytest.raises(ValueError, match="not onboarded"):
            run_standalone_cycle([], "/fake/db", region="us")

    @patch("weatherbrief.fetch.model_status.fetch_model_metadata")
    @patch("flyfun_common.db.SessionLocal")
    def test_skips_already_fetched_model(self, mock_session_local, mock_meta):
        from weatherbrief.tasks.standalone_verification import run_standalone_cycle

        mock_db = MagicMock()
        mock_session_local.return_value = mock_db
        # Simulate existing snapshot for this init time
        mock_db.execute.return_value.scalar_one_or_none.return_value = 1

        mock_meta.return_value = {
            "gfs": SimpleNamespace(last_init_time=int(GFS_INIT.timestamp())),
        }

        with patch("weatherbrief.tasks.standalone_verification._score_cycle", return_value=0), \
             patch("weatherbrief.tasks.standalone_verification._prune_old_snapshots", return_value=0), \
             patch("weatherbrief.tasks.standalone_verification._store_snapshots", return_value=0):
            result = run_standalone_cycle(
                [WatchlistAirport(icao="LFPG", lat=49.01, lon=2.55)],
                "/fake/db",
            )

        assert result["models_fetched"] == 0  # skipped

    @patch("weatherbrief.tasks.standalone_verification._prune_old_snapshots", return_value=0)
    @patch("weatherbrief.tasks.standalone_verification._score_cycle", return_value=7)
    @patch("flyfun_common.db.SessionLocal")
    def test_light_cycle_skips_fetch(
        self, mock_session_local, mock_score, mock_prune,
    ):
        """Light cycle (fetch_forecasts=False) skips Phase A+B and reads obs from DB."""
        from weatherbrief.tasks.standalone_verification import run_standalone_cycle

        mock_db = MagicMock()
        mock_session_local.return_value = mock_db

        airports = [WatchlistAirport(icao="LFPG", lat=49.01, lon=2.55)]
        result = run_standalone_cycle(airports, "/fake/db", fetch_forecasts=False)

        assert result["cycle_type"] == "light"
        assert result["models_fetched"] == 0
        assert result["snapshots_stored"] == 0
        # Light cycle no longer fetches METARs — that's the metar_ingest loop's job.
        assert result["observations_stored"] == 0
        assert result["scores_created"] == 7
        assert result["duration_ms"] >= 0

    @patch("weatherbrief.tasks.standalone_verification._prune_old_snapshots", return_value=0)
    @patch("weatherbrief.tasks.standalone_verification._score_cycle", return_value=5)
    @patch("weatherbrief.tasks.standalone_verification._store_snapshots", return_value=100)
    @patch("weatherbrief.tasks.standalone_verification._fetch_grib_diagnostics", return_value=None)
    @patch("weatherbrief.tasks.standalone_verification._fetch_forecasts_for_model", return_value=([{"dummy": True}], 1))
    @patch("weatherbrief.fetch.model_status.fetch_model_metadata")
    @patch("flyfun_common.db.SessionLocal")
    def test_full_cycle_returns_cycle_type(
        self, mock_session_local, mock_meta, mock_fetch, mock_grib,
        mock_store_snap, mock_score, mock_prune,
    ):
        """Full cycle sets cycle_type='full' in result."""
        from weatherbrief.tasks.standalone_verification import run_standalone_cycle

        mock_db = MagicMock()
        mock_session_local.return_value = mock_db
        mock_db.execute.return_value.scalar_one_or_none.return_value = None

        mock_meta.return_value = {
            "gfs": SimpleNamespace(last_init_time=int(GFS_INIT.timestamp())),
        }

        airports = [WatchlistAirport(icao="LFPG", lat=49.01, lon=2.55)]
        result = run_standalone_cycle(airports, "/fake/db")

        assert result["cycle_type"] == "full"


class TestRunStandalonePrefetch:
    """The compute node's pre-cycle warm: the cycle's own GFS/ICON legs, nothing stored."""

    AIRPORTS = [WatchlistAirport(icao="LFPG", lat=49.01, lon=2.55)]

    def _run(self, monkeypatch, *, grib_snapshots=None, existing=None, init=GFS_INIT):
        from weatherbrief.tasks import standalone_verification as sv

        if grib_snapshots is None:
            monkeypatch.delenv("WB_GRIB_SNAPSHOTS", raising=False)
        else:
            monkeypatch.setenv("WB_GRIB_SNAPSHOTS", grib_snapshots)
        mock_db = MagicMock()
        mock_db.execute.return_value.scalar_one_or_none.return_value = existing
        with patch("flyfun_common.db.SessionLocal", return_value=mock_db), \
             patch.object(sv, "select_grib_snapshot_init",
                          return_value=init) as mock_select, \
             patch.object(sv, "fetch_model_snapshots",
                          return_value=([{"dummy": True}], 0)) as mock_fetch, \
             patch.object(sv, "_store_snapshots") as mock_store:
            result = sv.run_standalone_prefetch(self.AIRPORTS, pool_soundings=True)
        return result, mock_db, mock_select, mock_fetch, mock_store

    def test_warms_grib_models_with_the_cycles_arguments(self, monkeypatch):
        from weatherbrief.fetch.grib import DecodePriority
        from weatherbrief.tasks.forecast_grid import MAP_FORECAST_DAYS

        result, mock_db, mock_select, mock_fetch, mock_store = self._run(monkeypatch)

        # ECMWF arrives by rsync: only the GRIB snapshot models are warmed,
        # each on the run the cycle's own selection picks.
        assert [c.args[0] for c in mock_select.call_args_list] == ["gfs", "icon"]
        assert [c.args[0] for c in mock_fetch.call_args_list] == ["gfs", "icon"]
        for call in mock_fetch.call_args_list:
            model, init_time, airports, _session = call.args
            assert init_time == GFS_INIT
            assert airports == self.AIRPORTS
            assert call.kwargs == {
                "days": MAP_FORECAST_DAYS.get(model, 4),
                "pool_soundings": True,
                "priority": DecodePriority.BACKGROUND,
            }
        mock_store.assert_not_called()
        mock_db.commit.assert_not_called()
        assert set(result["models"]) == {"gfs", "icon"}

    def test_respects_grib_snapshot_kill_switch(self, monkeypatch):
        _, _, mock_select, mock_fetch, _ = self._run(monkeypatch, grib_snapshots="0")
        mock_fetch.assert_not_called()
        mock_select.assert_not_called()

    def test_only_listed_models(self, monkeypatch):
        _, _, _, mock_fetch, _ = self._run(monkeypatch, grib_snapshots="gfs")
        assert [c.args[0] for c in mock_fetch.call_args_list] == ["gfs"]

    def test_skips_an_init_already_stored(self, monkeypatch):
        result, _, _, mock_fetch, _ = self._run(monkeypatch, existing=1)
        mock_fetch.assert_not_called()
        assert result["models"] == {"gfs": "already stored", "icon": "already stored"}

    def test_skips_a_model_with_no_grib_run_published(self, monkeypatch):
        result, _, _, mock_fetch, _ = self._run(monkeypatch, init=None)
        mock_fetch.assert_not_called()
        assert result["models"] == {
            "gfs": "no GRIB run published", "icon": "no GRIB run published",
        }

    def test_rejects_unonboarded_region(self):
        from weatherbrief.tasks.standalone_verification import run_standalone_prefetch

        with pytest.raises(ValueError, match="not onboarded"):
            run_standalone_prefetch([], region="us")


class _HeadSession:
    """A requests-like session whose HEAD answers 200 only for listed URLs."""

    def __init__(self, ok_urls):
        self.ok_urls = set(ok_urls)
        self.heads: list[str] = []

    def head(self, url, timeout=None):
        self.heads.append(url)
        return SimpleNamespace(status_code=200 if url in self.ok_urls else 404)


class TestSelectGribSnapshotInit:
    """Map-cycle runs come from the GRIB source, not Open-Meteo's metadata (§70)."""

    NOW = _utc(2026, 10, 28, 18, 43)

    @staticmethod
    def _gfs_urls(init, days):
        from weatherbrief.fetch.grib.grib_fetch import gfs_idx_url, gfs_published_step
        from weatherbrief.tasks.standalone_verification import _planned_valid_times

        last = _planned_valid_times(init, days, None)[-1]
        step = gfs_published_step(int((last - init).total_seconds() // 3600))
        d, h = init.strftime("%Y%m%d"), init.hour
        return [gfs_idx_url(d, h, 0), gfs_idx_url(d, h, step)]

    def test_gfs_newest_run_published_through_the_horizon(self):
        from weatherbrief.tasks.standalone_verification import select_grib_snapshot_init

        run_12z = _utc(2026, 10, 28, 12)
        session = _HeadSession(self._gfs_urls(run_12z, 6))
        # 18z is inside the publication delay: never probed.
        assert select_grib_snapshot_init("gfs", 6, now=self.NOW, session=session) == run_12z
        assert not any("t18z" in u for u in session.heads)

    def test_gfs_steps_back_when_the_last_step_is_not_up(self):
        from weatherbrief.tasks.standalone_verification import select_grib_snapshot_init

        run_12z, run_06z = _utc(2026, 10, 28, 12), _utc(2026, 10, 28, 6)
        ok = self._gfs_urls(run_12z, 6)[:1] + self._gfs_urls(run_06z, 6)
        session = _HeadSession(ok)
        assert select_grib_snapshot_init("gfs", 6, now=self.NOW, session=session) == run_06z

    def test_icon_skips_short_runs_and_takes_the_newest_main_run(self):
        from weatherbrief.fetch.grib.icon_eu_fetch import ICON_EU
        from weatherbrief.tasks import standalone_verification as sv

        probed: list[tuple[str, int, int]] = []

        def fake_probe(init_date, init_hour, session, variant, last_hour=0):
            assert variant is ICON_EU
            probed.append((init_date, init_hour, last_hour))
            return object()

        with patch("weatherbrief.fetch.grib.icon_eu_fetch.probe_icon_run", fake_probe):
            got = sv.select_grib_snapshot_init(
                "icon", 4, now=self.NOW, session=_HeadSession([]),
            )
        # 15z is past its delay but a short run (no 4-day horizon); 12z is main.
        assert got == _utc(2026, 10, 28, 12)
        assert [(d, h) for d, h, _ in probed] == [("20261028", 12)]
        assert probed[0][2] > 78  # the last bracket step of the map horizon

    def test_none_when_nothing_is_published(self):
        from weatherbrief.tasks.standalone_verification import select_grib_snapshot_init

        assert select_grib_snapshot_init(
            "gfs", 6, now=self.NOW, session=_HeadSession([]),
        ) is None


class TestSnapshotInitTime:

    @staticmethod
    def _om(init):
        return {m: SimpleNamespace(last_init_time=int(init.timestamp()))
                for m in ("gfs", "icon")}

    def test_grib_run_wins_without_asking_open_meteo(self, monkeypatch):
        from weatherbrief.tasks import standalone_verification as sv

        monkeypatch.delenv("WB_GRIB_SNAPSHOTS", raising=False)
        with patch.object(sv, "select_grib_snapshot_init", return_value=GFS_INIT), \
             patch("weatherbrief.fetch.model_status.fetch_model_metadata") as meta:
            assert sv._snapshot_init_time("gfs", 6) == GFS_INIT
        meta.assert_not_called()

    def test_open_meteo_when_no_grib_run(self, monkeypatch):
        from weatherbrief.tasks import standalone_verification as sv

        monkeypatch.delenv("WB_GRIB_SNAPSHOTS", raising=False)
        with patch.object(sv, "select_grib_snapshot_init", return_value=None), \
             patch("weatherbrief.fetch.model_status.fetch_model_metadata",
                   return_value=self._om(GFS_INIT)):
            assert sv._snapshot_init_time("icon", 4) == GFS_INIT

    def test_kill_switch_keeps_open_meteo(self, monkeypatch):
        from weatherbrief.tasks import standalone_verification as sv

        monkeypatch.setenv("WB_GRIB_SNAPSHOTS", "0")
        with patch.object(sv, "select_grib_snapshot_init") as mock_select, \
             patch("weatherbrief.fetch.model_status.fetch_model_metadata",
                   return_value=self._om(GFS_INIT)):
            assert sv._snapshot_init_time("gfs", 6) == GFS_INIT
        mock_select.assert_not_called()


def test_committed_watchlist_is_well_formed():
    """The file is edited by hand too: each airport once, under its own prefix."""
    from weatherbrief.tasks.airport_watchlist import DEFAULT_PREFIXES, get_configs_dir

    by_prefix = load_watchlist(get_configs_dir())
    icaos = [i for codes in by_prefix.values() for i in codes]
    assert set(by_prefix) <= set(DEFAULT_PREFIXES)
    assert all(len(i) == 4 and i.startswith(p) for p, codes in by_prefix.items() for i in codes)
    assert len(icaos) == len(set(icaos))
    # Missed by the one-off discovery of 2026-04-05, added 2026-12-28.
    assert {"LFQA", "LEZL", "LEBB", "EGSC"} <= set(icaos)


class TestRunMetarIngestCycle:

    @patch("weatherbrief.tasks.standalone_verification._fetch_and_store_observations", return_value=7)
    @patch("flyfun_common.db.SessionLocal")
    def test_records_cycle_row_with_metar_ingest_source(
        self, mock_session_local, mock_fetch_obs,
    ):
        """run_metar_ingest_cycle commits a cycle row tagged source='metar_ingest'."""
        from weatherbrief.tasks.standalone_verification import run_metar_ingest_cycle

        mock_db = MagicMock()
        mock_session_local.return_value = mock_db

        airports = [
            WatchlistAirport(icao="LFPG", lat=49.01, lon=2.55),
            WatchlistAirport(icao="EGLL", lat=51.47, lon=-0.46),
        ]
        result = run_metar_ingest_cycle(airports, "/fake/db")

        assert result["cycle_type"] == "metar_ingest"
        assert result["airports"] == 2
        assert result["observations_stored"] == 7
        assert result["duration_ms"] >= 0
        # _fetch_and_store_observations was called with the watchlist
        mock_fetch_obs.assert_called_once()
        # A cycle row was added (along with whatever the fetch helper added)
        assert mock_db.add.called
        added_rows = [c.args[0] for c in mock_db.add.call_args_list]
        cycle_rows = [r for r in added_rows if getattr(r, "source", None) == "metar_ingest"]
        assert len(cycle_rows) == 1


class TestEnrichWithSounding:

    def test_populates_sounding_fields(self):
        """_enrich_with_sounding extracts fields from pressure-level analysis."""
        from weatherbrief.tasks.standalone_verification import _enrich_with_sounding
        from weatherbrief.models.analysis import (
            CloudCoverage,
            ConvectiveRisk,
        )

        # Build a mock hourly with pressure levels that analyze_sounding can use
        snap = {"icao": "LFPG", "model": "gfs"}

        # Mock the sounding analysis result
        mock_sounding = SimpleNamespace(
            indices=SimpleNamespace(
                sounding_ceiling_ft=3500.0,
                freezing_level_ft=8000.0,
                cape_surface_jkg=150.0,
                cin_surface_jkg=-20.0,
                lifted_index=-2.5,
            ),
            dd_cloud_layers=[
                SimpleNamespace(base_ft=3500.0, coverage=CloudCoverage.BKN),
                SimpleNamespace(base_ft=8000.0, coverage=CloudCoverage.SCT),
            ],
            convective=SimpleNamespace(risk_level=ConvectiveRisk.MODERATE),
        )

        mock_hourly = SimpleNamespace(pressure_levels=[1, 2, 3])  # non-empty

        with patch("weatherbrief.analysis.sounding.analyze_sounding_lite", return_value=mock_sounding):
            _enrich_with_sounding(snap, mock_hourly, "gfs")

        assert snap["sounding_ceiling_ft"] == 3500.0
        assert snap["sounding_cloud_base_ft"] == 3500.0  # lowest BKN
        assert snap["freezing_level_ft"] == 8000.0
        assert snap["sounding_cape_jkg"] == 150.0
        assert snap["sounding_cin_jkg"] == -20.0
        assert snap["sounding_lifted_index"] == -2.5
        assert snap["sounding_convective_risk"] == ConvectiveRisk.MODERATE.value

    def test_no_pressure_levels_is_noop(self):
        """No pressure levels → snap unchanged."""
        from weatherbrief.tasks.standalone_verification import _enrich_with_sounding

        snap = {"icao": "LFPG", "model": "gfs"}
        mock_hourly = SimpleNamespace(pressure_levels=None)
        _enrich_with_sounding(snap, mock_hourly, "gfs")
        assert "sounding_ceiling_ft" not in snap

    def test_analysis_failure_preserves_surface_data(self):
        """Sounding analysis exception doesn't lose surface fields."""
        from weatherbrief.tasks.standalone_verification import _enrich_with_sounding

        snap = {"icao": "LFPG", "model": "gfs", "temperature_2m_c": 15.0}
        mock_hourly = SimpleNamespace(pressure_levels=[1, 2])

        with patch("weatherbrief.analysis.sounding.analyze_sounding_lite", side_effect=ValueError("bad data")):
            _enrich_with_sounding(snap, mock_hourly, "gfs")

        assert snap["temperature_2m_c"] == 15.0  # preserved
        assert "sounding_ceiling_ft" not in snap  # not added


class TestRunPostCycleTasks:
    """Cycle-aware post-cycle work (#448): rebuild only what the cycle changed."""

    def _run(self, cycle_type):
        from weatherbrief.tasks.standalone_verification import run_post_cycle_tasks

        with patch("flyfun_common.db.SessionLocal") as sl, \
             patch(
                 "weatherbrief.tasks.verification_daily_rollup.rollup_today_and_pending",
                 return_value=3,
             ) as rollup, \
             patch(
                 "weatherbrief.tasks.cache_builder.rebuild_all",
                 return_value={"duration_ms": 1},
             ) as rebuild:
            sl.return_value = MagicMock()
            run_post_cycle_tasks("/fake/db", cycle_type)
        return rollup, rebuild

    def test_forecast_cycle_skips_rollup_and_score_stats(self):
        rollup, rebuild = self._run("forecast")
        assert not rollup.called, "forecast cycles create no scores — no rollup"
        kwargs = rebuild.call_args.kwargs
        assert kwargs["include_score_stats"] is False
        assert kwargs["include_forecast_map"] is True

    def test_light_cycle_skips_forecast_map(self):
        rollup, rebuild = self._run("light")
        assert rollup.called
        kwargs = rebuild.call_args.kwargs
        assert kwargs["include_score_stats"] is True
        assert kwargs["include_forecast_map"] is False

    def test_full_cycle_rebuilds_everything(self):
        rollup, rebuild = self._run("full")
        assert rollup.called
        kwargs = rebuild.call_args.kwargs
        assert kwargs["include_score_stats"] is True
        assert kwargs["include_forecast_map"] is True


class TestPoolSoundingsGating:
    """pool_soundings must reach the fetchers ONLY when explicitly requested.

    The standalone CLI (disposable process, own pool) passes True; the
    scheduler's in-process fallback (STANDALONE_SUBPROCESS=0, shares the web
    app's interactive pool) relies on the default False — PR #450 review.
    """

    def _run(self, **cycle_kwargs):
        from weatherbrief.tasks.standalone_verification import run_standalone_cycle

        with patch("flyfun_common.db.SessionLocal") as mock_session_local, \
             patch("weatherbrief.fetch.model_status.fetch_model_metadata") as mock_meta, \
             patch("weatherbrief.tasks.standalone_verification._select_ecmwf_grib_run",
                   return_value=None), \
             patch("weatherbrief.tasks.standalone_verification._fetch_forecasts_for_model",
                   return_value=([], 0)) as mock_fetch, \
             patch("weatherbrief.tasks.standalone_verification._fetch_grib_diagnostics",
                   return_value=None), \
             patch("weatherbrief.tasks.standalone_verification._store_snapshots",
                   return_value=0), \
             patch("weatherbrief.tasks.standalone_verification._prune_old_snapshots",
                   return_value=0):
            mock_db = MagicMock()
            mock_session_local.return_value = mock_db
            mock_db.execute.return_value.scalar_one_or_none.return_value = None
            mock_meta.return_value = {
                "gfs": SimpleNamespace(last_init_time=int(GFS_INIT.timestamp())),
            }
            run_standalone_cycle(
                [WatchlistAirport(icao="LFPG", lat=49.01, lon=2.55)],
                "/fake/db",
                score_observations=False,
                **cycle_kwargs,
            )
        return mock_fetch

    def test_default_stays_inline(self):
        fetch = self._run()
        assert fetch.call_args.kwargs["pool_soundings"] is False

    def test_explicit_opt_in_threads_through(self):
        fetch = self._run(pool_soundings=True)
        assert fetch.call_args.kwargs["pool_soundings"] is True


class TestGribStepSnapping:
    """The verification grid samples daily, so offsets land 24 h apart and
    cross ICON-EU's hourly/3-hourly boundary at +78 h. f100 is not a published
    step — it 404'd ten times per run and left the far-day sample with no ICON
    cloud diagnostics. Steps below are ground truth from a live DWD probe
    (f099 -> 200, f100 -> 404, f102 -> 200)."""

    @pytest.mark.parametrize("raw,expected", [
        (4, 4), (28, 28), (52, 52), (76, 76),  # hourly region, unchanged
        (78, 78),                              # last hourly step
        (100, 99),                             # the reported 404
        (101, 102),                            # rounds to nearest, not floor
        (124, 120),                            # clamped to the 120 h horizon
    ])
    def test_icon_snaps_to_published_steps(self, raw, expected):
        from weatherbrief.tasks.standalone_verification import _grib_step_snapper
        assert _grib_step_snapper("icon")(raw) == expected

    @pytest.mark.parametrize("raw", [4, 28, 52, 76, 100])
    def test_gfs_is_identity_over_the_sampled_range(self, raw):
        """GFS is hourly through +120 h and this grid never samples past ~100 h,
        so its coarse region is out of reach — snapping would be wrong here."""
        from weatherbrief.tasks.standalone_verification import _grib_step_snapper
        assert _grib_step_snapper("gfs")(raw) == raw

    def test_snapped_hour_is_fetched_and_mapped_back(self):
        """The fetch and the lookup must agree. Snapping only the fetch would
        stop the 404s but still drop the data, because ``grib_data`` is keyed
        by the snapped step while the lookup recomputes the raw offset.
        """
        from weatherbrief.tasks.standalone_verification import _enrich_with_grib
        from weatherbrief.tasks.airport_watchlist import WatchlistAirport

        init = datetime(2026, 7, 22, 6, 0, tzinfo=timezone.utc)
        snapshots = [{
            "icao": "EBOS", "model": "icon",
            "forecast_hour": init + timedelta(hours=100),
        }]
        airports = [WatchlistAirport(icao="EBOS", lat=51.2, lon=2.86)]

        requested: list[list[int]] = []

        def fake_fetch(init_date, init_hour, hours, lats, lons, session=None,
                       priority=None):
            requested.append(list(hours))
            return {h: [SimpleNamespace(nwp_ceiling_ft=2500.0,
                                        cloud_base_ft=2000.0)] for h in hours}

        with patch(
            "weatherbrief.tasks.standalone_grib.fetch_icon_cloud_diag", fake_fetch,
        ):
            _enrich_with_grib(snapshots, "icon", init, airports, MagicMock())

        assert requested == [[99]], f"expected the snapped step, got {requested}"
        assert snapshots[0]["nwp_ceiling_ft"] == 2500.0, (
            "snapped hour fetched but never mapped back onto the snapshot"
        )


# --- sounding proxy must satisfy every attribute the scoring path reads ---


def test_sounding_proxy_supports_ceiling_extraction():
    """The proxy duck-types SoundingAnalysis for `_ceiling_from_sounding`.

    Regression: `_ceiling_from_sounding` was changed to read the *active*
    `cloud_layers` slot, which the proxy did not carry — every clear-sky
    snapshot row (no BKN/OVC deck, but a stored convective risk, so the proxy
    is still built) raised AttributeError and took down the scoring cycle.
    """
    from weatherbrief.analysis.airport_conditions import _ceiling_from_sounding
    from weatherbrief.models.analysis import CloudCoverage, ConvectiveRisk
    from weatherbrief.tasks.standalone_verification import (
        _CloudLayerProxy,
        _ConvectiveProxy,
        _IndicesProxy,
        _SoundingProxy,
    )

    # Clear sky: no deck at all, only a convective risk — the crashing shape.
    clear = _SoundingProxy(
        indices=_IndicesProxy(sounding_ceiling_ft=None),
        convective=_ConvectiveProxy(risk_level=ConvectiveRisk.NONE),
    )
    assert _ceiling_from_sounding(clear) is None

    # A stored deck with no stored ceiling falls through to the layer scan.
    deck = [_CloudLayerProxy(base_ft=1200.0, coverage=CloudCoverage.BKN)]
    assert _ceiling_from_sounding(
        _SoundingProxy(indices=_IndicesProxy(sounding_ceiling_ft=None),
                       dd_cloud_layers=deck, cloud_layers=deck)
    ) == 1200.0

    # A stored ceiling still wins over the layer scan.
    assert _ceiling_from_sounding(
        _SoundingProxy(indices=_IndicesProxy(sounding_ceiling_ft=900.0),
                       dd_cloud_layers=deck, cloud_layers=deck)
    ) == 900.0


def test_build_sounding_proxy_mirrors_active_slot_onto_dd():
    """Verification has no NWP layer data, so both slots hold the DD deck."""
    from types import SimpleNamespace

    from weatherbrief.tasks.standalone_verification import _build_sounding_proxy

    snap = SimpleNamespace(
        sounding_ceiling_ft=None,
        sounding_cloud_base_ft=1500.0,
        sounding_convective_risk=None,
    )
    proxy = _build_sounding_proxy(snap)
    assert proxy is not None
    assert [cl.base_ft for cl in proxy.cloud_layers] == [1500.0]
    assert proxy.cloud_layers == proxy.dd_cloud_layers


class TestScoreCycleIgnoresSpecis:
    """Standalone scoring must stay on the routine cadence (#562).

    `_score_cycle` keeps whichever observation is *closest* to cycle_time out
    of a ±90 min window. A SPECI is issued because conditions changed
    significantly, so admitting one lets it displace the routine report that
    would otherwise have been scored — depressing measured model skill by an
    artefact of collection policy rather than anything about the models.

    This is the half of the fix that a refactor could silently drop: unlike
    the flight path, which is protected structurally (SPECIs are never linked
    into flight_verification_map), the standalone path is protected only by a
    single `.where(routine_observation_filter())` clause.
    """

    @patch("weatherbrief.airports.get_runway_ends", return_value={})
    def test_a_nearer_speci_does_not_displace_the_routine_metar(
        self, mock_rwy, db_session,
    ):
        _insert_snapshot(db_session)
        # Routine report 20 min before the cycle; SPECI only 2 min before, so
        # it wins the "closest" contest unless it is filtered out first.
        _insert_observation(
            db_session,
            observation_time=NOW - timedelta(minutes=20),
            ceiling_ft=3500,
        )
        _insert_observation(
            db_session,
            observation_time=NOW - timedelta(minutes=2),
            ceiling_ft=200,
            flight_category="LIFR",
            report_type="SPECI",
        )

        _score_cycle(NOW, [], "/fake/db", db_session)

        row = db_session.execute(select(VerificationScoreRow)).scalar_one()
        assert row.observation_time == NOW - timedelta(minutes=20), (
            "the SPECI displaced the routine METAR — routine_observation_filter() "
            "is missing from _score_cycle's observation query"
        )

    @patch("weatherbrief.airports.get_runway_ends", return_value={})
    def test_a_speci_alone_produces_no_score(self, mock_rwy, db_session):
        _insert_snapshot(db_session)
        _insert_observation(db_session, report_type="SPECI")

        scores = _score_cycle(NOW, [], "/fake/db", db_session)

        assert scores == 0
        assert db_session.execute(
            select(VerificationScoreRow)
        ).scalars().all() == []

    @patch("weatherbrief.airports.get_runway_ends", return_value={})
    def test_null_report_type_is_still_scored(self, mock_rwy, db_session):
        """Pre-091 rows carry NULL — they must keep being scored as before."""
        _insert_snapshot(db_session)
        _insert_observation(db_session, report_type=None)

        scores = _score_cycle(NOW, [], "/fake/db", db_session)

        assert scores >= 1
