"""3D run retention: the 48 h window, and the optional disk budget past it."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from weatherbrief.atmos3d import frame
from weatherbrief.atmos3d.build import (
    MANIFEST_NAME,
    purge_old_runs,
    retention_budget_bytes,
    run_dir,
)

NOW = datetime(2026, 12, 20, 6, tzinfo=timezone.utc)
MB = 1_000_000


def _run(out, days_ago: float, size_mb: float, model="ecmwf", complete=True):
    init = NOW - timedelta(days=days_ago)
    d = run_dir(init, out, model=model)
    d.mkdir(parents=True)
    (d / "f000.a3d").write_bytes(b"\0" * int(size_mb * MB))
    if complete:
        (d / MANIFEST_NAME).write_text("{}")
    return d


@pytest.fixture(autouse=True)
def _no_env_budget(monkeypatch):
    monkeypatch.delenv(frame.KEEP_GB_ENV, raising=False)


def test_without_budget_only_the_window_is_kept(tmp_path):
    keep = _run(tmp_path, 1, 1)
    gone = [_run(tmp_path, 3, 1), _run(tmp_path, 10, 1)]
    assert purge_old_runs(tmp_path, now=NOW) == 2
    assert keep.exists() and not any(d.exists() for d in gone)


def test_budget_keeps_older_runs_newest_first(tmp_path):
    # Share per model = budget / 2 models = 3.5 MB: the window's 1 MB, then
    # 3 days (1 MB) and 4 days (1 MB); 5 days would make 4 MB.
    recent = _run(tmp_path, 1, 1)
    d3, d4, d5, d6 = (_run(tmp_path, n, 1) for n in (3, 4, 5, 6))
    assert purge_old_runs(tmp_path, now=NOW, budget_bytes=7 * MB) == 2
    assert recent.exists() and d3.exists() and d4.exists()
    assert not d5.exists() and not d6.exists()


def test_budget_stops_at_the_first_run_that_does_not_fit(tmp_path):
    # A small older run past a big one does not leave a gap in the history.
    _run(tmp_path, 3, 3)
    small = _run(tmp_path, 4, 0.1)
    assert purge_old_runs(tmp_path, now=NOW, budget_bytes=4 * MB) == 2
    assert not small.exists()


def test_partial_runs_are_not_kept_past_the_window(tmp_path):
    partial = _run(tmp_path, 3, 0.1, complete=False)
    assert purge_old_runs(tmp_path, now=NOW, budget_bytes=100 * MB) == 1
    assert not partial.exists()


def test_budget_from_env(monkeypatch, tmp_path):
    old = _run(tmp_path, 5, 1)
    monkeypatch.setenv(frame.KEEP_GB_ENV, "0.01")       # 10 MB, 5 MB a model
    assert retention_budget_bytes() == 10 * MB
    assert purge_old_runs(tmp_path, now=NOW) == 0 and old.exists()
    monkeypatch.setenv(frame.KEEP_GB_ENV, "lots")
    assert retention_budget_bytes() is None
    assert purge_old_runs(tmp_path, now=NOW) == 1 and not old.exists()


def test_models_have_separate_shares(tmp_path):
    e = _run(tmp_path, 3, 2, model="ecmwf")
    i = _run(tmp_path, 3, 2, model="icon")
    for m in frame.MODELS:
        purge_old_runs(tmp_path, now=NOW, model=m, budget_bytes=5 * MB)
    assert e.exists() and i.exists()
