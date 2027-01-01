"""Tests for the E-Shear turbulence index — unit calibration and grouping.

E = (5·HWS + VWS² + 42)/4 is Dutton (1980), 1.25·S_H + 0.25·S_V² + 10.5, with
VWS in m/s per km and HWS in m/s per 100 km (KNMI TR-244 eq. 4.34). These tests
pin the unit conversions so a scale-factor regression cannot silently shift the
severity thresholds (#1175 item 8: §8(b) had moved them to kt units).
"""

from __future__ import annotations

import pytest

from weatherbrief.analysis.sounding.e_shear import (
    _E_LIGHT,
    _E_MODERATE,
    _E_SEVERE,
    _HWS_SCALE,
    _MS_TO_KT,
    _VWS_SCALE,
    _classify_e_risk,
    _e_parameter,
    compute_e_shear_per_sounding,
    compute_hws_between_points,
)
from weatherbrief.models import CATRiskLevel, DerivedLevel

# Independent unit-conversion oracle (does NOT use the module's own constants).
# 1 knot = 1 nm/hr = 1852 m / 3600 s, so 1 m/s = 3600/1852 kt.
_KT_PER_MS = 3600.0 / 1852.0          # ≈ 1.943844


def _lv(pressure_hpa: int, altitude_ft: float, speed_kt: float,
        direction_deg: float = 360.0) -> DerivedLevel:
    return DerivedLevel(
        pressure_hpa=pressure_hpa, altitude_ft=altitude_ft,
        wind_speed_kt=speed_kt, wind_direction_deg=direction_deg,
    )


def _vws_si(delta_kt: float, over_ft: float) -> float:
    """Oracle: a wind change of delta_kt over over_ft, in m/s per km."""
    return (delta_kt / _KT_PER_MS) / (over_ft * 0.3048 / 1000.0)


def test_vws_units_10kt_per_1000ft_is_moderate():
    """The issue's example: Δ10 kt over 1000 ft = 16.9 m/s/km → E ≈ 82 → MODERATE."""
    vws = _vws_si(10.0, 1000.0)
    assert (vws * vws + 42) / 4 == pytest.approx(81.7, abs=0.1)
    layers = compute_e_shear_per_sounding([_lv(900, 3000, 0.0), _lv(875, 4000, 10.0)])
    assert len(layers) == 1
    assert layers[0].risk == CATRiskLevel.MODERATE


def test_vws_units_5kt_per_1000ft_is_none():
    """Δ5 kt over 1000 ft = 8.4 m/s/km → E ≈ 28 < 40 → no layer."""
    assert compute_e_shear_per_sounding([_lv(900, 3000, 0.0), _lv(875, 4000, 5.0)]) == []


def test_vws_units_7kt_per_1000ft_is_light():
    """Δ7 kt over 1000 ft = 11.8 m/s/km → E ≈ 45 → LIGHT."""
    layers = compute_e_shear_per_sounding([_lv(900, 3000, 0.0), _lv(875, 4000, 7.0)])
    assert len(layers) == 1
    assert layers[0].risk == CATRiskLevel.LIGHT


def test_vws_units_15kt_per_1000ft_is_severe():
    """Δ15 kt over 1000 ft = 25.3 m/s/km → E ≈ 171 ≥ 160 → SEVERE."""
    layers = compute_e_shear_per_sounding([_lv(900, 3000, 0.0), _lv(875, 4000, 15.0)])
    assert len(layers) == 1
    assert layers[0].risk == CATRiskLevel.SEVERE


def test_hws_units_ms_per_100km():
    """Δ36 kt (18.5 m/s) over 100 nm (185.2 km) → HWS = 10 m/s per 100 km."""
    a = [_lv(700, 10000, 0.0)]
    b = [_lv(700, 10000, 36.0)]
    hws = compute_hws_between_points(a, b, distance_nm=100.0)
    assert hws[700] == pytest.approx(10.0, rel=0.01)


def test_hws_contributes_to_e():
    """HWS-only: E = (5·HWS + 42)/4 → HWS 30 → E = 48 → LIGHT."""
    # Two identical-wind levels (zero VWS), HWS injected externally.
    levels = [_lv(900, 3000, 10.0), _lv(875, 4000, 10.0)]
    layers = compute_e_shear_per_sounding(levels, hws_at_level={875: 30.0})
    assert len(layers) == 1
    assert layers[0].risk == CATRiskLevel.LIGHT


# --- Scale factors are exact unit conversions (independent oracle) ---


def test_ms_to_kt_constant_is_exact_knot_definition():
    """_MS_TO_KT must equal 3600/1852 (knot = 1852 m per 3600 s)."""
    assert _MS_TO_KT == pytest.approx(_KT_PER_MS, rel=1e-5)


