"""3D atmosphere snapshot (#1071): library parity, rules, format, build, inbox, API.

Synthetic ECMWF a1/a2 files are written with eccodes (``tests/grib_synth.py``)
in the ECPDS naming, so the build reads them through the same discovery and
lattice reader as production. Fields are simple closed forms so each rule can
be checked by value.
"""

from __future__ import annotations

import io
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("eccodes")

from grib_synth import EUROPE, EUROPE_60, NORDIC, US_G1, linear_field, write  # noqa: E402
from weatherbrief.atmos3d import frame  # noqa: E402
from weatherbrief.atmos3d.build import (  # noqa: E402
    MANIFEST_NAME,
    build_run,
    list_runs,
    purge_old_runs,
    run_dir,
    step_name,
)
from weatherbrief.atmos3d.centres import find_centres  # noqa: E402
from weatherbrief.atmos3d.clouds import (  # noqa: E402
    ICING_BIT,
    PHASE_ICE,
    PHASE_LIQUID,
    PHASE_MIXED,
    PHASE_NONE,
    cloud_pct_for_scene,
    cloud_phase,
    icing_proxy,
    phase_byte,
)
from weatherbrief.atmos3d.convection import find_towers, firing_cells, tower_risk, tower_strength  # noqa: E402
from weatherbrief.atmos3d.encode import (  # noqa: E402
    A3DFormatError,
    Quant,
    decode_header,
    decode_step,
    encode_step,
)
from weatherbrief.atmos3d.fronts import link_levels  # noqa: E402
from weatherbrief.atmos3d.heights import agl_to_msl, drop_sentinels  # noqa: E402
from weatherbrief.atmos3d.inbox import ingest_inbox  # noqa: E402
from weatherbrief.atmos3d.rates import previous_step, rate_mm_h  # noqa: E402
from weatherbrief.atmos3d import wide_msl as wide_msl_mod  # noqa: E402
from weatherbrief.atmos3d.wide_msl import msl_index_entry  # noqa: E402
from weatherbrief.fetch.grib.decode import (  # noqa: E402
    model_surface_height_m,
    model_surface_height_m_grid,
)
from weatherbrief.frontal.contour_fronts import FrontPolyline, FrontVertex  # noqa: E402
from weatherbrief.hewson.grib_source import read_lattice_fields, read_lattice_vars  # noqa: E402

INIT = datetime(2026, 12, 12, 0, tzinfo=timezone.utc)

# ---------------------------------------------------------------------------
# Library: lattice reader and orography
# ---------------------------------------------------------------------------


def test_read_lattice_vars_matches_hewson_reader_and_reads_surface():
    buf = io.BytesIO()
    for area in (NORDIC, US_G1, EUROPE):
        for k, var in enumerate(("t", "r", "u", "v", "gh")):
            write(buf, sample="regular_ll_pl_grib2", short=var, type_of_level="isobaricInhPa",
                  level=850, area=area,
                  values=lambda la, lo, _k=k: linear_field(la, lo, offset=10.0 * _k))
        write(buf, sample="regular_ll_sfc_grib2", short="msl", type_of_level="surface",
              level=0, area=area, values=lambda la, lo: linear_field(la, lo, offset=1000.0))
    data = buf.getvalue()
    # The Hewson-style read: a lattice the Europe grid holds whole.
    lat, lon = frame.EUROPE_LAT[frame.EUROPE_LAT <= 59.5][::7], frame.EUROPE_LON[::11]
    hewson = read_lattice_fields(data, [850], lat, lon)
    generic = read_lattice_vars(data, ("t", "r", "u", "v", "gh"), [850], lat, lon)
    for var in ("t", "r", "u", "v"):
        np.testing.assert_array_equal(hewson[850][var], generic[850][var].astype(np.float64))
    np.testing.assert_allclose(generic[850]["gh"], linear_field(lat, lon, offset=40.0), atol=1e-3)
    surface = read_lattice_vars(data, ("msl",), None, lat, lon)[0]
    np.testing.assert_allclose(surface["msl"], linear_field(lat, lon, offset=1000.0), atol=1e-2)
    # Pressure-level vars are not read as surface ones and vice versa.
    assert "t" not in read_lattice_vars(data, ("t",), None, lat, lon)[0]
    assert read_lattice_vars(data, ("msl",), [850], lat, lon) == {850: {}}


def _stacked_grids_file(europe=EUROPE_60, offset_nordic=0.0):
    """A US, a Europe and a Nordic grid of ``t`` 850 and ``msl``, linear values."""
    buf = io.BytesIO()
    for area, off in ((US_G1, 0.0), (europe, 0.0), (NORDIC, offset_nordic)):
        write(buf, sample="regular_ll_pl_grib2", short="t", type_of_level="isobaricInhPa",
              level=850, area=area, values=lambda la, lo, _o=off: linear_field(la, lo, offset=_o))
        write(buf, sample="regular_ll_sfc_grib2", short="msl", type_of_level="meanSea",
              level=0, area=area,
              values=lambda la, lo, _o=off: linear_field(la, lo, offset=1000.0 + _o))
    return buf.getvalue()


def test_partial_read_stitches_sub_grids_and_leaves_the_gap_nan():
    """#1086: Europe + Nordic on one lattice, exact cells, NaN where neither is."""
    data = _stacked_grids_file(offset_nordic=500.0)
    lat, lon = frame.EUROPE_LAT, frame.EUROPE_LON
    la, lo = np.meshgrid(lat, lon, indexing="ij")
    got = read_lattice_vars(data, ("t",), [850], lat, lon, partial=True)[850]["t"]
    assert got.shape == (lat.size, lon.size)
    europe = la <= 60.0                   # the 60°N row is in both: Europe, first, wins
    nordic = (la > 60.0) & (lo >= 2.5)
    gap = (la > 60.0) & (lo < 2.5)
    np.testing.assert_allclose(got[europe], linear_field(lat, lon, offset=0.0)[europe], atol=1e-3)
    np.testing.assert_allclose(got[nordic], linear_field(lat, lon, offset=500.0)[nordic], atol=1e-3)
    assert np.isnan(got[gap]).all() and gap.sum() == (lat > 60.0).sum() * (lon < 2.5).sum()
    # Single-level fields the same way; a whole-lattice grid reads as without the flag.
    msl = read_lattice_vars(data, ("msl",), None, lat, lon, partial=True)[0]["msl"]
    assert np.isnan(msl[gap]).all() and np.isfinite(msl[~gap]).all()
    sub_lat = lat[lat <= 60.0][::5]
    np.testing.assert_array_equal(
        read_lattice_vars(data, ("t",), [850], sub_lat, lon, partial=True)[850]["t"],
        read_lattice_vars(data, ("t",), [850], sub_lat, lon)[850]["t"],
    )
    # Nothing found: nothing returned.
    assert read_lattice_vars(data, ("cc",), [850], lat, lon, partial=True) == {850: {}}


