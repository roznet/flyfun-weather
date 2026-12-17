"""Surface-chart collector, Met Office due-gate and the shared disk budget (#1116)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from weatherbrief.api._chart_manifest import build_pack_charts_manifest
from weatherbrief.fetch import chart_cache, dwd_charts, meteofrance_charts, metoffice_charts
from weatherbrief.fetch.chart_cache import (
    CHARTS_KEEP_GB_ENV,
    RefreshReport,
    charts_budget_bytes,
    enforce_budget,
    read_check_state,
    write_check_state,
)
from weatherbrief.models import BriefingPackMeta
from weatherbrief.tasks import chart_collect

MB = 1_000_000
NOW = datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _no_env_budget(monkeypatch):
    monkeypatch.delenv(CHARTS_KEEP_GB_ENV, raising=False)


def _cycle_key(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%HZ")


def _cycle(module, data_dir: Path, dt: datetime, size_mb: float = 0.0, chart_id: str = "ana") -> Path:
    cdir = module.cycle_dir(data_dir, _cycle_key(dt))
    cdir.mkdir(parents=True, exist_ok=True)
    ext = "gif" if module is metoffice_charts else "png"
    (cdir / f"{chart_id}.{ext}").write_bytes(b"\0" * int(size_mb * MB))
    return cdir


def _dwd_cycles(data_dir: Path, n: int, size_mb: float, *, newest: datetime = NOW) -> list[Path]:
    """``n`` DWD cycles 6 h apart, oldest first."""
    return [_cycle(dwd_charts, data_dir, newest - timedelta(hours=6 * i), size_mb)
            for i in reversed(range(n))]


# --- budget parsing ---------------------------------------------------------


@pytest.mark.parametrize("raw, expected", [
    ("10", 10_000_000_000), ("0.5", 500_000_000), ("", None), ("0", None), ("-1", None), ("ten", None),
])
def test_budget_from_env(monkeypatch, raw, expected):
    monkeypatch.setenv(CHARTS_KEEP_GB_ENV, raw)
    assert charts_budget_bytes() == expected


# --- enforce_budget -----------------------------------------------------------


def test_budget_keeps_newest_cycles_past_the_old_count(tmp_path):
    """20 DWD cycles of 1 MB: a 15 MB budget keeps the newest 15, not the old 8."""
    cycles = _dwd_cycles(tmp_path, 20, 1)
    evicted = enforce_budget(tmp_path, [dwd_charts._cache], 15 * MB)
    assert [p.exists() for p in cycles] == [False] * 5 + [True] * 15
    assert evicted == {"dwd": [p.name for p in cycles[:5]]}


def test_budget_never_cuts_below_each_sources_count_minimum(tmp_path):
    """A budget smaller than the newest keep_cycles still keeps them."""
    cycles = _dwd_cycles(tmp_path, 10, 1)
    enforce_budget(tmp_path, [dwd_charts._cache], 1 * MB)
    keep = dwd_charts._cache.keep_cycles
    assert [p.exists() for p in cycles] == [False] * (10 - keep) + [True] * keep


def test_budget_is_spent_once_and_every_older_cycle_goes(tmp_path):
    """A big cycle that doesn't fit ends the kept window; smaller older ones go too."""
    keep = dwd_charts._cache.keep_cycles
    cycles = _dwd_cycles(tmp_path, keep + 3, 1)
    big = cycles[2]  # newest unprotected cycle
    (big / "ana.png").write_bytes(b"\0" * (5 * MB))
    enforce_budget(tmp_path, [dwd_charts._cache], (keep + 2) * MB)
    assert not any(p.exists() for p in cycles[:3])
    assert all(p.exists() for p in cycles[3:])


