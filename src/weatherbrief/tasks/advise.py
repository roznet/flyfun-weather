"""Advisory task — route advisory evaluation.

Consolidates advisory logic from ``pipeline.py`` (lines 261-334) and
``api/packs.py`` (recalculate_advisories).  Can run from live data
or from persisted pack_dir artifacts.
"""

from __future__ import annotations

from collections.abc import Mapping

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from weatherbrief.analysis.advisories.engine_methods import ENGINE_METHOD_DEFAULTS
from weatherbrief.analysis.advisories.registry import grade_neutral_ids
from weatherbrief.analysis.flight_path import (
    analyses_flight_path,
    flight_path_mode,
    route_flight_path,
)
from weatherbrief.analysis.sounding import compute_sounding_ceiling_ft
from weatherbrief.models import (
    AircraftEquipage,
    AdvisoryAggregation,
    AdvisoryChip,
    AdvisoryStatus,
    AdvisorySummary,
    AirportApproaches,
    AirportConditions,
    AltitudeTableResult,
    ElevationProfile,
    EnhancedCloudLayer,
    FlightPath,
    FlightPathSummary,
    IcingZone,
    RouteAdvisoriesManifest,
    RouteConfig,
    RouteCrossSection,
    RouteFrontsManifest,
    RoutePointAnalysis,
    RouteWindOverlay,
    SoundingAnalysis,
)

logger = logging.getLogger(__name__)

# The flight-level traffic light when we could not assess the flight at all
# (issue #392). Uppercase to match the GREEN/AMBER/RED assessment strings; the
# advisory-level sibling is the lowercase ``AdvisoryStatus.UNAVAILABLE``.
#
# Distinct from a NULL assessment, which keeps its existing meaning: no pack /
# no briefing yet. UNAVAILABLE means we briefed the flight and came back with
# nothing gradeable.
ASSESSMENT_UNAVAILABLE = "UNAVAILABLE"


@dataclass
class AdvisoryResult:
    """Output of the advisory stage."""

    manifest: RouteAdvisoriesManifest | None
    airport_conditions: AirportConditions | None = None
    wind_overlay: RouteWindOverlay | None = None
    altitude_table: AltitudeTableResult | None = None
    error: str | None = None


# ---------------------------------------------------------------------------
# Non-mutating method resolution
# ---------------------------------------------------------------------------


def _repoint_ceiling(
    sounding: SoundingAnalysis,
    updates: dict,
    *,
    layers: list[EnhancedCloudLayer],
    stored: float | None,
) -> None:
    """Re-point ``indices.sounding_ceiling_ft`` at the resolved cloud slot.

    ``sounding_ceiling_ft`` is derived from ``cloud_layers``, so swapping that
    slot without re-pointing it leaves a stale value from the *other* source —
    which is how a model whose own cloud scheme reports no low cloud at all
    could still publish a sub-1000 ft ceiling and grade the destination IFR.

    Prefers the per-source value stamped at analysis time (which had
    ``derived_levels`` and could therefore apply the LCL floor). Packs written
    before those fields existed carry ``None``, so recompute from the layers
    instead and accept the un-floored — i.e. lower, more conservative —
    result rather than silently erasing the ceiling.
    """
    if sounding.indices is None:
        return
    ceiling = stored
    if ceiling is None:
        ceiling = compute_sounding_ceiling_ft(
            list(layers),
            sounding.derived_levels or [],
            sounding.indices.lcl_altitude_ft,
        )
    updates["indices"] = sounding.indices.model_copy(
        update={"sounding_ceiling_ft": ceiling},
    )


#: The first and last miles of the route stay graded on the route when a
#: profile grades on the corridor (#1138): the airport and its approach, not
#: what lies 15 km to the side of it.
CORRIDOR_TERMINAL_NM = 5.0

#: Icing methods the corridor carries (#1137). Ogimet-DD and IENG stay on the route.
_CORRIDOR_ICING_METHODS = {"ogimet_nwp": "graded_ogimet_nwp", "sfip_nwp": "graded_sfip"}


def _apply_corridor(sounding, rpa: RoutePointAnalysis, model: str):
    """*sounding* (already resolved) graded on the corridor where it has data (#1138).

    Cloud: only when the sounding grades on the model's own NWP cloud and the
    point has corridor cloud for the model; the layers and ceiling become the
    graded corridor ones where they raise the route (``corridor_cloud_graded``),
    else stay the route's. Icing: only for Ogimet-NWP and SFIP, where the
    off-route samples were there at this hour; the bands where the corridor
    raises the route are added to the route's own zones, which always count.
    The markers say which happened, for the card's wording.
    """
    updates: dict = {}
    if sounding.cloud_method_effective == "nwp" and model in rpa.corridor_cloud_layers:
        updates["cloud_corridor_effective"] = True
        graded = rpa.corridor_cloud_graded.get(model)
        if graded is not None:
            updates["cloud_layers"] = list(graded.layers)
            if sounding.indices is not None:
                updates["indices"] = sounding.indices.model_copy(
                    update={"sounding_ceiling_ft": graded.ceiling_ft},
                )
    attr = _CORRIDOR_ICING_METHODS.get(sounding.icing_method_effective or "")
    ci = rpa.corridor_icing.get(model)
    if attr is not None and ci is not None and ci.graded:
        updates["icing_corridor_effective"] = True
        extra = getattr(ci, attr)
        if extra:
            updates["icing_zones"] = list(sounding.icing_zones) + [
                IcingZone(
                    base_ft=b.base_ft,
                    top_ft=b.top_ft,
                    base_pressure_hpa=b.base_pressure_hpa,
                    top_pressure_hpa=b.top_pressure_hpa,
                    risk=b.risk,
                    icing_type=b.icing_type,
                    mean_temperature_c=b.mean_temperature_c,
                )
                for b in extra
            ]
    return sounding.model_copy(update=updates) if updates else sounding


#: Cards whose grade reads the corridor when the profile grades on it (#1138),
#: by what they read: cloud layers / ceilings, or icing zones. Convective
#: character and freezing precipitation read the deck only as context and stay
#: on the route (``models.analysis.route_cloud_layers``).
CORRIDOR_CLOUD_CARDS = frozenset({"cloud_top", "vmc_cruise", "vfr_feasibility"})
CORRIDOR_ICING_CARDS = frozenset({"aircraft_icing", "fiki_icing", "icing_escape", "ifr_feasibility"})


def corridor_point_counts(analyses: list[RoutePointAnalysis]) -> dict[str, dict[str, int]]:
    """Per model, the points whose cloud / icing were graded on the corridor (#1138)."""
    out: dict[str, dict[str, int]] = {}
    for rpa in analyses:
        for m, sa in rpa.sounding.items():
            row = out.setdefault(m, {"cloud": 0, "icing": 0})
            row["cloud"] += int(sa.cloud_corridor_effective)
            row["icing"] += int(sa.icing_corridor_effective)
    return out


def corridor_coverage_drops(baseline, candidate) -> bool:
    """Whether *candidate* graded fewer points on the corridor than *baseline*.

    For the time scan (#1138): a candidate time outside the hours the corridor
    was sampled for (icing kept within 3 h of each pass, decode-only extension
    hours not at all) would grade more of the route on the route itself, and
    could look better only for that. Compared per model and kind, over the
    models both graded. False when the profile does not grade on the corridor.
    """
    if baseline is None or candidate is None or not baseline.corridor_grading:
        return False
    for model, base in baseline.corridor_points.items():
        cand = candidate.corridor_points.get(model)
        if cand is None:
            continue
        if any(cand.get(k, 0) < v for k, v in base.items()):
            return True
    return False


