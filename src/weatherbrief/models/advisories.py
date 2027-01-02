"""Pydantic v2 models for the route advisory system.

Route advisories evaluate conditions across all route points to produce
deterministic GREEN/AMBER/RED assessments per advisory per model.
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    # Type-only: ``route_geometry`` imports from ``models``, so a runtime
    # import here would close the cycle. ``build`` only reads ``.nm`` /
    # ``.domain_nm`` off it, and ``from __future__ import annotations``
    # keeps the annotation a string.
    from weatherbrief.analysis.route_geometry import RouteExtent

from weatherbrief.models.flight_path import AircraftPerformance, FlightPathSummary  # noqa: E402
from weatherbrief.models.airport_conditions import (  # noqa: F401
    AirportConditions,
    FlightCategory,
)


class AdvisoryAggregation(str, Enum):
    """How per-model statuses are combined into an aggregate."""

    WORST = "worst"
    MAJORITY = "majority"


class AdvisoryStatus(str, Enum):
    """Route advisory status level."""

    GREEN = "green"
    AMBER = "amber"
    RED = "red"
    UNAVAILABLE = "unavailable"

    @classmethod
    def worst(cls, statuses: list[AdvisoryStatus]) -> AdvisoryStatus:
        """Return the most severe status, ignoring UNAVAILABLE.

        Nothing to grade — an empty list, or every input UNAVAILABLE — is
        UNAVAILABLE, never GREEN. Absent data is not a clear sky, and the
        callers that hand us an empty list (an evaluator with no airport
        domain, say) mean "we could not assess this", not "we assessed it
        and it is fine".
        """
        _ORDER = [cls.GREEN, cls.AMBER, cls.RED]
        valid = [s for s in statuses if s in _ORDER]
        if not valid:
            return cls.UNAVAILABLE
        result = cls.GREEN
        for s in valid:
            if _ORDER.index(s) > _ORDER.index(result):
                result = s
        return result

    @classmethod
    def majority(cls, statuses: list[AdvisoryStatus]) -> AdvisoryStatus:
        """Return the most common status; ties broken by worst among tied.

        UNAVAILABLE values are ignored. If all are UNAVAILABLE or empty,
        returns UNAVAILABLE — see :meth:`worst`.
        """
        _ORDER = [cls.GREEN, cls.AMBER, cls.RED]
        valid = [s for s in statuses if s in _ORDER]
        if not valid:
            return cls.UNAVAILABLE
        counts: dict[AdvisoryStatus, int] = {}
        for s in valid:
            counts[s] = counts.get(s, 0) + 1
        max_count = max(counts.values())
        tied = [s for s, c in counts.items() if c == max_count]
        return cls.worst(tied)


class MitigationKind(str, Enum):
    """Axis along which an advisory's flagged issue could be mitigated."""

    ALTITUDE = "altitude"             # fly a different altitude
    ROUTE_POSITION = "route_position"  # climb/descend at a different point along the route
    TIMING = "timing"                 # reserved for future use


class MitigationSegment(BaseModel):
    """One along-route band of a mitigation's vertical profile (issue #335).

    ``(dist_from_nm, dist_to_nm)`` is the along-track extent flown at ``altitude_ft``.
    Lives in the cross-section's native ``(distance × altitude)`` space so the
    varying-altitude overlay can render a mitigation profile directly.
    """

    dist_from_nm: float
    dist_to_nm: float
    altitude_ft: int


class MitigationTransition(BaseModel):
    """A climb/descent between two adjacent bands of a mitigation profile (issue #335)."""

    from_nm: float
    to_nm: float
    from_altitude_ft: int
    to_altitude_ft: int


class MitigationProfile(BaseModel):
    """The full vertical profile behind a mitigation — bands + transitions (issue #335).

    Optional and additive: v1 renders only the flat one-line ``detail`` on
    :class:`Mitigation`, while this carries the structured profile the shared
    vertical-profile solver produced, ready for the cross-section overlay. Old packs
    (no profile) deserialize with ``profile=None``.
    """

    segments: list[MitigationSegment] = Field(default_factory=list)
    transitions: list[MitigationTransition] = Field(default_factory=list)


class ShadowGrade(BaseModel):
    """What a rule in shadow would have graded on one model (#411 step 4).

    ``status`` is the rule's own grade for the hits it found (not the card's
    grade with the rule merged in); ``reason_code`` names the hit kind and
    ``points`` the route points it covers.
    """

    rule: str
    status: AdvisoryStatus
    reason_code: str
    points: int = 0
    detail: str = ""


class Mitigation(BaseModel):
    """A decision that could improve a flagged sub-issue — advice only.

    A mitigation never changes the advisory's grade (same contract as
    ``cross_check``). It reports the status **of the specific sub-issue it
    addresses** if applied (``mitigated_status``), NOT the overall advisory
    status — an advisory grades several axes via ``worst`` and a mitigation
    on one axis says nothing about the others. The ``addresses`` tag is a
    stable English machine token (not localized); human phrasing lives in the
    localized ``detail``.
    """

    kind: MitigationKind
    addresses: str                    # stable tag of the sub-issue, e.g. "cruise_imc",
                                      # "climb_deck", "descent_deck" (NOT localized)
    detail: str                       # localized human phrasing (via adv_t)
    mitigated_status: AdvisoryStatus  # status OF THE ADDRESSED ISSUE if applied —
                                      # NOT the advisory overall status
    altitude_ft: int | None = None    # set for ALTITUDE
    distance_nm: float | None = None  # set for ROUTE_POSITION
    reference: str | None = None      # e.g. "departure" / "arrival" — disambiguates distance
    # Optional structured profile from the shared vertical-profile solver (#335).
    # Additive/backward-compatible: v1 UIs render ``detail``; the cross-section overlay
    # consumes ``profile``. None on old packs and on non-solver mitigations.
    profile: MitigationProfile | None = None


class HighlightSeverity(str, Enum):
    """Severity of a highlight element (scrim cutout / ribbon segment).

    A superset of the amber/red used on scrim cutouts: the ribbon partition
    also carries GREEN ("checked, clear here") and UNAVAILABLE ("no sounding
    for this model here"). Distinct from :class:`AdvisoryStatus` because the
    highlight is a *per-point / per-region* verdict, not the route-level grade.
    """

    GREEN = "green"
    AMBER = "amber"
    RED = "red"
    UNAVAILABLE = "unavailable"


class RibbonSegment(BaseModel):
    """One run of the 1-D route verdict. Segments tile ``[0, total_nm]`` exactly.

    The ribbon grades the whole route along the x-axis — where along the route
    this advisory's verdict is green/amber/red/unavailable — as a gapless
    partition so that GREEN is never inferred from silence (an UNAVAILABLE gap
    must not render as "clear"). Distance-space (``nm``), same convention as
    :class:`MitigationSegment`.
    """

    dist_from_nm: float
    dist_to_nm: float
    severity: HighlightSeverity


