"""3D atmosphere snapshot for ICON-EU (#1077): reader, derived fields, build, inbox, API.

A synthetic native grid (jittered 0.2° centres over 34–70.4°N × 19°W–41°E,
narrower than the wide frame on purpose and, like ICON-EU, short of the
Europe lattice's 71.5°N top) and one native-grid GRIB message per
cached file, written under the exact cache names the build plans.
"""

from __future__ import annotations

import json

import shutil
from datetime import timedelta
from types import SimpleNamespace

import numpy as np
import pytest

eccodes = pytest.importorskip("eccodes")

from weatherbrief.atmos3d import frame  # noqa: E402
from weatherbrief.atmos3d import icon as icon_mod  # noqa: E402
from weatherbrief.atmos3d.build import (  # noqa: E402
    MANIFEST_NAME,
    build_run,
    list_runs,
    run_dir,
    step_name,
)
from weatherbrief.atmos3d.clouds import (  # noqa: E402
    ICING_BIT,
    PHASE_ICE,
    PHASE_LIQUID,
    PHASE_MIXED,
    PHASE_NONE,
)
from weatherbrief.atmos3d.encode import decode_header, decode_step  # noqa: E402
from weatherbrief.atmos3d.inbox import ingest_inbox  # noqa: E402
from weatherbrief.fetch.grib import icon_eu_fetch as ief  # noqa: E402
from weatherbrief.fetch.grib import icon_grid  # noqa: E402
from weatherbrief.fetch.grib.icon_grid import IconNativeGrid  # noqa: E402
from weatherbrief.hewson.grib_source import (  # noqa: E402
    read_native_field_on_lattice,
    read_native_levels_on_lattice,
)

from test_atmos3d import INIT  # noqa: E402

UUID = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
_HOURS = (0, 3, 6)
# Checked on the inner box; the fields fill a box 0.4° wider, so nearest
# native cells (0.2° jittered spacing) never reach outside the field.
_STORM = dict(lat=(48.0, 48.5), lon=(2.0, 2.5))
_FZRA = dict(lat=(50.0, 50.5), lon=(10.0, 10.5))


def _grow(box, d=0.4):
    return dict(lat=(box["lat"][0] - d, box["lat"][1] + d), lon=(box["lon"][0] - d, box["lon"][1] + d))


def _codes(a):
    """The stored codes of a byte array; nodata cells (outside the model) left out."""
    return set(np.unique(a[np.isfinite(a)]))


def _z_std(p_hpa: float) -> float:
    return 44330.8 * (1.0 - (p_hpa / 1013.25) ** 0.190263)


def _in(box, la, lo):
    return (la >= box["lat"][0]) & (la <= box["lat"][1]) & (lo >= box["lon"][0]) & (lo <= box["lon"][1])


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    icon_grid.clear_registry()
    icon_grid._MISSING_REPORTED.clear()
    monkeypatch.setenv(ief.ICON_FEED_ENV_VAR, "v1")
    yield
    icon_grid.clear_registry()


def _centres():
    rng = np.random.default_rng(7)
    la, lo = np.meshgrid(np.arange(34.0, 70.5, 0.2), np.arange(-19.0, 41.0, 0.2), indexing="ij")
    return (
        la.ravel() + rng.uniform(-0.05, 0.05, la.size),
        lo.ravel() + rng.uniform(-0.05, 0.05, lo.size),
    )


def _native_msg(values, level: int | None = None) -> bytes:
    gid = eccodes.codes_grib_new_from_samples("GRIB2")
    try:
        if level is not None:   # a model level, set before the grid section
            eccodes.codes_set_string(gid, "typeOfLevel", "generalVerticalLayer")
            eccodes.codes_set(gid, "level", level)
        eccodes.codes_set_string(gid, "centre", "edzw")
        eccodes.codes_set(gid, "gridDefinitionTemplateNumber", 101)
        eccodes.codes_set(gid, "numberOfGridUsed", 47)
        eccodes.codes_set(gid, "numberOfGridInReference", 1)
        eccodes.codes_set_string(gid, "uuidOfHGrid", UUID)
        eccodes.codes_set(gid, "numberOfDataPoints", values.size)
        eccodes.codes_set_values(gid, np.asarray(values, dtype=np.float64))
        return eccodes.codes_get_message(gid)
    finally:
        eccodes.codes_release(gid)


