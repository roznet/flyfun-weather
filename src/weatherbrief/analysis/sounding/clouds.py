"""Enhanced cloud layer detection from dewpoint depression profiles.

Uses DerivedLevel data (dewpoint depression, temperature) to identify cloud
layers with coverage classification. Replaces the simple RH-threshold approach
in analysis/clouds.py.
"""

from __future__ import annotations

import logging
import math
from typing import cast

from weatherbrief.analysis.sounding.thin_layers import widen_thin_layer
from weatherbrief.models import (
    CloudCoverage,
    DerivedLevel,
    EnhancedCloudLayer,
    NWPCloudDiagnostics,
    PressureLevelData,
    ThermodynamicIndices,
)

logger = logging.getLogger(__name__)

_M_TO_FT = 3.28084

# Cloud-band boundaries. Every low/mid/high pick in the sounding package goes
# through ``cloud_band_index`` below so the boundaries cannot drift — they were
# separate literals until the condensate envelope needed the same split (PR
# #508 review), and ``icing_common`` inlined its own copy until #844.
#
# Two definitions are in use, and a band cover must be read with the one it
# was computed under (decisions §54):
#   - ICAO altitude slabs, 6,500 / 20,000 ft — close to ECMWF ``lcc/mcc/hcc``
#     (σ 0.8 / 0.45) and ICON ``clcl/clcm/clch`` (800 / 400 hPa), and to the
#     Open-Meteo bulk fields of the models that reach the bulk fallback (UKMO,
#     Météo-France, ECMWF outside GRIB coverage);
#   - NCEP pressure bands, LCDC surface–642 hPa, MCDC 642–350 hPa, HCDC 350
#     hPa–top (rapidrefresh.noaa.gov/RAP_var_diagnosis.html) — GFS and HRRR,
#     marked ``band_definition == "ncep"`` at decode. 642 hPa sits near
#     12,000 ft, so an ~8,000 ft deck is LOW cloud here (PR #508 round 5, #834).
_CLOUD_LOW_CEILING_FT = 6500
_CLOUD_MID_CEILING_FT = 20000
_NCEP_LOW_BAND_FLOOR_HPA = 642.0
_NCEP_MID_BAND_FLOOR_HPA = 350.0
BAND_DEFINITION_NCEP = "ncep"


def cloud_band_index(
    altitude_ft: float,
    *,
    pressure_hpa: float | None = None,
    band_definition: str | None = None,
) -> int:
    """Band an altitude falls in: 0 = low, 1 = mid, 2 = high.

    NCEP-defined covers (``band_definition == "ncep"``) are banded by
    *pressure_hpa*; everything else — and an NCEP pick with no pressure to
    hand — by the ICAO altitude slabs.
    """
    if band_definition == BAND_DEFINITION_NCEP and pressure_hpa is not None:
        if pressure_hpa > _NCEP_LOW_BAND_FLOOR_HPA:
            return 0
        if pressure_hpa > _NCEP_MID_BAND_FLOOR_HPA:
            return 1
        return 2
    if altitude_ft < _CLOUD_LOW_CEILING_FT:
        return 0
    if altitude_ft < _CLOUD_MID_CEILING_FT:
        return 1
    return 2


def cloud_cover_band_pct(
    altitude_ft: float,
    low_pct: float | None,
    mid_pct: float | None,
    high_pct: float | None,
) -> float | None:
    """Bulk cloud cover (%) for the ICAO band *containing* ``altitude_ft``.

    The one place the three-way low/mid/high pick lives. It was written out
    longhand in three modules (this one's band splitter, ``sounding/advisories
    .py``'s ``_nwp_cloud_cover_at`` tail, and the #568 convective-character deck
    test), which is how the boundaries drift: importing the constants but
    re-implementing the ladder around them only moves the duplication one level
    down.

    ``None`` in means ``None`` out for that band — "the model publishes no bulk
    cover here", which callers must read as *unknown*, never as *clear*.
    """
    return (low_pct, mid_pct, high_pct)[cloud_band_index(altitude_ft)]


def pressure_near_altitude(
    levels: list[DerivedLevel], altitude_ft: float,
) -> float | None:
    """Pressure (hPa) of the level nearest *altitude_ft*, for a band pick.

    Only an NCEP band pick needs it; nearest-level is enough there (levels are
    ≤ 50 hPa apart against band edges at 642 / 350 hPa). ``None`` when no
    level has an altitude.
    """
    placed = [lv for lv in levels if lv.altitude_ft is not None]
    if not placed:
        return None
    return min(placed, key=lambda lv: abs(lv.altitude_ft - altitude_ft)).pressure_hpa


def nwp_band_cover_pct(
    altitude_ft: float,
    low_pct: float | None,
    mid_pct: float | None,
    high_pct: float | None,
    nwp_cloud_diagnostics: NWPCloudDiagnostics | None = None,
    *,
    pressure_hpa: float | None = None,
) -> float | None:
    """The model's band cover (%) at an altitude — its own GRIB band first.

    When the GRIB diagnostics carry any band cover (ECMWF ``lcc/mcc/hcc``,
    ICON ``clcl/clcm/clch``, GFS/HRRR ``LCDC/MCDC/HCDC``), the answer comes
    from them alone, banded by the diagnostics' own ``band_definition``; a band
    they leave empty is ``None`` (unknown), never filled from the Open-Meteo
    bulk triple, which is measured over a different slab — the condensate
    builder's rule (PR #508 round 6). Only when the diagnostics have no band
    cover at all does the bulk triple answer, on the ICAO slabs (#844).
    """
    if nwp_cloud_diagnostics is not None:
        diag = (
            nwp_cloud_diagnostics.low.cover_pct,
            nwp_cloud_diagnostics.mid.cover_pct,
            nwp_cloud_diagnostics.high.cover_pct,
        )
        if any(c is not None for c in diag):
            return diag[cloud_band_index(
                altitude_ft,
                pressure_hpa=pressure_hpa,
                band_definition=nwp_cloud_diagnostics.band_definition,
            )]
    return cloud_cover_band_pct(altitude_ft, low_pct, mid_pct, high_pct)

# Dewpoint depression threshold for "in cloud" (degrees C)
IN_CLOUD_DD_THRESHOLD = 3.0

# Coverage mapping from mean dewpoint depression within cloud
_COVERAGE_THRESHOLDS = [
    (1.0, CloudCoverage.OVC),
    (2.0, CloudCoverage.BKN),
    (IN_CLOUD_DD_THRESHOLD, CloudCoverage.SCT),
]


def _classify_coverage(mean_dd: float) -> CloudCoverage:
    """Map mean dewpoint depression to cloud coverage category."""
    for threshold, coverage in _COVERAGE_THRESHOLDS:
        if mean_dd < threshold:
            return coverage
    return CloudCoverage.SCT


