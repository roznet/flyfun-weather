"""D-0 METAR-vs-model comparison at the METAR's time, and the TAF trend (#1105).

Shaped on the 2026-12-15 EDMA→EDMS briefing: built 06:17Z for an 08:15Z
departure, the 05:50Z EDMA METAR (OVC022, MVFR) was compared with the models
at 08Z and reached the digest as "observations worse than the models at
departure", while the models' clearing by 08Z was right. Fictional route and
values otherwise.
"""

from datetime import datetime, timezone

import pytest

from weatherbrief.models import (
    HourlyForecast,
    ModelSource,
    RouteConfig,
    Waypoint,
    WaypointForecast,
)
from weatherbrief.models.analysis import PressureLevelData
from weatherbrief.models.observations import (
    AirportObservation,
    ObservationComparison,
    RouteObservations,
    TafChange,
    TafTrend,
)
from weatherbrief.tasks.route_weather import run_observation_comparison

euro_aip = pytest.importorskip("euro_aip.briefing.weather.models")
WeatherReport = euro_aip.WeatherReport


def _utc(hour, minute=0):
    return datetime(2026, 12, 15, hour, minute, tzinfo=timezone.utc)


@pytest.fixture
def route():
    return RouteConfig(
        name="Test",
        waypoints=[
            Waypoint(icao="EDMA", name="Augsburg", lat=48.425, lon=10.932),
            Waypoint(icao="EDMS", name="Straubing", lat=48.900, lon=12.518),
        ],
        cruise_altitude_ft=3000,
        flight_duration_hours=0.75,
    )


def _obs(metar_cat="MVFR", metar_time=_utc(5, 50), vis=9999):
    return RouteObservations(
        corridor_nm=30, fetch_time=_utc(6, 17),
        airports_found=1, airports_with_metar=1, airports_with_taf=0,
        airports=[AirportObservation(
            icao="EDMA", distance_from_route_nm=0.0, along_track_nm=0.0,
            nearest_waypoint_icao="EDMA", has_metar=True,
            metar_flight_category=metar_cat, metar_time=metar_time,
            metar_visibility_m=vis, metar_wind_speed_kt=3,
        )],
    )


def _forecast(hours: dict[int, float], levels=None):
    """GFS at EDMA, one HourlyForecast per {hour: visibility_m}."""
    return [WaypointForecast(
        waypoint=Waypoint(icao="EDMA", name="Augsburg", lat=48.425, lon=10.932),
        model=ModelSource.GFS, fetched_at=_utc(6),
        hourly=[
            HourlyForecast(
                time=_utc(h), visibility_m=v, wind_speed_10m_kt=4.0,
                pressure_levels=list(levels or []),
            )
            for h, v in sorted(hours.items())
        ],
    )]