def label_corridor_grading(
    results: list,
    analyses: list[RoutePointAnalysis],
    locale: str | None,
    corridor_grading: bool = True,
) -> list:
    """Say on each model's line whether it was graded within 15 km of track (#1138).

    For a profile that grades on the corridor only. A model counts as graded
    on the corridor for a card when any en-route point had its corridor data
    for what the card reads; otherwise "on route" (models without corridor
    data: UKV, AROME, GFS, an ICON variant that was not sampled). Sets
    ``graded_on`` and appends the words to ``detail``, and to the headline
    (``aggregate_detail``) for its representative model, which the digest
    reads; the grade is untouched.

    With ``corridor_grading`` off, the cloud and icing cards still get
    ``graded_on = "route"`` on every model, but no words: ``detail`` and
    ``aggregate_detail`` stay as they were. The clients read the field to
    pick the cross-section view while a card is focused (#1173), and need
    it to tell a cloud or icing card from one that reads neither.
    """
    from weatherbrief.analysis.advisories.strings import adv_t

    if corridor_grading:
        cloud = {m for rpa in analyses for m, sa in rpa.sounding.items() if sa.cloud_corridor_effective}
        icing = {m for rpa in analyses for m, sa in rpa.sounding.items() if sa.icing_corridor_effective}
    else:
        cloud = icing = set()
    out = []
    for res in results:
        if res.advisory_id in CORRIDOR_CLOUD_CARDS:
            on = cloud
        elif res.advisory_id in CORRIDOR_ICING_CARDS:
            on = icing
        else:
            out.append(res)
            continue
        if not corridor_grading:
            out.append(res.model_copy(update={"per_model": [
                m.model_copy(update={"graded_on": "route"}) for m in res.per_model
            ]}))
            continue
        per_model = []
        for m in res.per_model:
            where = "corridor" if m.model in on else "route"
            suffix = adv_t(f"corridor.graded_{where}", locale)
            per_model.append(m.model_copy(update={
                "graded_on": where,
                "detail": (m.detail + suffix) if m.detail else m.detail,
            }))
        update: dict = {"per_model": per_model}
        # The headline comes from the representative model's line: it says
        # where that grade was taken too (and the digest reads it).
        rep = next((m for m in per_model if m.model == res.representative_model), None)
        if rep is not None and res.aggregate_detail:
            update["aggregate_detail"] = res.aggregate_detail + adv_t(
                f"corridor.graded_{rep.graded_on}", locale)
        out.append(res.model_copy(update=update))
    return out


def _resolve_analyses(
    rp_analyses: list[RoutePointAnalysis],
    icing_method: str | None,
    cloud_source: str | None,
    convective_method: str | None = None,
    corridor_grading: bool = False,
) -> list[RoutePointAnalysis]:
    """Return analyses with cloud/icing/convective layers resolved per user preference.

    Returns the original list unchanged (no copy) when no swap is needed.
    Otherwise builds new objects via ``model_copy()`` — the originals are
    never mutated.

    Cloud resolution (``cloud_source``, a bare ``"dd"`` / ``"nwp"`` grading
    choice — the #410 split of the old fused ``cloud_method``, whose legacy
    ``<style>_<source>`` form was swept off every profile by ``alembic 079``):
        ``"nwp"`` → use ``nwp_cloud_layers`` (fall back to DD source if None);
        ``"dd"`` / ``None`` keep the DD-derived base layers.
    Icing resolution (``icing_method``):
        ``"ogimet_nwp"`` → use ``icing_ogimet_nwp_zones``.
        ``"sfip_nwp"``   → convert ``sfip_zones`` to ``IcingZone`` list.
    Convective resolution (``convective_method``):
        ``"nwp"`` → use ``convective_nwp`` (fall back to ``convective_thermo``).

    Absence (``None``) means "follow the declared default" (#403): each axis is
    resolved through :data:`ENGINE_METHOD_DEFAULTS` (NWP icing / NWP cloud / NWP
    convective) before the checks below, so a profile that never saved an engine
    method grades on the same methods its settings page has always displayed —
    not the DD/DD/thermo the old falsy fall-through silently applied.

    ``corridor_grading`` (#1138, the profile's opt-in): en-route points, outside
    the first and last :data:`CORRIDOR_TERMINAL_NM`, grade cloud and icing on
    the 30 km corridor where the model has it (:func:`_apply_corridor`).
    """
    icing_method = icing_method or ENGINE_METHOD_DEFAULTS["icing_method"]
    cloud_source = cloud_source or ENGINE_METHOD_DEFAULTS["cloud_source"]
    convective_method = convective_method or ENGINE_METHOD_DEFAULTS["convective_method"]

    swap_icing, swap_cloud, swap_convective = _swap_flags(
        icing_method, cloud_source, convective_method,
    )

    # NOTE: no early return for the all-DD/thermo case. The ``swap_*`` flags say
    # whether the *data* needs replacing; provenance is stamped either way. A
    # profile that explicitly grades on DD/thermo needs its method badged just as
    # much as an NWP one — leaving ``*_method_effective`` unset there would make
    # "graded on DD" indistinguishable from "this advisory has no method axis"
    # (turbulence, mountain_wind), which is the same absence-reads-as-something-
    # -else failure #391/#393 exist to kill. The cost is a shallow ``model_copy``
    # on the DD path, which previously returned the list untouched.

    total_nm = rp_analyses[-1].distance_from_origin_nm if rp_analyses else 0.0
    resolved: list[RoutePointAnalysis] = []
    for rpa in rp_analyses:
        new_soundings: dict = {}
        changed = False
        en_route = corridor_grading and (
            CORRIDOR_TERMINAL_NM <= rpa.distance_from_origin_nm <= total_nm - CORRIDOR_TERMINAL_NM
        )
        for key, sounding in rpa.sounding.items():
            new = _resolve_sounding(
                sounding, icing_method, cloud_source, convective_method,
                swap_icing=swap_icing, swap_cloud=swap_cloud,
                swap_convective=swap_convective,
            )
            if en_route:
                new = _apply_corridor(new, rpa, key)
            new_soundings[key] = new
            changed = changed or new is not sounding

        if changed:
            resolved.append(rpa.model_copy(update={"sounding": new_soundings}))
        else:
            resolved.append(rpa)
    return resolved


def _swap_flags(
    icing_method: str, cloud_source: str, convective_method: str,
) -> tuple[bool, bool, bool]:
    """Whether each axis's data needs replacing (icing, cloud, convective)."""
    return icing_method != "ogimet_dd", cloud_source == "nwp", convective_method != "thermo"


def _sfip_falls_back(sounding) -> bool:
    """Whether a ``sfip_nwp`` request grades this sounding on Ogimet-NWP (#1154).

    Only when the analysis recorded that the model gave no cloud water
    (``model_cloud_water is False``; old packs carry None and keep SFIP) and
    the model has its own cloud envelope for Ogimet-NWP to run on.
    """
    return sounding.model_cloud_water is False and sounding.nwp_cloud_layers is not None


