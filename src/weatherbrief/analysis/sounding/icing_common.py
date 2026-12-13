"""Shared utilities for icing assessment methods (Ogimet and SFIP).

Centralises cloud-layer gating, NWP cloud altitude lookups,
icing-type classification, and zone-grouping logic so that all
icing methods behave consistently.
"""

from __future__ import annotations

from collections.abc import Callable

from weatherbrief.analysis.sounding.clouds import (
    cloud_band_index,
    nwp_band_cover_pct,
)
from weatherbrief.models import (
    CloudCoverage,
    DerivedLevel,
    EnhancedCloudLayer,
    IcingRisk,
    IcingType,
    NWPCloudDiagnostics,
)


# ── Supercooled rain (#530) ────────────────────────────────────────


# Minimum rain-water mixing ratio (kg/kg) that counts as rain actually
# falling, rather than numerical residue or a trace advected in.
# 1e-6 kg/kg = 0.001 g/kg. Reasoning and rejected alternatives:
# meteorology-decisions §24.
SUPERCOOLED_RAIN_MIN_QR_KG_KG = 1e-6

# Temperature at or below which falling rain is supercooled. Plain 0 °C: a
# liquid drop below freezing IS supercooled, and there is no calibration
# freedom in the phase boundary itself — the judgement is entirely in how
# much rain counts (above).
SUPERCOOLED_RAIN_MAX_TEMP_C = 0.0


def is_supercooled_rain(
    rain_water_kg_kg: float | None,
    temperature_c: float | None,
) -> bool:
    """True when non-trivial rain water sits at a sub-freezing temperature.

    Freezing rain / large-droplet regime: physically distinct from
    supercooled cloud droplets and a considerably worse airframe icing
    hazard. Requires BOTH inputs — a model that publishes no qr (ICON-EU,
    ECMWF) yields False, which means "not detected", never "no supercooled
    rain here". GFS/HRRR (RWMR, #411), ICON-D2 (qr) and AROME (crwc) do.
    """
    if rain_water_kg_kg is None or temperature_c is None:
        return False
    return (
        rain_water_kg_kg >= SUPERCOOLED_RAIN_MIN_QR_KG_KG
        and temperature_c < SUPERCOOLED_RAIN_MAX_TEMP_C
    )


# ── Cloud layer gating ─────────────────────────────────────────────


# Vertical margin around cloud layer boundaries
CLOUD_MARGIN_FT = 500.0


def is_in_cloud_layer(
    level: DerivedLevel,
    cloud_layers: list[EnhancedCloudLayer],
    margin_ft: float = CLOUD_MARGIN_FT,
) -> bool:
    """Check if a level's altitude falls within any cloud layer ± margin.

    Used for icing gating — consistent with cloud display layers.
    Pass *dd_cloud_layers* (DD-detected + NWP-filtered) for DD-gated
    methods, or *nwp_cloud_layers* (pure model) for NWP-gated methods.

    No per-level DD re-check: the cloud layer list already encodes the
    detection method's decisions (DD threshold, NWP coverage filter, etc.).
    """
    if level.altitude_ft is None:
        return False
    for cl in cloud_layers:
        if (cl.base_ft - margin_ft) <= level.altitude_ft <= (cl.top_ft + margin_ft):
            return True
    return False


# ── Legacy cloud-proximity check (used by old assess_icing_zones) ──


# Dewpoint depression thresholds — kept for backward compatibility
# with assess_icing_zones() (old pass-1/pass-2 hybrid, no longer
# called in the pipeline but still referenced by tests).
DD_BKN_THRESHOLD = 2.0
DD_SCT_THRESHOLD = 3.0


def is_near_cloud(
    level: DerivedLevel,
    clouds: list[EnhancedCloudLayer],
    *,
    dd_threshold: float = DD_BKN_THRESHOLD,
    skip_sct: bool = True,
) -> bool:
    """Check if a level is in or near cloud.

    .. deprecated::
        Use :func:`is_in_cloud_layer` instead.  This function mixes
        per-level DD re-checking with layer proximity, which duplicates
        cloud detection logic and can disagree with the NWP-filtered
        cloud layers used for display.

    Returns:
        True when the level's DD is below *dd_threshold* or the level's
        altitude is within 500 ft of a qualifying cloud layer.
    """
    if level.altitude_ft is None:
        return False
    if level.dewpoint_depression_c is not None and level.dewpoint_depression_c < dd_threshold:
        return True
    for cl in clouds:
        if skip_sct and cl.coverage == CloudCoverage.SCT:
            continue
        if (cl.base_ft - CLOUD_MARGIN_FT) <= level.altitude_ft <= (cl.top_ft + CLOUD_MARGIN_FT):
            return True
    return False


