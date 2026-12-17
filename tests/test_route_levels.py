"""Cruise level changes from ICAO speed / level groups (#1106)."""

from __future__ import annotations

import pytest

from weatherbrief.route_levels import (
    group_level_ft,
    is_speed_level_group,
    level_changes_for_flight,
    place_level_changes,
    parse_route_levels,
)


@pytest.mark.parametrize(("group", "feet"), [
    ("N0120F100", 10000),
    ("N0340F250", 25000),
    ("K0220A045", 4500),
    ("M082F350", 35000),
    ("N0120S0150", round(1500 * 3.28084)),
    ("N0120M0150", round(1500 * 3.28084)),
    ("N0120VFR", None),
    ("BILGO", None),
    ("", None),
])
def test_group_level_ft(group, feet):
    assert group_level_ft(group) == feet


def test_speed_level_group_includes_vfr():
    assert is_speed_level_group("N0166VFR")
    assert is_speed_level_group("N0120F100")
    assert not is_speed_level_group("UL612")


def test_leading_group_is_initial_level_and_qualifiers_are_changes():
    levels = parse_route_levels("N0120F100 DCT BILGO/N0120F150 UL612 XIDIL/N0120F080 DCT")
    assert levels.initial_ft == 10000
    assert [(c.waypoint, c.level_ft) for c in levels.changes] == [("BILGO", 15000), ("XIDIL", 8000)]
    assert levels.stepped


def test_group_on_departure_is_the_initial_level():
    levels = parse_route_levels("LFPG/N0340F250 DCT BILGO LSGS", departure="LFPG")
    assert levels.initial_ft == 25000
    assert levels.changes == []


def test_bare_group_after_the_departure_is_the_initial_level():
    """A filed route pasted after the airport: EGTK N0120F060 DCT ..."""
    levels = parse_route_levels(
        "ZZAA N0120F060 DCT MID DCT BILGO/N0120F120 DCT ZZBB", departure="ZZAA")
    assert levels.initial_ft == 6000
    assert [(c.waypoint, c.level_ft) for c in levels.changes] == [("BILGO", 12000)]


def test_without_a_leading_level_the_entered_altitude_flies_to_the_first_change():
    initial, changes = level_changes_for_flight(
        "ZZAA DCT MID DCT BILGO/N0120F120 DCT ZZBB", ["ZZAA", "MID", "BILGO", "ZZBB"], 8000)
    assert initial is None  # the entered 8,000 ft stays the cruise altitude
    assert [(c.waypoint, c.level_ft) for c in changes] == [("BILGO", 12000)]


def test_a_bare_group_later_in_the_route_is_not_the_initial_level():
    levels = parse_route_levels("ZZAA DCT MID N0120F060 DCT ZZBB", departure="ZZAA")
    assert levels.initial_ft is None


def test_repeated_level_and_vfr_group_are_not_changes():
    levels = parse_route_levels("N0120F100 AAA/N0120F100 BBB/N0120VFR CCC/N0120F120")
    assert [(c.waypoint, c.level_ft) for c in levels.changes] == [("CCC", 12000)]


def test_no_groups_is_not_stepped():
    levels = parse_route_levels("EGTK DCT LFPB DCT LSGS")
    assert levels.initial_ft is None
    assert not levels.stepped


def test_level_changes_for_flight_keeps_route_points_only():
    initial, changes = level_changes_for_flight(
        "EGTK/N0120F080 DCT LFPB/N0120F120 DCT ZZZZ/N0120F140 LSGS/N0120F050",
        ["EGTK", "LFPB", "LSGS"], 6000,
    )
    # Initial from the departure; ZZZZ is not a flight waypoint; nothing after
    # the destination.
    assert initial == 8000
    assert [(c.waypoint, c.level_ft) for c in changes] == [("LFPB", 12000)]


def test_place_level_changes_reports_a_change_on_a_point_not_on_the_route():
    # LZY is a typo (dropped by the resolver): its change is lost, and said so.
    # A change at the destination or repeating the level is not "unplaced".
    placed = place_level_changes(
        "EGTF OCK BIG/N0120F080 LZY/N0120F100 REM LFQB/N0120F050", ["EGTF", "OCK", "BIG", "REM", "LFQB"], 8000,
    )
    assert placed.changes == []
    assert [(c.waypoint, c.level_ft) for c in placed.unplaced] == [("LZY", 10000)]


def test_level_changes_for_flight_drops_a_change_to_the_cruise_level():
    initial, changes = level_changes_for_flight("EGTK DCT LFPB/N0120F080 LSGS", ["EGTK", "LFPB", "LSGS"], 8000)
    assert initial is None
    assert changes == []


def test_absurd_level_is_clamped():
    assert group_level_ft("N0120F999") == 60000