def _resolve_sounding(
    sounding,
    icing_method: str,
    cloud_source: str,
    convective_method: str,
    *,
    swap_icing: bool,
    swap_cloud: bool,
    swap_convective: bool,
):
    """One sounding resolved per the (already defaulted) engine methods.

    The body of :func:`_resolve_analyses`, one sounding at a time, so the
    digest prompt can resolve the waypoint soundings it prints with exactly
    the same rule (#1013). Returns a ``model_copy`` (never mutates).
    """
    # Corridor markers (#1138): only ``_apply_corridor`` sets them, after this.
    updates: dict = {"cloud_corridor_effective": False, "icing_corridor_effective": False}

    # --- cloud resolution ---
    if swap_cloud:
        if cloud_source == "nwp" and sounding.nwp_cloud_layers is not None:
            updates["cloud_layers"] = list(sounding.nwp_cloud_layers)
            _repoint_ceiling(
                sounding, updates,
                layers=sounding.nwp_cloud_layers,
                stored=(
                    sounding.indices.nwp_sounding_ceiling_ft
                    if sounding.indices else None
                ),
            )
            # Determine effective method from layer source tags. The
            # shared NATIVE_NWP_CLOUD_SOURCES set classifies all
            # three native envelope builders (GFS band geometry,
            # ECMWF/ICON 3D fraction, HRRR condensate #457) as plain
            # "nwp"; "nwp_synthesized" is reserved for genuinely
            # synthesized/heuristic layers. The old classifier keyed
            # on "grib" alone and mislabeled the other two native
            # sources in pilot-facing provenance (PR #508 review).
            from weatherbrief.models.analysis import (
                NATIVE_NWP_CLOUD_SOURCES,
            )

            sources = {cl.source for cl in sounding.nwp_cloud_layers}
            if not sources or sources <= NATIVE_NWP_CLOUD_SOURCES:
                updates["cloud_method_effective"] = "nwp"
            else:
                updates["cloud_method_effective"] = "nwp_synthesized"
        else:
            # Fallback: restore DD source
            updates["cloud_layers"] = list(sounding.dd_cloud_layers)
            updates["cloud_method_effective"] = "dd"
            _repoint_ceiling(
                sounding, updates,
                layers=sounding.dd_cloud_layers,
                stored=(
                    sounding.indices.dd_sounding_ceiling_ft
                    if sounding.indices else None
                ),
            )
    else:
        # DD source requested: ``cloud_layers`` already holds the
        # DD-derived layers, so there is nothing to swap — but the grade
        # was still produced *by* a method, and it must say so.
        updates["cloud_method_effective"] = "dd"

    # --- icing resolution ---
    # Reset on every path so a stale marker never survives ``model_copy``.
    updates["icing_sfip_fallback"] = False
    if swap_icing:
        if icing_method == "ogimet_nwp":
            updates["icing_zones"] = list(sounding.icing_ogimet_nwp_zones)
            # Ogimet-NWP needs a model-native cloud envelope. Without
            # one it returns [] (assess_icing_zones_ogimet_nwp bails on
            # `not clouds`), which is "method unavailable", NOT "ran,
            # found nothing". Flag it so the icing evaluators grade
            # UNAVAILABLE rather than clear-by-absence (#391). Clear
            # ``icing_method_effective`` explicitly when it could not run
            # — there is no honest method to badge (#408). Set on every
            # branch (like cloud/convective) so a stale value can never
            # survive ``model_copy(update=updates)``.
            # ``None`` is "no envelope"; ``[]`` is an envelope that
            # reports clear sky, so no cloud and no icing: assessed.
            if sounding.nwp_cloud_layers is None:
                updates["active_icing_available"] = False
                updates["icing_method_effective"] = None
            else:
                updates["icing_method_effective"] = "ogimet_nwp"
        elif icing_method == "sfip_nwp" and _sfip_falls_back(sounding):
            # #1154 (meteorology-decisions §109): without the model's cloud
            # water SFIP is the worse method below 10,000 ft, so this sounding
            # grades on Ogimet-NWP, whole column (never mixed per level), and
            # says so. Needs the model's own cloud envelope, which
            # ``_sfip_falls_back`` checks; without either, SFIP stays.
            updates["icing_zones"] = list(sounding.icing_ogimet_nwp_zones)
            updates["icing_method_effective"] = "ogimet_nwp"
            updates["icing_sfip_fallback"] = True
        elif icing_method == "sfip_nwp":
            updates["icing_method_effective"] = "sfip_nwp"
            updates["icing_zones"] = [
                IcingZone(
                    base_ft=z.base_ft,
                    top_ft=z.top_ft,
                    base_pressure_hpa=z.base_pressure_hpa,
                    top_pressure_hpa=z.top_pressure_hpa,
                    risk=z.risk,
                    icing_type=z.icing_type,
                    mean_temperature_c=z.mean_temperature_c,
                    mean_wet_bulb_c=z.mean_wet_bulb_c,
                    mean_rh_pct=z.mean_rh_pct,
                    mean_icing_index=z.mean_sfip_100,
                )
                for z in sounding.sfip_zones
            ]
    else:
        # Explicit "ogimet_dd": ``icing_zones`` already holds the
        # DD-derived zones — no swap, but the method still graded them.
        updates["icing_method_effective"] = "ogimet_dd"

    # --- convective resolution ---
    if swap_convective:
        nwp = sounding.convective_nwp
        updates["convective"] = nwp if nwp is not None else sounding.convective_thermo
        # Record which track actually graded (#408). "thermo" whenever
        # the model-native NWP convective was absent and we silently fell
        # back — the honesty gap this closes: a pilot who asked for NWP
        # convective grades on thermo wherever ``convective_nwp`` is None,
        # and until now nothing recorded that it happened.
        updates["convective_method_effective"] = "nwp" if nwp is not None else "thermo"
        # Dedicated fallback marker (#568). ``convective_method_effective``
        # cannot carry this: "thermo" there means *either* silent fallback
        # or an explicit thermo request, and the §18 DD-amber cap must
        # apply to the first and never to the second. This is the only
        # place that knows the requested method was "nwp", so the marker
        # is set here. Set on BOTH branches (like the method badge) so a
        # stale True can never survive ``model_copy(update=updates)``.
        updates["convective_nwp_fallback"] = nwp is None
    else:
        # Explicit "thermo": ``convective`` already holds the thermo
        # assessment — no swap, but badge the method that produced it.
        updates["convective_method_effective"] = "thermo"
        # The user asked for thermo and got thermo — not a fallback, so
        # the §18 cap must not fire and silently override their choice.
        updates["convective_nwp_fallback"] = False

    if updates:
        return sounding.model_copy(update=updates)
    return sounding


def resolve_sounding(sounding, cloud_source: str | None):
    """One sounding resolved per the profile's ``cloud_source`` (the other
    engine axes at their defaults), by the rule :func:`_resolve_analyses`
    applies to the route's soundings. For a sounding analysed outside the
    route analyses: the METAR-hour sounding of the observation comparison
    (#1105). Returns a ``model_copy`` (never mutates)."""
    icing_method = ENGINE_METHOD_DEFAULTS["icing_method"]
    cloud_source = cloud_source or ENGINE_METHOD_DEFAULTS["cloud_source"]
    convective_method = ENGINE_METHOD_DEFAULTS["convective_method"]
    swap_icing, swap_cloud, swap_convective = _swap_flags(
        icing_method, cloud_source, convective_method,
    )
    return _resolve_sounding(
        sounding, icing_method, cloud_source, convective_method,
        swap_icing=swap_icing, swap_cloud=swap_cloud, swap_convective=swap_convective,
    )


def resolve_waypoint_analyses(
    analyses: list,
    engine_methods: Mapping[str, str | None] | None,
) -> list:
    """Waypoint analyses (``ForecastSnapshot.analyses``) resolved like the advisories'.

    The digest prompt printed the stored, unresolved ``icing_zones`` (the
    Ogimet-DD variant) while the card graded the profile's method, so the
    digest and the card described different icing (#1013). *engine_methods*
    is the manifest's record of what the advisories graded on
    (``RouteAdvisoriesManifest.engine_methods``); ``None`` (a manifest from
    before #1013) returns *analyses* unchanged, the old prompt exactly.
    """
    if engine_methods is None:
        return analyses
    icing_method = engine_methods.get("icing_method") or ENGINE_METHOD_DEFAULTS["icing_method"]
    cloud_source = engine_methods.get("cloud_source") or ENGINE_METHOD_DEFAULTS["cloud_source"]
    convective_method = (
        engine_methods.get("convective_method") or ENGINE_METHOD_DEFAULTS["convective_method"]
    )
    swap_icing, swap_cloud, swap_convective = _swap_flags(
        icing_method, cloud_source, convective_method,
    )
    out = []
    for wa in analyses:
        soundings = {
            key: _resolve_sounding(
                sa, icing_method, cloud_source, convective_method,
                swap_icing=swap_icing, swap_cloud=swap_cloud,
                swap_convective=swap_convective,
            )
            for key, sa in wa.sounding.items()
        }
        out.append(wa.model_copy(update={"sounding": soundings}))
    return out


def engine_methods_record(
    icing_method: str | None,
    cloud_source: str | None,
    convective_method: str | None,
) -> dict[str, str]:
    """The engine methods the advisories graded on, defaults applied (#1013)."""
    return {
        "icing_method": icing_method or ENGINE_METHOD_DEFAULTS["icing_method"],
        "cloud_source": cloud_source or ENGINE_METHOD_DEFAULTS["cloud_source"],
        "convective_method": convective_method or ENGINE_METHOD_DEFAULTS["convective_method"],
    }


# ---------------------------------------------------------------------------
# Core advisory logic
# ---------------------------------------------------------------------------