# Upper DD bound for each METAR coverage category, derived from
# _COVERAGE_THRESHOLDS so the breakpoints stay in one place. Used to find
# the boundary DD when interpolating altitude between two adjacent levels
# of different categories — the boundary is the upper bound of whichever
# endpoint sits in the denser (lower-DD) category.
_DD_CATEGORY_UPPER_BOUNDS: dict[CloudCoverage, float] = {
    coverage: threshold for threshold, coverage in _COVERAGE_THRESHOLDS
}


def _dd_category(
    dd: float | None,
    in_cloud_threshold: float = IN_CLOUD_DD_THRESHOLD,
) -> CloudCoverage | None:
    """Map dewpoint depression to METAR coverage category. Returns None for
    DD ≥ ``in_cloud_threshold`` (clear)."""
    if dd is None or dd >= in_cloud_threshold:
        return None
    return _classify_coverage(dd)


def _pressure_at_altitude(points: list[tuple[float, float]], altitude_ft: float) -> float:
    """Pressure (hPa) at an altitude, linear in log-pressure along the column.

    ``points`` are the column's ``(altitude_ft, pressure_hpa)``; beyond the
    end levels the end segment is extended.
    """
    pts = sorted(points)
    if len(pts) < 2:
        return pts[0][1]
    k = 1
    while k < len(pts) - 1 and pts[k][0] < altitude_ft:
        k += 1
    (a_ft, a_p), (b_ft, b_p) = pts[k - 1], pts[k]
    if b_ft == a_ft:
        return a_p
    frac = (altitude_ft - a_ft) / (b_ft - a_ft)
    return math.exp(math.log(a_p) + frac * (math.log(b_p) - math.log(a_p)))


def _flat_deck_extent(
    altitude_ft: float,
    points: list[tuple[float, float]],
) -> tuple[tuple[float, float], tuple[float, float]]:
    """Edges of an NWP-3D deck that collapsed onto its one level.

    A deck collapses (``base == top``) only when it is a single-level PEAK
    whose cover sits exactly on its own category's lower bound: the crossing
    then lands on the level on both sides. ECMWF ``cc`` comes in 1/128 steps,
    so 12.5 / 25 / 50 / 87.5 % are hit often. It is a real deck, so it gets
    the product's thin-layer convention (``thin_layers.widen_thin_layer``)
    instead of being dropped (meteorology-decisions §86). Toward a denser
    neighbour the crossing is always strictly inside the segment, so a level
    between two denser decks cannot collapse.
    """
    base_ft, top_ft = widen_thin_layer(altitude_ft, altitude_ft)
    return ((base_ft, _pressure_at_altitude(points, base_ft)),
            (top_ft, _pressure_at_altitude(points, top_ft)))


def _dd_crossing_edge(
    a: DerivedLevel,
    b: DerivedLevel,
    a_cat: CloudCoverage,
    b_cat: CloudCoverage | None,
) -> tuple[float, float] | None:
    """``(altitude_ft, pressure_hpa)`` where ``dewpoint_depression_c``
    linearly crosses the boundary DD separating a's and b's coverage
    categories.

    Mirrors ``_crossing_edge`` for the NWP-3D path but on DD: ``a`` is
    always a level inside a deck (so ``a_cat`` non-None and
    ``a_dd < dd_threshold``); ``b`` is the adjacent neighbor — possibly
    clear (``b_cat=None`` and ``b_dd >= dd_threshold``). The denser
    endpoint is the one with the lower DD.

    Both altitude and pressure are interpolated at the same fraction of
    the [a, b] segment, so the returned edge represents one consistent
    point in the sounding — needed by Skew-T (pressure axis) and the
    cross-section (altitude axis) views to render the same deck.

    Returns ``None`` if either endpoint lacks data, the two levels share
    the same DD (no crossing possible), the boundary DD lies outside
    [a_dd, b_dd] (would require extrapolation), or — defensively — the
    deck-membership invariant is violated (should be unreachable).
    """
    a_dd = a.dewpoint_depression_c
    b_dd = b.dewpoint_depression_c
    if (a_dd is None or b_dd is None
            or a.altitude_ft is None
            or b.altitude_ft is None
            or a_dd == b_dd):
        return None

    # Denser endpoint = lower DD. ``a`` is always in a real category, so
    # when ``a_dd <= b_dd`` the denser cat is ``a_cat``. When ``a_dd > b_dd``,
    # ``b`` is denser — and since ``a`` already has DD < dd_threshold,
    # ``b`` has even smaller DD and therefore also a non-None category.
    denser_cat = a_cat if a_dd <= b_dd else b_cat
    if denser_cat is None:
        # Defensive — invariant above says this is unreachable, but `assert`
        # would crash the whole sounding analysis on a single bad deck and
        # is also stripped under `python -O`. Treat as "no usable crossing".
        return None
    target = _DD_CATEGORY_UPPER_BOUNDS[denser_cat]

    frac = (target - a_dd) / (b_dd - a_dd)
    if not 0.0 <= frac <= 1.0:
        return None
    altitude_ft = a.altitude_ft + frac * (b.altitude_ft - a.altitude_ft)
    pressure_hpa = a.pressure_hpa + frac * (b.pressure_hpa - a.pressure_hpa)
    return (altitude_ft, pressure_hpa)


def _dd_midpoint_edge(
    inner: DerivedLevel,
    outer: DerivedLevel | None,
) -> tuple[float, float] | None:
    """Edge ``(altitude_ft, pressure_hpa)`` when threshold-crossing isn't usable.

    Two behaviours, both intentional:
      - ``outer`` present → midpoint between the deck-edge level and its
        neighbor (altitude AND pressure both averaged at frac=0.5).
      - ``outer is None`` (column floor / TOA) → the deck-edge level's
        own altitude/pressure, since there's no neighbor to interpolate.
    """
    if inner.altitude_ft is None:
        return None
    if outer is None or outer.altitude_ft is None:
        return (inner.altitude_ft, float(inner.pressure_hpa))
    altitude_ft = (inner.altitude_ft + outer.altitude_ft) / 2.0
    pressure_hpa = (inner.pressure_hpa + outer.pressure_hpa) / 2.0
    return (altitude_ft, pressure_hpa)


def _dd_layer_edge_below(
    levels: list[DerivedLevel],
    cats: list[CloudCoverage | None],
    i: int,
    cat: CloudCoverage,
) -> tuple[float, float] | None:
    """``(altitude_ft, pressure_hpa)`` of the lower edge of the run starting
    at index i."""
    if i > 0:
        edge = _dd_crossing_edge(levels[i], levels[i - 1], cat, cats[i - 1])
        if edge is not None:
            return edge
    return _dd_midpoint_edge(levels[i], levels[i - 1] if i > 0 else None)


def _dd_layer_edge_above(
    levels: list[DerivedLevel],
    cats: list[CloudCoverage | None],
    j: int,
    cat: CloudCoverage,
) -> tuple[float, float] | None:
    """``(altitude_ft, pressure_hpa)`` of the upper edge of the run ending
    at index j."""
    n = len(levels)
    if j + 1 < n:
        edge = _dd_crossing_edge(levels[j], levels[j + 1], cat, cats[j + 1])
        if edge is not None:
            return edge
    return _dd_midpoint_edge(levels[j], levels[j + 1] if j + 1 < n else None)


