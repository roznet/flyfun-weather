"""Climb, cruise and descent flight path from the aircraft (#1005).

A pure library function: no ``tasks/`` imports, no I/O. The briefing pipeline
computes one path per briefing (not per model) and the phase-1 advisories
(aircraft icing, cloud / VMC) read the weather where and when the aircraft
actually is, instead of treating every route point as being at cruise.

Model (ISA, in the briefing's pooled forecast wind when it has one):

* **Climb** at the preset's climb IAS (jets: 250 kt below FL100, then CAS until
  the Mach cap). Rate of climb falls linearly from ``climb_rate_low_fpm`` at
  sea level to ``climb_rate_high_fpm`` at the ceiling; a turbo piston holds
  the low rate up to its critical altitude, then falls linearly.
* **Cruise** at the aircraft's cruise IAS converted to TAS at cruise altitude
  (jets: the lower of that and the preset's cruise Mach).
* **Descent** at a fixed rate (pistons) or on a fixed path angle (turbine),
  flown at cruise speed (jets: Mach, then descent IAS, 250 kt below FL100).

Integrated in ``STEP_FT`` altitude steps and interpolated onto the route
points. A short leg where the climb and the descent meet before cruise flies
up to ``peak_ft`` (``cruise_reached=False``).

Wind (#1007): ``wind_at(distance_nm, altitude_ft) -> headwind_kt`` (default
still air). The pipeline builders pass the briefing's ``HeadwindGrid`` (the
models' median headwind along the route, ``analysis.wind.route_headwind_grid``),
which is stored on the path so ``recompute_for_cruise`` flies the same wind.

Every number below is a typical POH-order figure, not checked type by type,
and is meant to be tuned (decision of 2026-11-17: "we can tweak rates later").
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Callable, Sequence
from datetime import datetime

from weatherbrief.atmo import cas_to_mach_isa, cas_to_tas_isa, ias_to_tas_isa, mach_to_tas_isa
from weatherbrief.models.flight_path import (
    AircraftPerformance,
    FlightPath,
    FlightPathPoint,
    HeadwindGrid,
    LevelChange,
    PathLevel,
)

# Integration step (ft) and the floor below which the groundspeed never falls.
STEP_FT = 100.0
MIN_GROUNDSPEED_KT = 30.0
# Never let a rate fall to zero near or above the ceiling (the path would never end).
MIN_CLIMB_RATE_FPM = 100.0
# Dense profile kept on the stored path: one sample every this many feet.
PROFILE_KEEP_FT = 500.0
# A level stretch with wind is integrated in steps of this many nm.
LEVEL_STEP_NM = 2.0

#: Rate factor for a non-FIKI aircraft climbing or descending in icing (#1005
#: decision 5): the iced path is flown at the clean rate × this. FIKI aircraft
#: fly the clean rate. Read by the aircraft-icing card.
ICED_RATE_FACTOR = 0.7

#: Cruise IAS below which an SEP aircraft gets the trainer preset.
TRAINER_MAX_CRUISE_IAS_KT = 120.0

#: Cruise IAS above which an aircraft of unknown category is taken for a
#: turbine (#1161): no piston in the type table cruises this fast, so an
#: unlisted airliner or turboprop no longer gets the piston climb. The speed
#: is the aircraft's cruise speed as the pilot typed it (the form's
#: ``/presets`` call sends the same one): meant as IAS, but a book TAS typed
#: there can cross either threshold.
TURBINE_MIN_CRUISE_IAS_KT = 200.0
#: Cruise IAS from which that turbine is a jet; between the two it is a
#: single turboprop, the slowest-climbing turbine preset.
JET_MIN_CRUISE_IAS_KT = 250.0

HeadwindFn = Callable[[float, float], float]


# --- presets ----------------------------------------------------------------

#: The class presets of #1005. Keys are stable ids stored on the pack.
PRESETS: dict[str, AircraftPerformance] = {
    "trainer_piston": AircraftPerformance(
        preset="trainer_piston", climb_ias_kt=75, climb_rate_low_fpm=700,
        climb_rate_high_fpm=100, ceiling_ft=13000,
        descent_mode="rate", descent_rate_fpm=500,
    ),
    "hp_piston": AircraftPerformance(
        preset="hp_piston", climb_ias_kt=110, climb_rate_low_fpm=1000,
        climb_rate_high_fpm=100, ceiling_ft=17500,
        descent_mode="rate", descent_rate_fpm=500,
    ),
    "turbo_piston": AircraftPerformance(
        preset="turbo_piston", climb_ias_kt=120, climb_rate_low_fpm=1000,
        climb_rate_high_fpm=300, ceiling_ft=25000, critical_alt_ft=18000,
        descent_mode="rate", descent_rate_fpm=700, turbo=True,
    ),
    "twin_piston": AircraftPerformance(
        preset="twin_piston", climb_ias_kt=120, climb_rate_low_fpm=1300,
        climb_rate_high_fpm=100, ceiling_ft=20000,
        descent_mode="rate", descent_rate_fpm=700,
    ),
    "single_turboprop": AircraftPerformance(
        preset="single_turboprop", climb_ias_kt=150, climb_rate_low_fpm=2000,
        climb_rate_high_fpm=500, ceiling_ft=31000,
        descent_mode="angle", descent_angle_deg=3.0, descent_rate_cap_fpm=2500,
    ),
    "twin_turboprop": AircraftPerformance(
        preset="twin_turboprop", climb_ias_kt=160, climb_rate_low_fpm=2500,
        climb_rate_high_fpm=500, ceiling_ft=35000,
        descent_mode="angle", descent_angle_deg=3.0, descent_rate_cap_fpm=3000,
    ),
    # Not advertised (#1005 decision 8): present so the code handles Mach.
    "light_jet": AircraftPerformance(
        preset="light_jet", climb_ias_kt=260, climb_rate_low_fpm=3500,
        climb_rate_high_fpm=500, ceiling_ft=45000,
        descent_mode="angle", descent_angle_deg=3.0, descent_rate_cap_fpm=4000,
        low_alt_ias_kt=250, low_alt_cap_ft=10000, climb_mach=0.70, cruise_mach=0.70,
    ),
}

#: Presets offered in the aircraft form, in display order. ``light_jet`` is
#: not advertised (#1005 decision 8); it shows only for a JET type.
FORM_PRESETS: tuple[str, ...] = (
    "trainer_piston", "hp_piston", "turbo_piston", "twin_piston",
    "single_turboprop", "twin_turboprop",
)

#: Altitude a turbocharged piston holds its sea-level climb rate to, when the
#: pilot ticks Turbocharged on a preset that isn't turbo (turbo_piston's own).
TURBO_CRITICAL_ALT_FT = 18000.0

#: Typical cruise IAS (kt) per preset, used only when the aircraft has none.
DEFAULT_CRUISE_IAS_KT: dict[str, float] = {
    "trainer_piston": 100, "hp_piston": 150, "turbo_piston": 150, "twin_piston": 160,
    "single_turboprop": 200, "twin_turboprop": 220, "light_jet": 260,
}

_CATEGORY_PRESET = {
    "MEP": "twin_piston",
    "SET": "single_turboprop",
    "MET": "twin_turboprop",
    "JET": "light_jet",
}


def preset_for(category: str | None, cruise_ias_kt: float | None, turbo: bool = False) -> str:
    """Class preset id for an ICAO category (SEP / MEP / SET / MET / JET).

    SEP: turbo piston with the turbo flag, trainer below
    ``TRAINER_MAX_CRUISE_IAS_KT`` cruise IAS, high-performance piston
    otherwise. An unknown category (an unlisted type, "Other", the
    unknown-aircraft default) does the same, except that a cruise IAS above
    ``TURBINE_MIN_CRUISE_IAS_KT`` gives a turbine (#1161): light jet from
    ``JET_MIN_CRUISE_IAS_KT``, single turboprop below. The turbo flag is a
    piston setting, so it still wins.
    """
    cat = (category or "").upper()
    if cat in _CATEGORY_PRESET:
        return _CATEGORY_PRESET[cat]
    if turbo:
        return "turbo_piston"
    if cruise_ias_kt is not None and 0 < cruise_ias_kt < TRAINER_MAX_CRUISE_IAS_KT:
        return "trainer_piston"
    # Only SEP or an unknown category gets here: the others returned above.
    if cat != "SEP" and cruise_ias_kt is not None and cruise_ias_kt > TURBINE_MIN_CRUISE_IAS_KT:
        return "light_jet" if cruise_ias_kt >= JET_MIN_CRUISE_IAS_KT else "single_turboprop"
    return "hp_piston"


def resolve_performance(
    *,
    category: str | None,
    cruise_ias_kt: float | None,
    known: bool = True,
    turbo: bool = False,
    preset: str | None = None,
    ceiling_ft: float | None = None,
    climb_ias_kt: float | None = None,
    climb_rate_fpm: float | None = None,
    descent_rate_fpm: float | None = None,
    descent_angle_deg: float | None = None,
) -> AircraftPerformance:
    """The aircraft's performance: its overrides, over its class preset.

    ``known=False`` (no aircraft, or the placeholder) gives the unknown-aircraft
    default, same pattern as ``AircraftEquipage``: ``preset_for`` without a
    category, so high-performance piston, trainer at a low cruise IAS, or a
    turbine above ``TURBINE_MIN_CRUISE_IAS_KT``.

    ``preset`` is the one the pilot picked in the form (``source="preset"``);
    then ``turbo`` is a value like the others: different from the preset's own
    flag, it holds the climb rate flat to ``TURBO_CRITICAL_ALT_FT`` (or drops
    it) and makes the result custom. Without ``preset``, the ICAO type picks
    it and ``turbo`` selects the turbo piston for an SEP.

    ``climb_rate_fpm`` replaces the sea-level rate; the near-ceiling rate keeps
    the preset's proportion. A descent angle wins over a descent rate.
    """
    explicit = known and preset in PRESETS
    if explicit:
        perf = PRESETS[preset]
        update: dict = {"source": "preset"}
    else:
        perf = PRESETS[preset_for(category if known else None, cruise_ias_kt, turbo and known)]
        update = {"source": "category" if known and category else "default"}
    overridden = False
    if explicit and bool(turbo) != perf.turbo:
        update["turbo"] = bool(turbo)
        update["critical_alt_ft"] = TURBO_CRITICAL_ALT_FT if turbo else None
        overridden = True
    if known and ceiling_ft and ceiling_ft > 0:
        update["ceiling_ft"] = float(ceiling_ft)
        critical = update.get("critical_alt_ft", perf.critical_alt_ft)
        if critical is not None and critical >= ceiling_ft:
            update["critical_alt_ft"] = float(ceiling_ft) * 0.8
    # A value equal to the preset's own is not an override (the form may send it).
    if known and climb_ias_kt and climb_ias_kt > 0 and float(climb_ias_kt) != perf.climb_ias_kt:
        update["climb_ias_kt"] = float(climb_ias_kt)
        overridden = True
    if known and climb_rate_fpm and climb_rate_fpm > 0 and float(climb_rate_fpm) != perf.climb_rate_low_fpm:
        ratio = perf.climb_rate_high_fpm / perf.climb_rate_low_fpm
        update["climb_rate_low_fpm"] = float(climb_rate_fpm)
        update["climb_rate_high_fpm"] = float(climb_rate_fpm) * ratio
        overridden = True
    if known and descent_angle_deg and descent_angle_deg > 0:
        if not (perf.descent_mode == "angle" and float(descent_angle_deg) == perf.descent_angle_deg):
            update.update(descent_mode="angle", descent_angle_deg=float(descent_angle_deg))
            overridden = True
    elif known and descent_rate_fpm and descent_rate_fpm > 0:
        if not (perf.descent_mode == "rate" and float(descent_rate_fpm) == perf.descent_rate_fpm):
            update.update(descent_mode="rate", descent_rate_fpm=float(descent_rate_fpm))
            overridden = True
    if overridden:
        update["source"] = "aircraft"
    return perf.model_copy(update=update)


# --- speeds and rates ---------------------------------------------------------


def climb_rate_fpm(perf: AircraftPerformance, alt_ft: float) -> float:
    """Clean rate of climb (fpm) at an altitude."""
    low, high, ceiling = perf.climb_rate_low_fpm, perf.climb_rate_high_fpm, perf.ceiling_ft
    start = perf.critical_alt_ft if perf.critical_alt_ft is not None else 0.0
    if alt_ft <= start:
        rate = low
    elif ceiling <= start:
        rate = high
    else:
        frac = min((alt_ft - start) / (ceiling - start), 1.0)
        rate = low + (high - low) * frac
    return max(rate, MIN_CLIMB_RATE_FPM)


def _scheduled_tas(perf: AircraftPerformance, ias_kt: float, alt_ft: float) -> float:
    """TAS (kt) flying ``ias_kt`` at an altitude, under the jet schedule if any."""
    if perf.low_alt_ias_kt is not None and alt_ft < perf.low_alt_cap_ft:
        ias_kt = min(ias_kt, perf.low_alt_ias_kt)
    if perf.climb_mach is None:
        return ias_to_tas_isa(ias_kt, alt_ft)
    # Jets: compressible CAS, capped at the Mach crossover.
    if cas_to_mach_isa(ias_kt, alt_ft) > perf.climb_mach:
        return mach_to_tas_isa(perf.climb_mach, alt_ft)
    return cas_to_tas_isa(ias_kt, alt_ft)


def climb_tas_kt(perf: AircraftPerformance, alt_ft: float) -> float:
    return _scheduled_tas(perf, perf.climb_ias_kt, alt_ft)


def cruise_tas_kt(perf: AircraftPerformance, cruise_ias_kt: float, alt_ft: float) -> float:
    if perf.cruise_mach is not None:
        return min(_scheduled_tas(perf, cruise_ias_kt, alt_ft), mach_to_tas_isa(perf.cruise_mach, alt_ft))
    return ias_to_tas_isa(cruise_ias_kt, alt_ft)


def descent_tas_kt(perf: AircraftPerformance, cruise_ias_kt: float, alt_ft: float) -> float:
    """Descent speed: the cruise speed schedule (250 kt below FL100 for jets)."""
    return cruise_tas_kt(perf, cruise_ias_kt, alt_ft)


def descent_rate_fpm(perf: AircraftPerformance, groundspeed_kt: float) -> float:
    """Descent rate (fpm): fixed, or the path angle at this groundspeed."""
    if perf.descent_mode == "angle" and perf.descent_angle_deg:
        rate = groundspeed_kt * 6076.12 / 60.0 * math.tan(math.radians(perf.descent_angle_deg))
    else:
        rate = perf.descent_rate_fpm or 500.0
    if perf.descent_rate_cap_fpm:
        rate = min(rate, perf.descent_rate_cap_fpm)
    return max(rate, MIN_CLIMB_RATE_FPM)


# --- integration ----------------------------------------------------------------


def _no_wind(_d: float, _a: float) -> float:
    return 0.0


def _integrate_vertical(
    start_ft: float, end_ft: float, rate_fn: Callable[[float, float], float],
    tas_fn: Callable[[float], float], headwind_fn: Callable[[float, float], float],
) -> list[tuple[float, float, float]]:
    """Samples ``(distance_nm, altitude_ft, time_s)`` from ``start_ft`` to ``end_ft``.

    Distance runs away from the start airport. ``rate_fn(alt, gs)`` is the
    vertical rate, ``headwind_fn(distance, alt)`` the headwind.
    """
    out = [(0.0, start_ft, 0.0)]
    if end_ft <= start_ft:
        return out
    d = t = 0.0
    alt = start_ft
    while alt < end_ft - 1e-6:
        step = min(STEP_FT, end_ft - alt)
        mid = alt + step / 2
        gs = max(tas_fn(mid) - headwind_fn(d, mid), MIN_GROUNDSPEED_KT)
        rate = rate_fn(mid, gs)
        dt_min = step / rate
        d += gs * dt_min / 60.0
        t += dt_min * 60.0
        alt += step
        out.append((d, alt, t))
    return out


def _alt_at(samples: list[tuple[float, float, float]], alt_ft: float) -> tuple[float, float]:
    """(distance, time) along a vertical profile where it reaches ``alt_ft``."""
    for (d0, a0, t0), (d1, a1, t1) in zip(samples, samples[1:]):
        if a1 >= alt_ft:
            f = 0.0 if a1 == a0 else (alt_ft - a0) / (a1 - a0)
            return d0 + (d1 - d0) * f, t0 + (t1 - t0) * f
    d, _, t = samples[-1]
    return d, t


def _truncate(samples, alt_ft):
    d, t = _alt_at(samples, alt_ft)
    kept = [s for s in samples if s[1] < alt_ft]
    kept.append((d, alt_ft, t))
    return kept


def _thin(samples: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    """Keep every ``PROFILE_KEEP_FT`` of a vertical profile, plus both ends."""
    if len(samples) <= 2:
        return list(samples)
    kept = [samples[0]]
    last = samples[0][1]
    for s in samples[1:-1]:
        if abs(s[1] - last) >= PROFILE_KEEP_FT - 1e-6:
            kept.append(s)
            last = s[1]
    kept.append(samples[-1])
    return kept


def compute_flight_path(
    distances_nm: Sequence[float],
    cruise_ft: float,
    performance: AircraftPerformance,
    dep_elev_ft: float = 0.0,
    arr_elev_ft: float = 0.0,
    *,
    cruise_ias_kt: float | None = None,
    point_indices: Sequence[int] | None = None,
    planned_duration_h: float | None = None,
    wind_at: HeadwindFn | None = None,
    wind_grid: HeadwindGrid | None = None,
    levels: Sequence[tuple[float, float]] | None = None,
    level_waypoints: Sequence[str | None] | None = None,
) -> FlightPath:
    """The flight path over the route points at ``distances_nm`` (route order).

    ``levels`` (#1106) is a stepped plan: ``(start_nm, level_ft)`` in route
    order, a change starting at its distance (``cruise_ft`` from 0 nm unless a
    level starts there); ``level_waypoints`` names each level's point. One
    level (or none) is the single-level path, exactly as before #1106. See
    ``_compute_stepped_path`` for how an unreachable plan is flown.

    ``point_indices`` (default ``0..n-1``) label the points. ``planned_duration_h``
    (the flight's duration, the pilot's when overwritten) scales the path's
    times so it ends at the planned arrival; ``None`` or ``<= 0`` keeps the
    path's own time. ``wind_at(distance_nm, altitude_ft)`` returns the
    headwind (kt), default still air; ``wind_grid`` (the pipeline's pooled
    forecast wind) is used when ``wind_at`` is not given and is kept on the
    path, so a recompute flies the same wind. ``wind`` reads ``consensus``
    whenever a wind was flown; only a grid survives ``recompute_for_cruise``
    (a bare ``wind_at``, as in tests, recomputes in still air).
    """
    if wind_at is None and wind_grid is not None:
        wind_at = wind_grid.headwind_at
    headwind = wind_at or _no_wind
    perf = performance
    ias = cruise_ias_kt if cruise_ias_kt and cruise_ias_kt > 0 else DEFAULT_CRUISE_IAS_KT.get(perf.preset, 150)
    total = float(distances_nm[-1]) if distances_nm else 0.0
    dep = max(float(dep_elev_ft or 0.0), 0.0)
    arr = max(float(arr_elev_ft or 0.0), 0.0)

    plan = _normalise_levels(levels, float(cruise_ft), total)
    if len(plan) > 1:
        return _compute_stepped_path(
            distances_nm, float(cruise_ft), plan, perf, dep, arr, ias, total,
            point_indices=point_indices, planned_duration_h=planned_duration_h,
            wind_at=wind_at, wind_grid=wind_grid, level_waypoints=level_waypoints,
        )

    cruise = max(float(cruise_ft), dep, arr)

    climb = _integrate_vertical(
        dep, cruise, lambda a, gs: climb_rate_fpm(perf, a),
        lambda a: climb_tas_kt(perf, a), headwind,
    )
    # The descent is integrated upward from the destination, distance measured
    # back from it; the wind is read at the matching route distance.
    descent = _integrate_vertical(
        arr, cruise, lambda a, gs: descent_rate_fpm(perf, gs),
        lambda a: descent_tas_kt(perf, ias, a),
        lambda d, a: headwind(total - d, a),
    )

    toc, t_climb = climb[-1][0], climb[-1][2]
    tod_back, t_desc = descent[-1][0], descent[-1][2]
    peak = cruise
    reached = True
    if toc + tod_back > total and total > 0:
        # Short leg: climb and descent meet below cruise. Find the highest
        # altitude both can reach within the route.
        reached = False
        lo, hi = max(dep, arr), cruise
        for _ in range(40):
            mid = (lo + hi) / 2
            dc, _ = _alt_at(climb, mid) if mid > dep else (0.0, 0.0)
            dd, _ = _alt_at(descent, mid) if mid > arr else (0.0, 0.0)
            if dc + dd <= total:
                lo = mid
            else:
                hi = mid
        peak = lo
        climb = _truncate(climb, peak) if peak > dep else [climb[0]]
        descent = _truncate(descent, peak) if peak > arr else [descent[0]]
        toc, t_climb = climb[-1][0], climb[-1][2]
        tod_back, t_desc = descent[-1][0], descent[-1][2]

    tod = max(total - tod_back, toc)

    # Level stretch at the peak (cruise or the short-leg peak).
    profile: list[tuple[float, float, float]] = list(_thin(climb))
    t = t_climb
    level_nm = tod - toc
    if level_nm > 0:
        tas = cruise_tas_kt(perf, ias, peak)
        if wind_at is None:
            t += level_nm / max(tas, MIN_GROUNDSPEED_KT) * 3600.0
        else:
            d = toc
            while d < tod - 1e-9:
                step = min(LEVEL_STEP_NM, tod - d)
                gs = max(tas - headwind(d + step / 2, peak), MIN_GROUNDSPEED_KT)
                t += step / gs * 3600.0
                d += step
                if d < tod - 1e-9:
                    profile.append((d, peak, t))
        profile.append((tod, peak, t))
    t_tod = t
    for d_back, alt, t_back in reversed(_thin(descent)[:-1]):
        profile.append((total - d_back, alt, t_tod + (t_desc - t_back)))
    if profile[-1][0] < total:
        profile.append((total, arr, t_tod + t_desc))
    duration_s = profile[-1][2]

    # Drop duplicate distances (zero-length level stretch), keeping order.
    dense: list[list[float]] = []
    for d, a, ts in profile:
        if dense and abs(d - dense[-1][0]) < 1e-9 and abs(a - dense[-1][1]) < 1e-9:
            continue
        dense.append([round(d, 3), round(a, 1), round(ts, 1)])

    scale = 1.0
    if planned_duration_h and planned_duration_h > 0 and duration_s > 0:
        scale = planned_duration_h * 3600.0 / duration_s

    path = FlightPath(
        performance=perf, cruise_altitude_ft=float(cruise_ft), cruise_ias_kt=float(ias),
        departure_elevation_ft=dep, arrival_elevation_ft=arr,
        total_distance_nm=total, toc_nm=round(toc, 3), tod_nm=round(tod, 3),
        cruise_reached=reached, peak_ft=round(peak, 1),
        duration_h=duration_s / 3600.0, time_scale=scale, profile=dense,
        wind="consensus" if wind_at is not None else "still_air", wind_grid=wind_grid,
    )
    indices = list(point_indices) if point_indices is not None else list(range(len(distances_nm)))
    path.points = [
        FlightPathPoint(
            point_index=idx, distance_nm=float(d),
            altitude_ft=round(path.altitude_at(d), 1),
            time_offset_s=round(path.time_at_s(d), 1),
            phase=path.phase_at(d),
        )
        for idx, d in zip(indices, distances_nm)
    ]
    return path


def _normalise_levels(
    levels: Sequence[tuple[float, float]] | None, cruise_ft: float, total_nm: float,
) -> list[tuple[float, float, int]]:
    """``(start_nm, level_ft, source_index)`` from 0 nm, in route order, one per change.

    ``source_index`` is the level's position in ``levels`` (-1: the initial
    ``cruise_ft``). A level starting at 0 nm replaces the initial one; levels
    at or past the destination, and a change to the level already in force,
    are dropped.
    """
    plan: list[tuple[float, float, int]] = [(0.0, float(cruise_ft), -1)]
    if not levels:
        return plan
    ordered = sorted(
        ((max(float(d), 0.0), float(a), i) for i, (d, a) in enumerate(levels)),
        key=lambda x: (x[0], x[2]),
    )
    for d, a, i in ordered:
        if total_nm > 0 and d >= total_nm - 1e-6:
            continue
        if d <= 1e-6:
            plan[0] = (0.0, a, i)
            continue
        if abs(plan[-1][1] - a) < 1e-6:
            continue
        if abs(plan[-1][0] - d) < 1e-6:
            plan[-1] = (d, a, i)
            continue
        plan.append((d, a, i))
    # A change back to the level in force after a same-point replacement.
    merged = [plan[0]]
    for entry in plan[1:]:
        if abs(entry[1] - merged[-1][1]) < 1e-6:
            continue
        merged.append(entry)
    return merged


def _interp_col(samples: list[tuple[float, float, float]], x: float, col: int) -> float:
    """Linear interpolation of column ``col`` of distance-sorted samples at ``x`` (clamped)."""
    if x <= samples[0][0]:
        return samples[0][col]
    if x >= samples[-1][0]:
        return samples[-1][col]
    j = bisect.bisect_left(samples, x, key=lambda p: p[0])  # no per-call list
    x0, x1 = samples[j - 1][0], samples[j][0]
    v0, v1 = samples[j - 1][col], samples[j][col]
    if x1 <= x0:
        return v1
    return v0 + (v1 - v0) * (x - x0) / (x1 - x0)


def _forward_stepped(
    plan: list[tuple[float, float, int]], total: float, perf: AircraftPerformance,
    dep: float, ias: float, headwind: HeadwindFn, step_level: bool,
) -> list[tuple[float, float, float]]:
    """The climb-limited curve: the plan flown forward from the departure.

    Each level change starts at its point and climbs or descends at the
    aircraft's rates; when the next change (or the route's end) comes first,
    the next one starts from the altitude reached. Dense samples
    ``(distance_nm, altitude_ft, time_s)``.
    """
    out = [(0.0, dep, 0.0)]
    d, a, t = 0.0, dep, 0.0
    for k, (_start, level, _src) in enumerate(plan):
        seg_end = plan[k + 1][0] if k + 1 < len(plan) else total
        while abs(level - a) > 1e-6 and d < seg_end - 1e-9:
            up = level > a
            step = min(STEP_FT, abs(level - a))
            mid = a + step / 2 if up else a - step / 2
            if up:
                gs = max(climb_tas_kt(perf, mid) - headwind(d, mid), MIN_GROUNDSPEED_KT)
                rate = climb_rate_fpm(perf, mid)
            else:
                gs = max(descent_tas_kt(perf, ias, mid) - headwind(d, mid), MIN_GROUNDSPEED_KT)
                rate = descent_rate_fpm(perf, gs)
            dt_min = step / rate
            dd = gs * dt_min / 60.0
            if d + dd > seg_end:
                f = (seg_end - d) / dd
                a = a + (step * f if up else -step * f)
                t += dt_min * 60.0 * f
                d = seg_end
                out.append((d, a, t))
                break
            d += dd
            t += dt_min * 60.0
            a = a + step if up else a - step
            out.append((d, a, t))
        if d < seg_end - 1e-9:
            tas = cruise_tas_kt(perf, ias, a)
            if not step_level:
                t += (seg_end - d) / max(tas, MIN_GROUNDSPEED_KT) * 3600.0
                d = seg_end
                out.append((d, a, t))
            else:
                while d < seg_end - 1e-9:
                    step_nm = min(LEVEL_STEP_NM, seg_end - d)
                    gs = max(tas - headwind(d + step_nm / 2, a), MIN_GROUNDSPEED_KT)
                    t += step_nm / gs * 3600.0
                    d += step_nm
                    out.append((d, a, t))
    return out


#: Altitude change below which a piece of a stepped path counts as level.
_LEVEL_EPS_FT = 0.05


def _thin_path(samples: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    """Keep the turning points, every ``PROFILE_KEEP_FT`` in climbs and descents,
    and every ``LEVEL_STEP_NM`` at a level (where a wind may vary), plus both ends."""
    if len(samples) <= 2:
        return list(samples)

    def sign(p, q):
        da = q[1] - p[1]
        return 0 if abs(da) <= _LEVEL_EPS_FT else (1 if da > 0 else -1)

    kept = [samples[0]]
    for i in range(1, len(samples) - 1):
        prev, cur, nxt = samples[i - 1], samples[i], samples[i + 1]
        last = kept[-1]
        s_in, s_out = sign(prev, cur), sign(cur, nxt)
        if s_in != s_out:
            kept.append(cur)
        elif s_in != 0 and abs(cur[1] - last[1]) >= PROFILE_KEEP_FT - 1e-6:
            kept.append(cur)
        elif s_in == 0 and cur[0] - last[0] >= LEVEL_STEP_NM - 1e-6:
            kept.append(cur)
    kept.append(samples[-1])
    return kept


def _compute_stepped_path(
    distances_nm: Sequence[float], cruise_ft: float, plan: list[tuple[float, float, int]],
    perf: AircraftPerformance, dep: float, arr: float, ias: float, total: float, *,
    point_indices: Sequence[int] | None, planned_duration_h: float | None,
    wind_at: HeadwindFn | None, wind_grid: HeadwindGrid | None,
    level_waypoints: Sequence[str | None] | None,
) -> FlightPath:
    """A path through several planned cruise levels (#1106): the lower of two curves.

    * **Forward (what the aircraft can climb to):** from the departure field,
      each change starts at its point at the aircraft's climb or descent rate
      in the wind (``_forward_stepped``). A requested level is capped at the
      aircraft's ceiling and floored at the field elevations.
    * **Backward (what it can still get down from):** from the destination
      field, integrated back at the descent rate: the highest altitude at each
      distance from which the destination is still reachable.
    * **The path is the lower of the two at every distance.** Their crossing
      is the real top of descent: a level that cannot be reached before the
      next change or the descent is flown as high as it can be, and the path
      always starts and ends at the airports.

    Each level records ``requested_ft`` and ``reached_ft`` (``PathLevel``).
    """
    headwind = wind_at or _no_wind
    ceiling = float(perf.ceiling_ft)
    floor = max(dep, arr)
    flown_plan = [(d, max(min(a, ceiling), floor), i) for d, a, i in plan]

    fwd = _forward_stepped(flown_plan, total, perf, dep, ias, headwind, wind_at is not None)
    top = max(a for _, a, _ in flown_plan)
    back = _integrate_vertical(
        arr, top, lambda a, gs: descent_rate_fpm(perf, gs),
        lambda a: descent_tas_kt(perf, ias, a),
        lambda d, a: headwind(total - d, a),
    )
    # Backward curve in route order: (x, altitude, back_time).
    bwd = sorted(((total - db, a, tb) for db, a, tb in back), key=lambda p: p[0])
    b_start = bwd[0][0]

    def b_alt(x: float) -> float:
        return math.inf if x < b_start - 1e-9 else _interp_col(bwd, x, 1)

    grid = []
    for x in sorted([p[0] for p in fwd] + [p[0] for p in bwd]):
        if 0.0 <= x <= total and (not grid or x - grid[-1] > 1e-7):
            grid.append(x)
    if not grid or grid[0] > 0:
        grid.insert(0, 0.0)
    if grid[-1] < total:
        grid.append(total)
    # Insert the crossings of the two curves.
    xs: list[float] = [grid[0]]
    for x0, x1 in zip(grid, grid[1:]):
        g0 = _interp_col(fwd, x0, 1) - b_alt(x0)
        g1 = _interp_col(fwd, x1, 1) - b_alt(x1)
        if math.isfinite(g0) and math.isfinite(g1) and g0 * g1 < 0:
            xc = x0 + (x1 - x0) * g0 / (g0 - g1)
            if x0 < xc < x1:
                xs.append(xc)
        xs.append(x1)

    dense: list[tuple[float, float, float]] = []
    t = 0.0
    for k, x in enumerate(xs):
        alt = min(_interp_col(fwd, x, 1), b_alt(x))
        if k > 0:
            x0 = xs[k - 1]
            mid = (x0 + x) / 2
            if _interp_col(fwd, mid, 1) <= b_alt(mid):
                t += _interp_col(fwd, x, 2) - _interp_col(fwd, x0, 2)
            else:
                t += _interp_col(bwd, x0, 2) - _interp_col(bwd, x, 2)
        if dense and abs(x - dense[-1][0]) < 1e-9:
            continue
        dense.append((x, alt, t))
    # Ends on the fields exactly.
    dense[0] = (0.0, dep, 0.0)
    dense[-1] = (total, arr, dense[-1][2])

    profile = [[round(d, 3), round(a, 1), round(ts, 1)] for d, a, ts in _thin_path(dense)]
    duration_s = profile[-1][2]

    # Planned levels: requested vs the level the path flies in each stretch.
    levels: list[PathLevel] = []
    for k, (start, _flown, src) in enumerate(flown_plan):
        end = flown_plan[k + 1][0] if k + 1 < len(flown_plan) else total
        requested = plan[k][1]
        alts = [a for d, a, _ in dense if start - 1e-9 <= d <= end + 1e-9]
        alts += [_interp_alt(dense, start), _interp_alt(dense, end)]
        reached = min(alts, key=lambda a: (abs(a - requested), -a))
        wp = None
        if src >= 0 and level_waypoints is not None and src < len(level_waypoints):
            wp = level_waypoints[src]
        levels.append(PathLevel(
            start_nm=round(start, 3), end_nm=round(end, 3),
            requested_ft=round(requested, 1), reached_ft=round(reached, 1), waypoint=wp,
        ))

    # First top of climb (end of the initial climb), last top of descent
    # (start of the final descent), highest altitude.
    i = 0
    while i < len(dense) - 1 and dense[i + 1][1] > dense[i][1] + 1e-6:
        i += 1
    toc = dense[i][0]
    j = len(dense) - 1
    while j > 0 and dense[j - 1][1] > dense[j][1] + 1e-6:
        j -= 1
    tod = max(dense[j][0], toc)
    peak = max(a for _, a, _ in dense)

    scale = 1.0
    if planned_duration_h and planned_duration_h > 0 and duration_s > 0:
        scale = planned_duration_h * 3600.0 / duration_s

    path = FlightPath(
        performance=perf, cruise_altitude_ft=float(cruise_ft), cruise_ias_kt=float(ias),
        departure_elevation_ft=dep, arrival_elevation_ft=arr,
        total_distance_nm=total, toc_nm=round(toc, 3), tod_nm=round(tod, 3),
        cruise_reached=all(lv.reached for lv in levels), peak_ft=round(peak, 1),
        duration_h=duration_s / 3600.0, time_scale=scale, profile=profile,
        wind="consensus" if wind_at is not None else "still_air", wind_grid=wind_grid,
        levels=levels,
    )
    indices = list(point_indices) if point_indices is not None else list(range(len(distances_nm)))
    path.points = [
        FlightPathPoint(
            point_index=idx, distance_nm=float(d),
            altitude_ft=round(path.altitude_at(d), 1),
            time_offset_s=round(path.time_at_s(d), 1),
            phase=path.phase_at(d),
        )
        for idx, d in zip(indices, distances_nm)
    ]
    return path


def _interp_alt(samples: list[tuple[float, float, float]], x: float) -> float:
    return _interp_col(samples, x, 1)


def recompute_for_cruise(
    path: FlightPath, cruise_ft: float, *, wind_grid: HeadwindGrid | None = None,
) -> FlightPath:
    """The same flight flown at another cruise altitude (altitude table, overrides).

    Keeps the stored inputs (route points, performance, elevations, cruise IAS,
    the planned-duration scale's target and the wind grid) so a recalculation
    never needs the aircraft or the cross-sections again. A path built with a
    bare ``wind_at`` callable (tests) has no grid and recomputes in still air.
    ``wind_grid`` replaces the stored grid (a pre-#1007 path given its wind).
    """
    grid = wind_grid if wind_grid is not None else path.wind_grid
    same_cruise = abs(cruise_ft - path.cruise_altitude_ft) < 1e-6
    if same_cruise and grid is path.wind_grid:
        return path
    planned_h = path.duration_h * path.time_scale if path.time_scale != 1.0 else None
    # A stepped plan (#1106) survives only at its own cruise: another cruise
    # (altitude table row, cruise override) flies the whole flight at it.
    keep_plan = same_cruise and path.stepped
    return compute_flight_path(
        [p.distance_nm for p in path.points], cruise_ft, path.performance,
        path.departure_elevation_ft, path.arrival_elevation_ft,
        cruise_ias_kt=path.cruise_ias_kt,
        point_indices=[p.point_index for p in path.points],
        planned_duration_h=planned_h,
        wind_grid=grid,
        levels=[(lv.start_nm, lv.requested_ft) for lv in path.levels] if keep_plan else None,
        level_waypoints=[lv.waypoint for lv in path.levels] if keep_plan else None,
    )


def estimate_duration_h(
    total_distance_nm: float, cruise_ft: float, performance: AircraftPerformance,
    *, cruise_ias_kt: float | None, dep_elev_ft: float = 0.0, arr_elev_ft: float = 0.0,
) -> float:
    """Still-air flight duration (h) from the path: what the new-flight form shows."""
    if total_distance_nm <= 0:
        return 0.0
    path = compute_flight_path(
        [0.0, float(total_distance_nm)], cruise_ft, performance, dep_elev_ft, arr_elev_ft,
        cruise_ias_kt=cruise_ias_kt,
    )
    return path.duration_h


# --- rollout flag and the pipeline builder ------------------------------------

#: ``off`` (no path), ``shadow`` (default: computed and stored, phase-1 cards
#: record what they would grade on ``per_model[].shadow``, grades and point
#: times unchanged) or ``live`` (point times and phase-1 grades read the path).
FLIGHT_PATH_ENV = "WB_FLIGHT_PATH"

_warned_modes: set[str] = set()


def flight_path_mode() -> str:
    """``live``, ``off`` or ``shadow`` (the default, and any other value)."""
    import logging
    import os

    mode = os.environ.get(FLIGHT_PATH_ENV, "").strip().lower()
    if mode in ("live", "off", "shadow"):
        return mode
    if mode and mode not in _warned_modes:
        _warned_modes.add(mode)
        logging.getLogger(__name__).warning(
            "%s=%r is not live, shadow or off: running in shadow", FLIGHT_PATH_ENV, mode,
        )
    return "shadow"


def build_flight_path(
    distances_nm: Sequence[float],
    point_indices: Sequence[int],
    cruise_ft: float,
    *,
    elevation=None,
    performance: AircraftPerformance | None = None,
    cruise_ias_kt: float | None = None,
    planned_duration_h: float | None = None,
    cross_sections=None,
    tracks_deg: Sequence[float] | None = None,
    departure_time: datetime | None = None,
    times: Sequence[datetime] | None = None,
    levels: Sequence[tuple[float, float]] | None = None,
    level_waypoints: Sequence[str | None] | None = None,
) -> FlightPath | None:
    """The briefing's path over its route points, or None when it cannot be built.

    ``levels`` / ``level_waypoints``: a stepped plan (#1106), see
    ``compute_flight_path``.

    ``elevation`` (an ``ElevationProfile``) gives the departure and arrival
    field elevations (sea level when unknown). ``performance`` None is the
    unknown-aircraft default. Never raises: a failure is logged and the
    briefing reads as flat cruise, as before #1005.

    Wind (#1007): with ``cross_sections`` and ``tracks_deg`` (one per point),
    the path is flown in the pooled headwind of every given cross-section
    model. The wind is read at ``times`` (one per point, e.g. the analyses'
    own hours) or, given only ``departure_time``, at the still-air path's
    planned times: a first still-air pass, then the path in that wind (one
    pass; the total stays the planned duration, so only where the time goes
    moves). Without winds the path is the still-air one.
    """
    import logging

    if len(distances_nm) < 2 or distances_nm[-1] <= 0:
        return None
    try:
        from weatherbrief.analysis.advisories._helpers import terrain_at_distance

        dep = terrain_at_distance(elevation, 0.0) or 0.0
        arr = terrain_at_distance(elevation, float(distances_nm[-1])) or 0.0
        perf = performance or resolve_performance(
            category=None, cruise_ias_kt=cruise_ias_kt, known=False,
        )
        path = compute_flight_path(
            distances_nm, cruise_ft, perf, dep, arr,
            cruise_ias_kt=cruise_ias_kt, point_indices=point_indices,
            planned_duration_h=planned_duration_h,
            levels=levels, level_waypoints=level_waypoints,
        )
    except Exception:
        logging.getLogger(__name__).warning("flight path: build failed", exc_info=True)
        return None
    if not cross_sections or tracks_deg is None or (times is None and departure_time is None):
        return path
    try:
        grid = _headwind_grid(
            path, distances_nm, point_indices, cruise_ft, cross_sections, tracks_deg,
            departure_time, times,
        )
        if grid is None:
            return path
        return compute_flight_path(
            distances_nm, cruise_ft, path.performance, dep, arr,
            cruise_ias_kt=cruise_ias_kt, point_indices=point_indices,
            planned_duration_h=planned_duration_h, wind_grid=grid,
            levels=levels, level_waypoints=level_waypoints,
        )
    except Exception:
        logging.getLogger(__name__).warning("flight path: route wind grid failed, still air", exc_info=True)
        return path


def _headwind_grid(
    path: FlightPath, distances_nm, point_indices, cruise_ft, cross_sections,
    tracks_deg, departure_time, times,
) -> HeadwindGrid | None:
    """The pooled headwind grid for a path's points (see ``build_flight_path``)."""
    from datetime import timedelta

    from weatherbrief.analysis.wind import route_headwind_grid

    if times is None:
        times = [departure_time + timedelta(seconds=p.time_offset_s) for p in path.points]
    if not (len(times) == len(tracks_deg) == len(distances_nm) == len(point_indices)):
        return None
    # Up to the higher of cruise and the ceiling, so the altitude table's rows
    # (recomputed at other cruise levels) read the same grid.
    top = max([float(cruise_ft), path.performance.ceiling_ft] + [lv.requested_ft for lv in path.levels])
    samples = list(zip(point_indices, distances_nm, tracks_deg, times))
    return route_headwind_grid(cross_sections, samples, top)


def route_flight_path(
    route_points,
    cruise_ft: float,
    *,
    elevation=None,
    equipage=None,
    cruise_speed_ias_kt: float | None = None,
    planned_duration_h: float | None = None,
    cross_sections=None,
    departure_time: datetime | None = None,
    level_changes: Sequence[LevelChange] | None = None,
) -> FlightPath | None:
    """The path over a route's points for an aircraft equipage, unless ``WB_FLIGHT_PATH=off``.

    ``level_changes`` (#1106, ``RouteConfig.level_changes``) are placed on the
    route at their waypoints (``resolve_level_changes``).

    ``route_points`` are ``RoutePoint``s (``distance_from_origin_nm``,
    ``lat`` / ``lon``), indexed by position; ``equipage`` an
    ``AircraftEquipage`` whose ``performance`` is used (None: unknown aircraft).
    With ``cross_sections`` and ``departure_time`` the path is flown in the
    pooled forecast wind (``build_flight_path``).
    """
    if flight_path_mode() == "off" or not route_points:
        return None
    tracks = None
    if cross_sections and departure_time is not None:
        from weatherbrief.analysis.wind import compute_route_tracks

        try:
            tracks = compute_route_tracks(route_points)
        except (AttributeError, TypeError):
            # Points without coordinates: no track to project the wind on.
            import logging

            logging.getLogger(__name__).info("flight path: route points have no coordinates, still air")
            tracks = None
    levels, names = resolve_level_changes(route_points, level_changes)
    return build_flight_path(
        [float(rp.distance_from_origin_nm or 0.0) for rp in route_points],
        list(range(len(route_points))),
        cruise_ft,
        elevation=elevation,
        performance=getattr(equipage, "performance", None),
        cruise_ias_kt=cruise_speed_ias_kt,
        planned_duration_h=planned_duration_h,
        cross_sections=cross_sections,
        tracks_deg=tracks,
        departure_time=departure_time,
        levels=levels, level_waypoints=names,
    )


def resolve_level_changes(
    points, level_changes: Sequence[LevelChange] | None,
) -> tuple[list[tuple[float, float]] | None, list[str | None] | None]:
    """``(levels, names)`` for ``compute_flight_path`` from waypoint level changes (#1106).

    ``points`` are route points or analyses in route order (``waypoint_icao``,
    ``distance_from_origin_nm``). Each change is placed at the next point
    named like its waypoint, after the previous change's; a change whose
    waypoint is not on the route is dropped (logged). ``(None, None)`` when
    there is no change to place.
    """
    if not level_changes:
        return None, None
    import logging

    levels: list[tuple[float, float]] = []
    names: list[str | None] = []
    pos = 0
    for ch in level_changes:
        wanted = (ch.waypoint or "").upper()
        found = None
        for j in range(pos, len(points)):
            icao = getattr(points[j], "waypoint_icao", None)
            if icao and icao.upper() == wanted:
                found = j
                break
        if found is None:
            logging.getLogger(__name__).warning(
                "flight path: level change at %s not on the route, ignored", wanted,
            )
            continue
        pos = found + 1
        levels.append((float(points[found].distance_from_origin_nm or 0.0), float(ch.level_ft)))
        names.append(wanted)
    if not levels:
        return None, None
    return levels, names


def analyses_flight_path(
    analyses,
    cruise_ft: float,
    *,
    stored: FlightPath | None = None,
    elevation=None,
    equipage=None,
    cruise_speed_ias_kt: float | None = None,
    planned_duration_h: float | None = None,
    cross_sections=None,
    level_changes: Sequence[LevelChange] | None = None,
) -> FlightPath | None:
    """The path for a recalculation: the stored one at this cruise, else built anew.

    A stored path keeps its own planned levels (#1106) at its cruise and
    flies flat at any other; ``level_changes`` places a stepped plan only
    when the path is built anew (no stored path).

    The stored path keeps its wind grid (``recompute_for_cruise``). For packs
    built before #1005 (no stored path) the path is built from the analyses'
    own distances, so a ``WB_FLIGHT_PATH=live`` replay of an old pack still
    grades on a path (with the pack's linear point times); with
    ``cross_sections`` it is flown in the pooled wind read at the analyses'
    own forecast hours and tracks. A stored path built before #1007 has no
    grid and stays still air (rebuild the pack to get the wind).
    """
    if flight_path_mode() == "off":
        return None
    if stored is not None:
        grid = None
        if stored.wind_grid is None and cross_sections and analyses:
            grid = _analyses_headwind_grid(
                analyses, max(float(cruise_ft), stored.performance.ceiling_ft),
                cross_sections,
            )
        return recompute_for_cruise(stored, cruise_ft, wind_grid=grid)
    if not analyses:
        return None
    levels, names = resolve_level_changes(analyses, level_changes)
    return build_flight_path(
        [float(a.distance_from_origin_nm or 0.0) for a in analyses],
        [a.point_index for a in analyses],
        cruise_ft,
        levels=levels, level_waypoints=names,
        elevation=elevation,
        performance=getattr(equipage, "performance", None),
        cruise_ias_kt=cruise_speed_ias_kt,
        planned_duration_h=planned_duration_h,
        cross_sections=cross_sections,
        tracks_deg=[float(a.track_deg) for a in analyses],
        times=[a.interpolated_time for a in analyses],
    )


def _analyses_headwind_grid(analyses, top_ft, cross_sections) -> HeadwindGrid | None:
    """The pooled headwind at the analyses' own points, tracks and times."""
    import logging

    from weatherbrief.analysis.wind import route_headwind_grid

    try:
        samples = [
            (a.point_index, float(a.distance_from_origin_nm), float(a.track_deg),
             a.interpolated_time)
            for a in analyses
        ]
        return route_headwind_grid(cross_sections, samples, top_ft)
    except Exception:
        logging.getLogger(__name__).warning("flight path: analyses wind grid failed, still air", exc_info=True)
        return None


# --- 3D route (#1089) ----------------------------------------------------------

def geo_samples(
    path: FlightPath, route: Sequence[tuple[float, float, float]],
) -> list[list[float]]:
    """The path placed on the route for the 3D Synoptic view (#1089).

    ``route`` is the briefing's route points as ``(lat, lon, distance_nm)`` in
    route order. Returns ``[lat, lon, altitude_ft, time_s, distance_nm]`` at
    every route point and every profile sample (climb / descent every 500 ft,
    TOC, TOD), in distance order. Position is linear between neighbouring route
    points (10 nm apart, great-circle walked by the pipeline); altitude and time
    are the path's own (``time_s`` scaled to the planned duration, as the
    cross-section's point times are). The clients only draw it.
    """
    pts = sorted(((float(d), float(la), float(lo)) for la, lo, d in route), key=lambda p: p[0])
    if len(pts) < 2 or not path.profile:
        return []
    dists = sorted({p[0] for p in pts} | {
        min(max(float(q[0]), pts[0][0]), pts[-1][0]) for q in path.profile
    })
    out: list[list[float]] = []
    j = 0
    for d in dists:
        while j < len(pts) - 2 and pts[j + 1][0] < d:
            j += 1
        (d0, la0, lo0), (d1, la1, lo1) = pts[j], pts[j + 1]
        f = 0.0 if d1 <= d0 else min(max((d - d0) / (d1 - d0), 0.0), 1.0)
        out.append([
            round(la0 + (la1 - la0) * f, 5), round(lo0 + (lo1 - lo0) * f, 5),
            round(path.altitude_at(d)), round(path.time_at_s(d), 1), round(d, 2),
        ])
    return out