def _compute_advisory_model_names(
    model_names: list[str],
    advisory_models: list[str] | None,
) -> list[str]:
    """Determine which models to use for advisory evaluation."""
    if advisory_models:
        filtered = [m for m in advisory_models if m in model_names]
    else:
        # Default: all models except best_match
        filtered = [m for m in model_names if m != "best_match"]
    # Fallback: if empty after filtering, use all models
    return filtered if filtered else model_names


def _models_failed_for_ctx(
    pack_dir: Path | None,
    advisory_models: list[str] | None,
) -> dict[str, str]:
    """Failed models (#835) from the pack's fetch meta, for ``RouteContext``.

    Restricted to the user's advisory model selection when there is one, so a
    model they excluded on purpose isn't reported missing. ``{}`` on old packs.
    """
    if pack_dir is None:
        return {}
    try:
        from weatherbrief.tasks.artifacts import load_fetch_meta

        failed = (load_fetch_meta(pack_dir) or {}).get("models_failed") or {}
    except (OSError, ValueError):
        logger.debug("Could not read models_failed from pack meta", exc_info=True)
        return {}
    return _restrict_to_advisory_models(failed, advisory_models)


def _restrict_to_advisory_models(
    failed: dict[str, str],
    advisory_models: list[str] | None,
) -> dict[str, str]:
    """Drop failed models the user excluded from advisories (#835).

    A model they deselected on purpose must never read as "unavailable".
    """
    if advisory_models:
        return {m: r for m, r in failed.items() if m in advisory_models}
    return dict(failed)


def _front_context(
    pack_dir: Path | None,
    enabled_ids: set[str] | None,
    advisory_enabled: dict[str, bool] | None = None,
    *,
    filename: str = "route_fronts.json",
) -> tuple[RouteFrontsManifest | None, set[str] | None]:
    """Load the front artifact (if any) and decide whether its advisory runs.

    Returns ``(route_fronts, enabled_ids)``. Two independent per-profile
    controls gate the front feature (issue #196, model B):

    * ``auto_front_detection`` is the *master* — it generates ``route_fronts.json``
      and drives the map / cross-section overlays. Its artifact being on disk is
      what we detect here.
    * the ``fronts`` advisory toggle independently gates whether the GREEN/AMBER/RED
      card surfaces. The card is informational (``affects_grade=False``).

    The advisory is ``default_enabled=False`` in the catalog, so it never runs on
    its own. When the artifact is present we inject it **by default** (so it is
    discoverable the moment the master is on), but we honor an *explicit* disable
    in the per-profile map — letting a pilot keep the overlays for situational
    awareness while opting out of the card.
    """
    if pack_dir is None:
        return None, enabled_ids
    from weatherbrief.tasks.artifacts import load_route_fronts

    route_fronts = load_route_fronts(pack_dir, filename=filename)
    if route_fronts is None:
        return None, enabled_ids

    from weatherbrief.analysis.advisories.fronts import FRONTS_ADVISORY_ID

    # Explicit per-profile opt-out: overlays stay (artifact still returned), but
    # the advisory grade is suppressed. ``is False`` so that an absent key or an
    # explicit ``True`` both fall through to the default-on injection below.
    if advisory_enabled is not None and advisory_enabled.get(FRONTS_ADVISORY_ID) is False:
        return route_fronts, enabled_ids

    if enabled_ids is None:
        # Materialize the default set so we don't accidentally disable the
        # other default advisories by passing a one-element enabled set.
        from weatherbrief.analysis.advisories import get_catalog

        enabled_ids = {e.id for e in get_catalog() if e.default_enabled}
    return route_fronts, set(enabled_ids) | {FRONTS_ADVISORY_ID}


def _compute_airport_conditions(
    rp_analyses: list[RoutePointAnalysis],
    cross_sections: list[RouteCrossSection],
    advisory_model_names: list[str],
    route: RouteConfig,
    airports_db_path: str | None = None,
) -> AirportConditions | None:
    """Compute airport conditions for departure/arrival."""
    try:
        from weatherbrief.analysis.airport_conditions import compute_airport_conditions

        runway_data = None
        airport_elevations = None
        if airports_db_path:
            from weatherbrief.airports import (
                get_airport_elevations,
                get_runway_ends,
            )

            icaos = [route.origin.icao, route.destination.icao]
            runway_data = get_runway_ends(icaos, airports_db_path)
            airport_elevations = get_airport_elevations(icaos, airports_db_path)

        return compute_airport_conditions(
            analyses=rp_analyses,
            cross_sections=cross_sections,
            models=advisory_model_names,
            dep_icao=route.origin.icao,
            dep_name=route.origin.name,
            arr_icao=route.destination.icao,
            arr_name=route.destination.name,
            runway_data=runway_data,
            airport_elevations=airport_elevations,
        )
    except Exception:
        logger.warning("Airport conditions computation failed", exc_info=True)
        return None


def _arrival_icao(
    route: RouteConfig | None,
    airport_conds: AirportConditions | None,
) -> str | None:
    """Destination ICAO from the route, falling back to the airport conditions."""
    if route is not None:
        return route.destination.icao
    if airport_conds is not None:
        return airport_conds.arrival.icao
    return None


def _departure_icao(
    route: RouteConfig | None,
    airport_conds: AirportConditions | None,
) -> str | None:
    """Origin ICAO from the route, falling back to the airport conditions."""
    if route is not None:
        return route.origin.icao
    if airport_conds is not None:
        return airport_conds.departure.icao
    return None


def _collect_airport_approaches(
    icao: str | None,
    airports_db_path: str | None,
    declared_approach_icaos: list[str] | None = None,
) -> AirportApproaches | None:
    """Published approaches at one airport, for the feasibility advisories.

    Read at the destination by ``approach_feasibility`` (#509) and at the origin
    by ``departure_feasibility`` (#829). Deliberately keyed on the ICAO rather
    than a ``RouteConfig`` so the recalc path (which has airport conditions but
    often no resolved route) can call it with exactly the same code. Returns
    ``None`` when the lookup could not run at all — the evaluator then reports
    UNAVAILABLE rather than "no approach".

    ``declared_approach_icaos`` carries the user's unpublished-approach
    declarations (#510). Every caller of this helper must supply it: the
    briefing, the recalculate/preview re-run, the alt-departure re-run and the
    timing scan all render the same advisories, so one that omits it would grade
    a declared field differently from the briefing beside it.
    """
    if not icao or not airports_db_path:
        return None
    try:
        from weatherbrief.airports import get_runway_approaches

        return get_runway_approaches(
            [icao], airports_db_path, declared_approach_icaos,
        ).get(icao)
    except Exception:
        logger.warning("Approach lookup failed for %s", icao, exc_info=True)
        return None


def _compute_route_sun(
    rp_analyses: list[RoutePointAnalysis],
    airport_conds: AirportConditions | None,
) -> "RouteSunAnalysis | None":
    """Full route solar analysis (night + sun-side + dep/arr glare) for the advisory.

    Unlike the analyze-stage call (which has no airport wind), this passes the
    airport conditions so the wind-best-runway glare assessments are populated.
    """
    try:
        from weatherbrief.analysis.sun import compute_route_sun

        dep = airport_conds.departure if airport_conds else None
        arr = airport_conds.arrival if airport_conds else None
        return compute_route_sun(rp_analyses, dep, arr)
    except Exception:
        logger.warning("Route sun analysis failed", exc_info=True)
        return None