def test_budget_is_shared_across_sources_newest_first(tmp_path):
    """Sources interleave by cycle time: an old Met Office cycle goes before a
    newer DWD one, whatever source it belongs to."""
    caches = [dwd_charts._cache, metoffice_charts._cache]
    dwd = _dwd_cycles(tmp_path, dwd_charts._cache.keep_cycles, 0)  # protected, empty
    mo = [_cycle(metoffice_charts, tmp_path, NOW - timedelta(hours=12 * i), 0)
          for i in reversed(range(metoffice_charts._cache.keep_cycles))]
    old_dwd = _cycle(dwd_charts, tmp_path, NOW - timedelta(days=10), 1)
    older_mo = _cycle(metoffice_charts, tmp_path, NOW - timedelta(days=12), 1)
    oldest_dwd = _cycle(dwd_charts, tmp_path, NOW - timedelta(days=13), 1)

    evicted = enforce_budget(tmp_path, caches, int(1.5 * MB))

    assert all(p.exists() for p in dwd + mo)
    assert old_dwd.exists()
    assert not older_mo.exists() and not oldest_dwd.exists()
    assert evicted == {"metoffice": [older_mo.name], "dwd": [oldest_dwd.name]}


def test_budget_leaves_non_cycle_entries_alone(tmp_path):
    _dwd_cycles(tmp_path, 12, 1)
    stray = dwd_charts.cache_root(tmp_path) / "not-a-cycle"
    stray.mkdir()
    state = dwd_charts.cache_root(tmp_path) / ".check_state.json"
    state.write_text("{}")
    enforce_budget(tmp_path, [dwd_charts._cache], 0)
    assert stray.exists() and state.exists()
    assert len(dwd_charts.list_cycles(tmp_path)) == dwd_charts._cache.keep_cycles + 1


# --- refresh eviction follows the budget switch -------------------------------


def test_refresh_eviction_by_count_without_budget(tmp_path):
    cycles = _dwd_cycles(tmp_path, 12, 0)
    evicted = dwd_charts._cache.evict_after_refresh(tmp_path, keep=8)
    assert evicted == [p.name for p in cycles[:4]]


def test_refresh_eviction_skipped_with_budget(tmp_path, monkeypatch):
    monkeypatch.setenv(CHARTS_KEEP_GB_ENV, "10")
    _dwd_cycles(tmp_path, 12, 0)
    for cache in chart_collect.chart_caches():
        assert cache.evict_after_refresh(tmp_path, keep=1) == []
    assert len(dwd_charts.list_cycles(tmp_path)) == 12


# --- retention pass -------------------------------------------------------------


def test_retention_without_budget_is_the_old_dwd_14_day_wipe(tmp_path):
    now = datetime.now(timezone.utc)
    recent = _cycle(dwd_charts, tmp_path, now - timedelta(days=13), 0)
    stale = _cycle(dwd_charts, tmp_path, now - timedelta(days=15), 0)
    mo_stale = _cycle(metoffice_charts, tmp_path, now - timedelta(days=30), 0)
    evicted = chart_collect.enforce_chart_retention(tmp_path)
    assert evicted == {"dwd": [stale.name]}
    assert recent.exists() and not stale.exists()
    # Met Office is untouched by the backstop, as before.
    assert mo_stale.exists()


def test_retention_with_budget_has_no_age_limit(tmp_path, monkeypatch):
    monkeypatch.setenv(CHARTS_KEEP_GB_ENV, "10")
    old = _cycle(dwd_charts, tmp_path, datetime.now(timezone.utc) - timedelta(days=200), 1)
    assert chart_collect.enforce_chart_retention(tmp_path) == {}
    assert old.exists()


# --- Met Office due-gate ----------------------------------------------------------


def _mo_cached(run_cycle: str, charts=metoffice_charts.CHART_IDS) -> RefreshReport:
    return RefreshReport(run_cycle=run_cycle, charts_unchanged=list(charts), from_cache=True)


def _state(checked_at: datetime, ok: bool = True) -> dict:
    return {"checked_at": checked_at.isoformat(), "ok": ok, "error": None}