def test_scales_are_dutton_si_units():
    """(m/s)/m → m/s per km and m/s per 100 km."""
    assert _VWS_SCALE == 1_000.0
    assert _HWS_SCALE == 100_000.0


# --- E parameter is the exact Dutton formula (exact float, not just tier) ---


def test_e_parameter_exact_values():
    """E = (5·HWS + VWS² + 42)/4, evaluated exactly."""
    assert _e_parameter(0.0, 20.0) == pytest.approx(110.5)   # (400+42)/4
    assert _e_parameter(0.0, 10.0) == pytest.approx(35.5)    # (100+42)/4
    assert _e_parameter(0.0, 25.0) == pytest.approx(166.75)  # (625+42)/4
    assert _e_parameter(30.0, 0.0) == pytest.approx(48.0)    # (150+42)/4


def test_e_risk_thresholds_pinned():
    """Severity boundaries sit exactly on the documented E cutoffs (40/80/160)."""
    assert _classify_e_risk(39.99) == CATRiskLevel.NONE
    assert _classify_e_risk(40.0) == CATRiskLevel.LIGHT
    assert _classify_e_risk(_E_MODERATE) == CATRiskLevel.MODERATE
    assert _classify_e_risk(_E_SEVERE) == CATRiskLevel.SEVERE
    assert _E_LIGHT == 40.0
    assert _E_MODERATE == 80.0
    assert _E_SEVERE == 160.0


# --- Layer grouping: native-table adjacency, not a fixed hPa gap (#861) ---


def _lv_missing_wind(pressure_hpa: int, altitude_ft: float) -> DerivedLevel:
    return DerivedLevel(pressure_hpa=pressure_hpa, altitude_ft=altitude_ft)


def test_coarse_table_neighbours_150_hpa_apart_form_one_layer():
    """Open-Meteo ECMWF 13-level table: 850 → 700 hPa are neighbours 150 hPa
    apart. Shear risk at both is one layer, not two with a hole at FL080."""
    levels = [
        _lv(925, 2500, 0.0),
        _lv(850, 5000, 25.0),    # Δ25 kt / 2500 ft = 10 kt/1000ft → MODERATE
        _lv(700, 10000, 75.0),   # Δ50 kt / 5000 ft = 10 kt/1000ft → MODERATE
    ]
    layers = compute_e_shear_per_sounding(levels)
    assert len(layers) == 1
    assert layers[0].risk == CATRiskLevel.MODERATE
    assert (layers[0].base_ft, layers[0].top_ft) == (5000, 10000)
    assert (layers[0].base_pressure_hpa, layers[0].top_pressure_hpa) == (850, 700)


def test_fine_table_measured_calm_level_splits_the_layer():
    """Dense 25 hPa table: risk / NONE / risk on consecutive levels is two
    layers. The old 100 hPa rule merged 400 and 350 (Δp 50) over the calm 375."""
    levels = [
        _lv(425, 20000, 0.0),
        _lv(400, 21000, 10.0),   # MODERATE
        _lv(375, 22000, 10.0),   # zero shear → E 10.5 → NONE, measured calm
        _lv(350, 23000, 20.0),   # MODERATE
    ]
    layers = compute_e_shear_per_sounding(levels)
    assert len(layers) == 2
    assert [(lay.base_pressure_hpa, lay.top_pressure_hpa) for lay in layers] == [
        (400, 400), (350, 350),
    ]


def test_missing_wind_level_bridges_the_layer():
    """A level with no wind is unknown, not calm: it and the level above it
    (whose shear needs it) get no E, and the layer continues across them."""
    levels = [
        _lv(900, 3200, 0.0),
        _lv(850, 5000, 18.0),               # 10 kt/1000ft → MODERATE
        _lv_missing_wind(800, 6500),        # no wind → skipped
        _lv(750, 8000, 18.0),               # prev has no wind → skipped
        _lv(700, 10000, 38.0),              # 10 kt/1000ft → MODERATE
    ]
    layers = compute_e_shear_per_sounding(levels)
    assert len(layers) == 1
    assert (layers[0].base_pressure_hpa, layers[0].top_pressure_hpa) == (850, 700)


def test_missing_wind_bridge_is_capped_at_the_native_gap():
    """A bridge over missing levels stops at the 200 hPa sanity cap."""
    levels = [
        _lv(900, 3200, 0.0),
        _lv(850, 5000, 18.0),               # MODERATE
        _lv_missing_wind(700, 10000),
        _lv(600, 14000, 18.0),              # prev has no wind → skipped
        _lv(500, 18000, 58.0),              # 10 kt/1000ft → MODERATE, 350 hPa above 850
    ]
    layers = compute_e_shear_per_sounding(levels)
    assert len(layers) == 2
