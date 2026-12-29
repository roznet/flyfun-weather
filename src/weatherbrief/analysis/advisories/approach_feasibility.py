"""Approach feasibility advisory evaluator (issue #509).

Answers the arrival question nothing else in the briefing does: **can I get in,
on a runway I can also land on?**

``flight_category`` grades the destination's ceiling/visibility, ``airport_wind``
grades the wind, and ``enrich_wind`` picks the wind-best runway with no approach
awareness at all — so the briefing can say *"destination IFR, ceiling 600 ft,
best runway 24"* at a field where 24 has no approach and the ILS serves 06. This
evaluator owns that intersection: ceiling **and** wind **and** infrastructure.

Design rules that make this correct rather than merely plausible (all from #509):

1. **One minima table.** Decision heights come from
   ``analysis.alternate_requirement.APPROACH_CLASS_PROXY`` via
   ``proxy_for_approach`` — the same estimates the alternate-requirement card
   shows. A second table would drift.
2. **Asymmetric uncertainty.** Those DHs are *estimates*. Estimate uncertainty
   may push toward AMBER, never toward RED: RED needs a hard fact (no IAP at
   all) or a ceiling below even the **best-case** DH.
3. **Flag circling, don't grade it.** ``nav.db`` carries no circling minima and
   no "circling not authorised" flag, so a circling-only approach is surfaced as
   a compromise (AMBER), never given a computed circling verdict.
4. **Alignment is brittle.** Wind direction spreads across models at range and
   alignment is discrete, so the grade is computed per model and the registry's
   majority aggregation absorbs the disagreement. Near the wind boundary the
   verdict degrades to AMBER rather than flipping GREEN <-> RED.

The destination's flight category selects which logic applies — the alignment /
circling / tailwind reasoning only earns its keep once the pilot can no longer be
expected to complete the arrival visually:

* **VFR** -> GREEN, always. Approach infrastructure is irrelevant.
* **MVFR** -> IAP presence only, capped at AMBER (any approach -> GREEN, none ->
  AMBER). Never RED.
* **IFR / LIFR** -> the full logic below.

**Declared unpublished approaches (#510).** A pilot can declare that they have
an unpublished/self-briefed approach at a field — a cloud break procedure or a
private GNSS approach — which is common in the UK, where a field with zero AIP
rows (EGTF Fairoaks and friends) is routinely arrived at IFR. Without this,
every IFR arrival at such a home field grades RED, which is enough noise to make
the advisory worth ignoring. A declaration is treated as *"an approach exists,
alignment unknown"*: it is RNP-equivalent and circling-equivalent, so it can
never earn GREEN at IFR, and it is **never credited at LIFR** — with no
published procedure there are no published minima, so no decision height can be
claimed at all. It only ever removes the *infrastructure* penalty: ceiling,
visibility, wind and crosswind grading are untouched, and the airport-wide
best-case minima gate still reads published plates only.

Note that this AMBER does **not** fall out of the pre-existing rules, contrary
to the framing in #510. The no-straight-in fallback only softens off RED when
the weather supports circling (``circling_ceiling_ft`` / ``circling_visibility_m``,
1000 ft / 1500 m by default) — but an IFR ceiling is 500–1000 ft *by
definition*, so a declared field at 700 ft would still have graded RED, leaving
exactly the false REDs the declaration exists to damp. Hence the explicit
``_Softening.DECLARED`` and the no-published branch in ``_grade_full``.

Known gap (deliberate, #509 design constraint 4): at D-0 this should prefer the
TAF over the NWP consensus so the card cannot contradict the alternates card
beside it. Advisories run at pipeline step 3 and METAR/TAF are fetched at step
3.5, so ``RouteContext`` has no observation to read; the NWP consensus in
``airport_conditions.arrival`` is what is graded today.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from weatherbrief.analysis.advisories import RouteContext
from weatherbrief.analysis.advisories.registry import register
from weatherbrief.analysis.advisories.strings import adv_t
from weatherbrief.analysis.alternate_requirement import ApproachProxy, proxy_for_approach
from weatherbrief.models import (
    AdvisoryCatalogEntry,
    AdvisoryParameterDef,
    AdvisoryStatus,
    AirportClause,
    ModelAdvisoryResult,
    RouteAdvisoryResult,
)
from weatherbrief.models.airport_conditions import (
    AirportApproaches,
    AirportModelCondition,
    FlightCategory,
    RunwayApproach,
    RunwayWind,
)

ADVISORY_ID = "approach_feasibility"

# Categories at which the alignment / circling / tailwind logic applies. Above
# these the pilot completes the landing visually, so a misaligned or
# circling-only approach is not a penalty.
_FULL_LOGIC_CATEGORIES = (FlightCategory.IFR, FlightCategory.LIFR)


@dataclass(frozen=True)
class _EndPlan:
    """One candidate arrival: a straight-in approach paired with its wind."""

    approach: RunwayApproach
    wind: RunwayWind
    proxy: ApproachProxy

    @property
    def tailwind_kt(self) -> float:
        """Positive when the wind pushes from behind on this end."""
        return -self.wind.headwind_kt


class _Blocker(str, Enum):
    """WHAT stops the arrival, once no straight-in candidate is usable."""

    #: An end the wind is happy with exists, blocked only by its own approach's
    #: minima. Not misalignment at all — naming it as such was the #511 bug.
    MINIMA = "minima"
    #: Every approach-served end is out on wind. The genuine misalignment case.
    MISALIGNED = "misaligned"
    #: No straight-in approach is published here at all — circling-only
    #: procedures, or approaches whose runway could not be resolved. Distinct
    #: from MISALIGNED, which names the served ends; this one has none to name,
    #: and rendering it through the misaligned copy produced "approaches serve -".
    NO_STRAIGHT_IN = "no_straight_in"


class _Softening(str, Enum):
    """WHY (or whether) that blocker softens off RED."""

    #: Ceiling AND visibility support circling — a real option.
    CIRCLING = "circling"
    #: An approach we could not match to a runway; it may serve the very end the
    #: wind favours. Genuine uncertainty (design rule 2), so it softens.
    UNRESOLVED = "unresolved"
    #: The wind model produced no components for the served end(s). Also our
    #: gap, and a DIFFERENT gap — it must not borrow the unresolved copy.
    NO_WIND_DATA = "no_wind_data"
    #: The pilot declared an unpublished/self-briefed approach here (#510). Not
    #: a gap in our data at all — an operational fact we were told — but it
    #: softens for the same reason the others do: it means the published picture
    #: is not the whole picture. Never available at LIFR (see ``_grade_full``).
    DECLARED = "declared"
    #: Nothing softens it.
    NONE = "none"

    @property
    def status(self) -> AdvisoryStatus:
        return (
            AdvisoryStatus.RED if self is _Softening.NONE
            else AdvisoryStatus.AMBER
        )


def _fallback_detail(
    blocker: _Blocker, softening: _Softening, loc: str | None, **fields: object,
) -> str:
    """Compose the no-usable-straight-in copy from its two independent axes.

    The verdict here is a cross product — WHAT blocks the arrival x WHY it is
    not RED — and three review rounds on #511 each found a different cell of it
    rendering the wrong sentence, because the copy was picked by hand per
    branch. Composing the two halves means every cell has correct text by
    construction: a new blocker or a new softening reason adds ONE string, not a
    row or column of them, and none can silently fall back to another cell's
    wording.
    """
    cause = adv_t(f"approach_feasibility.blocked_{blocker.value}", loc, **fields)
    clause = adv_t(f"approach_feasibility.soften_{softening.value}", loc)
    return f"{cause} — {clause}"


@dataclass(frozen=True)
class _GradedPlan:
    """One candidate arrival with its two failure axes kept separate.

    ``status`` is the verdict for this candidate, but ``wind`` and ``minima``
    survive alongside it because "no usable straight-in" has two very different
    causes — the wind ruled the end out, or the end's own approach minima did —
    and they need different copy.
    """

    wind: AdvisoryStatus
    minima: AdvisoryStatus
    plan: _EndPlan

    @property
    def status(self) -> AdvisoryStatus:
        return AdvisoryStatus.worst([self.wind, self.minima])


def _proxy(approach: RunwayApproach) -> ApproachProxy:
    """Estimated minima for one approach — never ``None`` for a present IAP.

    ``proxy_for_approach`` only returns ``None`` for ``has_iap=False``, and the
    caller has already established that this approach exists; an unknown or
    unmapped ``approach_type`` degrades to the most-demanding non-precision
    range rather than to nothing.
    """
    proxy = proxy_for_approach(approach.approach_type, has_iap=True)
    assert proxy is not None  # noqa: S101 - narrows the type; see docstring
    return proxy


def _best_case_minima(
    approaches: list[RunwayApproach],
) -> tuple[float, float] | None:
    """Lowest plausible (decision height ft, visibility m) across the approaches.

    The *best case* deliberately: a forecast below this is below every plate the
    field could hold, which is the only ceiling/visibility fact hard enough to
    justify RED (design rule 2).

    **Circling-only procedures are excluded.** ``APPROACH_CLASS_PROXY`` holds
    *straight-in* minima, and real circling minima are categorically higher for
    the same approach class — so folding a circling ILS in would claim a 200 ft
    best case the field does not offer, an optimistic assumption sitting inside
    a RED gate. That is also design rule 3: we have no circling minima, so we
    flag circling rather than grading it.

    Returns ``None`` when every published approach is circling-only, i.e. there
    is no straight-in minimum to test the forecast against — the caller skips
    the gate and lets the fallback speak. (This ``None`` is live, not defensive:
    a circling-only field is the #509 EGKA-class shape.)
    """
    proxies = [_proxy(a) for a in approaches if not a.circling]
    if not proxies:
        return None
    return min(p.dh_lo for p in proxies), min(p.vis_lo for p in proxies)


def _wind_for_end(cond: AirportModelCondition, runway_id: str) -> RunwayWind | None:
    """The model's wind components on one runway end, if it computed them."""
    key = runway_id.strip().upper()
    return next((r for r in cond.all_runways if r.runway_id.strip().upper() == key), None)


def _straight_in_plans(
    cond: AirportModelCondition, approaches: list[RunwayApproach],
) -> list[_EndPlan]:
    """Every straight-in approach whose served end also has wind components.

    An approach whose end the wind model does not cover is dropped rather than
    assumed benign — it simply cannot be graded, and the remaining plans (or the
    absence of any) carry the verdict.

    Takes the *published* list rather than the container: a declared approach
    carries no runway and would be dropped anyway, but passing it in at all
    would invite a future caller to grade one.
    """
    plans: list[_EndPlan] = []
    for approach in approaches:
        if not approach.runway_id:
            continue
        wind = _wind_for_end(cond, approach.runway_id)
        if wind is None:
            continue
        plans.append(_EndPlan(
            approach=approach,
            wind=wind,
            proxy=_proxy(approach),
        ))
    return plans


def _plan_wind_status(
    plan: _EndPlan, tailwind_limit_kt: float, crosswind_limit_kt: float,
) -> AdvisoryStatus:
    """Grade the wind on one straight-in candidate.

    GREEN needs components genuinely within limits — no tailwind at all and a
    crosswind inside the limit. A tailwind that is still within the limit is a
    compromise (AMBER); beyond it the end is not usable straight-in, which is
    the only wind outcome that can feed the RED path.
    """
    tail = plan.tailwind_kt
    if tail > tailwind_limit_kt:
        return AdvisoryStatus.RED
    if tail > 0 or plan.wind.crosswind_kt > crosswind_limit_kt:
        return AdvisoryStatus.AMBER
    return AdvisoryStatus.GREEN


def _ceiling_text(cond: AirportModelCondition, loc: str | None) -> str:
    """The forecast ceiling as the arrival clause prints it (#1019).

    Printed at every category, VFR included: a VFR pilot reading this card
    otherwise sees no cloud figure at all. ``None`` is "no BKN/OVC layer".
    """
    if cond.ceiling_ft is None:
        return adv_t("approach_feasibility.no_ceiling", loc)
    return adv_t("approach_feasibility.ceiling", loc, ceiling=int(cond.ceiling_ft))


def _band_status(value: float | None, lo: float, hi: float) -> AdvisoryStatus:
    """Grade a forecast value against an estimated-minima band ``[lo, hi]``.

    Clear of the band (``>= hi``, the worst-case plate) -> GREEN; inside it ->
    AMBER, because the plate decides and we do not have it; below even the best
    case -> RED. This is where design rule 2 lives: the AMBER middle is exactly
    the width of our uncertainty about the published minima.
    """
    if value is None:
        return AdvisoryStatus.GREEN
    if value < lo:
        return AdvisoryStatus.RED
    if value < hi:
        return AdvisoryStatus.AMBER
    return AdvisoryStatus.GREEN


def _minima_status(
    cond: AirportModelCondition, proxy: ApproachProxy,
) -> AdvisoryStatus:
    """Grade ceiling AND visibility against one approach's estimated minima.

    A ceiling of ``None`` means the model found no BKN/OVC layer, which clears
    everything. A visibility of ``None`` means the model does not publish one
    (ECMWF visibility is GRIB-only) — the axis is skipped rather than flagged,
    matching ``flight_category``, which also does not read an absent visibility
    as a poor one.
    """
    return AdvisoryStatus.worst([
        _band_status(cond.ceiling_ft, proxy.dh_lo, proxy.dh_hi),
        _band_status(cond.visibility_m, proxy.vis_lo, proxy.vis_hi),
    ])


def _rank(status: AdvisoryStatus) -> int:
    """Order statuses best-first so the most usable arrival plan wins."""
    return {
        AdvisoryStatus.GREEN: 0,
        AdvisoryStatus.AMBER: 1,
        AdvisoryStatus.UNAVAILABLE: 2,
        AdvisoryStatus.RED: 3,
    }[status]


def _grade_full(
    cond: AirportModelCondition,
    approaches: AirportApproaches,
    params: dict[str, float],
    loc: str | None,
) -> tuple[AdvisoryStatus, str]:
    """IFR/LIFR logic: alignment, circling and tailwind all apply."""
    tailwind_limit = float(params.get("tailwind_limit_kt", 10))
    crosswind_limit = float(params.get("crosswind_limit_kt", 20))
    circling_ceiling = float(params.get("circling_ceiling_ft", 1000))
    circling_vis = float(params.get("circling_visibility_m", 1500))

    # A declaration is credited at IFR but never at LIFR (#510 hard cap): with no
    # published procedure there are no published minima, so no decision height
    # can be claimed at all — and LIFR is where a claimed DH would matter most.
    # This is the one place the cap is applied, and it gates BOTH the
    # no-published branch below and the DECLARED softening further down.
    declared_credited = (
        approaches.has_declared_approach
        and cond.flight_category != FlightCategory.LIFR
    )

    # Everything past this point reasons about minima, alignment or approach
    # class, so it reads ``published`` — never ``approaches``. A declaration has
    # no plate and no runway; letting it into these lists would hand a personal
    # assertion an estimated decision height (and, since it carries neither a
    # runway nor the circling flag, would silently read as UNRESOLVED alignment).
    published = approaches.published

    if not published:
        if approaches.has_declared_approach:
            # The #510 case: a UK field with a cloud break procedure and zero
            # AIP rows. Circling-equivalent, so it can never earn GREEN — but at
            # IFR it is a real consideration rather than a stopper, which is the
            # whole point of the declaration.
            if not declared_credited:
                return AdvisoryStatus.RED, adv_t(
                    "approach_feasibility.declared_lifr", loc, icao=approaches.icao,
                )
            return AdvisoryStatus.AMBER, adv_t(
                "approach_feasibility.declared_only", loc, icao=approaches.icao,
            )
        key = (
            "approach_feasibility.no_iap" if approaches.has_procedure_data
            else "approach_feasibility.no_procedure_data"
        )
        return AdvisoryStatus.RED, adv_t(key, loc, icao=approaches.icao)

    ceiling = cond.ceiling_ft

    # Hard forecast fact — below every plate the field could hold. Checked before
    # the wind so a genuinely un-shootable approach reads as such regardless of
    # which runway the wind favours.
    best_case = _best_case_minima(published)
    if best_case is not None:
        best_dh, best_vis = best_case
        if ceiling is not None and ceiling < best_dh:
            return AdvisoryStatus.RED, adv_t(
                "approach_feasibility.below_minima", loc,
                ceiling=int(ceiling), dh=int(best_dh),
            )
        if cond.visibility_m is not None and cond.visibility_m < best_vis:
            return AdvisoryStatus.RED, adv_t(
                "approach_feasibility.below_vis_minima", loc,
                vis=int(cond.visibility_m), min_vis=int(best_vis),
            )

    # Straight-in candidates, best arrival first. Wind and minima are kept
    # apart, not just merged into one verdict: when no candidate is usable, WHY
    # it is unusable decides which story the pilot gets (see the fallback).
    graded = sorted(
        (
            _GradedPlan(
                wind=_plan_wind_status(p, tailwind_limit, crosswind_limit),
                minima=_minima_status(cond, p.proxy),
                plan=p,
            )
            for p in _straight_in_plans(cond, published)
        ),
        key=lambda g: (_rank(g.status), g.plan.tailwind_kt, g.plan.wind.crosswind_kt),
    )

    best = graded[0] if graded else None
    if best is not None and best.status != AdvisoryStatus.RED:
        return best.status, adv_t(
            "approach_feasibility.straight_in", loc,
            approach=_approach_label(best.plan.approach),
            runway=best.plan.wind.runway_id,
            wind=_wind_note(best.plan, loc),
        )

    # ---- No usable straight-in. Resolve WHAT blocks it and WHY it isn't RED,
    # then compose the copy from both. Neither an approach we could not align
    # nor a served end the wind model did not cover may drive RED (design
    # rule 2) — those are our gaps, not facts about the arrival.
    alignment_unresolved = any(
        not a.runway_id and not a.circling for a in published
    )
    wind_unresolved = bool(approaches.served_runway_ids) and not graded

    # Circling needs BOTH a ceiling and the visibility to see the runway from
    # the circuit. A ceiling-only test softened a genuine "no way in" to
    # "plan for circling" in fog sitting above the straight-in visibility floor.
    # Absent values stay permissive, so a gap never hardens a grade.
    circling_supported = (
        (ceiling is None or ceiling >= circling_ceiling)
        and (cond.visibility_m is None or cond.visibility_m >= circling_vis)
    )

    # Circling outranks the declaration: when the weather genuinely supports
    # circling, "plan for circling" is the more actionable line, and it holds
    # whether or not the pilot declared anything.
    if circling_supported:
        softening = _Softening.CIRCLING
    elif declared_credited:
        softening = _Softening.DECLARED
    elif alignment_unresolved:
        softening = _Softening.UNRESOLVED
    elif wind_unresolved:
        softening = _Softening.NO_WIND_DATA
    else:
        softening = _Softening.NONE

    # An end the wind is happy with, blocked only by its own approach's minima,
    # is not misalignment: this is rule 2 applied per approach rather than
    # airport-wide (the airport-wide gate uses min(dh_lo) over ALL approaches,
    # so a lower-minima approach on a wind-blocked end can carry the ceiling
    # past it while the wind-favoured end's own minimum is not met).
    minima_blocked = [
        g for g in graded
        if g.wind != AdvisoryStatus.RED and g.minima == AdvisoryStatus.RED
    ]
    wind_best = cond.best_runway.runway_id if cond.best_runway else "-"

    if minima_blocked:
        closest = min(minima_blocked, key=lambda g: g.plan.proxy.dh_lo)
        return softening.status, _fallback_detail(
            _Blocker.MINIMA, softening, loc,
            runway=closest.plan.wind.runway_id,
            approach=_approach_label(closest.plan.approach),
            dh=int(closest.plan.proxy.dh_lo),
        )

    if not approaches.served_runway_ids:
        # Nothing straight-in to name — circling-only procedures, or approaches
        # whose runway would not resolve. Routing this through the misaligned
        # copy rendered "approaches serve -".
        return softening.status, _fallback_detail(
            _Blocker.NO_STRAIGHT_IN, softening, loc, wind_runway=wind_best,
        )

    return softening.status, _fallback_detail(
        _Blocker.MISALIGNED, softening, loc,
        served=", ".join(sorted(approaches.served_runway_ids)),
        wind_runway=wind_best,
    )


def _approach_label(approach: RunwayApproach) -> str:
    """Short label for one approach: its class, falling back to its name."""
    return approach.approach_type or approach.name or "IAP"


def _wind_note(plan: _EndPlan, loc: str | None) -> str:
    """Human phrasing of the wind on the chosen end."""
    tail = plan.tailwind_kt
    if tail > 0:
        return adv_t("approach_feasibility.tailwind", loc, kt=round(tail))
    return adv_t("approach_feasibility.headwind", loc, kt=round(-tail))


def _grade_mvfr(
    approaches: AirportApproaches, loc: str | None,
) -> tuple[AdvisoryStatus, str]:
    """MVFR: IAP presence only, capped at AMBER. Never RED.

    A declaration counts as presence here — that is the #510 MVFR row (AMBER ->
    GREEN) — but it gets its own copy: calling one "published" would be the same
    false claim in the sentence that the grade map refuses to make in the grade.
    """
    published = approaches.published
    if published:
        return AdvisoryStatus.GREEN, adv_t(
            "approach_feasibility.mvfr_ok", loc, count=len(published),
        )
    if approaches.has_declared_approach:
        return AdvisoryStatus.GREEN, adv_t(
            "approach_feasibility.mvfr_declared", loc, icao=approaches.icao,
        )
    return AdvisoryStatus.AMBER, adv_t("approach_feasibility.mvfr_no_iap", loc)


def grade_arrival_model(
    cond: AirportModelCondition,
    approaches: AirportApproaches,
    params: dict[str, float],
    loc: str | None,
) -> tuple[AdvisoryStatus, str]:
    """One model's grade and detail at the arrival, by flight category.

    VFR is always GREEN; MVFR checks IAP presence only; IFR/LIFR run the full
    logic. Public because ``ifr_feasibility`` folds this card's per-model
    grade into its arrival endpoint (#863, the §22 pattern), so the two cards
    grade the arrival with one function. Data gaps (``None`` /
    ``lookup_failed`` approaches, no condition) are the caller's to handle.
    """
    if cond.flight_category == FlightCategory.VFR:
        return AdvisoryStatus.GREEN, adv_t("approach_feasibility.vfr", loc)
    if cond.flight_category in _FULL_LOGIC_CATEGORIES:
        return _grade_full(cond, approaches, params, loc)
    return _grade_mvfr(approaches, loc)


def resolve_approach_params(ctx: RouteContext) -> dict[str, float]:
    """This card's parameters as ``evaluate_all`` would hand them to it.

    For ``ifr_feasibility``'s arrival axis (#863): the pilot's overrides when
    the card is in play, catalog defaults otherwise. A switched-off card still
    feeds the composite, exactly like the convective and icing axes (owner
    decision on #863: the switch decides which cards show, not what the IFR
    card knows).
    """
    defaults = {
        p.key: p.default
        for p in ApproachFeasibilityEvaluator.catalog_entry().parameters
    }
    return {**defaults, **ctx.advisory_params.get(ADVISORY_ID, {})}


@register
class ApproachFeasibilityEvaluator:
    """Is the instrument approach aligned with the runway the wind favours?"""

    @staticmethod
    def catalog_entry() -> AdvisoryCatalogEntry:
        return AdvisoryCatalogEntry(
            id=ADVISORY_ID,
            name="Approach Feasibility",
            short_description="Can you get in, on a runway you can also land on?",
            description=(
                "Joins three facts the briefing otherwise reports separately at "
                "the destination: the ceiling, the runway the wind favours, and "
                "which runways actually have a published instrument approach. "
                "A VFR destination is always green — it is visually reachable. "
                "At MVFR only the presence of an approach is checked (no "
                "approach at all is amber; alignment is not a penalty when the "
                "landing can be completed visually). At IFR/LIFR the full logic "
                "applies: green for a straight-in approach to a runway whose "
                "wind components are within limits and a ceiling clear of the "
                "estimated minima; amber for a compromise (circling required, "
                "ceiling inside the estimated minima band, or a tailwind still "
                "within limits); red only for a hard fact — no approach at all, "
                "a ceiling below even the best-case decision height, or an "
                "approach-served runway with an out-of-limits tailwind and no "
                "ceiling for circling. Decision heights are estimates shared "
                "with the alternate-requirement card, so uncertainty can only "
                "soften a grade, never harden it. If you have declared an "
                "unpublished approach at the destination in your account "
                "settings, a field with no published procedure is graded amber "
                "rather than red at IFR — never green, and never credited at "
                "LIFR, where there are no published minima to fly to. A "
                "declaration never affects alternate-minima calculations."
            ),
            category="flight_rules",
            timing_class="cheap",
            # Deliberately NOT timing_hint: the ceiling half of this advisory is
            # the same destination burn-off case ``flight_category`` already
            # hints on, and the wind half follows ``airport_wind``, which does
            # not hint either. A second hint on one phenomenon adds no lever.
            parameters=[
                AdvisoryParameterDef(
                    key="tailwind_limit_kt",
                    label="Tailwind limit",
                    description=(
                        "Tailwind on an approach-served runway above this is "
                        "treated as not usable straight-in"
                    ),
                    type="speed", unit="kt",
                    default=10, min=0, max=20, step=1,
                    audience="pilot",
                ),
                AdvisoryParameterDef(
                    key="crosswind_limit_kt",
                    label="Crosswind limit",
                    description=(
                        "Crosswind on an approach-served runway above this is a "
                        "compromise (amber). Crosswind severity itself is graded "
                        "by the Airport Wind advisory"
                    ),
                    type="speed", unit="kt",
                    default=20, min=5, max=40, step=5,
                    audience="pilot",
                ),
                AdvisoryParameterDef(
                    key="circling_ceiling_ft",
                    label="Circling ceiling",
                    description=(
                        "Assumed ceiling needed to circle. Below this a "
                        "misaligned approach can no longer be salvaged visually"
                    ),
                    type="altitude", unit="ft",
                    default=1000, min=500, max=2500, step=100,
                ),
                AdvisoryParameterDef(
                    key="circling_visibility_m",
                    label="Circling visibility",
                    description=(
                        "Assumed visibility needed to circle. Circling needs "
                        "visual reference to the runway, so a generous ceiling "
                        "in fog is not a way in"
                    ),
                    type="number", unit="m",
                    default=1500, min=800, max=5000, step=100,
                ),
            ],
        )

    @staticmethod
    def evaluate(ctx: RouteContext, params: dict[str, float]) -> RouteAdvisoryResult:
        loc = ctx.locale

        # The collection step could not run (old pack / no nav.db), or it ran
        # and could not determine the approach picture (unknown ICAO, procedure
        # query raised). Absent data is not a clear approach — and, just as
        # importantly, it is not a *missing* approach either: grading it would
        # turn a data gap into the grade map's most severe input.
        if (
            ctx.arrival_approaches is None
            or ctx.arrival_approaches.lookup_failed
            or ctx.airport_conditions is None
        ):
            return RouteAdvisoryResult.from_per_model(ADVISORY_ID, [], params)

        approaches = ctx.arrival_approaches
        arr = ctx.airport_conditions.arrival

        per_model: list[ModelAdvisoryResult] = []
        for model in ctx.models:
            cond = arr.condition_for_model(model)
            if cond is None:
                per_model.append(ModelAdvisoryResult.build(
                    model=model, status=AdvisoryStatus.UNAVAILABLE,
                    detail=adv_t("no_data", loc), affected=0, total=0,
                    total_distance_nm=ctx.total_distance_nm,
                ))
                continue

            status, detail = grade_arrival_model(cond, approaches, params, loc)

            # The category is structured so the aggregate prints the
            # cross-model consensus rather than this model's (#823). The
            # ceiling rides in the suffix, which the aggregate prints only when
            # this model's category IS the consensus — so the figure shown
            # always belongs to the category beside it (#1019).
            clause = AirportClause(
                end="arr", category=cond.flight_category, printed=True,
                head=f"{adv_t('airport.arr', loc)} {arr.icao}: ",
                suffix=f", {_ceiling_text(cond, loc)} — {detail}", locale=loc,
            )
            per_model.append(ModelAdvisoryResult.build(
                model=model, status=status,
                detail=clause.text,
                affected=1 if status != AdvisoryStatus.GREEN else 0,
                total=1,
                total_distance_nm=ctx.total_distance_nm,
                airport_clauses=[clause],
            ))

        return RouteAdvisoryResult.from_per_model(ADVISORY_ID, per_model, params)
