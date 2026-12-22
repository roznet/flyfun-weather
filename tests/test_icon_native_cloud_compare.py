"""Unit tests for the #1132 ICON native-vs-pressure low cloud study script.

The script lives in ``scripts/`` (not a package), so it is loaded by path.
All columns and METARs are synthetic (ZZ station codes).
"""

from __future__ import annotations

import gzip
import importlib.util
import json
import math
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
_spec = importlib.util.spec_from_file_location(
    "icon_native_cloud_compare", _SCRIPTS / "icon_native_cloud_compare.py",
)
nc = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = nc
_spec.loader.exec_module(nc)


def _column(p_sfc_hpa: float, cloud: tuple[float, float] | None, clc: float = 95.0,
            surface_m: float = 0.0) -> nc.Column:
    """ICON-like column: 30 levels from 10 m to ~6 km above the surface.

    ``cloud`` is a (bottom, top) band in m above the surface given ``clc``;
    everything else is clear. Pressure is isothermal-ish (scale height 8 km),
    native levels top-down like the GRIB numbering.
    """
    agl = [10.0 * (1.17 ** k) for k in range(30)]  # 10 m ... ~0.9 km ... ~5.7 km
    agl = sorted(agl, reverse=True)
    z = [surface_m + a for a in agl]
    p = [p_sfc_hpa * 100.0 * math.exp(-a / 8000.0) for a in agl]
    c = [clc if cloud and cloud[0] <= a <= cloud[1] else 0.0 for a in agl]
    return nc.Column(p_pa=p, clc_pct=c, z_m=z, surface_m=surface_m)


def test_full_level_heights_mean_of_half_levels():
    hhl = {45: 300.0, 46: 200.0, 47: 100.0, 48: 0.0}
    z, sfc = nc.full_level_heights(hhl, range(45, 48))
    assert z == [250.0, 150.0, 50.0]
    assert sfc == 0.0
    assert nc.full_level_heights({45: 1.0, 46: 0.5}, range(45, 48)) is None


def test_thin_stratus_between_pressure_levels_seen_only_natively():
    # 1013 hPa: 1000 hPa ~ 104 m, 975 ~ 311 m, 950 ~ 519 m above ground.
    # A deck 340-480 m falls between 975 and 950.
    col = _column(1013.0, (340.0, 480.0))
    res = nc.score_sample(col, None)
    assert res["native"] is not None and 1000 < res["native"] < 1300
    assert res["pressure"] is None


def test_high_qnh_stratus_below_1000_hpa_level():
    # 1036 hPa: the 1000 hPa level is ~283 m up; a deck 60-230 m is under it.
    col = _column(1036.0, (60.0, 230.0))
    res = nc.score_sample(col, None)
    assert res["native"] is not None and res["native"] < 300
    assert res["pressure"] is None
    assert res["lowest_pressure_level_ft"] > 850


def test_thick_deck_seen_by_both_methods():
    col = _column(1013.0, (300.0, 1500.0))
    res = nc.score_sample(col, None)
    assert res["native"] is not None and res["pressure"] is not None
    # Base at 300 m (984 ft). Native levels put it within one thin level;
    # the 25 hPa levels (clear at ~104 m, cloudy at ~311 m) split the gap.
    assert abs(res["native"] - 300 * nc.M_TO_FT) < 100
    assert abs(res["pressure"] - 300 * nc.M_TO_FT) < 350


def test_clear_column_and_elevated_surface():
    assert nc.score_sample(_column(1013.0, None), None)["native"] is None
    col = _column(900.0, (200.0, 800.0), surface_m=1000.0)
    res = nc.score_sample(col, 1250.0)
    assert res["native"] is not None and 600 < res["native"] < 800  # AGL, not MSL
    assert res["icon_ceiling"] == pytest.approx(250 * nc.M_TO_FT)


def test_icon_ceiling_fill_is_no_ceiling():
    assert nc.icon_ceiling_agl_ft(20000.0, 0.0) is None
    assert nc.icon_ceiling_agl_ft(None, 0.0) is None


@pytest.mark.parametrize(
    "entry, expected",
    [
        ({"rawOb": "ZZAA 220620Z 00000KT 2000 BR BKN005 OVC012 02/02 Q1031",
          "clouds": [{"cover": "BKN", "base": 500}, {"cover": "OVC", "base": 1200}]}, (True, 500.0)),
        ({"rawOb": "ZZAA 220620Z 00000KT 9999 FEW008 SCT020 02/01 Q1020",
          "clouds": [{"cover": "FEW", "base": 800}, {"cover": "SCT", "base": 2000}]}, (True, None)),
        ({"rawOb": "ZZAA 220620Z 00000KT CAVOK 02/01 Q1020", "clouds": [{"cover": "CAVOK"}]}, (True, None)),
        ({"rawOb": "ZZAA 220620Z 00000KT 0100 FG VV002 01/01 Q1033", "clouds": []}, (True, 200.0)),
        ({"rawOb": "ZZAA 220620Z AUTO 00000KT 9999 ////// 02/01 Q1020", "clouds": []}, (False, None)),
    ],
)
def test_metar_ceiling(entry, expected):
    assert nc.metar_ceiling_ft(entry) == expected