class HighlightRegion(BaseModel):
    """One 2-D scrim cutout — where the hazard physically is. Flagged areas only.

    A region is a spotlight the scrim punches out of its dim wash, framed by a
    severity-colored outline. Emitted only for flagged (AMBER/RED) areas — a
    clean chart gets no scrim at all.

    ``base_ft``/``top_ft`` both ``None`` means the region has **no vertical
    extent to draw**, and what the renderers do with it depends on ``kind``:

    - a genuinely full-column hazard (``precip_column``, ``freezing_precip_column``
      — rain reaches the ground, the column IS the hazard) draws terrain-to-top;
    - ``tower_unresolved`` means *depth unknown*, not depth infinite: the point
      is flagged, but neither track published bounds for it. It draws as a
      narrow depth-unknown marker, never a terrain-to-top rectangle — a
      full-height box is the strongest possible claim about vertical extent,
      made exactly where there is the least information (#592).
    """

    dist_from_nm: float
    dist_to_nm: float
    base_ft: int | None = None   # None (both) = full column
    top_ft: int | None = None
    # Stable machine token for the geometry class, e.g. "cruise_imc", "tower".
    # Convective towers split three ways on where the DRAWN bounds came from:
    #   ``tower``            both bounds are the graded track's own
    #   ``tower_estimated``  at least one bound was borrowed from the thermo
    #     track because the graded (NWP) track did not publish it (#592). The
    #     depth is an estimate and the evidence for it lives on the *Thermo
    #     Convective* layer, not the graded one — so a chip that routes on
    #     ``method_id`` alone would send the pilot to a layer that is empty
    #     here. Rendered with a dashed outline, and the token a dual-layer
    #     selector keys on (#593).
    #   ``tower_unresolved`` neither track has both bounds: depth unknown.
    kind: str
    severity: HighlightSeverity  # amber | red (cutouts are only emitted for flagged areas)
    # Stable, non-localised provenance tokens (#393). All additive and
    # legacy-safe — old packs deserialize with them absent:
    #   ``reason_code`` — the machine token for *why* this region fired. Distinct
    #     from ``kind`` (the geometry class) and from ``severity``. It is emitted
    #     ONLY where an advisory can fire for genuinely different reasons that
    #     share a kind AND a severity — where neither the shape nor the colour
    #     tells them apart, and the difference changes the pilot's decision:
    #       ``icing_escape``  no_escape | no_escape_unknown | tight_margin | warm_escape
    #         (RED splits "we know you are trapped" from "we cannot tell")
    #       ``fiki_icing``    sld | severe_icing | thick_transit          (RED)
    #                         icing_at_cruise | transit_exposure          (AMBER)
    #         (SLD is a certification wall, not a severity; and loitering in ice
    #          is the one thing a FIKI aircraft cannot do)
    #       ``convective``    active_track | dd_trigger | dd_fallback
    #         (did the model's own scheme see the storm [active_track], or was it
    #          quiet and the loaded thermodynamics raised this point to AMBER
    #          [dd_trigger, #442]? DD never floors the colour to red — only the
    #          model's own HIGH does. Superseded the old ``thermo_floor`` value.
    #          ``dd_fallback`` [#568] is the third case: the model had NO native
    #          convective track here at all — its GRIB run is out of forecast
    #          range, or a D2 detection channel was incomplete — so the point is
    #          graded on thermodynamics because there was nothing else to grade
    #          on. Capped and red-excluded exactly like ``dd_trigger``; kept
    #          separable because "the scheme was quiet" and "there was no
    #          scheme" are different facts about the forecast.)
    #     Every other evaluator deliberately emits ``None``: their reason IS the
    #     advisory's definition (cloud_top = "tops above your ceiling"), or it is
    #     already carried by ``kind`` (vfr_feasibility's cruise_imc / climb_deck /
    #     descent_deck) or by ``severity`` (vmc_cruise's BKN amber vs OVC red).
    #     Do not "complete" them for tidiness — a reason that restates the
    #     definition is noise.
    #   ``metric_id`` — the cross-section layer this region localises to, so a
    #     chip can jump the user to the *right* layer rather than "the chart".
    #   ``method_id`` — the analysis method that produced the region's evidence:
    #     the *effective* one, so it names the method that actually ran rather
    #     than the one the user asked for (#408). Values are the `*_method_effective`
    #     tokens — clouds "dd" / "nwp" / "nwp_synthesized", icing "ogimet_dd" /
    #     "ogimet_nwp" / "sfip_nwp", convection "nwp" / "thermo". Never a compound
    #     token: when the convective thermo floor raises a quiet NWP grade it moves
    #     the severity, not the source, so the region still reads "nwp" — the
    #     grade moved, the track did not. Where the *drawn bounds* came from a
    #     different track than this one names, ``kind`` says so
    #     (``tower_estimated``, #592) — read the two together rather than taking
    #     ``method_id`` as the geometry's source. ``None`` for the evaluators
    #     with no user-selectable method axis (turbulence, mountain_wind, precip).
    reason_code: str | None = None
    metric_id: str | None = None
    method_id: str | None = None


class AdvisoryHighlights(BaseModel):
    """Cross-section highlight geometry for one advisory evaluated against one model.

    Two elements, each doing exactly one job (issue #373):

    - ``ribbon`` — a gapless 1-D partition of ``[0, total_nm]`` (the route
      verdict along the x-axis).
    - ``regions`` — 2-D scrim cutouts for flagged areas only (where the hazard
      physically is).

    Backend owns the geometry (evaluator logic decides *which* zones fired), so
    web and iOS never re-derive thresholds/altitude buffers client-side. Old
    packs deserialize with ``highlights=None`` on :class:`ModelAdvisoryResult`;
    both lists default empty. Payload cost is negligible (~20 route points).
    """

    ribbon: list[RibbonSegment] = Field(default_factory=list)
    regions: list[HighlightRegion] = Field(default_factory=list)
    peak_dist_nm: float | None = None  # optional "worst point" for jump-to-worst


class AdvisoryParameterDef(BaseModel):
    """Definition of a user-tunable parameter for an advisory."""

    key: str
    label: str
    description: str
    type: str  # "number", "percent", "altitude", "speed", "boolean"
    unit: str = ""
    default: float
    min: float | None = None
    max: float | None = None
    step: float | None = None
    # Curation tier driving progressive disclosure on the settings page (#387).
    # "pilot"    — a personal-minimum / aircraft-capability choice, rendered
    #              inline on the advisory row (high value, per-pilot/per-plane).
    # "advanced" — meteorological calibration; hidden behind the collapsed
    #              "Advanced" expander. Default so newly added params are
    #              safe-by-default (never leak into the compact view unasked).
    # Deliberately exactly two values — this is a curation mechanism, not a tag
    # taxonomy or a user-facing filter.
    audience: Literal["pilot", "advanced"] = "advanced"