def test_a_59_5_europe_grid_leaves_a_seam_row_and_says_so(caplog):
    """An old 35–59.5°N Europe grid leaves 59.75°N empty: logged, not hidden."""
    from weatherbrief.atmos3d.fields import _warn_gaps, corner_mask

    data = _stacked_grids_file(europe=EUROPE)
    lat, lon = frame.EUROPE_LAT, frame.EUROPE_LON
    msl = read_lattice_vars(data, ("msl",), None, lat, lon, partial=True)[0]["msl"]
    seam = lat == 59.75
    assert np.isnan(msl[seam]).all()
    with caplog.at_level("WARNING"):
        _warn_gaps(msl, lat, lon, source=Path("20261213000000-6h-oper-fc-a1.grib2"))
    assert "59.75" in caplog.text
    assert "20261213000000-6h-oper-fc-a1.grib2" in caplog.text
    caplog.clear()
    good = read_lattice_vars(_stacked_grids_file(), ("msl",), None, lat, lon, partial=True)[0]["msl"]
    assert np.array_equal(np.isnan(good), corner_mask(lat, lon))
    with caplog.at_level("WARNING"):
        _warn_gaps(good, lat, lon)
    assert caplog.text == ""


def test_whole_lattice_read_without_the_flag_is_unchanged():
    """The Hewson path: no flag, a lattice no single grid holds is refused."""
    data = _stacked_grids_file()
    lat, lon = frame.EUROPE_LAT, frame.EUROPE_LON
    assert read_lattice_vars(data, ("t",), [850], lat, lon) == {850: {}}
    assert read_lattice_fields(data, [850], lat, lon) == {850: {}}
    hlat = lat[lat <= 59.5]
    t = read_lattice_fields(data, [850], hlat, lon)[850]["t"]
    assert t.dtype == np.float64
    np.testing.assert_allclose(t, linear_field(hlat, lon, offset=0.0), atol=1e-3)


def test_ecpds_wide_msl_stitches_europe_and_nordic():
    data = _stacked_grids_file(offset_nordic=500.0)
    wide = wide_msl_mod.ecpds_msl(data)
    la, lo = np.meshgrid(frame.WIDE_LAT, frame.WIDE_LON, indexing="ij")
    covered = ((la <= 60.0) & (lo >= -17.5) & (lo <= 39.5)) | (
        (la >= 60.0) & (la <= 71.5) & (lo >= 2.5) & (lo <= 40.0))
    assert np.isfinite(wide[covered]).all() and np.isnan(wide[~covered]).all()
    assert wide[covered].max() > 1500.0        # the Nordic part is the Nordic grid's


def test_vectorised_orography_matches_scalar_on_random_columns():
    rng = np.random.default_rng(7)
    levels = [1000, 950, 925, 900, 850, 800, 700, 600, 500]
    std = {1000: 110, 950: 540, 925: 760, 900: 990, 850: 1460, 800: 1950,
           700: 3010, 600: 4200, 500: 5570}
    n = 400
    gh = np.stack([std[p] + rng.normal(0, 60, n) for p in levels])
    t = np.stack([15 - 6.5 * std[p] / 1000 + rng.normal(0, 3, n) for p in levels])
    rh = np.stack([rng.uniform(5, 100, n) for _ in levels])
    sp = rng.uniform(450, 1045, n)
    # Holes: missing heights, a missing temperature at the surface level,
    # no RH at all on some columns, a bad surface pressure.
    gh[0, :40] = np.nan
    gh[3, 40:60] = np.nan
    t[0, 60:80] = np.nan
    t[1, :40] = np.nan
    rh[:, 80:100] = np.nan
    sp[100] = np.nan
    sp[101] = 0.0
    grid = model_surface_height_m_grid(levels, gh, sp, temperature_c=t, relative_humidity_pct=rh)
    for k in range(n):
        column = [
            SimpleNamespace(
                pressure_hpa=p,
                geopotential_height_m=None if np.isnan(gh[i, k]) else float(gh[i, k]),
                temperature_c=None if np.isnan(t[i, k]) else float(t[i, k]),
                relative_humidity_pct=None if np.isnan(rh[i, k]) else float(rh[i, k]),
            )
            for i, p in enumerate(levels)
        ]
        spk = None if np.isnan(sp[k]) else float(sp[k])
        expected = model_surface_height_m(column, spk) if spk is not None else None
        if expected is None:
            assert np.isnan(grid[k]), k
        else:
            assert grid[k] == pytest.approx(expected, abs=1e-6), k


def test_vectorised_orography_level_order_does_not_matter():
    levels = [500, 850, 1000, 700]
    gh = np.array([[5570.0], [1460.0], [110.0], [3010.0]])
    a = model_surface_height_m_grid(levels, gh, np.array([900.0]))
    b = model_surface_height_m_grid(sorted(levels), gh[np.argsort(levels)], np.array([900.0]))
    assert a[0] == pytest.approx(b[0])
    assert 900 < a[0] < 1460


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


def test_sentinels_hcct_only_literal_9999_others_capped():
    hcct = np.array([9999.0, 9999.4, 10500.0, 3000.0, np.nan])
    out = drop_sentinels("hcct", hcct)
    assert np.isnan(out[0]) and np.isnan(out[1]) and np.isnan(out[4])
    assert out[2] == 10500.0 and out[3] == 3000.0
    deg0l = np.array([9999.0, 12000.0, 2500.0, -150.0])
    out = drop_sentinels("deg0l", deg0l)
    assert np.isnan(out[0]) and np.isnan(out[1])
    assert out[2] == 2500.0 and out[3] == -150.0  # below the model's ground: kept
    msl = agl_to_msl("cbh", np.array([800.0, 9999.0]), np.array([1200.0, 1200.0]))
    assert msl[0] == 2000.0 and np.isnan(msl[1])
    assert np.isnan(agl_to_msl("degm10l", None, np.zeros(2))).all()


def test_rates_follow_the_real_gap_across_cadence_changes():
    available = list(range(0, 91)) + list(range(93, 145, 3)) + list(range(150, 241, 6))
    assert previous_step(available, 0) is None
    assert previous_step(available, 24) == 23
    assert previous_step(available, 90) == 89
    assert previous_step(available, 93) == 90
    assert previous_step(available, 117) == 114
    assert previous_step(available, 150) == 144
    # 3 mm in 3 h is 1 mm/h, not 3.
    r = rate_mm_h(np.array([0.010]), np.array([0.007]), 3)
    assert r[0] == pytest.approx(1.0)
    assert rate_mm_h(np.array([0.0069999]), np.array([0.007]), 1)[0] == 0.0
    with pytest.raises(ValueError):
        rate_mm_h(np.zeros(1), np.zeros(1), 0)


def _wide_low(depth, sigma_km, lat0, lon0, base=1015.0, gradient=0.0):
    la, lo = np.meshgrid(frame.WIDE_LAT, frame.WIDE_LON, indexing="ij")
    dy = (la - lat0) * 111.2
    dx = (lo - lon0) * 111.2 * np.cos(np.radians(lat0))
    return base - depth * np.exp(-(dx ** 2 + dy ** 2) / (2 * sigma_km ** 2)) + gradient * la


def test_closed_low_and_high_found():
    msl = _wide_low(20.0, 400.0, 55.0, -20.0) + _wide_low(-15.0, 500.0, 45.0, 20.0, base=0.0)
    cs = find_centres(msl, frame.WIDE_LAT, frame.WIDE_LON)
    lows = [c for c in cs if c.kind == "L"]
    highs = [c for c in cs if c.kind == "H"]
    assert len(lows) == 1 and len(highs) == 1
    assert lows[0].lat == pytest.approx(55.0, abs=0.3) and lows[0].lon == pytest.approx(-20.0, abs=0.3)
    assert lows[0].closed_by == "250km" and not lows[0].outside
    assert highs[0].lat == pytest.approx(45.0, abs=0.3)


