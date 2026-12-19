"""Tracing the fronts drawn on DWD and Met Office charts into lines, and the GeoJSON kept beside each chart."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from weatherbrief.fetch import chart_fronts, dwd_charts
from weatherbrief.tasks import chart_collect

BLUE, RED, VIOLET = (0, 0, 255), (255, 0, 0), (238, 130, 238)


def _front(draw, pts, colour, *, symbol=None, up=True, every=180):
    """A DWD-style front: a 7 px line with symbols on one side (``up`` on the image)."""
    draw.line(pts, fill=colour, width=7, joint="curve")
    if not symbol:
        return
    (x0, y0), (x1, y1) = pts[0], pts[-1]
    n = int(math.hypot(x1 - x0, y1 - y0) // every)
    for k in range(n):
        f = (k + 0.5) / n
        cx, cy, s = x0 + (x1 - x0) * f, y0 + (y1 - y0) * f, -1 if up else 1
        if symbol == "triangle":
            draw.polygon([(cx - 25, cy), (cx + 25, cy), (cx, cy + s * 35)], fill=colour)
        else:
            draw.pieslice([cx - 25, cy - 25, cx + 25, cy + 25], 180 if up else 0, 360 if up else 180, fill=colour)


def _chart(size=(1200, 800)):
    im = Image.new("RGB", size, (205, 205, 205))
    return im, ImageDraw.Draw(im)


def _side_is_up(front) -> bool:
    """Whether ``side`` points to the top of the image for a roughly horizontal line."""
    rightwards = front.points[-1][0] > front.points[0][0]
    return front.side == (1 if rightwards else -1)


@pytest.mark.parametrize("colour, kind, symbol, up", [
    (BLUE, "cold", "triangle", True), (RED, "warm", "semicircle", False),
])
def test_line_runs_straight_through_its_symbols(colour, kind, symbol, up):
    im, d = _chart()
    _front(d, [(100, 400), (1100, 400)], colour, symbol=symbol, up=up)
    (front,) = chart_fronts.trace_chart(np.array(im), "analysis")
    assert front.kind == kind
    assert np.abs(front.points[:, 1] - 400).max() < 5      # never round a symbol
    assert sorted(front.points[[0, -1], 0]) == pytest.approx([100, 1100], abs=8)
    assert _side_is_up(front) is up


def test_front_of_one_symbol_is_kept():
    im, d = _chart()
    _front(d, [(500, 400), (590, 400)], VIOLET, symbol="semicircle", every=80)
    (front,) = chart_fronts.trace_chart(np.array(im), "analysis")
    assert front.kind == "occluded"
    assert np.ptp(front.points[:, 0]) == pytest.approx(90, abs=12)


def test_label_over_the_line_is_bridged():
    im, d = _chart()
    _front(d, [(100, 400), (1100, 400)], BLUE)
    d.rectangle([560, 370, 640, 430], fill=(0, 0, 0))
    (front,) = chart_fronts.trace_chart(np.array(im), "analysis")
    assert np.ptp(front.points[:, 0]) == pytest.approx(1000, abs=12)


def test_distant_fronts_stay_apart():
    im, d = _chart()
    _front(d, [(100, 400), (450, 400)], BLUE)
    _front(d, [(700, 400), (1100, 400)], BLUE)
    assert len(chart_fronts.trace_chart(np.array(im), "analysis")) == 2


def test_fronts_meet_at_one_point():
    im, d = _chart()
    _front(d, [(100, 600), (600, 400)], BLUE)
    _front(d, [(600, 400), (1100, 600)], RED)
    _front(d, [(600, 100), (600, 400)], VIOLET)
    fronts = chart_fronts.trace_chart(np.array(im), "analysis")
    assert {f.kind for f in fronts} == {"cold", "warm", "occluded"}
    meeting = [min((f.points[0], f.points[-1]), key=lambda p: np.hypot(*(p - [600, 400]))) for f in fronts]
    assert np.ptp(np.array(meeting), axis=0).max() < 1e-6
    assert np.hypot(*(meeting[0] - [600, 400])) < 25


def test_blank_chart_has_no_fronts():
    im, _ = _chart()
    assert chart_fronts.trace_chart(np.array(im), "analysis") == []
    assert chart_fronts.trace_chart(np.array(im), "icon") == []


def test_forecast_chart_ignores_weather_symbols_and_fills():
    im, d = _chart((800, 653))
    d.line([(200, 300), (600, 300)], fill=BLUE, width=3)
    d.ellipse([300, 100, 308, 108], fill=RED)                 # a weather symbol
    d.rectangle([20, 20, 120, 120], fill=VIOLET)              # a temperature fill
    d.line([(10, 600), (700, 600)], fill=RED, width=3)        # the legend
    (front,) = chart_fronts.trace_chart(np.array(im), "icon")
    assert front.kind == "cold"
    assert np.abs(front.points[:, 1] - 300).max() < 2


@pytest.mark.parametrize("chart_type", ["analysis", "icon"])
def test_pixels_to_lonlat_inverts_the_projection(chart_type):
    lon, lat = np.array([-9.0, 2.5, 15.0]), np.array([39.0, 49.0, 57.0])
    px = np.array([dwd_charts.lonlat_to_chart_pixel(a, b, chart_type) for a, b in zip(lon, lat)]) + 0.5
    back = dwd_charts.chart_pixel_to_lonlat(px[:, 0], px[:, 1], chart_type)
    assert np.allclose(back, [lon, lat], atol=0.15)           # within a pixel


# -- saved GeoJSON ------------------------------------------------------------


def _cycle(data_dir: Path, cycle: str, *charts: str, meta: dict | None = None) -> Path:
    cdir = dwd_charts.cycle_dir(data_dir, cycle)
    cdir.mkdir(parents=True)
    for chart_id in charts:
        im, d = _chart((800, 653))
        # Over Europe on both projections' native sizes is not needed: only the shape is.
        d.line([(300, 400), (500, 400)], fill=BLUE, width=3 if chart_id != "ana" else 7)
        im.save(cdir / f"{chart_id}.png")
    (cdir / "meta.json").write_text(json.dumps(meta or {}))
    return cdir


def _stamp(init: str, lead: int, valid: str) -> dict:
    return {"init_time": init, "lead_h": lead, "valid_time": valid, "time_source": "ocr"}


def test_fronts_are_saved_once_and_redone_when_the_chart_changes(tmp_path, monkeypatch):
    cdir = _cycle(tmp_path, "2026-12-18T12Z", "ana")
    body = chart_fronts.chart_fronts(tmp_path, "dwd", "2026-12-18T12Z", "ana")
    assert body["type"] == "FeatureCollection" and body["valid_time"] == "2026-12-18T12:00:00Z"
    (feature,) = body["features"]
    assert feature["properties"]["kind"] == "cold"
    assert json.loads((cdir / "ana_fronts.geojson").read_text()) == body

    calls = []
    monkeypatch.setattr(chart_fronts, "trace_chart_file", lambda *a: calls.append(a) or [])
    assert chart_fronts.chart_fronts(tmp_path, "dwd", "2026-12-18T12Z", "ana") == body and not calls
    im, _ = _chart((800, 653))
    im.save(cdir / "ana.png")
    assert chart_fronts.chart_fronts(tmp_path, "dwd", "2026-12-18T12Z", "ana")["features"] == [] and len(calls) == 1
    assert chart_fronts.chart_fronts(tmp_path, "dwd", "2026-12-18T12Z", "036") is None


def test_trace_missing_skips_a_bad_chart_and_honours_the_limit(tmp_path):
    _cycle(tmp_path, "2026-12-18T06Z", "ana")
    bad = _cycle(tmp_path, "2026-12-18T12Z", "ana", "036")
    (bad / "ana.png").write_bytes(b"not a png")
    assert chart_fronts.trace_missing(tmp_path, "dwd", limit=1) == ["2026-12-18T12Z/036"]
    assert chart_fronts.trace_missing(tmp_path, "dwd") == ["2026-12-18T06Z/ana"]
    assert chart_fronts.trace_missing(tmp_path, "dwd") == []
    # The bad chart is left alone until its file changes.
    im, d = _chart((800, 653))
    d.line([(300, 400), (500, 400)], fill=BLUE, width=7)
    im.save(bad / "ana.png")
    assert chart_fronts.trace_missing(tmp_path, "dwd") == ["2026-12-18T12Z/ana"]


def test_collector_traces_what_is_cached_and_survives_a_failure(tmp_path, monkeypatch):
    from weatherbrief.fetch import meteofrance_charts, metoffice_charts
    from weatherbrief.fetch.chart_cache import RefreshReport

    for mod in (dwd_charts, metoffice_charts):
        monkeypatch.setattr(mod, "refresh_charts_if_due", lambda d: RefreshReport())
    monkeypatch.setattr(meteofrance_charts, "enabled", lambda: False)
    _cycle(tmp_path, "2026-12-18T12Z", "ana")
    result = chart_collect.collect_once(tmp_path)
    assert result.traced == ["dwd/2026-12-18T12Z/ana"] and result.changed
    assert "fronts traced on 1 charts" in result.summary()

    def boom(*a, **k):
        raise RuntimeError("no")

    monkeypatch.setattr(chart_fronts, "trace_missing", boom)
    assert chart_collect.collect_once(tmp_path).errors == {}


def test_front_times_list_every_run_newest_first_within_a_time(tmp_path):
    _cycle(tmp_path, "2026-12-17T12Z", "ana", "036", "060", meta={
        "036": _stamp("2026-12-17T00:00:00Z", 36, "2026-12-18T12:00:00Z"),
        "060": _stamp("2026-12-17T00:00:00Z", 60, "2026-12-19T12:00:00Z"),
    })
    _cycle(tmp_path, "2026-12-18T12Z", "ana", "036", "060", meta={
        "036": _stamp("2026-12-18T00:00:00Z", 36, "2026-12-19T12:00:00Z"),      # 060: run never read
    })
    got = [(t["valid_time"], t["run_cycle"], t["chart_id"]) for t in chart_fronts.front_times(tmp_path, "dwd")]
    assert got == [
        ("2026-12-17T12:00:00Z", "2026-12-17T12Z", "ana"),
        ("2026-12-18T12:00:00Z", "2026-12-18T12Z", "ana"),
        ("2026-12-18T12:00:00Z", "2026-12-17T12Z", "036"),
        ("2026-12-19T12:00:00Z", "2026-12-18T12Z", "036"),
        ("2026-12-19T12:00:00Z", "2026-12-17T12Z", "060"),
    ]


def test_front_times_name_a_copied_forecast_once(tmp_path):
    stamp = {"036": _stamp("2026-12-18T00:00:00Z", 36, "2026-12-19T12:00:00Z")}
    for cycle in ("2026-12-18T00Z", "2026-12-18T06Z"):
        _cycle(tmp_path, cycle, "036", meta=stamp)
    (only,) = chart_fronts.front_times(tmp_path, "dwd")
    assert (only["run_cycle"], only["init_time"]) == ("2026-12-18T06Z", "2026-12-18T00:00:00Z")


def test_a_copied_forecast_chart_is_not_traced_again(tmp_path, monkeypatch):
    stamp = {"036": _stamp("2026-12-18T00:00:00Z", 36, "2026-12-19T12:00:00Z")}
    _cycle(tmp_path, "2026-12-18T06Z", "036", meta=stamp)
    _cycle(tmp_path, "2026-12-18T12Z", "036", meta=stamp)
    first = chart_fronts.chart_fronts(tmp_path, "dwd", "2026-12-18T06Z", "036")
    monkeypatch.setattr(chart_fronts, "trace_chart_file", lambda *a: pytest.fail("traced twice"))
    copy = chart_fronts.chart_fronts(tmp_path, "dwd", "2026-12-18T12Z", "036")
    assert copy["features"] == first["features"] != []
    assert (copy["run_cycle"], copy["valid_time"]) == ("2026-12-18T12Z", first["valid_time"])


# -- Met Office ---------------------------------------------------------------


def test_met_office_thickness_contours_are_not_warm_fronts():
    im = Image.new("RGB", (800, 540), (100, 205, 228))
    d = ImageDraw.Draw(im)
    d.line([(200, 300), (500, 300)], fill=(254, 50, 0), width=2)
    for x in range(200, 600, 14):                                # dashed thickness line
        d.line([(x, 400), (x + 8, 400)], fill=(196, 76, 85), width=1)
    d.line([(10, 30), (250, 30)], fill=(229, 50, 229), width=3)  # the title box
    (front,) = chart_fronts.trace_chart(np.array(im), "colour")
    assert front.kind == "warm"
    assert np.abs(front.points[:, 1] - 300.5).max() < 1.5
    assert np.ptp(front.points[:, 0]) == pytest.approx(300, abs=4)


def test_met_office_lines_are_saved_with_the_run_s_own_times(tmp_path):
    from weatherbrief.fetch import metoffice_charts

    cdir = metoffice_charts.cycle_dir(tmp_path, "2026-12-18T12Z")
    cdir.mkdir(parents=True)
    im = Image.new("RGB", (800, 540), (100, 205, 228))
    ImageDraw.Draw(im).line([(300, 300), (500, 300)], fill=(0, 50, 254), width=2)
    for chart_id in ("ana", "024"):
        im.save(cdir / f"{chart_id}.gif")
    assert chart_fronts.trace_missing(tmp_path, "metoffice") == ["2026-12-18T12Z/ana", "2026-12-18T12Z/024"]
    body = json.loads((cdir / "024_fronts.geojson").read_text())
    assert (body["valid_time"], body["init_time"]) == ("2026-12-19T12:00:00Z", "2026-12-18T12:00:00Z")
    assert "Met Office" in body["source"] and body["features"][0]["properties"]["kind"] == "cold"
    assert [(t["chart_id"], t["lead_h"]) for t in chart_fronts.front_times(tmp_path, "metoffice")] == [("ana", 0), ("024", 24)]


def test_a_chart_evicted_while_tracing_does_not_stop_the_rest(tmp_path, monkeypatch):
    _cycle(tmp_path, "2026-12-18T06Z", "ana")
    going = _cycle(tmp_path, "2026-12-18T12Z", "ana")
    real = chart_fronts.trace_chart_file

    def trace(path, *args):
        if path.parent == going:
            path.unlink()
        return real(path, *args)

    monkeypatch.setattr(chart_fronts, "trace_chart_file", trace)
    assert chart_fronts.trace_missing(tmp_path, "dwd") == ["2026-12-18T06Z/ana"]
    assert chart_fronts.trace_missing(tmp_path, "dwd") == []
    assert not any(tmp_path in p.parents for p in chart_fronts._failed)
