"""E-Shear turbulence index (CloudPath method).

Computes the E parameter from combined vertical and horizontal wind shear:

    E = (5 * HWS + VWS² + 42) / 4

Where:
    VWS = vertical wind shear (m/s per km), differences between adjacent levels
    HWS = horizontal wind shear (m/s per 100 km), differences between route points

This is exactly Dutton (1980), ``E = 1.25·S_H + 0.25·S_V² + 10.5``, whose
units are m/s per 100 km and m/s per km (KNMI TR-244 eq. 4.34; SMHI
Meteorologi 74 §5.8). §8(b) had moved the code to kt/100 nm and kt/1000 ft
with no source for that calibration; #1175 item 8 restored the SI scaling.

Thresholds:
    E ≥  80 → Moderate turbulence
    E ≥ 160 → Severe turbulence

Works for all models (GFS, ECMWF, ICON) — only requires wind at pressure levels.
"""

from __future__ import annotations

import math

from weatherbrief.analysis.sounding.icing_common import ZONE_MAX_NATIVE_GAP_HPA
from weatherbrief.models import CATRiskLayer, CATRiskLevel, DerivedLevel

# E-parameter thresholds
_E_MODERATE = 80.0
_E_SEVERE = 160.0
_E_LIGHT = 40.0  # lower threshold for light turbulence detection

# Unit conversions. Dutton's index is calibrated with VWS in m/s per km and
# HWS in m/s per 100 km; shear is computed here in SI (m/s per m), so the
# scale factors are powers of ten (#1175 item 8). §8(b) had used kt/1000 ft
# (×592.5) and kt/100 nm (×360 000): 10 kt/1000 ft then gave E = 35 (none)
# where Dutton's units give 82 (moderate).
# Kt↔m/s use the exact definitions (1 nm = 1852 m, 1 hr = 3600 s), for the
# wind components only.
_KT_TO_MS = 1852.0 / 3600.0        # 1 kt = 1852 m / 3600 s  (≈ 0.514444)
_MS_TO_KT = 3600.0 / 1852.0        # exact reciprocal        (≈ 1.943844)
_VWS_SCALE = 1_000.0               # (m/s per m) → m/s per km
_HWS_SCALE = 100_000.0             # (m/s per m) → m/s per 100 km

# Min zone half-thickness for visibility
_MIN_ZONE_HALF_FT = 500


def _e_parameter(hws: float, vws: float) -> float:
    """E-Shear (Dutton) parameter ``E = (5·HWS + VWS² + 42) / 4``.

    HWS in m/s per 100 km, VWS in m/s per km (Dutton 1980). Single definition of the formula so it
    can be value-tested directly (see tests/test_e_shear.py).
    """
    return (5.0 * hws + vws * vws + 42.0) / 4.0


def _classify_e_risk(e_val: float) -> CATRiskLevel:
    if e_val >= _E_SEVERE:
        return CATRiskLevel.SEVERE
    if e_val >= _E_MODERATE:
        return CATRiskLevel.MODERATE
    if e_val >= _E_LIGHT:
        return CATRiskLevel.LIGHT
    return CATRiskLevel.NONE


def _wind_to_uv(speed_kt: float, direction_deg: float) -> tuple[float, float]:
    """Convert wind speed/direction to U/V components in m/s."""
    speed_ms = speed_kt * _KT_TO_MS
    rad = math.radians(direction_deg)
    u = -speed_ms * math.sin(rad)
    v = -speed_ms * math.cos(rad)
    return u, v


def compute_e_shear_per_sounding(
    levels: list[DerivedLevel],
    hws_at_level: dict[int, float] | None = None,
) -> list[CATRiskLayer]:
    """Compute E-Shear turbulence layers for a single sounding.

    Args:
        levels: Derived levels with wind and altitude data.
        hws_at_level: Pre-computed horizontal wind shear per pressure level
            (from adjacent route points). If None, HWS is assumed 0.

    Returns:
        List of CATRiskLayer with E-Shear risk classification.
    """
    if len(levels) < 2:
        return []

    # Compute VWS between adjacent levels and E parameter per level. Each
    # risk level keeps its index in *levels*; *calm_idx* records the levels
    # where E was computed and came out NONE, which is what splits a layer
    # (#861). Levels skipped for missing data are in neither.
    e_levels: list[tuple[int, DerivedLevel, CATRiskLevel, float]] = []
    calm_idx: set[int] = set()

    for i in range(1, len(levels)):
        lv = levels[i]
        prev = levels[i - 1]

        if (lv.altitude_ft is None or prev.altitude_ft is None
                or lv.wind_speed_kt is None or prev.wind_speed_kt is None
                or lv.wind_direction_deg is None or prev.wind_direction_deg is None):
            continue

        dz = (lv.altitude_ft - prev.altitude_ft) * 0.3048  # ft → m
        if dz <= 0:
            continue

        u1, v1 = _wind_to_uv(prev.wind_speed_kt, prev.wind_direction_deg)
        u2, v2 = _wind_to_uv(lv.wind_speed_kt, lv.wind_direction_deg)

        du_dz = (u2 - u1) / dz
        dv_dz = (v2 - v1) / dz

        # VWS: magnitude of vertical wind shear vector, scaled
        vws = math.sqrt(du_dz**2 + dv_dz**2) * _VWS_SCALE

        # HWS from pre-computed horizontal shear (or 0)
        hws = 0.0
        if hws_at_level is not None:
            hws = hws_at_level.get(lv.pressure_hpa, 0.0)

        # E parameter
        e_val = _e_parameter(hws, vws)

        risk = _classify_e_risk(e_val)
        if risk == CATRiskLevel.NONE:
            calm_idx.add(i)
            continue

        e_levels.append((i, lv, risk, e_val))

    return _group_e_shear_levels(e_levels, calm_idx)


