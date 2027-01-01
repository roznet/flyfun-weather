"""UKV cloud above 6 km AGL no longer reads as clear (#1175 item 5).

UKV's cloud fraction stops at 6000 m AGL (§72), so the pressure levels above
carry none. ``build_nwp_cloud_layers_from_fraction`` treats a missing fraction
as a clear gap, which made high cloud vanish from the NWP layers. Above the
highest level with a fraction, the RH (DD) layers now stand in.
"""

from weatherbrief.analysis.sounding.clouds import build_nwp_cloud_layers
from weatherbrief.models import CloudCoverage, EnhancedCloudLayer, PressureLevelData

# (hPa, gph m): a standard-ish column.
_COLUMN = [(1000, 110), (925, 760), (850, 1460), (700, 3010), (600, 4200),
           (500, 5570), (400, 7180), (300, 9160), (250, 10360), (200, 11790)]


def _levels(caf_by_p: dict[int, float], top_caf_hpa: int) -> list[PressureLevelData]:
    return [
        PressureLevelData(
            pressure_hpa=p, temperature_c=15 - gh * 0.0065, geopotential_height_m=gh,
            cloud_area_fraction_pct=(caf_by_p.get(p, 0.0) if p >= top_caf_hpa else None),
        )
        for p, gh in _COLUMN
    ]


def _dd(base_ft: float, top_ft: float) -> EnhancedCloudLayer:
    return EnhancedCloudLayer(
        base_ft=base_ft, top_ft=top_ft, thickness_ft=top_ft - base_ft,
        coverage=CloudCoverage.BKN, mean_dewpoint_depression_c=1.0,
    )


def test_dd_layers_fill_the_column_above_the_fraction_top():
    levels = _levels({850: 90.0}, top_caf_hpa=500)  # UKV-like: nothing above 500
    high = _dd(26000, 32000)
    layers = build_nwp_cloud_layers(None, pressure_levels=levels, dd_cloud_layers=[high])
    assert layers is not None
    assert [cl.source for cl in layers] == ["nwp_3d", "dd"]
    assert layers[-1].base_ft == 26000 and layers[-1].top_ft == 32000


def test_dd_layer_straddling_the_top_is_clipped_to_it():
    levels = _levels({}, top_caf_hpa=500)
    cap_ft = round(5570 * 3.28084)
    layers = build_nwp_cloud_layers(
        None, pressure_levels=levels, dd_cloud_layers=[_dd(12000, 24000)])
    assert layers is not None and len(layers) == 1
    assert layers[0].source == "dd"
    assert layers[0].base_ft == cap_ft
    assert layers[0].top_ft == 24000


def test_dd_layer_below_the_top_is_not_added():
    # Below the fraction top the model answered (clear); DD does not override it.
    levels = _levels({}, top_caf_hpa=500)
    layers = build_nwp_cloud_layers(
        None, pressure_levels=levels, dd_cloud_layers=[_dd(6000, 9000)])
    assert layers == []


def test_full_column_fraction_is_unchanged():
    # ECMWF/ICON: fraction at every level, DD never consulted.
    levels = _levels({850: 90.0}, top_caf_hpa=200)
    with_dd = build_nwp_cloud_layers(
        None, pressure_levels=levels, dd_cloud_layers=[_dd(26000, 32000)])
    without = build_nwp_cloud_layers(None, pressure_levels=levels)
    assert with_dd == without
    assert all(cl.source == "nwp_3d" for cl in with_dd)


def test_without_dd_layers_behaviour_is_as_before():
    levels = _levels({850: 90.0}, top_caf_hpa=500)
    layers = build_nwp_cloud_layers(None, pressure_levels=levels)
    assert [cl.source for cl in layers] == ["nwp_3d"]


def test_single_top_level_without_fraction_gets_the_stand_in_only_there():
    # Any model (a partial ECMWF/ICON run included): one missing top level takes
    # the DD layer above the last answer, never below it.
    levels = _levels({}, top_caf_hpa=250)
    layers = build_nwp_cloud_layers(
        None, pressure_levels=levels, dd_cloud_layers=[_dd(26000, 30000), _dd(35000, 38000)])
    assert [(cl.source, cl.base_ft) for cl in layers] == [("dd", 35000)]
