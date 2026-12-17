"""Cruise level changes from an ICAO Field-15 route string (#1106).

A pilot plans different cruise levels on different parts of a route with the
ICAO speed / level group: a leading ``N0120F100`` is the initial level, and
``BILGO/N0120F150`` changes the level **starting at** BILGO (the ICAO meaning
of the group: the point where the change is planned to begin). The speed part
is ignored in v1: the cruise speed stays the aircraft's.

``euro_aip.models.field15.parse_field15`` already tokenises the route and keeps
the ``/QUALIFIER`` of a point; this module reads the level out of the groups.
Pure, no DB: the waypoints are matched to route distances later, by the flight
path builder (``analysis.flight_path.resolve_level_changes``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from weatherbrief.models.flight_path import LevelChange

# Speed (N knots / K km/h / M Mach) then level (F flight level, A altitude in
# hundreds of feet, S / M metric in tens of metres). VFR as the level ("N0120VFR")
# changes the flight rules, not the level.
_GROUP_RE = re.compile(r"^(?:[NK]\d{4}|M\d{3})(?:(?P<kind>[FA])(?P<ft>\d{3})|(?P<mkind>[SM])(?P<m>\d{4})|VFR)$")
_FEET_PER_METRE = 3.28084


def group_level_ft(group: str) -> int | None:
    """Feet from a speed / level group (``N0120F100`` → 10000); None when it carries no level.

    Limited to the flight altitude bounds (``clamp_altitude_ft``).
    """
    from weatherbrief.models.flight_limits import clamp_altitude_ft

    m = _GROUP_RE.match((group or "").strip().upper())
    if not m:
        return None
    if m.group("kind"):
        return clamp_altitude_ft(int(m.group("ft")) * 100)
    if m.group("mkind"):
        return clamp_altitude_ft(round(int(m.group("m")) * 10 * _FEET_PER_METRE))
    return None  # VFR


def is_speed_level_group(token: str) -> bool:
    """True for a bare speed / level group, ``N0120VFR`` included."""
    return bool(_GROUP_RE.match((token or "").strip().upper()))


@dataclass
class RouteLevels:
    """The levels a route string asks for."""

    #: The initial level: a leading group, or a group on the departure point.
    initial_ft: int | None = None
    #: Level changes at points after the first one, in route order.
    changes: list[LevelChange] = field(default_factory=list)

    @property
    def stepped(self) -> bool:
        return bool(self.changes)


def parse_route_levels(raw_route: str | None, departure: str | None = None) -> RouteLevels:
    """The initial level and the level changes of a Field-15 route string.

    A group before any point, on ``departure`` (the flight's first waypoint,
    when the route string names it), or standing alone right after the
    departure (``EGTK N0120F060 DCT MID``: a filed Field-15 route pasted after
    the airport) is the initial level. A group on any later point is a change
    starting there. A change that repeats the
    level already in force is dropped, as is a group with no level (VFR).
    """
    from euro_aip.models.field15 import TokenKind, parse_field15

    out = RouteLevels()
    if not raw_route or not raw_route.strip():
        return out
    dep = (departure or "").strip().upper() or None
    seen_point = False
    # Only the departure so far: a bare group here still opens the route.
    only_departure = False
    current: int | None = None
    for tok in parse_field15(raw_route):
        if tok.kind in (TokenKind.WAYPOINT, TokenKind.COORDINATE):
            level = group_level_ft(tok.qualifier) if tok.qualifier else None
            is_departure = not seen_point and dep is not None and tok.value == dep
            only_departure = is_departure
            seen_point = True
            if level is None:
                continue
            if is_departure:
                out.initial_ft = level
                current = level
                continue
            if level == current:
                continue
            out.changes.append(LevelChange(waypoint=tok.value, level_ft=level))
            current = level
        elif tok.kind is TokenKind.SPEED_LEVEL and (not seen_point or only_departure):
            level = group_level_ft(tok.value)
            if level is not None:
                out.initial_ft = level
                current = level
    return out


@dataclass
class PlacedLevels:
    """The level plan placed on a flight's waypoints."""

    initial_ft: int | None = None
    #: Changes kept: at a flight waypoint, before the destination.
    changes: list[LevelChange] = field(default_factory=list)
    #: Changes whose point is not on the flight (an unrecognised or off-route
    #: token, e.g. a typo): lost with it, so the route preview says so.
    unplaced: list[LevelChange] = field(default_factory=list)


def place_level_changes(
    raw_route: str | None, waypoints: list[str], cruise_altitude_ft: int,
) -> PlacedLevels:
    """The route string's levels placed on the flight's (resolved) waypoints.

    Changes are kept only at points the waypoint list still has, in order, and
    not at the destination (nothing is flown after it). A change equal to the
    level in force before it is dropped. A change at a point the list lacks is
    reported in ``unplaced``.
    """
    wps = [w.upper() for w in waypoints]
    levels = parse_route_levels(raw_route, wps[0] if wps else None)
    out = PlacedLevels(initial_ft=levels.initial_ft)
    current = out.initial_ft if out.initial_ft is not None else cruise_altitude_ft
    pos = 1
    for ch in levels.changes:
        try:
            j = wps.index(ch.waypoint.upper(), pos)
        except ValueError:
            if ch.waypoint.upper() not in wps:
                out.unplaced.append(ch)
            continue
        if j >= len(wps) - 1:
            continue
        pos = j + 1
        if ch.level_ft == current:
            continue
        out.changes.append(ch)
        current = ch.level_ft
    return out


def level_changes_for_flight(
    raw_route: str | None, waypoints: list[str], cruise_altitude_ft: int,
) -> tuple[int | None, list[LevelChange]]:
    """``(initial_ft, changes)`` to store on a flight saved with ``raw_route``
    (see ``place_level_changes``)."""
    placed = place_level_changes(raw_route, waypoints, cruise_altitude_ft)
    return placed.initial_ft, placed.changes
