"""IFS Cycle 50r2 full-GRIB2 ECMWF fields decode like their GRIB1 forms (#1126).

ECMWF moves its remaining GRIB1 output (our a1 surface file) to GRIB2 with IFS
50r2. Precipitation (tp/cp/sf, fzra renamed fzrawe) moves from m to kg m-2,
cloud covers (tcc/lcc/mcc/hcc) from 0-1 to %, all under new paramIds, and the
10 m gust becomes ``max_i10fg`` with 1h/3h/6h windows. The fixture holds real
50r2 messages from ECMWF's sample, cropped (``fixtures/ecmwf_50r2``); the GRIB1
twins are encoded here with the old paramIds and units, so both encodings must
decode to the same numbers.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

eccodes = pytest.importorskip("eccodes")

from weatherbrief.fetch.grib.decode import (  # noqa: E402
    build_ecmwf_cloud_diagnostics,
    decode_ecmwf_surface_per_point,
)
from weatherbrief.fetch.grib.ecmwf_fetch import (  # noqa: E402
    find_best_ecmwf_run,
    parse_ecmwf_filename,
    scan_ecmwf_files,
)
from weatherbrief.fetch.grib.ecmwf_watcher import purge_old_ecmwf_deliveries  # noqa: E402
from weatherbrief.fetch.grib.grib_reader import ECMWF_LEGACY_UNIT_SCALE, iter_messages  # noqa: E402
from weatherbrief.hewson.grib_source import read_lattice_vars  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "ecmwf_50r2" / "a1_step12.grib2"

# Grid points of the fixture (1 degree), away from its edges.
LATS = [51.0, 48.0, 47.0]
LONS = [0.0, 2.0, 8.0]

# GRIB2 50r2 shortName -> (GRIB1 paramId, factor from the new value to the old unit)
_GRIB1_TWIN = {
    "tp": (228, 1e-3), "cp": (143, 1e-3), "sf": (144, 1e-3), "fzrawe": (228216, 1e-3),
    "tcc": (164, 1e-2), "lcc": (186, 1e-2), "mcc": (187, 1e-2), "hcc": (188, 1e-2),
    "2t": (167, 1.0), "msl": (151, 1.0),
}


def _messages(path: Path = FIXTURE) -> list[bytes]:
    out = []
    with open(path, "rb") as f:
        while (gid := eccodes.codes_grib_new_from_file(f)) is not None:
            out.append(eccodes.codes_get_message(gid))
            eccodes.codes_release(gid)
    return out


def _short(msg: bytes) -> tuple[str, str]:
    gid = eccodes.codes_new_from_message(msg)
    try:
        return eccodes.codes_get(gid, "shortName"), eccodes.codes_get(gid, "stepRange", str)
    finally:
        eccodes.codes_release(gid)


def _grib1_twin(tmp_path: Path) -> Path:
    """The fixture re-encoded as GRIB1 with the pre-50r2 paramIds and units."""
    out = bytearray()
    for msg in _messages():
        src = eccodes.codes_new_from_message(msg)
        short = eccodes.codes_get(src, "shortName")
        step = eccodes.codes_get(src, "stepRange", str)
        if short == "max_i10fg" and step != "11-12":
            eccodes.codes_release(src)
            continue  # GRIB1 has one gust per step ("since previous post-processing")
        param, factor = _GRIB1_TWIN.get(short, (49, 1.0))
        vals = eccodes.codes_get_values(src) * factor
        g = eccodes.codes_grib_new_from_samples("regular_ll_sfc_grib1")
        for key in ("Ni", "Nj"):
            eccodes.codes_set(g, key, eccodes.codes_get(src, key))
        for key in ("latitudeOfFirstGridPointInDegrees", "latitudeOfLastGridPointInDegrees",
                    "longitudeOfFirstGridPointInDegrees", "longitudeOfLastGridPointInDegrees"):
            eccodes.codes_set(g, key, eccodes.codes_get(src, key, float))
        eccodes.codes_set(g, "iDirectionIncrementInDegrees", 1.0)
        eccodes.codes_set(g, "jDirectionIncrementInDegrees", 1.0)
        eccodes.codes_set(g, "paramId", param)
        if short in ("tp", "cp", "sf", "fzrawe") or param == 49:
            eccodes.codes_set(g, "stepRange", "0-12" if param != 49 else "11-12")
        else:
            eccodes.codes_set(g, "step", 12)
        eccodes.codes_set(g, "bitsPerValue", 24)
        eccodes.codes_set_values(g, vals)
        out += eccodes.codes_get_message(g)
        eccodes.codes_release(g)
        eccodes.codes_release(src)
    path = tmp_path / "a1_grib1.grib"
    path.write_bytes(bytes(out))
    return path


@pytest.fixture
def grib1(tmp_path):
    return _grib1_twin(tmp_path)


def test_fixture_is_the_new_encoding():
    params = {}
    for msg in iter_messages(FIXTURE):
        params.setdefault(msg.short_name, msg.param_id)
    assert params["tp"] == 228228 and params["tcc"] == 228164
    assert params["fzrawe"] == 231001 and params["max_i10fg"] == 237318


def test_surface_decode_matches_grib1(grib1):
    new, cov_new = decode_ecmwf_surface_per_point(FIXTURE, LATS, LONS)
    old, cov_old = decode_ecmwf_surface_per_point(grib1, LATS, LONS)
    assert cov_new == cov_old == [True, True, True]
    keys = ("total_precip_m", "conv_precip_m", "snowfall_m_we", "freezing_rain_m",
            "total_cover_frac", "low_cover_frac", "mid_cover_frac", "high_cover_frac",
            "wind_gust_10m_ms", "temperature_2m_k", "msl_pa")
    for p_new, p_old in zip(new, old):
        for k in keys:
            assert k in p_new, k
            assert p_new[k] == pytest.approx(p_old[k], rel=1e-4, abs=1e-6), k


def test_new_encoding_lands_in_legacy_units():
    pts, _ = decode_ecmwf_surface_per_point(FIXTURE, LATS, LONS)
    for p in pts:
        assert 0.0 <= p["total_precip_m"] < 0.2   # m over 12 h, not mm
        for k in ("total_cover_frac", "low_cover_frac", "mid_cover_frac", "high_cover_frac"):
            assert 0.0 <= p[k] <= 1.0 + 1e-6
    diag = build_ecmwf_cloud_diagnostics(pts[0], terrain_elevation_m=0.0)
    assert diag is not None
    assert 0.0 <= diag.low.cover_pct <= 100.0
    assert 0.0 <= diag.total_cover_pct <= 100.0


def _gust_value(path: Path) -> list[float]:
    pts, _ = decode_ecmwf_surface_per_point(path, LATS, LONS)
    return [p["wind_gust_10m_ms"] for p in pts]


def _write(tmp_path: Path, name: str, msgs: list[bytes]) -> Path:
    p = tmp_path / name
    p.write_bytes(b"".join(msgs))
    return p


@pytest.mark.parametrize("order", ["as_delivered", "reversed"])
def test_gust_keeps_the_shortest_window(tmp_path, order):
    msgs = _messages()
    if order == "reversed":
        msgs = msgs[::-1]
    one_hour = [m for m in _messages() if _short(m) != ("max_i10fg", "9-12")
                and _short(m) != ("max_i10fg", "6-12")]
    got = _gust_value(_write(tmp_path, f"{order}.grib2", msgs))
    want = _gust_value(_write(tmp_path, "one_window.grib2", one_hour))
    assert got == want


@pytest.mark.parametrize("order", [("9-12", "6-12"), ("6-12", "9-12")])
def test_gust_without_a_one_hour_window_uses_the_three_hour_one(tmp_path, order):
    """ecCodes names the 3h window ``fg10_3``: it must be read, and beat 6h."""
    gusts = {_short(m)[1]: m for m in _messages() if _short(m)[0] == "max_i10fg"}
    want = [
        read_lattice_vars(_write(tmp_path, "three.grib2", [gusts["9-12"]]), ("fg10_3",), None,
                          np.array([la]), np.array([lo]), partial=True)[0]["fg10_3"].item()
        for la, lo in zip(LATS, LONS)
    ]
    got = _gust_value(_write(tmp_path, "no_1h.grib2", [gusts[k] for k in order]))
    assert got == pytest.approx(want, rel=1e-5)


def test_corrupt_shorter_window_keeps_the_wider_one(tmp_path, monkeypatch):
    """A 1h gust that cannot be read must not take the good 3h value with it."""
    from weatherbrief.fetch.grib import grib_reader

    gusts = {_short(m)[1]: m for m in _messages() if _short(m)[0] == "max_i10fg"}
    path = _write(tmp_path, "wide_then_corrupt.grib2", [gusts["9-12"], gusts["11-12"]])
    want = _gust_value(_write(tmp_path, "wide.grib2", [gusts["9-12"]]))
    real = grib_reader.GribMessage.values

    def values(self, grid):
        if self.header[grib_reader.HEADER_STEP_RANGE] == "11-12":
            return None  # what a value-count mismatch returns
        return real(self, grid)

    monkeypatch.setattr(grib_reader.GribMessage, "values", values)
    assert _gust_value(path) == want


def test_lattice_reader_scales_only_when_asked():
    lat = np.array([51.0, 48.0])
    lon = np.array([0.0, 2.0])
    raw = read_lattice_vars(FIXTURE, ("tp", "tcc"), None, lat, lon, partial=True)[0]
    scaled = read_lattice_vars(
        FIXTURE, ("tp", "tcc"), None, lat, lon, partial=True,
        unit_scale=ECMWF_LEGACY_UNIT_SCALE,
    )[0]
    np.testing.assert_allclose(scaled["tp"], raw["tp"] * 1e-3, rtol=1e-6)
    np.testing.assert_allclose(scaled["tcc"], raw["tcc"] * 1e-2, rtol=1e-6)
    whole = read_lattice_vars(
        FIXTURE, ("tp",), None, lat, lon, unit_scale=ECMWF_LEGACY_UNIT_SCALE,
    )[0]
    np.testing.assert_allclose(whole["tp"], scaled["tp"])


def test_atmos3d_reads_the_new_encoding_in_legacy_units():
    from weatherbrief.atmos3d.fields import read_accumulations

    lat = np.array([51.0, 48.0])
    lon = np.array([0.0, 2.0])
    acc = read_accumulations(FIXTURE, lat=lat, lon=lon)
    assert np.nanmax(acc["tp"]) < 0.2  # metres, as rate_mm_h expects


# --- IFS 50r2 beta files in the same delivery folder -------------------------

_RUN = "20261219T000000Z"


def _name(step: int, part: str = "a1", expver: str | None = None) -> str:
    valid = (datetime(2026, 12, 19, tzinfo=timezone.utc) + timedelta(hours=step))
    n = (f"brg_{part}_ifs-ens-cf_od_oper_fc_{_RUN}_{valid:%Y%m%dT%H%M%SZ}_{step}h")
    return n + (f"_{expver}" if expver else "")


def test_beta_files_never_count_as_operational(tmp_path, monkeypatch):
    monkeypatch.delenv("ECMWF_ACCEPT_EXPVER", raising=False)
    monkeypatch.delenv("ECMWF_ACCEPT_RCP_EXPVER", raising=False)
    for step in (0, 1):
        for part in ("a1", "a2"):
            (tmp_path / _name(step, part)).touch()
            (tmp_path / _name(step, part, "2250")).touch()
    files = scan_ecmwf_files(tmp_path, operational_only=True)
    assert len(files) == 4
    assert all(f.experiment is None for f in files)
    beta = parse_ecmwf_filename(tmp_path / _name(0, "a1", "2250"))
    assert beta is not None and beta.experiment == "2250" and not beta.is_operational


def test_beta_opt_in_by_expver_list(monkeypatch, tmp_path):
    beta = parse_ecmwf_filename(tmp_path / _name(0, "a1", "2250"))
    monkeypatch.setenv("ECMWF_ACCEPT_EXPVER", "X0080, 2250")
    assert beta.is_operational
    monkeypatch.setenv("ECMWF_ACCEPT_EXPVER", "X0080")
    assert not beta.is_operational


def test_best_run_takes_only_operational_files_of_a_shared_init(tmp_path, monkeypatch):
    """Briefing callers scan with the default (operational only), then pick a run."""
    monkeypatch.delenv("ECMWF_ACCEPT_EXPVER", raising=False)
    monkeypatch.delenv("ECMWF_ACCEPT_RCP_EXPVER", raising=False)
    for step in (0, 1, 2):
        for part in ("a1", "a2"):
            (tmp_path / _name(step, part)).touch()
            (tmp_path / _name(step, part, "2250")).touch()
    run = find_best_ecmwf_run(
        scan_ecmwf_files(tmp_path),
        datetime(2026, 12, 19, 2, tzinfo=timezone.utc),
        require_ready=False,
    )
    assert len(run) == 6
    assert all(f.experiment is None for f in run)
    beta_only = tmp_path / "beta_only"
    beta_only.mkdir()
    for part in ("a1", "a2"):
        (beta_only / _name(0, part, "2250")).touch()
    assert scan_ecmwf_files(beta_only) == []


def test_purge_drops_beta_files_sooner(tmp_path, monkeypatch):
    monkeypatch.setenv("ECMWF_EXPERIMENT_KEEP_HOURS", "12")
    init = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=20)
    stamp = f"{init:%Y%m%dT%H%M%SZ}"
    op = tmp_path / f"brg_a1_ifs-ens-cf_od_oper_fc_{stamp}_{stamp}_0h"
    beta = tmp_path / f"brg_a1_ifs-ens-cf_od_oper_fc_{stamp}_{stamp}_0h_2250"
    op.touch()
    beta.touch()
    assert purge_old_ecmwf_deliveries(tmp_path, max_age_hours=36) == 1
    assert op.exists() and not beta.exists()


def test_purge_keeps_beta_files_on_a_host_that_decodes_them(tmp_path, monkeypatch):
    monkeypatch.setenv("ECMWF_EXPERIMENT_KEEP_HOURS", "12")
    monkeypatch.setenv("ECMWF_ACCEPT_EXPVER", "2250")
    init = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=20)
    stamp = f"{init:%Y%m%dT%H%M%SZ}"
    base = f"brg_a1_ifs-ens-cf_od_oper_fc_{stamp}_{stamp}_0h"
    accepted, other = tmp_path / f"{base}_2250", tmp_path / f"{base}_i7yv"
    accepted.touch()
    other.touch()
    assert purge_old_ecmwf_deliveries(tmp_path, max_age_hours=36) == 1
    assert accepted.exists() and not other.exists()


def test_sync_counts_beta_files_apart(tmp_path):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ops"))
    import sync_ecmwf

    names = ["brg_a1_x_od_oper_fc_20261219T000000Z_20261219T000000Z_0h",
             "brg_a1_x_od_oper_fc_20261219T000000Z_20261219T000000Z_0h_0001",
             "brg_a1_x_od_oper_fc_20261219T000000Z_20261219T000000Z_0h_2250",
             "brg_a1_x_od_oper_fc_20261219T000000Z_20261219T010000Z_1h_X0080.grib2",
             "brg_a1_x_od_oper_fc_20261219T000000Z_20261219T020000Z_2h_i7yv"]
    for n in names:
        (tmp_path / n).touch()
    ops = sorted(p.name for p in sync_ecmwf.run_files(tmp_path, "20261219_00z"))
    beta = sorted(p.name for p in sync_ecmwf.run_files(tmp_path, "20261219_00z", experiments=True))
    assert ops == sorted(names[:2])
    assert beta == sorted(names[2:])
