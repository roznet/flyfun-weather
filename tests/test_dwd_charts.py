"""Tests for the DWD hobbymet chart cache."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import responses

from weatherbrief.fetch.dwd_charts import (
    CHART_IDS,
    CHART_NATIVE_SIZE,
    DWD_BASE_URL,
    FORECAST_OFFSETS_H,
    build_route_overlay,
    chart_meta,
    cycle_dir,
    evict_cycles_older_than,
    evict_old_cycles,
    list_cycles,
    lonlat_to_chart_pixel,
    parse_run_cycle_from_last_modified,
    refresh_charts,
    resolve_chart_path,
    select_default_chart_id,
    _FILENAMES,
)


_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"x" * 64  # plausibly minimal


def _url(chart_id: str) -> str:
    return f"{DWD_BASE_URL}/{_FILENAMES[chart_id]}"


# ---------------------------------------------------------------------------
# parse_run_cycle_from_last_modified
# ---------------------------------------------------------------------------


def test_parse_run_cycle_rounds_down_to_synoptic_hour():
    # 09:42 UTC → 06Z (not 12Z). Per spec: round DOWN.
    assert (
        parse_run_cycle_from_last_modified("Wed, 08 May 2026 09:42:00 GMT")
        == "2026-05-08T06Z"
    )


def test_parse_run_cycle_at_synoptic_boundary():
    # Exactly 12:00 UTC stays at 12Z, not 06Z.
    assert (
        parse_run_cycle_from_last_modified("Wed, 08 May 2026 12:00:00 GMT")
        == "2026-05-08T12Z"
    )


def test_parse_run_cycle_handles_each_synoptic_hour():
    cases = [
        ("Wed, 08 May 2026 00:30:00 GMT", "2026-05-08T00Z"),
        ("Wed, 08 May 2026 05:59:59 GMT", "2026-05-08T00Z"),
        ("Wed, 08 May 2026 06:00:00 GMT", "2026-05-08T06Z"),
        ("Wed, 08 May 2026 17:59:00 GMT", "2026-05-08T12Z"),
        ("Wed, 08 May 2026 18:00:00 GMT", "2026-05-08T18Z"),
        ("Wed, 08 May 2026 23:59:00 GMT", "2026-05-08T18Z"),
    ]
    for header, expected in cases:
        assert parse_run_cycle_from_last_modified(header) == expected, header


def test_parse_run_cycle_invalid_returns_none():
    assert parse_run_cycle_from_last_modified(None) is None
    assert parse_run_cycle_from_last_modified("") is None
    assert parse_run_cycle_from_last_modified("not a date") is None


# ---------------------------------------------------------------------------
# select_default_chart_id
# ---------------------------------------------------------------------------


def test_select_default_chart_etd_within_3h_picks_analysis():
    issued = datetime(2026, 5, 8, 6, 0, tzinfo=timezone.utc)
    etd = issued + timedelta(hours=2, minutes=30)
    assert select_default_chart_id(etd, "2026-05-08T06Z") == "ana"


def test_select_default_same_day_etd_past_3h_picks_analysis():
    """Analysis valid 00Z, forecasts from the 00Z run: a 09:45Z ETD is 9.75h
    from the analysis and 26h from +36h — the current chart, not tomorrow's."""
    run = datetime(2026, 10, 17, tzinfo=timezone.utc)
    valid = {cid: run + timedelta(hours=h) for cid, h in FORECAST_OFFSETS_H.items() if cid != "ana"}
    etd = datetime(2026, 10, 17, 9, 45, tzinfo=timezone.utc)
    assert select_default_chart_id(etd, "2026-10-17T00Z", valid_times=valid) == "ana"
    # Past the midpoint between analysis and +36h, the forecast is nearer.
    assert select_default_chart_id(
        run + timedelta(hours=19), "2026-10-17T00Z", valid_times=valid,
    ) == "036"


def test_select_default_chart_etd_at_36h_picks_036():
    issued = datetime(2026, 5, 8, 6, 0, tzinfo=timezone.utc)
    etd = issued + timedelta(hours=36)
    assert select_default_chart_id(etd, "2026-05-08T06Z") == "036"


