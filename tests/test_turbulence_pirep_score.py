"""Unit tests for the turbulence scoring of the #1003 collector (fictional data)."""

from __future__ import annotations

import json
import logging
import sys
import zlib
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import icing_pirep_collector as ic  # noqa: E402
import turbulence_pirep_score as ts  # noqa: E402

VALID = datetime(2026, 1, 10, 14, tzinfo=UTC)
LAT, LON = 40.0, -90.0
#: hPa: gh m. The wind jumps between 850 and 800 hPa only.
_GH = {1000: 100.0, 900: 1000.0, 850: 1460.0, 800: 1950.0, 700: 3010.0, 500: 5570.0}


def _payload(jump_ms: float, extra_u: float = 0.0) -> dict:
    return {"sfc": {"sp": 95000.0},
            "levels": {str(p): {"u": extra_u + (jump_ms if p <= 800 else 0.0), "v": 0.0, "t": 280.0 - gh * 0.0065, "gh": gh}
                       for p, gh in _GH.items()}}


@pytest.fixture(autouse=True)
def _restore_logging():
    """``ic.main`` quiets the product's loggers; keep that out of other tests."""
    loggers = [logging.getLogger(n) for n in ("", "urllib3", "metpy", "weatherbrief")]
    saved = [(lg, lg.level, list(lg.handlers)) for lg in loggers]
    yield
    for lg, level, handlers in saved:
        lg.setLevel(level)
        lg.handlers[:] = handlers