def test_broad_shallow_low_closes_on_the_outer_ring():
    # 5 hPa deep, σ 400 km: 0.9 hPa rise at 250 km, 2.3 hPa at 450 km.
    msl = _wide_low(5.0, 400.0, 50.0, 10.0)
    cs = [c for c in find_centres(msl, frame.WIDE_LAT, frame.WIDE_LON) if c.kind == "L"]
    assert len(cs) == 1 and cs[0].closed_by == "450km"


def test_open_gradient_gives_no_centre_and_edge_low_is_outside():
    # A plain north-south gradient: no closed centre anywhere inside.
    msl = 1030.0 - 0.8 * (np.meshgrid(frame.WIDE_LAT, frame.WIDE_LON, indexing="ij")[0] - 35.0)
    assert [c for c in find_centres(msl, frame.WIDE_LAT, frame.WIDE_LON) if not c.outside] == []
    # A deep low centred west of the frame: kept on the edge, labelled outside.
    msl = _wide_low(30.0, 600.0, 58.0, -52.0)
    lows = [c for c in find_centres(msl, frame.WIDE_LAT, frame.WIDE_LON) if c.kind == "L"]
    assert len(lows) == 1 and lows[0].outside and lows[0].closed_by is None
    assert lows[0].lon == pytest.approx(-45.0)


def test_missing_data_window_needs_80_percent():
    msl = _wide_low(20.0, 400.0, 50.0, 0.0)
    holed = msl.copy()
    i = int(np.argmin(np.abs(frame.WIDE_LAT - 50.0)))
    j = int(np.argmin(np.abs(frame.WIDE_LON - 0.0)))
    holed[i - 9:i + 10, j:j + 16] = np.nan  # ~half the window, centre kept
    assert any(c.kind == "L" for c in find_centres(msl, frame.WIDE_LAT, frame.WIDE_LON))
    assert not any(
        c.kind == "L" and not c.outside
        for c in find_centres(holed, frame.WIDE_LAT, frame.WIDE_LON)
    )


def test_convection_gate_is_the_advisory_constant():
    from weatherbrief.analysis.sounding.convective import _FIRING_PRECIP_MM_H

    cp = np.array([[_FIRING_PRECIP_MM_H, _FIRING_PRECIP_MM_H + 0.01, np.nan]])
    assert firing_cells(cp).tolist() == [[False, True, False]]


def _towers(cp, top, base, lat=None, lon=None):
    lat = frame.EUROPE_LAT[:20] if lat is None else lat
    lon = frame.EUROPE_LON[:20] if lon is None else lon
    return find_towers(cp, top, base, lat, lon)


def test_convection_columns_need_deep_tops_and_hcct():
    cp = np.zeros((20, 20))
    top = np.full((20, 20), np.nan)
    base = np.full((20, 20), 900.0)
    cp[2:4, 2:4] = 2.0
    top[2:4, 2:4] = 4000.0          # FL131: shallow shower, no column
    cp[10:12, 10:12] = 3.0
    top[10:12, 10:12] = 9000.0      # FL295: column
    cp[15:17, 2:4] = 1.0            # cp but no hcct: precipitation only
    towers = _towers(cp, top, base)
    assert len(towers) == 1
    t = towers[0]
    assert t.top_m == 9000.0 and t.base_m == 900.0 and t.n_cells == 4
    assert t.cp_max_mm_h == 3.0


def test_convection_splits_large_groups_into_tiles():
    lat, lon = frame.EUROPE_LAT[:20], frame.EUROPE_LON[:20]
    cp = np.full((20, 20), 1.0)         # ~180,000 km² of firing cells
    top = np.full((20, 20), 7000.0)
    towers = _towers(cp, top, np.full((20, 20), 800.0), lat, lon)
    assert len(towers) == 16            # 5 × 5-cell tiles
    assert all(t.area_km2 <= 20000.0 for t in towers)


def test_cloud_phase_and_icing_proxy():
    liq = np.array([0.0, 1e-4, 0.0, 6e-5, 5e-7])
    ice = np.array([0.0, 0.0, 1e-4, 4e-5, 3e-7])
    ph = cloud_phase(liq, ice)
    assert ph.tolist() == [PHASE_NONE, PHASE_LIQUID, PHASE_ICE, PHASE_MIXED, PHASE_NONE]
    t_k = np.full(5, 273.15 - 10.0)
    cc = np.full(5, 80.0)
    ice_flag = icing_proxy(ph, t_k, cc)
    assert ice_flag.tolist() == [False, True, False, True, False]
    # Too warm, too cold, too little cloud.
    assert not icing_proxy(np.array([PHASE_LIQUID]), np.array([274.0]), np.array([80.0]))[0]
    assert not icing_proxy(np.array([PHASE_MIXED]), np.array([273.15 - 25]), np.array([80.0]))[0]
    assert not icing_proxy(np.array([PHASE_LIQUID]), np.array([268.0]), np.array([20.0]))[0]
    b = phase_byte(ph, ice_flag)
    assert b[1] == PHASE_LIQUID | ICING_BIT and b[2] == PHASE_ICE
    assert cloud_pct_for_scene(np.array([0.29, 0.3, np.nan])).tolist()[:2] == [0.0, 30.0]


def test_front_links_and_symbols():
    def line(kind, lon0, lats):
        vs = [FrontVertex(lat=float(la), lon=lon0, gradient=1.0, delta_theta_e=1.0,
                          advection=-1.0) for la in lats]
        return FrontPolyline(kind=kind, vertices=vs, length_km=500.0,
                             mean_gradient=1.0, mean_delta_theta_e=1.0)

    lats = np.arange(45.0, 50.01, 0.5)
    lower_cold = line("cold", 2.0, lats)
    upper_cold = line("cold", 1.0, lats)        # ~78 km west: the cold side
    far_cold = line("cold", -3.0, lats)         # ~390 km: too far
    upper_warm = line("warm", 1.0, lats)
    (links, symbols), = link_levels([lower_cold], [far_cold, upper_cold, upper_warm])
    assert len(links) == lats.size - 1
    assert all(m == 1 for _, m, _, _ in links)
    # North-going line, cold air to the west: triangles point east (right).
    assert {side for _, side in symbols} == {-1}
    (wl, ws), = link_levels([line("warm", 2.0, lats)], [upper_cold, upper_warm])
    assert all(m == 1 for _, m, _, _ in wl) and {side for _, side in ws} == {1}
    (ql, qs), = link_levels([line("quasi-stationary", 2.0, lats)],
                            [line("quasi-stationary", 1.0, lats)])
    assert len(ql) == lats.size - 1 and qs == []
    (nl, ns), = link_levels([lower_cold], [far_cold])
    assert nl == [] and ns == []


def test_open_data_index_must_be_the_same_run():
    line = {"domain": "g", "date": "20261212", "time": "0000", "step": "24",
            "levtype": "sfc", "param": "msl", "_offset": 10, "_length": 20}
    other = dict(line, param="2t")
    text = "\n".join(json.dumps(x) for x in (other, line))
    assert msl_index_entry(text, INIT, 24)["_offset"] == 10
    assert msl_index_entry(text, INIT + timedelta(hours=12), 24) is None
    assert msl_index_entry(text, INIT, 27) is None