def test_select_default_chart_etd_between_offsets_picks_nearest():
    issued = datetime(2026, 5, 8, 6, 0, tzinfo=timezone.utc)
    # 48h is equidistant between 36 and 60 (DWD publishes no 048) — tie-break to earlier
    assert select_default_chart_id(
        issued + timedelta(hours=48), "2026-05-08T06Z",
    ) == "036"
    # 50h closer to 60 than 36
    assert select_default_chart_id(
        issued + timedelta(hours=50), "2026-05-08T06Z",
    ) == "060"
    # 96h closer to 84 than 108
    assert select_default_chart_id(
        issued + timedelta(hours=96), "2026-05-08T06Z",
    ) == "084"


def test_select_default_chart_etd_beyond_horizon_returns_108():
    issued = datetime(2026, 5, 8, 6, 0, tzinfo=timezone.utc)
    assert select_default_chart_id(
        issued + timedelta(hours=200), "2026-05-08T06Z",
    ) == "108"


def test_select_default_skips_unavailable_offsets():
    """A forecast chart can fail to fetch — never default to a missing one."""
    issued = datetime(2026, 5, 8, 6, 0, tzinfo=timezone.utc)
    available = {"ana", "036", "060", "084"}  # 108 failed to fetch
    # 108h out would normally pick 108; constrained, falls back to nearest available (084)
    assert select_default_chart_id(
        issued + timedelta(hours=108), "2026-05-08T06Z", available_ids=available,
    ) == "084"
    # within the available range it still picks the true nearest
    assert select_default_chart_id(
        issued + timedelta(hours=60), "2026-05-08T06Z", available_ids=available,
    ) == "060"
    # no forecast charts available at all -> analysis
    assert select_default_chart_id(
        issued + timedelta(hours=48), "2026-05-08T06Z", available_ids={"ana"},
    ) == "ana"


# ---------------------------------------------------------------------------
# refresh_charts
# ---------------------------------------------------------------------------


def _add_chart_response(chart_id: str, last_modified: str, status: int = 200, etag: str = "abc"):
    headers = {"Last-Modified": last_modified, "ETag": etag}
    body = _PNG_BYTES if status == 200 else b""
    responses.add(responses.GET, _url(chart_id), body=body, status=status, headers=headers)


@responses.activate
def test_refresh_first_run_downloads_all_six(tmp_path: Path):
    lm = "Wed, 08 May 2026 06:30:00 GMT"
    for cid in CHART_IDS:
        _add_chart_response(cid, lm, status=200, etag=f'"{cid}-1"')

    report = refresh_charts(tmp_path)

    assert report.error is None
    assert report.run_cycle == "2026-05-08T06Z"
    assert sorted(report.charts_refreshed) == sorted(CHART_IDS)
    assert report.charts_unchanged == []
    assert report.charts_failed == []

    # All files written
    cdir = cycle_dir(tmp_path, report.run_cycle)
    for cid in CHART_IDS:
        assert (cdir / f"{cid}.png").exists()
    assert (cdir / "meta.json").exists()
    # meta has last_modified and etag for every chart
    for cid in CHART_IDS:
        m = chart_meta(tmp_path, report.run_cycle, cid)
        assert m is not None
        assert m["last_modified"]
        assert m["etag"] == f'"{cid}-1"'


@responses.activate
def test_refresh_second_run_304s_everything(tmp_path: Path):
    # Seed: first run downloads everything
    lm = "Wed, 08 May 2026 06:30:00 GMT"
    for cid in CHART_IDS:
        _add_chart_response(cid, lm, status=200, etag=f'"{cid}-1"')
    refresh_charts(tmp_path)

    # Second run: server returns 304 for all
    responses.reset()
    for cid in CHART_IDS:
        _add_chart_response(cid, lm, status=304, etag=f'"{cid}-1"')
    report = refresh_charts(tmp_path)

    assert report.error is None
    assert report.run_cycle == "2026-05-08T06Z"
    assert report.charts_refreshed == []
    assert sorted(report.charts_unchanged) == sorted(CHART_IDS)
    assert report.charts_failed == []
    # No new cycle directory was created
    assert list_cycles(tmp_path) == ["2026-05-08T06Z"]


@responses.activate
def test_refresh_new_cycle_creates_new_dir(tmp_path: Path):
    # Seed cycle 06Z
    for cid in CHART_IDS:
        _add_chart_response(
            cid, "Wed, 08 May 2026 06:30:00 GMT", status=200, etag=f'"{cid}-06"',
        )
    refresh_charts(tmp_path)
    responses.reset()

    # Server now publishes 12Z run
    for cid in CHART_IDS:
        _add_chart_response(
            cid, "Wed, 08 May 2026 12:42:00 GMT", status=200, etag=f'"{cid}-12"',
        )
    report = refresh_charts(tmp_path)

    assert report.run_cycle == "2026-05-08T12Z"
    assert sorted(report.charts_refreshed) == sorted(CHART_IDS)
    cycles = list_cycles(tmp_path)
    assert "2026-05-08T06Z" in cycles
    assert "2026-05-08T12Z" in cycles