@pytest.fixture
def conn(tmp_path):
    c = ic.open_db(tmp_path)
    valid = ic._iso(VALID)
    iy, ix = ic.CANONICAL_GRID.index(LAT, LON)
    with c:
        for dy, dx in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
            c.execute("INSERT INTO columns VALUES (?,?,?,?,?,?,?)",
                      ("ecmwf", valid, iy + dy, ix + dx, LAT, LON, zlib.compress(json.dumps(_payload(10.0)).encode())))
        c.execute("INSERT INTO fetches VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  ("ecmwf", valid, valid, 2, "ok", 0, 0.0, 1, json.dumps(ic.CANONICAL_GRID.__dict__), None, valid))
    yield c
    c.close()


def _report(conn, alt: int, intensity: str, *, fl: str = "OTHER", base=None, top=None) -> None:
    valid = ic._iso(VALID)
    n = conn.execute("SELECT COUNT(*) FROM pireps").fetchone()[0]
    with conn:
        cur = conn.execute("INSERT INTO pireps (valid, lat, lon, alt_ft, aircraft, icing, report, truth)"
                           " VALUES (?,?,?,?,?,?,?,?)", (valid, LAT, LON, alt, f"ZZ{n}", None, "ZZZ UA", "no_icing"))
        turb = json.dumps([{"int": intensity, "type": "", "freq": "", "base_ft": base, "top_ft": top}])
        conn.execute("INSERT INTO pirep_details VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (cur.lastrowid, "awc", valid, None, "PIREP", fl, None, None, turb, None))
        conn.execute("INSERT INTO samples VALUES (?,?,?,?,?,?,?,?)", (cur.lastrowid, "ecmwf", valid, valid, 2, "ok", None, valid))


def test_report_is_scored_on_the_layer_that_holds_it(conn):
    _report(conn, 5500, "MOD")     # between 850 and 800 hPa: 10 m/s over 490 m
    _report(conn, 8000, "NEG")     # between 800 and 700 hPa: no shear
    data = ts.collect(conn)
    assert data.intensity == [2, 0]
    e_kt, e_si, vertical, horizontal, _, _ = data.signals[0]
    assert vertical == pytest.approx(10 / 0.49)
    assert horizontal == 0.0
    assert e_si == pytest.approx((vertical ** 2 + 42) / 4)
    assert e_kt == pytest.approx(((vertical * 0.592484) ** 2 + 42) / 4, rel=1e-4)
    assert data.signals[1][0] == pytest.approx(10.5)


def test_height_is_above_the_models_ground(conn):
    _report(conn, 5500, "MOD")
    ground = ts.ground_ft(sorted(((int(p), v) for p, v in _payload(0.0)["levels"].items()), reverse=True, key=lambda q: q[0]), 950.0)
    assert 1500 < ground < 2000  # 950 hPa, between 100 m and 1,000 m
    assert ts.collect(conn).agl_ft == [pytest.approx(5500 - ground)]


def test_horizontal_shear_uses_the_neighbouring_cells():
    cols = {(0, 0): _payload(0.0), (1, 0): _payload(0.0, extra_u=5.0)}
    levels = [(int(p), v) for p, v in cols[0, 0]["levels"].items()]
    horizontal = ts.signals_at(cols, (0, 0), LAT, 5500, 5500, levels)[3]
    assert horizontal == pytest.approx(5.0 / (0.25 * 111.195) * 100)  # m/s per 100 km


def test_reports_without_a_usable_altitude_are_left_out(conn):
    _report(conn, 5500, "MOD", fl="DURD")
    _report(conn, 5500, "MOD", base=1000, top=20000)
    _report(conn, 0, "LGT", fl="GRND")
    _report(conn, 16000, "MOD", fl="DURD", base=5000, top=6000)   # the stated layer wins
    data = ts.collect(conn)
    assert len(data.intensity) == 1
    assert data.skipped == {"altitude unknown": 2, "on the ground or unreadable": 1}


def test_worst_group_counts():
    groups = [{"int": "NEG"}, {"int": "SEV"}, {"int": "??"}, {"int": "LGT"}]
    assert ts.worst_layer(json.dumps(groups))["int"] == "SEV"
    assert ts.worst_layer(json.dumps([{"int": "??"}])) is None


def test_rank_and_caught():
    assert ts.rank(np.array([2.0, 3.0]), np.array([0.0, 1.0])) == 1.0
    assert ts.rank(np.array([1.0]), np.array([1.0])) == 0.5
    assert ts.caught(np.array([0.5, 2.0]), np.linspace(0, 1, 101)) == 0.5


def test_command_prints_the_table(conn, tmp_path, capsys):
    for _ in range(3):
        _report(conn, 5500, "MOD")
        _report(conn, 8000, "NEG")
    assert ic.main(["--out", str(tmp_path), "score-turbulence"]) == 0
    text = capsys.readouterr().out
    assert "6 turbulence reports scored" in text
    assert "1.00" in text and "too few reports" in text


def test_wind_steps_split_piston_aircraft():
    """#1179: the low-level wind table, all aircraft and piston only."""
    data = ts.TurbulenceData()

    def add(wind_kt: float, cls: int, agl: float, ac: str | None) -> None:
        data.days.append("2026-01-10")
        data.intensity.append(cls)
        data.agl_ft.append(agl)
        data.signals.append((0.0, 0.0, 0.0, 0.0, 0.0, wind_kt))
        data.aircraft.append(ac)

    add(5, 0, 1000, "SEP")
    add(7, 2, 1500, "JET")
    add(36, 2, 2000, "MEP")
    add(40, 1, 2500, "SEP")
    add(50, 3, 2000, "JET")
    add(50, 0, 4000, "SEP")   # above 3,000 ft above ground: not counted
    all_rows = {r[0]: r[1:] for r in ts.wind_steps(data)}
    assert all_rows["under 10"] == (2, 0.5, 0.0, 0.5)
    assert all_rows["35 to 45"] == (2, 0.0, 0.5, 0.5)
    assert all_rows["45 and more"] == (1, 0.0, 0.0, 1.0)
    piston = {r[0]: r[1:] for r in ts.wind_steps(data, piston_only=True)}
    assert piston["under 10"] == (1, 1.0, 0.0, 0.0)
    assert piston["35 to 45"] == (2, 0.0, 0.5, 0.5)
    assert "45 and more" not in piston
    text = "\n".join(ts.format_wind_steps(data))
    assert "Piston (SEP, MEP)" in text
