"""Climb, cruise and descent flight path of a briefing (#1005).

The path is computed on the server by ``weatherbrief.analysis.flight_path`` and
stored on the route-analyses manifest so recalculation and replays read the
same path. Old packs have none and read as today's flat cruise profile.
"""

from __future__ import annotations

import bisect
from typing import Literal

from pydantic import BaseModel, Field

FlightPhase = Literal["climb", "cruise", "descent"]
PathWind = Literal["consensus", "still_air"]


class HeadwindGrid(BaseModel):
    """The briefing's pooled headwind along the route, by distance and altitude (#1007).

    ``headwind_kt[i][j]`` is the headwind (kt, negative = tailwind) at
    ``distances_nm[i]`` and ``altitudes_ft[j]``: the median across the
    briefing's models of the forecast wind projected on the route track, read
    at the time the aircraft is planned there. A cell no model has a wind for
    is 0 (still air). Stored on the path so every recompute (altitude table,
    cruise override, replay) flies the same wind without the cross-sections.
    """

    distances_nm: list[float]
    altitudes_ft: list[float]
    headwind_kt: list[list[float]]
    models: list[str] = Field(default_factory=list)

    def headwind_at(self, distance_nm: float, altitude_ft: float) -> float:
        """Bilinear in distance and altitude, clamped to the grid's edges."""
        if not self.distances_nm or not self.altitudes_ft:
            return 0.0
        i0, i1, fi = _bracket(self.distances_nm, distance_nm)
        j0, j1, fj = _bracket(self.altitudes_ft, altitude_ft)
        rows = self.headwind_kt

        def _row(i: int) -> float:
            return rows[i][j0] + (rows[i][j1] - rows[i][j0]) * fj

        return _row(i0) + (_row(i1) - _row(i0)) * fi


def _bracket(axis: list[float], x: float) -> tuple[int, int, float]:
    """Indices around ``x`` on a sorted axis and the fraction between them."""
    if x <= axis[0]:
        return 0, 0, 0.0
    if x >= axis[-1]:
        n = len(axis) - 1
        return n, n, 0.0
    j = bisect.bisect_right(axis, x)
    a0, a1 = axis[j - 1], axis[j]
    return j - 1, j, 0.0 if a1 <= a0 else (x - a0) / (a1 - a0)


class AircraftPerformance(BaseModel):
    """Climb / descent performance the flight path is flown with.

    Resolved from the aircraft's own overrides (``aircraft``), over the preset
    picked in the aircraft form (``preset``), else the class preset of its
    ICAO category (``category``), else the unknown-aircraft default.
    Every figure is a still-air, ISA, POH-order planning number.
    """

    preset: str
    source: Literal["aircraft", "preset", "category", "default"] = "default"
    # Climb speed: IAS (kt). Jets: ``climb_ias_kt`` above ``low_alt_cap_ft``,
    # ``low_alt_ias_kt`` below it, and never above ``climb_mach``.
    climb_ias_kt: float
    # Rate of climb (fpm) at sea level and near the ceiling, linear between
    # (flat up to ``critical_alt_ft`` for a turbo piston, then linear).
    climb_rate_low_fpm: float
    climb_rate_high_fpm: float
    ceiling_ft: float
    critical_alt_ft: float | None = None
    # Descent: a fixed rate (pistons) or a fixed path angle (turbine).
    descent_mode: Literal["rate", "angle"] = "rate"
    descent_rate_fpm: float | None = None
    descent_angle_deg: float | None = None
    descent_rate_cap_fpm: float | None = None
    # Jet speed schedule (internal, not a pilot input).
    low_alt_ias_kt: float | None = None
    low_alt_cap_ft: float = 10000.0
    climb_mach: float | None = None
    cruise_mach: float | None = None
    turbo: bool = False


class LevelChange(BaseModel):
    """A planned cruise level change, starting at a route point (#1106).

    From an ICAO speed / level group (``BILGO/N0120F150``): the change begins
    at ``waypoint``. Stored on the flight (``Flight.level_changes``) and on the
    route config; the path builder places it on the route.
    """

    waypoint: str
    level_ft: int