def test_open_data_tries_mirrors_in_order(monkeypatch):
    monkeypatch.delenv(wide_msl_mod.OPEN_DATA_BASE_ENV, raising=False)
    tried = []
    good = np.ones((2, 2))

    def fake(session, base, init, step):
        tried.append(base)
        return good if base == wide_msl_mod.DEFAULT_OPEN_DATA_BASES[1] else None

    monkeypatch.setattr(wide_msl_mod, "_fetch_from", fake)
    assert wide_msl_mod.fetch_open_data_msl(INIT, 6, session=object()) is good
    assert tried == list(wide_msl_mod.DEFAULT_OPEN_DATA_BASES[:2])   # AWS not reached

    tried.clear()
    monkeypatch.setattr(wide_msl_mod, "_fetch_from", lambda *a: tried.append(a[1]))
    assert wide_msl_mod.fetch_open_data_msl(INIT, 6, session=object()) is None
    assert tried == list(wide_msl_mod.DEFAULT_OPEN_DATA_BASES)


def test_open_data_env_replaces_the_mirrors(monkeypatch):
    monkeypatch.setenv(wide_msl_mod.OPEN_DATA_BASE_ENV, "https://a.example/x/, https://b.example")
    assert wide_msl_mod.open_data_bases() == ["https://a.example/x", "https://b.example"]
    assert wide_msl_mod.open_data_stem(INIT, 24).startswith("https://a.example/x/20261212/00z/")


def test_open_data_get_gives_up_on_a_throttling_mirror(monkeypatch):
    monkeypatch.setattr(wide_msl_mod.time, "sleep", lambda s: None)
    calls = []

    class Throttled:
        def get(self, url, headers=None, timeout=None):
            calls.append(url)
            return type("R", (), {"status_code": 503, "content": b""})()

    assert wide_msl_mod._get(Throttled(), "https://x/y.index") is None
    assert len(calls) == wide_msl_mod._ATTEMPTS


# ---------------------------------------------------------------------------
# Format
# ---------------------------------------------------------------------------


def test_encode_round_trip_within_quantisation():
    rng = np.random.default_rng(3)
    msl = rng.uniform(960, 1045, (5, 7))
    gh = rng.uniform(1200, 1700, (5, 7))
    wind = rng.uniform(-80, 80, (5, 7))
    msl[0, 0] = np.nan
    data = encode_step(
        {"model": "ecmwf", "init": "x", "step": 3, "towers": [{"top_m": 9000}]},
        [("msl", msl, Quant("int16", 0.1)),
         ("gh", gh, Quant("uint8", 25.0, relative=True)),
         ("u", wind, Quant("int8", 0.5))],
    )
    header, arrays = decode_step(data)
    assert header["towers"] == [{"top_m": 9000}] and header["format"] == 1
    assert np.isnan(arrays["msl"][0, 0])
    np.testing.assert_allclose(arrays["msl"][1:], msl[1:], atol=0.05 + 1e-4)
    np.testing.assert_allclose(arrays["gh"], gh, atol=12.5 + 1e-3)
    np.testing.assert_allclose(arrays["u"], np.clip(wind, -63.5, 63.5), atol=0.25 + 1e-4)
    assert all(spec["offset"] % 4 == 0 for spec in header["arrays"])


def test_decoder_reads_every_listed_format_and_ignores_additions(monkeypatch):
    """Archived runs keep their build-day format: a bump must not orphan them."""
    from weatherbrief.atmos3d import encode as enc

    v1 = encode_step({"model": "ecmwf", "future_key": {"x": 1}},
                     [("msl", np.ones((3, 4)), Quant("int16", 0.1))])
    # A later writer (version 2) while the reader still lists 1 and 2.
    monkeypatch.setattr(enc, "FORMAT_VERSION", 2)
    monkeypatch.setattr(enc, "READ_FORMATS", frozenset({1, 2}))
    v2 = encode_step({"model": "ecmwf"}, [("msl", np.ones((3, 4)), Quant("int16", 0.1))])
    assert decode_header(v1)[0]["format"] == 1
    assert decode_header(v2)[0]["format"] == 2
    # Unknown header keys are carried, not refused (additions keep the version).
    assert decode_header(v1)[0]["future_key"] == {"x": 1}
    # A version the reader does not list is refused with a clear message.
    monkeypatch.setattr(enc, "READ_FORMATS", frozenset({1}))
    with pytest.raises(A3DFormatError, match="unknown format version 2"):
        decode_header(v2)


def test_decode_header_rejects_torn_and_forged_files():
    data = encode_step({"a": 1}, [("x", np.ones((10, 10)), Quant("uint8"))])
    decode_header(data)
    with pytest.raises(A3DFormatError):
        decode_header(data[:-4])           # torn: array past end of file
    with pytest.raises(A3DFormatError):
        decode_header(b"NOPE" + data[4:])
    with pytest.raises(A3DFormatError):
        decode_header(data[:20])


# ---------------------------------------------------------------------------
# Build, end to end on a synthetic ECPDS run
# ---------------------------------------------------------------------------

_STD_GH = {1000: 110, 950: 540, 925: 760, 900: 990, 850: 1460, 800: 1950, 700: 3010,
           600: 4200, 500: 5570, 400: 7180, 300: 9160, 250: 10360, 200: 11780}
_MOUNTAIN = dict(lat=(46.0, 47.0), lon=(7.0, 9.0))   # sp 850 hPa → ground ≈ 1460 m
_STORM = dict(lat=(48.0, 48.5), lon=(2.0, 2.5))
# A second storm on the Nordic grid (#1086): Stockholm–Helsinki.
_NORDIC_STORM = dict(lat=(60.5, 61.0), lon=(20.0, 20.5))
_HOURS = (0, 3, 6)
# The ECPDS delivery: Europe (35–60°N) then Nordic (60–71.5°N from 2.5°E),
# sharing the 60°N row. Europe first, so it wins on that row.
_AREAS = (EUROPE_60, NORDIC)


def _storm(la, lo):
    return _in(_STORM, la, lo) | _in(_NORDIC_STORM, la, lo)


def _in(box, la, lo):
    return (la >= box["lat"][0]) & (la <= box["lat"][1]) & (lo >= box["lon"][0]) & (lo <= box["lon"][1])


def _codes(a):
    """The stored codes of a byte array; nodata cells (outside the model) left out."""
    return set(np.unique(a[np.isfinite(a)]))


def _ecpds_name(feed, init, step):
    valid = init + timedelta(hours=step)
    return f"brg_{feed}_ifs-ens-cf_od_oper_fc_{init:%Y%m%dT%H%M%SZ}_{valid:%Y%m%dT%H%M%SZ}_{step}h"


