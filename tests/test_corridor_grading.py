"""Grading en-route cloud and icing on the 30 km corridor (#1138).

Pins the agreed rules: a category or risk counts when at least half the known
samples reach it, never less than the route, the route's own icing always
counts, the first and last 5 NM stay on the route, the time scan never shows a
time graded more on the route than the planned one, and each model's line
says where it was graded.
"""

from __future__ import annotations

from datetime import timedelta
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
from weatherbrief.models.advisories import (
    AdvisoryStatus,
    ModelAdvisoryResult,
    RouteAdvisoriesManifest,
    RouteAdvisoryResult,
)
from weatherbrief.models.analysis import CloudCoverage, IcingRisk, PressureLevelData, route_cloud_layers
from weatherbrief.tasks import advise

from tests.test_corridor_icing import T0, _column, _fields, _hourly, _route, _store_with_samples

# --- Cloud rule -------------------------------------------------------------------

_LV = [1000, 925, 850, 700, 600, 500]


def _cloud_column(cover: dict[int, float]) -> list[PressureLevelData]:
    out = []
    for p in _LV:
        h = 44330.8 * (1 - (p / 1013.25) ** 0.190263)
        out.append(PressureLevelData(
            pressure_hpa=p, geopotential_height_m=h, temperature_c=10 - 6.5 * h / 1000,
            relative_humidity_pct=80.0, wind_speed_kt=10.0, wind_direction_deg=270.0,
            cloud_area_fraction_pct=cover.get(p, 0.0),
        ))
    return out


def _u8(d: dict[int, float]) -> np.ndarray:
    return np.array([d.get(p, MISSING) for p in _LV], dtype=np.uint8)


def _coverages(layers):
    return [la.coverage for la in layers]


def test_bkn_counts_only_when_half_the_corridor_has_it():
    route = _cloud_column({850: 30.0})  # SCT on the route
    # 60 % of the corridor BKN at 850: the level becomes BKN.
    layers = cc.build_corridor_graded_cloud(route, _LV, _u8({850: 60}), _u8({850: 0}))
    assert layers is not None and CloudCoverage.BKN in _coverages(layers)
    # 40 %: lesser cover in the corridor never counts, the route is unchanged.
    assert cc.build_corridor_graded_cloud(route, _LV, _u8({850: 40}), _u8({850: 0})) is None


def test_ovc_needs_half_the_corridor_overcast():
    route = _cloud_column({850: 30.0})
    layers = cc.build_corridor_graded_cloud(route, _LV, _u8({850: 100}), _u8({850: 50}))
    assert CloudCoverage.OVC in _coverages(layers)
    # A single overcast sample (the #1131 Max view's rule) is not enough.
    layers = cc.build_corridor_graded_cloud(route, _LV, _u8({850: 100}), _u8({850: 7}))
    assert CloudCoverage.OVC not in _coverages(layers) and CloudCoverage.BKN in _coverages(layers)


def test_never_below_route_and_unknown_keeps_route():
    route = _cloud_column({850: 95.0, 700: 20.0})  # OVC on the route at 850
    # The corridor says BKN at 850 (below the route's OVC): nothing to raise.
    assert cc.build_corridor_graded_cloud(route, _LV, _u8({850: 100}), _u8({850: 0})) is None
    # Unknown levels (MISSING) keep the route; a known BKN level elsewhere raises.
    layers = cc.build_corridor_graded_cloud(route, _LV, _u8({700: 80}), None)
    assert layers is not None
    assert CloudCoverage.OVC in _coverages(layers)  # the route's 850 deck is kept
    assert CloudCoverage.BKN in _coverages(layers)


# --- Icing rule -------------------------------------------------------------------

def _icing_inputs(n_dense: int):
    route_col = _column(cloud=(900, 800), clw=3e-5, cover=30.0)
    route = analyze_sounding(route_col, _hourly(route_col), model_key="ecmwf")
    dense = _column(cloud=(900, 800), clw=6e-4, cover=100.0)
    zones = analyze_sounding(dense, _hourly(dense), model_key="ecmwf").icing_ogimet_nwp_zones
    known = {lv.pressure_hpa for lv in route_col}
    results = [(zones, known)] * n_dense + [([], known)] * (14 - n_dense)
    return route, results