# ── NWP cloud cover at altitude ─────────────────────────────────────


_NWP_CLOUD_ALTITUDE_MARGIN_FT = 500.0


def nwp_cloud_cover_at_altitude(
    altitude_ft: float,
    nwp_cloud_low_pct: float | None,
    nwp_cloud_mid_pct: float | None,
    nwp_cloud_high_pct: float | None = None,
    nwp_cloud_diagnostics: NWPCloudDiagnostics | None = None,
    *,
    pressure_hpa: float | None = None,
) -> float | None:
    """Return the NWP cloud cover percentage for a given altitude.

    ``None`` means **unknown** — no cover value exists for this altitude — and
    is never a stand-in for 0 % (#807). Callers decide what unknown means for
    their method; they must not read it as clear sky.

    When *nwp_cloud_diagnostics* carries layer geometry (base **and** top on at
    least one band), checks **all** diagnostic layers (low/mid/high) and
    returns the highest cover of any layer whose base/top range (with margin)
    contains the altitude. This handles NWP cloud layers that extend beyond
    ICAO band boundaries — e.g. a low cloud layer topping at 11,000 ft is
    correctly detected at 8,000 ft even though 8,000 ft falls in the ICAO
    "mid" band. The cover paired with a diagnostic layer is that layer's own
    ``cover_pct`` (the same model field that produced the geometry — for GFS,
    the NCEP pressure-band cover); the bulk ICAO-slab percentage is used only
    when the layer has no cover of its own. Pairing NCEP band geometry with
    an Open-Meteo ICAO-slab percentage was a mismatched-slice pairing
    (decisions §23 records the same class of bug fixed twice elsewhere).

    Inside the geometry branch:

    * altitude inside one or more diagnosed layers → the highest known cover
      among them; ``None`` if none of them has any cover value;
    * altitude outside every diagnosed layer → ``0.0`` when the band the
      altitude falls in has its own geometry (the model drew that band's deck
      elsewhere — genuinely clear here); otherwise that band has no geometry
      to rule on, so the band's cover is returned per
      ``clouds.nwp_band_cover_pct``.

    With no band geometry at all, the answer is ``clouds.nwp_band_cover_pct``:
    the model's own GRIB band cover when the diagnostics carry any (ECMWF,
    ICON, HRRR — cover without base/top), banded by the diagnostics'
    ``band_definition`` (NCEP pressure bands need *pressure_hpa*), and the
    Open-Meteo bulk triple only when they carry none. Before #844 this read
    the bulk triple whenever geometry was missing, ignoring the GRIB cover.
    """
    margin = _NWP_CLOUD_ALTITUDE_MARGIN_FT

    # When diagnostics are available, check all layers regardless of ICAO band
    if nwp_cloud_diagnostics is not None:
        candidates: list[tuple[float | None, object | None]] = [
            (nwp_cloud_low_pct, nwp_cloud_diagnostics.low),
            (nwp_cloud_mid_pct, nwp_cloud_diagnostics.mid),
            (nwp_cloud_high_pct, nwp_cloud_diagnostics.high),
        ]
        best: float | None = None
        any_diag = False
        inside_any = False
        band_has_geometry: list[bool] = []
        for bulk_pct, diag_layer in candidates:
            has_geom = (
                diag_layer is not None
                and diag_layer.base_ft is not None
                and diag_layer.top_ft is not None
            )
            band_has_geometry.append(has_geom)
            if not has_geom:
                continue
            any_diag = True
            if (diag_layer.base_ft - margin) <= altitude_ft <= (diag_layer.top_ft + margin):
                inside_any = True
                pct = diag_layer.cover_pct if diag_layer.cover_pct is not None else bulk_pct
                if pct is not None and (best is None or pct > best):
                    best = pct
        if any_diag:
            if inside_any:
                return best  # None when no matching layer had any cover value
            band_idx = cloud_band_index(
                altitude_ft,
                pressure_hpa=pressure_hpa,
                band_definition=nwp_cloud_diagnostics.band_definition,
            )
            if band_has_geometry[band_idx]:
                return 0.0

    return nwp_band_cover_pct(
        altitude_ft, nwp_cloud_low_pct, nwp_cloud_mid_pct, nwp_cloud_high_pct,
        nwp_cloud_diagnostics, pressure_hpa=pressure_hpa,
    )


# ── Glaciation floor ───────────────────────────────────────────────