class AdvisoryCatalogEntry(BaseModel):
    """Metadata for one advisory type — enough for the frontend to render controls."""

    id: str
    name: str
    short_description: str
    description: str
    category: str  # e.g. "icing", "cloud", "turbulence", "convective", "model"
    default_enabled: bool = True
    altitude_dependent: bool = False
    # Timing-scenario participation (timing-scenario-plan.md). Declarative
    # sibling of ``altitude_dependent`` — the scan asks the registry, so a new
    # evaluator auto-participates. The unifying principle: scan-worthy ⟺
    # GRIB-dependent ⟺ OM-insufficient.
    #   "scan"  — timing-sensitive and GRIB-dependent; ranks the scan margin
    #   "cheap" — timing-sensitive but OM-sufficient; never drives the scan
    #   "none"  — timing is not the lever (default)
    timing_class: Literal["scan", "cheap", "none"] = "none"
    # Participates in the "set Flexibility to scan for a better window" hint on
    # flights with Flexibility=None even when not scan-class (e.g. airport
    # fog/ceiling burn-off is OM/TAF-graded but a classic timing case). The
    # hint set is scan-class ∪ {timing_hint=True}.
    timing_hint: bool = False
    # Retired advisories (#827) stay registered so their code and strings remain
    # importable, but are never evaluated for a new briefing and are left out of
    # the served catalog (settings, help, a new pack's manifest). Old packs keep
    # rendering their stored cards from the catalog saved in their own manifest.
    retired: bool = False
    # Informational advisories (frost, #949) are shown and digested like any
    # other card but never move the briefing's overall assessment: the
    # assessment, its reason and the "anything graded?" test skip them
    # (``registry.grade_neutral_ids``). Sun predates this flag and still counts.
    affects_grade: bool = True
    parameters: list[AdvisoryParameterDef] = Field(default_factory=list)


class InterviewOption(BaseModel):
    """One answer to a setup-interview question (#387, slice 3).

    An option is a declarative patch over advisory settings: which advisories it
    enables/disables and which parameter values it sets. Applying an option
    writes ONLY the keys it declares. By construction every option of a question
    declares the same key set (so switching answers is reversible), and sibling
    questions declare *disjoint* keys (so answers never conflict on merge).
    """

    id: str
    label: str
    description: str = ""
    # {advisory_id: enabled}
    enabled: dict[str, bool] = Field(default_factory=dict)
    # {advisory_id: {param_key: value}}
    params: dict[str, dict[str, float]] = Field(default_factory=dict)


class InterviewQuestion(BaseModel):
    """One setup-interview question — an ordered set of mutually exclusive options."""

    id: str
    title: str
    help: str = ""
    options: list[InterviewOption] = Field(default_factory=list)


class Interview(BaseModel):
    """The declarative setup-interview structure served to clients (#387).

    Ordered questions; each option carries the patch it would apply. Lives in the
    advisories package (backend) so web and iOS share one definition. The client
    stores the chosen answers under ``settings_json.interview`` for idempotent
    re-runs.
    """

    questions: list[InterviewQuestion] = Field(default_factory=list)


def published_pct(nm: float, domain_nm: float) -> float:
    """Distance-based coverage, rounded like the rest of the published numbers.

    Public because it is the *rule*, not a helper: the extent invariants
    (``analysis/advisories/invariants.py``) recompute the published percentage
    with this same function, so a field set by a path that bypassed ``build()``
    is what shows up as a violation.

    A non-zero extent never rounds down to ``0.0``. A sliver of a long route is
    0.03% by arithmetic, and publishing that as ``0.0`` puts "0%" — which every
    consumer reads as "nothing wrong" — beside a RED verdict and a non-zero
    ``affected_points`` (#578, the general form of #571 review round 9). The
    floor is the smallest number the published precision can carry.
    """
    if domain_nm <= 0:
        return 0.0
    raw = 100.0 * nm / domain_nm
    pct = round(raw, 1)
    return 0.1 if pct == 0.0 and raw > 0 else pct


AirportEnd = Literal["dep", "arr"]


class AirportClause(BaseModel):
    """One model's flight category at one airport, as an advisory read it (#823).

    The category itself is the same for every advisory (they all read
    ``ctx.airport_conditions.<end>.condition_for_model(model)``); what used to
    differ was *which model* each advisory's aggregate sentence spoke for. So
    the airport-reading evaluators record each model's category here as data,
    beside the sentence, and :meth:`RouteAdvisoryResult.from_per_model` swaps
    the representative's airport clause for the cross-model consensus.

    Every model with a condition records a clause, printed or not: the
    consensus counts all of them, so an advisory that only prints non-VFR
    airports (VFR feasibility) still agrees with one that prints every airport.
    ``category=None`` means the model has no condition there (UNAVAILABLE) and
    is never counted.

    When ``printed``, ``head + category.value + suffix`` is a substring of the
    model's ``detail``, exactly as the evaluator wrote it: ``head`` is the
    "Arr EDQC: " lead-in, ``suffix`` the model-specific text after the category
    (", convective MODERATE nearby", the LIFR-below-minima ceiling, the
    approach clause). ``locale`` is the evaluator's, for the dissent note.
    """

    end: AirportEnd
    category: FlightCategory | None = None
    printed: bool = False
    head: str = ""
    suffix: str = ""
    locale: str | None = None

    @property
    def text(self) -> str:
        """The clause as it appears in the per-model detail ("" if not printed)."""
        if not self.printed or self.category is None:
            return ""
        return f"{self.head}{self.category.value}{self.suffix}"


# The turbulence card's windy line shows from this wind, in whole kt as
# printed (#1179, §114). Lives here because the reading decides it.
LOW_WIND_SHOW_KT = 30


class LowWindEnd(BaseModel):
    """One model's low-level wind at one end of the route (#1179, §114).

    Heights are altitudes (ft), as printed: ``wind_at_ft`` rounded to 100 ft,
    ``band_top_ft`` (the "likely bumpy below" height: the higher of 3,000 ft
    above the model's ground and its mixed layer top) rounded to 500 ft.
    ``cruise_*`` is set only where the cruise level is below 3,000 ft above
    ground at that end. Recorded whatever the speed, so the cross-model step
    counts every model that has a wind.
    """

    end: AirportEnd
    wind_kt: int
    wind_at_ft: int
    band_top_ft: int
    cruise_wind_kt: int | None = None
    cruise_at_ft: int | None = None
    # The cruise level is below ``band_top_ft`` here.
    cruise_in_band: bool = False

    @property
    def strength_kt(self) -> int:
        """The strongest low wind read here: what the cross-model step ranks."""
        return max(self.wind_kt, self.cruise_wind_kt or 0)

    @property
    def cruise_case(self) -> bool:
        """The cruise itself flies in strong low wind here.

        Either the wind at a low cruise is strong, or the cruise sits under
        the bumpy band's top while the 2,000 ft wind is strong: the card
        cannot then call the ride "mostly smooth".
        """
        cruise_strong = (
            self.cruise_wind_kt is not None
            and self.cruise_wind_kt >= LOW_WIND_SHOW_KT
        )
        return cruise_strong or (
            self.cruise_in_band and self.wind_kt >= LOW_WIND_SHOW_KT
        )

    @property
    def windy(self) -> bool:
        return self.strength_kt >= LOW_WIND_SHOW_KT

    @property
    def quoted(self) -> tuple[int, int]:
        """(wind kt, altitude ft) the sentence quotes for this end."""
        if (
            self.cruise_wind_kt is not None
            and self.cruise_at_ft is not None
            and self.cruise_wind_kt >= LOW_WIND_SHOW_KT
        ):
            return self.cruise_wind_kt, self.cruise_at_ft
        return self.wind_kt, self.wind_at_ft