def run_advisories(
    rp_analyses: list[RoutePointAnalysis],
    cross_sections: list[RouteCrossSection],
    elevation_profile: ElevationProfile | None,
    model_names: list[str],
    route: RouteConfig,
    total_distance_nm: float,
    advisory_models: list[str] | None = None,
    airports_db_path: str | None = None,
    enabled_ids: set[str] | None = None,
    advisory_enabled: dict[str, bool] | None = None,
    user_params: dict | None = None,
    aggregation: AdvisoryAggregation | None = None,
    pack_dir: Path | None = None,
    progress_callback: Callable[[str, str | None], None] | None = None,
    icing_method: str | None = None,
    cloud_source: str | None = None,
    convective_method: str | None = None,
    corridor_grading: bool = False,
    locale: str | None = None,
    cruise_speed_ias_kt: float | None = None,
    equipage: AircraftEquipage | None = None,
    altitude_table_step_ft: int | None = None,
    declared_approach_icaos: list[str] | None = None,
    models_failed: dict[str, str] | None = None,
    flight_path: FlightPath | None = None,
) -> AdvisoryResult:
    """Evaluate route advisories from analysis results.

    ``flight_path`` is the analysis stage's path (#1005); None builds one from
    the analyses unless ``WB_FLIGHT_PATH=off``.

    If *pack_dir* is set, persists the advisory manifest to disk.

    If *altitude_table_step_ft* is set, also sweeps the altitude-dependent
    advisories across the flight's altitude range (reusing the already-resolved
    analyses, cross-sections, and airport conditions — essentially free) and
    persists ``altitude_table.json``. This must happen here, while the
    cross-sections are still in memory (the pipeline clears them right after).
    """
    def _notify(stage: str, detail: str | None = None) -> None:
        if progress_callback is not None:
            progress_callback(stage, detail)

    rp_analyses = _resolve_analyses(
        rp_analyses, icing_method, cloud_source, convective_method,
        corridor_grading=corridor_grading,
    )

    advisory_model_names = _compute_advisory_model_names(model_names, advisory_models)

    # Airport conditions
    airport_conds = _compute_airport_conditions(
        rp_analyses, cross_sections, advisory_model_names, route, airports_db_path,
    )

    # Evaluate advisories
    _notify("route_advisories")
    try:
        from weatherbrief.analysis.advisories import RouteContext, evaluate_all, get_catalog

        # Front artifact — written before advisories in the
        # pipeline, so it is on disk by the time we get here when the pref is on.
        route_fronts, enabled_ids = _front_context(pack_dir, enabled_ids, advisory_enabled)

        # The pipeline passes the fetch stage's record; otherwise read the pack.
        if models_failed is None:
            models_failed = _models_failed_for_ctx(pack_dir, advisory_models)
        else:
            models_failed = _restrict_to_advisory_models(models_failed, advisory_models)
        flight_path = analyses_flight_path(
            rp_analyses, route.cruise_altitude_ft, stored=flight_path,
            elevation=elevation_profile, equipage=equipage,
            cruise_speed_ias_kt=cruise_speed_ias_kt,
            planned_duration_h=route.flight_duration_hours,
            cross_sections=cross_sections,
            level_changes=getattr(route, "level_changes", None),
        )
        ctx = RouteContext(
            analyses=rp_analyses,
            cross_sections=cross_sections,
            elevation=elevation_profile,
            models=advisory_model_names,
            cruise_altitude_ft=route.cruise_altitude_ft,
            flight_ceiling_ft=route.flight_ceiling_ft,
            total_distance_nm=total_distance_nm,
            airport_conditions=airport_conds,
            locale=locale,
            route_fronts=route_fronts,
            sun=_compute_route_sun(rp_analyses, airport_conds),
            arrival_approaches=_collect_airport_approaches(
                route.destination.icao, airports_db_path, declared_approach_icaos,
            ),
            departure_approaches=_collect_airport_approaches(
                route.origin.icao, airports_db_path, declared_approach_icaos,
            ),
            cruise_speed_ias_kt=cruise_speed_ias_kt,
            equipage=equipage,
            flight_duration_hours=route.flight_duration_hours,
            models_failed=models_failed,
            flight_path=flight_path,
            flight_path_live=flight_path_mode() == "live",
        )
        effective_aggregation = aggregation or AdvisoryAggregation.MAJORITY
        advisory_results = evaluate_all(ctx, enabled_ids, user_params, aggregation=effective_aggregation)
        advisory_results = label_corridor_grading(
            advisory_results, ctx.analyses, locale, corridor_grading=corridor_grading)
        manifest = RouteAdvisoriesManifest(
            advisories=advisory_results,
            catalog=get_catalog(),
            route_name=route.name,
            cruise_altitude_ft=route.cruise_altitude_ft,
            flight_ceiling_ft=route.flight_ceiling_ft,
            total_distance_nm=total_distance_nm,
            models=advisory_model_names,
            aggregation=effective_aggregation.value,
            airport_conditions=airport_conds,
            aircraft=equipage,
            models_failed=models_failed,
            flight_path=_path_summary(ctx),
            engine_methods=engine_methods_record(
                icing_method, cloud_source, convective_method,
            ),
            corridor_grading=corridor_grading,
            corridor_points=corridor_point_counts(ctx.analyses) if corridor_grading else {},
        )
        logger.info("Route advisories: %d evaluated (%d models)",
                     len(advisory_results), len(advisory_model_names))

        if pack_dir:
            from weatherbrief.tasks.artifacts import save_advisory_artifacts

            save_advisory_artifacts(pack_dir, manifest)

        # Precompute the altitude table while the cross-sections are still in
        # memory (the pipeline clears them right after advisories). Reuses the
        # resolved analyses + airport conditions — ~1ms/altitude. Failures here
        # never fail advisories: the lever falls back to the live endpoint.
        altitude_table = None
        if altitude_table_step_ft is not None:
            try:
                from weatherbrief.analysis.advisories.altitude_table import (
                    compute_altitude_table,
                )

                altitude_table = compute_altitude_table(
                    analyses=rp_analyses,
                    cross_sections=cross_sections,
                    elevation=elevation_profile,
                    models=advisory_model_names,
                    cruise_altitude_ft=route.cruise_altitude_ft,
                    flight_ceiling_ft=route.flight_ceiling_ft,
                    total_distance_nm=total_distance_nm,
                    airport_conditions=airport_conds,
                    step_ft=altitude_table_step_ft,
                    enabled_ids=enabled_ids,
                    user_params=user_params,
                    aggregation=effective_aggregation,
                    locale=locale,
                    cruise_speed_ias_kt=cruise_speed_ias_kt,
                    equipage=equipage,
                    flight_duration_hours=route.flight_duration_hours,
                    flight_path=flight_path,
                    departure_approaches=ctx.departure_approaches,
                    arrival_approaches=ctx.arrival_approaches,
                )
                if pack_dir and altitude_table is not None:
                    from weatherbrief.tasks.artifacts import save_altitude_table_artifacts

                    save_altitude_table_artifacts(pack_dir, altitude_table)
            except Exception:
                logger.warning("Altitude table precompute failed (non-fatal)", exc_info=True)
                altitude_table = None

        return AdvisoryResult(
            manifest=manifest,
            airport_conditions=airport_conds,
            altitude_table=altitude_table,
        )
    except Exception as exc:
        logger.warning("Route advisory evaluation failed", exc_info=True)
        return AdvisoryResult(manifest=None, error=str(exc))


def _path_summary(ctx) -> FlightPathSummary | None:
    """The path the cards read, for the manifest (#1005)."""
    if ctx.flight_path is None:
        return None
    return FlightPathSummary.of(ctx.flight_path, ctx.flight_path_live)


