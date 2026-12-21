"""The ORD primary / backup fallback, for composites and single-site volumes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
import requests

from weatherbrief.observed import collect, ord_stores
from weatherbrief.observed.frames import SOURCE_OPERA_DBZH, FrameStore
from weatherbrief.observed.volumes import VolumeCollector, VolumeStore

NOW = datetime(2026, 8, 25, 14, 7, tzinfo=timezone.utc)
PRIMARY = ord_stores.OPERA_BASE_URL
BACKUP = ord_stores.OPERA_BACKUP_BASE_URL


class _Response:
    def __init__(self, status_code: int, content: bytes = b""):
        self.status_code = status_code
        self.content = content
        self.text = content.decode("latin-1")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class _Stores:
    """Each store answers every GET with one thing: bytes, a status or an error."""

    def __init__(self, primary, backup, head=404):
        self.answers = {PRIMARY: primary, BACKUP: backup}
        self.head_status = head
        self.gets: list[str] = []
        self.heads: list[str] = []

    def get(self, url, timeout=None):
        base = PRIMARY if url.startswith(PRIMARY + "/") else BACKUP
        assert url.startswith(base + "/")
        self.gets.append(base)
        answer = self.answers[base]
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer) if isinstance(answer, int) else _Response(200, answer)

    def head(self, url, timeout=None):
        self.heads.append(url)
        return _Response(self.head_status)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.delenv(ord_stores.OPERA_BASE_URL_ENV, raising=False)
    now = [1000.0]
    monkeypatch.setattr(ord_stores, "_clock", lambda: now[0])
    return now


@pytest.fixture
def store(tmp_path) -> FrameStore:
    return FrameStore(tmp_path / "observed")


def _collect(store, session, *, minutes=0, **kwargs):
    return collect.collect_opera(
        SOURCE_OPERA_DBZH, store, now=NOW, session=session,
        lookback=timedelta(minutes=minutes), **kwargs,
    )


def test_primary_is_enough_when_it_has_the_frame(store, dbzh_path):
    session = _Stores(dbzh_path.read_bytes(), RuntimeError("backup must not be asked"))
    assert _collect(store, session).fetched == 1
    assert session.gets == [PRIMARY] and session.heads == []


def test_a_stopped_primary_is_covered_by_the_backup(store, dbzh_path, caplog):
    """21 Dec 2026: the primary answered 404 for every new frame."""
    session = _Stores(404, dbzh_path.read_bytes())
    with caplog.at_level("WARNING"):
        result = _collect(store, session, minutes=10)
    assert (result.fetched, result.missing, result.failed) == (3, 0, 0)
    assert result.bytes_in == 3 * dbzh_path.stat().st_size
    assert all(f.meta["url"].startswith(BACKUP) for f in store.list_frames(SOURCE_OPERA_DBZH))
    # A 404 is not a fault: the primary is still asked for every frame.
    assert session.gets == [PRIMARY, BACKUP] * 3
    assert session.heads == [
        f"{PRIMARY}/2026/08/25/OPERA/COMP/OPERA@20260825T1335@0@DBZH.h5"
    ]
    assert "running on the backup" in caplog.text


def test_a_late_primary_is_not_reported_as_down(store, dbzh_path, caplog):
    session = _Stores(404, dbzh_path.read_bytes(), head=200)
    with caplog.at_level("WARNING"):
        assert _collect(store, session).fetched == 1
    assert caplog.records == []


def test_the_primary_check_is_throttled_and_reports_recovery(clock, caplog):
    session = _Stores(404, 404, head=404)
    with caplog.at_level("INFO"):
        ord_stores.note_backup_used(session, NOW)
        ord_stores.note_backup_used(session, NOW)
        assert len(session.heads) == 1
        clock[0] += ord_stores.CHECK_EVERY.total_seconds()
        session.head_status = 200
        ord_stores.note_backup_used(session, NOW)
    assert len(session.heads) == 2
    assert [r.levelname for r in caplog.records] == ["WARNING", "INFO"]


@pytest.mark.parametrize("fault", [requests.ReadTimeout("slow"), 503])
def test_a_failing_primary_is_set_aside_then_retried(store, dbzh_path, clock, fault):
    session = _Stores(fault, dbzh_path.read_bytes())
    result = _collect(store, session, minutes=10)
    assert (result.fetched, result.failed) == (3, 0)
    # One timeout for the whole tick, not one per frame.
    assert session.gets == [PRIMARY, BACKUP, BACKUP, BACKUP]
    assert ord_stores.bases() == (BACKUP,)
    clock[0] += ord_stores.COOLDOWN.total_seconds()
    assert ord_stores.bases() == (PRIMARY, BACKUP)


def test_an_unreadable_copy_falls_through(store, dbzh_path):
    session = _Stores(b"truncated", dbzh_path.read_bytes())
    result = _collect(store, session)
    assert (result.fetched, result.failed) == (1, 0)


def test_both_missing_counts_each_frame_once(store, caplog):
    with caplog.at_level("WARNING"):
        result = _collect(store, _Stores(404, 404), minutes=10)
    assert (result.missing, result.failed) == (3, 0)
    assert PRIMARY in caplog.text and BACKUP in caplog.text


def test_both_failing_counts_once_and_both_stay_in_use(store):
    result = _collect(store, _Stores(503, requests.ConnectionError("down")))
    assert (result.missing, result.failed) == (0, 1)
    assert len(result.errors) == 2
    # With nothing left to prefer, both are tried again rather than neither.
    assert ord_stores.bases() == (PRIMARY, BACKUP)


def test_an_override_pins_one_store(store, monkeypatch):
    monkeypatch.setenv(ord_stores.OPERA_BASE_URL_ENV, BACKUP + "/")
    session = _Stores(RuntimeError("pinned away"), 404)
    assert _collect(store, session).missing == 1
    assert session.gets == [BACKUP] and session.heads == []
    monkeypatch.setenv(ord_stores.OPERA_BASE_URL_ENV, "   ")
    assert ord_stores.configured_bases() == (PRIMARY, BACKUP)


# --- Single-site volumes ---------------------------------------------------

_DAY = "2026/08/25/NL/nldhl/PVOL/"
_LISTING = (
    f"<R><Prefix>{_DAY}</Prefix>"
    f"<Key>{_DAY}nldhl@20260825T1400@0.3@DBZH_TH.h5</Key></R>"
).encode()


@pytest.fixture
def volumes(tmp_path, monkeypatch):
    monkeypatch.delenv("WB_RADAR_VOLUMES_SKIP", raising=False)
    monkeypatch.setattr("weatherbrief.observed.volumes.refresh_sites", lambda *a, **k: None)

    def run(session, now=NOW):
        run.collector = getattr(run, "collector", None) or VolumeCollector(VolumeStore(tmp_path))
        run.collector.session = session
        return run.collector.run(now=now, demand={"nldhl": now + timedelta(minutes=10)})

    return run


@pytest.mark.parametrize("primary", [b"<R/>", requests.ReadTimeout("slow"), 503])
def test_volumes_use_the_backup_when_the_primary_has_nothing_recent(volumes, primary):
    session = _Stores(primary, _LISTING)
    result = volumes(session)
    assert (result.fetched, result.failed) == (1, 0)
    assert session.gets[-1] == BACKUP


def test_volumes_an_error_is_not_a_missing_radar(volumes):
    """Primary empty, backup erroring: retry next pass, not in 15 minutes."""
    assert volumes(_Stores(b"<R/>", 503)).failed == 1
    ord_stores.reset()
    assert volumes(_Stores(b"<R/>", _LISTING), NOW + timedelta(minutes=3)).fetched == 1
