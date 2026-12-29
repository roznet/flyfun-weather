"""Icing in the corridor across the route (#1137).

Pins the issue's "done when" points that can run here: the route's own
sample gives exactly the route's icing for both methods, advisories are the
same with and without corridor data, and moderate icing in one sample of
fifteen stays visible.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pytest

from weatherbrief.analysis import cloud_corridor as cc
from weatherbrief.analysis import corridor_icing as ci
from weatherbrief.analysis.cloud_corridor import (
    MISSING,
    CorridorCollector,
    corridor_geometry,
    load_corridor,
    pack_samples,
    reduce_corridor,
)
from weatherbrief.analysis.sounding import analyze_sounding
from weatherbrief.models import HourlyForecast, RoutePoint
from weatherbrief.models.analysis import IcingRisk, PressureLevelData

T0 = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
LEVELS = list(range(1000, 275, -25))  # ECMWF-like 25 hPa levels


def _isa_height_m(p: float) -> float:
    return 44330.8 * (1 - (p / 1013.25) ** 0.190263)


def _column(*, cloud=(900, 600), clw=2e-4, ice=2e-5, cover=90.0, t_sfc=4.0, rh_cloud=99.0,
            omega=-0.4) -> list[PressureLevelData]:
    """A winter column: 0 C near 2,500 ft, a supercooled deck between ``cloud``."""
    out = []
    for p in LEVELS:
        h = _isa_height_m(p)
        t = t_sfc - 6.5 * h / 1000.0
        in_cloud = cloud[1] <= p <= cloud[0]
        out.append(PressureLevelData(
            pressure_hpa=p, geopotential_height_m=h, temperature_c=t,
            relative_humidity_pct=rh_cloud if in_cloud else 55.0,
            wind_speed_kt=25.0, wind_direction_deg=260.0,
            vertical_velocity_pa_s=omega if in_cloud else 0.0,
            cloud_liquid_water_kg_kg=clw if in_cloud else 0.0,
            ice_mixing_ratio_kg_kg=ice if in_cloud else 0.0,
            cloud_area_fraction_pct=cover if in_cloud else 0.0,
        ))
    return out


def _hourly(levels, t=T0) -> HourlyForecast:
    return HourlyForecast(time=t, pressure_levels=levels, cape_jkg=0.0,
                          surface_pressure_hpa=1010.0)


def _zones_key(zones):
    return [(z.base_ft, z.top_ft, z.base_pressure_hpa, z.top_pressure_hpa, z.risk) for z in zones]


# --- The route's own sample gives exactly the route's icing ---------------------

COLUMNS = [
    dict(),
    dict(cloud=(950, 700), clw=5e-4, cover=100.0),
    dict(cloud=(850, 500), clw=5e-5, ice=3e-4, cover=60.0),
    dict(cloud=(800, 775), clw=3e-4, cover=40.0, t_sfc=10.0),
    dict(cloud=(1000, 300), clw=1e-4, cover=95.0, omega=0.2),
]


@pytest.mark.parametrize("enhance", [False, True])
@pytest.mark.parametrize("kw", COLUMNS)
def test_route_sample_is_exactly_route_icing(kw, enhance):
    levels = _column(**kw)
    hourly = _hourly(levels)
    route = analyze_sounding(levels, hourly, icing_severity_enhance=enhance, model_key="ecmwf")
    og, sf = ci.sample_icing(levels, hourly, route, on_route=True, icing_severity_enhance=enhance)
    assert _zones_key(og) == _zones_key(route.icing_ogimet_nwp_zones)
    assert _zones_key(sf) == _zones_key(route.sfip_zones)
    assert [z.model_dump() for z in og] == [z.model_dump() for z in route.icing_ogimet_nwp_zones]
    assert [z.model_dump() for z in sf] == [z.model_dump() for z in route.sfip_zones]


@pytest.mark.parametrize("enhance", [False, True])
def test_columns_together_match_one_at_a_time(enhance):
    """The wet bulb and RH of all samples go through MetPy in one call: each
    column must come out as if analysed alone, whatever its neighbours."""
    columns = [_column(**kw) for kw in COLUMNS]
    columns.insert(2, columns[0][:2])  # too few levels: None, and no shift of the others
    columns.append(columns[1][::2])  # another level count
    route = analyze_sounding(columns[0], _hourly(columns[0]), model_key="ecmwf")
    kw = dict(on_route=False, icing_severity_enhance=enhance)
    together = ci.samples_icing(columns, _hourly(columns[0]), route, **kw)
    alone = [ci.sample_icing(c, _hourly(columns[0]), route, **kw) for c in columns]
    assert together == alone
    assert together[2] is None
    assert any(og and sf for og, sf in (t for t in together if t is not None))


def test_batch_fills_what_the_full_pass_fills():
    """RH and wet bulb equal the route's own ``compute_derived_levels_extended``."""
    from weatherbrief.analysis.sounding.prepare import prepare_profile
    from weatherbrief.analysis.sounding.thermodynamics import (
        compute_derived_levels,
        compute_derived_levels_core,
        enrich_icing_levels_batch,
    )

    profiles = [prepare_profile(c, _hourly(c)) for c in (_column(**kw) for kw in COLUMNS)]
    batch = [(p, compute_derived_levels_core(p)) for p in profiles]
    enrich_icing_levels_batch(batch)
    for p, levels in batch:
        full = compute_derived_levels(p)
        for field in ("wet_bulb_c", "relative_humidity_pct", "omega_pa_s"):
            assert [getattr(lv, field) for lv in levels] == [getattr(lv, field) for lv in full]