class LowWindClause(BaseModel):
    """What the turbulence card needs to add its windy line (#1179).

    ``base_detail`` is the card's sentence without the line, ``smooth`` says
    it is the plain "smooth ride" one, ``ends`` this model's readings.
    :meth:`RouteAdvisoryResult.from_per_model` rebuilds the aggregate sentence
    from the representative's base and the cross-model readings, so the line
    follows the profile's aggregation and survives a re-aggregation.
    """

    ends: list[LowWindEnd] = Field(default_factory=list)
    base_detail: str = ""
    smooth: bool = False
    locale: str | None = None


class ModelAdvisoryResult(BaseModel):
    """Result of one advisory evaluated against one model's data."""

    model: str
    status: AdvisoryStatus
    detail: str = ""
    affected_points: int = 0
    total_points: int = 0
    affected_pct: float = 0.0
    affected_nm: float = 0.0
    total_nm: float = 0.0
    # Optional second extent at a higher threshold (e.g. convective MODERATE+ vs
    # the LOW-floor primary extent), so the aggregate can anchor its headline on
    # actual concern rather than the min-threshold union (#300). Stays 0 for
    # evaluators that don't populate it; convective sets it explicitly.
    affected_mod_points: int = 0
    affected_mod_pct: float = 0.0
    affected_mod_nm: float = 0.0
    # The extent's DENOMINATOR in nm (#571). Equal to ``total_nm`` for every
    # evaluator whose domain is the whole route; ``mountain_wind``'s domain is
    # the route's mountain points, so its coverage is a share of mountain miles
    # and a consumer dividing ``affected_nm`` by ``total_nm`` would understate it
    # as badly as the old message overstated it. 0.0 on old packs.
    domain_nm: float = 0.0
    # Human-readable name of a denominator that is NOT the whole route ("high
    # terrain"). None means the route, which is the common case. Consumers that
    # print a percentage (the digest prompt, the MCP views) must qualify it with
    # this rather than presenting a domain fraction as route coverage.
    affected_domain: str | None = None
    # Optional details-only metadata: divergence between the chosen method and
    # an independent second derivation (e.g. convective DD-vs-model scheme).
    # Never affects the grade; surfaced only in the info popup and LLM digest.
    cross_check: str | None = None
    # Per-model mitigations: alternative/mitigating decisions that would improve
    # a flagged sub-issue (advice only — never alters ``status``). Defaults empty
    # so old packs deserialize cleanly.
    mitigations: list[Mitigation] = Field(default_factory=list)
    # Per-model cross-section highlight geometry (scrim regions + verdict ribbon,
    # issue #373). None on old packs and for evaluators that don't emit it. Never
    # affects the grade — it locates *where* the verdict comes from.
    highlights: AdvisoryHighlights | None = None
    # Stable id of the analysis method that actually controlled this model's
    # grade (#393) — ``sfip``, ``ogimet_nwp``, ``dewpoint_depression``, or a
    # compound like ``nwp_with_dd_floor``. This is what a method badge on the
    # chip must source from — NOT the user's selected method in settings, which
    # may differ from the one that drove the result. None when the evaluator has
    # no selectable method, and on old packs (legacy-safe).
    primary_method_id: str | None = None
    # This model's flight category at each airport the advisory reads (#823),
    # whether or not the sentence prints it. Feeds the cross-model airport
    # consensus in ``from_per_model``; never affects ``status`` or ``detail``.
    # Empty for advisories that don't read airports, and on old packs.
    airport_clauses: list[AirportClause] = Field(default_factory=list)
    # This model's AMBER comes from a signal that must not be voted away
    # (#411, §82: the model's own precipitation type on ``freezing_precip``).
    # Read only by ``from_per_model(..., escalate_on_red=True)``, where it
    # floors the aggregate at AMBER like one RED model does. False everywhere
    # else and on old packs.
    floors_aggregate: bool = False
    # Rules running in shadow on this model (#411 step 4, §84): what each would
    # have graded, recorded so a replay over stored briefings can measure them
    # before they go live. Never affects ``status``, ``detail`` or the
    # aggregate; clients ignore it. Empty when no shadow rule fired.
    shadow: list[ShadowGrade] = Field(default_factory=list)
    # Where this model's cloud / icing were graded (#1138): "corridor" (within
    # 15 km of track) or "route". Set on every cloud and icing card
    # (``tasks.advise.CORRIDOR_CLOUD_CARDS`` / ``CORRIDOR_ICING_CARDS``), with
    # "route" when the profile grades on the route only (#1173): the clients
    # read it to pick the cross-section view while the card is focused. None
    # when the card reads neither, or on briefings older than #1173 for
    # route-only profiles. The words go into ``detail`` only for profiles that
    # grade on the corridor.
    graded_on: Literal["corridor", "route"] | None = None
    # Turbulence only (#1179): this model's low-level wind readings and the
    # sentence they were added to. None on every other card, on models with
    # no data, and on briefings before #1179. Never affects ``status``.
    low_wind: LowWindClause | None = None
    # The sentence has something to say even on a GREEN (#1179 part B): set
    # by the evaluator for the few cases that should not sit in "All clear"
    # (turbulence moderate or worse over a short stretch, convective showers
    # firing, en-route snow, possible frost). The windy line counts too, but
    # it is read from ``low_wind`` across models, not from here.
    notable: bool = False

    @classmethod
    def build(
        cls,
        *,
        model: str,
        status: AdvisoryStatus,
        detail: str,
        affected: int,
        total: int,
        total_distance_nm: float,
        affected_mod: int | None = None,
        extent_mod: RouteExtent | None = None,
        extent: RouteExtent | None = None,
        domain_nm: float | None = None,
        affected_domain: str | None = None,
        cross_check: str | None = None,
        mitigations: list[Mitigation] | None = None,
        highlights: AdvisoryHighlights | None = None,
        primary_method_id: str | None = None,
        affected_nm: float | None = None,
        airport_clauses: list[AirportClause] | None = None,
    ) -> ModelAdvisoryResult:
        """Build a result, computing pct and nm from point counts.

        ``affected_mod`` is an optional higher-threshold count (e.g. convective
        MODERATE+). Pass ``extent_mod`` with it — the same ``RouteExtent`` the
        message formatted for that tier. Without one its nm can only be derived
        proportionally, and the evaluator's own message quotes the
        geometry-accurate figure — which is how ecmwf came to print
        "MODERATE+ over 264nm (45%)" beside an ``affected_pct`` of 68.8 (#571).
        It is an extent rather than a bare nm for the same reason ``extent`` is:
        a lone numerator cannot carry its own denominator, nor say whether its
        miles are real (see ``distance_known`` below).

        ``extent`` is the preferred way to publish the geometry: pass the same
        :class:`RouteExtent` the message formatted and the gate graded, and
        ``affected_nm`` and ``domain_nm`` are taken from it **together**. Passing
        them separately is still supported for the composites that measure two
        populations, but it is a footgun — an ``affected_nm`` supplied without
        its ``domain_nm`` silently falls back to the whole route, so a
        partially-assessed model publishes an ``affected_pct`` computed against
        a denominator neither the gate nor the sentence used. That is the D2
        defect this class exists to prevent, reachable by omission (#571 review).

        ``domain_nm`` is the denominator the extent was measured against, and
        ``affected_domain`` names it when it is not the whole route. Both default
        to the route.

        ``affected_pct`` is derived from the geometry, not from the point counts
        (#571 Stage 2): ``100 x affected_nm / domain_nm``. Route points are not
        evenly spaced, so a point ratio graded the same weather differently
        depending on where ``interpolate_route`` inserted waypoints, and it could
        not agree with the nm published beside it.

        ``affected_nm`` is an optional geometry-accurate extent (#393): when the
        evaluator derives grade and geometry from one ``EvidenceSample`` list, it
        passes the midpoint-owned-cell distance of the *affected* points here. It
        cannot then contradict ``affected_pct`` because both count the same
        samples — the drift that reverted the earlier ribbon-derived attempt
        (#391) is gone once one predicate feeds both. When omitted, ``affected_nm``
        falls back to the proportional ``total_distance_nm * affected / total``.
        """
        # Explicit None check (not `or 0`) so a future caller can pass a genuine
        # 0 meaning "tracked this threshold, zero points qualified" (#302 review).
        mod = affected_mod if affected_mod is not None else 0

        # affected_nm is the nm form of affected_points and must stay consistent
        # with affected_pct — both key off the same ``affected`` count. Under the
        # single-assessment refactor (#393) the evaluator may pass a
        # geometry-accurate ``affected_nm`` (midpoint-owned cells of the affected
        # points); it stays consistent because it counts the same samples that
        # produced ``affected``. Absent it, we fall back to the proportion.
        degenerate_pct: float | None = None
        degenerate_mod_pct: float | None = None
        proportional_nm = round(total_distance_nm * affected / total, 1) if total > 0 else 0
        proportional_mod_nm = (
            round(total_distance_nm * mod / total, 1) if total > 0 else 0
        )
        if extent is None and total_distance_nm <= 0 and total > 0:
            # No extent AND no route length: the pct below would be
            # ``published_pct(0.0, 0.0)`` → 0.0 whatever the status, so a RED airport
            # verdict on a zero-length route published ``affected_pct: 0.0``
            # beside ``affected_points: 1``. The airport-scoped advisories
            # (airport_wind, density_altitude, llws, flight_category) build with
            # ``affected=1, total=1`` and no geometry, so the point ratio is the
            # only answer they have — and the one they gave before this PR
            # derived the percentage from distance (#571 review round 9). Same
            # rule ``route_extent`` applies to the same degenerate route.
            degenerate_pct = 100.0 * affected / total
            if mod:
                degenerate_mod_pct = 100.0 * mod / total
        # A zero-length route's nm figures are synthetic scaffolding that exists
        # only to keep the RATIO measurable. Publishing them would put
        # `domain_nm: 400` beside `total_nm: 0` on the MCP and LLM surfaces —
        # actively misleading rather than imprecise (#571 review round 6).
        # Publish no miles; the percentages below are still the real ones, taken
        # from the extents. The zeroing is unconditional: once the extent says
        # its miles are not real, no mile field measured against that same
        # geometry is publishable either, whoever supplied it.
        #
        # ``extent`` fills numerator and denominator at once; explicit kwargs
        # otherwise win, so a composite can publish a different population
        # deliberately.
        if extent is not None:
            if not extent.distance_known:
                affected_nm = 0.0
                domain_nm = 0.0
                degenerate_pct = extent.pct
            else:
                if affected_nm is None:
                    affected_nm = extent.nm
                if domain_nm is None:
                    domain_nm = extent.domain_nm
        # Same treatment for the higher-threshold tier. It needs its own branch
        # rather than riding ``extent``'s: the mod extent carries its own
        # ``pct``, and on a degenerate route that ratio is the only honest
        # answer — ``published_pct`` below would divide by a domain of 0 and publish
        # ``affected_mod_pct: 0.0`` beside a non-zero ``affected_mod_points``.
        affected_mod_nm: float | None = None
        if extent_mod is not None:
            if not extent_mod.distance_known:
                affected_mod_nm = 0.0
                degenerate_mod_pct = extent_mod.pct
            else:
                affected_mod_nm = extent_mod.nm
        resolved_nm = (
            round(affected_nm, 1) if affected_nm is not None else proportional_nm
        )
        resolved_mod_nm = (
            round(affected_mod_nm, 1) if affected_mod_nm is not None
            else proportional_mod_nm
        )
        resolved_domain_nm = round(
            domain_nm if domain_nm is not None else total_distance_nm, 1,
        )
        return cls(
            model=model,
            status=status,
            detail=detail,
            affected_points=affected,
            total_points=total,
            affected_pct=(
                round(degenerate_pct, 1) if degenerate_pct is not None
                else published_pct(resolved_nm, resolved_domain_nm)
            ),
            affected_nm=resolved_nm,
            total_nm=round(total_distance_nm, 1),
            affected_mod_points=mod,
            affected_mod_pct=(
                round(degenerate_mod_pct, 1) if degenerate_mod_pct is not None
                else published_pct(resolved_mod_nm, resolved_domain_nm)
            ),
            affected_mod_nm=resolved_mod_nm,
            domain_nm=resolved_domain_nm,
            affected_domain=affected_domain,
            cross_check=cross_check,
            mitigations=mitigations if mitigations is not None else [],
            highlights=highlights,
            primary_method_id=primary_method_id,
            airport_clauses=airport_clauses if airport_clauses is not None else [],
        )