def _write_a1(path, step):
    buf = io.BytesIO()

    def sfc(short, tol, fn):
        for area in _AREAS:
            write(buf, sample="regular_ll_sfc_grib2", short=short, type_of_level=tol, level=0,
                  area=area, values=lambda la, lo: fn(*np.meshgrid(la, lo, indexing="ij")))

    def low(la, lo):
        d2 = ((la - 52.0) * 111.2) ** 2 + ((lo - 5.0) * 111.2 * 0.62) ** 2
        return (1015.0 - 20.0 * np.exp(-d2 / (2 * 350.0 ** 2))) * 100.0

    sfc("msl", "meanSea", low)
    sfc("sp", "surface", lambda la, lo: np.where(_in(_MOUNTAIN, la, lo), 85000.0, 101300.0))
    sfc("tcc", "entireAtmosphere", lambda la, lo: np.full(la.shape, 0.5))
    sfc("deg0l", "isothermal", lambda la, lo: np.where(lo < -10, 9999.0, 1500.0))
    sfc("degm10l", "isothermal", lambda la, lo: np.full(la.shape, 3000.0))
    sfc("hcct", "surface", lambda la, lo: np.where(_storm(la, lo), 9000.0, 9999.0))
    sfc("cbh", "cloudBase", lambda la, lo: np.full(la.shape, 800.0))
    sfc("mlcape100", "mixedLayerParcel", lambda la, lo: np.zeros(la.shape))
    # Accumulated since init: 2 mm/h in the storm box, nothing else.
    sfc("cp", "surface", lambda la, lo: np.where(_storm(la, lo), 0.002 * step, 0.0))
    sfc("tp", "surface", lambda la, lo: np.where(_in(_STORM, la, lo), 0.003 * step, 0.0))
    sfc("ptype", "surface", lambda la, lo: np.where(_in(_STORM, la, lo), 1.0, 0.0))
    path.write_bytes(buf.getvalue())


def _write_a2(path):
    buf = io.BytesIO()
    for p, z in _STD_GH.items():
        consts = {
            # 700 hPa near saturation, so the SFIP icing volume (#1087) has a cell.
            "gh": z, "t": 288.15 - 0.0065 * z, "r": 98.0 if p == 700 else 70.0,
            "u": 10.0, "v": -5.0,
            "w": 0.1, "cc": 0.6 if p in (850, 700) else 0.0,
            "clwc": 1e-4 if p == 700 else 0.0, "ciwc": 1e-5 if p == 700 else 0.0,
        }
        for var, val in consts.items():
            for area in _AREAS:
                write(buf, sample="regular_ll_pl_grib2", short=var, type_of_level="isobaricInhPa",
                      level=p, area=area,
                      values=lambda la, lo, _v=val: np.full((la.size, lo.size), float(_v)))
    path.write_bytes(buf.getvalue())


@pytest.fixture(scope="module")
def ecmwf_run(tmp_path_factory):
    d = tmp_path_factory.mktemp("ecmwf")
    a2 = d / "a2.tmpl"
    _write_a2(a2)
    for h in range(0, _HOURS[-1] + 1):
        _write_a1(d / _ECPDS_NAME_A1(h), h)
    for h in _HOURS:
        (d / _ecpds_name("a2", INIT, h)).write_bytes(a2.read_bytes())
    a2.unlink()
    (d / f".ready_{INIT:%Y%m%d}_{INIT:%H}z").write_text("files=1/1")
    return d


def _ECPDS_NAME_A1(h):
    return _ecpds_name("a1", INIT, h)


@pytest.fixture(scope="module")
def built(ecmwf_run, tmp_path_factory):
    out = tmp_path_factory.mktemp("atmos3d")
    hewson = tmp_path_factory.mktemp("hewson")
    r = build_run(output_dir=out, ecmwf_dir=ecmwf_run, hewson_dir=hewson, hours=_HOURS,
                  workers=1, use_open_data=False, now=INIT + timedelta(hours=8))
    return r, out


def test_build_writes_every_step_and_the_manifest(built):
    r, out = built
    assert r.skipped_reason is None and not r.failed and r.written == len(_HOURS)
    assert sorted(r.wide_fallback) == list(_HOURS)   # open data off: every step on ECPDS
    d = run_dir(INIT, out)
    manifest = json.loads((d / MANIFEST_NAME).read_text())
    assert [s["hour"] for s in manifest["steps"]] == list(_HOURS)
    assert manifest["fronts"]["status"] == "no-hewson-snapshot"
    assert list_runs(out)[0]["init"] == "2026-12-12T00:00:00Z"


