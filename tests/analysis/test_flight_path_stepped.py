"""Stepped cruise levels on the flight path (#1106): the lower of two curves."""

from __future__ import annotations

import pytest

from weatherbrief.analysis.flight_path import (
    PRESETS,
    compute_flight_path,
    recompute_for_cruise,
    resolve_level_changes,
)
from weatherbrief.models import LevelChange, RoutePoint
from weatherbrief.models.flight_path import HeadwindGrid

HP = PRESETS["hp_piston"]
DIST = [float(x) for x in range(0, 301, 10)]


def _alt(path, d):
    return path.altitude_at(d)


def test_single_level_plan_is_exactly_the_flat_path():
    flat = compute_flight_path(DIST, 8000, HP, 200, 300)
    for levels in (None, [], [(0.0, 8000.0)], [(150.0, 8000.0)], [(300.0, 12000.0)]):
        same = compute_flight_path(DIST, 8000, HP, 200, 300, levels=levels)
        assert same.model_dump() == flat.model_dump()
    assert not flat.stepped and flat.levels == []


def test_step_climb_and_step_descent_start_at_their_points():
    path = compute_flight_path(
        DIST, 10000, HP, 200, 300, levels=[(100.0, 15000.0), (200.0, 8000.0)],
        level_waypoints=["AAA", "BBB"],
    )
    assert path.stepped and path.cruise_reached
    assert [lv.waypoint for lv in path.levels] == [None, "AAA", "BBB"]
    assert [lv.reached_ft for lv in path.levels] == [10000.0, 15000.0, 8000.0]
    # Level at 10,000 until AAA, then climbing; at 15,000 until BBB, then descending.
    assert _alt(path, 90) == pytest.approx(10000)
    assert path.phase_at(99.9) == "cruise"
    assert path.phase_at(100.0) == "climb"
    assert 10000 < _alt(path, 110) < 15000
    assert _alt(path, 190) == pytest.approx(15000)
    assert path.phase_at(200.0) == "descent"
    assert 8000 < _alt(path, 210) < 15000
    assert path.peak_ft == 15000
    # Ends on the fields.
    assert path.profile[0][1] == 200 and path.profile[-1][1] == 300
    # Times increase along the route.
    times = [p[2] for p in path.profile]
    assert times == sorted(times)
    # The level in force at each point.
    assert path.level_ft_at(50) == 10000
    assert path.level_ft_at(150) == 15000
    assert path.level_ft_at(250) == 8000


def test_unreachable_level_flies_as_high_as_it_can():
    # 60 nm: asking for 15,000 ft from nm 30 cannot be reached; the path
    # climbs and meets the descent to the destination.
    dist = [float(x) for x in range(0, 61, 10)]
    path = compute_flight_path(dist, 8000, HP, 0, 0, levels=[(30.0, 15000.0)])
    flat = compute_flight_path(dist, 8000, HP, 0, 0)
    assert not path.cruise_reached
    assert path.peak_ft <= 8000
    assert path.peak_ft == pytest.approx(flat.peak_ft, abs=5)
    assert path.profile[0][1] == 0 and path.profile[-1][1] == 0
    assert all(not lv.reached for lv in path.levels)


def test_level_above_ceiling_is_capped_and_reported():
    trainer = PRESETS["trainer_piston"]  # ceiling 13,000 ft
    dist = [float(x) for x in range(0, 401, 10)]
    path = compute_flight_path(dist, 6000, trainer, 0, 0, levels=[(100.0, 18000.0)])
    assert path.peak_ft <= trainer.ceiling_ft + 1e-6
    second = path.levels[1]
    assert second.requested_ft == 18000 and not second.reached
    assert second.reached_ft <= trainer.ceiling_ft + 1e-6


def test_step_climb_cut_short_by_the_next_change():
    # Climb to 15,000 at nm 100, but descend to 8,000 at nm 110: the descent
    # starts from wherever the climb got to.
    path = compute_flight_path(DIST, 10000, HP, 0, 0, levels=[(100.0, 15000.0), (110.0, 8000.0)])
    assert 10000 < path.levels[1].reached_ft < 15000
    assert not path.levels[1].reached
    assert path.peak_ft == pytest.approx(path.levels[1].reached_ft)
    assert path.levels[2].reached


@pytest.mark.parametrize("levels", [
    [(100.0, 15000.0), (110.0, 8000.0)],  # descent curve wins right after a cut-short climb
    [(250.0, 4000.0)],                     # step descent late in the route
    [(100.0, 15000.0), (200.0, 8000.0)],
])
def test_stepped_times_have_no_jump_where_the_curves_cross(levels):
    # The time along the route switches between the forward and the backward
    # curve; no wind and no planned duration, so no rescale hides a jump.
    path = compute_flight_path(DIST, 10000, HP, 0, 0, levels=levels)
    pts = path.profile
    assert all(b[2] > a[2] for a, b in zip(pts, pts[1:]))
    assert pts[-1][2] == pytest.approx(path.duration_h * 3600, abs=1)
    speeds = [(b[0] - a[0]) / ((b[2] - a[2]) / 3600) for a, b in zip(pts, pts[1:])]
    assert min(speeds) >= HP.climb_ias_kt - 1
    assert max(speeds) <= 220


def test_stepped_slice_parts():
    path = compute_flight_path(DIST, 10000, HP, 0, 0, levels=[(100.0, 15000.0), (200.0, 8000.0)])
    cell = path.slice(95, 105)
    assert cell.climb is not None and cell.descent is None
    assert cell.climb.base_ft == pytest.approx(10000)
    assert cell.level_ft == 10000 and cell.level_nm == pytest.approx(5)
    cell = path.slice(195, 215)
    assert cell.descent is not None and cell.climb is None
    assert cell.descent.top_ft == pytest.approx(15000)
    assert cell.level_ft == 15000


def test_recompute_keeps_the_plan_at_its_cruise_and_flattens_at_another():
    path = compute_flight_path(DIST, 10000, HP, 0, 0, levels=[(100.0, 15000.0)])
    grid = HeadwindGrid(distances_nm=[0.0, 300.0], altitudes_ft=[0.0, 20000.0],
                        headwind_kt=[[10.0, 10.0], [10.0, 10.0]])
    same = recompute_for_cruise(path, 10000, wind_grid=grid)
    assert same.stepped and same.levels[1].requested_ft == 15000
    other = recompute_for_cruise(path, 12000)
    assert not other.stepped and other.peak_ft == 12000


def test_resolve_level_changes_places_changes_in_route_order():
    pts = [
        RoutePoint(lat=0, lon=0, distance_from_origin_nm=0.0, waypoint_icao="EGTK"),
        RoutePoint(lat=0, lon=0, distance_from_origin_nm=40.0, waypoint_icao="AAA"),
        RoutePoint(lat=0, lon=0, distance_from_origin_nm=50.0),
        RoutePoint(lat=0, lon=0, distance_from_origin_nm=90.0, waypoint_icao="BBB"),
        RoutePoint(lat=0, lon=0, distance_from_origin_nm=120.0, waypoint_icao="LSGS"),
    ]
    levels, names = resolve_level_changes(pts, [
        LevelChange(waypoint="BBB", level_ft=9000),
        LevelChange(waypoint="AAA", level_ft=12000),  # before BBB: not after it, dropped
    ])
    assert levels == [(90.0, 9000.0)] and names == ["BBB"]
    assert resolve_level_changes(pts, []) == (None, None)