def airport_category_consensus(
    categories: list[tuple[str, FlightCategory | None]],
    aggregation: AdvisoryAggregation = AdvisoryAggregation.MAJORITY,
) -> tuple[FlightCategory | None, list[tuple[str, FlightCategory]]]:
    """One flight category for an airport across models, plus who dissents (#823).

    Same rule as the grades: MAJORITY is the most common category, ties to the
    worst (a 1-1-1 split is the worst of the three); WORST is the worst. A model
    with no condition (``None``) is UNAVAILABLE and never counted, in
    particular never as VFR. ``categories`` is ``(model, category)`` in model
    order; the dissent keeps that order. ``(None, [])`` when no model has one.
    """
    valid = [(m, c) for m, c in categories if c is not None]
    if not valid:
        return None, []
    cats = [c for _, c in valid]
    if aggregation == AdvisoryAggregation.WORST:
        consensus = FlightCategory.worst(cats)
    else:
        consensus = FlightCategory.majority(cats)
    return consensus, [(m, c) for m, c in valid if c != consensus]


def _airport_consensus(
    per_model: list[ModelAdvisoryResult],
    aggregation: AdvisoryAggregation,
) -> dict[str, tuple[FlightCategory, list[tuple[str, FlightCategory]]]]:
    """Consensus category and dissent per airport end, from the clauses."""
    out: dict[str, tuple[FlightCategory, list[tuple[str, FlightCategory]]]] = {}
    for end in ("dep", "arr"):
        cats = [
            (m.model, c.category)
            for m in per_model for c in m.airport_clauses if c.end == end
        ]
        consensus, dissent = airport_category_consensus(cats, aggregation)
        if consensus is not None:
            out[end] = (consensus, dissent)
    return out


