"""Advisories read the planned level of each segment of a stepped flight (#1106)."""

from __future__ import annotations

import pytest

from weatherbrief.analysis.advisories import RouteContext
from weatherbrief.analysis.advisories.vfr_feasibility import VFRFeasibilityEvaluator
from weatherbrief.analysis.advisories.vmc_cruise import VMCCruiseEvaluator
from weatherbrief.analysis.flight_path import PRESETS, compute_flight_path
from weatherbrief.digest.prompt_builder import _flight_path_header_line
from weatherbrief.models import (
    AdvisoryStatus,
    AircraftEquipage,
    CloudCoverage,
    EnhancedCloudLayer,
    LevelChange,
    RouteConfig,
    Waypoint,
)
from weatherbrief.models.flight_path import FlightPathSummary
from weatherbrief.tasks.route_weather import _sigmet_altitude_band

from .conftest import _make_elevation, _make_rpa, _make_sounding

N = 21  # 0..200 nm every 10 nm
LOW, HIGH = 6000, 12000
EQUIPAGE = AircraftEquipage(known=True, fiki=False, ceiling_ft=20000)


def _path(stepped: bool):
    levels = [(100.0, float(HIGH))] if stepped else None
    return compute_flight_path(
        [i * 10.0 for i in range(N)], LOW, PRESETS["hp_piston"], 500, 500,
        cruise_ias_kt=120, levels=levels, level_waypoints=["ZZMID"] if stepped else None,
    )


def _ctx(soundings: dict[int, dict], *, stepped=True, live=False) -> RouteContext:
    analyses = [
        _make_rpa(i, i * 10.0, {"gfs": _make_sounding(**soundings.get(i, {}))})
        for i in range(N)
    ]
    return RouteContext(
        analyses=analyses, cross_sections=[], elevation=_make_elevation(500, 21, 200),
        models=["gfs"], cruise_altitude_ft=LOW, flight_ceiling_ft=18000,
        total_distance_nm=200.0, cruise_speed_ias_kt=120, equipage=EQUIPAGE,
        flight_path=_path(stepped), flight_path_live=live,
    )


def _deck(base, top):
    return [EnhancedCloudLayer(base_ft=base, top_ft=top, coverage=CloudCoverage.OVC)]


# A deck at the high level, over the second half only.
HIGH_DECK = {i: {"cloud_layers": _deck(11000, 13000)} for i in range(12, 19)}
# A deck at the low level, over the first half only.
LOW_DECK = {i: {"cloud_layers": _deck(5000, 7000)} for i in range(4, 7)}


def test_context_reads_the_level_in_force_at_each_point():
    ctx = _ctx({})
    assert ctx.stepped
    assert ctx.cruise_level_ft(5) == LOW
    assert ctx.cruise_level_ft(15) == HIGH
    assert ctx.highest_cruise_level_ft == HIGH
    assert LOW < ctx.mean_cruise_level_ft < HIGH
    flat = _ctx({}, stepped=False)
    assert not flat.stepped
    assert flat.cruise_level_ft(15) == LOW == flat.highest_cruise_level_ft == flat.mean_cruise_level_ft


@pytest.mark.parametrize("live", [False, True])
def test_vmc_finds_cloud_at_the_step_level_and_not_below_it(live):
    stepped = VMCCruiseEvaluator.evaluate(_ctx(HIGH_DECK, live=live), {}).per_model[0]
    flat = VMCCruiseEvaluator.evaluate(_ctx(HIGH_DECK, stepped=False, live=live), {}).per_model[0]
    assert stepped.affected_points > 0 and "IMC" in stepped.detail
    assert flat.status == AdvisoryStatus.GREEN and flat.affected_points == 0
    if not live:  # flat-mode grading at the step level: 70 nm in cloud
        assert stepped.status == AdvisoryStatus.AMBER


def test_vmc_low_deck_only_counts_where_the_low_level_is_flown():
    both = {**LOW_DECK, **{i: {"cloud_layers": _deck(5000, 7000)} for i in range(14, 17)}}
    stepped = VMCCruiseEvaluator.evaluate(_ctx(both), {}).per_model[0]
    flat = VMCCruiseEvaluator.evaluate(_ctx(both, stepped=False), {}).per_model[0]
    assert stepped.affected_points == 3  # only the first half is at 6,000 ft
    assert flat.affected_points == 6


def test_vfr_enroute_axis_reads_the_step_level():
    stepped = VFRFeasibilityEvaluator.evaluate(_ctx(HIGH_DECK), {}).per_model[0]
    flat = VFRFeasibilityEvaluator.evaluate(_ctx(HIGH_DECK, stepped=False), {}).per_model[0]
    assert stepped.status != AdvisoryStatus.GREEN
    assert flat.status == AdvisoryStatus.GREEN


def test_single_level_context_is_unchanged_by_the_plan_support():
    ctx = _ctx(LOW_DECK, stepped=False)
    assert [ctx.cruise_level_ft(i) for i in range(N)] == [float(LOW)] * N


def test_digest_names_the_plan_and_an_unreached_level():
    path = compute_flight_path(
        [i * 10.0 for i in range(N)], LOW, PRESETS["hp_piston"], 500, 500,
        cruise_ias_kt=120, levels=[(100.0, float(HIGH)), (110.0, float(LOW))],
        level_waypoints=["ZZMID", "ZZTWO"],
    )
    line = _flight_path_header_line(_manifest(FlightPathSummary.of(path, live=False)))
    assert "LEVEL PLAN: 6,000 ft initial" in line
    assert "12,000 ft from ZZMID" in line and "reachable" in line
    assert "FLIGHT PATH: top" not in line  # climb/descent sentence stays live-only
    flat = _flight_path_header_line(_manifest(FlightPathSummary.of(_path(False), live=False)))
    assert flat == ""


def _manifest(summary):
    class _M:
        flight_path = summary
    return _M()


def test_sigmet_band_reaches_the_highest_step():
    wps = [Waypoint(icao="ZZAA", name="A", lat=48.0, lon=2.0),
           Waypoint(icao="ZZBB", name="B", lat=49.0, lon=3.0)]
    flat = RouteConfig(name="t", waypoints=wps, cruise_altitude_ft=LOW)
    stepped = flat.model_copy(update={"level_changes": [LevelChange(waypoint="ZZBB", level_ft=HIGH)]})
    assert _sigmet_altitude_band(flat)[1] < _sigmet_altitude_band(stepped)[1]
    assert _sigmet_altitude_band(stepped)[1] == HIGH + 5000