def test_match_metar_closest_within_window():
    valid = datetime(2026, 12, 22, 6, tzinfo=UTC)
    obs = [
        {"obsTime": int(datetime(2026, 12, 22, 5, 20, tzinfo=UTC).timestamp()), "n": 1},
        {"obsTime": int(datetime(2026, 12, 22, 5, 50, tzinfo=UTC).timestamp()), "n": 2},
        {"obsTime": int(datetime(2026, 12, 22, 6, 20, tzinfo=UTC).timestamp()), "n": 3},
    ]
    assert nc.match_metar(obs, valid)["n"] == 2
    assert nc.match_metar(obs[:1], valid) is None


def _row(obs, pressure, native, day=date(2026, 12, 22), icao="ZZAA", qnh=1030.0):
    return nc.Scored(
        model="icon-eu", day=day, valid=datetime(day.year, day.month, day.day, 6, tzinfo=UTC),
        icao=icao, obs_ft=obs, qnh_hpa=qnh,
        model_ft={"pressure": pressure, "native": native, "icon_ceiling": None,
                  "lowest_pressure_level_ft": 900.0},
    )


def test_tally_contingency():
    rows = [
        _row(400, None, 450),     # pressure miss, native hit
        _row(800, 900, 700),      # both hit
        _row(None, 1000, None),   # pressure false alarm
        _row(3000, None, None),   # correct negative
    ]
    t = nc.tally(rows)
    assert (t["pressure"].hits, t["pressure"].misses, t["pressure"].false_alarms,
            t["pressure"].correct_neg) == (1, 1, 1, 1)
    assert (t["native"].hits, t["native"].misses, t["native"].false_alarms) == (2, 0, 0)
    assert t["native"].bias_ft() == pytest.approx(-25.0)
    assert t["native"].csi() == 1.0


def test_report_day_mix_and_threshold():
    rows = []
    for d in range(1, 6):
        day = date(2026, 12, d)
        rows += [_row(400, None, 450, day=day, icao=f"ZZ{i:02d}") for i in range(2)]
        rows += [_row(None, None, None, day=day, icao=f"ZZ{i:02d}") for i in range(2, 10)]
    for d in range(10, 15):
        rows += [_row(None, None, None, day=date(2026, 12, d), icao=f"ZZ{i:02d}") for i in range(10)]
    text = nc.render_report(rows)
    assert "10 low cloud" not in text
    assert "(5 low cloud, 5 of them with mean QNH > 1025; 5 clear)" in text
    assert "met." in text
    assert "Native hits that the pressure method misses: 10; of those, 10" in text


def test_load_scored_roundtrip(tmp_path):
    col = _column(1036.0, (60.0, 230.0))
    run = datetime(2026, 12, 22, 0, tzinfo=UTC)
    valid = datetime(2026, 12, 22, 6, tzinfo=UTC)
    doc = {"model": "icon-eu", "run": run.isoformat(), "valid": [{
        "valid": valid.isoformat(), "fh": 6,
        "samples": [{"icao": "ZZAA", "surface_m": 0.0, "p": col.p_pa, "clc": col.clc_pct,
                     "z": col.z_m, "ceiling_m": 150.0}],
    }]}
    nc._write_json(nc.run_path(tmp_path, "icon-eu", run), doc)
    metar = {"icaoId": "ZZAA", "obsTime": int(valid.timestamp()), "altim": 1036,
             "rawOb": "ZZAA 220600Z 00000KT 3000 BR OVC003 01/01 Q1036",
             "clouds": [{"cover": "OVC", "base": 300}]}
    (tmp_path / "metars").mkdir()
    with gzip.open(tmp_path / "metars" / "a.json.gz", "wt") as fh:
        json.dump([metar, metar], fh)
    rows = nc.load_scored(tmp_path)
    assert len(rows) == 1
    r = rows[0]
    assert r.obs_ft == 300 and r.qnh_hpa == 1036
    assert r.model_ft["pressure"] is None and r.model_ft["native"] < 300
    assert r.model_ft["icon_ceiling"] == pytest.approx(150 * nc.M_TO_FT)