class PathLevel(BaseModel):
    """One planned cruise level of a stepped path (#1106) and what was flown.

    ``start_nm`` / ``end_nm`` are where the level is in force (from the change
    point to the next one, or the route ends). ``reached_ft`` is the level the
    path actually flies there: lower than ``requested_ft`` when the aircraft
    cannot climb to it before the next change or the descent to the
    destination, or when it is above the aircraft's ceiling.
    """

    start_nm: float
    end_nm: float
    requested_ft: float
    reached_ft: float
    # The route point the level starts at; None for the initial level.
    waypoint: str | None = None

    @property
    def reached(self) -> bool:
        return abs(self.reached_ft - self.requested_ft) < LEVEL_REACHED_TOLERANCE_FT


#: A planned level within this many feet of the flown one counts as reached.
LEVEL_REACHED_TOLERANCE_FT = 50.0


class FlightPathPoint(BaseModel):
    """The path at one route point."""

    point_index: int
    distance_nm: float
    altitude_ft: float
    # Seconds after departure, scaled to the flight's planned duration.
    time_offset_s: float
    phase: FlightPhase


class FlightPath(BaseModel):
    """One climb, cruise and descent profile for the whole briefing.

    ``profile`` is the dense path ``[distance_nm, altitude_ft, time_s]`` in
    route order, in the path's own (unscaled) time. ``time_scale`` stretches it
    to the flight's planned duration when the pilot's duration differs from the
    computed one (#1005 decision 3); vertical rates are read unscaled, because
    they are the aircraft's performance, not a wind effect.
    """

    performance: AircraftPerformance
    cruise_altitude_ft: float
    cruise_ias_kt: float
    departure_elevation_ft: float = 0.0
    arrival_elevation_ft: float = 0.0
    total_distance_nm: float
    toc_nm: float
    tod_nm: float
    cruise_reached: bool = True
    peak_ft: float
    # Computed duration (with ``wind``), hours.
    duration_h: float
    time_scale: float = 1.0
    profile: list[list[float]] = Field(default_factory=list)
    points: list[FlightPathPoint] = Field(default_factory=list)
    # The wind the path was flown in (#1007): the pooled forecast
    # (``consensus``, with its grid) or none (``still_air``: no forecast
    # winds, an old pack, or the new-flight duration estimate).
    wind: PathWind = "still_air"
    wind_grid: HeadwindGrid | None = None
    # The planned levels of a stepped path (#1106), in route order; empty for
    # a single-level flight (``cruise_altitude_ft`` throughout). The first
    # level starts at 0 nm and is ``cruise_altitude_ft``.
    levels: list[PathLevel] = Field(default_factory=list)

    # --- reading the path -------------------------------------------------

    def _column(self, i: int) -> list[float]:
        return [p[i] for p in self.profile]

    def _interp(self, distance_nm: float, col: int) -> float:
        if not self.profile:
            return self.cruise_altitude_ft if col == 1 else 0.0
        dists = [p[0] for p in self.profile]
        d = min(max(distance_nm, dists[0]), dists[-1])
        j = bisect.bisect_left(dists, d)
        if j <= 0:
            return self.profile[0][col]
        if j >= len(dists):
            return self.profile[-1][col]
        d0, d1 = dists[j - 1], dists[j]
        v0, v1 = self.profile[j - 1][col], self.profile[j][col]
        if d1 <= d0:
            return v1
        return v0 + (v1 - v0) * (d - d0) / (d1 - d0)

    def altitude_at(self, distance_nm: float) -> float:
        """Path altitude (ft MSL) at a route distance."""
        return self._interp(distance_nm, 1)

    def time_at_s(self, distance_nm: float) -> float:
        """Seconds after departure at a route distance, scaled to the planned duration."""
        return self._interp(distance_nm, 2) * self.time_scale

    @property
    def stepped(self) -> bool:
        """True when the path flies more than one planned level (#1106)."""
        return len(self.levels) > 1

    def level_ft_at(self, distance_nm: float) -> float:
        """The cruise level in force at a route distance (#1106).

        The reached level of the planned level whose stretch holds the
        distance (a change applies from its point on). A single-level path is
        ``cruise_altitude_ft`` everywhere, as before #1106.
        """
        if not self.stepped:
            return self.cruise_altitude_ft
        for lv in reversed(self.levels):
            if distance_nm >= lv.start_nm - 1e-6:
                return lv.reached_ft
        return self.levels[0].reached_ft

    def _slope_phase(self, distance_nm: float) -> FlightPhase:
        """Phase from the profile's slope just after ``distance_nm`` (stepped paths)."""
        prof = self.profile
        if not prof:
            return "cruise"
        dists = [p[0] for p in prof]
        d = min(max(distance_nm, dists[0]), dists[-1])
        j = bisect.bisect_right(dists, d + 1e-9)
        if j >= len(prof):
            j = len(prof) - 1
        if j <= 0:
            j = 1
        da = prof[j][1] - prof[j - 1][1]
        if da > 1e-6:
            return "climb"
        if da < -1e-6:
            return "descent"
        return "cruise"

    def phase_at(self, distance_nm: float) -> FlightPhase:
        if self.stepped:
            return self._slope_phase(distance_nm)
        if distance_nm < self.toc_nm - 1e-6:
            return "climb"
        if distance_nm > self.tod_nm + 1e-6:
            return "descent"
        return "cruise"

    def point(self, point_index: int) -> FlightPathPoint | None:
        for p in self.points:
            if p.point_index == point_index:
                return p
        return None

    def slice(self, lo_nm: float, hi_nm: float) -> "PathSlice":
        """What the aircraft flies between two route distances.

        Splits the stretch into its climb, level and descent parts: the
        altitude band each vertical part spans, its (unscaled) minutes, and the
        level distance at cruise / peak.
        """
        lo_nm, hi_nm = min(lo_nm, hi_nm), max(lo_nm, hi_nm)
        if self.stepped:
            return self._stepped_slice(lo_nm, hi_nm)
        toc, tod = self.toc_nm, self.tod_nm
        climb = descent = None
        level_nm = 0.0
        c_lo, c_hi = lo_nm, min(hi_nm, toc)
        if c_hi > c_lo:
            a0, a1 = self.altitude_at(c_lo), self.altitude_at(c_hi)
            minutes = (self._interp(c_hi, 2) - self._interp(c_lo, 2)) / 60.0
            climb = VerticalPart(
                phase="climb", lo_nm=c_lo, hi_nm=c_hi,
                base_ft=min(a0, a1), top_ft=max(a0, a1), minutes=max(minutes, 0.0),
            )
        l_lo, l_hi = max(lo_nm, toc), min(hi_nm, tod)
        if l_hi > l_lo:
            level_nm = l_hi - l_lo
        d_lo, d_hi = max(lo_nm, tod), hi_nm
        if d_hi > d_lo:
            a0, a1 = self.altitude_at(d_lo), self.altitude_at(d_hi)
            minutes = (self._interp(d_hi, 2) - self._interp(d_lo, 2)) / 60.0
            descent = VerticalPart(
                phase="descent", lo_nm=d_lo, hi_nm=d_hi,
                base_ft=min(a0, a1), top_ft=max(a0, a1), minutes=max(minutes, 0.0),
            )
        return PathSlice(
            climb=climb, level_nm=level_nm, level_ft=self.peak_ft, descent=descent,
        )

    def _stepped_slice(self, lo_nm: float, hi_nm: float) -> "PathSlice":
        """``slice`` for a stepped path (#1106): walk the profile's pieces.

        Every climbing piece in the stretch joins one climb part (its band the
        union, its minutes the sum), every descending piece one descent part,
        and the level pieces give ``level_nm``. ``level_ft`` is the altitude of
        the longest level piece: a stretch holding two levels also holds the
        climb or descent between them, whose band spans both.
        """
        prof = self.profile
        pieces: list[tuple[float, float, float, float, float, float]] = []
        for (d0, a0, t0), (d1, a1, t1) in zip(prof, prof[1:]):
            if d1 <= lo_nm or d0 >= hi_nm or d1 <= d0:
                continue
            c0, c1 = max(d0, lo_nm), min(d1, hi_nm)
            if c1 <= c0:
                continue
            f0, f1 = (c0 - d0) / (d1 - d0), (c1 - d0) / (d1 - d0)
            pieces.append((
                c0, c1, a0 + (a1 - a0) * f0, a0 + (a1 - a0) * f1,
                t0 + (t1 - t0) * f0, t0 + (t1 - t0) * f1,
            ))
        parts: dict[str, list[float]] = {}
        level_nm = 0.0
        level_by_alt: dict[float, float] = {}
        for c0, c1, b0, b1, s0, s1 in pieces:
            if abs(b1 - b0) <= 1e-6:
                level_nm += c1 - c0
                key = round(b0, 1)
                level_by_alt[key] = level_by_alt.get(key, 0.0) + (c1 - c0)
                continue
            phase = "climb" if b1 > b0 else "descent"
            p = parts.get(phase)
            lo_a, hi_a = min(b0, b1), max(b0, b1)
            if p is None:
                parts[phase] = [c0, c1, lo_a, hi_a, max(s1 - s0, 0.0)]
            else:
                p[0] = min(p[0], c0)
                p[1] = max(p[1], c1)
                p[2] = min(p[2], lo_a)
                p[3] = max(p[3], hi_a)
                p[4] += max(s1 - s0, 0.0)
        verts = {
            ph: VerticalPart(
                phase=ph, lo_nm=v[0], hi_nm=v[1], base_ft=v[2], top_ft=v[3],
                minutes=v[4] / 60.0,
            )
            for ph, v in parts.items()
        }
        if level_by_alt:
            level_ft = max(level_by_alt.items(), key=lambda kv: (kv[1], kv[0]))[0]
        else:
            level_ft = self.altitude_at((lo_nm + hi_nm) / 2)
        return PathSlice(
            climb=verts.get("climb"), level_nm=level_nm, level_ft=level_ft,
            descent=verts.get("descent"),
        )