def _consensus_clause(
    clause: AirportClause,
    rep_model: str,
    consensus: FlightCategory,
    dissent: list[tuple[str, FlightCategory]],
) -> str:
    """Render ``clause`` with the consensus category and the dissent named.

    The suffix belongs to the representative's own reading (its ceiling, its
    approach verdict), so it is printed only when that reading is the
    consensus ("Arr EDQC: IFR (gfs MVFR) — ..."). A dissenting representative
    is named by category alone ("Arr EDQC IFR (gfs LIFR)"): its reason stays in
    its per-model row, and the bracket stays one short entry per model rather
    than carrying a whole verdict.
    """
    # Lazy: the strings catalog lives in the analysis layer, which imports models.
    from weatherbrief.analysis.advisories.strings import adv_t

    rep_dissents = clause.category != consensus
    # A dissenting representative leads the note: the card's sentence is its.
    ordered = sorted(dissent, key=lambda mc: mc[0] != rep_model) if rep_dissents else dissent
    note = ""
    if ordered:
        entries = ", ".join(f"{m} {c.value}" for m, c in ordered)
        note = " " + adv_t("airport.dissent", clause.locale, entries=entries)
    tail = "" if rep_dissents else clause.suffix
    return f"{clause.head}{consensus.value}{note}{tail}"


def _consensus_detail(
    representative: ModelAdvisoryResult,
    consensus: dict[str, tuple[FlightCategory, list[tuple[str, FlightCategory]]]],
) -> str:
    """The representative's detail with each airport clause made the consensus.

    Only clauses the representative printed are rewritten: an advisory that did
    not mention an airport (VFR feasibility on a VFR field) still does not. The
    rest of the sentence (route extents, corridor decks, ...) stays the
    representative's, as before.
    """
    detail = representative.detail
    for clause in representative.airport_clauses:
        text = clause.text
        # Exactly once: an ambiguous match could rewrite the wrong span, so it
        # keeps the representative's category and the
        # ``aggregate_airport_is_the_consensus`` invariant flags it.
        if not text or clause.end not in consensus or detail.count(text) != 1:
            continue
        cat, dissent = consensus[clause.end]
        detail = detail.replace(
            text, _consensus_clause(clause, representative.model, cat, dissent), 1,
        )
    return detail


def _representative(
    per_model: list[ModelAdvisoryResult],
    agg_status: AdvisoryStatus,
) -> ModelAdvisoryResult | None:
    """The per-model result the aggregate view speaks for.

    Among the models that actually hold the aggregate status, the one with the
    **largest flagged population** — not simply the first in registry order.

    Model order is an implementation detail (whatever ``ctx.models`` happens to
    list first), so sourcing the aggregate from the first match published an
    arbitrary model's sentence. That is invisible while the models agree and
    actively misleading when they do not: on a unanimously-GREEN advisory the
    card collapses to a compact pill whose only text is ``aggregate_detail``,
    with no per-model badges to correct it. A route whose GFS run put BKN/OVC
    through cruise over 70nm/582nm (12%) advertised ECMWF's 13nm (2%) instead,
    purely because "ecmwf" sorts ahead of "gfs" — the pilot never sees the
    dissent that the drill-in holds. Speaking for the worst model at the graded
    status keeps the grade identical (every candidate holds ``agg_status``) and
    makes the sentence the conservative one.

    ``affected_pct`` leads because it is the population the published sentence
    quotes; ``affected_mod_pct`` (the higher-threshold sub-population — OVC for
    ``vmc_cruise``, MODERATE+ for ``convective``) only breaks ties, so a model
    with a slightly larger severe core can never outrank one with a far larger
    overall extent. Both are percentages, so a partially-assessed model is
    compared against its own denominator rather than the whole route.

    ``max`` is stable, so models tied on both keys keep registry order — which
    is why an all-zero advisory (airport checks, a unanimous clear) still
    resolves to the same model it always did.
    """
    tied = [m for m in per_model if m.status == agg_status]
    if not tied:
        return per_model[0] if per_model else None
    return max(tied, key=lambda m: (m.affected_pct, m.affected_mod_pct))


def _escalate_on_red(
    agg: AdvisoryStatus, red_count: int, amber_floor: bool = False,
) -> AdvisoryStatus:
    """The ``escalate_on_red`` floor (#411): never lowers ``agg``.

    Two or more valid models RED → RED; exactly one, or an AMBER from a model
    the evaluator marked as floor-worthy (``amber_floor``) → at least AMBER.
    An UNAVAILABLE aggregate has no valid model, so nothing to act on.
    """
    if red_count >= 2:
        return AdvisoryStatus.RED
    if (red_count == 1 or amber_floor) and agg == AdvisoryStatus.GREEN:
        return AdvisoryStatus.AMBER
    return agg


def _escalated_detail(
    detail: str,
    flagged: list[ModelAdvisoryResult],
    per_model: list[ModelAdvisoryResult],
    locale: str | None,
) -> str:
    """The flagged representative's sentence, saying which models hold it.

    "Freezing precipitation 40nm/400nm (10%) (GFS: 1 of 3 models)": the
    grade was raised over a calmer majority, so the card names the minority
    it speaks for instead of reading as a consensus. Models are named by their
    display label (``ukmo`` -> UKV, #1018): this sentence reaches the card
    and the digest prompt as-is.
    """
    # Lazy: the strings catalog lives in the analysis layer, which imports models.
    from weatherbrief.analysis.advisories.strings import adv_t
    from weatherbrief.fetch.variables import model_short_label

    valid = [m for m in per_model if m.status != AdvisoryStatus.UNAVAILABLE]
    return adv_t(
        "aggregate.escalated", locale,
        detail=detail,
        models=", ".join(model_short_label(m.model) for m in flagged),
        n=len(flagged),
        total=len(valid),
    )


