"""Route advisory evaluation framework.

Evaluates conditions across all route points to produce deterministic
GREEN/AMBER/RED per advisory per model.

Usage:
    from weatherbrief.analysis.advisories import RouteContext, evaluate_all, get_catalog

    ctx = RouteContext(analyses=..., cross_sections=..., ...)
    results = evaluate_all(ctx, enabled_ids=None, user_params={})
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from typing import Protocol, runtime_checkable

from weatherbrief.models import (
    AdvisoryCatalogEntry,
    AircraftEquipage,
    AirportApproaches,
    AirportConditions,
    ElevationProfile,
    FlightPath,
    PathSlice,
    RouteAdvisoryResult,
    RouteCrossSection,
    RouteFrontsManifest,
    RoutePointAnalysis,
    RouteSunAnalysis,
)


@dataclass(frozen=True)
class RouteContext:
    """Immutable data bag passed to all evaluators."""

    analyses: list[RoutePointAnalysis]
    cross_sections: list[RouteCrossSection]
    elevation: ElevationProfile | None
    models: list[str]
    cruise_altitude_ft: int
    flight_ceiling_ft: int
    total_distance_nm: float
    airport_conditions: AirportConditions | None = None
    locale: str | None = None
    # Resolved cruise IAS (kt) for this flight — the flight's aircraft's cruise
    # speed, else the owner's default aircraft's (see weatherbrief.atmo
    # .resolve_cruise_speed_ias; profiles carry no speed since #777). Used by
    # the headwind advisory to derive a realistic cruise TAS (converted at
    # cruise_altitude_ft) for the trip-time estimate. None when the aircraft
    # has no usable speed — the advisory then falls back to
    # flight_duration_hours.
    cruise_speed_ias_kt: float | None = None
    # The flight's planned still-air duration (h). Used by the headwind advisory
    # as a cruise-TAS fallback (distance ÷ duration) when no aircraft/profile
    # speed is set, so the trip-time estimate is always available. 0.0 = unknown.
    flight_duration_hours: float = 0.0
    # Experimental Hewson front-detection artifact (issue #196). Present only
    # when the ``auto_front_detection`` preference was on at generation time —
    # the front advisory evaluator skips (UNAVAILABLE) when this is None, so the
    # advisory surfaces *only* when the experimental feature is enabled.
    route_fronts: RouteFrontsManifest | None = None
    # Precomputed solar analysis (issue #227): night intervals + sun-side note +
    # dep/arr glare. Read by SunEvaluator. None on old packs / when unavailable.
    sun: RouteSunAnalysis | None = None
    # Published instrument approaches at the DESTINATION (issue #509), joined to
    # runway ends so the evaluator can pair each approach with the wind on the
    # end it serves. Read by ApproachFeasibilityEvaluator. ``None`` means the
    # collection step could not run (old pack, no nav.db) — the evaluator then
    # returns UNAVAILABLE, the ``route_fronts`` / ``sun`` precedent. It is NOT
    # the "airport has no approach" signal: that is a present object with an
    # empty ``approaches`` list.
    arrival_approaches: AirportApproaches | None = None
    # The same lookup at the ORIGIN (issue #829), read by
    # DepartureFeasibilityEvaluator: does the departure field have any IFR
    # procedure at all? Same ``None`` ⇒ UNAVAILABLE contract as above.
    departure_approaches: AirportApproaches | None = None
    # Every advisory's user parameter overrides, keyed by advisory id — threaded
    # in by ``evaluate_all`` so a *composite* evaluator can grade a sub-axis with
    # the owning advisory's tuning instead of duplicating its thresholds. Today
    # only ``ifr_feasibility`` reads it (for ``convective``); the alternative was
    # a second copy of the convective formula, which is exactly how the two
    # drifted apart in the first place (meteorology-decisions §22). Empty when an
    # evaluator is invoked outside ``evaluate_all`` — consumers must resolve
    # through a helper that falls back to catalog defaults (see
    # ``convective_grading.resolve_convective_params``).
    advisory_params: dict[str, dict[str, float]] = field(default_factory=dict)
    # The flight's aircraft (#827): FIKI or not, and its ceiling. None — and a
    # present object with ``known=False`` — mean "no real aircraft", which the
    # icing card grades as non-FIKI and labels as such. Read through
    # ``aircraft_icing.equipage_of`` rather than directly.
    equipage: AircraftEquipage | None = None
    # Requested models whose fetch failed after retries, model → short reason
    # (``timeout``, ``connection``, ``http_<code>``, ``error``; #835). Read by
    # the model-agreement advisory so its summary never says "models agree"
    # across a model it never had. Empty on old packs and outside the pipeline.
    models_failed: dict[str, str] = field(default_factory=dict)
    # The briefing's climb / cruise / descent path (#1005), or None (old pack,
    # ``WB_FLIGHT_PATH=off``). ``flight_path_live`` says whether the phase-1
    # cards (aircraft icing, cloud / VMC) grade on it; in shadow they grade
    # flat cruise and record the path grade on ``per_model[].shadow``. Read
    # through :meth:`path_slice`, never ``flight_path`` directly.
    flight_path: FlightPath | None = None
    flight_path_live: bool = False

    def __post_init__(self) -> None:
        # Stored flight values are client input: an absurd ceiling would make
        # every altitude-searching advisory loop up to it, NaN/huge durations
        # break the time arithmetic.
        from weatherbrief.models.flight_limits import clamp_altitude_ft, clamp_duration_h

        object.__setattr__(self, "cruise_altitude_ft", clamp_altitude_ft(self.cruise_altitude_ft))
        object.__setattr__(self, "flight_ceiling_ft", clamp_altitude_ft(self.flight_ceiling_ft))
        object.__setattr__(self, "flight_duration_hours", clamp_duration_h(self.flight_duration_hours))

    def path_slice(self, idx: int) -> PathSlice | None:
        """What the aircraft flies in the cell owned by ``analyses[idx]``.

        The cell runs between the midpoints to the neighbouring analysed
        points (the convention of the extent and exposure code). None when the
        path is not live for this context: callers then read flat cruise.
        """
        if not self.flight_path_live or self.flight_path is None:
            return None
        dists = self._analysis_distances
        d = dists[idx]
        lo = 0.0 if idx == 0 else (dists[idx - 1] + d) / 2
        hi = self.total_distance_nm if idx == len(dists) - 1 else (d + dists[idx + 1]) / 2
        return self.flight_path.slice(lo, hi)

    def cruise_level_ft(self, idx: int) -> float:
        """The cruise level in force at ``analyses[idx]`` (#1106).

        A stepped flight's plan places a different level on each part of the
        route: the level (as the path reaches it) whose stretch holds the
        point. Every other flight, and a context without a path, reads
        ``cruise_altitude_ft`` as before #1106. Read whenever a path is
        present, live or shadow: the levels are the pilot's plan, not the
        path's rollout. The altitude table and a cruise override fly flat
        paths, so they read their row's altitude.
        """
        return self.cruise_level_at_nm(self._analysis_distances[idx])

    def cruise_level_at_nm(self, distance_nm: float) -> float:
        """``cruise_level_ft`` at a route distance (e.g. a front crossing).

        Whole feet, as the analysis stage reads the level's wind and
        temperature (``analyze_all_route_points``).
        """
        path = self.flight_path
        if path is None or not path.stepped:
            return float(self.cruise_altitude_ft)
        return float(round(path.level_ft_at(distance_nm)))

    @property
    def highest_cruise_level_ft(self) -> float:
        """The highest level actually flown (#1106); ``cruise_altitude_ft`` when single-level.

        Stepped flights use only ``reached_ft``: the requested initial level
        can sit above the ceiling or be out of reach on a short first leg.
        """
        path = self.flight_path
        if path is None or not path.stepped or not path.levels:
            return float(self.cruise_altitude_ft)
        return max(lv.reached_ft for lv in path.levels)

    @property
    def mean_cruise_level_ft(self) -> float:
        """The distance-weighted cruise level (#1106), for whole-route figures (cruise TAS).

        ``cruise_altitude_ft`` when single-level.
        """
        path = self.flight_path
        if path is None or not path.stepped:
            return float(self.cruise_altitude_ft)
        total = sum(max(lv.end_nm - lv.start_nm, 0.0) for lv in path.levels)
        if total <= 0:
            return float(self.cruise_altitude_ft)
        return sum(lv.reached_ft * max(lv.end_nm - lv.start_nm, 0.0) for lv in path.levels) / total

    @property
    def stepped(self) -> bool:
        """True when the flight flies more than one planned cruise level (#1106)."""
        return self.flight_path is not None and self.flight_path.stepped

    def planned_altitude_ft(self, idx: int) -> float:
        """The altitude the aircraft is at, at ``analyses[idx]``: path when live, else cruise."""
        if not self.flight_path_live or self.flight_path is None:
            return float(self.cruise_altitude_ft)
        return self.flight_path.altitude_at(self._analysis_distances[idx])

    @cached_property
    def _analysis_distances(self) -> list[float]:
        return [a.distance_from_origin_nm or 0.0 for a in self.analyses]

    @cached_property
    def departure_frost(self):  # -> DepartureFrostAnalysis | None
        """The night before departure at the origin, per model (frost advisory, #949).

        Derived on demand from the departure point's hourly forecasts already in
        ``cross_sections``, so every path that builds a context (briefing,
        recalculation, alternate departure, timing scan) gets it without a
        pipeline artifact, and a shifted departure shifts the window.
        """
        from weatherbrief.analysis.frost import compute_departure_frost

        return compute_departure_frost(self.analyses, self.cross_sections, self.models)

    @cached_property
    def cruise_groundspeed_kt(self) -> float:
        """Route-average groundspeed at cruise (kt), for the extent time axis (#571).

        Cruise TAS (``resolve_cruise_tas``: aircraft/profile speed → the flight's
        own planned speed → a generic light-GA fallback) less the route-average
        headwind. Floored at ``MIN_GROUNDSPEED_KT`` so a headwind near TAS cannot
        turn a 20 nm band into hours.

        The headwind is resolved with the **same precedence the headwind advisory
        uses**: the cross-section wind at the *evaluated* ``cruise_altitude_ft``
        first, falling back to the per-point component baked into the pack. That
        matters because the altitude table re-evaluates the whole advisory set at
        other levels — reading only the baked component would quietly keep the
        wind from the pack's original cruise altitude and report the same minutes
        at every level (#571 review).

        Restricted to ``self.models``: the pack can carry components for slots
        this run excludes, and averaging those in would report a groundspeed for
        models the advisory never graded.

        Route-average and model-agnostic by choice: this feeds a **display**
        figure ("about 8 min in it"), never a gate. Per-model precision would be
        spurious for a number whose input is often a profile default, and would
        print three different minutes for one flight across three cards. Cached
        because ~13 evaluators read it per run and the lookup walks every point.
        """
        from weatherbrief.analysis.advisories._helpers import (
            MIN_GROUNDSPEED_KT,
            cross_section_has_winds,
            resolve_cruise_tas,
            wind_at_altitude,
            headwind_component,
        )

        tas = resolve_cruise_tas(self)
        headwinds: list[float] = []
        for idx, rpa in enumerate(self.analyses):
            level_ft = self.cruise_level_ft(idx)  # #1106: the level flown here
            for model in self.models:
                wind = wind_at_altitude(
                    self.cross_sections, model, rpa.point_index,
                    level_ft, rpa.forecast_hour,
                )
                if wind is not None:
                    speed_kt, direction_deg = wind
                    headwinds.append(
                        headwind_component(speed_kt, direction_deg, rpa.track_deg)
                    )
                    continue
                if cross_section_has_winds(
                    self.cross_sections, model, rpa.point_index, rpa.forecast_hour,
                ):
                    continue  # winds exist, none near cruise: leave the point out
                # Pack without cross-section winds: the precomputed component at
                # the pack's original cruise level, same fallback as ``headwind``.
                wc = rpa.wind_components.get(model)
                if wc is not None and wc.headwind_kt is not None:
                    headwinds.append(wc.headwind_kt)
        if not headwinds:
            return tas
        return max(tas - sum(headwinds) / len(headwinds), MIN_GROUNDSPEED_KT)


@runtime_checkable
class AdvisoryEvaluator(Protocol):
    """Protocol for advisory evaluator classes."""

    @staticmethod
    def catalog_entry() -> AdvisoryCatalogEntry: ...

    @staticmethod
    def evaluate(ctx: RouteContext, params: dict[str, float]) -> RouteAdvisoryResult: ...


from weatherbrief.analysis.advisories.registry import evaluate_all, get_altitude_dependent_ids, get_catalog, get_category_order, resolve_enabled_ids  # noqa: E402, F401
from weatherbrief.analysis.advisories.interview import get_interview  # noqa: E402, F401