def _value(key, hour, la, lo):
    kind, var, level = key
    if kind == "pl":
        z = _z_std(level)
        const = {
            "t": 288.15 - 0.0065 * z,
            # 700 hPa near saturation, so the SFIP volume (#1100) has a cell.
            "relhum": 98.0 if level == 700 else 70.0, "u": 10.0, "v": -5.0,
            "fi": z * icon_mod.G0, "clc": 60.0 if level in (850, 700, 300) else 0.0,
            "omega": 0.1,
        }[var]
        return np.full(la.shape, const)
    storm, fzra = _in(_grow(_STORM), la, lo), _in(_grow(_FZRA), la, lo)
    if var == "pmsl":
        d2 = ((la - 52.0) * 111.2) ** 2 + ((lo - 5.0) * 111.2 * 0.62) ** 2
        return (1015.0 - 20.0 * np.exp(-d2 / (2 * 350.0 ** 2))) * 100.0
    if var == "ps":
        return np.full(la.shape, 101300.0)
    if var == "hzerocl":
        return np.where(lo < -10, -999.0, 1500.0)
    if var == "tot_prec":
        return np.where(storm, 3.0 * hour, 0.0)
    if var == "rain_con":
        return np.where(storm, 1.5 * hour, 0.0)
    if var == "snow_con":
        return np.where(storm, 0.5 * hour, 0.0)
    if var == "htop_con":
        return np.where(storm, 9000.0, 0.0)
    if var == "hbas_con":
        return np.where(storm, 800.0, 0.0)
    if var == "ww":
        return np.where(storm, 61.0, np.where(fzra, 66.0, 0.0))
    raise KeyError(var)


def _ml_pressure_hpa(level: int) -> float:
    """Synthetic model levels: 35 at 300 hPa down to 74 at 1013 hPa."""
    return 300.0 + (level - 35) * (1013.0 - 300.0) / 39.0


def _ml_value(var: str, level: int, la) -> np.ndarray:
    """QC liquid 0.3 g/kg at 780–920 hPa, QC + QI 0.2 g/kg each at 650–750,
    QI 0.1 g/kg at the top (≤ 330 hPa); nothing elsewhere."""
    p = _ml_pressure_hpa(level)
    if var == "p":
        return np.full(la.shape, p * 100.0)
    if var == "qc":
        v = 3e-4 if 780 < p < 920 else 2e-4 if 650 < p < 750 else 0.0
    else:
        v = 2e-4 if 650 < p < 750 else 1e-4 if p <= 330 else 0.0
    return np.full(la.shape, v)


def _ml_blob(var: str, la) -> bytes:
    """The whole column in a shuffled order, as concurrent downloads leave it."""
    levels = list(range(35, 75))
    np.random.default_rng(3).shuffle(levels)
    return b"".join(_native_msg(_ml_value(var, k, la), level=k) for k in levels)


@pytest.fixture(scope="module")
def icon_cache(tmp_path_factory):
    """``DATA_DIR`` with the grid and every planned file of a 3-step run."""
    mp = pytest.MonkeyPatch()
    mp.setenv(ief.ICON_FEED_ENV_VAR, "v1")
    data = tmp_path_factory.mktemp("icon-data")
    lat, lon = _centres()
    grid = IconNativeGrid(UUID, lat, lon)
    grid.save(icon_grid.grid_cache_path(data / ".cache" / "grib", UUID))
    run = icon_mod.plan_run(INIT, _HOURS, data)
    run.cache_dir.mkdir(parents=True)
    for hour, by_key in run.files.items():
        for key, (_url, name) in by_key.items():
            (run.cache_dir / name).write_bytes(_native_msg(_value(key, hour, lat, lon)))
    for hour, by_var in run.ml_files.items():
        for var, name in by_var.items():
            (run.cache_dir / name).write_bytes(_ml_blob(var, lat))
    mp.undo()
    return data, run


# A session whose HEAD says DWD serves the run; no GET is ever made.
_DWD_UP = SimpleNamespace(head=lambda url, timeout: SimpleNamespace(status_code=200))
_DWD_DOWN = SimpleNamespace(head=lambda url, timeout: SimpleNamespace(status_code=404))