@responses.activate
def test_refresh_one_forecast_failure_doesnt_kill_others(tmp_path: Path):
    lm = "Wed, 08 May 2026 06:30:00 GMT"
    for cid in CHART_IDS:
        if cid == "060":
            _add_chart_response(cid, lm, status=500)
        else:
            _add_chart_response(cid, lm, status=200, etag=f'"{cid}-1"')

    report = refresh_charts(tmp_path)

    assert report.run_cycle == "2026-05-08T06Z"
    assert "060" in report.charts_failed
    # The five other charts still landed
    for cid in CHART_IDS:
        if cid != "060":
            assert cid in report.charts_refreshed


@responses.activate
def test_refresh_analysis_failure_aborts(tmp_path: Path):
    _add_chart_response("ana", "", status=500)
    # Forecasts won't be queried because we abort early.
    report = refresh_charts(tmp_path)
    assert report.run_cycle is None
    assert report.error is not None
    assert "ana" in report.charts_failed


# ---------------------------------------------------------------------------
# eviction
# ---------------------------------------------------------------------------


def test_evict_old_cycles_keeps_n_newest(tmp_path: Path):
    root = tmp_path / "dwd_charts"
    for name in [
        "2026-05-06T00Z",
        "2026-05-06T06Z",
        "2026-05-06T12Z",
        "2026-05-06T18Z",
        "2026-05-07T00Z",
    ]:
        (root / name).mkdir(parents=True)

    evicted = evict_old_cycles(tmp_path, keep=2)

    assert sorted(evicted) == sorted(
        ["2026-05-06T00Z", "2026-05-06T06Z", "2026-05-06T12Z"]
    )
    remaining = list_cycles(tmp_path)
    assert remaining == ["2026-05-06T18Z", "2026-05-07T00Z"]


def test_evict_old_cycles_noop_when_under_limit(tmp_path: Path):
    root = tmp_path / "dwd_charts"
    (root / "2026-05-08T00Z").mkdir(parents=True)
    (root / "2026-05-08T06Z").mkdir(parents=True)
    assert evict_old_cycles(tmp_path, keep=8) == []


def test_evict_cycles_older_than_uses_cycle_datetime(tmp_path: Path):
    root = tmp_path / "dwd_charts"
    # Older than 24h
    (root / "2026-05-06T00Z").mkdir(parents=True)
    # Within 24h of "now" (test uses real clock — choose dates accordingly)
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(hours=2)).strftime("%Y-%m-%dT%HZ")
    (root / recent).mkdir(parents=True)

    evicted = evict_cycles_older_than(tmp_path, max_age_hours=24)
    assert "2026-05-06T00Z" in evicted
    assert recent not in evicted


# ---------------------------------------------------------------------------
# resolve_chart_path / chart_meta
# ---------------------------------------------------------------------------


def test_resolve_chart_path_hit_and_miss(tmp_path: Path):
    cdir = cycle_dir(tmp_path, "2026-05-08T06Z")
    cdir.mkdir(parents=True)
    (cdir / "ana.png").write_bytes(_PNG_BYTES)

    assert resolve_chart_path(tmp_path, "2026-05-08T06Z", "ana") == cdir / "ana.png"
    assert resolve_chart_path(tmp_path, "2026-05-08T06Z", "036") is None
    # Bogus chart_id
    assert resolve_chart_path(tmp_path, "2026-05-08T06Z", "999") is None


def test_chart_meta_returns_none_on_miss(tmp_path: Path):
    assert chart_meta(tmp_path, "2026-05-08T06Z", "ana") is None


# ---------------------------------------------------------------------------
# lonlat_to_chart_pixel + build_route_overlay
# ---------------------------------------------------------------------------


def test_lonlat_to_chart_pixel_inside_chart_bounds():
    """A central-Europe point projects inside the chart frame on both calibrations."""
    # Frankfurt-ish (~50N 8E) — well inside both NA charts.
    for chart_type, (w, h) in CHART_NATIVE_SIZE.items():
        x, y = lonlat_to_chart_pixel(8.0, 50.0, chart_type)
        assert 0 < x < w, f"{chart_type} x out of range: {x}"
        assert 0 < y < h, f"{chart_type} y out of range: {y}"