def test_icing_counts_when_half_the_known_samples_reach_it():
    route, results = _icing_inputs(8)  # 8 of 15 at moderate or more
    route_worst = max(ci._rank(z.risk) for z in route.icing_ogimet_nwp_zones)
    bands = ci.build_corridor_icing_graded(route.derived_levels, route.icing_ogimet_nwp_zones, results, 15)
    assert bands and max(ci._rank(b.risk) for b in bands) >= 2 > route_worst
    # 7 of 15: below half, nothing added.
    route, results = _icing_inputs(7)
    assert ci.build_corridor_icing_graded(route.derived_levels, route.icing_ogimet_nwp_zones, results, 15) == []


def test_icing_unknown_samples_never_count():
    route, _ = _icing_inputs(0)
    dense = _column(cloud=(900, 800), clw=6e-4, cover=100.0)
    zones = analyze_sounding(dense, _hourly(dense), model_key="ecmwf").icing_ogimet_nwp_zones
    known = {lv.pressure_hpa for lv in dense}
    # 5 icing samples known, the rest unknown: fewer than half known, route only.
    results = [(zones, known)] * 5 + [(None, set())] * 9
    assert ci.build_corridor_icing_graded(route.derived_levels, route.icing_ogimet_nwp_zones, results, 15) == []


def test_graded_bands_are_only_above_the_route():
    """The route's own zones are graded as they are; bands only add to them."""
    dense = _column(cloud=(900, 800), clw=6e-4, cover=100.0)
    route = analyze_sounding(dense, _hourly(dense), model_key="ecmwf")
    known = {lv.pressure_hpa for lv in dense}
    same = [(route.icing_ogimet_nwp_zones, known)] * 14
    assert ci.build_corridor_icing_graded(route.derived_levels, route.icing_ogimet_nwp_zones, same, 15) == []


# --- Analysis + resolver ----------------------------------------------------------

def _sections(route, col):
    class _Wf:
        def at_time(self, t):
            return _hourly(col, t.replace(minute=0, second=0, microsecond=0))

    return [SimpleNamespace(model=SimpleNamespace(value="ecmwf"), point_forecasts=[_Wf() for _ in route])]


@pytest.fixture
def graded_analyses(monkeypatch, tmp_path):
    """Five points 10 NM apart; 8 of 15 samples dense supercooled cloud everywhere."""
    import weatherbrief.analysis.spatial_interpolation as spatial
    import weatherbrief.tasks.analyze as analyze

    monkeypatch.setattr(spatial, "interpolate_all_spatially", lambda cs, rps: None)
    route = _route(5)
    route_col = _column(cloud=(900, 800), clw=3e-5, cover=30.0)
    dense = _column(cloud=(950, 600), clw=6e-4, cover=100.0)
    per_point = [[route_col] * 7 + [route_col] + [dense] * 7 for _ in route]
    # Sample 6 dense too: 8 of 15.
    for pt in per_point:
        pt[6] = dense
    store = _store_with_samples(tmp_path, route, per_point, hours=(0, 1, 2))
    return analyze.analyze_all_route_points(
        _sections(route, route_col), route, T0, 1.0, 6000, 18000, corridor=store,
    )


def test_analysis_stores_graded_corridor(graded_analyses):
    for a in graded_analyses:
        ci_e = a.corridor_icing["ecmwf"]
        assert ci_e.graded
        assert ci_e.graded_ogimet_nwp and ci_e.graded_sfip
        # The cloud: 8 of 15 samples OVC where the route is SCT.
        assert "ecmwf" in a.corridor_cloud_graded
        assert any(la.coverage == CloudCoverage.OVC for la in a.corridor_cloud_graded["ecmwf"].layers)


def test_resolver_off_is_unchanged(graded_analyses):
    off = advise._resolve_analyses(graded_analyses, None, None, None)
    off2 = advise._resolve_analyses(graded_analyses, None, None, None, corridor_grading=False)
    assert [a.model_dump() for a in off] == [a.model_dump() for a in off2]
    assert not any(s.cloud_corridor_effective or s.icing_corridor_effective
                   for a in off for s in a.sounding.values())