def test_icing_type_tie_goes_to_the_lowest_level():
    levels = _column(cloud=(900, 875))
    route = analyze_sounding(levels, _hourly(levels), model_key="ecmwf")

    def zone(p, kind):
        return SimpleNamespace(base_pressure_hpa=p, top_pressure_hpa=p, risk="light", icing_type=kind)

    for low, high in (("mixed", "clear"), ("clear", "mixed"), ("rime", "clear")):
        [band] = ci.build_corridor_icing(
            route.derived_levels, [zone(900, low), zone(875, high)], [], 1)
        assert band.icing_type.value == low


@pytest.mark.parametrize("kw", COLUMNS)
def test_route_only_bands_are_the_route_zones(kw):
    """With no sample known, the corridor bands are the route's zones."""
    levels = _column(**kw)
    route = analyze_sounding(levels, _hourly(levels), model_key="ecmwf")
    for zones in (route.icing_ogimet_nwp_zones, route.sfip_zones):
        bands = ci.build_corridor_icing(route.derived_levels, zones, [(None, set())] * 14, 15)
        assert [(b.base_ft, b.top_ft, b.base_pressure_hpa, b.top_pressure_hpa, b.risk) for b in bands] \
            == _zones_key(zones)
        assert all(b.light_share_pct is None and b.shade == 1.0 for b in bands)


def test_test_columns_do_ice():
    """Guard: the columns above produce icing in both methods, or the parity
    tests prove nothing."""
    for kw in COLUMNS[:3]:
        route = analyze_sounding(_column(**kw), _hourly(_column(**kw)), model_key="ecmwf")
        assert route.icing_ogimet_nwp_zones and route.sfip_zones


# --- Reduction ------------------------------------------------------------------

def _route_and_levels():
    levels = _column(cloud=(900, 800), clw=3e-5, cover=30.0)
    route = analyze_sounding(levels, _hourly(levels), model_key="ecmwf")
    return levels, route


def test_moderate_in_one_sample_of_fifteen_stays_visible():
    levels, route = _route_and_levels()
    # One sample with a dense supercooled deck at the same levels.
    dense = _column(cloud=(900, 800), clw=6e-4, cover=100.0)
    zones = analyze_sounding(dense, _hourly(dense), model_key="ecmwf").icing_ogimet_nwp_zones
    assert any(z.risk == IcingRisk.MODERATE for z in zones) or any(z.risk == IcingRisk.SEVERE for z in zones)
    known = {lv.pressure_hpa for lv in levels}
    clear = ([], known)
    results = [(zones, known)] + [clear] * 13
    bands = ci.build_corridor_icing(route.derived_levels, route.icing_ogimet_nwp_zones, results, 15)
    worst = max(bands, key=lambda b: ci._rank(b.risk))
    assert ci._rank(worst.risk) >= 2
    assert worst.moderate_share_pct == pytest.approx(100 / 15, abs=0.1)
    assert worst.shade >= ci.GRADED_FLOOR_MODERATE