def test_lonlat_to_chart_pixel_unknown_chart_raises():
    with pytest.raises(ValueError):
        lonlat_to_chart_pixel(0.0, 50.0, "bogus")


def test_lonlat_to_chart_pixel_distinct_points_distinct_pixels():
    """Two well-separated points must not collapse to the same pixel."""
    p_paris = lonlat_to_chart_pixel(2.35, 48.86, "icon")  # Paris
    p_oslo = lonlat_to_chart_pixel(10.75, 59.91, "icon")  # Oslo
    assert p_paris != p_oslo
    # Oslo is north and east of Paris on this chart — y should be smaller (north = up = lower y)
    assert p_oslo[1] < p_paris[1]


def test_build_route_overlay_shape():
    waypoints = [
        ("EGTF", 51.34, -0.55),
        ("LFPB", 48.97, 2.44),
        ("LSGS", 46.22, 7.33),
    ]
    overlay = build_route_overlay(waypoints)

    assert set(overlay.keys()) == {"analysis", "icon"}
    for chart_type in ("analysis", "icon"):
        section = overlay[chart_type]
        assert section["native_size"] == list(CHART_NATIVE_SIZE[chart_type])
        assert len(section["waypoints"]) == 3
        for orig, projected in zip(waypoints, section["waypoints"]):
            assert projected["icao"] == orig[0]
            assert projected["lat"] == orig[1]
            assert projected["lon"] == orig[2]
            assert isinstance(projected["x"], int)
            assert isinstance(projected["y"], int)


def test_build_route_overlay_handles_empty_waypoints():
    overlay = build_route_overlay([])
    assert overlay["analysis"]["waypoints"] == []
    assert overlay["icon"]["waypoints"] == []


# ---------------------------------------------------------------------------
# forecast run / valid time stamps
# ---------------------------------------------------------------------------


@responses.activate
def test_refresh_stamps_forecast_run_and_valid_time(tmp_path: Path):
    from weatherbrief.fetch.dwd_charts import forecast_stamps

    # The analysis rolled to 18Z but the forecasts are the 00Z run, published at
    # 05:18. Test bytes aren't a real chart, so OCR reads nothing and the stamp
    # comes from each forecast's own Last-Modified.
    _add_chart_response("ana", "Mon, 14 Sep 2026 18:30:00 GMT")
    for cid in CHART_IDS:
        if cid != "ana":
            _add_chart_response(cid, "Mon, 14 Sep 2026 05:18:13 GMT")

    report = refresh_charts(tmp_path)

    assert report.run_cycle == "2026-09-14T18Z"
    assert "valid_time" not in chart_meta(tmp_path, report.run_cycle, "ana")
    assert sorted(forecast_stamps(tmp_path, report.run_cycle)) == ["036", "060", "084", "108"]
    m108 = chart_meta(tmp_path, report.run_cycle, "108")
    assert m108["init_time"] == "2026-09-14T00:00:00Z"
    assert m108["lead_h"] == 108
    assert m108["valid_time"] == "2026-09-18T12:00:00Z"
    assert m108["time_source"] == "last_modified"


@responses.activate
def test_refresh_keeps_stamps_on_304_and_backfills_unstamped_entries(tmp_path: Path, monkeypatch):
    import json

    from weatherbrief.fetch import dwd_charts
    from weatherbrief.fetch.dwd_charts import forecast_stamps

    lm = "Mon, 14 Sep 2026 05:18:13 GMT"
    for cid in CHART_IDS:
        _add_chart_response(cid, lm, etag=f'"{cid}-1"')
    report = refresh_charts(tmp_path)
    cdir = cycle_dir(tmp_path, report.run_cycle)

    # A cache written before stamping existed: strip one entry's stamp.
    meta = json.loads((cdir / "meta.json").read_text())
    for key in ("init_time", "lead_h", "valid_time", "time_source"):
        meta["036"].pop(key)
    (cdir / "meta.json").write_text(json.dumps(meta))

    real = dwd_charts.read_forecast_stamp
    read: list[str] = []

    def spy(path, **kwargs):
        read.append(path.stem)
        return real(path, **kwargs)

    monkeypatch.setattr(dwd_charts, "read_forecast_stamp", spy)

    responses.reset()
    for cid in CHART_IDS:
        _add_chart_response(cid, lm, status=304, etag=f'"{cid}-1"')
    refresh_charts(tmp_path)

    assert read == ["036"]  # stamped entries aren't re-read on a 304
    assert sorted(forecast_stamps(tmp_path, report.run_cycle)) == ["036", "060", "084", "108"]


