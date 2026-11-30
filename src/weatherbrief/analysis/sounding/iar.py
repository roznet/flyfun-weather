"""IAR (Ice Accretion Rate): icing severity from how fast ice would build up.

Plan and rationale: ``designs/plans/icing-accretion-severity.md`` (#1051),
meteorology-decisions §94.

The other icing methods (Ogimet, IENG, SFIP) are likelihood scores. IAR is the
physical rate of ice growth on a leading edge, from the model's supercooled
liquid water, after Makkonen (2000) / ISO 12494 for a cylinder::

    thickness rate = α1 · LWC · V / ρ_ice

``α1`` is the droplet collision efficiency from the Finstad et al. (1988) fit
to the Langmuir & Blodgett trajectories (droplet size, airspeed, cylinder
diameter, air viscosity and density). Sticking and freezing efficiencies are
1 (dry rime growth, an upper bound near 0 °C). The cylinder diameter cancels
in the thickness rate; it only enters through ``α1``.

The rate is graded on the icing-intensity scale in accretion per hour
(Jeck 2001, Politovich 2003): light from ¼ in/h, moderate from 1 in/h,
severe from 3 in/h. Trace (anything below ¼ in/h but at least
``IAR_TRACE_MM_H``) is folded into LIGHT, so detection is not lost.

Status: computed on every sounding for display and PIREP scoring only. No
advisory reads ``iar_zones`` (plan Phase 3 is the card, in shadow first).
"""

from __future__ import annotations

import math

from weatherbrief.analysis.sounding.icing_common import (
    classify_icing_type,
    group_icing_levels,
    is_in_cloud_layer,
)
from weatherbrief.analysis.sounding.thin_layers import widen_thin_layer
from weatherbrief.models import (
    DerivedLevel,
    EnhancedCloudLayer,
    IarZone,
    IcingRisk,
    IcingType,
)

# ── Reference assumptions (plan "Inputs we have, and what we would assume") ──

#: True airspeed the per-sounding rate is computed at (no aircraft here):
#: a typical GA cruise. The card will recompute at the flight's speed.
IAR_REFERENCE_TAS_KT = 140.0
#: Droplet median volume diameter: models do not publish it. ~20 µm is the
#: classic stratiform value (FAA Appendix C); Phase 0 sweeps it on PIREPs.
IAR_REFERENCE_MVD_UM = 20.0
#: Leading-edge size: the standard 3-inch reference cylinder.
IAR_REFERENCE_DIAMETER_M = 0.0762
#: Rime density, kg/m³ (Politovich 2003 uses 820 rime / 917 glaze).
ICE_DENSITY_KG_M3 = 880.0

#: Supercooled range scored (same span as SFIP's temperature gate).
IAR_MIN_TEMP_C = -25.0

# ── Grade thresholds, accretion thickness in mm/h ──
_IN_TO_MM = 25.4
IAR_TRACE_MM_H = 1.0               # below this: NONE (no measurable accretion)
IAR_LIGHT_MM_H = 0.25 * _IN_TO_MM  # 6.35 mm/h, ¼ in/h
IAR_MODERATE_MM_H = 1.0 * _IN_TO_MM  # 25.4 mm/h
IAR_SEVERE_MM_H = 3.0 * _IN_TO_MM  # 76.2 mm/h

_KT_TO_MS = 0.514444
_RD = 287.05            # J/(kg·K), dry air
_RHO_WATER = 1000.0     # kg/m³


def air_viscosity_pa_s(temperature_c: float) -> float:
    """Dynamic viscosity of air (Sutherland's law), Pa·s."""
    t = temperature_c + 273.15
    return 1.458e-6 * t ** 1.5 / (t + 110.4)


def collision_efficiency(
    mvd_um: float,
    tas_ms: float,
    diameter_m: float,
    temperature_c: float,
    pressure_hpa: float,
) -> float:
    """Droplet collision efficiency α1 of a cylinder, 0..1.

    Finstad, Lozowski & Gates (1988) fit, as used by Makkonen (2000) and
    ISO 12494: inertia parameter ``K = ρw d² V / (9 μ D)`` and Langmuir
    parameter ``φ = Re² / K`` with ``Re = ρa V d / μ``.
    """
    if mvd_um <= 0 or tas_ms <= 0 or diameter_m <= 0:
        return 0.0
    d = mvd_um * 1e-6
    mu = air_viscosity_pa_s(temperature_c)
    rho_air = pressure_hpa * 100.0 / (_RD * (temperature_c + 273.15))
    k = _RHO_WATER * d * d * tas_ms / (9.0 * mu * diameter_m)
    if k <= 0.17:
        # Below the fit's range collection is negligible (droplets follow
        # the flow); the fit itself goes negative there.
        return 0.0
    re = rho_air * tas_ms * d / mu
    phi = re * re / k
    a = 1.066 * k ** -0.00616 * math.exp(-1.103 * k ** -0.688)
    b = 3.641 * k ** -0.498 * math.exp(-1.497 * k ** -0.694)
    c = 0.00637 * max(phi - 100.0, 0.0) ** 0.381
    alpha = a - 0.028 - c * (b - 0.0454)
    return max(0.0, min(1.0, alpha))