def test_resolver_on_grades_en_route_points_only(graded_analyses):
    off = advise._resolve_analyses(graded_analyses, None, None, None)
    on = advise._resolve_analyses(graded_analyses, None, None, None, corridor_grading=True)
    dists = [a.distance_from_origin_nm for a in on]
    assert dists == [0, 10, 20, 30, 40]
    for a_off, a_on in zip(off, on):
        s_off, s_on = a_off.sounding["ecmwf"], a_on.sounding["ecmwf"]
        terminal = a_on.distance_from_origin_nm < 5 or a_on.distance_from_origin_nm > 35
        if terminal:
            assert s_on.model_dump() == s_off.model_dump()
            continue
        assert s_on.cloud_corridor_effective and s_on.icing_corridor_effective
        # The route's zones always count: they are all still there.
        assert s_on.icing_zones[:len(s_off.icing_zones)] == s_off.icing_zones
        assert max(ci._rank(z.risk) for z in s_on.icing_zones) > max(
            ci._rank(z.risk) for z in s_off.icing_zones)
        assert any(c.coverage == CloudCoverage.OVC for c in s_on.cloud_layers)
        # Context readers stay on the route.
        assert route_cloud_layers(s_on) == s_off.cloud_layers


@pytest.mark.parametrize("card", ["aircraft_icing", "ifr_feasibility"])
def test_overlapping_band_is_not_counted_twice(card):
    """A corridor band inside a route zone raises the risk and nothing else: the
    card says what it says for one zone of that depth at the higher risk."""
    from weatherbrief.analysis.advisories.registry import evaluate_all
    from weatherbrief.models import IcingType, IcingZone
    from tests.test_icing_escape_mitigation import _ctx, _rpa

    def zone(base, top, risk):
        return IcingZone(base_ft=base, top_ft=top, risk=risk, icing_type=IcingType.RIME)

    def grade(zones):
        # 100 NM of icing around cruise (8000 ft), clear at both ends.
        ctx = _ctx([_rpa(i, i * 20.0, zones if 3 <= i <= 7 else [], 3000) for i in range(11)])
        res, = evaluate_all(ctx, {card})
        assert res.advisory_id == card
        m, = res.per_model
        return m.model_dump(exclude={"mitigations"})

    overlap = grade([zone(6000, 9000, IcingRisk.LIGHT), zone(7000, 8500, IcingRisk.MODERATE)])
    assert overlap == grade([zone(6000, 9000, IcingRisk.MODERATE)])
    assert overlap["status"] != AdvisoryStatus.UNAVAILABLE


def test_dd_methods_stay_on_route(graded_analyses):
    on = advise._resolve_analyses(graded_analyses, "ogimet_dd", "dd", None, corridor_grading=True)
    off = advise._resolve_analyses(graded_analyses, "ogimet_dd", "dd", None)
    assert [a.model_dump() for a in on] == [a.model_dump() for a in off]


def test_clear_corridor_counts_as_graded(tmp_path):
    """Version 4: a point the fetch sampled with no icing-possible level is
    clear on the corridor, not unsampled."""
    route = _route(1)
    clear = _column(cloud=(900, 800), clw=0.0, ice=0.0, cover=0.0)
    store = _store_with_samples(tmp_path, route, [[clear] * 15])
    hourly = _hourly(_column(cloud=(900, 800), clw=3e-5, cover=30.0))
    sounding = analyze_sounding(hourly.pressure_levels, hourly, model_key="ecmwf")
    out = ci.point_corridor_icing(store, 0, {"ecmwf": hourly}, {"ecmwf": sounding})
    assert out["ecmwf"].graded is True
    assert out["ecmwf"].graded_ogimet_nwp == []


def test_unsampled_hour_is_not_graded(tmp_path):
    """Outside the icing window the fetch kept nothing: not graded on the corridor."""
    route = _route(2)
    g = corridor_geometry(route)
    col = CorridorCollector(g, point_times=[T0, T0 + timedelta(hours=10)])
    c = _column()
    plev, fields = _fields([c] * (2 * 15))
    st = reduce_corridor(fields["cloud_area_fraction_pct"], 15, plev)
    st.samples = pack_samples(plev, fields)
    col.add("ecmwf", "ecmwf", T0, st)
    col.save(tmp_path)
    store = load_corridor(tmp_path)
    hourly = _hourly(c)
    sounding = analyze_sounding(c, hourly, model_key="ecmwf")
    assert ci.point_corridor_icing(store, 0, {"ecmwf": hourly}, {"ecmwf": sounding})["ecmwf"].graded
    assert not ci.point_corridor_icing(store, 1, {"ecmwf": hourly}, {"ecmwf": sounding})["ecmwf"].graded


# --- Wording and time scan --------------------------------------------------------