def run_advisories_from_pack(
    pack_dir: Path,
    route: RouteConfig | None = None,
    *,
    cruise_altitude_ft: int | None = None,
    flight_ceiling_ft: int | None = None,
    advisory_models: list[str] | None = None,
    enabled_ids: set[str] | None = None,
    advisory_enabled: dict[str, bool] | None = None,
    user_params: dict | None = None,
    aggregation: AdvisoryAggregation | None = None,
    airports_db_path: str | None = None,
    airport_conditions_recompute: Callable | None = None,
    icing_method: str | None = None,
    cloud_source: str | None = None,
    convective_method: str | None = None,
    corridor_grading: bool = False,
    locale: str | None = None,
    cruise_speed_ias_kt: float | None = None,
    equipage: AircraftEquipage | None = None,
    flight_duration_hours: float = 0.0,
    persist: bool = True,
    declared_approach_icaos: list[str] | None = None,
) -> AdvisoryResult:
    """Re-evaluate advisories from persisted pack_dir artifacts.

    Loads route_analyses, cross_sections, and elevation from disk.

    ``persist=False`` computes the manifest without writing
    ``route_advisories.json`` back to the pack — used by the eval rerun/diff
    so a "what changed" comparison never clobbers the saved baseline.

    Either *route* or *flight_ceiling_ft* must be provided.  When called
    from the API recalculate endpoint (no resolved RouteConfig available),
    pass ``flight_ceiling_ft`` directly and use
    ``airport_conditions_recompute`` for airport conditions.

    ``airport_conditions_recompute`` is called with
    ``(rp_analyses, cross_sections, advisory_model_names)``
    and should return ``AirportConditions | None``.
    """
    from weatherbrief.tasks.artifacts import (
        load_cross_sections,
        load_elevation_profile,
        load_route_analyses,
    )

    manifest = load_route_analyses(pack_dir)
    cross_sections = load_cross_sections(pack_dir)
    elevation = load_elevation_profile(pack_dir)

    analyses = _resolve_analyses(
        manifest.analyses, icing_method, cloud_source, convective_method,
        corridor_grading=corridor_grading,
    )

    # Resolve flight_ceiling_ft from route or explicit param
    effective_ceiling = flight_ceiling_ft
    if effective_ceiling is None and route is not None:
        effective_ceiling = route.flight_ceiling_ft
    if effective_ceiling is None:
        effective_ceiling = manifest.cruise_altitude_ft  # fallback

    # Resolve effective cruise altitude from override or manifest
    effective_cruise = cruise_altitude_ft if cruise_altitude_ft is not None else manifest.cruise_altitude_ft

    model_names = manifest.models
    advisory_model_names = _compute_advisory_model_names(model_names, advisory_models)

    # Airport conditions: use callback if provided, else compute from route
    airport_conds: AirportConditions | None = None
    if airport_conditions_recompute is not None:
        airport_conds = airport_conditions_recompute(
            analyses, cross_sections, advisory_model_names,
        )
    elif route and airports_db_path:
        airport_conds = _compute_airport_conditions(
            analyses, cross_sections, advisory_model_names,
            route, airports_db_path,
        )

    # Evaluate
    try:
        from weatherbrief.analysis.advisories import RouteContext, evaluate_all, get_catalog

        route_fronts, enabled_ids = _front_context(pack_dir, enabled_ids, advisory_enabled)

        # Prefer a freshly computed sun analysis (glare reflects recomputed airport
        # conditions); fall back to the manifest's precomputed value from the
        # original run when airport conditions are unavailable on recalc.
        route_sun = _compute_route_sun(analyses, airport_conds)
        if route_sun is None:
            route_sun = manifest.sun

        models_failed = _models_failed_for_ctx(pack_dir, advisory_models)
        flight_path = analyses_flight_path(
            analyses, effective_cruise, stored=getattr(manifest, "flight_path", None),
            elevation=elevation, equipage=equipage,
            cruise_speed_ias_kt=cruise_speed_ias_kt,
            planned_duration_h=(
                flight_duration_hours or getattr(manifest, "flight_duration_hours", 0.0)
            ),
            cross_sections=cross_sections,
            # A cruise override flies the whole flight at it (#1106).
            level_changes=(
                getattr(route, "level_changes", None)
                if route is not None and effective_cruise == manifest.cruise_altitude_ft
                else None
            ),
        )
        ctx = RouteContext(
            analyses=analyses,
            cross_sections=cross_sections,
            elevation=elevation,
            models=advisory_model_names,
            cruise_altitude_ft=effective_cruise,
            flight_ceiling_ft=effective_ceiling,
            total_distance_nm=manifest.total_distance_nm,
            airport_conditions=airport_conds,
            locale=locale,
            route_fronts=route_fronts,
            sun=route_sun,
            # Recalc has no resolved route on the API path, so both ends come
            # from the (re)computed airport conditions — the same ICAOs the
            # advisories grade against, which is what keeps this wiring point
            # from silently dropping them on recalculate (#509, #829).
            arrival_approaches=_collect_airport_approaches(
                _arrival_icao(route, airport_conds), airports_db_path,
                declared_approach_icaos,
            ),
            departure_approaches=_collect_airport_approaches(
                _departure_icao(route, airport_conds), airports_db_path,
                declared_approach_icaos,
            ),
            cruise_speed_ias_kt=cruise_speed_ias_kt,
            equipage=equipage,
            flight_duration_hours=flight_duration_hours,
            models_failed=models_failed,
            flight_path=flight_path,
            flight_path_live=flight_path_mode() == "live",
        )
        effective_aggregation = aggregation or AdvisoryAggregation.MAJORITY
        advisory_results = evaluate_all(ctx, enabled_ids, user_params, aggregation=effective_aggregation)
        advisory_results = label_corridor_grading(
            advisory_results, ctx.analyses, locale, corridor_grading=corridor_grading)
        result_manifest = RouteAdvisoriesManifest(
            advisories=advisory_results,
            catalog=get_catalog(),
            route_name=manifest.route_name,
            cruise_altitude_ft=effective_cruise,
            flight_ceiling_ft=effective_ceiling,
            total_distance_nm=manifest.total_distance_nm,
            models=advisory_model_names,
            aggregation=effective_aggregation.value,
            airport_conditions=airport_conds,
            aircraft=equipage,
            models_failed=models_failed,
            flight_path=_path_summary(ctx),
            engine_methods=engine_methods_record(
                icing_method, cloud_source, convective_method,
            ),
            corridor_grading=corridor_grading,
            corridor_points=corridor_point_counts(ctx.analyses) if corridor_grading else {},
        )

        if persist:
            from weatherbrief.tasks.artifacts import save_advisory_artifacts

            save_advisory_artifacts(pack_dir, result_manifest)

        # Per-point wind overlay at the effective cruise altitude.
        # Only meaningful when the caller passed an override that differs
        # from the manifest's baked cruise altitude; otherwise the
        # existing manifest wind_components already match.
        wind_overlay: RouteWindOverlay | None = None
        if cruise_altitude_ft is not None and cruise_altitude_ft != manifest.cruise_altitude_ft:
            from weatherbrief.tasks.analyze import compute_wind_overlay_at_altitude

            try:
                wind_overlay = compute_wind_overlay_at_altitude(
                    analyses, cross_sections, advisory_model_names, effective_cruise,
                )
            except Exception:
                logger.warning("Wind overlay computation failed", exc_info=True)

        return AdvisoryResult(
            manifest=result_manifest,
            airport_conditions=airport_conds,
            wind_overlay=wind_overlay,
        )
    except Exception as exc:
        logger.warning("Advisory re-evaluation from pack failed", exc_info=True)
        return AdvisoryResult(manifest=None, error=str(exc))


def run_altitude_table_from_pack(
    pack_dir: Path,
    *,
    cruise_altitude_ft: int,
    flight_ceiling_ft: int,
    step_ft: int = 2000,
    advisory_models: list[str] | None = None,
    enabled_ids: set[str] | None = None,
    user_params: dict | None = None,
    aggregation: AdvisoryAggregation | None = None,
    airport_conditions_recompute: Callable | None = None,
    icing_method: str | None = None,
    cloud_source: str | None = None,
    convective_method: str | None = None,
    corridor_grading: bool = False,
    locale: str | None = None,
    cruise_speed_ias_kt: float | None = None,
    equipage: AircraftEquipage | None = None,
    flight_duration_hours: float = 0.0,
    airports_db_path: str | None = None,
    declared_approach_icaos: list[str] | None = None,
) -> AltitudeTableResult:
    """Compute altitude advisory table from persisted pack artifacts.

    Loads analyses, cross-sections, and elevation once, then sweeps
    all altitude-dependent advisories across the altitude range.
    ``airports_db_path`` / ``declared_approach_icaos`` feed the endpoint
    approach lookups ``ifr_feasibility`` folds in (#863), as on recalc.
    """
    from weatherbrief.analysis.advisories.altitude_table import compute_altitude_table
    from weatherbrief.tasks.artifacts import (
        load_cross_sections,
        load_elevation_profile,
        load_route_analyses,
    )

    manifest = load_route_analyses(pack_dir)
    cross_sections = load_cross_sections(pack_dir)
    elevation = load_elevation_profile(pack_dir)

    analyses = _resolve_analyses(
        manifest.analyses, icing_method, cloud_source, convective_method,
        corridor_grading=corridor_grading,
    )

    model_names = manifest.models
    advisory_model_names = _compute_advisory_model_names(model_names, advisory_models)

    # Airport conditions
    airport_conds: AirportConditions | None = None
    if airport_conditions_recompute is not None:
        airport_conds = airport_conditions_recompute(
            analyses, cross_sections, advisory_model_names,
        )

    effective_aggregation = aggregation or AdvisoryAggregation.MAJORITY

    return compute_altitude_table(
        analyses=analyses,
        cross_sections=cross_sections,
        elevation=elevation,
        models=advisory_model_names,
        cruise_altitude_ft=cruise_altitude_ft,
        flight_ceiling_ft=flight_ceiling_ft,
        total_distance_nm=manifest.total_distance_nm,
        airport_conditions=airport_conds,
        step_ft=step_ft,
        enabled_ids=enabled_ids,
        user_params=user_params,
        aggregation=effective_aggregation,
        locale=locale,
        cruise_speed_ias_kt=cruise_speed_ias_kt,
        equipage=equipage,
        flight_duration_hours=flight_duration_hours,
        # Same ICAOs and lookup as the recalc path (#863).
        departure_approaches=_collect_airport_approaches(
            _departure_icao(None, airport_conds), airports_db_path,
            declared_approach_icaos,
        ),
        arrival_approaches=_collect_airport_approaches(
            _arrival_icao(None, airport_conds), airports_db_path,
            declared_approach_icaos,
        ),
    )