def test_select_default_uses_recorded_valid_times_over_cycle_offsets():
    # Cycle named by an 18Z analysis; forecasts from the 00Z run. An ETD 48h
    # after the cycle is 18Z two days on. By cycle offsets +36h and +60h tie
    # (12h each side) and the earlier wins; by the recorded run +60h (valid
    # 12Z) is 6h away and wins outright.
    run = datetime(2026, 9, 14, tzinfo=timezone.utc)
    valid = {cid: run + timedelta(hours=h) for cid, h in FORECAST_OFFSETS_H.items() if cid != "ana"}
    etd = datetime(2026, 9, 16, 18, tzinfo=timezone.utc)
    assert select_default_chart_id(etd, "2026-09-14T18Z") == "036"
    assert select_default_chart_id(etd, "2026-09-14T18Z", valid_times=valid) == "060"


# ---------------------------------------------------------------------------
# refresh_charts_if_due — throttling, single flight, cache fallback
# ---------------------------------------------------------------------------

from weatherbrief.fetch import dwd_charts as _dwd  # noqa: E402
from weatherbrief.fetch.dwd_charts import check_due_reason, refresh_charts_if_due  # noqa: E402

_CYCLE = "2026-05-08T06Z"
_CYCLE_DT = datetime(2026, 5, 8, 6, tzinfo=timezone.utc)


def _seed_cycle(data_dir: Path, *, forecast_run: datetime = datetime(2026, 5, 8, 0, tzinfo=timezone.utc),
                ids: tuple[str, ...] = CHART_IDS) -> None:
    """A cached cycle with every chart and forecast stamps from ``forecast_run``."""
    import json

    cdir = cycle_dir(data_dir, _CYCLE)
    cdir.mkdir(parents=True)
    meta = {}
    for cid in ids:
        (cdir / f"{cid}.png").write_bytes(_PNG_BYTES)
        entry = {"last_modified": "2026-05-08T07:50:00+00:00", "etag": f'"{cid}"'}
        if cid != "ana":
            lead = FORECAST_OFFSETS_H[cid]
            entry |= {"init_time": forecast_run.isoformat(), "lead_h": lead,
                      "valid_time": (forecast_run + timedelta(hours=lead)).isoformat()}
        meta[cid] = entry
    (cdir / "meta.json").write_text(json.dumps(meta))


def _state(checked_at: datetime, ok: bool = True) -> dict:
    return {"checked_at": checked_at.isoformat(), "ok": ok}


def _due(data_dir: Path, now: datetime, state: dict) -> str | None:
    return check_due_reason(data_dir, _dwd._cached_report(data_dir), state, now)


def test_check_not_due_between_publications(tmp_path: Path):
    _seed_cycle(tmp_path)
    now = datetime(2026, 5, 8, 10, 0, tzinfo=timezone.utc)
    assert _due(tmp_path, now, _state(now - timedelta(minutes=30))) is None


def test_check_due_once_next_analysis_can_be_out(tmp_path: Path):
    _seed_cycle(tmp_path)
    # 12Z analysis can appear from 13:00Z.
    now = datetime(2026, 5, 8, 13, 5, tzinfo=timezone.utc)
    assert _due(tmp_path, now, _state(now - timedelta(minutes=30))) == "next analysis due"
    # …but never more often than every ten minutes while waiting for it.
    assert _due(tmp_path, now, _state(now - timedelta(minutes=4))) is None


def test_check_due_for_todays_forecasts(tmp_path: Path):
    # Cached forecasts are yesterday's 00Z run; today's appear from 03Z.
    _seed_cycle(tmp_path, forecast_run=datetime(2026, 5, 7, 0, tzinfo=timezone.utc))
    now = datetime(2026, 5, 8, 9, 0, tzinfo=timezone.utc)
    assert _due(tmp_path, now, _state(now - timedelta(minutes=30))) == "today's forecast charts due"