def detect_cloud_layers(
    levels: list[DerivedLevel],
    lcl_altitude_ft: float | None = None,
    dd_threshold: float = IN_CLOUD_DD_THRESHOLD,
) -> list[EnhancedCloudLayer]:
    """Detect cloud layers from derived-level dewpoint depression.

    Walks levels surface→TOA and groups consecutive levels by their METAR
    coverage category derived from DD (SCT/BKN/OVC). A category change
    starts a new layer; levels with DD ≥ ``dd_threshold`` (≥ 3.0 K by
    default) split layers (clear-air gaps).

    Each layer's base/top altitudes come from linear threshold-crossing on
    ``dewpoint_depression_c`` against the boundary DD separating the layer
    from its (different-category) neighbor — a moisture-defined edge
    instead of pinning to a level altitude. Half-pressure attribution
    falls back at the column ends.

    Mirrors ``build_nwp_cloud_layers_from_fraction`` for the NWP-3D path,
    just on the DD field with three categories instead of four (DD has no
    FEW analog; lightest in-cloud class is SCT).

    Args:
        levels: Derived levels sorted by descending pressure (surface first).
        lcl_altitude_ft: Accepted for API stability with the previous
            implementation (currently unused).
        dd_threshold: DD threshold for "in cloud". Defaults to 3.0 K.

    Returns:
        List of EnhancedCloudLayer, ordered from lowest to highest.
    """
    del lcl_altitude_ft  # unused — kept for backward compat
    if not levels:
        return []

    # Surface → TOA: descending pressure. Defensive sort (input is already
    # ordered, but mirrors the NWP-3D path).
    sorted_levels = sorted(levels, key=lambda lv: lv.pressure_hpa, reverse=True)
    cats: list[CloudCoverage | None] = []
    for lv in sorted_levels:
        if lv.dewpoint_depression_c is None or lv.altitude_ft is None:
            cats.append(None)
        else:
            cats.append(_dd_category(lv.dewpoint_depression_c, dd_threshold))

    cloud_layers: list[EnhancedCloudLayer] = []
    n = len(sorted_levels)
    i = 0
    while i < n:
        cat = cats[i]
        if cat is None:
            i += 1
            continue
        # Run [i..j] of identical category.
        j = i
        while j + 1 < n and cats[j + 1] == cat:
            j += 1

        base_edge = _dd_layer_edge_below(sorted_levels, cats, i, cat)
        top_edge = _dd_layer_edge_above(sorted_levels, cats, j, cat)
        if base_edge is None or top_edge is None or top_edge[0] <= base_edge[0]:
            # Unlike the NWP-3D path, a DD deck never collapses as a peak: a
            # level is in its category only while DD is strictly below the
            # category bound, so the crossing toward a drier neighbour lies
            # strictly away from the level. It collapses only between two WETTER
            # decks whose bounds it sits on, and those decks already meet at
            # this level, so dropping it loses nothing (meteorology-decisions §86).
            logger.debug(
                "Dropping DD cloud deck at run [%d..%d] (cat=%s): "
                "base_edge=%s top_edge=%s — degenerate layer geometry",
                i, j, cat, base_edge, top_edge,
            )
            i = j + 1
            continue

        base_ft, base_pressure_hpa = base_edge
        top_ft, top_pressure_hpa = top_edge

        run = sorted_levels[i:j + 1]
        # Every level in the run has DD + altitude (cats[k] non-None requires
        # both). ``cast`` makes the runtime invariant visible to the type
        # checker.
        dd_vals = cast("list[float]", [lv.dewpoint_depression_c for lv in run])
        t_vals = [lv.temperature_c for lv in run if lv.temperature_c is not None]
        mean_dd = sum(dd_vals) / len(dd_vals)
        mean_t = round(sum(t_vals) / len(t_vals), 1) if t_vals else None

        cloud_layers.append(EnhancedCloudLayer(
            base_ft=round(base_ft),
            top_ft=round(top_ft),
            base_pressure_hpa=round(base_pressure_hpa),
            top_pressure_hpa=round(top_pressure_hpa),
            thickness_ft=round(top_ft - base_ft),
            mean_temperature_c=mean_t,
            coverage=cat,
            mean_dewpoint_depression_c=round(mean_dd, 1),
        ))
        i = j + 1

    return cloud_layers


# Coverage mapping from NWP cloud cover percentage. DELIBERATELY one okta more
# severe than the METAR convention at each boundary (METAR: FEW 1-2/8, SCT 3-4/8,
# BKN 5-7/8, OVC 8/8): each category starts at the *upper* okta of the category
# below. For BKN this is the ceiling-relevant choice — a 50 % (4/8) model deck
# becomes a ceiling, where METAR would call it SCT until 62.5 % (5/8). Kept on
# purpose (review 2026-08 §3.8, #807): a grid-box fraction is an area average
# that smears a broken deck across clear gaps, so it under-reads what a pilot
# under the deck sees, and the IFR-leaning bias is the conservative side for a
# ceiling. It is a calibration choice, not a METAR-equivalence claim.
_NWP_COVERAGE_THRESHOLDS = [
    (87.5, CloudCoverage.OVC),  # >= 7/8 (METAR OVC is 8/8)
    (50.0, CloudCoverage.BKN),  # >= 4/8 (METAR BKN starts at 5/8) — deliberate, see above
    (25.0, CloudCoverage.SCT),  # >= 2/8 (METAR SCT starts at 3/8)
    (12.5, CloudCoverage.FEW),  # >= 1/8
]


def _nwp_pct_to_coverage(pct: float) -> CloudCoverage | None:
    """Map NWP cloud cover percentage to METAR coverage category.

    Returns None for sub-FEW coverage (<12.5%) — essentially clear sky.
    """
    for threshold, coverage in _NWP_COVERAGE_THRESHOLDS:
        if pct >= threshold:
            return coverage
    return None


# Lower CAF % bound for each METAR coverage category, derived from
# _NWP_COVERAGE_THRESHOLDS so the breakpoints stay in one place. Used to
# find the boundary CAF when interpolating altitude between two adjacent
# levels of different categories — the boundary is the lower bound of
# whichever endpoint sits in the higher category.
_NWP_CATEGORY_LOWER_BOUNDS: dict[CloudCoverage, float] = {
    coverage: threshold for threshold, coverage in _NWP_COVERAGE_THRESHOLDS
}