@pytest.fixture(scope="module")
def icon_built(icon_cache, tmp_path_factory):
    mp = pytest.MonkeyPatch()
    mp.setenv(ief.ICON_FEED_ENV_VAR, "v1")
    data, _run = icon_cache
    out = tmp_path_factory.mktemp("atmos3d-icon")
    hewson = tmp_path_factory.mktemp("hewson-empty")
    r = build_run(
        model="icon", init=INIT, output_dir=out, hewson_dir=hewson, hours=_HOURS,
        workers=1, now=INIT + timedelta(hours=8), icon_data_dir=data,
        session=_DWD_UP,  # every file is cached: only the publication HEAD
    )
    mp.undo()
    return r, out


# ---------------------------------------------------------------------------
# Pure pieces
# ---------------------------------------------------------------------------


def test_ww_maps_to_ecmwf_ptype_codes():
    ww = np.array([0, 3, 45, 51, 56, 61, 66, 68, 71, 79, 81, 83, 85, 95, np.nan])
    got = icon_mod.ww_to_ptype(ww)
    np.testing.assert_array_equal(got[:-1], [0, 0, 0, 1, 12, 1, 3, 7, 5, 8, 1, 7, 5, 1])
    assert np.isnan(got[-1])


def test_isotherm_height_is_the_highest_crossing_above_ground():
    z = np.array([100.0, 1500.0, 3000.0, 5500.0])[:, None]
    ground = np.array([0.0])
    # Plain lapse: crossing between 3000 (−5) and 5500 (−20) → 3833 m.
    t = np.array([10.0, 1.0, -5.0, -20.0])[:, None]
    assert icon_mod.isotherm_height_m(t, z, ground, -10.0)[0] == pytest.approx(3833.3, abs=0.5)
    # Inversion: a lower crossing too; the highest one wins.
    t2 = np.array([-12.0, -8.0, -5.0, -20.0])[:, None]
    assert icon_mod.isotherm_height_m(t2, z, ground, -10.0)[0] == pytest.approx(3833.3, abs=0.5)
    # Cold all through: the ground. Never that cold: none.
    assert icon_mod.isotherm_height_m(np.full((4, 1), -15.0), z, ground, -10.0)[0] == 0.0
    assert np.isnan(icon_mod.isotherm_height_m(np.full((4, 1), 5.0), z, ground, -10.0)[0])
    # Levels below the model's ground do not count.
    t3 = np.array([-30.0, 1.0, -5.0, -20.0])[:, None]
    assert icon_mod.isotherm_height_m(t3, z, np.array([1000.0]), -10.0)[0] == pytest.approx(3833.3, abs=0.5)


def test_temperature_phase_only_in_drawn_cloud():
    t = np.array([280.0, 263.0, 240.0, 263.0, np.nan])
    cc = np.array([60.0, 60.0, 60.0, 0.0, 60.0])
    np.testing.assert_array_equal(
        icon_mod.temperature_phase(t, cc),
        [PHASE_LIQUID, PHASE_MIXED, PHASE_ICE, PHASE_NONE, PHASE_NONE],
    )


def test_icon_heights_fill_values():
    ground = np.array([200.0, 200.0])
    np.testing.assert_array_equal(
        icon_mod._msl_height("hzerocl", np.array([-999.0, 1500.0]), ground), [200.0, 1500.0])
    got = icon_mod._msl_height("htop_con", np.array([0.0, 9000.0]), ground)
    assert np.isnan(got[0]) and got[1] == 9000.0


def test_candidate_inits_are_main_cycles_after_publication():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)
    got = icon_mod.candidate_inits(now)
    assert [g.hour for g in got] == [0, 12, 0] and got[0] == INIT
    early = datetime(2026, 12, 12, 4, 30, tzinfo=timezone.utc)
    assert icon_mod.candidate_inits(early)[0] == INIT - timedelta(hours=12)


def test_resolve_init_steps_back_until_the_last_step_is_up():
    from datetime import datetime, timezone

    seen = []

    class Session:
        def head(self, url, timeout):
            seen.append(url)
            return SimpleNamespace(status_code=200 if "2026-12-11T12:00" in url else 404)

    now = datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)
    assert icon_mod.resolve_init(now, Session(), _HOURS) == INIT - timedelta(hours=12)
    assert "/p/T/lvt1/100/lv1/85000/" in seen[0] and seen[0].endswith("PT006H00M.grib2")