def test_build_step_content(built):
    _, out = built
    header, arrays = decode_step((run_dir(INIT, out) / step_name(6)).read_bytes())
    assert header["valid"] == "2026-12-12T06:00:00Z" and header["step"] == 6
    assert header["provenance"]["wide_msl"] == "ecpds-europe+nordic"
    assert header["rules"]["rate_gap_h"] == 1      # a1 hourly: f005 → f006
    lat, lon = frame.EUROPE_LAT, frame.EUROPE_LON
    la, lo = np.meshgrid(lat, lon, indexing="ij")
    mountain = _in(_MOUNTAIN, la, lo)
    # Model ground from the gh column at sp: 850 hPa → the 850 hPa height.
    assert np.nanmean(arrays["zs"][mountain]) == pytest.approx(1460.0, abs=13.0)
    assert np.nanmax(np.abs(arrays["zs"][~mountain & (lo > 0)])) < 150.0
    # deg0l: AGL + ground; 9999 sentinel west of 10°W is nodata.
    assert np.isnan(arrays["deg0l"][lo < -10]).all()
    assert np.nanmean(arrays["deg0l"][mountain]) == pytest.approx(2960.0, abs=13.0)
    # Rates: 2 mm/h convective in the storm boxes, 0 elsewhere.
    storm = _storm(la, lo)
    np.testing.assert_allclose(arrays["cp"][storm], 2.0, atol=0.05)
    assert np.nanmax(arrays["cp"][~storm]) == 0.0
    # Two towers, one per storm box (the second on the Nordic grid): top hcct
    # 9000 m AGL over sea-level ground.
    towers = sorted(header["towers"], key=lambda t: t["lat"])
    assert len(towers) == 2 and towers[1]["lat"] > 60.0
    for t in towers:
        assert 8900 < t["top_m"] < 9150 and t["base_m"] == pytest.approx(800, abs=150)
    # Cloud: 60 % at 850/700, none elsewhere; icing on the 700 hPa liquid cloud.
    assert np.nanmax(arrays["cc_850"]) == 60.0 and np.nanmax(arrays["cc_500"]) == 0.0
    assert _codes(arrays["phase_700"]) == {float(PHASE_LIQUID | ICING_BIT)}
    # SFIP-paper (#1087): -4.6 °C, 98 %, 0.1 g/kg liquid, weak sinking at 700
    # hPa scores 44 = MODERATE; 850 hPa has cloud but no liquid water: none.
    assert header["rules"]["icing"] == "sfip-paper"
    assert _codes(arrays["icing_700"]) == {2.0}
    assert _codes(arrays["icing_850"]) == {0.0}
    assert {f"icing_{p}" for p in frame.ICING_LEVELS} <= set(arrays)
    assert "icing_300" not in arrays
    # Shade (#1100): the 700 hPa deck has nothing above it, only half its own
    # 0.11 g/kg over 100 hPa = 0.056 kg/m² → 1 − e^(−0.187); the 850 deck (no
    # condensate of its own) sits under the whole 0.112 kg/m² → 1 − e^(−0.374).
    assert header["rules"]["shade"]["w0_kg_m2"] == pytest.approx(0.3)
    assert {f"shade_{p}" for p in frame.CLOUD_LEVELS} == {k for k in arrays if k.startswith("shade_")}
    cloud = arrays["cc_850"] >= 30
    np.testing.assert_allclose(arrays["shade_700"][arrays["cc_700"] >= 30], 0.170, atol=0.004)
    np.testing.assert_allclose(arrays["shade_850"][cloud], 0.312, atol=0.004)
    assert np.isnan(arrays["shade_850"][np.isnan(arrays["cc_850"])]).all()   # NW corner
    # The low: one closed L near 52N 5E.
    lows = [c for c in header["centres"] if c["kind"] == "L" and not c["outside"]]
    assert len(lows) == 1 and abs(lows[0]["lat"] - 52.0) < 0.5
    # Wide frame filled where Europe / Nordic exist, nodata west of 17.5°W.
    wide = arrays["wide_msl"]
    assert np.isnan(wide[:, 0]).all() and np.isfinite(wide[0, frame.WIDE_LON.size // 2])
    assert np.nanmax(arrays["u_850"]) == 10.0 and np.nanmin(arrays["v_250"]) == -5.0


def test_step0_has_no_rate_and_the_file_stays_small(built):
    _, out = built
    data = (run_dir(INIT, out) / step_name(0)).read_bytes()
    _, arrays = decode_step(data)
    assert np.isnan(arrays["cp"]).all()
    # ~2.9 MB raw on the 147 × 229 lattice with the extra cloud levels
    # (#1162; 2.4 MB with shade_<p> before them, #1100; 1.8 MB before that,
    # 1.3 MB at 99 rows). Mostly zeros: gzip takes it away. Inbox cap: 4 MiB.
    assert len(data) < 3_100_000


def test_extra_cloud_levels_are_listed_apart_and_written_last(built):
    """#1162: 950/900/800 hPa under ``cloud_levels``; ``levels`` and the
    arrays installed apps read keep their list and their order."""
    _, out = built
    header, arrays = decode_step((run_dir(INIT, out) / step_name(6)).read_bytes())
    assert header["levels"] == list(frame.LEVELS)
    assert header["cloud_levels"] == [950, 900, 800]
    names = [a["name"] for a in header["arrays"]]
    first_extra = names.index("gh_950")
    assert all(not n.endswith(("_950", "_900", "_800")) for n in names[:first_extra])
    for L in (950, 900, 800):
        assert {f"gh_{L}", f"cc_{L}", f"phase_{L}", f"icing_{L}", f"shade_{L}"} <= set(names[first_extra:])
    # Heights sit between the neighbouring drawn levels.
    assert np.nanmean(arrays["gh_925"]) < np.nanmean(arrays["gh_900"]) < np.nanmean(arrays["gh_850"])


def test_build_stitches_nordic_and_leaves_the_north_west_corner_empty(built):
    """#1086: Europe + Nordic on one lattice; nodata only where no grid is."""
    _, out = built
    header, arrays = decode_step((run_dir(INIT, out) / step_name(6)).read_bytes())
    assert header["frame"]["europe"]["n_lat"] == frame.EUROPE_LAT.size == 147
    la, lo = np.meshgrid(frame.EUROPE_LAT, frame.EUROPE_LON, indexing="ij")
    corner = (la > 60.0) & (lo < 2.5)
    assert corner.any()
    europe = [s["name"] for s in header["arrays"] if s["shape"][0] == frame.EUROPE_LAT.size]
    assert {"zs", "msl", "gh_500", "cc_850", "phase_700", "u_850", "cp", "w_700"} <= set(europe)
    for name in europe:
        assert np.isnan(arrays[name][corner]).all(), name
    # Everywhere else every always-defined field is finite, the 60°N row included.
    for name in ("msl", "zs", "gh_850", "gh_200", "cc_850", "phase_700", "u_250", "tp", "cp"):
        assert np.isfinite(arrays[name][~corner]).all(), name
    # Values on the Nordic part are its own (cloud, wind, ground).
    nordic = (la > 60.0) & (lo >= 2.5)
    assert np.nanmax(arrays["cc_850"][nordic]) == 60.0 and np.nanmin(arrays["u_850"][nordic]) == 10.0
    # Centres from the wide frame and towers are finite and off the corner.
    for c in header["centres"]:
        assert np.isfinite([c["lat"], c["lon"]]).all()
    for t in header["towers"]:
        assert np.isfinite([t["lat"], t["lon"], t["top_m"]]).all()
        assert not (t["lat"] > 60.0 and t["lon"] < 2.5)


def test_rebuild_is_skipped_and_old_runs_purged(ecmwf_run, built):
    r0, out = built
    r = build_run(output_dir=out, ecmwf_dir=ecmwf_run, hours=_HOURS, workers=1,
                  use_open_data=False, now=INIT + timedelta(hours=8))
    assert r.skipped_reason == "exists"
    stale = run_dir(INIT - timedelta(days=3), out)
    stale.mkdir(parents=True)
    assert purge_old_runs(out, now=INIT + timedelta(hours=8)) == 1 and not stale.exists()


def test_build_reads_fronts_from_the_hewson_snapshot(ecmwf_run, tmp_path):
    from test_api_hewson_map import _write_front_snapshot

    # The synthetic Hewson snapshot is for another init; copy it to ours.
    hewson = tmp_path / "hewson"
    src = _write_front_snapshot(tmp_path / "tmp_hewson")
    from weatherbrief.hewson.precompute import snapshot_path

    dest = snapshot_path("ecmwf", int(INIT.timestamp()), hewson)
    dest.parent.mkdir(parents=True)
    dest.write_bytes(src.read_bytes())
    r = build_run(output_dir=tmp_path / "out", ecmwf_dir=ecmwf_run, hewson_dir=hewson,
                  hours=_HOURS, workers=1, use_open_data=False, now=INIT)
    assert not r.failed
    header, _ = decode_step((run_dir(INIT, tmp_path / "out") / step_name(6)).read_bytes())
    fronts = header["fronts"]
    assert fronts["status"] == "ok" and fronts["experimental"]
    lines = fronts["levels"]["850"]
    assert lines and lines[0]["kind"] == "cold"
    # Placed at the 850 hPa height; vertical front, so every segment links up.
    assert {p[2] for p in lines[0]["points"]} == {1460}
    assert len(lines[0]["links"]) == len(lines[0]["points"]) - 1


# ---------------------------------------------------------------------------
# Fronts identical to the 2D endpoint
# ---------------------------------------------------------------------------

from test_api_hewson_map import (  # noqa: E402,F401
    _INIT_ISO,
    _write_front_snapshot,
    app_db,
    client,
    client_anon,
    hewson_data_dir,
    hewson_env,
)


@pytest.mark.parametrize("level", [925, 850, 700])
def test_snapshot_fronts_identical_to_endpoint(client, hewson_data_dir, level):
    from weatherbrief.atmos3d.fronts import fronts_payload, step_front_lines

    path = _write_front_snapshot(hewson_data_dir / "hewson")
    body = client.get("/api/hewson-map/fronts", params={
        "model": "ecmwf", "init": _INIT_ISO, "level": level, "hour": 6, "gate": "default",
    }).json()
    lines = step_front_lines(path, [6], hewson_dir=hewson_data_dir / "hewson")[6]
    payload = fronts_payload(lines, {}, frame.EUROPE_LAT, frame.EUROPE_LON)
    ours = [[p[:2] for p in line["points"]] for line in payload["levels"][str(level)]]
    assert ours == [f["coordinates"] for f in body["fronts"]]
    assert ours  # the synthetic front is found


# ---------------------------------------------------------------------------
# Inbox
# ---------------------------------------------------------------------------


def _mirror(built, tmp_path):
    import shutil

    _, out = built
    inbox = tmp_path / "inbox"
    shutil.copytree(out, inbox)
    return inbox, inbox / "ecmwf" / "2026-12-12T00:00:00Z"


def test_ingest_copies_a_complete_valid_run(built, tmp_path):
    inbox, _ = _mirror(built, tmp_path)
    dest = tmp_path / "local"
    r = ingest_inbox(inbox, dest, now=INIT + timedelta(hours=8))
    assert r.ingested == ["2026-12-12T00:00:00Z"] and not r.rejected
    assert (run_dir(INIT, dest) / MANIFEST_NAME).is_file()
    assert sorted(p.name for p in run_dir(INIT, dest).iterdir()) == sorted(
        [MANIFEST_NAME] + [step_name(h) for h in _HOURS])
    assert ingest_inbox(inbox, dest, now=INIT + timedelta(hours=8)).ingested == []


def test_ingest_rejects_a_torn_step(built, tmp_path):
    inbox, src = _mirror(built, tmp_path)
    p = src / step_name(3)
    p.write_bytes(p.read_bytes()[:-100])
    r = ingest_inbox(inbox, tmp_path / "local", now=INIT + timedelta(hours=8))
    assert r.rejected == [src] and r.ingested == []
    assert not run_dir(INIT, tmp_path / "local").exists()


def test_ingest_waits_for_missing_steps_and_manifest(built, tmp_path):
    inbox, src = _mirror(built, tmp_path)
    (src / step_name(6)).unlink()
    r = ingest_inbox(inbox, tmp_path / "local", now=INIT + timedelta(hours=8))
    assert r.waiting == ["2026-12-12T00:00:00Z"] and not r.rejected
    (src / MANIFEST_NAME).unlink()
    r = ingest_inbox(inbox, tmp_path / "local", now=INIT + timedelta(hours=8))
    assert r.waiting == ["2026-12-12T00:00:00Z"]


def test_ingest_refuses_symlinks_and_oversize(built, tmp_path):
    inbox, src = _mirror(built, tmp_path)
    target = tmp_path / "elsewhere.a3d"
    target.write_bytes((src / step_name(3)).read_bytes())
    (src / step_name(3)).unlink()
    os.symlink(target, src / step_name(3))
    r = ingest_inbox(inbox, tmp_path / "local", now=INIT + timedelta(hours=8))
    assert r.rejected == [src]
    inbox2, src2 = _mirror(built, tmp_path / "b")
    with open(src2 / step_name(0), "ab") as fh:
        fh.truncate(5 * 1024 * 1024)
    r = ingest_inbox(inbox2, tmp_path / "local2", now=INIT + timedelta(hours=8))
    assert r.rejected == [src2]


def test_ingest_skips_runs_past_retention(built, tmp_path):
    inbox, _ = _mirror(built, tmp_path)
    r = ingest_inbox(inbox, tmp_path / "local", now=INIT + timedelta(days=3))
    assert r.ingested == [] and r.rejected == []


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@pytest.fixture
def served(built, hewson_data_dir):
    import shutil

    _, out = built
    shutil.copytree(out, hewson_data_dir / "atmos3d")
    return hewson_data_dir / "atmos3d"


def test_manifest_and_step_endpoints(client, served):
    m = client.get("/api/atmos3d/manifest").json()
    assert m["model"] == "ecmwf" and m["runs"][0]["init"] == "2026-12-12T00:00:00Z"
    r = client.get("/api/atmos3d/step", params={"init": "2026-12-12T00:00:00Z", "hour": 3})
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/octet-stream"
    assert "immutable" in r.headers["cache-control"]
    assert decode_header(r.content)[0]["step"] == 3


def test_step_endpoint_errors(client, served):
    assert client.get("/api/atmos3d/step", params={"init": "2026-12-12T00:00:00Z", "hour": 9}).status_code == 404
    assert client.get("/api/atmos3d/step", params={"init": "../../etc", "hour": 0}).status_code == 400
    assert client.get("/api/atmos3d/step", params={"model": "gfs", "init": "2026-12-12T00:00:00Z", "hour": 0}).status_code == 400
    assert client.get("/api/atmos3d/manifest", params={"model": "../x"}).status_code == 400


def test_step_endpoint_refuses_runs_without_manifest(client, served):
    (run_dir(INIT, served) / MANIFEST_NAME).unlink()
    r = client.get("/api/atmos3d/step", params={"init": "2026-12-12T00:00:00Z", "hour": 0})
    assert r.status_code == 404
    assert client.get("/api/atmos3d/manifest").json()["runs"] == []


def test_endpoints_require_auth(client_anon):
    assert client_anon.get("/api/atmos3d/manifest").status_code == 401
    assert client_anon.get("/api/atmos3d/step", params={"init": "2026-12-12T00:00:00Z", "hour": 0}).status_code == 401


def test_terrain_endpoint_serves_the_newest_runs_ground(client, served):
    import base64

    import numpy as np

    r = client.get("/api/atmos3d/terrain")
    assert r.status_code == 200
    assert "max-age" in r.headers["cache-control"]
    body = r.json()
    assert body["model"] == "ecmwf" and body["init"] == "2026-12-12T00:00:00Z"
    lat = body["lattice"]
    assert (lat["n_lat"], lat["n_lon"]) == (147, 229)
    q = np.frombuffer(base64.b64decode(body["b64"]), dtype=np.uint8).reshape(147, 229)
    _, arrays = decode_step((run_dir(INIT, served) / step_name(0)).read_bytes())
    zs = arrays["zs"]
    ok = np.isfinite(zs)
    # 25 m steps, sea level and below at 0, NaN as nodata.
    assert np.all(np.abs(q[ok].astype(float) * body["step_m"] - np.maximum(zs[ok], 0)) <= body["step_m"] / 2 + 1e-3)
    assert np.all(q[~ok] == body["nodata"])


def test_terrain_endpoint_errors(client, served, client_anon):
    assert client.get("/api/atmos3d/terrain", params={"model": "gfs"}).status_code == 400
    assert client.get("/api/atmos3d/terrain", params={"model": "icon"}).status_code == 404
    assert client_anon.get("/api/atmos3d/terrain").status_code == 401


def test_frame_matches_the_hewson_steps():
    assert len(frame.STEP_HOURS) == 40 and frame.STEP_HOURS[-1] == 117
    assert (frame.EUROPE_LAT.size, frame.EUROPE_LON.size) == (147, 229)
    assert (frame.EUROPE_LAT[0], frame.EUROPE_LAT[-1]) == (35.0, 71.5)
    assert (frame.WIDE_LAT.size, frame.WIDE_LON.size) == (149, 341)


def test_process_pool_build_matches_inline(ecmwf_run, built, tmp_path):
    _, out = built
    # An empty Hewson dir like `built`: the default would read DATA_DIR, which
    # on a dev box can hold a real snapshot for INIT and give real fronts.
    r = build_run(output_dir=tmp_path, ecmwf_dir=ecmwf_run, hewson_dir=tmp_path / "hewson",
                  hours=_HOURS, workers=2, use_open_data=False, now=INIT + timedelta(hours=8))
    assert r.written == len(_HOURS) and not r.failed
    for h in _HOURS:
        a, _ = decode_step((run_dir(INIT, out) / step_name(h)).read_bytes())
        b, _ = decode_step((run_dir(INIT, tmp_path) / step_name(h)).read_bytes())
        assert a == b


@pytest.mark.parametrize("bad_steps", [
    ["f000.a3d"],                                   # entry is not an object
    [{"hour": 0, "file": "f000.a3d", "bytes": "many"}],
    [{"hour": "x", "file": "f000.a3d"}],
    [{"hour": True, "file": "f001.a3d"}],          # bool is not an hour
    [{"hour": 0.0, "file": "f000.a3d"}],
    [{"hour": 0, "file": "f000.a3d", "bytes": 1.5}],
    [{"hour": 999, "file": "f999.a3d"}],             # past the API bound
    [{"hour": 0, "file": "f000.a3d"}, {"hour": 0, "file": "f000.a3d"}],
    [{"hour": 3 * i, "file": f"f{3 * i:03d}.a3d"} for i in range(129)],  # too many
    "nope",
])
def test_malformed_manifest_rejects_the_run_without_blocking_others(built, tmp_path, bad_steps):
    import shutil

    inbox, src = _mirror(built, tmp_path)
    # A second, valid run for a later init alongside the broken one.
    later = src.parent / "2026-12-12T12:00:00Z"
    shutil.copytree(src, later)
    m = json.loads((src / MANIFEST_NAME).read_text())
    m["steps"] = bad_steps
    (src / MANIFEST_NAME).write_text(json.dumps(m))
    r = ingest_inbox(inbox, tmp_path / "local", now=INIT + timedelta(hours=8))
    assert r.rejected[0] == src
    # The later copy carries the wrong init in its headers: rejected too, but
    # it was looked at, i.e. the pass went on after the broken run.
    assert later in r.rejected


def test_manifest_that_is_not_an_object_is_rejected(built, tmp_path):
    inbox, src = _mirror(built, tmp_path)
    (src / MANIFEST_NAME).write_text("[1, 2]")
    r = ingest_inbox(inbox, tmp_path / "local", now=INIT + timedelta(hours=8))
    assert r.rejected == [src]


def test_rejected_run_is_looked_at_again_when_the_node_rebuilds_it(built, tmp_path):
    inbox, src = _mirror(built, tmp_path)
    good = (src / step_name(3)).read_bytes()
    (src / step_name(3)).write_bytes(good[:-100])
    now = INIT + timedelta(hours=8)
    r = ingest_inbox(inbox, tmp_path / "local", now=now)
    skip = set(r.rejected_keys)
    assert ingest_inbox(inbox, tmp_path / "local", skip=skip, now=now).rejected == []
    # The node rebuilds: fixed step, manifest rewritten (new mtime).
    (src / step_name(3)).write_bytes(good)
    manifest = (src / MANIFEST_NAME).read_bytes()
    (src / MANIFEST_NAME).unlink()
    (src / MANIFEST_NAME).write_bytes(manifest)
    st = os.stat(src / MANIFEST_NAME)
    os.utime(src / MANIFEST_NAME, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    r = ingest_inbox(inbox, tmp_path / "local", skip=skip, now=now)
    assert r.ingested == ["2026-12-12T00:00:00Z"]


def test_failed_step_leaves_no_half_run(ecmwf_run, tmp_path, monkeypatch):
    from weatherbrief.atmos3d import build as build_mod

    real = build_mod.build_step

    def flaky(job):
        if job.hour == 3:
            raise RuntimeError("boom")
        return real(job)

    monkeypatch.setattr(build_mod, "build_step", flaky)
    r = build_run(output_dir=tmp_path, ecmwf_dir=ecmwf_run, hours=_HOURS, workers=1,
                  use_open_data=False, now=INIT)
    assert set(r.failed) == {3}
    assert list(run_dir(INIT, tmp_path).iterdir()) == []


def test_tower_risk_follows_the_briefing_ladder():
    ft = 1 / 3.28084
    # FL180–279: MODERATE, HIGH once the convective rain corroborates (> 0.5 mm/h).
    assert tower_risk(20000 * ft, 0.3).value == "moderate"
    assert tower_risk(20000 * ft, 2.0).value == "high"
    # FL280–379: HIGH; corroboration never lifts past HIGH.
    assert tower_risk(30000 * ft, 0.3).value == "high"
    assert tower_risk(30000 * ft, 8.0).value == "high"
    # Only an overshooting ≥FL380 top is EXTREME.
    assert tower_risk(38500 * ft, 0.2).value == "extreme"


def test_tower_dict_carries_its_risk():
    cp = np.zeros((20, 20)); cp[4:6, 4:6] = 3.0
    top = np.full((20, 20), np.nan); top[4:6, 4:6] = 9000.0
    (t,) = _towers(cp, top, np.full((20, 20), 800.0))
    assert t.to_dict()["risk"] == "high"


def test_tower_strength_from_cape_and_lightning():
    # Winter shower: little CAPE, no lightning → weak, whatever its top.
    assert tower_strength(40.0, 0.0) == "weak"
    # Any ECMWF lightning, or MODERATE CAPE on the briefing ladder → moderate.
    assert tower_strength(40.0, 0.05) == "moderate"
    assert tower_strength(450.0, 0.0) == "moderate"
    # HIGH CAPE (≥ 1000 J/kg) → strong.
    assert tower_strength(1200.0, 0.0) == "strong"
    # A step with neither field: no strength (the client draws a neutral grey).
    assert tower_strength(None, None) is None


def test_towers_carry_group_max_cape_and_lightning():
    cp = np.zeros((20, 20)); cp[4:6, 4:6] = 3.0
    top = np.full((20, 20), np.nan); top[4:6, 4:6] = 9000.0
    cape = np.zeros((20, 20)); cape[5, 5] = 700.0
    light = np.zeros((20, 20)); light[4, 4] = 0.2
    (t,) = find_towers(cp, top, np.full((20, 20), 800.0), frame.EUROPE_LAT[:20], frame.EUROPE_LON[:20],
                       mucape_jkg=cape, lightning=light)
    d = t.to_dict()
    assert d["mucape_max_jkg"] == 700 and d["lightning_max"] == 0.2
    assert d["lightning"] is True and d["strength"] == "moderate"
    (bare,) = _towers(cp, top, np.full((20, 20), 800.0))
    assert bare.to_dict()["strength"] is None and bare.to_dict()["lightning"] is None


def test_lightning_flag_matches_the_stored_value():
    from weatherbrief.atmos3d.convection import Tower

    t = Tower(lat=0, lon=0, base_m=None, top_m=9000, n_cells=1, area_km2=1, cp_max_mm_h=1,
              mucape_max_jkg=10, lightning_max=0.004)
    d = t.to_dict()
    assert d["lightning_max"] == 0.0 and d["lightning"] is False and d["strength"] == "weak"
    t.lightning_max = 0.006
    d = t.to_dict()
    assert d["lightning_max"] == 0.01 and d["lightning"] is True and d["strength"] == "moderate"