def compute_hws_between_points(
    levels_a: list[DerivedLevel],
    levels_b: list[DerivedLevel],
    distance_nm: float,
) -> dict[int, float]:
    """Compute horizontal wind shear between two adjacent route points.

    Returns a dict mapping pressure_hpa → HWS value for matching levels.
    """
    if distance_nm <= 0:
        return {}

    distance_m = distance_nm * 1852.0

    # Index levels_b by pressure for fast lookup
    b_by_pressure: dict[int, DerivedLevel] = {
        lv.pressure_hpa: lv for lv in levels_b
        if lv.wind_speed_kt is not None and lv.wind_direction_deg is not None
    }

    hws: dict[int, float] = {}
    for lv_a in levels_a:
        if (lv_a.wind_speed_kt is None or lv_a.wind_direction_deg is None):
            continue
        lv_b = b_by_pressure.get(lv_a.pressure_hpa)
        if lv_b is None:
            continue

        ua, va = _wind_to_uv(lv_a.wind_speed_kt, lv_a.wind_direction_deg)
        ub, vb = _wind_to_uv(lv_b.wind_speed_kt, lv_b.wind_direction_deg)

        du_dx = (ub - ua) / distance_m
        dv_dx = (vb - va) / distance_m

        hws[lv_a.pressure_hpa] = math.sqrt(du_dx**2 + dv_dx**2) * _HWS_SCALE

    return hws


def _group_e_shear_levels(
    e_levels: list[tuple[int, DerivedLevel, CATRiskLevel, float]],
    calm_idx: set[int],
) -> list[CATRiskLayer]:
    """Group adjacent E-Shear levels into risk layers, split by severity.

    *e_levels* carry their index in the sounding the caller iterated, and
    *calm_idx* the indices where E was computed and came out NONE. Two risk
    levels merge iff no calm level lies between them in the sounding, within
    the ``ZONE_MAX_NATIVE_GAP_HPA`` sanity cap (#861, mirroring the icing
    rule of #835). The model's level spacing is not a reason to split: on
    Open-Meteo's 13-level ECMWF table 850 and 700 hPa are neighbours 150 hPa
    apart, and the old fixed 100 hPa gap put a clear hole at FL080 inside one
    shear layer. Conversely, on a dense table a measured calm level between
    two risk levels now splits them even when they are close in pressure.

    *Missing* levels bridge: a level skipped for no wind or no altitude (and
    the level above it, whose shear needs it) is unknown, not calm, and
    unknown must not read as a smooth gap inside a turbulence layer
    (#391/#393). The cap bounds how far such a bridge can reach.

    After adjacency grouping, each group is split into sub-layers by
    severity tier so that each layer's risk accurately reflects its altitude
    range.
    """
    if not e_levels:
        return []

    def _adjacent(prev_i: int, prev_lv: DerivedLevel, this_i: int, this_lv: DerivedLevel) -> bool:
        if any(j in calm_idx for j in range(prev_i + 1, this_i)):
            return False
        return abs(prev_lv.pressure_hpa - this_lv.pressure_hpa) <= ZONE_MAX_NATIVE_GAP_HPA

    groups: list[list[tuple[DerivedLevel, CATRiskLevel, float]]] = []
    prev_i, first_lv, first_risk, first_e = e_levels[0]
    current: list[tuple[DerivedLevel, CATRiskLevel, float]] = [(first_lv, first_risk, first_e)]

    for this_i, lv, risk, e_val in e_levels[1:]:
        if _adjacent(prev_i, current[-1][0], this_i, lv):
            current.append((lv, risk, e_val))
        else:
            groups.append(current)
            current = [(lv, risk, e_val)]
        prev_i = this_i
    groups.append(current)

    # Split each adjacency group into sub-layers by severity tier
    layers: list[CATRiskLayer] = []
    for group in groups:
        layers.extend(_split_e_shear_by_severity(group))

    return layers


def _split_e_shear_by_severity(
    items: list[tuple[DerivedLevel, CATRiskLevel, float]],
) -> list[CATRiskLayer]:
    """Split a group of adjacent levels into sub-layers by severity tier."""
    result: list[CATRiskLayer] = []
    run: list[tuple[DerivedLevel, CATRiskLevel, float]] = [items[0]]

    for item in items[1:]:
        if item[1] == run[-1][1]:
            run.append(item)
        else:
            result.append(_build_e_shear_layer(run))
            run = [item]

    result.append(_build_e_shear_layer(run))
    return result


def _build_e_shear_layer(
    items: list[tuple[DerivedLevel, CATRiskLevel, float]],
) -> CATRiskLayer:
    """Build a CATRiskLayer from grouped E-Shear levels of same severity."""
    risk = items[0][1]

    altitudes = [lv.altitude_ft for lv, _, _ in items if lv.altitude_ft is not None]
    base_ft = min(altitudes)
    top_ft = max(altitudes)

    # Expand thin zones
    if top_ft - base_ft < 2 * _MIN_ZONE_HALF_FT:
        mid = (top_ft + base_ft) / 2
        base_ft = mid - _MIN_ZONE_HALF_FT
        top_ft = mid + _MIN_ZONE_HALF_FT

    return CATRiskLayer(
        base_ft=round(base_ft),
        top_ft=round(top_ft),
        base_pressure_hpa=items[0][0].pressure_hpa,
        top_pressure_hpa=items[-1][0].pressure_hpa,
        risk=risk,
    )