def accretion_rate_mm_h(
    lwc_g_m3: float,
    temperature_c: float,
    pressure_hpa: float,
    *,
    tas_kt: float = IAR_REFERENCE_TAS_KT,
    mvd_um: float = IAR_REFERENCE_MVD_UM,
    diameter_m: float = IAR_REFERENCE_DIAMETER_M,
) -> float:
    """Ice thickness growth on the leading edge, mm per hour."""
    if lwc_g_m3 is None or lwc_g_m3 <= 0 or temperature_c >= 0.0:
        return 0.0
    v = tas_kt * _KT_TO_MS
    alpha = collision_efficiency(mvd_um, v, diameter_m, temperature_c, pressure_hpa)
    rate_m_s = alpha * (lwc_g_m3 * 1e-3) * v / ICE_DENSITY_KG_M3
    return rate_m_s * 1000.0 * 3600.0


def iar_to_risk(rate_mm_h: float) -> IcingRisk:
    """Accretion rate → intensity (trace folded into LIGHT)."""
    if rate_mm_h >= IAR_SEVERE_MM_H:
        return IcingRisk.SEVERE
    if rate_mm_h >= IAR_MODERATE_MM_H:
        return IcingRisk.MODERATE
    if rate_mm_h >= IAR_TRACE_MM_H:
        return IcingRisk.LIGHT
    return IcingRisk.NONE


def assess_iar_zones(
    levels: list[DerivedLevel],
    nwp_cloud_layers: list[EnhancedCloudLayer] | None,
    dd_cloud_layers: list[EnhancedCloudLayer] | None = None,
    *,
    tas_kt: float = IAR_REFERENCE_TAS_KT,
) -> list[IarZone]:
    """IAR at each in-cloud supercooled level with liquid water, as zones.

    Gate (plan, "Where the rate grades"): in cloud by the model's own layers
    (NWP layers when the model has an envelope, DD layers otherwise),
    ``IAR_MIN_TEMP_C < T < 0``, and ``cloud_liquid_water_g_m3 > 0``. Levels
    without LWC (a model without the field) are skipped: IAR says nothing
    there. Stores ``iar_mm_h`` on every gated level, so a caller grading at
    another ``tas_kt`` (the PIREP scorer, the card later) passes copies.
    """
    if not levels:
        return []
    clouds = nwp_cloud_layers if nwp_cloud_layers is not None else (dd_cloud_layers or [])

    hits: list[tuple[DerivedLevel, IcingType, IcingRisk, float]] = []
    for lv in levels:
        t, lwc, p = lv.temperature_c, lv.cloud_liquid_water_g_m3, lv.pressure_hpa
        if t is None or lwc is None or p is None or lv.altitude_ft is None:
            continue
        if not (IAR_MIN_TEMP_C < t < 0.0) or lwc <= 0:
            continue
        if not is_in_cloud_layer(lv, clouds):
            continue
        rate = accretion_rate_mm_h(lwc, t, p, tas_kt=tas_kt)
        lv.iar_mm_h = round(rate, 2)
        risk = iar_to_risk(rate)
        if risk == IcingRisk.NONE:
            continue
        hits.append((lv, classify_icing_type(t, lv.wet_bulb_c), risk, rate))

    if not hits:
        return []
    return group_icing_levels(hits, _build_iar_zone, all_levels=levels)


def _build_iar_zone(items: list[tuple[DerivedLevel, IcingType, IcingRisk, float]]) -> IarZone:
    lvls = [lv for lv, _, _, _ in items]
    order = [IcingRisk.NONE, IcingRisk.LIGHT, IcingRisk.MODERATE, IcingRisk.SEVERE]
    worst = max((r for _, _, r, _ in items), key=order.index)
    counts: dict[IcingType, int] = {}
    for _, typ, _, _ in items:
        counts[typ] = counts.get(typ, 0) + 1
    base_ft, top_ft = (round(v) for v in widen_thin_layer(
        round(lvls[0].altitude_ft), round(lvls[-1].altitude_ft),
    ))
    temps = [lv.temperature_c for lv in lvls if lv.temperature_c is not None]
    lwcs = [lv.cloud_liquid_water_g_m3 for lv in lvls if lv.cloud_liquid_water_g_m3 is not None]
    return IarZone(
        base_ft=base_ft,
        top_ft=top_ft,
        base_pressure_hpa=lvls[0].pressure_hpa,
        top_pressure_hpa=lvls[-1].pressure_hpa,
        risk=worst,
        icing_type=max(counts, key=counts.get),  # type: ignore[arg-type]
        max_rate_mm_h=round(max(r for _, _, _, r in items), 2),
        mean_temperature_c=round(sum(temps) / len(temps), 1) if temps else None,
        mean_lwc_g_m3=round(sum(lwcs) / len(lwcs), 3) if lwcs else None,
    )