@pytest.mark.parametrize("now_h, checked_h, ok, charts, expected", [
    # cycle 2026-12-17T00Z; times in hours after it
    (2.0, 1.9, True, "all", None),                      # 10-min floor
    (2.0, 1.0, False, "all", "previous check failed"),
    (5.0, 1.0, True, "all", "last check over 3 h ago"),
    (6.0, 5.0, True, "all", None),                      # nothing due
    (12.1, 11.0, True, "all", None),                    # before the 12Z lag
    (12.2, 11.5, True, "all", "next run due"),
    (3.0, 2.5, True, "ana", "charts missing from the cached cycle"),
    (7.0, 6.5, True, "ana", None),                      # past the missing window
])
def test_metoffice_check_due_reason(now_h, checked_h, ok, charts, expected):
    base = datetime(2026, 12, 17, 0, tzinfo=timezone.utc)
    cached = _mo_cached("2026-12-17T00Z", metoffice_charts.CHART_IDS if charts == "all" else ("ana",))
    state = _state(base + timedelta(hours=checked_h), ok)
    assert metoffice_charts.check_due_reason(cached, state, base + timedelta(hours=now_h)) == expected


def test_metoffice_check_due_reason_without_cache_or_state():
    assert metoffice_charts.check_due_reason(None, {}, NOW) == "nothing cached"
    assert metoffice_charts.check_due_reason(_mo_cached("2026-12-17T12Z"), {}, NOW) == "no previous check"


def test_metoffice_one_index_read_per_due_window(tmp_path, monkeypatch):
    """Ticks every 30 min across a day: the index is read only when due, not each tick."""
    calls: list[datetime] = []
    clock = {"now": datetime(2026, 12, 17, 0, 40, tzinfo=timezone.utc)}

    def fake_refresh(data_dir, *, timeout=30):
        calls.append(clock["now"])
        # The run in the index: the last 00Z/12Z whose analysis is out by now.
        t = clock["now"] - timedelta(minutes=30)
        run = t.replace(hour=0 if t.hour < 12 else 12, minute=0)
        for cid in metoffice_charts.CHART_IDS:
            _cycle(metoffice_charts, data_dir, run, 0, cid)
        return RefreshReport(run_cycle=_cycle_key(run), charts_refreshed=["ana"])

    monkeypatch.setattr(metoffice_charts, "refresh_charts", fake_refresh)
    for i in range(48):
        clock["now"] = datetime(2026, 12, 17, 0, 40, tzinfo=timezone.utc) + timedelta(minutes=30 * i)
        metoffice_charts.refresh_charts_if_due(tmp_path, now=clock["now"])

    # first check, then the 3 h safety net and the two run rolls: well under 48
    assert len(calls) <= 10
    # the 12Z run is asked for from 12:10 and caught by 12:40
    assert [c for c in calls if 12 <= c.hour < 13] == [
        datetime(2026, 12, 17, 12, 10, tzinfo=timezone.utc),
        datetime(2026, 12, 17, 12, 40, tzinfo=timezone.utc),
    ]
    assert metoffice_charts.list_cycles(tmp_path) == ["2026-12-17T00Z", "2026-12-17T12Z"]


def test_metoffice_failed_check_serves_cache_and_records_failure(tmp_path, monkeypatch):
    for cid in metoffice_charts.CHART_IDS:
        _cycle(metoffice_charts, tmp_path, datetime(2026, 12, 17, 0, tzinfo=timezone.utc), 0, cid)
    monkeypatch.setattr(
        metoffice_charts, "refresh_charts",
        lambda data_dir, *, timeout=30: RefreshReport(error="index HTTP 503"),
    )
    report = metoffice_charts.refresh_charts_if_due(tmp_path, now=NOW)
    assert report.run_cycle == "2026-12-17T00Z" and report.from_cache
    assert report.error == "index HTTP 503"
    state = read_check_state(metoffice_charts.cache_root(tmp_path))
    assert state["ok"] is False


# --- collector tick ----------------------------------------------------------------