class FlightPathSummary(BaseModel):
    """The path in a few numbers, on the advisories manifest (digest, MCP)."""

    preset: str
    live: bool = False
    toc_nm: float
    tod_nm: float
    total_distance_nm: float
    peak_ft: float
    cruise_reached: bool = True
    duration_h: float
    wind: PathWind = "still_air"
    # The planned levels of a stepped flight (#1106), requested vs reached;
    # empty for a single-level flight.
    levels: list[PathLevel] = Field(default_factory=list)

    @classmethod
    def of(cls, path: "FlightPath", live: bool) -> "FlightPathSummary":
        return cls(
            preset=path.performance.preset, live=live, toc_nm=path.toc_nm,
            tod_nm=path.tod_nm, total_distance_nm=path.total_distance_nm,
            peak_ft=path.peak_ft, cruise_reached=path.cruise_reached,
            duration_h=path.duration_h * path.time_scale, wind=path.wind,
            levels=list(path.levels),
        )


class VerticalPart(BaseModel):
    """One climbing or descending part of a stretch of route."""

    phase: Literal["climb", "descent"]
    lo_nm: float
    hi_nm: float
    base_ft: float
    top_ft: float
    minutes: float

    @property
    def fpm(self) -> float:
        """Mean vertical rate over the part (ft/min, unscaled path time)."""
        if self.minutes <= 0:
            return 0.0
        return (self.top_ft - self.base_ft) / self.minutes


class PathSlice(BaseModel):
    climb: VerticalPart | None = None
    level_nm: float = 0.0
    level_ft: float = 0.0
    descent: VerticalPart | None = None

    @property
    def vertical(self) -> list[VerticalPart]:
        return [p for p in (self.climb, self.descent) if p is not None]

    @property
    def top_ft(self) -> float:
        tops = [p.top_ft for p in self.vertical]
        if self.level_nm > 0:
            tops.append(self.level_ft)
        return max(tops) if tops else self.level_ft