def _result(adv_id, models):
    per = [ModelAdvisoryResult(model=m, status=AdvisoryStatus.AMBER, detail="icing 10 min") for m in models]
    return RouteAdvisoryResult(advisory_id=adv_id, aggregate_status=AdvisoryStatus.AMBER, per_model=per,
                               aggregate_detail="icing 10 min", representative_model=models[0])


def test_each_model_line_says_where_it_was_graded(graded_analyses):
    on = advise._resolve_analyses(graded_analyses, None, None, None, corridor_grading=True)
    # A second model with no corridor data (UKV-like) on every point.
    on = [a.model_copy(update={"sounding": {**a.sounding, "ukmo": a.sounding["ecmwf"].model_copy(
        update={"cloud_corridor_effective": False, "icing_corridor_effective": False})}}) for a in on]
    results = [_result("aircraft_icing", ["ecmwf", "ukmo"]), _result("turbulence", ["ecmwf"])]
    out = advise.label_corridor_grading(results, on, "en")
    icing = {m.model: m for m in out[0].per_model}
    assert icing["ecmwf"].graded_on == "corridor"
    assert icing["ecmwf"].detail == "icing 10 min (within 15 km of track)"
    assert icing["ukmo"].graded_on == "route"
    assert icing["ukmo"].detail == "icing 10 min (on route)"
    assert icing["ecmwf"].status == AdvisoryStatus.AMBER  # wording only
    # The headline says where its representative model was graded.
    assert out[0].aggregate_detail == "icing 10 min (within 15 km of track)"
    assert out[1].aggregate_detail == "icing 10 min"
    assert out[1].per_model[0].graded_on is None and out[1].per_model[0].detail == "icing 10 min"
    # French.
    fr = advise.label_corridor_grading(results, on, "fr")
    assert fr[0].per_model[0].detail.endswith("(à moins de 15 km de la route)")


def test_switch_off_marks_route_without_words(graded_analyses):
    """#1173: route-only profiles get ``graded_on = "route"`` on cloud and icing
    cards only, and their texts stay exactly as before."""
    off = advise._resolve_analyses(graded_analyses, None, None, None, corridor_grading=False)
    results = [_result("aircraft_icing", ["ecmwf", "ukmo"]), _result("cloud_top", ["ecmwf"]),
               _result("turbulence", ["ecmwf"])]
    out = advise.label_corridor_grading(results, off, "en", corridor_grading=False)
    for res, before in zip(out[:2], results[:2]):
        assert {m.graded_on for m in res.per_model} == {"route"}
        assert [m.detail for m in res.per_model] == [m.detail for m in before.per_model]
        assert [m.status for m in res.per_model] == [m.status for m in before.per_model]
        assert res.aggregate_detail == before.aggregate_detail
    assert out[2].per_model[0].graded_on is None
    assert out[2] == results[2]
    # Even on analyses that carry corridor data, off stays on the route.
    on = advise._resolve_analyses(graded_analyses, None, None, None, corridor_grading=True)
    again = advise.label_corridor_grading(results, on, "en", corridor_grading=False)
    assert again[0].per_model[0].graded_on == "route"
    assert again[0].per_model[0].detail == "icing 10 min"


def _manifest(points, corridor=True):
    return RouteAdvisoriesManifest(
        advisories=[], catalog=[], route_name="ZZ", cruise_altitude_ft=6000,
        flight_ceiling_ft=18000, total_distance_nm=40, models=["ecmwf"],
        corridor_grading=corridor, corridor_points=points,
    )


def test_time_scan_refuses_a_time_graded_more_on_the_route():
    base = _manifest({"ecmwf": {"cloud": 3, "icing": 3}})
    assert not advise.corridor_coverage_drops(base, _manifest({"ecmwf": {"cloud": 3, "icing": 3}}))
    assert advise.corridor_coverage_drops(base, _manifest({"ecmwf": {"cloud": 3, "icing": 1}}))
    # A model the candidate did not grade (ECMWF-only tier) is not compared.
    assert not advise.corridor_coverage_drops(base, _manifest({}))
    # Profiles on the route: never.
    assert not advise.corridor_coverage_drops(_manifest({}, corridor=False), _manifest({}))


def test_point_counts(graded_analyses):
    on = advise._resolve_analyses(graded_analyses, None, None, None, corridor_grading=True)
    assert advise.corridor_point_counts(on) == {"ecmwf": {"cloud": 3, "icing": 3}}