def _fake_sources(monkeypatch, *, dwd=None, mo=None, mf=None, mf_enabled=True):
    calls: list[str] = []

    def make(slug, value):
        def f(data_dir, **_kw):
            calls.append(slug)
            if isinstance(value, Exception):
                raise value
            return value or RefreshReport(run_cycle="2026-12-17T12Z", from_cache=True)
        return f

    monkeypatch.setattr(dwd_charts, "refresh_charts_if_due", make("dwd", dwd))
    monkeypatch.setattr(metoffice_charts, "refresh_charts_if_due", make("metoffice", mo))
    monkeypatch.setattr(meteofrance_charts, "refresh_charts", make("meteofrance", mf))
    monkeypatch.setattr(meteofrance_charts, "enabled", lambda: mf_enabled)
    return calls


def test_collect_asks_every_source_and_isolates_failures(tmp_path, monkeypatch):
    calls = _fake_sources(
        monkeypatch,
        dwd=RuntimeError("boom"),
        mo=RefreshReport(error="index HTTP 503"),
        mf=RefreshReport(run_cycle="2026-12-17T18Z", charts_refreshed=["2026-12-17T18Z/france"]),
    )
    result = chart_collect.collect_once(tmp_path)
    assert calls == ["dwd", "metoffice", "meteofrance"]
    assert result.fetched == {"meteofrance": ["2026-12-17T18Z/france"]}
    assert result.errors == {"dwd": "boom", "metoffice": "index HTTP 503"}
    assert "meteofrance fetched" in result.summary()


def test_collect_skips_meteofrance_without_access_code(tmp_path, monkeypatch):
    calls = _fake_sources(monkeypatch, mf_enabled=False)
    result = chart_collect.collect_once(tmp_path)
    assert calls == ["dwd", "metoffice"]
    assert not result.changed


def test_collect_applies_the_budget_after_a_fetch(tmp_path, monkeypatch):
    monkeypatch.setenv(CHARTS_KEEP_GB_ENV, "0.000012")  # 12 kB
    _dwd_cycles(tmp_path, 20, 0.001)  # 1 kB each
    _fake_sources(monkeypatch, dwd=RefreshReport(run_cycle="2026-12-17T18Z", charts_refreshed=["ana"]))
    result = chart_collect.collect_once(tmp_path)
    assert len(result.evicted["dwd"]) == 8
    assert len(dwd_charts.list_cycles(tmp_path)) == 12


def test_collect_enabled_defaults(monkeypatch):
    monkeypatch.delenv(chart_collect.COLLECT_ENV, raising=False)
    monkeypatch.setenv("ENVIRONMENT", "development")
    assert chart_collect.collect_enabled() is False
    monkeypatch.setenv("ENVIRONMENT", "production")
    assert chart_collect.collect_enabled() is True
    monkeypatch.setenv(chart_collect.COLLECT_ENV, "0")
    assert chart_collect.collect_enabled() is False


# --- shared helpers -------------------------------------------------------------------


def test_check_state_round_trip(tmp_path):
    write_check_state(tmp_path, now=NOW, ok=True, error=None)
    assert read_check_state(tmp_path) == {"checked_at": NOW.isoformat(), "ok": True, "error": None}
    assert read_check_state(tmp_path / "missing") == {}


def test_refresh_lock_times_out_when_held_elsewhere(tmp_path):
    import fcntl

    root = tmp_path / "x"
    root.mkdir()
    with open(root / chart_cache.REFRESH_LOCK_FILE, "w") as other:
        fcntl.flock(other, fcntl.LOCK_EX)  # a second open file description: blocks like another process
        with chart_cache.refresh_lock(root, wait_seconds=0.6) as locked:
            assert locked is False
    with chart_cache.refresh_lock(root, wait_seconds=0.6) as locked:
        assert locked is True


# --- an old briefing keeps its pinned charts -----------------------------------------------