def test_unknown_samples_are_not_clear():
    levels, route = _route_and_levels()
    dense = _column(cloud=(900, 800), clw=6e-4, cover=100.0)
    zones = analyze_sounding(dense, _hourly(dense), model_key="ecmwf").icing_ogimet_nwp_zones
    known = {lv.pressure_hpa for lv in levels}
    # 1 icing sample known, 13 unknown: worst counts it, shares are unknown.
    results = [(zones, known)] + [(None, set())] * 13
    bands = ci.build_corridor_icing(route.derived_levels, route.icing_ogimet_nwp_zones, results, 15)
    worst = max(bands, key=lambda b: ci._rank(b.risk))
    assert ci._rank(worst.risk) >= 2
    assert worst.moderate_share_pct is None and worst.shade == 1.0


def test_corridor_never_less_than_route():
    levels, route = _route_and_levels()
    known = {lv.pressure_hpa for lv in levels}
    bands = ci.build_corridor_icing(route.derived_levels, route.icing_ogimet_nwp_zones,
                                    [([], known)] * 14, 15)
    for z in route.icing_ogimet_nwp_zones:
        assert any(b.base_ft <= z.base_ft and b.top_ft >= z.top_ft and ci._rank(b.risk) >= ci._rank(z.risk)
                   for b in bands)
    # The route alone in fifteen: share 1/15.
    assert all(b.light_share_pct == pytest.approx(100 / 15, abs=0.1) for b in bands)


def test_graded_shade():
    assert ci.graded_icing_shade(1, 0.0, 0.0) == ci.GRADED_FLOOR_LIGHT
    assert ci.graded_icing_shade(2, 100.0, 0.0) == ci.GRADED_FLOOR_MODERATE
    assert ci.graded_icing_shade(3, 100.0, 100.0) == 1.0
    assert ci.graded_icing_shade(2, None, None) == 1.0


# --- Storage --------------------------------------------------------------------

def _fields(levels_list: list[list[PressureLevelData]]):
    """Per-sample decoded fields (route units) from columns, one per sample."""
    plev = [lv.pressure_hpa for lv in levels_list[0]]
    out = {k: np.full((len(levels_list), len(plev)), np.nan) for k in cc.SAMPLE_FIELDS}
    for i, col in enumerate(levels_list):
        for j, lv in enumerate(col):
            for k in cc.SAMPLE_FIELDS:
                v = getattr(lv, k)
                if v is not None:
                    out[k][i, j] = v
    return plev, out


def test_pack_samples_keeps_only_where_icing_is_possible():
    col = _column()
    plev, fields = _fields([col])
    smp = pack_samples(plev, fields)
    for j, lv in enumerate(col):
        kept = np.isfinite(smp.temperature_c[0, j])
        cloudy = lv.cloud_area_fraction_pct >= 1 or lv.cloud_liquid_water_kg_kg > 0
        assert kept == (cloudy and lv.temperature_c >= cc.ICING_MIN_TEMP_C)
        assert smp.cover_pct[0, j] != MISSING  # cover always known
    # Unknown sample (no cover): all MISSING.
    fields["cloud_area_fraction_pct"][:] = np.nan
    assert pack_samples(plev, fields) is None


def _store_with_samples(tmp_path, route_pts, columns_per_point, hours=(0,)):
    """A sidecar with icing samples: ``columns_per_point[i]`` is 15 columns."""
    g = corridor_geometry(route_pts)
    col = CorridorCollector(g)
    for h in hours:
        cols = [c for pt in columns_per_point for c in pt]
        plev, fields = _fields(cols)
        st = reduce_corridor(fields["cloud_area_fraction_pct"], g.samples_per_point, plev)
        st.samples = pack_samples(plev, fields)
        col.add("ecmwf", "ecmwf", T0 + timedelta(hours=h), st)
    col.save(tmp_path)
    return load_corridor(tmp_path)