def _crossing_edge(
    a: PressureLevelData,
    b: PressureLevelData,
    a_cat: CloudCoverage,
    b_cat: CloudCoverage | None,
) -> tuple[float, float] | None:
    """``(altitude_ft, pressure_hpa)`` where ``cloud_area_fraction_pct``
    linearly crosses the boundary CAF separating a's and b's coverage
    categories.

    ``a`` is always a level inside a deck (so ``a_cat`` is non-None and
    ``a_caf >= 12.5 %``); ``b`` is the adjacent neighbor — possibly clear
    (``b_cat=None`` and ``b_caf < 12.5 %``). Used to anchor a deck's
    base/top to the model's own cloud field instead of pinning to a level
    altitude.

    Both altitude and pressure are interpolated at the same fraction of
    the [a, b] segment, so the returned edge represents one consistent
    point in the sounding — needed by Skew-T (pressure axis) and the
    cross-section (altitude axis) views to render the same deck.

    Returns ``None`` if either endpoint lacks data, the two levels share
    the same CAF (no crossing possible), the boundary CAF lies outside
    [a_caf, b_caf] (would require extrapolation), or — defensively — the
    deck-membership invariant is violated (should be unreachable).
    """
    a_caf = a.cloud_area_fraction_pct
    b_caf = b.cloud_area_fraction_pct
    if (a_caf is None or b_caf is None
            or a.geopotential_height_m is None
            or b.geopotential_height_m is None
            or a_caf == b_caf):
        return None

    # ``a`` is always in a real category (caller guarantees ``a_cat`` non-None
    # via the deck-membership check), so when ``a_caf >= b_caf`` the higher
    # category is ``a_cat``. When ``a_caf < b_caf``, ``b`` is in a denser
    # category — and since ``a`` is at least FEW (caf ≥ 12.5 %), ``b`` must
    # also be ≥ 12.5 % and therefore have a non-None category too.
    higher_cat = a_cat if a_caf >= b_caf else b_cat
    if higher_cat is None:
        # Defensive — invariant above says this is unreachable, but `assert`
        # would crash the whole sounding analysis on a single bad deck and
        # is also stripped under `python -O`. Treat as "no usable crossing".
        return None
    target = _NWP_CATEGORY_LOWER_BOUNDS[higher_cat]

    frac = (target - a_caf) / (b_caf - a_caf)
    if not 0.0 <= frac <= 1.0:
        return None
    a_ft = a.geopotential_height_m * _M_TO_FT
    b_ft = b.geopotential_height_m * _M_TO_FT
    altitude_ft = a_ft + frac * (b_ft - a_ft)
    pressure_hpa = a.pressure_hpa + frac * (b.pressure_hpa - a.pressure_hpa)
    return (altitude_ft, pressure_hpa)


def _midpoint_edge(
    inner: PressureLevelData,
    outer: PressureLevelData | None,
) -> tuple[float, float] | None:
    """Edge ``(altitude_ft, pressure_hpa)`` when threshold-crossing isn't usable.

    Two behaviours, both intentional:
      - ``outer`` present → midpoint between the deck-edge level and its
        neighbor (altitude AND pressure both averaged at frac=0.5).
      - ``outer is None`` (column floor / TOA) → the deck-edge level's
        own altitude/pressure, since there's no neighbor to interpolate.
    """
    if inner.geopotential_height_m is None:
        return None
    inner_ft = inner.geopotential_height_m * _M_TO_FT
    if outer is None or outer.geopotential_height_m is None:
        return (inner_ft, float(inner.pressure_hpa))
    altitude_ft = (inner_ft + outer.geopotential_height_m * _M_TO_FT) / 2.0
    pressure_hpa = (inner.pressure_hpa + outer.pressure_hpa) / 2.0
    return (altitude_ft, pressure_hpa)


def _layer_edge_below(
    levels: list[PressureLevelData],
    cats: list[CloudCoverage | None],
    i: int,
    cat: CloudCoverage,
) -> tuple[float, float] | None:
    """``(altitude_ft, pressure_hpa)`` of the lower edge of the run starting
    at index i."""
    if i > 0:
        edge = _crossing_edge(levels[i], levels[i - 1], cat, cats[i - 1])
        if edge is not None:
            return edge
    return _midpoint_edge(levels[i], levels[i - 1] if i > 0 else None)


def _layer_edge_above(
    levels: list[PressureLevelData],
    cats: list[CloudCoverage | None],
    j: int,
    cat: CloudCoverage,
) -> tuple[float, float] | None:
    """``(altitude_ft, pressure_hpa)`` of the upper edge of the run ending
    at index j."""
    n = len(levels)
    if j + 1 < n:
        edge = _crossing_edge(levels[j], levels[j + 1], cat, cats[j + 1])
        if edge is not None:
            return edge
    return _midpoint_edge(levels[j], levels[j + 1] if j + 1 < n else None)


def build_nwp_cloud_layers_from_fraction(
    pressure_levels: list[PressureLevelData],
) -> list[EnhancedCloudLayer] | None:
    """Build cloud layers from per-level model cloud fraction.

    ECMWF IFS delivers ``cc`` and ICON delivers ``clc`` as a full 3D cloud
    fraction (0–100%) at every pressure level. This is strictly richer than
    bulk band percentages: we can extract actual deck base/top from the
    model's own cloud scheme instead of inferring them from RH.

    Algorithm: walk levels surface→TOA and group consecutive levels by
    their METAR coverage category (FEW/SCT/BKN/OVC). A category change
    starts a new layer; sub-FEW (<12.5 %) levels and levels missing CAF or
    geopotential height split layers (clear-air gaps).

    Each layer's base/top altitudes come from linear threshold-crossing on
    ``cloud_area_fraction_pct`` against the boundary CAF separating the
    layer from its (different-category) neighbor — a model-derived edge
    instead of pinning to a level altitude. Half-pressure attribution
    falls back at the column ends.

    Returns ``None`` when no level carries ``cloud_area_fraction_pct``
    (caller falls back to bulk-%/synthesized path for GFS, Open-Meteo).
    Returns an empty list when CAF is present but every level is sub-FEW
    (genuinely clear column per the model).
    """
    if not pressure_levels:
        return None
    if not any(lv.cloud_area_fraction_pct is not None for lv in pressure_levels):
        return None

    # Surface → TOA: descending pressure.
    levels = sorted(pressure_levels, key=lambda lv: lv.pressure_hpa, reverse=True)
    cats: list[CloudCoverage | None] = []
    for lv in levels:
        if lv.cloud_area_fraction_pct is None or lv.geopotential_height_m is None:
            cats.append(None)
        else:
            cats.append(_nwp_pct_to_coverage(lv.cloud_area_fraction_pct))

    layers: list[EnhancedCloudLayer] = []
    n = len(levels)
    i = 0
    while i < n:
        cat = cats[i]
        if cat is None:
            i += 1
            continue
        # Run [i..j] of identical category.
        j = i
        while j + 1 < n and cats[j + 1] == cat:
            j += 1

        base_edge = _layer_edge_below(levels, cats, i, cat)
        top_edge = _layer_edge_above(levels, cats, j, cat)
        if base_edge is not None and top_edge is not None and top_edge[0] == base_edge[0]:
            base_edge, top_edge = _flat_deck_extent(
                base_edge[0],
                [(lv.geopotential_height_m * _M_TO_FT, lv.pressure_hpa)
                 for lv in levels if lv.geopotential_height_m is not None],
            )
        if base_edge is None or top_edge is None or top_edge[0] <= base_edge[0]:
            # Should not happen with well-formed sounding data: a category run
            # always has at least one level with valid CAF + geopotential, and
            # well-ordered geopotential should give top > base (a flat deck,
            # top == base, is handled above by ``_flat_deck_extent``). Logged so a
            # pathological GRIB (e.g. inverted geopotential) doesn't silently
            # disappear from the cross-section.
            logger.warning(
                "Dropping NWP-3D cloud deck at run [%d..%d] (cat=%s): "
                "base_edge=%s top_edge=%s — degenerate layer geometry",
                i, j, cat, base_edge, top_edge,
            )
            i = j + 1
            continue

        base_ft, base_pressure_hpa = base_edge
        top_ft, top_pressure_hpa = top_edge

        run = levels[i:j + 1]
        # Every level in the run is guaranteed to carry CAF + geopotential
        # (cats[k] is non-None only when both are present), so caf_vals and
        # base/top altitudes are always populated here. ``cast`` makes the
        # runtime invariant visible to the type checker.
        caf_vals = cast("list[float]", [lv.cloud_area_fraction_pct for lv in run])
        t_vals = [lv.temperature_c for lv in run if lv.temperature_c is not None]
        mean_caf = sum(caf_vals) / len(caf_vals)
        mean_t = round(sum(t_vals) / len(t_vals), 1) if t_vals else None

        layers.append(EnhancedCloudLayer(
            base_ft=round(base_ft),
            top_ft=round(top_ft),
            base_pressure_hpa=round(base_pressure_hpa),
            top_pressure_hpa=round(top_pressure_hpa),
            thickness_ft=round(top_ft - base_ft),
            mean_temperature_c=mean_t,
            coverage=cat,
            mean_dewpoint_depression_c=None,
            mean_cloud_cover_pct=round(mean_caf, 1),
            source="nwp_3d",
        ))
        i = j + 1

    return layers