# GFS often reports CLW≈0 at grid scale even when sub-grid SLW exists,
# especially at warmer temperatures where SLW is physically expected.
# A temperature-dependent floor keeps an ice-dominant mix (CLW≈0, ICMR>0)
# from zeroing out icing.
#
# Scope, as the code actually behaves (#807, pipeline-review 2026-08 §3.8):
#   * CLW = ICMR = 0 (no grid-scale condensate at all) returns 0.0 — the floor
#     does NOT apply, so Ogimet-NWP drops such a level even inside an NWP cloud
#     layer. Whether "cloud fraction > 0 but no condensate" deserves the floor
#     is an open calibration question, not changed here.
#   * SFIP-full never reaches this floor for CLW ≤ 0: ``compute_sfip_level``
#     hard-gates measured CLW ≤ 0 → NONE first, and only calls this when
#     CLW > 0 and ICMR > 0. So for CLW = 0, ICMR > 0 at −5 °C Ogimet-NWP keeps
#     80 % of its index while SFIP-full reports NONE — a known divergence.
_GLAC_FLOOR_WARM = 0.8   # above -10°C — SLW very likely despite CLW=0
_GLAC_FLOOR_COLD = 0.15  # below -20°C — glaciation is physically plausible


def glaciation_factor(
    clw_g_kg: float,
    icmr_g_kg: float,
    temperature_c: float | None = None,
) -> float:
    """Liquid-fraction multiplier — reduces icing when cloud is glaciated.

    Returns CLW / (CLW + ICE) floored by a temperature-dependent minimum.
    At warm temperatures (> −10 °C) the floor is high (0.8) because SLW
    is physically expected even when the model's grid-scale CLW is zero.
    At cold temperatures (< −20 °C) the floor drops to 0.15.

    When *temperature_c* is None, no floor is applied (backward compat).
    When CLW + ICE ≤ 0 (no condensate at all) the result is 0.0 and the floor
    is not applied — see the scope note above.
    """
    total = clw_g_kg + icmr_g_kg
    if total <= 0:
        return 0.0
    raw = clw_g_kg / total
    if temperature_c is None:
        return raw
    # Temperature-dependent floor
    if temperature_c >= -10.0:
        floor = _GLAC_FLOOR_WARM
    elif temperature_c <= -20.0:
        floor = _GLAC_FLOOR_COLD
    else:
        frac = (temperature_c - (-10.0)) / (-20.0 - (-10.0))
        floor = _GLAC_FLOOR_WARM + frac * (_GLAC_FLOOR_COLD - _GLAC_FLOOR_WARM)
    return max(raw, floor)


def glaciation_factor_grid(clw_g_kg, icmr_g_kg, temperature_c):
    """:func:`glaciation_factor` with a temperature, cell by cell (NumPy).

    Same floor and the same "no condensate → 0" rule; NaN in any input gives
    NaN. Used by the whole-grid SFIP (``sfip.sfip_paper_grid``, #1087) and
    tested against the scalar.
    """
    import numpy as np

    clw = np.asarray(clw_g_kg, np.float64)
    ice = np.asarray(icmr_g_kg, np.float64)
    t = np.asarray(temperature_c, np.float64)
    total = clw + ice
    with np.errstate(invalid="ignore", divide="ignore"):
        raw = np.where(total > 0, clw / np.where(total > 0, total, 1.0), 0.0)
    # The scalar's arithmetic, operation for operation.
    frac = (t - (-10.0)) / (-20.0 - (-10.0))
    floor = np.where(
        t >= -10.0, _GLAC_FLOOR_WARM,
        np.where(t <= -20.0, _GLAC_FLOOR_COLD,
                 _GLAC_FLOOR_WARM + frac * (_GLAC_FLOOR_COLD - _GLAC_FLOOR_WARM)),
    )
    out = np.where(total > 0, np.maximum(raw, floor), 0.0)
    return np.where(np.isfinite(total) & np.isfinite(t), out, np.nan)


# ── Icing type classification ───────────────────────────────────────


def classify_icing_type(
    temperature_c: float,
    wet_bulb_c: float | None = None,
) -> IcingType:
    """Classify icing type from wet-bulb temperature (dry-bulb fallback).

    The accretion surface temperature is closer to wet-bulb than dry-bulb
    in cloud/precipitating conditions.  Wet-bulb is always <= dry-bulb,
    so thresholds are shifted down by ~1°C to compensate.

    Thresholds (wet-bulb):
        CLEAR:  −4°C to 0°C
        MIXED: −11°C to −4°C
        RIME:  < −11°C
    """
    t = wet_bulb_c if wet_bulb_c is not None else temperature_c
    if -4.0 <= t <= 0.0:
        return IcingType.CLEAR
    if -11.0 <= t < -4.0:
        return IcingType.MIXED
    if t < -11.0:
        return IcingType.RIME
    return IcingType.NONE