def test_old_briefing_still_shows_its_pinned_charts_under_the_budget(tmp_path, monkeypatch):
    """A pack pinned to a cycle weeks old: with the budget, newer refreshes no
    longer evict it, and its manifest lists the charts as available."""
    monkeypatch.setenv(CHARTS_KEEP_GB_ENV, "10")
    pinned = datetime(2026, 11, 20, 6, tzinfo=timezone.utc)
    _cycle(dwd_charts, tmp_path, pinned, 0.01)
    (dwd_charts.cycle_dir(tmp_path, _cycle_key(pinned)) / "meta.json").write_text(
        json.dumps({"ana": {"last_modified": "2026-11-20T07:40:00+00:00"}}))
    _dwd_cycles(tmp_path, 40, 0.01)  # ten days of newer cycles
    dwd_charts._cache.evict_after_refresh(tmp_path, keep=8)
    chart_collect.enforce_chart_retention(tmp_path)

    meta = BriefingPackMeta(
        flight_id="zzaa_zzbb-2026-11-20-abcd", fetch_timestamp=pinned + timedelta(hours=1),
        days_out=0, has_gramet=False, has_skewt=False, has_digest=False,
        assessment="GREEN", assessment_reason="ok",
        dwd_charts_run_cycle=_cycle_key(pinned), dwd_charts_default_id="ana",
        dwd_charts_in_coverage=True, dwd_charts_within_horizon=True,
    )
    manifest = build_pack_charts_manifest(
        meta, data_dir=tmp_path, meteofrance_options=[], meteofrance_default_id=None,
        metoffice_public=False,
    )
    [dwd] = manifest.sources
    assert {c.chart_id: c.available for c in dwd.charts}["ana"] is True


# --- land-pr follow-ups: empty-cache floor, size cache, thread-lock timeout ---------------


@pytest.mark.parametrize("module", [metoffice_charts, dwd_charts])
def test_empty_cache_still_waits_out_the_ten_minute_floor(tmp_path, monkeypatch, module):
    """Source down (or analysis never listed): the empty cache is checked once
    per ten minutes, not on every tick — and the caller gets an error report."""
    calls: list[int] = []

    def fake_refresh(data_dir, *, timeout=30):
        calls.append(1)
        return RefreshReport(error="HTTP 503")

    monkeypatch.setattr(module, "refresh_charts", fake_refresh)
    report = module.refresh_charts_if_due(tmp_path, now=NOW)
    assert calls == [1] and report.run_cycle is None
    report = module.refresh_charts_if_due(tmp_path, now=NOW + timedelta(minutes=5))
    assert calls == [1] and report.run_cycle is None and report.error == "HTTP 503"
    module.refresh_charts_if_due(tmp_path, now=NOW + timedelta(minutes=11))
    assert calls == [1, 1]


def test_budget_size_cache_sees_a_rewritten_cycle(tmp_path):
    """Sizes are cached per cycle dir mtime; an atomic write into the dir invalidates it."""
    cycles = _dwd_cycles(tmp_path, 12, 1)
    assert enforce_budget(tmp_path, [dwd_charts._cache], 20 * MB) == {}
    chart_cache.atomic_write_bytes(cycles[0] / "big.png", b"\0" * (10 * MB))
    evicted = enforce_budget(tmp_path, [dwd_charts._cache], 20 * MB)
    assert evicted == {"dwd": [cycles[0].name]}
    assert str(cycles[0]) not in chart_cache._size_cache


def test_refresh_lock_times_out_when_held_by_another_thread(tmp_path):
    import threading

    root = tmp_path / "x"
    held, release = threading.Event(), threading.Event()

    def holder():
        with chart_cache.refresh_lock(root, wait_seconds=1) as locked:
            assert locked
            held.set()
            release.wait(5)

    t = threading.Thread(target=holder)
    t.start()
    held.wait(5)
    try:
        with chart_cache.refresh_lock(root, wait_seconds=0.3) as locked:
            assert locked is False
    finally:
        release.set()
        t.join(5)
    with chart_cache.refresh_lock(root, wait_seconds=0.3) as locked:
        assert locked is True