def extend_fraction_layers_above_top(
    layers: list[EnhancedCloudLayer],
    pressure_levels: list[PressureLevelData],
    dd_cloud_layers: list[EnhancedCloudLayer],
) -> list[EnhancedCloudLayer]:
    """Add the RH (DD) layers above the highest level with a cloud fraction.

    For a model whose per-level fraction covers only the lower column (UKV:
    height levels to 6000 m AGL, §72), the levels above it carry no fraction
    and ``build_nwp_cloud_layers_from_fraction`` treats them as clear-air
    gaps. The column above the highest level with a fraction has no model
    cloud answer at all, so it takes the DD layers there, clipped to start at
    that level (#1175 item 5). A missing fraction *below* that level stays a
    gap, as today. No-op for ECMWF and ICON, whose fraction reaches the top;
    should their top levels ever lack one, they get the same DD stand-in.
    """
    with_caf = [
        lv for lv in pressure_levels
        if lv.cloud_area_fraction_pct is not None and lv.geopotential_height_m is not None
    ]
    if not with_caf:
        return layers
    top_caf = min(with_caf, key=lambda lv: lv.pressure_hpa)
    above = [
        lv for lv in pressure_levels
        if lv.pressure_hpa < top_caf.pressure_hpa and lv.cloud_area_fraction_pct is None
    ]
    if not above:
        return layers
    cap_ft = top_caf.geopotential_height_m * _M_TO_FT
    extra: list[EnhancedCloudLayer] = []
    for dd in dd_cloud_layers:
        if dd.top_ft is None or dd.base_ft is None or dd.top_ft <= cap_ft:
            continue
        if dd.base_ft >= cap_ft:
            extra.append(dd.model_copy(update={"source": "dd"}))
            continue
        base_ft = round(cap_ft)
        extra.append(dd.model_copy(update={
            "source": "dd",
            "base_ft": base_ft,
            "base_pressure_hpa": round(top_caf.pressure_hpa),
            "thickness_ft": round(dd.top_ft - base_ft),
        }))
    if not extra:
        return layers
    return sorted([*layers, *extra], key=lambda cl: cl.base_ft)


# Total condensate (liquid + ice) at or above which a pressure level counts
# as cloudy, kg/kg. 1×10⁻⁷ kg/kg is HRRR's OWN documented threshold for
# explicit cloud-base/ceiling detection (combined cloud water + ice > 1e-7
# g/g — NOAA Diag-vars Tech Memo, rapidrefresh.noaa.gov; PR #508 round 5),
# and it is calibrated against the live product's packing (measured on
# hrrr.20260726 t12z f06, 500+700 hPa, full CONUS):
#
#   - LIQUID (CLMR) is GRIB-quantized in 1e-5 steps — the smallest nonzero
#     value the product can represent IS 1e-5, so for liquid any threshold
#     ≤ 1e-5 is equivalent and nothing thinner can be dropped.
#   - ICE (CIMIXR) packs much finer: 98.9 % of nonzero ice values sit BELOW
#     1e-5 (median 1e-7) — the previous 1e-5 threshold made genuine thin
#     cirrus read as a clear column. The true numerical-residue cluster
#     sits at 1e-9–5e-9 (the packing quantum), two decades below 1e-7.
#
# So 1e-7 keeps liquid behaviour identical, recovers real ice decks, and
# still excludes the measured residue floor. See meteorology-decisions §23.
_CONDENSATE_CLOUDY_KG_KG = 1e-7