# ---------------------------------------------------------------------------
# Alt departure time helpers
# ---------------------------------------------------------------------------


def advisories_ungradeable(manifest: RouteAdvisoriesManifest | None) -> bool:
    """True when a manifest exists but *nothing in it graded* (issue #392).

    The single test behind both the UNAVAILABLE assessment and the decision to
    skip the LLM digest, so the two can never disagree about whether we have
    anything to say.

    ``None`` is deliberately **not** ungradeable: a pack whose advisory stage
    never ran at all is the pre-existing NULL-assessment case (advisories are an
    optional digest input), and that is a different failure from a stage that ran
    and came back with nothing. Keeping them apart is what lets NULL go on
    meaning "not assessed" while UNAVAILABLE means "assessed, and we have
    nothing".

    An empty advisory list counts as ungradeable — a manifest that graded zero
    advisories graded nothing.
    """
    if manifest is None:
        return False
    neutral = grade_neutral_ids()
    return all(
        adv.aggregate_status == AdvisoryStatus.UNAVAILABLE.value
        for adv in manifest.advisories
        if adv.advisory_id not in neutral
    )


def derive_assessment_from_advisories(
    manifest: RouteAdvisoriesManifest,
) -> tuple[str, str]:
    """Derive an overall assessment from an advisories manifest.

    Returns ``(assessment, reason)`` where assessment is the worst aggregate
    status across all advisories and reason summarises the RED/AMBER ones.

    With nothing to grade the answer is ``UNAVAILABLE``, never GREEN: an empty
    manifest means we could not assess the flight, not that we assessed it and
    found it clear. Same rule the aggregation already follows
    (``AdvisoryStatus.worst`` on an empty list) — this function used to
    short-circuit past it.
    """
    # Informational advisories (frost, #949) never move the grade or its reason.
    neutral = grade_neutral_ids()
    graded = [adv for adv in manifest.advisories if adv.advisory_id not in neutral]
    statuses = [
        AdvisoryStatus(adv.aggregate_status)
        for adv in graded
        if adv.aggregate_status != AdvisoryStatus.UNAVAILABLE.value
    ]
    if not statuses:
        return (
            ASSESSMENT_UNAVAILABLE,
            "No advisory could be graded — no usable model data for this route",
        )

    worst = AdvisoryStatus.worst(statuses)
    assessment = worst.value.upper()

    # Build reason from the non-green advisories
    concern_parts: list[str] = []
    for adv in graded:
        if adv.aggregate_status in ("red", "amber"):
            concern_parts.append(f"{adv.advisory_id}={adv.aggregate_status.upper()}")
    reason = ", ".join(concern_parts) if concern_parts else "All clear"
    return (assessment, reason)


def per_model_reasons_from_manifest(
    manifest: RouteAdvisoriesManifest,
) -> dict[str, str]:
    """Per-model RED/AMBER reason strings from an advisories manifest.

    Same ``"id=STATUS, ..."`` format as :func:`derive_assessment_from_advisories`
    builds for the aggregate, split by contributing model. A model with nothing
    flagged is absent from the result — callers treat absence as all-clear.
    """
    per_model: dict[str, list[str]] = {}
    neutral = grade_neutral_ids()
    for adv in manifest.advisories:
        if adv.advisory_id in neutral:
            continue
        for m in adv.per_model:
            if m.status.value in ("red", "amber"):
                per_model.setdefault(m.model, []).append(
                    f"{adv.advisory_id}={m.status.value.upper()}"
                )
    return {model: ", ".join(parts) for model, parts in per_model.items()}


def per_model_status_from_manifest(
    manifest: RouteAdvisoriesManifest,
) -> dict[str, dict[str, str]]:
    """Full per-(advisory, model) status map — ``{advisory_id: {model: STATUS}}``.

    Unlike :func:`per_model_reasons_from_manifest` (a compact RED/AMBER-only
    reason string), this records **every** graded status including GREEN and
    UNAVAILABLE, so the timing-scan artifact can reconstruct any advisory's
    per-model dot row at any candidate time without re-grading (#434). The map
    is coverage-scoped by construction — it carries exactly the models the
    manifest was graded on (ECMWF-only for the ±day sweep, the full set after a
    confirm). ``STATUS`` is upper-cased to match the ``assessment`` fields.
    """
    out: dict[str, dict[str, str]] = {}
    for adv in manifest.advisories:
        model_map = {m.model: m.status.value.upper() for m in adv.per_model}
        if model_map:
            out[adv.advisory_id] = model_map
    return out


# Cap on the number of named category chips surfaced on the flights-list card.
# Mirrors the briefing-page glance summary's intent: a few "what to look at"
# cues, not an exhaustive list.
ADVISORY_SUMMARY_TOP_CAP = 3


def summarize_advisories(manifest: RouteAdvisoriesManifest) -> AdvisorySummary:
    """Denormalize a manifest into a compact RED/AMBER summary for the card.

    Counts RED and AMBER advisories and builds a severity-ordered list of up
    to ``ADVISORY_SUMMARY_TOP_CAP`` named category chips (RED first, then
    AMBER; informational ones last, so one never leads a green briefing), mapping each ``advisory_id`` to its catalog display name. GREEN and
    UNAVAILABLE advisories are excluded entirely. Keeps the server-side
    severity rules consistent with the client glance summary
    (``web/ts/managers/briefing-ui.ts`` ``renderAdvisoryChips``).
    """
    names = {entry.id: entry.name for entry in manifest.catalog}

    red: list[RouteAdvisoryResult] = []
    amber: list[RouteAdvisoryResult] = []
    for adv in manifest.advisories:
        if adv.aggregate_status == AdvisoryStatus.RED:
            red.append(adv)
        elif adv.aggregate_status == AdvisoryStatus.AMBER:
            amber.append(adv)

    # Stable sort: RED before AMBER within the graded and the informational.
    neutral = grade_neutral_ids()
    flagged = sorted(red + amber, key=lambda adv: adv.advisory_id in neutral)
    top = [
        AdvisoryChip(
            status=AdvisoryStatus(adv.aggregate_status).value.upper(),
            name=names.get(adv.advisory_id, adv.advisory_id),
        )
        for adv in flagged
    ]

    return AdvisorySummary(
        red=len(red),
        amber=len(amber),
        top=top[:ADVISORY_SUMMARY_TOP_CAP],
    )