def _aggregate_mitigations(
    representative: ModelAdvisoryResult | None,
    agg_status: AdvisoryStatus,
    escalated: bool = False,
) -> list[Mitigation]:
    """Aggregate per-model mitigations (representative-model policy).

    Returns the mitigations of the representative chosen by
    :func:`_representative` — the same model that sources ``aggregate_detail``,
    so the advice and the sentence it qualifies always come from one run. Empty
    when there is no representative, or when the fallback representative does
    not hold the aggregate status (nothing it advises would speak for the
    published grade). Kept as a standalone module-level function so the policy
    can later be swapped for a "conservative, all-or-nothing per kind" merge by
    editing this one place.

    ``escalated`` (#411): the escalation rule chose a representative that may
    sit above the aggregate (a RED model under a floored AMBER). Its advice is
    still the advice for the reason the card is flagged, so it is kept.
    """
    if representative is None:
        return []
    if representative.status != agg_status and not escalated:
        return []
    return list(representative.mitigations)


class RouteAdvisoryResult(BaseModel):
    """Result of one advisory evaluated across all models."""

    advisory_id: str
    aggregate_status: AdvisoryStatus
    aggregate_detail: str = ""
    per_model: list[ModelAdvisoryResult] = Field(default_factory=list)
    parameters_used: dict[str, float] = Field(default_factory=dict)
    # Aggregate mitigations chosen by ``_aggregate_mitigations`` (representative
    # model). Advice only — never alters ``aggregate_status``. Defaults empty so
    # old packs deserialize cleanly.
    aggregate_mitigations: list[Mitigation] = Field(default_factory=list)
    # The model whose per-model result sources the aggregate view (#393): the
    # ``per_model`` entry holding ``aggregate_status`` with the largest flagged
    # extent (see ``_representative``) — the same representative that sets
    # ``aggregate_detail`` / ``aggregate_mitigations``. When ``escalated_from``
    # is set (#411) it is instead the flagged model that raised the grade,
    # which may be RED under an AMBER aggregate.
    # Emitted so the client reads "which model's geometry do we highlight?" from
    # the backend instead of reimplementing the rule (the deleted TS
    # ``representativeModel()`` copy). None only when there are no per-model
    # results, and on old packs (legacy-safe).
    representative_model: str | None = None
    # One flight category per airport end across models (#823), under the same
    # aggregation mode as the grade. Every airport-reading advisory computes it
    # from the same per-model categories, so on one briefing they all agree;
    # ``aggregate_detail`` prints this, not the representative's own category.
    # Empty for advisories that don't read airports, and on old packs.
    airport_consensus: dict[AirportEnd, FlightCategory] = Field(default_factory=dict)
    # Set only when the RED escalation rule (``escalate_on_red``, #411) raised
    # the aggregate above what MAJORITY alone gave: the MAJORITY status it was
    # raised from. The representative is then a RED model (the one that caused
    # the raise), which may not hold the aggregate status, and the aggregate
    # may be an AMBER no model holds; the invariants allow exactly that shape.
    # None on every other result and on old packs.
    escalated_from: AdvisoryStatus | None = None
    # A GREEN card that should show in full, outside "All clear" (#1179 B):
    # at least one model is not GREEN, or the card has something to say (the
    # representative's ``notable``, or the turbulence windy line). Decided here
    # so web, iOS and Android read one answer. False on AMBER, RED and
    # UNAVAILABLE. None on briefings before #1179 and on results built without
    # ``from_per_model``: clients then keep their own older rule.
    stands_out: bool | None = None

    @classmethod
    def from_per_model(
        cls,
        advisory_id: str,
        per_model: list[ModelAdvisoryResult],
        params: dict[str, float],
        aggregation: AdvisoryAggregation = AdvisoryAggregation.MAJORITY,
        escalate_on_red: bool = False,
        locale: str | None = None,
    ) -> RouteAdvisoryResult:
        """Build aggregate result from per-model results.

        Aggregation mode controls how per-model statuses combine:
        - MAJORITY: most common status; ties broken by worst among tied (default)
        - WORST: most severe status wins

        ``escalate_on_red`` (#411, meteorology-decisions §81) adds a floor on
        top of MAJORITY for advisories where one model's RED must not vanish
        (``freezing_precip``): one valid model RED gives at least AMBER, two or
        more give RED. It only ever raises: it never lowers what MAJORITY gives
        (two valid models with one RED is already RED by the tie rule). WORST
        is unaffected (it is already RED on one model).

        A model AMBER with ``floors_aggregate`` set (#411 step 2, §82) floors
        the aggregate at AMBER too: the evaluator marks an AMBER that comes
        from a signal that must not be voted away (ECMWF's own precipitation
        type, the only model that sees freezing drizzle).

        When MAJORITY already gives AMBER (or RED), nothing is escalated: the
        majority's own representative speaks, and a lone RED model is not
        named on the card (it stays in its per-model row). The escalation only
        ever lifts a GREEN, or a non-RED under two or more REDs.

        ``aggregate_detail`` is the representative's sentence, except that any
        airport clause it prints carries the cross-model consensus category (same
        mode), with dissenting models named (#823). When the escalation raised
        the grade, the sentence is the largest RED model's, followed by which
        models say so (``aggregate.escalated``), so the card never reads as if
        every model agreed.
        """
        statuses = [m.status for m in per_model]
        escalated_from: AdvisoryStatus | None = None
        flagged: list[ModelAdvisoryResult] = []
        if aggregation == AdvisoryAggregation.MAJORITY:
            agg = AdvisoryStatus.majority(statuses)
            if escalate_on_red:
                red_models = [m for m in per_model if m.status == AdvisoryStatus.RED]
                floor_ambers = [
                    m for m in per_model
                    if m.status == AdvisoryStatus.AMBER and m.floors_aggregate
                ]
                raised = _escalate_on_red(agg, len(red_models), bool(floor_ambers))
                if raised != agg:
                    escalated_from, agg = agg, raised
                    # The models that caused the raise: every RED, plus the
                    # floor-worthy AMBERs when the raise stops at AMBER.
                    flagged = red_models + (
                        floor_ambers if agg == AdvisoryStatus.AMBER else []
                    )
        else:
            agg = AdvisoryStatus.worst(statuses)
        if escalated_from is not None:
            # The models that caused the raise speak for it: the largest of
            # the worst status among them.
            top = AdvisoryStatus.worst([m.status for m in flagged])
            representative = _representative(
                [m for m in flagged if m.status == top], top,
            )
        else:
            representative = _representative(per_model, agg)
        consensus = _airport_consensus(per_model, aggregation)
        detail = _consensus_detail(representative, consensus) if representative else ""
        windy_line = False
        if representative is not None and representative.low_wind is not None:
            # The windy line speaks for the models together (#1179): the
            # representative's own sentence, with the cross-model readings.
            from weatherbrief.analysis.advisories._low_wind import (
                consensus_ends,
                render,
            )
            clauses = [(m.model, m.low_wind) for m in per_model if m.low_wind is not None]
            detail, windy_line = render(
                representative.low_wind, consensus_ends(clauses, aggregation),
            )
        stands_out = agg == AdvisoryStatus.GREEN and (
            any(m.status != AdvisoryStatus.GREEN for m in per_model)
            or (representative is not None and representative.notable)
            or windy_line
        )
        if escalated_from is not None and detail:
            detail = _escalated_detail(detail, flagged, per_model, locale)
        return cls(
            advisory_id=advisory_id,
            aggregate_status=agg,
            aggregate_detail=detail,
            escalated_from=escalated_from,
            airport_consensus={end: cat for end, (cat, _) in consensus.items()},
            per_model=per_model,
            parameters_used=params,
            aggregate_mitigations=_aggregate_mitigations(
                representative, agg, escalated=escalated_from is not None,
            ),
            representative_model=representative.model if representative else None,
            stands_out=stands_out,
        )