def build_nwp_cloud_layers_from_condensate(
    pressure_levels: list[PressureLevelData],
    nwp_cloud_low_pct: float | None = None,
    nwp_cloud_mid_pct: float | None = None,
    nwp_cloud_high_pct: float | None = None,
    nwp_cloud_diagnostics: NWPCloudDiagnostics | None = None,
) -> list[EnhancedCloudLayer] | None:
    """Build cloud layers from per-level condensate (HRRR CLMR + CIMIXR).

    The third native source, for models that ship 3D microphysics but no 3D
    cloud fraction and no per-band base/top — HRRR's exact shape (#457, PR
    #508 review). Without it HRRR had NO native cloud envelope at all:
    ``build_nwp_cloud_layers`` returned None, which marked the default
    ``ogimet_nwp`` icing method unavailable, gated native SFIP off, and left
    the headline 3 km microphysics unreachable by the advisory that most
    needs it.

    **Geometry from condensate, coverage from the model's own bands.** Runs of
    contiguous levels at or above ``_CONDENSATE_CLOUDY_KG_KG`` become layers;
    edges use the same midpoint convention as the DD and 3D-fraction builders.
    The *amount* is not invented from the condensate — each layer takes the
    band cover for the ICAO band its midpoint falls in, preferring the
    model's OWN diagnostic band cover (``nwp_cloud_diagnostics.low/mid/high``
    — HRRR's 3 km value) and falling back to the bulk
    ``nwp_cloud_low/mid/high_pct`` only when the diagnostic band is absent.
    The bulk fields are deliberately-preserved Open-Meteo values
    (`_apply_cloud_diagnostics` never overwrites them), so preferring the
    diagnostic is what keeps the amount half genuinely model-native
    (PR #508 review round 3/4) — the same preference ``_build_grib_layers``
    already applies for GFS.

    **Band membership follows the product's own vertical definitions.** When
    diagnostics are supplied, a level belongs to the band NCEP defines by
    PRESSURE (LCDC surface–642 hPa, MCDC 642–350 hPa, HCDC above), and a
    condensate run crossing a boundary is split so each segment takes its
    own band's cover; the bulk fallback keeps ICAO-style altitude bands
    (PR #508 review round 5).

    Returns:
        ``None`` when NO level carries either condensate field — the model
        has no envelope here and callers must read that as "no data", never
        "clear sky". ``[]`` when condensate is present but every level is
        below threshold: a genuine clear-column forecast.
    """
    if not pressure_levels:
        return None
    has_any = any(
        lv.cloud_liquid_water_kg_kg is not None or lv.ice_mixing_ratio_kg_kg is not None
        for lv in pressure_levels
    )
    if not has_any:
        return None

    # Effective per-band covers: native diagnostic band first, bulk fallback.
    # Amount and membership must describe the SAME vertical slice. The two
    # available cover sources use different band definitions — the diagnostic
    # covers are NCEP pressure bands (sfc–642/642–350/350–top hPa), the bulk
    # Open-Meteo covers are ICAO-style altitude bands — so they must never
    # mix within one carving: a per-band bulk fallback under pressure carving
    # assigned an ICAO-slab percentage to a pressure-carved segment, the same
    # mismatched-slice bug in the partial-diagnostics case that rounds 4–5
    # fixed for the full case (PR #508 round 6). Rules:
    #   - any diagnostic band cover present → pressure carving, diagnostic
    #     amounts only; a band whose own diagnostic is missing degrades to
    #     the honest unknown-extent path (BKN, pct None), never to a bulk
    #     value defined over a different slab;
    #   - no diagnostic band cover at all → ICAO carving with bulk amounts,
    #     a self-consistent pairing.
    #
    # The diagnostic branch additionally requires the amounts to actually BE
    # NCEP-defined (``band_definition == "ncep"``, set by GFS/HRRR decode).
    # Routing into this builder is by data shape — 3D fraction absent and no
    # GRIB band geometry — which today means HRRR, but ECMWF (`lcc`/`mcc`/
    # `hcc`) and ICON (`clcl`/`clcm`/`clch`) publish band covers too, over a
    # much lower split (~800/400 hPa). Should their 3D fraction ever fail to
    # decode while condensate survives, they would land here and have the NCEP
    # 642/350 hPa rule applied to amounts computed under a different one — the
    # same mismatched-slice bug rounds 4–6 fixed twice for HRRR. Unmarked
    # products fall back to the self-consistent ICAO/bulk pairing instead.
    diag_covers: tuple[float | None, float | None, float | None] | None = None
    if nwp_cloud_diagnostics is not None and (
        nwp_cloud_diagnostics.band_definition == BAND_DEFINITION_NCEP
    ):
        diag_covers = (
            nwp_cloud_diagnostics.low.cover_pct,
            nwp_cloud_diagnostics.mid.cover_pct,
            nwp_cloud_diagnostics.high.cover_pct,
        )
    use_pressure_bands = diag_covers is not None and any(
        c is not None for c in diag_covers
    )
    if use_pressure_bands:
        low_eff, mid_eff, high_eff = diag_covers
    else:
        low_eff, mid_eff, high_eff = (
            nwp_cloud_low_pct, nwp_cloud_mid_pct, nwp_cloud_high_pct,
        )

    # Surface → TOA: descending pressure.
    levels = sorted(pressure_levels, key=lambda lv: lv.pressure_hpa, reverse=True)

    def _condensate(lv: PressureLevelData) -> float | None:
        """Total condensate, or None when this level reported neither field.

        A level reporting one field and not the other is treated as that one
        plus zero — a model that writes CLMR but no ice at a warm level is
        saying "no ice", not "unknown ice".
        """
        clw, ice = lv.cloud_liquid_water_kg_kg, lv.ice_mixing_ratio_kg_kg
        if clw is None and ice is None:
            return None
        return (clw or 0.0) + (ice or 0.0)

    cloudy: list[bool] = []
    for lv in levels:
        total = _condensate(lv)
        # A level with no condensate reading, or no height to place it at,
        # breaks the run: it cannot be asserted cloudy, and joining across it
        # would invent a deck through a gap nothing measured.
        cloudy.append(
            total is not None
            and total >= _CONDENSATE_CLOUDY_KG_KG
            and lv.geopotential_height_m is not None
        )

    # Band membership. When the amount comes from the model's own diagnostic
    # bands (HRRR), membership must use the PRODUCT'S vertical definitions —
    # NCEP defines LCDC/MCDC/HCDC by pressure (surface–642 hPa, 642–350 hPa,
    # 350 hPa–top; rapidrefresh.noaa.gov/RAP_var_diagnosis.html), not the
    # ICAO 6,500/20,000 ft bands. Selecting an ~8,000 ft deck's cover with
    # the ICAO rule read MCDC for a column NCEP files under LCDC, turning a
    # native overcast low deck into FEW (PR #508 review round 5). The bulk
    # Open-Meteo fallback keeps the ICAO slabs (see ``cloud_band_index``).
    def _level_band(lv: PressureLevelData) -> int:
        return cloud_band_index(
            (lv.geopotential_height_m or 0.0) * _M_TO_FT,
            pressure_hpa=lv.pressure_hpa,
            band_definition=BAND_DEFINITION_NCEP if use_pressure_bands else None,
        )

    band_eff = (low_eff, mid_eff, high_eff)

    layers: list[EnhancedCloudLayer] = []
    n = len(levels)
    i = 0
    while i < n:
        if not cloudy[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and cloudy[j + 1]:
            j += 1

        # A condensate run crossing a band boundary is SPLIT so each segment
        # takes its own band's native cover — one midpoint band for a deep
        # deck would grade the whole column with the wrong product (PR #508
        # round 5). Segment boundaries use the same midpoint convention as
        # the deck edges.
        a = i
        while a <= j:
            b = a
            band = _level_band(levels[a])
            while b + 1 <= j and _level_band(levels[b + 1]) == band:
                b += 1

            below = _midpoint_edge(levels[a], levels[a - 1] if a > 0 else None)
            above = _midpoint_edge(levels[b], levels[b + 1] if b + 1 < n else None)
            if below is None or above is None:
                a = b + 1
                continue
            base_ft, base_p = below
            top_ft, top_p = above
            if top_ft <= base_ft:
                a = b + 1
                continue

            band_pct = band_eff[band]
            if band_pct is None:
                # No published band cover for this segment — the deck is real
                # (condensate says so) but its extent is unstated. BKN is the
                # neutral middle of the scale; recording the cover as None
                # keeps the guess out of anything that reads a percentage.
                coverage = CloudCoverage.BKN
            else:
                # A KNOWN band cover must never route through the unknown
                # default: `x or BKN` turned a published sub-FEW value —
                # including an explicit 0 % — into BKN (PR #508 review round
                # 4). Sub-FEW maps to FEW, not to "no deck": the condensate
                # at this interpolated point is direct evidence of cloud
                # HERE, while the band percentage is areal extent — a
                # known-small extent reads as the sparsest reportable
                # category, with the honest small percentage recorded
                # alongside. (Dropping the layer would contradict the
                # microphysics; BKN would contradict the model's own
                # published extent.)
                coverage = _nwp_pct_to_coverage(band_pct) or CloudCoverage.FEW

            temps = [
                lv.temperature_c for lv in levels[a:b + 1]
                if lv.temperature_c is not None
            ]
            layers.append(EnhancedCloudLayer(
                base_ft=round(base_ft),
                top_ft=round(top_ft),
                base_pressure_hpa=round(base_p),
                top_pressure_hpa=round(top_p),
                thickness_ft=round(top_ft - base_ft),
                mean_temperature_c=(round(sum(temps) / len(temps), 1) if temps else None),
                coverage=coverage,
                mean_cloud_cover_pct=(round(band_pct, 1) if band_pct is not None else None),
                source="nwp_condensate",
            ))
            a = b + 1
        i = j + 1

    return layers


def build_nwp_cloud_layers(
    nwp_cloud_diagnostics: NWPCloudDiagnostics | None,
    nwp_cloud_low_pct: float | None = None,
    nwp_cloud_mid_pct: float | None = None,
    nwp_cloud_high_pct: float | None = None,
    *,
    pressure_levels: list[PressureLevelData] | None = None,
    dd_cloud_layers: list[EnhancedCloudLayer] | None = None,
) -> list[EnhancedCloudLayer] | None:
    """Build cloud layers from native NWP sources only.

    One exception to "native only" (#1175 item 5): when the per-level
    fraction stops below the top of the column (UKV has none above 6 km AGL,
    §72) and ``dd_cloud_layers`` is given, the RH (DD) layers above the
    highest level with a fraction are added, tagged ``source="dd"``. Without
    them that part of the column read as clear.

    Three sources, tried in order of richness:
      1. **Per-level 3D cloud fraction** (ECMWF ``cc`` / ICON ``clc``)
         → ``source="nwp_3d"`` — real deck base/top from the model's own
         cloud scheme.
      2. **GRIB diagnostics** with base/top boundaries (GFS) → ``source="grib"``
      3. **Per-level condensate** (HRRR ``CLMR`` + ``CIMIXR``)
         → ``source="nwp_condensate"`` — geometry from the microphysics,
         amount from the model's published ICAO band covers.

    Source 3 is last because it is the only one that has to combine two
    signals to describe a deck. It is placed AFTER the GRIB-band path
    specifically so GFS — which carries both band geometry and condensate —
    keeps its existing envelope unchanged; it is reached only by a model with
    3D microphysics and no usable band geometry, which today means HRRR.

    Returns ``None`` when no source is available — the model has no native
    NWP cloud envelope. Callers must treat this as "no NWP layer data," not
    "model says clear sky."

    Returns an empty list when a native source is available but no level
    exceeded the threshold (genuine clear-sky forecast).

    Open-Meteo bulk ``cloud_cover_low/mid/high_pct`` are intentionally NOT
    used here: synthesizing layers from bulk percentages narrowed by DD
    evidence produces a hybrid that isn't really a model-native layer, and
    consumers downstream (Ogimet-NWP / IENG icing, the cross-section NWP
    toggle) need a clean "native or absent" signal.
    """
    if pressure_levels:
        layers_3d = build_nwp_cloud_layers_from_fraction(pressure_levels)
        if layers_3d is not None:
            if dd_cloud_layers:
                return extend_fraction_layers_above_top(
                    layers_3d, pressure_levels, dd_cloud_layers,
                )
            return layers_3d

    grib_layers = _build_grib_layers(
        nwp_cloud_diagnostics, nwp_cloud_low_pct, nwp_cloud_mid_pct, nwp_cloud_high_pct,
    )
    if grib_layers is not None:
        return grib_layers

    if pressure_levels:
        return build_nwp_cloud_layers_from_condensate(
            pressure_levels,
            nwp_cloud_low_pct, nwp_cloud_mid_pct, nwp_cloud_high_pct,
            nwp_cloud_diagnostics=nwp_cloud_diagnostics,
        )
    return None


def _build_grib_layers(
    nwp_cloud_diagnostics: NWPCloudDiagnostics | None,
    nwp_cloud_low_pct: float | None,
    nwp_cloud_mid_pct: float | None,
    nwp_cloud_high_pct: float | None,
) -> list[EnhancedCloudLayer] | None:
    """Build layers from GRIB2 diagnostics with explicit base/top.

    Returns None if diagnostics are absent or no band has boundaries.
    """
    if nwp_cloud_diagnostics is None:
        return None

    layers: list[EnhancedCloudLayer] = []
    has_usable_band = False

    bands = [
        (nwp_cloud_diagnostics.low, nwp_cloud_low_pct),
        (nwp_cloud_diagnostics.mid, nwp_cloud_mid_pct),
        (nwp_cloud_diagnostics.high, nwp_cloud_high_pct),
    ]

    for diag, fallback_pct in bands:
        if diag.base_ft is None or diag.top_ft is None:
            continue
        has_usable_band = True

        cover_pct = diag.cover_pct if diag.cover_pct is not None else fallback_pct
        if cover_pct is None or cover_pct <= 0:
            continue

        coverage = _nwp_pct_to_coverage(cover_pct)
        if coverage is None:
            continue  # sub-FEW (<12.5%) — essentially clear

        layers.append(EnhancedCloudLayer(
            base_ft=round(diag.base_ft),
            top_ft=round(diag.top_ft),
            coverage=coverage,
            mean_temperature_c=diag.top_temp_c,
            mean_dewpoint_depression_c=None,
            mean_cloud_cover_pct=round(cover_pct, 1) if cover_pct is not None else None,
            source="grib",
        ))

    # Convective layer
    diag_root = nwp_cloud_diagnostics
    if (diag_root.convective_base_ft is not None
            and diag_root.convective_top_ft is not None):
        has_usable_band = True
        conv_pct = diag_root.convective_cover_pct
        if conv_pct is not None and conv_pct > 0:
            conv_cov = _nwp_pct_to_coverage(conv_pct)
            if conv_cov is not None:
                layers.append(EnhancedCloudLayer(
                    base_ft=round(diag_root.convective_base_ft),
                    top_ft=round(diag_root.convective_top_ft),
                    coverage=conv_cov,
                    mean_dewpoint_depression_c=None,
                    mean_cloud_cover_pct=round(conv_pct, 1),
                    source="grib",
                ))

    if not has_usable_band:
        return None

    layers.sort(key=lambda lyr: lyr.base_ft)
    return layers


# ── ICAO band constants used by apply_nwp_coverage ─────────────────


# ICAO altitude band boundaries (ft). Aliases of the module-level constants
# above rather than a second pair of literals — they were independent copies of
# 6500/20000 in this same file, which is exactly the drift the shared
# ``cloud_band_index`` exists to prevent.
_LOW_TOP_FT = _CLOUD_LOW_CEILING_FT
_MID_TOP_FT = _CLOUD_MID_CEILING_FT
_HIGH_TOP_FT = 45000

# Minimum NWP cloud cover (%) below which a band segment is treated as clear.
# 12.5% ≈ FEW (1-2 oktas).
_MIN_COVER_PCT = 12.5


def apply_nwp_coverage(
    dd_layers: list[EnhancedCloudLayer],
    nwp_cloud_low_pct: float | None,
    nwp_cloud_mid_pct: float | None,
    nwp_cloud_high_pct: float | None,
    nwp_cloud_diagnostics: NWPCloudDiagnostics | None = None,
) -> list[EnhancedCloudLayer]:
    """Reclassify DD cloud layer coverage using NWP cloud percentages per ICAO band.

    DD detection identifies cloud vertical extent well but classifies coverage
    purely from dewpoint depression, which overestimates when the boundary layer
    is moist but the model's own cloud scheme says little cloud (e.g. ECMWF
    cloud_low=20% but DD < 3°C throughout → DD says OVC, should be SCT).

    This function constrains DD coverage to the NWP model's cloud percentage
    for the matching ICAO altitude band (low < 6500ft, mid 6500-20000ft,
    high 20000-45000ft).  Layers spanning multiple bands are split.

    GRIB diagnostics percentages (``nwp_cloud_diagnostics``) are preferred
    over Open-Meteo percentages when available, as they come directly from
    the model output and are more accurate.

    Segments where NWP says < 12.5% (FEW/trace) are dropped.
    If no NWP percentage is available for a band, DD coverage is kept.
    """
    if not dd_layers:
        return []

    # Prefer GRIB diagnostics cover_pct when available, fall back to Open-Meteo
    low_pct = nwp_cloud_low_pct
    mid_pct = nwp_cloud_mid_pct
    high_pct = nwp_cloud_high_pct
    if nwp_cloud_diagnostics is not None:
        if nwp_cloud_diagnostics.low.cover_pct is not None:
            low_pct = nwp_cloud_diagnostics.low.cover_pct
        if nwp_cloud_diagnostics.mid.cover_pct is not None:
            mid_pct = nwp_cloud_diagnostics.mid.cover_pct
        if nwp_cloud_diagnostics.high.cover_pct is not None:
            high_pct = nwp_cloud_diagnostics.high.cover_pct

    # ICAO band boundaries and their NWP percentages
    bands: list[tuple[float, float, float | None]] = [
        (0, _LOW_TOP_FT, low_pct),
        (_LOW_TOP_FT, _MID_TOP_FT, mid_pct),
        (_MID_TOP_FT, _HIGH_TOP_FT, high_pct),
    ]

    result: list[EnhancedCloudLayer] = []

    for layer in dd_layers:
        segments = _split_layer_by_bands(layer, bands)
        result.extend(segments)

    result.sort(key=lambda lyr: lyr.base_ft)
    return result


def _split_layer_by_bands(
    layer: EnhancedCloudLayer,
    bands: list[tuple[float, float, float | None]],
) -> list[EnhancedCloudLayer]:
    """Split a DD layer by ICAO bands and reclassify each segment's coverage."""
    segments: list[EnhancedCloudLayer] = []

    for band_floor, band_ceiling, nwp_pct in bands:
        # Compute overlap between layer and band
        seg_base = max(layer.base_ft, band_floor)
        seg_top = min(layer.top_ft, band_ceiling)
        if seg_base >= seg_top and not (seg_base == seg_top == layer.base_ft == layer.top_ft
                                        and band_floor <= layer.base_ft < band_ceiling):
            # No overlap (special-case: zero-thickness layer at band boundary)
            continue

        if nwp_pct is not None:
            if nwp_pct < _MIN_COVER_PCT:
                continue  # NWP says trace/no cloud in this band — drop segment
            coverage = _nwp_pct_to_coverage(nwp_pct)
        else:
            # No NWP data for this band — keep DD coverage
            coverage = layer.coverage

        segments.append(EnhancedCloudLayer(
            base_ft=round(seg_base),
            top_ft=round(seg_top),
            base_pressure_hpa=layer.base_pressure_hpa if seg_base == layer.base_ft else None,
            top_pressure_hpa=layer.top_pressure_hpa if seg_top == layer.top_ft else None,
            thickness_ft=round(seg_top - seg_base),
            mean_temperature_c=layer.mean_temperature_c,
            coverage=coverage,
            mean_dewpoint_depression_c=layer.mean_dewpoint_depression_c,
            source=layer.source,
            theoretical_max_top_ft=layer.theoretical_max_top_ft,
        ))

    # Portion above HIGH_TOP_FT — keep DD coverage unchanged
    if layer.top_ft > _HIGH_TOP_FT:
        seg_base = max(layer.base_ft, _HIGH_TOP_FT)
        segments.append(EnhancedCloudLayer(
            base_ft=round(seg_base),
            top_ft=round(layer.top_ft),
            base_pressure_hpa=None,
            top_pressure_hpa=layer.top_pressure_hpa,
            thickness_ft=round(layer.top_ft - seg_base),
            mean_temperature_c=layer.mean_temperature_c,
            coverage=layer.coverage,
            mean_dewpoint_depression_c=layer.mean_dewpoint_depression_c,
            source=layer.source,
            theoretical_max_top_ft=layer.theoretical_max_top_ft,
        ))

    return segments


def enrich_cloud_top_uncertainty(
    cloud_layers: list[EnhancedCloudLayer],
    indices: ThermodynamicIndices,
    cape_jkg: float | None,
) -> None:
    """Add theoretical max cloud top to each layer (in-place).

    Uses EL for convective conditions (CAPE > 500) or −20°C level for stratiform.
    Only sets theoretical_max_top_ft when it exceeds the sounding-derived top.
    """
    if not cloud_layers:
        return

    for layer in cloud_layers:
        theoretical_max: float | None = None

        if cape_jkg is not None and cape_jkg > 500 and indices.el_altitude_ft is not None:
            theoretical_max = indices.el_altitude_ft
        elif indices.minus20c_level_ft is not None:
            theoretical_max = indices.minus20c_level_ft

        if theoretical_max is not None and theoretical_max > layer.top_ft:
            layer.theoretical_max_top_ft = round(theoretical_max)
