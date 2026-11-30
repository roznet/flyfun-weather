"""IAR, ice accretion rate (#1051, meteorology-decisions §94).

Hand values: the Finstad et al. (1988) fit for a 3-inch cylinder, and the
thickness rate α1 · LWC · V / ρ_ice worked out by hand.
"""

import pytest

from weatherbrief.analysis.sounding import iar
from weatherbrief.analysis.sounding.iar import (
    accretion_rate_mm_h,
    assess_iar_zones,
    collision_efficiency,
    iar_to_risk,
)
from weatherbrief.models import DerivedLevel, EnhancedCloudLayer, IcingRisk

# ── collision efficiency ─────────────────────────────────────────────


def test_collision_efficiency_reference_point():
    # 20 µm, 60 m/s, 7.6 cm, -10 °C, 700 hPa: K ≈ 3.3, α1 ≈ 0.40 on the
    # Finstad curves (Makkonen 2000 Fig. 2 reads 0.4 at K ≈ 3).
    assert collision_efficiency(20.0, 60.0, 0.076, -10.0, 700.0) == pytest.approx(0.40, abs=0.02)


def test_collision_efficiency_grows_with_drop_size_and_speed():
    base = collision_efficiency(15.0, 60.0, 0.0762, -10.0, 700.0)
    assert collision_efficiency(25.0, 60.0, 0.0762, -10.0, 700.0) > base
    assert collision_efficiency(15.0, 100.0, 0.0762, -10.0, 700.0) > base
    assert collision_efficiency(15.0, 60.0, 0.20, -10.0, 700.0) < base  # blunter edge catches less


def test_collision_efficiency_bounds():
    assert collision_efficiency(2.0, 30.0, 0.0762, -10.0, 700.0) == 0.0  # K below the fit: drops follow the air
    assert collision_efficiency(0.0, 60.0, 0.0762, -10.0, 700.0) == 0.0
    assert collision_efficiency(20.0, 0.0, 0.0762, -10.0, 700.0) == 0.0
    big = collision_efficiency(200.0, 150.0, 0.01, -10.0, 700.0)
    assert 0.9 < big <= 1.0


# ── rate and grade ───────────────────────────────────────────────────


def test_rate_is_alpha_lwc_v_over_ice_density():
    v = 140.0 * 0.514444
    alpha = collision_efficiency(20.0, v, 0.0762, -10.0, 700.0)
    expected = alpha * 0.2e-3 * v / 880.0 * 1000.0 * 3600.0
    assert accretion_rate_mm_h(0.2, -10.0, 700.0) == pytest.approx(expected)
    # About 26 mm/h: just over 1 in/h, so moderate.
    assert 24.0 < expected < 28.0


def test_rate_is_linear_in_lwc_and_zero_without_supercooled_water():
    assert accretion_rate_mm_h(0.4, -10.0, 700.0) == pytest.approx(2 * accretion_rate_mm_h(0.2, -10.0, 700.0))
    assert accretion_rate_mm_h(0.0, -10.0, 700.0) == 0.0
    assert accretion_rate_mm_h(0.2, 0.0, 700.0) == 0.0
    assert accretion_rate_mm_h(0.2, 2.0, 800.0) == 0.0


def test_faster_aircraft_ices_faster():
    assert accretion_rate_mm_h(0.2, -10.0, 700.0, tas_kt=250.0) > accretion_rate_mm_h(0.2, -10.0, 700.0)


@pytest.mark.parametrize("rate, risk", [
    (0.0, IcingRisk.NONE), (0.99, IcingRisk.NONE),
    (1.0, IcingRisk.LIGHT), (6.35, IcingRisk.LIGHT), (25.39, IcingRisk.LIGHT),
    (25.4, IcingRisk.MODERATE), (76.19, IcingRisk.MODERATE),
    (76.2, IcingRisk.SEVERE), (200.0, IcingRisk.SEVERE),
])
def test_grade_thresholds(rate, risk):
    assert iar_to_risk(rate) == risk


def test_thresholds_are_the_intensity_scale():
    assert iar.IAR_LIGHT_MM_H == pytest.approx(6.35)
    assert iar.IAR_MODERATE_MM_H == pytest.approx(25.4)
    assert iar.IAR_SEVERE_MM_H == pytest.approx(76.2)


# ── zones ────────────────────────────────────────────────────────────


def _lv(p, alt, t, lwc):
    return DerivedLevel(pressure_hpa=p, altitude_ft=alt, temperature_c=t, dewpoint_c=t - 0.3,
                        relative_humidity_pct=98.0, cloud_liquid_water_g_m3=lwc)


def _cloud(base, top):
    return EnhancedCloudLayer(base_ft=base, top_ft=top)


def _column(lwc=0.3):
    return [
        _lv(900, 3000.0, 2.0, lwc),     # above freezing: no score
        _lv(850, 4800.0, -3.0, lwc),
        _lv(800, 6400.0, -6.0, lwc),
        _lv(700, 9900.0, -11.0, 0.05),
        _lv(600, 13800.0, -18.0, 0.0),  # no liquid
        _lv(500, 18300.0, -28.0, lwc),  # too cold
    ]


def test_zone_in_cloud_with_liquid():
    levels = _column()
    zones = assess_iar_zones(levels, [_cloud(2000.0, 20000.0)])
    assert len(zones) == 1
    z = zones[0]
    assert z.risk == IcingRisk.MODERATE
    assert z.base_pressure_hpa == 850 and z.top_pressure_hpa == 700
    assert z.max_rate_mm_h == pytest.approx(
        max(accretion_rate_mm_h(0.3, -3.0, 850.0), accretion_rate_mm_h(0.3, -6.0, 800.0)), abs=0.01)
    # Stored on gated levels only: not above 0 C, without liquid, or below -25 C.
    assert [lv.iar_mm_h is not None for lv in levels] == [False, True, True, True, False, False]


def test_out_of_cloud_levels_not_scored():
    levels = _column()
    assert assess_iar_zones(levels, [_cloud(9000.0, 11000.0)])[0].risk == IcingRisk.LIGHT
    assert assess_iar_zones(_column(), []) == []


def test_nwp_layers_win_over_dd_and_dd_is_the_fallback():
    cloud = [_cloud(2000.0, 20000.0)]
    assert assess_iar_zones(_column(), [], dd_cloud_layers=cloud) == []      # model has an envelope: none here
    assert assess_iar_zones(_column(), None, dd_cloud_layers=cloud) != []    # no envelope: DD layers


def test_levels_without_lwc_are_skipped():
    levels = [_lv(800, 6400.0, -6.0, None)]
    assert assess_iar_zones(levels, [_cloud(2000.0, 20000.0)]) == []
    assert levels[0].iar_mm_h is None


def test_trace_rate_is_none_and_makes_no_zone():
    levels = [_lv(800, 6400.0, -6.0, 0.005)]
    assert assess_iar_zones(levels, [_cloud(2000.0, 20000.0)]) == []
    assert 0 < levels[0].iar_mm_h < iar.IAR_TRACE_MM_H



def test_zones_regrade_at_another_speed():
    slow = assess_iar_zones(_column(), [_cloud(2000.0, 20000.0)], tas_kt=90.0)
    fast = assess_iar_zones(_column(), [_cloud(2000.0, 20000.0)], tas_kt=280.0)
    assert slow[0].risk == IcingRisk.LIGHT and fast[0].risk == IcingRisk.SEVERE
    assert fast[0].max_rate_mm_h > 2 * slow[0].max_rate_mm_h