def test_check_stays_due_until_every_forecast_is_todays(tmp_path: Path):
    # DWD publishes the forecasts one by one: 036 is today's, the rest aren't yet.
    import json

    _seed_cycle(tmp_path, forecast_run=datetime(2026, 5, 7, 0, tzinfo=timezone.utc))
    meta_path = cycle_dir(tmp_path, _CYCLE) / "meta.json"
    meta = json.loads(meta_path.read_text())
    now = datetime(2026, 5, 8, 9, 0, tzinfo=timezone.utc)
    state = _state(now - timedelta(minutes=30))
    for cid in ("036", "060", "084", "108"):
        assert _due(tmp_path, now, state) == "today's forecast charts due"
        meta[cid]["init_time"] = "2026-05-08T00:00:00Z"
        meta_path.write_text(json.dumps(meta))
    assert _due(tmp_path, now, state) is None


def test_check_due_when_a_chart_is_missing_or_last_check_failed(tmp_path: Path):
    _seed_cycle(tmp_path, ids=("ana", "036", "060"))
    now = datetime(2026, 5, 8, 10, 0, tzinfo=timezone.utc)
    assert _due(tmp_path, now, _state(now - timedelta(minutes=30))) == "charts missing from the cached cycle"
    assert _due(tmp_path, now, _state(now - timedelta(minutes=30), ok=False)) == "previous check failed"
    assert _due(tmp_path, now, _state(now - timedelta(minutes=5), ok=False)) is None


def test_check_due_with_empty_cache_or_no_state(tmp_path: Path):
    now = datetime(2026, 5, 8, 10, 0, tzinfo=timezone.utc)
    assert _due(tmp_path, now, {}) == "nothing cached"
    _seed_cycle(tmp_path)
    assert _due(tmp_path, now, {}) == "no previous check"
    assert _due(tmp_path, now, _state(now - timedelta(hours=4))) == "last check over 3 h ago"


@responses.activate
def test_refresh_if_due_serves_cache_without_asking_dwd(tmp_path: Path):
    _seed_cycle(tmp_path)
    now = datetime(2026, 5, 8, 10, 0, tzinfo=timezone.utc)
    _dwd.write_check_state(_dwd._cache.cache_root(tmp_path), now=now - timedelta(minutes=20), ok=True, error=None)

    report = refresh_charts_if_due(tmp_path, now=now)

    assert len(responses.calls) == 0
    assert report.from_cache and report.run_cycle == _CYCLE
    assert sorted(report.charts_unchanged) == sorted(CHART_IDS)


@responses.activate
def test_failed_check_falls_back_to_cached_cycle(tmp_path: Path):
    _seed_cycle(tmp_path)
    responses.add(responses.GET, _url("ana"), body=responses.ConnectionError("SSL: INVALID_SESSION_ID"))
    now = datetime(2026, 5, 8, 13, 30, tzinfo=timezone.utc)  # 12Z analysis due

    report = refresh_charts_if_due(tmp_path, now=now)

    assert report.from_cache and report.run_cycle == _CYCLE
    assert "unreachable" in (report.error or "")
    state = _dwd.read_check_state(_dwd._cache.cache_root(tmp_path))
    assert state["ok"] is False
    # The next briefing a minute later doesn't retry yet.
    responses.reset()
    again = refresh_charts_if_due(tmp_path, now=now + timedelta(minutes=1))
    assert len(responses.calls) == 0 and again.run_cycle == _CYCLE


@responses.activate
def test_failed_check_with_empty_cache_still_reports_failure(tmp_path: Path):
    _add_chart_response("ana", "", status=500)
    report = refresh_charts_if_due(tmp_path, now=datetime(2026, 5, 8, 10, tzinfo=timezone.utc))
    assert report.run_cycle is None and not report.from_cache


def test_concurrent_briefings_make_one_check(tmp_path: Path, monkeypatch):
    """The second briefing waits for the first's check, then finds nothing due."""
    import threading

    calls: list[int] = []

    def fake_refresh(data_dir, timeout=30):
        calls.append(1)
        _seed_cycle(data_dir)
        return _dwd.RefreshReport(run_cycle=_CYCLE, charts_refreshed=list(CHART_IDS))

    monkeypatch.setattr(_dwd, "refresh_charts", fake_refresh)
    now = datetime(2026, 5, 8, 10, 0, tzinfo=timezone.utc)
    results = []
    threads = [threading.Thread(target=lambda: results.append(refresh_charts_if_due(tmp_path, now=now)))
               for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(calls) == 1
    assert {r.run_cycle for r in results} == {_CYCLE}