def run_alt_from_pack(
    pack_dir: Path,
    alt_departure_time: datetime,
    route: RouteConfig,
    *,
    advisory_models: list[str] | None = None,
    enabled_ids: set[str] | None = None,
    advisory_enabled: dict[str, bool] | None = None,
    user_params: dict | None = None,
    aggregation: AdvisoryAggregation | None = None,
    airports_db_path: str | None = None,
    airport_conditions_recompute: Callable | None = None,
    icing_method: str | None = None,
    cloud_source: str | None = None,
    convective_method: str | None = None,
    corridor_grading: bool = False,
    locale: str | None = None,
    cruise_speed_ias_kt: float | None = None,
    equipage: AircraftEquipage | None = None,
    cross_sections: list[RouteCrossSection] | None = None,
    persist: bool = True,
    detect_fronts: bool = True,
    declared_approach_icaos: list[str] | None = None,
    flight_path: FlightPath | None = None,
) -> AdvisoryResult:
    """Re-run analysis + advisories at an alt departure time using existing pack data.

    Loads cross-sections and route points from disk, calls
    ``analyze_all_route_points`` with the alt departure time (which picks
    different hourly forecasts via ``at_time()``), then evaluates advisories.
    Saves the result as ``route_advisories_alt.json``.

    The timing-scenario scan (``tasks/time_scan.py``) drives this in a
    per-candidate loop, so three knobs let it reuse the machinery without side
    effects: ``cross_sections`` skips the disk load and grades against the
    given (possibly enrichment-extended) sections; ``persist=False`` skips
    writing ``route_advisories_alt.json`` (candidates live in
    ``time_options.json``); ``detect_fronts=False`` skips the alt front re-run
    (``fronts`` is timing-``none`` and re-detecting per candidate would write
    files in a tight loop). ``flight_path`` reuses a path already built for
    this departure (default: built here, in the wind at that time).
    """
    from weatherbrief.tasks.analyze import analyze_all_route_points
    from weatherbrief.tasks.artifacts import (
        load_cross_sections,
        load_elevation_profile,
        load_route_points,
        save_alt_advisory_artifacts,
    )

    if cross_sections is None:
        cross_sections = load_cross_sections(pack_dir)
    route_points = load_route_points(pack_dir)
    elevation = load_elevation_profile(pack_dir)

    if not cross_sections or route_points is None:
        return AdvisoryResult(manifest=None, error="Missing cross-section or route-point data")

    # Re-run analysis at the alt departure time, on the same aircraft's path
    # (#1005), flown in the wind at that time (#1007). The time scan passes the
    # path its coverage check read, so both see the same point times.
    if flight_path is None:
        flight_path = route_flight_path(
            route_points, route.cruise_altitude_ft, elevation=elevation, equipage=equipage,
            cruise_speed_ias_kt=cruise_speed_ias_kt,
            planned_duration_h=route.flight_duration_hours,
            cross_sections=cross_sections, departure_time=alt_departure_time,
            level_changes=getattr(route, "level_changes", None),
        )
    path_live = flight_path_mode() == "live"
    # The corridor only for a profile that grades on it (#1138): its icing
    # samples are the costly part of the analysis, and nothing else reads it here.
    corridor = None
    if corridor_grading:
        from weatherbrief.analysis.cloud_corridor import load_corridor_for

        corridor = load_corridor_for(pack_dir, len(route_points))
    rp_analyses = analyze_all_route_points(
        cross_sections=cross_sections,
        route_points=route_points,
        departure_time=alt_departure_time,
        duration_hours=route.flight_duration_hours,
        cruise_altitude_ft=route.cruise_altitude_ft,
        flight_ceiling_ft=route.flight_ceiling_ft,
        elevation=elevation,
        flight_path=flight_path,
        path_times=path_live,
        corridor=corridor,
    )

    if not rp_analyses:
        return AdvisoryResult(manifest=None, error="Alt analysis produced no results")

    rp_analyses = _resolve_analyses(
        rp_analyses, icing_method, cloud_source, convective_method,
        corridor_grading=corridor_grading,
    )

    total_distance = route_points[-1].distance_from_origin_nm
    # Union across every point, first-seen order: a model whose sounding failed
    # at the origin alone must not vanish from the whole alt scenario (#807).
    model_names = list(dict.fromkeys(m for rpa in rp_analyses for m in rpa.sounding))
    advisory_model_names = _compute_advisory_model_names(model_names, advisory_models)

    # Airport conditions
    airport_conds: AirportConditions | None = None
    if airport_conditions_recompute is not None:
        airport_conds = airport_conditions_recompute(
            rp_analyses, cross_sections, advisory_model_names,
        )
    elif airports_db_path:
        airport_conds = _compute_airport_conditions(
            rp_analyses, cross_sections, advisory_model_names,
            route, airports_db_path,
        )

    # Evaluate advisories
    try:
        from weatherbrief.analysis.advisories import RouteContext, evaluate_all, get_catalog

        # Re-run front detection at the ALT ETAs. The alt analyses carry shifted
        # ``interpolated_time`` (re-analysed at ``alt_departure_time``), so over a
        # multi-hour offset a fast front sits at a different route position than at
        # the primary departure — reusing the primary artifact would grade the alt
        # scenario against stale fronts. Re-sampling the same snapshot at the alt
        # hours costs ~nothing. Gated on the primary artifact's presence (= the
        # ``auto_front_detection`` master was on at briefing time).
        if detect_fronts and pack_dir is not None and (pack_dir / "route_fronts.json").exists():
            try:
                from weatherbrief.tasks.fronts import run_fronts

                run_fronts(
                    rp_analyses,
                    route_name=route.name,
                    cruise_altitude_ft=route.cruise_altitude_ft,
                    advisory_models=advisory_models,
                    pack_dir=pack_dir,
                    out_name="route_fronts_alt.json",
                )
            except Exception:
                logger.warning("Alt front detection failed", exc_info=True)
        route_fronts, enabled_ids = _front_context(
            pack_dir, enabled_ids, advisory_enabled, filename="route_fronts_alt.json",
        )

        models_failed = _models_failed_for_ctx(pack_dir, advisory_models)
        ctx = RouteContext(
            analyses=rp_analyses,
            cross_sections=cross_sections,
            elevation=elevation,
            models=advisory_model_names,
            cruise_altitude_ft=route.cruise_altitude_ft,
            flight_ceiling_ft=route.flight_ceiling_ft,
            total_distance_nm=total_distance,
            airport_conditions=airport_conds,
            locale=locale,
            route_fronts=route_fronts,
            # Recomputed, not copied from the primary manifest: the alt
            # analyses carry the shifted ``interpolated_time``, so night /
            # low-sun intervals move with the departure — exactly what a
            # timing scenario is asking about (review 2026-08 §3.8, #807).
            sun=_compute_route_sun(rp_analyses, airport_conds),
            arrival_approaches=_collect_airport_approaches(
                _arrival_icao(route, airport_conds), airports_db_path,
                declared_approach_icaos,
            ),
            departure_approaches=_collect_airport_approaches(
                _departure_icao(route, airport_conds), airports_db_path,
                declared_approach_icaos,
            ),
            cruise_speed_ias_kt=cruise_speed_ias_kt,
            equipage=equipage,
            flight_duration_hours=route.flight_duration_hours,
            models_failed=models_failed,
            flight_path=flight_path,
            flight_path_live=path_live,
        )
        effective_aggregation = aggregation or AdvisoryAggregation.MAJORITY
        advisory_results = evaluate_all(ctx, enabled_ids, user_params, aggregation=effective_aggregation)
        advisory_results = label_corridor_grading(
            advisory_results, ctx.analyses, locale, corridor_grading=corridor_grading)
        manifest = RouteAdvisoriesManifest(
            advisories=advisory_results,
            catalog=get_catalog(),
            route_name=route.name,
            cruise_altitude_ft=route.cruise_altitude_ft,
            flight_ceiling_ft=route.flight_ceiling_ft,
            total_distance_nm=total_distance,
            models=advisory_model_names,
            aggregation=effective_aggregation.value,
            airport_conditions=airport_conds,
            aircraft=equipage,
            models_failed=models_failed,
            flight_path=_path_summary(ctx),
            engine_methods=engine_methods_record(
                icing_method, cloud_source, convective_method,
            ),
            corridor_grading=corridor_grading,
            corridor_points=corridor_point_counts(ctx.analyses) if corridor_grading else {},
        )

        if persist:
            save_alt_advisory_artifacts(pack_dir, manifest)
        logger.info("Alt advisory evaluation complete: %d advisories", len(advisory_results))

        return AdvisoryResult(manifest=manifest, airport_conditions=airport_conds)
    except Exception as exc:
        logger.warning("Alt advisory evaluation failed", exc_info=True)
        return AdvisoryResult(manifest=None, error=str(exc))