def _route(n):
    return [RoutePoint(lat=50.0, lon=2.0 + 0.26 * i, distance_from_origin_nm=10.0 * i) for i in range(n)]


def test_sidecar_round_trip_and_version(tmp_path):
    route_col = _column(cloud=(900, 800), clw=3e-5, cover=30.0)
    dense = _column(cloud=(900, 800), clw=6e-4, cover=100.0)
    store = _store_with_samples(tmp_path, _route(1), [[route_col] * 7 + [route_col] + [dense] + [route_col] * 6])
    assert store.version == 4
    slot = store.slots["ecmwf"]
    assert slot.samples is not None and slot.samples.cover_pct.shape == (1, 1, 15, len(LEVELS))
    # Version 4 (#1138) records which hours and points were sampled.
    assert slot.samples.was_sampled(0, 0) is True
    assert store.info().icing_models == ["ecmwf"]
    # Sample 8 is the dense one.
    lv, known = ci.sample_levels(route_col, slot.samples, 0, 0, 8)
    assert known == set(LEVELS)
    by_p = {x.pressure_hpa: x for x in lv}
    assert by_p[850].cloud_liquid_water_kg_kg == pytest.approx(6e-4, rel=1e-3)
    assert by_p[850].cloud_area_fraction_pct == 100.0


def test_version_2_sidecar_has_no_icing(tmp_path):
    g = corridor_geometry(_route(1))
    col = CorridorCollector(g)
    st = reduce_corridor(np.full((15, 1), 50.0), 15, [850])
    col.add("ecmwf", "ecmwf", T0, st)
    col.save(tmp_path)
    store = load_corridor(tmp_path)
    assert store.slots["ecmwf"].samples is None and store.info().icing_models == []


def test_point_corridor_icing_end_to_end(tmp_path):
    route_col = _column(cloud=(900, 800), clw=3e-5, cover=30.0)
    dense = _column(cloud=(900, 800), clw=6e-4, cover=100.0)
    store = _store_with_samples(tmp_path, _route(1), [[route_col] * 7 + [route_col] + [dense] + [route_col] * 6])
    hourly = _hourly(route_col)
    route = analyze_sounding(route_col, hourly, model_key="ecmwf")
    out = ci.point_corridor_icing(store, 0, {"ecmwf": hourly}, {"ecmwf": route})
    og = out["ecmwf"].ogimet_nwp
    worst = max(og, key=lambda b: ci._rank(b.risk))
    route_worst = max(ci._rank(z.risk) for z in route.icing_ogimet_nwp_zones)
    assert ci._rank(worst.risk) >= 2 > route_worst
    assert worst.moderate_share_pct == pytest.approx(100 / 15, abs=0.1)
    assert out["ecmwf"].sfip  # SFIP bands too


def test_analysis_advisories_identical_with_corridor_icing(monkeypatch, tmp_path):
    """Advisories read the soundings: corridor icing must change nothing else."""
    import weatherbrief.analysis.spatial_interpolation as spatial
    import weatherbrief.tasks.analyze as analyze

    monkeypatch.setattr(spatial, "interpolate_all_spatially", lambda cs, rps: None)
    route = _route(3)
    route_col = _column(cloud=(900, 800), clw=3e-5, cover=30.0)
    dense = _column(cloud=(950, 600), clw=6e-4, cover=100.0)

    class _Wf:
        def at_time(self, t):
            return _hourly(route_col, t.replace(minute=0, second=0, microsecond=0))

    sections = [SimpleNamespace(model=SimpleNamespace(value="ecmwf"), point_forecasts=[_Wf() for _ in route])]
    per_point = [[route_col] * 7 + [route_col] + [dense] * 7 for _ in route]
    store = _store_with_samples(tmp_path, route, per_point, hours=(0, 1, 2))

    for enhance in (False, True):
        plain = analyze.analyze_all_route_points(sections, route, T0, 1.0, 6000, 18000,
                                                 icing_severity_enhance=enhance)
        with_c = analyze.analyze_all_route_points(sections, route, T0, 1.0, 6000, 18000,
                                                  icing_severity_enhance=enhance, corridor=store)
        drop = {"corridor_cloud_layers", "corridor_icing"}
        assert [a.model_dump(exclude=drop) for a in plain] == [a.model_dump(exclude=drop) for a in with_c]
        assert all(a.corridor_icing == {} for a in plain)
        assert all(a.corridor_icing.get("ecmwf") for a in with_c)