# ── Zone grouping ───────────────────────────────────────────────────


# Maximum pressure gap between adjacent levels to be grouped in same zone on
# the legacy pressure-only path (no ``all_levels``).
ZONE_MAX_PRESSURE_GAP_HPA = 100

# Sanity cap on the native-adjacency path (#835). Neighbours in the model's
# own level table merge whatever their spacing — Open-Meteo's 13-level ECMWF
# table has nothing between 850 and 700 hPa (150 hPa), and splitting there put
# FL080 "clear" inside one continuous layer. The cap only guards a degraded
# sounding (several levels dropped by ``prepare_profile``); it must stay ≥ 150.
ZONE_MAX_NATIVE_GAP_HPA = 200

def trim_zone_edges(
    group: list[tuple[DerivedLevel, IcingType, IcingRisk, float]],
    min_index: float,
) -> list[tuple[DerivedLevel, IcingType, IcingRisk, float]]:
    """*group* without its leading and trailing levels below *min_index* (#1013).

    A zone's base and top are its outermost levels the method rates at least
    LIGHT. A "no icing" level *between* two iced ones stays, so the zone is
    not split. A group with no level at *min_index* is returned whole: it
    builds a NONE zone (assessed, not icing), as before.
    """
    kept = [i for i, item in enumerate(group) if item[3] >= min_index]
    if not kept:
        return group
    return group[kept[0]:kept[-1] + 1]


def _zero_crossing_ft(warm: DerivedLevel, cold: DerivedLevel) -> float | None:
    """Altitude of 0 °C between an above-freezing level and a sub-freezing one."""
    tw, tc = warm.temperature_c, cold.temperature_c
    aw, ac = warm.altitude_ft, cold.altitude_ft
    if tw is None or tc is None or aw is None or ac is None or tw <= tc:
        return None
    return aw + (ac - aw) * tw / (tw - tc)


def freezing_bounds_ft(
    first: DerivedLevel,
    last: DerivedLevel,
    all_levels: list[DerivedLevel],
) -> tuple[float | None, float | None]:
    """The 0 °C crossings that bound a zone running from *first* to *last* (#1013).

    ``floor`` is the crossing between the zone and the nearest above-freezing
    level below it; ``ceiling`` the crossing with the nearest above-freezing
    level above it (a warm nose aloft). Read from the profile itself, not from
    one ``freezing_level_ft``, so a warm nose caps the zone against the level
    that is actually below 0 °C. ``None`` where the column stays sub-freezing.

    *all_levels* must be ordered by ascending altitude (the sounding order
    every icing method iterates), so ``j + 1`` / ``j - 1`` is the neighbour on
    the zone's side. Levels are matched by identity, then by pressure (unique
    within one sounding), so a zone built from copies of the levels is still
    capped.
    """
    pos = {id(lv): i for i, lv in enumerate(all_levels)}
    by_pressure = {lv.pressure_hpa: i for i, lv in enumerate(all_levels)}

    def _index(lv: DerivedLevel) -> int | None:
        i = pos.get(id(lv))
        return i if i is not None else by_pressure.get(lv.pressure_hpa)

    i_first, i_last = _index(first), _index(last)
    floor = ceiling = None
    if i_first is not None:
        for j in range(i_first - 1, -1, -1):
            t = all_levels[j].temperature_c
            if t is not None and t > 0:
                floor = _zero_crossing_ft(all_levels[j], all_levels[j + 1])
                break
    if i_last is not None:
        for j in range(i_last + 1, len(all_levels)):
            t = all_levels[j].temperature_c
            if t is not None and t > 0:
                ceiling = _zero_crossing_ft(all_levels[j], all_levels[j - 1])
                break
    return floor, ceiling