class AircraftEquipage(BaseModel):
    """What the flight's aircraft can do, as the advisory engine sees it (#827).

    Resolved from the flight's aircraft (its own, else the owner's default —
    ``storage.aircraft.resolve_flight_aircraft``), the same path the cruise
    speed takes. ``known=False`` is "no real aircraft": none resolved, or the
    synthesised placeholder. An unknown aircraft is graded as **non-FIKI** — the
    conservative column — and the icing card says so.

    The aircraft wins over profile settings (#777: aircraft = what the machine
    can do; profile = how the pilot likes to fly it).
    """

    known: bool = False
    fiki: bool = False
    # Service ceiling (ft MSL) from the aircraft form. None when not entered;
    # the icing card then caps a FIKI climb-out escape at the flight ceiling.
    ceiling_ft: int | None = None
    # The flight's profile still says FIKI (the IFR FIKI template, or the
    # retired FIKI Icing card switched on) while the aircraft is not marked
    # FIKI. Never changes the grade: it only lets the card say why (#850).
    profile_fiki: bool = False
    # Climb / descent performance the flight path is flown with (#1005):
    # the aircraft's overrides over its class preset. None on packs built
    # before #1005 and when no aircraft resolved (the pipeline then uses the
    # unknown-aircraft default).
    performance: AircraftPerformance | None = None

    @property
    def graded_fiki(self) -> bool:
        """The column the icing card grades with: FIKI only when known to be."""
        return self.known and self.fiki


class RouteAdvisoriesManifest(BaseModel):
    """Top-level container for all route advisory results."""

    advisories: list[RouteAdvisoryResult] = Field(default_factory=list)
    catalog: list[AdvisoryCatalogEntry] = Field(default_factory=list)
    route_name: str = ""
    cruise_altitude_ft: int = 0
    flight_ceiling_ft: int = 0
    total_distance_nm: float = 0.0
    models: list[str] = Field(default_factory=list)
    aggregation: str = "worst"
    airport_conditions: AirportConditions | None = None
    # The equipage the advisories were graded for (#827). None on packs built
    # before #827 and on paths that never resolved an aircraft.
    aircraft: AircraftEquipage | None = None
    # Requested models whose fetch failed after retries, model → short reason
    # (#835). ``models`` lists only what arrived; this says what didn't, so the
    # digest and MCP never imply agreement across a missing model. {} on old
    # packs.
    models_failed: dict[str, str] = Field(default_factory=dict)
    # The flight path the cards read (#1005): top of climb, top of descent,
    # and whether it was graded (``live``) or only shadowed. None on old packs
    # and with WB_FLIGHT_PATH=off.
    flight_path: FlightPathSummary | None = None
    # The engine methods the advisories graded on, defaults applied
    # (``icing_method`` / ``cloud_source`` / ``convective_method``), so the
    # digest prompt resolves its soundings the same way and describes the
    # icing the card graded (#1013). None on packs built before #1013.
    engine_methods: dict[str, str] | None = None
    # The profile graded en-route cloud and icing on the 30 km corridor (#1138).
    # False on every briefing before it, and for profiles that never turned it on.
    corridor_grading: bool = False
    # With corridor grading: per model, how many points had their cloud and
    # their icing graded on the corridor ({"cloud": n, "icing": n}). The time
    # scan compares a candidate time with the planned one, so no time looks
    # better only because it was graded on the route (#1138). Empty otherwise.
    corridor_points: dict[str, dict[str, int]] = Field(default_factory=dict)


class AltitudeAdvisoryRow(BaseModel):
    """One row in the altitude table — advisory statuses at a single altitude."""

    altitude_ft: int
    statuses: dict[str, AdvisoryStatus]  # advisory_id → aggregate status
    red_count: int = 0
    amber_count: int = 0
    green_count: int = 0


class AltitudeTableResult(BaseModel):
    """Result of sweeping altitude-dependent advisories across an altitude range."""

    rows: list[AltitudeAdvisoryRow]  # sorted by altitude descending
    advisory_ids: list[str]  # column order
    advisory_names: dict[str, str]  # advisory_id → display name
    cruise_altitude_ft: int
    flight_ceiling_ft: int
    step_ft: int
    best_below_cruise: int | None = None  # altitude_ft with best score below cruise
    best_above_cruise: int | None = None  # altitude_ft with best score at/above cruise
    # Lowest altitude the sweep may recommend: route terrain max (known samples)
    # + the 1,000 ft terrain clearance (#807). Rows below it are not swept
    # (except the planned cruise row) and never chosen as best_*. None when no
    # elevation profile was available (legacy, unfloored).
    terrain_floor_ft: int | None = None


class AltitudeAdvisoryChange(BaseModel):
    """One advisory's status change between two altitudes."""

    advisory_id: str
    name: str
    from_status: AdvisoryStatus
    to_status: AdvisoryStatus


class AltitudeAdvisoryDelta(BaseModel):
    """Per-advisory diff between a baseline altitude row and a candidate row.

    ``improved`` = severity decreased (e.g. RED→AMBER); ``worsened`` =
    severity increased. UNAVAILABLE statuses are ignored on either side.
    """

    improved: list[AltitudeAdvisoryChange] = Field(default_factory=list)
    worsened: list[AltitudeAdvisoryChange] = Field(default_factory=list)
    unchanged: list[str] = Field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        """True when nothing improved or worsened (note may be omitted)."""
        return not self.improved and not self.worsened