def test_size_estimate_per_point_hour(tmp_path):
    """Order of magnitude for the brief: bytes per point and hour, compressed.

    A deep winter deck on every sample (the worst case for size: every level
    kept). The real figure for a real briefing is measured on the Mac.
    """
    rng = np.random.default_rng(1137)
    pts = 10
    cols = []
    for _ in range(pts * 15):
        c = _column(cloud=(1000, 400), clw=float(rng.uniform(1e-5, 5e-4)),
                    cover=float(rng.uniform(20, 100)), t_sfc=float(rng.uniform(-2, 6)))
        cols.append(c)
    store_dir = tmp_path / "s"
    _store_with_samples(store_dir, _route(pts), [cols[i * 15:(i + 1) * 15] for i in range(pts)])
    size = (store_dir / cc.SIDECAR_FILENAME).stat().st_size
    per_point_hour = size / pts
    # Recorded for the brief; generous bound so the test only catches a blow-up.
    assert per_point_hour < 8_000, per_point_hour
    print(f"corridor sidecar with icing samples: {per_point_hour:.0f} B per point-hour")


def test_samples_kept_only_near_each_points_time(tmp_path):
    """Icing inputs are saved for the hours near when the flight passes."""
    pts = _route(2)
    g = corridor_geometry(pts)
    col = CorridorCollector(g, point_times=[T0, T0 + timedelta(hours=4)])
    c = _column()
    plev, fields = _fields([c] * (2 * 15))
    for h in range(7):
        st = reduce_corridor(fields["cloud_area_fraction_pct"], 15, plev)
        st.samples = pack_samples(plev, fields)
        col.add("ecmwf", "ecmwf", T0 + timedelta(hours=h), st)
    col.save(tmp_path)
    slot = load_corridor(tmp_path).slots["ecmwf"]
    kept = (slot.samples.cover_pct != MISSING).any(axis=(2, 3))  # (hours, points)
    # Within 3 h of each pass (#1138; 2 h before).
    assert kept[:, 0].tolist() == [True, True, True, True, False, False, False]
    assert kept[:, 1].tolist() == [False, True, True, True, True, True, True]
    # The sampled mask (version 4) says the same, also where nothing was cloudy.
    assert slot.samples.sampled.astype(bool).tolist() == kept.tolist()
    # Cloud stats keep every hour for every point.
    assert (slot.max_pct != MISSING).all()


def test_fetch_point_times_linear_in_distance():
    from weatherbrief.tasks.fetch import _corridor_point_times

    times = _corridor_point_times(_route(3), T0, 2.0)
    assert times == [T0, T0 + timedelta(hours=1), T0 + timedelta(hours=2)]
    assert _corridor_point_times(_route(3), None, 2.0) is None
    # No duration: keep every hour rather than only those near the departure.
    assert _corridor_point_times(_route(3), T0, 0.0) is None
    assert _corridor_point_times(_route(3), T0, None) is None


@pytest.mark.parametrize("kw", [dict(t_sfc=25.0, cloud=(950, 850)), dict(cloud=(350, 300)), dict(clw=0.0, ice=0.0)])
def test_skip_shortcut_matches_running_the_methods(tmp_path, kw):
    """A sample the shortcut skips would have no icing anyway."""
    c = _column(**kw)
    store = _store_with_samples(tmp_path, _route(1), [[c] * 15])
    smp = store.slots["ecmwf"].samples
    assert not ci._icing_possible(smp, 0, 0, 3)
    levels, _ = ci.sample_levels(c, smp, 0, 0, 3)
    route = analyze_sounding(c, _hourly(c), model_key="ecmwf")
    og, sf = ci.sample_icing(levels, _hourly(c), route, on_route=False)
    assert og == [] and sf == []