def cap_zone_at_freezing(zone, first: DerivedLevel, last: DerivedLevel, all_levels: list[DerivedLevel]):
    """*zone* with base and top kept inside sub-freezing air (#1013).

    ``widen_thin_layer`` widens a single-level zone ±500 ft around its middle
    with no 0 °C floor, so a zone one level above the freezing level reached
    into warm air (and onto a cruise flown there). Any zone model with
    ``base_ft`` / ``top_ft`` works (IcingZone, SfipZone).
    """
    floor, ceiling = freezing_bounds_ft(first, last, all_levels)
    if (floor is None and ceiling is None) or not hasattr(zone, "base_ft"):
        return zone
    base, top = zone.base_ft, zone.top_ft
    if floor is not None and base < floor:
        base = round(floor)
    if ceiling is not None and top > ceiling:
        top = round(ceiling)
    if top < base:  # rounding only; a zone's own levels are sub-freezing
        top = base
    if (base, top) == (zone.base_ft, zone.top_ft):
        return zone
    return zone.model_copy(update={"base_ft": base, "top_ft": top})


def group_icing_levels(
    icing_levels: list[tuple[DerivedLevel, IcingType, IcingRisk, float]],
    build_zone_fn: Callable,
    *,
    all_levels: list[DerivedLevel] | None = None,
    min_edge_index: float | None = None,
) -> list:
    """Group adjacent icing levels into zones using shared adjacency logic.

    With *all_levels* (the pre-gated input the caller iterated), two
    icing entries merge iff they are directly consecutive in *all_levels*:
    no measured level between them was judged non-icing. The model's
    level spacing is not a reason to split (#835) — only a sanity cap of
    ``ZONE_MAX_NATIVE_GAP_HPA`` guards a degraded sounding. Without
    *all_levels*, falls back to pressure-only with
    ``ZONE_MAX_PRESSURE_GAP_HPA`` (legacy, vulnerable to cloud-gap
    bridging — see bug #7 in designs/icing-models-analysis.md).

    *Missing* levels: ``prepare_profile`` drops a level with no temperature
    or no dewpoint/RH before ``all_levels`` exists, so its neighbours become
    consecutive here and an icing layer bridges across it (bounded by the
    cap). That is deliberate: a level with no data is unknown, and unknown
    must not read as a clear gap inside an icing layer (#391/#393).

    Args:
        icing_levels: Tuples of (level, icing_type, risk, index_value),
            in the same order as the caller iterated *all_levels*.
        build_zone_fn: Callable that takes a list of tuples and returns
            a zone.
        all_levels: Optional pre-gated input. When provided, enables
            index-based adjacency (the principled behaviour). When
            None, uses the legacy pressure-gap heuristic.

        min_edge_index: When set, each zone's leading and trailing levels
            with an index below it are dropped before the zone is built
            (:func:`trim_zone_edges`, #1013). Interior levels stay.

    On the *all_levels* path every zone is also capped at the 0 °C crossings
    around it (:func:`cap_zone_at_freezing`, #1013).

    Returns:
        List of zone objects, ordered by ascending altitude.
    """
    if not icing_levels:
        return []

    def _build(group: list[tuple[DerivedLevel, IcingType, IcingRisk, float]]):
        if min_edge_index is not None:
            group = trim_zone_edges(group, min_edge_index)
        zone = build_zone_fn(group)
        if all_levels is not None:
            zone = cap_zone_at_freezing(zone, group[0][0], group[-1][0], all_levels)
        return zone

    def _pressure_close(prev_lv: DerivedLevel, this_lv: DerivedLevel) -> bool:
        return abs(prev_lv.pressure_hpa - this_lv.pressure_hpa) <= ZONE_MAX_PRESSURE_GAP_HPA

    if all_levels is not None:
        # Map level identity → its position in the pre-gated input.
        # Identity comparison is correct here: derived levels are not
        # re-instantiated between pipeline stages.
        pos: dict[int, int] = {id(lv): i for i, lv in enumerate(all_levels)}

        def _adjacent(prev_lv: DerivedLevel, this_lv: DerivedLevel) -> bool:
            # Merge iff directly consecutive in the pre-gated input, so a
            # measured non-icing level between them still splits the zone.
            # Native spacing doesn't split (#835); the cap only catches a
            # degraded sounding.
            ip = pos.get(id(prev_lv), -2)
            it = pos.get(id(this_lv), -1)
            if ip < 0 or it < 0 or (it - ip) != 1:
                return False
            return (
                abs(prev_lv.pressure_hpa - this_lv.pressure_hpa)
                <= ZONE_MAX_NATIVE_GAP_HPA
            )
    else:
        _adjacent = _pressure_close

    zones: list = []
    current: list[tuple[DerivedLevel, IcingType, IcingRisk, float]] = [icing_levels[0]]

    for item in icing_levels[1:]:
        prev_lv = current[-1][0]
        this_lv = item[0]
        if _adjacent(prev_lv, this_lv):
            current.append(item)
        else:
            zones.append(_build(current))
            current = [item]

    zones.append(_build(current))
    return zones