def test_plan_reuses_the_snapshot_cache_names():
    run = icon_mod.plan_run(INIT, (81,), icon_mod.Path("/data"))
    names = {name for _u, name in run.all_files()}
    assert "f081_ICON_EU_N_PL_T_850_V1.grib2" in names         # shared with #914
    assert "f081_ICON_EU_N_SFC_PMSL_V1.grib2" in names         # shared with #912
    assert "f081_ICON_EU_N_PL_CLC_500_V1.grib2" in names       # new for #1077
    assert "f078_ICON_EU_N_SFC_TOT_PREC_V1.grib2" in names     # predecessor, 3-hourly past 78 h
    assert str(run.cache_dir).endswith("icon-eu/20261212_00z")


# ---------------------------------------------------------------------------
# Library reader
# ---------------------------------------------------------------------------


def test_native_field_on_lattice_nearest_cell_and_partial(icon_cache):
    data, run = icon_cache
    path = run.path(0, ("sfc", "pmsl", None))
    # The Europe lattice reaches 71.5°N, past the grid (#1086): None when every
    # point is required, NaN only in the top rows otherwise.
    assert read_native_field_on_lattice(path, frame.EUROPE_LAT, frame.EUROPE_LON) is None
    eu = read_native_field_on_lattice(
        path, frame.EUROPE_LAT, frame.EUROPE_LON, require_all=False)
    assert eu.shape == (frame.EUROPE_LAT.size, frame.EUROPE_LON.size)
    assert np.isfinite(eu[frame.EUROPE_LAT <= 70.0]).all()
    assert np.isnan(eu[frame.EUROPE_LAT >= 71.0]).all()
    # The guard south of the top (#1086 review): rows up to 70°N must be in the
    # grid. Allowed here; a lattice reaching 71°N required is refused.
    top = read_native_field_on_lattice(
        path, frame.EUROPE_LAT, frame.EUROPE_LON, require_all=False, require_lat_max=70.0)
    np.testing.assert_array_equal(top, eu)
    assert read_native_field_on_lattice(
        path, frame.EUROPE_LAT, frame.EUROPE_LON, require_all=False, require_lat_max=71.0) is None
    # icon._read uses that guard on the Europe lattice, and none on the wide frame.
    np.testing.assert_array_equal(icon_mod._read(path), eu)
    assert icon_mod._read(path, frame.WIDE_LAT, frame.WIDE_LON) is None
    assert icon_mod._read(path, frame.WIDE_LAT, frame.WIDE_LON, partial_top=False) is not None
    # The wide frame reaches past the grid: None unless partial is allowed.
    assert read_native_field_on_lattice(path, frame.WIDE_LAT, frame.WIDE_LON) is None
    wide = read_native_field_on_lattice(
        path, frame.WIDE_LAT, frame.WIDE_LON, require_all=False)
    assert np.isnan(wide[:, 0]).all() and np.isnan(wide[-1]).all()
    assert np.isfinite(wide[0, frame.WIDE_LON.size // 2])


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------


def test_icon_build_writes_every_step_and_a_model_manifest(icon_built):
    r, out = icon_built
    assert not r.failed and r.written == len(_HOURS), r.failed
    d = run_dir(INIT, out, "icon")
    assert d == out / "icon" / "2026-12-12T00:00:00Z"
    m = list_runs(out, model="icon")[0]
    assert m["model"] == "icon" and [s["hour"] for s in m["steps"]] == list(_HOURS)
    assert m["fronts"]["status"] == "no-hewson-snapshot"
    assert list_runs(out) == []   # nothing under ecmwf/


def test_icon_step_content(icon_built):
    _, out = icon_built
    header, arrays = decode_step((run_dir(INIT, out, "icon") / step_name(6)).read_bytes())
    assert header["model"] == "icon" and header["step"] == 6
    assert header["provenance"]["source"] == "icon-eu-dwd"
    assert header["provenance"]["wide_msl"] == "icon-eu"
    assert header["rules"]["rate_gap_h"] == 1       # hourly to 78 h: f005 → f006
    lat, lon = frame.EUROPE_LAT, frame.EUROPE_LON
    la, lo = np.meshgrid(lat, lon, indexing="ij")
    # Flat model ground near sea level; gh from FI / g.
    assert np.nanmax(np.abs(arrays["zs"])) < 150.0
    assert np.nanmean(arrays["gh_500"]) == pytest.approx(_z_std(500), abs=13.0)
    # HZEROCL already MSL; DWD's negative fill sits on the ground.
    assert np.nanmean(arrays["deg0l"][lo >= -9]) == pytest.approx(1500.0, abs=13.0)
    assert np.nanmax(np.abs(arrays["deg0l"][lo < -11])) < 150.0
    # −10 °C level from the T column: 288.15 − 0.0065 z = 263.15 → 3846 m.
    assert np.nanmean(arrays["degm10l"]) == pytest.approx(3846.0, abs=15.0)
    # Rates: tot_prec 3 mm/h, convective (rain + snow) 2 mm/h in the storm box.
    storm = _in(_STORM, la, lo)
    np.testing.assert_allclose(arrays["tp"][storm], 3.0, atol=0.05)
    np.testing.assert_allclose(arrays["cp"][storm], 2.0, atol=0.05)
    assert np.nanmax(arrays["cp"][~_in(_grow(_STORM, 0.6), la, lo)]) == 0.0
    # Tower from HTOP_CON/HBAS_CON (MSL as delivered).
    assert len(header["towers"]) == 1
    t = header["towers"][0]
    assert 8900 < t["top_m"] < 9100 and t["base_m"] == pytest.approx(800, abs=30)
    assert np.nanmax(arrays["cc_850"]) == 60.0
    # ptype from WW.
    assert set(np.unique(arrays["ptype"][storm])) == {1.0}
    assert set(np.unique(arrays["ptype"][_in(_FZRA, la, lo)])) == {3.0}
    # The low, and the wide frame filled only where ICON-EU reaches.
    lows = [c for c in header["centres"] if c["kind"] == "L" and not c["outside"]]
    assert len(lows) == 1 and abs(lows[0]["lat"] - 52.0) < 0.5
    wide = arrays["wide_msl"]
    assert np.isnan(wide[:, 0]).all() and np.isfinite(wide[0, frame.WIDE_LON.size // 2])
    assert np.nanmax(arrays["w_700"]) == pytest.approx(0.1, abs=0.03)
    assert np.nanmax(arrays["u_850"]) == 10.0


def test_icon_step_cloud_water_from_model_levels(icon_built):
    """#1100: phase, icing proxy, SFIP icing and shade from QC/QI/P."""
    _, out = icon_built
    header, arrays = decode_step((run_dir(INIT, out, "icon") / step_name(6)).read_bytes())
    rules = header["rules"]
    assert rules["condensate"].startswith("model-level QC/QI")
    assert rules["icing"] == "sfip-paper" and "full_no_vv" in rules["icing_omega"]
    assert rules["shade"]["w0_kg_m2"] == pytest.approx(0.3)
    assert "icing_proxy" not in rules
    # Phase from condensate: 850 liquid, 700 mixed (with the proxy bit, −4.6 °C),
    # 300 ice; 500 has no condensate (and no cloud).
    assert _codes(arrays["phase_850"]) == {float(PHASE_LIQUID)}
    assert _codes(arrays["phase_700"]) == {float(PHASE_MIXED | ICING_BIT)}
    assert _codes(arrays["phase_300"]) == {float(PHASE_ICE)}
    assert _codes(arrays["phase_500"]) == {float(PHASE_NONE)}
    # SFIP-paper on the mixed 700 hPa cloud (RH 98 %, no ω); none at 850 (+5.6 °C).
    assert {f"icing_{p}" for p in frame.ICING_LEVELS} <= set(arrays)
    assert _codes(arrays["icing_850"]) == {0.0}
    assert _codes(arrays["icing_700"]) - {0.0}
    # Shade: the 300 hPa top deck only by half its own layer; the 700 deck under
    # it more; the 850 deck under both more still. Only in drawn cloud, 0 elsewhere.
    assert {f"shade_{p}" for p in frame.CLOUD_LEVELS} == {k for k in arrays if k.startswith("shade_")}
    cloud = arrays["cc_850"] >= 30
    s300 = np.nanmean(arrays["shade_300"][cloud])
    s700, s850 = np.nanmean(arrays["shade_700"][cloud]), np.nanmean(arrays["shade_850"][cloud])
    assert 0.0 < s300 < s700 < s850 < 1.0
    assert np.isnan(arrays["shade_850"][~cloud]).all()   # only above 70.5°N
    assert np.nanmax(arrays["shade_500"]) == 0.0
    assert header["provenance"]["missing"] == []


def test_icon_without_model_levels_keeps_the_temperature_rules(icon_cache, tmp_path, monkeypatch):
    """A step whose columns are missing: temperature phase, no icing bit, no
    icing or shade arrays, and the header says the condensate is missing."""
    from weatherbrief.tasks import standalone_grib

    monkeypatch.setenv(ief.ICON_FEED_ENV_VAR, "v1")
    data, _ = icon_cache
    local = tmp_path / "data"
    shutil.copytree(data, local)
    gone = icon_mod.plan_run(INIT, _HOURS, local)
    for var, name in gone.ml_files[3].items():
        (gone.cache_dir / name).unlink()
    asked: list = []
    monkeypatch.setattr(standalone_grib, "_icon_native_grid_ready", lambda *a: True)
    monkeypatch.setattr(
        icon_mod, "fetch_model_level_column",
        lambda init, hour, var, session: asked.append((hour, var)),
    )
    r = build_run(model="icon", init=INIT, output_dir=tmp_path / "out",
                  hewson_dir=tmp_path / "h", hours=_HOURS, workers=1,
                  icon_data_dir=local, session=_DWD_UP, now=INIT + timedelta(hours=8))
    assert not r.failed
    assert sorted(asked) == [(3, "p"), (3, "qc"), (3, "qi")]
    out = run_dir(INIT, tmp_path / "out", "icon")
    assert json.loads((out / MANIFEST_NAME).read_text())["files_missing"] == 3
    header, arrays = decode_step((out / step_name(3)).read_bytes())
    assert header["rules"]["condensate"] == "missing"
    assert header["rules"]["icing_proxy"] is False and "icing" not in header["rules"]
    assert header["provenance"]["missing"] == ["ml_qc", "ml_qi", "ml_p"]
    assert _codes(arrays["phase_700"]) == {float(PHASE_MIXED)}
    assert not any(k.startswith(("icing_", "shade_")) for k in arrays)
    # The other steps still have them.
    _, a6 = decode_step((out / step_name(6)).read_bytes())
    assert "shade_850" in a6 and "icing_700" in a6


def test_condensate_switch_off_plans_no_model_levels(monkeypatch, tmp_path):
    monkeypatch.setenv(icon_mod.CONDENSATE_ENV, "0")
    assert icon_mod.plan_run(INIT, _HOURS, tmp_path).ml_files == {}
    monkeypatch.delenv(icon_mod.CONDENSATE_ENV)
    run = icon_mod.plan_run(INIT, _HOURS, tmp_path)
    assert set(run.ml_files) == set(_HOURS)
    # The briefing's whole-column cache names (shared with the route decode).
    assert run.ml_files[3]["qc"] == "f003_ICON_EU_N_QC.grib2"


def test_model_level_fetch_caches_each_column(icon_cache, tmp_path, monkeypatch):
    data, _ = icon_cache
    run = icon_mod.plan_run(INIT, (3,), tmp_path)
    run.cache_dir.mkdir(parents=True)
    lat, _lon = _centres()
    monkeypatch.setattr(
        icon_mod, "fetch_model_level_column",
        lambda init, hour, var, session: None if var == "qi" else _ml_blob(var, lat),
    )
    stored = icon_mod.fetch_model_levels(run, run.ml_missing(), session=None)
    assert stored > 0
    assert run.ml_missing() == [(3, "qi")]


def test_native_levels_read_by_level_not_position(icon_cache):
    data, run = icon_cache
    path = run.ml_path(3, "p")
    got = read_native_levels_on_lattice(
        path, frame.EUROPE_LAT, frame.EUROPE_LON, require_lat_max=icon_mod.ICON_REQUIRED_LAT_MAX,
    )
    assert sorted(got) == list(range(35, 75))
    assert np.nanmean(got[35]) == pytest.approx(30000.0, rel=1e-4)
    assert np.nanmean(got[74]) == pytest.approx(101300.0, rel=1e-4)
    # A level twice in one file is refused.
    lat, _ = _centres()
    twice = _native_msg(_ml_value("p", 40, lat), level=40) * 2
    assert read_native_levels_on_lattice(twice, frame.EUROPE_LAT, frame.EUROPE_LON) is None


def test_icon_step0_has_no_rate(icon_built):
    _, out = icon_built
    header, arrays = decode_step((run_dir(INIT, out, "icon") / step_name(0)).read_bytes())
    assert header["rules"]["rate_gap_h"] is None and np.isnan(arrays["tp"]).all()


def test_icon_needs_the_native_feed(icon_cache, tmp_path, monkeypatch):
    monkeypatch.setenv(ief.ICON_FEED_ENV_VAR, "legacy")
    data, _ = icon_cache
    r = build_run(model="icon", init=INIT, output_dir=tmp_path, hours=_HOURS, workers=1,
                  icon_data_dir=data, session=SimpleNamespace())
    assert r.skipped_reason == "no-complete-run"


def test_a_pinned_init_dwd_does_not_serve_is_skipped(icon_cache, tmp_path, monkeypatch):
    monkeypatch.setenv(ief.ICON_FEED_ENV_VAR, "v1")
    data, _ = icon_cache
    r = build_run(model="icon", init=INIT, output_dir=tmp_path, hours=_HOURS, workers=1,
                  icon_data_dir=data, session=_DWD_DOWN)
    assert r.skipped_reason == "no-complete-run"


def test_icon_manifest_counts_missing_files_and_steps_name_them(icon_built):
    _, out = icon_built
    manifest = json.loads((run_dir(INIT, out, "icon") / MANIFEST_NAME).read_text())
    assert manifest["files_missing"] == 0
    header, _ = decode_step((run_dir(INIT, out, "icon") / step_name(3)).read_bytes())
    assert header["provenance"]["missing"] == []


def test_a_missing_optional_input_is_named_in_the_step(icon_cache, tmp_path, monkeypatch):
    from weatherbrief.tasks import standalone_grib

    monkeypatch.setenv(ief.ICON_FEED_ENV_VAR, "v1")
    data, _ = icon_cache
    local = tmp_path / "data"
    shutil.copytree(data, local)
    gone = icon_mod.plan_run(INIT, _HOURS, local)
    (gone.cache_dir / gone.files[3][("sfc", "ww", None)][1]).unlink()
    monkeypatch.setattr(standalone_grib, "_icon_native_grid_ready", lambda *a: True)
    monkeypatch.setattr(standalone_grib, "_download_icon_files", lambda *a: 0)
    r = build_run(model="icon", init=INIT, output_dir=tmp_path / "out",
                  hewson_dir=tmp_path / "h", hours=_HOURS, workers=1,
                  icon_data_dir=local, session=_DWD_UP, now=INIT + timedelta(hours=8))
    assert not r.failed
    out = run_dir(INIT, tmp_path / "out", "icon")
    assert json.loads((out / MANIFEST_NAME).read_text())["files_missing"] == 1
    header, arrays = decode_step((out / step_name(3)).read_bytes())
    assert header["provenance"]["missing"] == ["sfc_ww"]
    assert np.isnan(arrays["ptype"]).all()


def test_unknown_model_is_refused(tmp_path):
    with pytest.raises(ValueError):
        build_run(model="gfs", output_dir=tmp_path)


def test_missing_files_are_downloaded_then_a_gap_fails_the_run(icon_cache, tmp_path, monkeypatch):
    from weatherbrief.tasks import standalone_grib

    data, run = icon_cache
    local = tmp_path / "data"
    shutil.copytree(data, local)
    gone = icon_mod.plan_run(INIT, _HOURS, local)
    pmsl = gone.cache_dir / gone.files[3][("sfc", "pmsl", None)][1]
    pmsl.unlink()
    asked: list = []
    monkeypatch.setattr(standalone_grib, "_icon_native_grid_ready", lambda *a: True)
    monkeypatch.setattr(
        standalone_grib, "_download_icon_files",
        lambda run_dir, files, session, label: asked.extend(files) or 0,
    )
    r = build_run(model="icon", init=INIT, output_dir=tmp_path / "out",
                  hewson_dir=tmp_path / "h", hours=_HOURS, workers=1,
                  icon_data_dir=local, session=_DWD_UP, now=INIT + timedelta(hours=8))
    assert [name for _url, name in asked] == [pmsl.name]
    assert "/p/PMSL/r/2026-12-12T00:00/s/PT003H00M.grib2" in asked[0][0]
    assert set(r.failed) == {3}
    assert not (run_dir(INIT, tmp_path / "out", "icon") / MANIFEST_NAME).exists()


# ---------------------------------------------------------------------------
# Inbox and API
# ---------------------------------------------------------------------------


def test_ingest_copies_icon_runs_and_rejects_a_model_mismatch(icon_built, tmp_path):
    _, out = icon_built
    inbox = tmp_path / "inbox"
    shutil.copytree(out, inbox)
    r = ingest_inbox(inbox, tmp_path / "local", now=INIT + timedelta(hours=8))
    assert r.ingested == ["icon/2026-12-12T00:00:00Z"] and not r.rejected
    assert (run_dir(INIT, tmp_path / "local", "icon") / MANIFEST_NAME).is_file()
    # An ICON run dropped under ecmwf/ is refused, never served as ECMWF.
    bad = tmp_path / "inbox2"
    shutil.copytree(out / "icon", bad / "ecmwf")
    r = ingest_inbox(bad, tmp_path / "local2", now=INIT + timedelta(hours=8))
    assert r.rejected == [bad / "ecmwf" / "2026-12-12T00:00:00Z"] and r.ingested == []


from test_api_hewson_map import (  # noqa: E402,F401
    app_db,
    client,
    hewson_data_dir,
    hewson_env,
)


def test_icon_manifest_and_step_endpoints(client, icon_built, hewson_data_dir):
    _, out = icon_built
    shutil.copytree(out, hewson_data_dir / "atmos3d")
    m = client.get("/api/atmos3d/manifest", params={"model": "icon"}).json()
    assert m["model"] == "icon" and m["runs"][0]["init"] == "2026-12-12T00:00:00Z"
    assert client.get("/api/atmos3d/manifest").json()["runs"] == []   # ecmwf default
    r = client.get("/api/atmos3d/step", params={
        "model": "icon", "init": "2026-12-12T00:00:00Z", "hour": 3})
    assert r.status_code == 200 and decode_header(r.content)[0]["model"] == "icon"


def test_a_missing_extra_cloud_level_is_left_out(icon_cache, tmp_path, monkeypatch):
    """#1162: an extra cloud level whose CLC is missing is not written, and
    ``cloud_levels`` names only the ones that are; the drawn levels stay."""
    from weatherbrief.tasks import standalone_grib

    monkeypatch.setenv(ief.ICON_FEED_ENV_VAR, "v1")
    data, _ = icon_cache
    local = tmp_path / "data"
    shutil.copytree(data, local)
    gone = icon_mod.plan_run(INIT, _HOURS, local)
    (gone.cache_dir / gone.files[3][("pl", "clc", 900)][1]).unlink()
    monkeypatch.setattr(standalone_grib, "_icon_native_grid_ready", lambda *a: True)
    monkeypatch.setattr(standalone_grib, "_download_icon_files", lambda *a: 0)
    r = build_run(model="icon", init=INIT, output_dir=tmp_path / "out",
                  hewson_dir=tmp_path / "h", hours=_HOURS, workers=1,
                  icon_data_dir=local, session=_DWD_UP, now=INIT + timedelta(hours=8))
    assert not r.failed
    header, arrays = decode_step((run_dir(INIT, tmp_path / "out", "icon") / step_name(3)).read_bytes())
    assert header["levels"] == list(frame.LEVELS)
    assert header["cloud_levels"] == [950, 800]
    assert "cc_900" not in arrays and "gh_900" not in arrays
    assert {"gh_950", "cc_950", "phase_950", "cc_800"} <= set(arrays)
    assert header["provenance"]["missing"] == ["pl_clc_900"]