class TestComparisonAtMetarTime:

    def test_morning_metar_is_compared_with_the_model_for_that_morning(self, route):
        """Model MVFR at 06Z, VFR by 08Z: the 05:50Z MVFR METAR confirms it."""
        result = run_observation_comparison(
            _obs("MVFR"), _forecast({6: 6000.0, 8: 27000.0}), _utc(8, 15), route,
        )
        comp = result.comparisons[0]
        assert comp.category_match == "CONFIRMING"
        assert comp.model_category == "MVFR"
        assert comp.model_category_at_eta == "VFR"
        assert comp.obs_time == _utc(5, 50)
        assert comp.model_time == _utc(6)
        assert comp.eta == _utc(8, 15)
        assert comp.hours_before_eta == 2.4
        assert not result.has_conflicts

    def test_disagreement_now_names_the_time_and_where_the_model_goes(self, route):
        """Model VFR at 06Z and 08Z against an MVFR METAR: still flagged, but
        as a 05:50Z disagreement with the model VFR by the ETA."""
        result = run_observation_comparison(
            _obs("MVFR"), _forecast({6: 27000.0, 8: 27000.0}), _utc(8, 15), route,
        )
        comp = result.comparisons[0]
        assert comp.category_match == "SIGNIFICANT"
        assert comp.detail == "METAR MVFR vs model VFR at 06Z; model VFR at ETA 0815Z"
        assert comp.context_line() == (
            "[SIGNIFICANT] EDMA 0550Z (2.4 h before ETA): "
            "METAR MVFR vs model VFR at 06Z; model VFR at ETA 0815Z"
        )

    def test_metar_in_the_eta_hour_keeps_the_old_reading(self, route):
        """Same model hour as the ETA: one comparison, no "at ETA" repeat."""
        result = run_observation_comparison(
            _obs("MVFR", metar_time=_utc(7, 50)), _forecast({6: 27000.0, 8: 27000.0}),
            _utc(8, 15), route,
        )
        comp = result.comparisons[0]
        assert comp.detail == "METAR MVFR vs model VFR"
        assert comp.model_category_at_eta is None
        assert comp.context_line() == "[SIGNIFICANT] EDMA 0750Z (at ETA): METAR MVFR vs model VFR"

    def test_no_metar_time_compares_at_the_eta_as_before(self, route):
        result = run_observation_comparison(
            _obs("MVFR", metar_time=None), _forecast({6: 6000.0, 8: 27000.0}),
            _utc(8, 15), route,
        )
        comp = result.comparisons[0]
        assert comp.model_category == "VFR"
        assert comp.category_match == "SIGNIFICANT"
        assert comp.obs_time is None and comp.hours_before_eta is None
        assert comp.context_line() == "[SIGNIFICANT] EDMA: METAR MVFR vs model VFR"

    @pytest.mark.parametrize("hours", [{8: 27000.0}, {2: 5000.0, 8: 27000.0}])
    def test_no_model_hour_near_the_metar_falls_back_to_the_eta_and_says_so(self, route, hours):
        """at_time clamps: an hour far from the METAR is not "the model then"."""
        result = run_observation_comparison(
            _obs("MVFR", metar_time=_utc(4, 50)), _forecast(hours), _utc(8, 15), route,
        )
        comp = result.comparisons[0]
        assert comp.model_time == _utc(8)
        assert comp.model_category_at_eta is None
        assert comp.detail == "METAR MVFR vs model VFR at ETA 0815Z"

    def test_capped_metar_visibility_has_no_difference_against_more(self, route):
        result = run_observation_comparison(
            _obs("VFR", vis=9999), _forecast({6: 27000.0, 8: 27000.0}), _utc(8, 15), route,
        )
        comp = result.comparisons[0]
        assert comp.visibility_delta_m is None
        assert "vis delta" not in comp.detail

    def test_capped_metar_visibility_keeps_a_model_that_has_less(self, route):
        result = run_observation_comparison(
            _obs("VFR", vis=9999), _forecast({6: 5000.0, 8: 27000.0}), _utc(8, 15), route,
        )
        comp = result.comparisons[0]
        assert comp.visibility_delta_m == 4999.0
        assert "vis delta +4999m" in comp.detail


class TestCeilingAtMetarHour:
    """The pipeline's sounding is the ETA's; the METAR hour gets its own,
    resolved on the profile's cloud source like the advisories."""

    @pytest.fixture
    def dd_deck_sounding(self, monkeypatch):
        """analyze_sounding returns the EGJB-shaped sounding: DD finds a
        503 ft BKN deck, the model's own cloud scheme only high cirrus."""
        from weatherbrief.analysis import sounding as sounding_mod
        from weatherbrief.models.analysis import (
            CloudCoverage,
            EnhancedCloudLayer,
            SoundingAnalysis,
            ThermodynamicIndices,
        )

        dd = [EnhancedCloudLayer(base_ft=503, top_ft=632, coverage=CloudCoverage.BKN)]
        nwp = [EnhancedCloudLayer(base_ft=34250, top_ft=36709,
                                  coverage=CloudCoverage.SCT, source="nwp_3d")]
        calls = []

        def fake(levels, hourly=None, icing_severity_enhance=False, model_key=None):
            calls.append((hourly.time, model_key))
            return SoundingAnalysis(
                cloud_layers=list(dd), dd_cloud_layers=list(dd), nwp_cloud_layers=list(nwp),
                indices=ThermodynamicIndices(
                    sounding_ceiling_ft=503.0, dd_sounding_ceiling_ft=503.0,
                    nwp_sounding_ceiling_ft=None,
                ),
            )

        monkeypatch.setattr(sounding_mod, "analyze_sounding", fake)
        return calls

    LEVELS = [PressureLevelData(pressure_hpa=850, temperature_c=2.0)]

    def test_dd_profile_sees_the_deck_at_the_metar_hour(self, route, dd_deck_sounding):
        result = run_observation_comparison(
            _obs("IFR"), _forecast({6: 27000.0, 8: 27000.0}, self.LEVELS), _utc(8, 15), route,
            cloud_source="dd",
        )
        comp = result.comparisons[0]
        assert comp.model_category == "IFR"
        assert comp.category_match == "CONFIRMING"
        assert dd_deck_sounding == [(_utc(6), "gfs")]

    def test_default_nwp_profile_does_not(self, route, dd_deck_sounding):
        result = run_observation_comparison(
            _obs("IFR"), _forecast({6: 27000.0, 8: 27000.0}, self.LEVELS), _utc(8, 15), route,
        )
        assert result.comparisons[0].model_category == "VFR"

    def test_failed_analysis_costs_only_the_sounding(self, route, monkeypatch):
        from weatherbrief.analysis import sounding as sounding_mod

        def boom(*a, **k):
            raise RuntimeError("bad profile")

        monkeypatch.setattr(sounding_mod, "analyze_sounding", boom)
        result = run_observation_comparison(
            _obs("MVFR"), _forecast({6: 27000.0, 8: 27000.0}, self.LEVELS), _utc(8, 15), route,
        )
        assert result.comparisons[0].model_category == "VFR"

    @pytest.mark.parametrize("eta_has_sounding", [True, False])
    def test_detail_says_when_the_ceiling_lost_its_sounding(self, route, monkeypatch, eta_has_sounding):
        from weatherbrief.models.analysis import RoutePointAnalysis, SoundingAnalysis
        from weatherbrief.tasks import route_weather

        monkeypatch.setattr(route_weather, "_sounding_at_hour", lambda *a, **k: None)
        point = RoutePointAnalysis(
            point_index=0, lat=48.425, lon=10.932, distance_from_origin_nm=0.0,
            waypoint_icao="EDMA", interpolated_time=_utc(8, 15), forecast_hour=_utc(8),
            track_deg=60.0,
            sounding={"gfs": SoundingAnalysis()} if eta_has_sounding else {},
        )
        result = run_observation_comparison(
            _obs("MVFR"), _forecast({6: 27000.0, 8: 27000.0}), _utc(8, 15), route,
            route_analyses=[point],
        )
        assert ("cloud diagnostics only" in result.comparisons[0].detail) is eta_has_sounding


