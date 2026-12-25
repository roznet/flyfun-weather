"""Corridor cloud (#1131): sampling, storage, layers and the decode parity.

The corridor is display data only: these tests also pin that the route
soundings (what advisories, ceiling, icing and the digest read) are the same
with and without it.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from weatherbrief.analysis import cloud_corridor as cc
from weatherbrief.analysis.cloud_corridor import (
    MISSING,
    CorridorCollector,
    build_corridor_layers,
    collecting,
    corridor_geometry,
    corridor_offsets_km,
    graded_shade,
    load_corridor,
    point_corridor_layers,
    reduce_corridor,
)
from weatherbrief.fetch.grib import decode as dec
from weatherbrief.models import RoutePoint
from weatherbrief.models.analysis import PressureLevelData

T0 = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)


def _route(n: int = 4) -> list[RoutePoint]:
    # Due east along 50°N, ~10 NM apart.
    return [RoutePoint(lat=50.0, lon=2.0 + 0.26 * i, distance_from_origin_nm=10.0 * i) for i in range(n)]


def _haversine_km(la1, lo1, la2, lo2):
    p1, p2 = math.radians(la1), math.radians(la2)
    dp, dl = p2 - p1, math.radians(lo2 - lo1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(a))


# --- Geometry ------------------------------------------------------------------

def test_offsets_are_odd_symmetric_and_within_spacing():
    offs = corridor_offsets_km()
    assert len(offs) == 15
    assert offs[7] == 0.0
    assert offs[0] == -15.0 and offs[-1] == 15.0
    steps = np.diff(offs)
    assert np.allclose(steps, steps[0]) and steps[0] <= cc.CORRIDOR_MAX_SPACING_KM
    assert corridor_offsets_km(0) == [0.0]


def test_geometry_is_a_line_across_track():
    route = _route(3)
    g = corridor_geometry(route)
    n = g.samples_per_point
    assert g.n_points == 3 and len(g.latitudes) == 3 * n
    assert g.sample_spacing_km == pytest.approx(30 / 14, abs=1e-3)
    for i, rp in enumerate(route):
        lats = g.latitudes[i * n:(i + 1) * n]
        lons = g.longitudes[i * n:(i + 1) * n]
        # Route point itself in the middle.
        assert lats[n // 2] == pytest.approx(rp.lat) and lons[n // 2] == pytest.approx(rp.lon)
        # Track east -> samples run north (left) to south (right), same longitude.
        assert lats[0] > rp.lat > lats[-1]
        assert lons[0] == pytest.approx(rp.lon, abs=0.01)
        assert _haversine_km(lats[0], lons[0], lats[-1], lons[-1]) == pytest.approx(30.0, rel=1e-3)


# --- Reduction -----------------------------------------------------------------

def test_reduce_max_shares_and_unknown():
    n = 4  # samples per point
    cover = np.array([
        # point 0: level A all known; level B half known
        [0.0, 10.0], [20.0, np.nan], [60.0, 90.0], [5.0, np.nan],
        # point 1: level A one sample only (unknown), level B all clear
        [np.nan, 0.0], [np.nan, 0.0], [70.0, 0.0], [np.nan, 0.0],
    ])
    st = reduce_corridor(cover, n, [850, 700])
    assert st.max_pct.dtype == np.uint8
    assert st.max_pct.tolist() == [[60, 90], [MISSING, 0]]
    # point 0 A: 20 and 60 >= FEW of 4 -> 50 %; 60 >= BKN -> 25 %
    assert st.few_share_pct[0, 0] == 50 and st.bkn_share_pct[0, 0] == 25
    # point 0 B: 2 valid samples (10, 90), 1 >= FEW -> 50 %
    assert st.few_share_pct[0, 1] == 50 and st.bkn_share_pct[0, 1] == 50
    assert st.few_share_pct[1, 0] == MISSING
    assert st.few_share_pct[1, 1] == 0
    # OVC (>= 87.5 %): only the 90 % sample at point 0 level B, of 2 valid.
    assert st.ovc_share_pct.tolist() == [[0, 50], [MISSING, 0]]


def test_reduce_ovc_share_threshold():
    # 87.5 % is OVC (7/8, the layer builder's breakpoint); 87.4 is not.
    cover = np.array([[87.5], [87.4], [100.0], [50.0]])
    st = reduce_corridor(cover, 4, [850])
    assert st.ovc_share_pct[0, 0] == 50
    assert st.bkn_share_pct[0, 0] == 100


def test_reduce_rejects_bad_shapes():
    with pytest.raises(ValueError):
        reduce_corridor(np.zeros((5, 2)), 2, [850, 700])
    with pytest.raises(ValueError):
        reduce_corridor(np.zeros((4, 3)), 2, [850, 700])


# --- Collector and sidecar -----------------------------------------------------

def _stats(n_points, levels, value):
    shape = (n_points, len(levels))
    return cc.CorridorStats(
        levels_hpa=list(levels),
        max_pct=np.full(shape, value, np.uint8),
        few_share_pct=np.full(shape, min(100, value), np.uint8),
        bkn_share_pct=np.full(shape, 0, np.uint8),
    )


def test_collector_round_trip(tmp_path):
    g = corridor_geometry(_route(3))
    col = CorridorCollector(g)
    col.add("ecmwf", "ecmwf", T0, _stats(3, [850, 700], 40))
    col.add("ecmwf", "ecmwf", T0 + timedelta(hours=1), _stats(3, [925, 850], 80))
    col.add("icon", "icon-d2", T0, _stats(3, [850], 10))
    col.add("icon", "icon-d2", T0, None)  # nothing decoded: ignored
    col.add("icon", "icon-d2", T0, _stats(2, [850], 10))  # wrong points: dropped, keeps the old
    path = col.save(tmp_path)
    assert path is not None and path.name == cc.SIDECAR_FILENAME

    store = load_corridor(tmp_path)
    assert store.n_points == 3 and store.width_km == 30.0
    ec = store.slots["ecmwf"]
    assert ec.levels_hpa == [925, 850, 700]
    assert ec.valid_utc == [T0, T0 + timedelta(hours=1)]
    assert ec.max_pct[0, 0].tolist() == [MISSING, 40, 40]
    assert ec.max_pct[1, 0].tolist() == [80, 80, MISSING]
    assert store.slots["icon"].variant == "icon-d2"
    # Stats without an OVC share are saved as unknown, not clear.
    assert ec.ovc_share_pct is not None and (ec.ovc_share_pct == MISSING).all()
    info = store.info()
    assert info.samples_per_point == 15 and info.models == {"ecmwf": "ecmwf", "icon": "icon-d2"}
    assert store.version == cc.FORMAT_VERSION == 3 and info.version == 3


def test_ovc_share_round_trip(tmp_path):
    col = CorridorCollector(corridor_geometry(_route(2)))
    cover = np.full((2 * 15, 1), 10.0)
    cover[3, 0] = 95.0  # one sample of 15 overcast at point 0
    col.add("ecmwf", "ecmwf", T0, reduce_corridor(cover, 15, [850]))
    col.save(tmp_path)
    slot = load_corridor(tmp_path).slots["ecmwf"]
    assert slot.ovc_share_pct[0].tolist() == [[7], [0]]  # 1/15 rounds to 7 %


def _write_v1_sidecar(path, n_points=2):
    # The exact layout #1131 wrote: no __ovc array, version 1.
    import json

    meta = {"version": 1, "width_km": 30.0, "offsets_km": corridor_offsets_km(),
            "n_points": n_points, "slots": {"ecmwf": {"variant": "ecmwf"}}}
    shape = (1, n_points, 1)
    np.savez_compressed(
        path / cc.SIDECAR_FILENAME,
        ecmwf__max=np.full(shape, 90, np.uint8),
        ecmwf__few=np.full(shape, 60, np.uint8),
        ecmwf__bkn=np.full(shape, 40, np.uint8),
        ecmwf__levels=np.asarray([700], np.int16),
        ecmwf__valid_unix=np.asarray([int(T0.timestamp())], np.int64),
        meta=np.frombuffer(json.dumps(meta).encode(), dtype=np.uint8),
    )


def test_version_1_sidecar_still_read(tmp_path):
    from weatherbrief.models import HourlyForecast

    _write_v1_sidecar(tmp_path)
    store = load_corridor(tmp_path)
    assert store is not None and store.version == 1 and store.info().version == 1
    slot = store.slots["ecmwf"]
    assert slot.ovc_share_pct is None
    assert slot.max_pct[0, 0].tolist() == [90]
    hourly = HourlyForecast(time=T0, pressure_levels=_column({}))
    (layer,) = point_corridor_layers(store, 0, {"ecmwf": hourly})["ecmwf"]
    assert layer.cloudy_share_pct == 60.0 and layer.bkn_share_pct == 40.0
    assert layer.ovc_share_pct is None  # unknown, not 0


def test_unknown_future_version_rejected(tmp_path):
    import json

    _write_v1_sidecar(tmp_path)
    with np.load(tmp_path / cc.SIDECAR_FILENAME) as z:
        arrays = dict(z)
    meta = json.loads(bytes(arrays["meta"]).decode())
    meta["version"] = 99
    arrays["meta"] = np.frombuffer(json.dumps(meta).encode(), dtype=np.uint8)
    np.savez_compressed(tmp_path / cc.SIDECAR_FILENAME, **arrays)
    assert load_corridor(tmp_path) is None


def test_collector_variant_change_and_reset(tmp_path):
    col = CorridorCollector(corridor_geometry(_route(2)))
    col.add("icon", "icon-d2", T0, _stats(2, [850], 10))
    col.add("icon", "icon-eu", T0 + timedelta(hours=1), _stats(2, [850], 20))
    assert col.slots["icon"].variant == "icon-eu" and len(col.slots["icon"].hours) == 1
    col.reset("icon")
    assert col.save(tmp_path) is None
    assert load_corridor(tmp_path) is None


def test_load_corridor_absent_or_broken(tmp_path):
    assert load_corridor(None) is None
    assert load_corridor(tmp_path) is None
    (tmp_path / cc.SIDECAR_FILENAME).write_bytes(b"not an npz")
    assert load_corridor(tmp_path) is None


def test_collecting_is_scoped():
    assert cc.active_collector() is None
    with collecting(corridor_geometry(_route(2))) as col:
        assert cc.active_collector() is col
    assert cc.active_collector() is None


def test_hour_index_nearest_and_gap():
    slot = cc.CorridorSlot("ecmwf", [850], [T0, T0 + timedelta(hours=1)],
                           np.zeros((2, 1, 1), np.uint8), np.zeros((2, 1, 1), np.uint8),
                           np.zeros((2, 1, 1), np.uint8))
    assert slot.hour_index(T0 + timedelta(minutes=20)) == 0
    assert slot.hour_index(T0 + timedelta(minutes=50)) == 1
    assert slot.hour_index(T0 + timedelta(hours=3)) is None


# --- Layers --------------------------------------------------------------------

_LEVELS = [1000, 925, 850, 700, 600, 500]
_HEIGHTS = {1000: 100, 925: 750, 850: 1450, 700: 3000, 600: 4200, 500: 5600}


def _column(cover: dict[int, float | None]) -> list[PressureLevelData]:
    temps = {1000: 8.0, 925: 4.0, 850: 0.0, 700: -8.0, 600: -15.0, 500: -24.0}
    return [PressureLevelData(pressure_hpa=p, geopotential_height_m=_HEIGHTS[p], temperature_c=temps[p],
                              relative_humidity_pct=80.0, wind_speed_kt=20.0, wind_direction_deg=270.0,
                              cloud_area_fraction_pct=cover.get(p)) for p in _LEVELS]


def _arr(d: dict[int, int | None], levels=_LEVELS) -> np.ndarray:
    return np.array([MISSING if d.get(p) is None else d[p] for p in levels], np.uint8)


def test_layers_never_below_route_and_carry_shares():
    from weatherbrief.analysis.sounding.clouds import build_nwp_cloud_layers_from_fraction

    route = _column({1000: 0.0, 925: 0.0, 850: 60.0, 700: 0.0, 600: 0.0, 500: 0.0})
    layers = build_corridor_layers(
        route, _LEVELS,
        _arr({1000: 0, 925: 0, 850: 30, 700: 70, 600: 0, 500: 0}),  # 850 below route's 60
        _arr({1000: 0, 925: 0, 850: 40, 700: 20, 600: 0, 500: 0}),
        _arr({1000: 0, 925: 0, 850: 10, 700: 20, 600: 0, 500: 0}),
    )
    assert layers
    route_layers = build_nwp_cloud_layers_from_fraction(route)
    # The route's BKN at 850 survives (corridor max 30 does not lower it).
    assert any(lay.coverage == route_layers[0].coverage and lay.base_ft <= route_layers[0].base_ft + 1
               for lay in layers)
    for lay in layers:
        assert lay.source == "nwp_3d_corridor"
        assert lay.cloudy_share_pct is not None
        assert lay.shade == graded_shade(lay.cloudy_share_pct)


def test_layers_none_when_no_corridor_value_and_empty_when_clear():
    route = _column({850: 0.0})
    none = np.full(len(_LEVELS), MISSING, np.uint8)
    assert build_corridor_layers(route, _LEVELS, none, none, none) is None
    zero = np.zeros(len(_LEVELS), np.uint8)
    assert build_corridor_layers(route, _LEVELS, zero, zero, zero) == []


def test_graded_shade_bounds():
    assert graded_shade(None) == 1.0
    assert graded_shade(0) == cc.GRADED_SHADE_FLOOR
    assert graded_shade(100) == 1.0
    assert graded_shade(250) == 1.0


def test_point_layers_per_model_and_hour(tmp_path):
    from weatherbrief.models import HourlyForecast

    col = CorridorCollector(corridor_geometry(_route(2)))
    st = cc.CorridorStats(
        levels_hpa=_LEVELS,
        max_pct=np.stack([_arr({850: 0}), _arr({700: 90})]),
        few_share_pct=np.stack([_arr({850: 0}), _arr({700: 60})]),
        bkn_share_pct=np.stack([_arr({850: 0}), _arr({700: 40})]),
        ovc_share_pct=np.stack([_arr({850: 0}), _arr({700: 20})]),
    )
    col.add("ecmwf", "ecmwf", T0, st)
    col.save(tmp_path)
    store = load_corridor(tmp_path)

    hourly = HourlyForecast(time=T0 + timedelta(minutes=10), pressure_levels=_column({}))
    far = HourlyForecast(time=T0 + timedelta(hours=5), pressure_levels=_column({}))
    got = point_corridor_layers(store, 1, {"ecmwf": hourly, "gfs": hourly})
    assert list(got) == ["ecmwf"]  # gfs has no corridor data
    (layer,) = got["ecmwf"]
    assert layer.coverage.value == "ovc"
    assert layer.cloudy_share_pct == 60.0 and layer.bkn_share_pct == 40.0
    assert layer.ovc_share_pct == 20.0
    assert point_corridor_layers(store, 1, {"ecmwf": far}) == {}
    assert point_corridor_layers(store, 5, {"ecmwf": hourly}) == {}


# --- Decode parity: the route part is unchanged --------------------------------

def _icon_store(levels, seed):
    """Fake per-variable decode: values depend on the point position only."""
    rng = np.random.default_rng(seed)
    coef = {v: rng.uniform(-1, 1, 3) for v in ("p", "clc", "t", "qc", "qi", "qv", "w")}

    def field(var, lats, lons):
        a, b, c = coef[var]
        out = {}
        for k, lev in enumerate(levels):
            col = []
            for la, lo in zip(lats, lons):
                x = math.sin(a * la + b * lo + c * k)
                if var == "p":
                    col.append(30_000.0 + k * (70_000.0 / max(1, len(levels) - 1)) + 300 * x)
                elif var == "clc":
                    col.append(max(0.0, 100 * x))
                elif var == "t":
                    col.append(250.0 + 10 * x + k)
                elif var == "w":
                    col.append(0.3 * x)
                else:
                    col.append(abs(x) * 1e-4)
            out[lev] = col
        return out

    return field


@pytest.mark.parametrize("seed", range(4))
def test_icon_chunked_corridor_route_part_identical(monkeypatch, seed):
    levels = list(range(40, 66))
    field = _icon_store(levels, seed)
    monkeypatch.setattr(dec, "_decode_icon_eu_single_var",
                        lambda raw, lats, lons: field(raw.decode(), lats, lons))
    route = _route(5)
    g = corridor_geometry(route)
    lats = [rp.lat for rp in route]
    lons = [rp.lon for rp in route]
    var_bytes = {v: v.encode() for v in ("p", "clc", "t", "qc", "qi", "qv", "w")}

    plain = dec.decode_icon_eu_per_point_chunked(dict(var_bytes), lats, lons)
    res, clc_layers, corr = dec.decode_icon_eu_per_point_chunked_corridor(
        dict(var_bytes), lats, lons, list(g.latitudes), list(g.longitudes),
    )
    assert (res, clc_layers) == plain
    _assert_middle_sample_is_route(res, corr, g.samples_per_point, len(g.latitudes))


def _assert_middle_sample_is_route(route_raw, corr, n, n_samples):
    """The middle sample of each point reads the route point's own values,
    after the route's own unit conversion (cover and icing inputs, #1137)."""
    levels_hpa, fields = corr
    assert set(fields) == set(cc.SAMPLE_FIELDS)
    checked = 0
    for name, arr in fields.items():
        assert arr.shape == (n_samples, len(levels_hpa))
        for i, pt in enumerate(route_raw):
            for j, p in enumerate(levels_hpa):
                raw = pt.get(p)
                route_v = dec._convert_raw_sounding(raw, p).get(name) if raw else None
                got = arr[i * n + n // 2, j]
                if route_v is None:
                    assert math.isnan(got), (name, i, p)
                else:
                    assert got == pytest.approx(route_v, rel=1e-9, abs=1e-12), (name, i, p)
                    checked += 1
    assert checked


def test_icon_chunked_corridor_without_clc(monkeypatch):
    levels = list(range(50, 60))
    field = _icon_store(levels, 9)
    monkeypatch.setattr(dec, "_decode_icon_eu_single_var",
                        lambda raw, lats, lons: field(raw.decode(), lats, lons))
    route = _route(2)
    g = corridor_geometry(route)
    res, _, corr = dec.decode_icon_eu_per_point_chunked_corridor(
        {"p": b"p", "t": b"t"}, [r.lat for r in route], [r.lon for r in route],
        list(g.latitudes), list(g.longitudes),
    )
    assert corr is None and len(res) == 2


def test_worker_reduces_icon_corridor(monkeypatch, tmp_path):
    from weatherbrief.fetch.grib import decode_worker as dw

    levels = list(range(40, 66))
    field = _icon_store(levels, 3)
    monkeypatch.setattr(dec, "_decode_icon_eu_single_var",
                        lambda raw, lats, lons: field(raw.decode(), lats, lons))
    route = _route(3)
    g = corridor_geometry(route)
    var_paths = {}
    for v in ("p", "clc", "t"):
        f = tmp_path / f"{v}.grib2"
        f.write_bytes(v.encode())
        var_paths[v] = [str(f)]
    decoded, _, stats = dw.decode_icon_chunked_corridor(
        var_paths, [r.lat for r in route], [r.lon for r in route],
        list(g.latitudes), list(g.longitudes), g.samples_per_point,
    )
    assert len(decoded) == 3
    assert stats is not None and stats.max_pct.shape == (3, len(stats.levels_hpa))


def test_ecmwf_corridor_route_part_identical(tmp_path):
    pytest.importorskip("eccodes")
    from test_grib_reader import _write_a2

    path = tmp_path / "a2.grib"
    _write_a2(path)
    route = [RoutePoint(lat=48.0 + 0.1 * i, lon=8.0 + 0.2 * i, distance_from_origin_nm=10.0 * i)
             for i in range(6)]
    # Include a point outside every grid: its samples stay unknown.
    route.append(RoutePoint(lat=40.0, lon=-30.0, distance_from_origin_nm=70.0))
    g = corridor_geometry(route)
    lats = [r.lat for r in route]
    lons = [r.lon for r in route]

    plain = dec.decode_ecmwf_pressure_per_point(path, lats, lons)
    pl, cov, corr = dec.decode_ecmwf_pressure_per_point_corridor(
        path, lats, lons, list(g.latitudes), list(g.longitudes),
    )
    assert (pl, cov) == plain
    _assert_middle_sample_is_route(pl, corr, g.samples_per_point, len(g.latitudes))
    levels, fields = corr
    n = g.samples_per_point
    st = reduce_corridor(fields["cloud_area_fraction_pct"], n, levels)
    assert (st.max_pct[-1] == MISSING).all()
    assert (st.max_pct[0] != MISSING).all()


# --- Analysis: soundings unchanged, corridor layers added ----------------------

def test_inspector_corridor_rows():
    from weatherbrief.storage.inspector_rows import model_rows

    rows = model_rows(
        {"cloud_layers": [], "nwp_cloud_layers": None, "icing_zones": [], "icing_ogimet_nwp_zones": [],
         "sfip_zones": [], "inversion_layers": [], "vertical_motion": {"cat_risk_layers": []},
         "convective": None, "convective_nwp": None, "indices": {}},
        0, corridor=[{"coverage": "BKN", "base_ft": 3000, "top_ft": 6000, "mean_cloud_cover_pct": 70,
                      "cloudy_share_pct": 40, "bkn_share_pct": 20}],
    )
    (row,) = [r for r in rows if r.get("group") == "Corridor cloud"]
    assert row["layer"] == "nwp-cloud-bands"
    assert "40% of corridor cloudy" in row["text"] and "20% BKN+" in row["text"]


def test_analysis_soundings_identical_with_corridor(monkeypatch, tmp_path):
    """Advisories read the soundings: the corridor must not change them."""
    from types import SimpleNamespace

    import weatherbrief.analysis.spatial_interpolation as spatial
    import weatherbrief.tasks.analyze as analyze
    from weatherbrief.models import HourlyForecast

    monkeypatch.setattr(spatial, "interpolate_all_spatially", lambda cs, rps: None)
    route = _route(3)
    cover = {1000: 0.0, 925: 20.0, 850: 60.0, 700: 30.0, 600: 0.0, 500: 0.0}

    class _Wf:
        def at_time(self, t):
            return HourlyForecast(time=t.replace(minute=0, second=0, microsecond=0),
                                  pressure_levels=_column(cover))

    sections = [SimpleNamespace(model=SimpleNamespace(value="ecmwf"), point_forecasts=[_Wf() for _ in route])]

    col = CorridorCollector(corridor_geometry(route))
    st = cc.CorridorStats(
        levels_hpa=_LEVELS,
        max_pct=np.stack([_arr({1000: 0, 925: 50, 850: 90, 700: 80, 600: 10, 500: 0})] * 3),
        few_share_pct=np.stack([_arr({1000: 0, 925: 40, 850: 70, 700: 60, 600: 0, 500: 0})] * 3),
        bkn_share_pct=np.stack([_arr({1000: 0, 925: 10, 850: 40, 700: 30, 600: 0, 500: 0})] * 3),
    )
    for h in range(3):
        col.add("ecmwf", "ecmwf", T0 + timedelta(hours=h), st)
    col.save(tmp_path)
    store = load_corridor(tmp_path)

    plain = analyze.analyze_all_route_points(sections, route, T0, 1.0, 6000, 18000)
    with_c = analyze.analyze_all_route_points(sections, route, T0, 1.0, 6000, 18000, corridor=store)
    assert [a.model_dump(exclude={"corridor_cloud_layers"}) for a in plain] == \
        [a.model_dump(exclude={"corridor_cloud_layers"}) for a in with_c]
    assert all(a.corridor_cloud_layers == {} for a in plain)
    assert all(a.corridor_cloud_layers.get("ecmwf") for a in with_c)
    # Max view never shows less cloud than the route.
    route_cov = max(cl.mean_cloud_cover_pct or 0 for cl in plain[0].sounding["ecmwf"].nwp_cloud_layers)
    corr_cov = max(cl.mean_cloud_cover_pct or 0 for cl in with_c[0].corridor_cloud_layers["ecmwf"])
    assert corr_cov >= route_cov


def test_unknown_corridor_level_keeps_route_cloud():
    """A level with no corridor value (MISSING) keeps the route's own cover."""
    from weatherbrief.analysis.sounding.clouds import build_nwp_cloud_layers_from_fraction

    route = _column({1000: 0.0, 925: 0.0, 850: 70.0, 700: 0.0, 600: 0.0, 500: 0.0})
    mx = _arr({1000: 0, 925: 0, 850: None, 700: 0, 600: 0, 500: 0})
    layers = build_corridor_layers(route, _LEVELS, mx, mx, mx)
    route_layers = build_nwp_cloud_layers_from_fraction(route)
    assert [(lay.coverage, lay.base_ft, lay.top_ft) for lay in layers] == \
        [(lay.coverage, lay.base_ft, lay.top_ft) for lay in route_layers]


def test_more_cover_never_draws_a_thinner_layer():
    """A cover raised into the next category must not shrink the layer.

    Seen on a real briefing: route SCT 47 % drew 3,400 ft, corridor BKN 51 %
    drew 145 ft, because each category ended at its own threshold.
    """
    from weatherbrief.analysis.sounding.clouds import build_nwp_cloud_layers_from_fraction

    route = _column({1000: 0.0, 925: 0.0, 850: 0.0, 700: 47.0, 600: 0.0, 500: 0.0})
    mx = _arr({1000: 0, 925: 0, 850: 0, 700: 51, 600: 0, 500: 0})
    (r,) = build_nwp_cloud_layers_from_fraction(route)
    (m,) = build_corridor_layers(route, _LEVELS, mx, mx, mx)
    assert m.coverage.value == "bkn"
    assert m.base_ft <= r.base_ft and m.top_ft >= r.top_ft


def test_max_covers_all_route_cloud_on_random_columns():
    from weatherbrief.analysis.sounding.clouds import build_nwp_cloud_layers_from_fraction

    rng = np.random.default_rng(1131)
    n = len(_LEVELS)
    for _ in range(500):
        cover = np.where(rng.random(n) < 0.4, 0.0, rng.uniform(0, 100, n))
        route = _column(dict(zip(_LEVELS, cover.tolist())))
        raised = np.minimum(100, np.ceil(cover + rng.choice([0, 0, 10, 40], n))).astype(int)
        mx = _arr(dict(zip(_LEVELS, raised.tolist())))
        layers = build_corridor_layers(route, _LEVELS, mx, mx, mx)
        for r in build_nwp_cloud_layers_from_fraction(route):
            for ft in np.linspace(r.base_ft, r.top_ft, 25):
                # 1 ft: layer edges are rounded to whole feet.
                assert any(m.base_ft - 1 <= ft <= m.top_ft + 1 for m in layers), (cover, raised, ft)


def test_corridor_context_clears_stale_sidecar_and_never_raises(tmp_path, monkeypatch):
    from contextlib import nullcontext

    from weatherbrief.tasks import fetch as fetch_mod

    stale = tmp_path / cc.SIDECAR_FILENAME
    stale.write_bytes(b"old run")
    ctx = fetch_mod._corridor_context(_route(2), tmp_path)
    assert not stale.exists()
    with ctx as col:
        assert isinstance(col, CorridorCollector)
    assert isinstance(fetch_mod._corridor_context(_route(2), None), nullcontext)

    def boom(*a, **k):
        raise RuntimeError("bad track")

    monkeypatch.setattr(cc, "corridor_geometry", boom)
    assert isinstance(fetch_mod._corridor_context(_route(2), tmp_path), nullcontext)