class TestTafTrend:

    def _trend(self, raw, now=_utc(6, 17), eta=_utc(8, 15)):
        from weatherbrief.analysis.taf_reading import read_taf_trend

        return read_taf_trend(WeatherReport.from_taf(raw, reference=_utc(5, 30)), now, eta)

    def test_becmg_completing_after_the_eta_still_shows_the_clearing(self):
        """A neighbour's BECMG 08-11Z to SCT: at the ETA it is still BKN, the
        trend says it is going VFR."""
        trend = self._trend("TAF ZZAA 150525Z 1506/1612 25005KT 9999 BKN020 BECMG 1508/1511 SCT030")
        assert trend.direction == "improving"
        assert (trend.start_category, trend.end_category) == ("MVFR", "VFR")
        assert trend.changes == [TafChange(type="BECMG", start=_utc(8), end=_utc(11), category="VFR")]
        assert trend.text() == "BECMG 08-11Z [VFR]: improving (MVFR→VFR)"

    def test_no_change_is_steady(self):
        trend = self._trend("TAF ZZAB 150554Z 1506/1515 VRB03KT 9999 BKN020")
        assert trend.direction == "steady" and trend.changes == []
        assert trend.text() == "no BECMG/FM before ETA+1h, steady [MVFR]"

    def test_groups_past_eta_plus_one_hour_are_left_out(self):
        trend = self._trend(
            "TAF ZZAC 150522Z 1506/1612 VRB03KT 9999 SCT030 FM151000 27010KT 6000 BKN008"
        )
        assert trend.changes == [] and trend.direction == "steady"

    def test_fm_before_the_eta_deteriorating(self):
        trend = self._trend("TAF ZZAD 150522Z 1506/1612 VRB03KT 9999 SCT030 FM150900 27010KT 6000 BKN008")
        assert trend.direction == "deteriorating"
        assert trend.text() == "FM 0900Z [IFR]: deteriorating (VFR→IFR)"

    def test_overlapping_becmgs_end_with_the_last_to_complete(self):
        """The cloud lifts 08-09Z while the visibility is still improving
        07-12Z: read at 09Z that is IFR, once both are complete it is VFR."""
        trend = self._trend(
            "TAF ZZAH 150522Z 1506/1612 VRB03KT 3000 BR BKN008 "
            "BECMG 1507/1512 9999 NSW BECMG 1508/1509 SCT030"
        )
        assert [c.category for c in trend.changes] == ["VFR", "IFR"]
        assert (trend.start_category, trend.end_category) == ("IFR", "VFR")
        assert trend.direction == "improving"

    def test_text_is_in_utc_whatever_the_offset(self):
        from datetime import timedelta

        cet = timezone(timedelta(hours=1))
        trend = TafTrend(changes=[TafChange(
            type="BECMG", start=_utc(8).astimezone(cet), end=_utc(11).astimezone(cet),
        )])
        assert trend.text().startswith("BECMG 08-11Z")

    def test_tempo_is_not_a_trend(self):
        trend = self._trend("TAF ZZAE 150522Z 1506/1612 VRB03KT 9999 SCT030 TEMPO 1507/1510 BKN008")
        assert trend.changes == [] and trend.direction == "steady"

    def test_becmg_already_complete_is_left_out(self):
        raw = "TAF ZZAF 150522Z 1506/1612 VRB03KT 9999 BKN015 BECMG 1506/1507 SCT030"
        trend = self._trend(raw, now=_utc(7, 30))
        assert trend.changes == [] and trend.start_category == "VFR"

    def test_becmg_in_progress_counts_from_the_worse_state(self):
        """06:17Z inside BECMG 06-07Z: read as the worse of before/after."""
        raw = "TAF ZZAF 150522Z 1506/1612 VRB03KT 9999 BKN015 BECMG 1506/1507 SCT030"
        trend = self._trend(raw)
        assert trend.text() == "BECMG 06-07Z [VFR]: improving (MVFR→VFR)"

    def test_taf_not_valid_in_the_window_has_no_trend(self):
        assert self._trend("TAF ZZAG 150522Z 1512/1618 VRB03KT 9999 SCT030") is None

    def test_line_carries_the_trend(self):
        from weatherbrief.tasks.route_weather import _apply_taf_at_eta, _apply_taf_trend

        raw = "TAF ZZAA 150525Z 1506/1612 25005KT 9999 BKN020 BECMG 1508/1511 SCT030"
        taf = WeatherReport.from_taf(raw, reference=_utc(5, 30))
        obs = AirportObservation(
            icao="ZZAA", distance_from_route_nm=0.0, nearest_waypoint_icao="ZZAA", has_taf=True,
        )
        _apply_taf_at_eta(obs, taf, _utc(8, 15))
        _apply_taf_trend(obs, taf, _utc(6, 17), _utc(8, 15))
        assert obs.taf_at_eta_line() == (
            "TAF at ETA [MVFR]; trend: BECMG 08-11Z [VFR]: improving (MVFR→VFR)"
        )

    def test_trend_failure_costs_only_the_trend(self):
        from weatherbrief.tasks.route_weather import _apply_taf_trend

        obs = AirportObservation(icao="ZZAA", distance_from_route_nm=0.0, nearest_waypoint_icao="ZZAA")
        _apply_taf_trend(obs, object(), _utc(6), _utc(8))
        assert obs.taf_trend is None

    def test_old_pack_without_trend_reads_as_before(self):
        obs = AirportObservation(
            icao="ZZAA", distance_from_route_nm=0.0, nearest_waypoint_icao="ZZAA",
            taf_valid_at_eta=True, taf_prevailing_category_at_eta="VFR",
        )
        assert obs.taf_at_eta_line() == "TAF at ETA [VFR]"

    def test_trend_round_trips(self):
        trend = TafTrend(
            start_category="MVFR", end_category="VFR", direction="improving",
            changes=[TafChange(type="BECMG", start=_utc(8), end=_utc(11), category="VFR")],
        )
        assert TafTrend.model_validate_json(trend.model_dump_json()) == trend


def test_llm_context_prints_the_timed_line(route):
    from weatherbrief.digest.prompt_builder import _format_observations_context

    obs = run_observation_comparison(
        _obs("MVFR"), _forecast({6: 27000.0, 8: 27000.0}), _utc(8, 15), route,
    )
    text = _format_observations_context(obs)
    assert (
        "  [SIGNIFICANT] EDMA 0550Z (2.4 h before ETA): "
        "METAR MVFR vs model VFR at 06Z; model VFR at ETA 0815Z"
    ) in text
    assert "vis delta" not in text


def test_comparison_round_trips_with_its_times():
    comp = ObservationComparison(
        icao="EDMA", category_match="SIGNIFICANT", obs_time=_utc(5, 50),
        model_time=_utc(6), eta=_utc(8, 15), hours_before_eta=2.4,
        model_category_at_eta="VFR",
    )
    assert ObservationComparison.model_validate_json(comp.model_dump_json()) == comp
