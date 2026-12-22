"""GRIB2 enrichment for cloud liquid water and ice mixing ratio.

Public API: enrich_forecasts() adds CLWMR/ICMR data and cloud diagnostics to
existing cross-section forecasts from GFS and ICON-EU GRIB2 data.
"""

from __future__ import annotations

import contextlib
import contextvars
import gc
import heapq
import logging
import multiprocessing
import os
import random
import signal
import threading
import time as _time_mod
from collections import deque
from concurrent.futures import (
    FIRST_COMPLETED,
    CancelledError,
    Future,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
)
from concurrent.futures import wait as _futures_wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from enum import IntEnum
from typing import Any
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Collection

import requests
from requests.adapters import HTTPAdapter

from weatherbrief.process_rss import current_rss_mb as _read_rss_mb

from weatherbrief.fetch.grib.cache import (
    cache_dir_for_run,
    cache_key,  # route-independent: keyed by (fhour, variable) only
    is_cached,
    pin_run_dir,
    purge_old_runs,
    put_cached,
)
from weatherbrief.fetch.variables import model_short_label
from weatherbrief.fetch.grib.gfs_idx import plan_byte_ranges, plan_cloud_diag_byte_ranges
from weatherbrief.fetch.grib.grib_fetch import (
    fetch_byte_ranges,
    fetch_cloud_diag_ranges,
    fetch_idx,
    find_latest_run,
)
from weatherbrief.models import (
    HourlyForecast,
    ModelSource,
    NWPCloudDiagnostics,
    PressureLevelData,
    RouteCrossSection,
    RoutePoint,
    WaypointForecast,
)
from weatherbrief.models.analysis import CONDENSATE_LEVEL_FIELDS

logger = logging.getLogger(__name__)

# Peak concurrent connections on the shared GRIB session: the GRIB-primary GFS
# reader downloads _GFS_DOWNLOAD_WORKERS (4) hours side by side, each in
# batches of MAX_DOWNLOAD_WORKERS (8) range requests (#913), alongside the
# cloud-diagnostics branch (8) and .idx fetches. Sized above that sum so
# urllib3 does not churn connections ("Connection pool is full"), which the
# old 20 did once #913 landed.
_POOL_MAXSIZE = 48

_M_TO_FT = 3.28084


# ---------------------------------------------------------------------------
# Sub-stage timing + memory instrumentation for refresh-pipeline profiling.
#
# State lives on a per-call _GribTimer instance, propagated to inner functions
# (and into Phase-1 ThreadPoolExecutor workers) via a ContextVar. This makes
# the instrumentation correct under concurrent refreshes — the API runs
# refresh pipelines in a ``ThreadPoolExecutor(max_workers=2)``, so two
# enrich_forecasts() can be in flight at once without their counters mixing.
#
# Worker threads spawned by Phase-1 ThreadPoolExecutor must run inside the
# parent's contextvars copy — see _submit_with_context() below.
# ---------------------------------------------------------------------------


class _GribTimer:
    """Per-enrich_forecasts call: timing, gc, and RSS accumulators."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.timings: dict[str, float] = {}
        self.timing_counts: dict[str, int] = {}
        self.gc_seconds: float = 0.0
        self.gc_count: int = 0
        # label -> (seconds, calls, objects collected, RSS freed MB)
        self.gc_by_label: dict[str, tuple[float, int, int, float]] = {}
        # Resolved once per call, so every site and the summary line agree.
        self.gc_generation: int = _grib_gc_generation()
        self.rss_baseline: float | None = _read_rss_mb()
        self.rss_max: dict[str, float] = {}
        self.rss_count: dict[str, int] = {}

    def _record_time(self, label: str, secs: float) -> None:
        with self._lock:
            self.timings[label] = self.timings.get(label, 0.0) + secs
            self.timing_counts[label] = self.timing_counts.get(label, 0) + 1

    @contextmanager
    def time(self, label: str):
        t0 = _time_mod.perf_counter()
        try:
            yield
        finally:
            self._record_time(label, _time_mod.perf_counter() - t0)

    def gc(self, label: str, generation: int) -> None:
        """gc.collect(*generation*) with cumulative timing and yield accounting.

        Per *label* it keeps the time, the objects the collector found
        unreachable (``gc.collect``'s return) and the RSS it gave back, so the
        summary shows which call sites still earn their pause (#704).
        """
        rss0 = _read_rss_mb()
        t0 = _time_mod.perf_counter()
        collected = gc.collect(generation)
        elapsed = _time_mod.perf_counter() - t0
        rss1 = _read_rss_mb()
        freed = (rss0 - rss1) if rss0 is not None and rss1 is not None else 0.0
        with self._lock:
            self.gc_seconds += elapsed
            self.gc_count += 1
            secs, n, objs, mb = self.gc_by_label.get(label, (0.0, 0, 0, 0.0))
            self.gc_by_label[label] = (secs + elapsed, n + 1, objs + collected, mb + freed)

    def rss_mark(self, label: str) -> None:
        """Record current RSS under *label*. Keeps max-per-label across calls."""
        rss = _read_rss_mb()
        if rss is None:
            return
        with self._lock:
            prior = self.rss_max.get(label)
            self.rss_max[label] = rss if prior is None else max(prior, rss)
            self.rss_count[label] = self.rss_count.get(label, 0) + 1

    def log_summary(self) -> None:
        # Snapshot under lock, format outside — avoids holding the lock through
        # logger formatting and matches the locking discipline used for writes.
        with self._lock:
            timings = dict(self.timings)
            counts = dict(self.timing_counts)
            gc_secs = self.gc_seconds
            gc_n = self.gc_count
            gc_by_label = dict(self.gc_by_label)
            rss_max = dict(self.rss_max)
            rss_count = dict(self.rss_count)
            baseline = self.rss_baseline

        if timings:
            items = sorted(timings.items(), key=lambda kv: -kv[1])
            parts = [f"{label}={secs:.2f}s/{counts.get(label, 0)}" for label, secs in items]
            parts.append(f"gc={gc_secs:.2f}s/{gc_n}")
            logger.info("GRIB timing: %s", " ".join(parts))

        if gc_by_label:
            items = sorted(gc_by_label.items(), key=lambda kv: -kv[1][0])
            parts = [
                f"{label}={secs:.2f}s/{n} objs={objs} freed={mb:+.0f}MB"
                for label, (secs, n, objs, mb) in items
            ]
            logger.info("GRIB gc (gen %d): %s", self.gc_generation, " ".join(parts))

        if rss_max:
            items = sorted(rss_max.items(), key=lambda kv: -kv[1])
            parts = []
            if baseline is not None:
                parts.append(f"baseline={int(baseline)}MB")
            for label, rss in items:
                n = rss_count.get(label, 0)
                if baseline is not None:
                    parts.append(f"{label}={int(rss)}MB(+{int(rss - baseline)}/{n})")
                else:
                    parts.append(f"{label}={int(rss)}MB/{n}")
            logger.info("GRIB RSS: %s", " ".join(parts))


_GRIB_TIMER: contextvars.ContextVar[_GribTimer | None] = contextvars.ContextVar(
    "_grib_timer", default=None,
)


def _timer() -> _GribTimer | None:
    return _GRIB_TIMER.get()


@contextmanager
def _grib_time(label: str):
    """Time a block under the active per-call timer; no-op if none is active."""
    t = _timer()
    if t is None:
        yield
        return
    with t.time(label):
        yield


_GC_GENERATION_WARNED: set[str] = set()


def _grib_gc_generation() -> int:
    """Oldest generation the GRIB stage's explicit collections walk (#704).

    The explicit ``gc.collect()`` calls date from in-process decode, when each
    forecast hour left hundreds of MB of cfgrib/xarray garbage in this
    interpreter (OOM fixes 7500d304, 5fa01664). Decode now runs in the
    process pool, so a *full* collection here mostly re-walks the long-lived
    heap (euro_aip, pydantic packs, ~2.6 GB in prod) for a median 7.7 s per
    briefing, holding the GIL against every other request. What the GRIB
    stage itself leaves behind between sites is young, so with the pool on
    the sites collect generations 0-1 only, which skips that heap.

    With the pool off (``GRIB_DECODE_WORKERS=0``) decode is back in-process
    and the full collection is kept, as before. ``WB_GRIB_GC_GENERATION``
    (0, 1 or 2) overrides both, e.g. ``2`` restores the old behaviour without
    a deploy if RSS climbs. An active :class:`_GribTimer` resolves this once,
    so a change takes effect from the next briefing.
    """
    raw = os.environ.get("WB_GRIB_GC_GENERATION", "").strip()
    if raw:
        try:
            v = int(raw)
            if 0 <= v <= 2:
                return v
        except ValueError:
            pass
        if raw not in _GC_GENERATION_WARNED:
            _GC_GENERATION_WARNED.add(raw)
            logger.warning("Invalid WB_GRIB_GC_GENERATION=%r, using the default", raw)
    return 1 if decode_pool_enabled() else 2


def _grib_gc(label: str) -> None:
    """Explicit collection at a GRIB call site, at :func:`_grib_gc_generation`.

    With an active timer the time, objects collected and RSS freed are
    accounted under *label* (``GRIB gc`` log line); without one it is a plain
    ``gc.collect``.
    """
    t = _timer()
    if t is None:
        gc.collect(_grib_gc_generation())
        return
    t.gc(label, t.gc_generation)


def _grib_rss_mark(label: str) -> None:
    t = _timer()
    if t is not None:
        t.rss_mark(label)


def _submit_with_context(pool: ThreadPoolExecutor, fn, /, *args, **kwargs):
    """Submit *fn* to *pool* with the caller's ContextVars copied in.

    ``ThreadPoolExecutor.submit`` does **not** propagate contextvars in any
    current Python (verified on 3.13.11: a plain ``pool.submit`` worker sees
    ContextVar defaults, not the caller's bound values; nested submits lose
    them at every level). Without this wrapper, worker threads see
    ``_GRIB_TIMER`` as the default ``None`` and ``_grib_time``/``_grib_gc``
    /``_grib_rss_mark`` calls become silent no-ops — losing the per-fhour
    sub-stage timings the instrumentation exists to capture.

    Apply at *every* ``submit`` site that needs the timer, including nested
    pools (e.g. the inner GFS pool inside an outer Phase-1 worker).
    """
    ctx = contextvars.copy_context()
    return pool.submit(ctx.run, fn, *args, **kwargs)


# ---------------------------------------------------------------------------
# Process-pool dispatcher for GRIB decode (Phase B-3).
#
# GRIB decode (cfgrib + xarray + numpy interp) is GIL-bound — when two
# enrich_forecasts() calls run concurrently in uvicorn, the decode loops in
# their respective threads serialise on the GIL and per-step times balloon
# 3–6× even with multiple cores idle. Dispatching decode to a dedicated
# ProcessPoolExecutor gives each decode its own interpreter, removing the
# contention.
#
# Workers default to 2 (matches today's typical concurrent job count: the
# standalone forecast cycle plus one user refresh). Override via
# ``GRIB_DECODE_WORKERS`` env var. Set to ``0`` to disable the pool entirely
# and decode in-process — useful for tests, profiling, or as a kill switch.
#
# Per-dispatch timeout: ``GRIB_DECODE_TIMEOUT_S`` (default 300 s). A hung
# worker (cfgrib/ECCODES deadlock on a corrupt GRIB) would otherwise block
# its uvicorn thread indefinitely; the timeout converts this to a
# TimeoutError and resets the pool.
# ---------------------------------------------------------------------------

_DECODE_POOL: ProcessPoolExecutor | None = None
_DECODE_POOL_LOCK = threading.Lock()
_DECODE_TIMEOUT_DEFAULT_S = 300.0

# Hang-diag (2026-05-14): trackers used by the timeout-recovery path to
# distinguish among hypothesis classes for the 300 s stuck-decode incidents:
#   - max_tasks_per_child recycle race (CPython internals)
#   - cfgrib mmap deadlock on a file being written/replaced by ECPDS
#   - .idx sidecar race between concurrent decodes
#   - filesystem IO contention from ECPDS dissemination bursts
# Reset whenever the pool is created/torn down. Guarded by the diag lock so
# `_dispatch_decode_parallel` can update from multiple Phase-1 orchestrator
# threads without racing.
_DECODE_POOL_INIT_TIME: float | None = None
_DECODE_TASKS_DISPATCHED: int = 0
_DECODE_DIAG_LOCK = threading.Lock()

# PID → Process refs we've observed in the current pool. ProcessPoolExecutor's
# manager removes entries from ``_processes`` once it has joined a dead worker,
# losing the only handle that still carries the worker's exit status. Keeping
# our own reference lets ``_diag_snapshot_workers`` read ``Process.exitcode``
# (negative = killed by signal -N) for workers that have vanished from the
# pool — the missing signal in the workers=[] hang pattern observed in prod.
_DECODE_WORKER_REGISTRY: dict[int, multiprocessing.Process] = {}

# Every worker Process ever observed in this interpreter — unlike
# _DECODE_WORKER_REGISTRY it is NEVER cleared on pool rebuild. This is what
# lets a force teardown (#448 PR B) reach workers orphaned by an earlier pool
# replacement. Timeout recovery now forces (#451), so a wedged worker no longer
# becomes an orphan in the first place — but a teardown that raced a rebuild,
# or any future non-forcing caller, still leaves handles only this registry
# knows about. Bounded by workers-per-pool × pool rebuilds in one process
# lifetime (a handful per day in the web app; 1–2 pools in a cycle child).
_ALL_DECODE_WORKERS: dict[int, multiprocessing.Process] = {}


def _diag_reset_pool_counters() -> None:
    global _DECODE_POOL_INIT_TIME, _DECODE_TASKS_DISPATCHED
    with _DECODE_DIAG_LOCK:
        _DECODE_POOL_INIT_TIME = _time_mod.time()
        _DECODE_TASKS_DISPATCHED = 0
        _DECODE_WORKER_REGISTRY.clear()


def _diag_register_workers(pool: ProcessPoolExecutor | None) -> None:
    """Snapshot ``pool._processes`` into ``_DECODE_WORKER_REGISTRY``.

    Called opportunistically from each dispatch — cheap dict copy + setdefault.
    The first-seen ``Process`` object for a given PID wins, so if the pool
    recycles via ``max_tasks_per_child`` we still hold the original handle and
    can read its final ``exitcode``.
    """
    if pool is None:
        return
    try:
        procs = dict(getattr(pool, "_processes", {}))
    except Exception:
        return
    with _DECODE_DIAG_LOCK:
        for pid, proc in procs.items():
            _DECODE_WORKER_REGISTRY.setdefault(pid, proc)
            _ALL_DECODE_WORKERS.setdefault(pid, proc)


def _diag_record_dispatch(n: int = 1) -> int:
    global _DECODE_TASKS_DISPATCHED
    with _DECODE_DIAG_LOCK:
        _DECODE_TASKS_DISPATCHED += n
        return _DECODE_TASKS_DISPATCHED


def _diag_pool_summary(pool: ProcessPoolExecutor | None) -> str:
    """One-line summary of pool state for hang-diag log lines."""
    with _DECODE_DIAG_LOCK:
        init_t = _DECODE_POOL_INIT_TIME
        tasks = _DECODE_TASKS_DISPATCHED
    age = (_time_mod.time() - init_t) if init_t is not None else -1.0
    worker_pids: list[int] = []
    try:
        # ``ProcessPoolExecutor._processes`` is a private dict[pid, Process].
        # Stable across the CPython versions we run; the only practical way
        # to get worker PIDs from a stdlib pool.
        if pool is not None and hasattr(pool, "_processes"):
            worker_pids = sorted(pool._processes.keys())
    except Exception:
        pass
    return f"pool_age={age:.0f}s tasks_dispatched={tasks} workers={worker_pids}"


def _diag_snapshot_workers(
    pool: ProcessPoolExecutor | None,
    *,
    hang_context: str,
) -> None:
    """Dump diagnostic info about (presumed-hung) worker processes.

    Called from timeout-recovery paths **before** ``shutdown_decode_pool(wait=False)``.
    Best-effort — each step is wrapped so a broken /proc or missing capability
    can't turn a degraded request into a 500. Order is:

    1. Per-worker ``/proc/<pid>/{wchan,status,syscall,stack,fd}`` snapshot.
       ``wchan`` tells us the kernel function the worker is sleeping in
       (e.g. ``wait_on_page_bit_killable`` → mmap stall; ``futex_wait_queue`` →
       Python-level lock; empty → running).
    2. ``SIGUSR1`` to each worker — paired with the faulthandler registered
       in ``_worker_init``, this dumps the worker's Python stack to stderr
       (which goes to the container log). Useless if the worker is in ``D``
       state, but ``wchan`` already covers that case.
    3. ECMWF directory snapshot: file count + count of files mtime'd in the
       last 60 s. Confirms or refutes the "ECPDS write burst during hang"
       correlation that motivated this investigation.
    4. Brief sleep to let the SIGUSR1 dumps land in container logs before
       ``shutdown(wait=False)`` closes worker stdout.
    """
    try:
        if pool is None or not hasattr(pool, "_processes"):
            logger.error("GRIB hang diag [%s]: no pool to inspect", hang_context)
            return
        worker_pids = sorted(pool._processes.keys())
    except Exception as e:
        logger.error("GRIB hang diag: cannot enumerate workers: %s", e)
        return

    logger.error(
        "GRIB hang diag [%s]: %s",
        hang_context, _diag_pool_summary(pool),
    )

    for pid in worker_pids:
        # /proc text files — wchan/status/syscall are world-readable; stack
        # often needs CAP_SYS_PTRACE (docker default denies). Try anyway and
        # log the failure so we know whether to add the capability.
        for fname in ("wchan", "status", "syscall", "stack"):
            try:
                content = Path(f"/proc/{pid}/{fname}").read_text(errors="replace").strip()
                # Status is multi-line; first 4 lines (Name/Umask/State/Tgid)
                # are enough to spot D-state. wchan/syscall/stack: cap at 800
                # chars so a deep stack doesn't dominate the log.
                if fname == "status":
                    content = "\n".join(content.splitlines()[:4])
                logger.error(
                    "GRIB hang diag [pid=%d] %s: %s",
                    pid, fname, content[:800],
                )
            except OSError as e:
                logger.error(
                    "GRIB hang diag [pid=%d] %s: read failed (%s)",
                    pid, fname, e,
                )

        # Open fds — the GRIB file the worker is blocked on should appear here.
        try:
            fd_dir = Path(f"/proc/{pid}/fd")
            entries: list[str] = []
            for fd in sorted(fd_dir.iterdir(), key=lambda p: int(p.name) if p.name.isdigit() else 9999):
                try:
                    entries.append(f"{fd.name}->{os.readlink(fd)}")
                except OSError:
                    pass
            logger.error(
                "GRIB hang diag [pid=%d] fds: %s",
                pid, "; ".join(entries[:30]),
            )
        except OSError as e:
            logger.error(
                "GRIB hang diag [pid=%d] fds: list failed (%s)",
                pid, e,
            )

        # SIGUSR1 → faulthandler dumps Python stack of all threads to stderr.
        # Delivered when worker returns to userspace; if it's in D state this
        # is a no-op until/unless the kernel wait completes.
        try:
            os.kill(pid, signal.SIGUSR1)
            logger.error(
                "GRIB hang diag [pid=%d] sent SIGUSR1 (Python stack dump should follow)",
                pid,
            )
        except OSError as e:
            logger.error(
                "GRIB hang diag [pid=%d] SIGUSR1 failed (%s)",
                pid, e,
            )

    # Per-worker memory snapshot (G): catches a worker that's bloated against
    # the cgroup limit and likely thrashing page cache.
    for pid in worker_pids:
        try:
            statm = Path(f"/proc/{pid}/statm").read_text().strip().split()
            # statm columns are in pages — convert via PAGESIZE. Cols: size,
            # resident, shared, text, lib(=0), data, dt(=0).
            pagesize = os.sysconf("SC_PAGE_SIZE")
            rss_mb = int(statm[1]) * pagesize / (1024 * 1024)
            size_mb = int(statm[0]) * pagesize / (1024 * 1024)
            logger.error(
                "GRIB hang diag [pid=%d] memory: rss=%.0fMB size=%.0fMB",
                pid, rss_mb, size_mb,
            )
        except (OSError, ValueError, IndexError) as e:
            logger.error("GRIB hang diag [pid=%d] memory: read failed (%s)", pid, e)

    # Filesystem snapshot (F): walk all GRIB-relevant dirs. ECMWF is ECPDS-
    # delivered (third-party writer); GFS/ICON live under DATA_DIR/.cache/grib
    # (our own writes, atomic via put_cached). Both today's ICON cloud-diag
    # hang and the ECMWF stuck events need coverage here.
    _diag_snapshot_dirs()

    # Process/cgroup memory + meminfo snapshot (G): catches container-wide
    # memory pressure that would force mmap reads to page-evict and stall.
    _diag_snapshot_memory()

    # Pool internals snapshot (H): catches a broken ProcessPoolExecutor where
    # the parent's queue-management thread has died or the IPC queues have
    # backed up — explains a hung first-job-on-fresh-pool (rules out cfgrib
    # at the file level).
    _diag_snapshot_pool_internals(pool)

    # Vanished workers (I): PIDs we've observed in this pool but the manager
    # has since dropped from ``_processes``. ``Process.exitcode`` encodes how
    # the worker died — negative values are signals (-11=SIGSEGV, -9=SIGKILL,
    # -6=SIGABRT). This is the missing piece in the workers=[] hang pattern.
    _diag_snapshot_vanished_workers(pool, worker_pids)

    # Let the SIGUSR1 stack dumps land in container logs before the pool
    # shutdown closes worker stdout. 1 s is plenty for faulthandler write.
    try:
        _time_mod.sleep(1.0)
    except Exception:
        pass


def _diag_snapshot_dirs() -> None:
    """Walk both ECMWF dir and DATA_DIR/.cache/grib; log file count + recent.

    Recent = mtime within last 60 s — catches an active ECPDS push or a
    cache write in progress at hang time. Capped at 10 sampled names per
    dir so a chatty cache doesn't dominate the log.
    """
    dirs: list[tuple[str, Path]] = []
    try:
        dirs.append(("ecmwf", Path(os.environ.get("ECMWF_GRIB_DIR", "/data/ecmwf"))))
    except Exception:
        pass
    try:
        from weatherbrief.paths import data_dir

        cache_root = data_dir() / ".cache" / "grib"
        if cache_root.exists():
            # Each model has its own subdir tree — walk them all.
            for model_dir in cache_root.iterdir():
                if model_dir.is_dir():
                    dirs.append((f"cache/{model_dir.name}", model_dir))
    except Exception:
        pass

    now = _time_mod.time()
    for label, d in dirs:
        try:
            total = 0
            recent: list[tuple[float, str]] = []
            # rglob, not iterdir — cache dirs have a {model}/{init}z/ layout.
            for p in d.rglob("*"):
                if not p.is_file():
                    continue
                try:
                    mt = p.stat().st_mtime
                except OSError:
                    continue
                total += 1
                age = now - mt
                if age < 60.0:
                    recent.append((age, p.name))
            recent.sort()
            sample = ", ".join(f"{n}(@{a:.1f}s)" for a, n in recent[:10])
            logger.error(
                "GRIB hang diag fs[%s]: %s has %d files; %d mtime'd <60s ago; recent: %s",
                label, d, total, len(recent), sample,
            )
        except Exception as e:
            logger.error("GRIB hang diag fs[%s]: snapshot failed: %s", label, e)


def _diag_snapshot_memory() -> None:
    """Container-wide memory snapshot at hang time.

    Reads /proc/meminfo (host kernel view), /proc/self/status (parent VmRSS
    family), and cgroup v2 memory files (memory.current / max / swap.current).
    All best-effort — cgroup paths differ between v1 and v2 and may be absent.
    """
    # /proc/meminfo — key fields only.
    try:
        meminfo = Path("/proc/meminfo").read_text()
        wanted = {"MemTotal", "MemFree", "MemAvailable", "Cached", "Buffers", "Slab", "SwapFree"}
        kv: dict[str, str] = {}
        for line in meminfo.splitlines():
            key, _, rest = line.partition(":")
            if key in wanted:
                kv[key] = rest.strip()
        logger.error(
            "GRIB hang diag meminfo: %s",
            " ".join(f"{k}={v}" for k, v in kv.items()),
        )
    except OSError as e:
        logger.error("GRIB hang diag meminfo: read failed (%s)", e)

    # Parent process VmRSS / VmSize / VmPeak / VmSwap.
    try:
        status = Path("/proc/self/status").read_text()
        wanted_vm = {"VmPeak", "VmSize", "VmRSS", "VmHWM", "VmSwap", "Threads"}
        kv = {}
        for line in status.splitlines():
            key, _, rest = line.partition(":")
            if key in wanted_vm:
                kv[key] = rest.strip()
        logger.error(
            "GRIB hang diag parent: %s",
            " ".join(f"{k}={v}" for k, v in kv.items()),
        )
    except OSError as e:
        logger.error("GRIB hang diag parent status: read failed (%s)", e)

    # cgroup memory — v2 unified path is the prod target. v1 fallback for
    # completeness but unlikely to fire on the current droplet.
    for cg_label, cg_path in (
        ("v2.current", "/sys/fs/cgroup/memory.current"),
        ("v2.max", "/sys/fs/cgroup/memory.max"),
        ("v2.swap.current", "/sys/fs/cgroup/memory.swap.current"),
        ("v2.peak", "/sys/fs/cgroup/memory.peak"),
        ("v1.usage", "/sys/fs/cgroup/memory/memory.usage_in_bytes"),
        ("v1.limit", "/sys/fs/cgroup/memory/memory.limit_in_bytes"),
    ):
        try:
            val = Path(cg_path).read_text().strip()
            logger.error("GRIB hang diag cgroup[%s]: %s = %s", cg_label, cg_path, val)
        except OSError:
            # Silent: most paths won't exist on a given kernel/cgroup version.
            pass


def _diag_snapshot_vanished_workers(
    pool: ProcessPoolExecutor | None,
    current_pids: list[int],
) -> None:
    """Log exit status of workers that vanished from the pool.

    Reads ``Process.exitcode`` for every PID in ``_DECODE_WORKER_REGISTRY``
    that isn't currently listed in ``pool._processes``. Exit codes:

    * ``None`` — never started or not yet reaped (unexpected here; the manager
      thread joins dead workers before dropping them).
    * ``0`` — clean exit (e.g. retired by ``max_tasks_per_child``).
    * ``N > 0`` — ``sys.exit(N)`` from the worker.
    * ``N < 0`` — killed by signal ``-N``. SIGSEGV/SIGABRT in a worker
      indicates a native crash in cfgrib/ECCODES; SIGKILL indicates an
      external kill (cgroup OOM, ``docker kill``).
    """
    current = set(current_pids)
    with _DECODE_DIAG_LOCK:
        # Take snapshot under the lock; release before doing per-pid I/O so we
        # don't block dispatch threads waiting on /proc reads.
        registry_snapshot = list(_DECODE_WORKER_REGISTRY.items())

    if not registry_snapshot:
        logger.error(
            "GRIB hang diag vanished-workers: registry empty "
            "(no dispatch has registered workers yet)",
        )
        return

    vanished = [(pid, proc) for pid, proc in registry_snapshot if pid not in current]
    if not vanished:
        logger.error(
            "GRIB hang diag vanished-workers: none (all %d tracked PIDs still in pool)",
            len(registry_snapshot),
        )
        return

    for pid, proc in vanished:
        try:
            ec = proc.exitcode
        except Exception as e:
            logger.error(
                "GRIB hang diag vanished-worker pid=%d: exitcode read failed (%s)",
                pid, e,
            )
            continue
        signame = ""
        if isinstance(ec, int) and ec < 0:
            try:
                signame = f" signal={signal.Signals(-ec).name}"
            except (ValueError, AttributeError):
                signame = f" signal=#{-ec}"
        try:
            alive = proc.is_alive()
        except Exception:
            alive = "?"
        proc_exists = Path(f"/proc/{pid}").exists()
        logger.error(
            "GRIB hang diag vanished-worker pid=%d exitcode=%s%s "
            "is_alive=%s /proc/%d exists=%s",
            pid, ec, signame, alive, pid, proc_exists,
        )


def _diag_snapshot_pool_internals(pool: ProcessPoolExecutor | None) -> None:
    """Peek at private ProcessPoolExecutor state.

    These attributes are technically internal but have been stable across the
    CPython versions we run. If any disappears in a future Python release,
    the try/except keeps the diagnostic best-effort.

    What we want to see:
      - ``_pending_work_items`` size: jobs submitted but never started/finished.
      - executor manager thread ``is_alive()``: parent's queue-management
        thread (lives in concurrent.futures.process). Dead → the pool can
        accept submit() but never make progress. Attribute name changed
        from ``_queue_management_thread`` (≤3.10) to ``_executor_manager_thread``
        (3.11+); we try both so the diag works across versions.
      - ``_call_queue.qsize()`` / ``_result_queue.qsize()``: pipe depth from
        parent → workers and workers → parent. Backed up → IPC stall.
    """
    if pool is None:
        return
    try:
        pending = pool._pending_work_items  # type: ignore[attr-defined]
        logger.error(
            "GRIB hang diag pool: pending_work_items=%d", len(pending),
        )
    except Exception as e:
        logger.error("GRIB hang diag pool: pending_work_items read failed (%s)", e)

    thr = None
    thr_attr = None
    for attr in ("_executor_manager_thread", "_queue_management_thread"):
        try:
            thr = getattr(pool, attr)
        except AttributeError:
            continue
        thr_attr = attr
        break
    if thr_attr is None:
        logger.error(
            "GRIB hang diag pool: manager thread attr not found (tried "
            "_executor_manager_thread, _queue_management_thread)",
        )
    else:
        try:
            alive = thr.is_alive() if thr is not None else None
            logger.error(
                "GRIB hang diag pool: %s alive=%s name=%s",
                thr_attr, alive, getattr(thr, "name", "?"),
            )
        except Exception as e:
            logger.error("GRIB hang diag pool: %s read failed (%s)", thr_attr, e)

    for q_name in ("_call_queue", "_result_queue"):
        try:
            q = getattr(pool, q_name)
            qsize = q.qsize() if q is not None else -1
            logger.error("GRIB hang diag pool: %s qsize=%d", q_name, qsize)
        except (NotImplementedError, AttributeError) as e:
            # qsize() is unimplemented on macOS for multiprocessing.Queue —
            # not an issue on the Linux container but harmless to skip.
            logger.error("GRIB hang diag pool: %s qsize unavailable (%s)", q_name, e)
        except Exception as e:
            logger.error("GRIB hang diag pool: %s qsize read failed (%s)", q_name, e)


def _decode_pool_workers_default() -> int:
    """Default worker count when ``GRIB_DECODE_WORKERS`` is unset.

    Default of 2: gives a meaningful speed-up over the sequential-dispatch
    bug (issue #133) while keeping peak RSS bounded. Each ICON decode
    worker holds ~125 MB during decode, so 2 workers ≈ +125 MB extra peak
    vs. the prior single-worker behaviour. Raise via ``GRIB_DECODE_WORKERS``
    on hosts with spare RAM (the prod droplet has 4 vCPU but only 4 GiB
    cgroup, and concurrent refreshes already compete for it).
    """
    return 2


def _decode_pool_workers() -> int:
    raw = os.environ.get("GRIB_DECODE_WORKERS", "").strip()
    if not raw:
        return _decode_pool_workers_default()
    try:
        return max(0, int(raw))
    except ValueError:
        default = _decode_pool_workers_default()
        logger.warning(
            "Invalid GRIB_DECODE_WORKERS=%r, defaulting to %d", raw, default,
        )
        return default


def _decode_workers_ecmwf() -> int | None:
    """Optional per-task concurrency window for the ECMWF standalone decode (#459).

    Returns an int ``max_inflight`` window for ``_dispatch_decode_parallel``
    when ``GRIB_DECODE_WORKERS_ECMWF`` is set, else ``None`` (submit all; the
    pool bounds concurrency).

    Because there is a **single** decode pool sized by ``GRIB_DECODE_WORKERS``,
    this can only throttle the ECMWF loop *down* from the pool size — the pool
    is the hard ceiling. To give ECMWF *more* workers, raise
    ``GRIB_DECODE_WORKERS`` itself.

    Rationale: concurrent ECMWF decode holds full GRIB grids in RAM, heavier
    per-worker than the sounding batches the pool was tuned for. On a
    memory-constrained fallback host (the prod droplet), set
    ``GRIB_DECODE_WORKERS_ECMWF=1`` to keep the ECMWF leg serial while leaving
    the shared pool wide for everything else.
    """
    raw = os.environ.get("GRIB_DECODE_WORKERS_ECMWF", "").strip()
    if not raw:
        return None
    try:
        v = int(raw)
    except ValueError:
        logger.warning(
            "Invalid GRIB_DECODE_WORKERS_ECMWF=%r, ignoring (using full pool)", raw,
        )
        return None
    return v if v > 0 else None


def decode_pool_enabled() -> bool:
    """Public: is the decode process pool available (workers > 0)?

    Call sites that can batch work for the pool (e.g. the standalone cycle's
    pooled sounding analysis, #448 PR B) use this to choose between dispatch
    and the inline fallback without touching private config helpers.
    """
    return _decode_pool_workers() > 0


def _decode_pool_max_tasks_per_child() -> int | None:
    """Worker recycle threshold; ``None`` disables recycling (default).

    Disabled by default after a 2026-05-17 prod incident: with 2 workers and
    ``max_tasks_per_child=50``, both workers retire near-simultaneously around
    task ~100 and ``ProcessPoolExecutor`` fails to spawn replacements while
    pending work sits in ``_call_queue`` (CPython recycle race). Hang diag
    confirmed vanished workers exited with ``exitcode=0`` — clean retire, not
    a native crash. Set ``GRIB_DECODE_MAX_TASKS_PER_CHILD=<N>`` to re-enable
    if cfgrib/ECCODES native-memory growth becomes a problem again.
    """
    raw = os.environ.get("GRIB_DECODE_MAX_TASKS_PER_CHILD", "0").strip()
    try:
        v = int(raw)
        return v if v > 0 else None
    except ValueError:
        logger.warning(
            "Invalid GRIB_DECODE_MAX_TASKS_PER_CHILD=%r, disabling recycling", raw,
        )
        return None


def _decode_timeout_s() -> float:
    raw = os.environ.get("GRIB_DECODE_TIMEOUT_S", "").strip()
    if not raw:
        return _DECODE_TIMEOUT_DEFAULT_S
    try:
        v = float(raw)
        return v if v > 0 else _DECODE_TIMEOUT_DEFAULT_S
    except ValueError:
        logger.warning(
            "Invalid GRIB_DECODE_TIMEOUT_S=%r, defaulting to %.0fs",
            raw, _DECODE_TIMEOUT_DEFAULT_S,
        )
        return _DECODE_TIMEOUT_DEFAULT_S


# ECMWF enrichment decodes steps within the flight window ± this margin (see
# the step filter in ``_enrich_ecmwf_inner``). Module-level so the timing-scan
# coverage detector (``tasks/time_scan.py``) reads the SAME value instead of
# mirroring a magic number that could drift.
#
# This is a LOWER BOUND on what gets decoded, not the exact span: the step
# filter additionally always keeps the steps immediately bracketing the flight
# window, because ECMWF cadence widens to 6-hourly past +144h and a fixed
# margin cannot bracket it (issue #483). Keeping the constant at 3 h means the
# coverage rule window in ``time_scan`` stays unchanged — it can only
# under-claim relative to what was decoded, never over-claim.
ECMWF_FLIGHT_WINDOW_MARGIN = timedelta(hours=3)


def _select_ecmwf_window_steps(
    all_steps: list[tuple[int, dict, datetime]],
    flight_start: datetime,
    flight_end: datetime,
    margin: timedelta,
) -> list[tuple[int, dict, datetime]]:
    """Pick the ECMWF forecast steps to decode for one flight window.

    Takes everything within ``margin`` of the window, UNION the steps
    immediately bracketing it — the latest step STRICTLY BEFORE
    ``flight_start`` and the earliest at or after ``flight_end``.

    The lower bracket has to be strict. With ``<=``, a departure landing
    exactly on a forecast step selects that step as its own predecessor, so in
    the 6-hourly range a flight at exactly +156h yielded ``[156, 162]`` and the
    accumulated fields had nothing to difference against for the departure
    hour. Strict ``<`` yields ``[150, 156, 162]``; the exact step is still
    retained by the margin window, so nothing is lost.

    The bracket union is what makes this cadence-independent. ECMWF output is
    hourly to +90h, 3-hourly to +144h, then 6-hourly to +168h at 00/12z, so a
    fixed margin cannot guarantee two anchors in the 6-hourly range: a flight
    at +154h keeps only step 156, because 150 falls outside ``start - 3h``.
    Without a lower anchor, instantaneous fields have nothing to interpolate
    between and accumulated fields (``tp``/``sf``/``cp``) have no predecessor
    to de-accumulate against (issue #483).

    Args:
        all_steps: ``(step_hours, parts, valid_time)`` for every available
            step, in any order.
        flight_start: Window start (departure).
        flight_end: Window end (departure + duration).
        margin: Slack either side of the window.

    Returns:
        The selected steps, sorted by ``step_hours``.
    """
    keep: set[int] = {
        step_hours
        for step_hours, _, valid_time in all_steps
        if flight_start - margin <= valid_time <= flight_end + margin
    }

    # Strictly before the departure HOUR, not the departure minute: the
    # GRIB-primary window starts at floor(departure) (#912), and that hour's
    # rate needs the step before the one covering it. A 15:30 departure at
    # +99.5h otherwise kept 99 as its own lower bracket, so precipitation at
    # 15Z had no predecessor and every point fell back to Open-Meteo.
    start_hour = flight_start.replace(minute=0, second=0, microsecond=0)
    before = [s for s in all_steps if s[2] < start_hour]
    if before:
        keep.add(max(before, key=lambda s: s[2])[0])

    after = [s for s in all_steps if s[2] >= flight_end]
    if after:
        keep.add(min(after, key=lambda s: s[2])[0])

    return sorted((s for s in all_steps if s[0] in keep), key=lambda s: s[0])


def _advance_ecmwf_accumulators(
    sfc_data: list[dict[str, float]],
    sfc_covered: list[bool],
    n_points: int,
    *,
    prev_tp_per_point: list[float | None],
    prev_sf_per_point: list[float | None],
    prev_cp_per_point: list[float | None],
    prev_fzra_per_point: list[float | None] | None = None,
) -> None:
    """Carry one a1 step's cumulative ``tp``/``sf``/``cp``/``fzra`` forward, in place.

    Assigns UNCONDITIONALLY, including ``None``. A point whose value is absent
    at this step — uncovered, or a partially decoded a1 — has its predecessor
    RESET, so the next step differences against nothing and produces no rate.

    That reset is the whole point (issue #482). The shared
    ``prev_a1_valid_utc`` advances for every processed step, so a predecessor
    retained across a missing step would be paired with a window it does not
    span: the next successful step would subtract a two-step-old accumulator
    while dividing by a single step's duration, inflating the rate roughly by
    the ratio of the two spans. Declining to emit a rate is the missing-data-
    safe outcome; a plausible-looking wrong one is not.

    This mirrors the ICON ``rain_con`` loop, which was ported from this
    function and already carries the fix.
    """
    for i in range(n_points):
        # Walk every route point, not just the decoded prefix — a short
        # sfc_data would otherwise leave the tail holding stale values.
        raw = sfc_data[i] if i < len(sfc_data) else None
        covered = sfc_covered[i] if i < len(sfc_covered) else False
        usable = bool(covered) and bool(raw)
        prev_tp_per_point[i] = raw.get("total_precip_m") if usable else None
        prev_sf_per_point[i] = raw.get("snowfall_m_we") if usable else None
        prev_cp_per_point[i] = raw.get("conv_precip_m") if usable else None
        if prev_fzra_per_point is not None:
            prev_fzra_per_point[i] = raw.get("freezing_rain_m") if usable else None


# ---------------------------------------------------------------------------
# Priority signal + dispatcher configuration (issue #171).
# ---------------------------------------------------------------------------


class DecodePriority(IntEnum):
    """Decode-job priority. Lower value = higher priority (Unix nice-style).

    Heap pops the smallest first, so INTERACTIVE jobs jump ahead of queued
    BACKGROUND work for the next freed worker slot. Values are spread so finer
    levels (e.g. ``30`` = "expedited background") can be inserted later without
    renumbering. Helpers accept ``int | DecodePriority``; do **not** add
    priority arithmetic (aging, dynamic boosting) — that complexity is
    deliberately deferred (see issue #171 escalation paths).
    """

    INTERACTIVE = 10  # user refresh, airport profile
    SCHEDULED = 50    # auto-refresh
    BACKGROUND = 90   # standalone cycle, precache


# Propagated like ``_GRIB_TIMER``: set by entry points / enrich_forecasts, read
# by the dispatch helpers. ``None`` means "unset" → resolves to SCHEDULED.
_DECODE_PRIORITY: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "_decode_priority", default=None,
)


def _resolve_priority(priority: int | DecodePriority | None) -> int:
    """Resolve an effective priority: explicit arg → ContextVar → SCHEDULED."""
    if priority is not None:
        return int(priority)
    ctx_val = _DECODE_PRIORITY.get()
    if ctx_val is not None:
        return int(ctx_val)
    return int(DecodePriority.SCHEDULED)


def _priority_name(priority: int) -> str:
    """Human-readable label for a priority int (enum name, or ``p<n>`` if custom)."""
    try:
        return DecodePriority(priority).name
    except ValueError:
        return f"p{priority}"


def set_decode_priority(priority: int | DecodePriority) -> None:
    """Publish *priority* on the decode-priority ContextVar for this context.

    Entry points call this to establish the decode priority for an in-progress
    operation that will reach ``enrich_forecasts`` / ``_dispatch_decode``
    synchronously (e.g. inside ``run_pipeline``, which runs past a
    non-context-copying ``run_in_executor`` boundary). Keeps callers off the
    private ``_DECODE_PRIORITY`` ContextVar. No reset token: the entry points
    own their context for its full lifetime (a dedicated executor thread, or a
    copied context under ``asyncio.to_thread``).
    """
    _DECODE_PRIORITY.set(int(priority))


def _int_env(name: str, default: int, *, minimum: int | None = None) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        v = int(raw)
    except ValueError:
        logger.warning("Invalid %s=%r, defaulting to %d", name, raw, default)
        return default
    if minimum is not None and v < minimum:
        return minimum
    return v


def _float_env(name: str, default: float, *, minimum: float | None = None) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        v = float(raw)
    except ValueError:
        logger.warning("Invalid %s=%r, defaulting to %s", name, raw, default)
        return default
    if minimum is not None and v < minimum:
        return minimum
    return v


def _priority_enabled() -> bool:
    """Whether the priority dispatcher is on. Off = current FIFO (rollback)."""
    raw = os.environ.get("GRIB_DECODE_PRIORITY_ENABLED", "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _retry_cap() -> int:
    """Max reschedules of a single crash-interrupted job before dead-lettering."""
    return _int_env("GRIB_DECODE_RETRY_CAP", 2, minimum=0)


def _retry_budget() -> int:
    """Max retries process-wide within ``_retry_window_s`` (retry-rate cap)."""
    return _int_env("GRIB_DECODE_RETRY_BUDGET", 5, minimum=0)


def _retry_window_s() -> float:
    return _float_env("GRIB_DECODE_RETRY_WINDOW_S", 120.0, minimum=0.0)


def _backoff_base_s() -> float:
    return _float_env("GRIB_DECODE_BACKOFF_BASE_S", 0.5, minimum=0.0)


def _jittered_backoff(retries: int) -> float:
    """Exponential backoff with equal jitter for crash-collateral retries.

    Returns ``0.0`` when the base is ``0`` (jitter disabled). Otherwise the
    delay is always ``>= ceiling/2 > 0`` so a crash retry is observably
    delayed (timeout-collateral retries pass ``0.0`` and skip this).
    """
    base = _backoff_base_s()
    if base <= 0:
        return 0.0
    ceiling = base * (2 ** max(0, retries - 1))
    half = ceiling / 2.0
    return half + random.uniform(0.0, half)


def _get_decode_pool() -> ProcessPoolExecutor | None:
    """Lazy singleton process pool. Returns None when pool is disabled."""
    global _DECODE_POOL
    if _DECODE_POOL is not None:
        return _DECODE_POOL
    workers = _decode_pool_workers()
    if workers == 0:
        return None
    with _DECODE_POOL_LOCK:
        if _DECODE_POOL is not None:
            return _DECODE_POOL
        # Spawn (not fork) for macOS/Linux parity and to avoid inheriting
        # the parent's threads, locks, and open file handles. cfgrib does
        # its own ECCODES setup that isn't fork-safe under load.
        ctx = multiprocessing.get_context("spawn")
        from weatherbrief.fetch.grib.decode_worker import _worker_init
        max_tasks = _decode_pool_max_tasks_per_child()
        kwargs: dict[str, Any] = {
            "max_workers": workers,
            "mp_context": ctx,
            "initializer": _worker_init,
        }
        if max_tasks is not None:
            kwargs["max_tasks_per_child"] = max_tasks
        _DECODE_POOL = ProcessPoolExecutor(**kwargs)
        _diag_reset_pool_counters()
        logger.info(
            "GRIB decode pool started (workers=%d, mp=spawn, max_tasks_per_child=%s)",
            workers, max_tasks if max_tasks is not None else "off",
        )
    return _DECODE_POOL


def _force_kill_workers(pool: ProcessPoolExecutor | None) -> int:
    """TERM → join(2 s) → KILL every known decode worker; return count signalled.

    Covers the current pool's workers AND orphans from replaced pools (via
    ``_ALL_DECODE_WORKERS``). SIGTERM is a courtesy to healthy collateral
    workers; a worker wedged in cfgrib/ECCODES native code never runs Python
    signal handlers, so the SIGKILL rung is the one that actually ends it.
    (Python 3.14 adds public ``ProcessPoolExecutor.kill_workers()``, but it
    only reaches the current pool — the orphan case still needs the
    accumulated registry, so we keep one manual path for all versions.)
    """
    handles: dict[int, multiprocessing.Process] = {}
    if pool is not None:
        try:
            handles.update(dict(getattr(pool, "_processes", {}) or {}))
        except Exception:
            pass
    with _DECODE_DIAG_LOCK:
        handles.update(_ALL_DECODE_WORKERS)

    alive = [p for p in handles.values() if p.is_alive()]
    for p in alive:
        try:
            p.terminate()
        except Exception:
            pass
    deadline = _time_mod.monotonic() + 2.0
    for p in alive:
        try:
            p.join(max(0.0, deadline - _time_mod.monotonic()))
        except Exception:
            pass
    for p in alive:
        if p.is_alive():
            try:
                p.kill()
            except Exception:
                pass
    return len(alive)


def shutdown_decode_pool(
    *, wait: bool = True, drain_dispatcher: bool = False, force: bool = False,
) -> None:
    """Shut down the decode pool. Safe to call repeatedly; idempotent.

    ``wait=False`` is for the hung-worker recovery path: a worker stuck
    in cfgrib/ECCODES will never return, so ``shutdown(wait=True)``
    would block forever. On its own it merely *abandons* the worker, which
    keeps its RSS until the process exits — pair it with ``force=True``
    (every production caller now does) unless you specifically want the
    worker left running.

    ``drain_dispatcher=True`` is the **app-shutdown** path: it also drains
    the :class:`PriorityDecodeDispatcher` so any caller blocked on a pending
    or in-flight job is released with an error rather than left waiting on a
    pool that's going away. The default is ``False`` because the fault-recovery
    path (``_handle_fault``) reuses this teardown and must **not** touch the
    dispatcher's durable pending heap — that heap is what lets interrupted work
    be rescheduled on the rebuilt pool.

    ``force=True`` (#448 PR B) additionally TERM→KILLs every known worker —
    current pool AND orphans from earlier pool replacements — before the
    executor shutdown. Without it, ``wait=False`` merely *abandons* a wedged
    worker: at interpreter exit, concurrent.futures' atexit hook joins the
    executor management thread, which never finishes while a worker lives in
    native code — hanging the process. Used by the disposable standalone
    child's exit path, where any surviving worker is useless by definition,
    and (since #451) by the web app's dispatcher timeout recovery: the wedged
    worker is identified as the victim and dead-lettered, collateral jobs are
    rescheduled onto the rebuilt pool, and decode jobs are idempotent by
    invariant — so nothing is lost by killing, while an abandoned worker's
    RSS would sit in the cgroup until the next deploy.
    """
    if drain_dispatcher:
        _drain_dispatcher_for_shutdown()
    global _DECODE_POOL, _DECODE_POOL_INIT_TIME, _DECODE_TASKS_DISPATCHED
    with _DECODE_POOL_LOCK:
        pool = _DECODE_POOL
        _DECODE_POOL = None
    if force:
        n = _force_kill_workers(pool)
        if n:
            logger.info("GRIB decode pool force-terminated %d worker(s)", n)
    if pool is not None:
        pool.shutdown(wait=wait and not force, cancel_futures=force or not wait)
        logger.info(
            "GRIB decode pool shut down (wait=%s, %s)",
            wait, _diag_pool_summary(pool),
        )
        # Counters belong to a specific pool lifetime — clear them so the
        # next `_diag_pool_summary` (after `_get_decode_pool` rebuilds) shows
        # a fresh `pool_age` instead of one from the dead pool.
        with _DECODE_DIAG_LOCK:
            _DECODE_POOL_INIT_TIME = None
            _DECODE_TASKS_DISPATCHED = 0


# ---------------------------------------------------------------------------
# Priority decode dispatcher (issue #171).
#
# A process-wide admission layer in front of the existing decode pool. It does
# NOT replace the pool lifecycle (`_get_decode_pool`/`shutdown_decode_pool`) or
# the hang-diagnostics (`_diag_snapshot_*`) — it *wraps* and reuses them, adding
# only priority ordering + fault-tolerant rescheduling. See the class docstring
# for the load-bearing idempotency invariant.
# ---------------------------------------------------------------------------

_FAULT_CRASH = "crash"
_FAULT_TIMEOUT = "timeout"

# Watchdog idle poll: how long it parks when nothing is in flight. A poll
# (rather than an indefinite wait) is a cheap liveness backstop; submissions
# notify the condition immediately, so this never gates real work.
_WATCHDOG_IDLE_POLL_S = 30.0

# Process-wide dead-letter counters, by reason. The DLQ-equivalent metric: a
# corrupt GRIB becomes an observable counter, not a silently-degraded briefing.
_DEAD_LETTER_COUNTS: dict[str, int] = {}
_DEAD_LETTER_LOCK = threading.Lock()


def _record_dead_letter(reason: str) -> None:
    with _DEAD_LETTER_LOCK:
        _DEAD_LETTER_COUNTS[reason] = _DEAD_LETTER_COUNTS.get(reason, 0) + 1


def decode_dead_letter_counts() -> dict[str, int]:
    """Snapshot of dead-letter counts per reason (observability / tests)."""
    with _DEAD_LETTER_LOCK:
        return dict(_DEAD_LETTER_COUNTS)


class DecodeDispatchError(RuntimeError):
    """Raised on a caller future when its decode job is dead-lettered.

    Wraps the give-up *reason* (``decode_hung`` / ``retry_cap_exhausted`` /
    ``retry_budget_exhausted`` / ``dispatcher_shutdown``) and the last
    underlying exception. Existing call sites already degrade on a decode
    exception (e.g. ``tasks/fetch.py`` drops to Open-Meteo-only), so they keep
    degrading exactly as before — just far less often, because most interrupted
    work is now transparently retried instead of failing.
    """

    def __init__(
        self, reason: str, worker_fn_name: str, last_exc: BaseException | None = None,
    ) -> None:
        self.reason = reason
        self.worker_fn_name = worker_fn_name
        self.last_exc = last_exc
        msg = f"decode job {worker_fn_name!r} dead-lettered: {reason}"
        if last_exc is not None:
            msg += f" (last error: {last_exc!r})"
        super().__init__(msg)


@dataclass(eq=False)
class _JobHandle:
    """One logical decode operation. Carries the caller-facing future across
    any number of internal pool futures (retries are transparent to callers).

    ``eq=False`` keeps identity equality/hash so handles can live in a set
    (``_delayed_handles``); the heap orders by ``(priority, seq)`` and never
    compares handles."""

    worker_fn_name: str
    fn: Callable[..., Any]
    args: tuple
    caller_future: Future
    priority: int
    seq: int
    retries: int = 0
    deadline: float = 0.0  # monotonic; set when a pool future is created
    enqueued_at: float = 0.0  # monotonic; set when first pushed to pending
    last_exc: BaseException | None = None


def _default_worker_resolver(name: str) -> Callable[..., Any]:
    from weatherbrief.fetch.grib import decode_worker
    return getattr(decode_worker, name)


def _summarize_args(args: tuple) -> str:
    """Compact, log-safe summary of a job's args (file path / var set)."""
    if not args:
        return "()"
    first = args[0]
    if isinstance(first, str):
        try:
            return Path(first).name
        except Exception:
            return first[:80]
    if isinstance(first, dict):
        return "{" + ",".join(sorted(str(k) for k in first)) + "}"
    return repr(first)[:80]


class PriorityDecodeDispatcher:
    """Process-wide priority admission layer over the GRIB decode pool.

    Orders pending decode jobs by priority (INTERACTIVE > SCHEDULED >
    BACKGROUND, FIFO within a level), bounds in-flight jobs to the pool's
    worker count, and survives pool faults by **keeping completed work,
    rescheduling interrupted work, and dead-lettering poison jobs**.

    INVARIANT — IDEMPOTENCY ONLY. Auto-rescheduling interrupted work is only
    safe because dispatched jobs are **pure**: read a GRIB file, return data,
    no side effects (at-least-once delivery with idempotent consumers). Any
    future side-effecting job MUST NOT use this dispatcher, or MUST carry its
    own dedup — otherwise a crash/timeout reschedule will silently double-apply
    the effect.

    Non-preemptive: a running job is never killed. Priority only decides which
    *pending* job takes the next freed worker slot. Head-of-line blocking is
    therefore possible (a long BACKGROUND decode can hold a worker while an
    INTERACTIVE job waits, bounded by job runtime); a hard interactive SLA
    would need a reserved-worker bulkhead (deferred — see issue #171).

    The pending priority heap is the durable structure: a pool fault tears the
    pool down but never touches pending, so after the pool is rebuilt the
    highest-priority waiting job is fed first.

    Event-driven: no dedicated dispatch thread. ``submit_*`` and the pool's
    done-callbacks drive a locked ``_pump``; a single daemon watchdog enforces
    per-job timeouts. Pool lifecycle and hang-diagnostics are the existing
    module primitives, reused (not reimplemented).
    """

    def __init__(
        self,
        *,
        worker_resolver: Callable[[str], Callable[..., Any]] | None = None,
        pool_factory: Callable[[], ProcessPoolExecutor | None] | None = None,
        pool_teardown: Callable[..., None] | None = None,
        workers_fn: Callable[[], int] | None = None,
        timeout_fn: Callable[[], float] | None = None,
    ) -> None:
        # Injectable seams (default to the module primitives) so the dispatcher
        # is unit-testable with a fake pool + fake worker_fn, per issue #171.
        self._resolve_worker = worker_resolver or _default_worker_resolver
        self._pool_factory = pool_factory or _get_decode_pool
        self._pool_teardown = pool_teardown or shutdown_decode_pool
        self._workers_fn = workers_fn or _decode_pool_workers
        self._timeout_fn = timeout_fn or _decode_timeout_s

        self._cond = threading.Condition(threading.Lock())
        self._pending: list[tuple[int, int, _JobHandle]] = []  # min-heap
        self._inflight: dict[Future, _JobHandle] = {}
        self._seq = 0
        self._draining = False  # a fault teardown owns the pool right now
        self._closed = False    # app shutdown; reject + release everything
        self._retry_times: deque[float] = deque()  # monotonic ts of recent retries
        # Crash-retry handles waiting out a backoff timer: in neither _pending
        # nor _inflight, so drain() must fail them explicitly or their callers
        # would hang on the timer that no-ops once _closed.
        self._delayed_handles: set[_JobHandle] = set()
        self._watchdog: threading.Thread | None = None

    # -- public submission API ----------------------------------------------

    def submit_one(
        self, worker_fn_name: str, args: tuple, priority: int,
    ) -> Future:
        """Queue one decode job. Returns a caller-facing future to block on."""
        if self._workers_fn() == 0:
            return self._run_inline(worker_fn_name, args)
        caller: Future = Future()
        # Resolve the worker (a lazy import on first use) OFF the lock — keeps
        # the critical section free of imports / arbitrary resolver work.
        try:
            fn = self._resolve_worker(worker_fn_name)
        except Exception as exc:  # bad name → fail just this caller
            caller.set_exception(exc)
            return caller
        with self._cond:
            if self._closed:
                # Drain raced ahead of us: fail fast rather than push a handle
                # that _pump (now a no-op) would never resolve.
                caller.set_exception(
                    DecodeDispatchError("dispatcher_shutdown", worker_fn_name),
                )
                return caller
            self._ensure_watchdog_locked()
            self._push_new_locked(worker_fn_name, fn, args, caller, priority)
        self._pump()
        return caller

    def submit_batch(
        self, jobs: list[tuple[str, tuple]], priority: int,
    ) -> list[Future]:
        """Queue a batch at one priority. Returns caller futures in input order."""
        if self._workers_fn() == 0:
            return [self._run_inline(name, args) for name, args in jobs]
        # Resolve workers off the lock; a bad name fails just that job.
        prepared: list[tuple[str, Callable[..., Any] | None, tuple, Future, Exception | None]] = []
        callers: list[Future] = []
        for name, args in jobs:
            caller: Future = Future()
            callers.append(caller)
            try:
                prepared.append((name, self._resolve_worker(name), args, caller, None))
            except Exception as exc:
                prepared.append((name, None, args, caller, exc))
        with self._cond:
            closed = self._closed
            if not closed:
                self._ensure_watchdog_locked()
            for name, fn, args, caller, exc in prepared:
                if exc is not None:
                    caller.set_exception(exc)
                elif closed:
                    caller.set_exception(DecodeDispatchError("dispatcher_shutdown", name))
                else:
                    self._push_new_locked(name, fn, args, caller, priority)
        self._pump()
        return callers

    def drain(self) -> None:
        """App-shutdown drain: release every blocked caller and stop pumping.

        Pending is normally the durable structure; this is the *only* path that
        empties it, because at process teardown blocked callers must be failed
        rather than left waiting on a pool that's going away.
        """
        with self._cond:
            self._closed = True
            handles = (
                [h for _, _, h in self._pending]
                + list(self._inflight.values())
                + list(self._delayed_handles)  # crash-retries mid-backoff
            )
            self._pending.clear()
            self._inflight.clear()
            self._delayed_handles.clear()
            self._cond.notify_all()
        for h in handles:
            self._fail_caller(h, "dispatcher_shutdown")

    # -- internals ----------------------------------------------------------

    def _fail_caller(self, handle: _JobHandle, reason: str) -> None:
        if not handle.caller_future.done():
            handle.caller_future.set_exception(
                DecodeDispatchError(reason, handle.worker_fn_name),
            )

    def _run_inline(self, worker_fn_name: str, args: tuple) -> Future:
        """In-process fallback (``GRIB_DECODE_WORKERS=0``) — priority is moot."""
        fut: Future = Future()
        try:
            fut.set_result(self._resolve_worker(worker_fn_name)(*args))
        except Exception as exc:  # mirror ordinary decode errors to the future
            fut.set_exception(exc)
        except BaseException:
            # KeyboardInterrupt / SystemExit must propagate, not be absorbed
            # into a future the caller might never inspect.
            raise
        return fut

    def _next_seq_locked(self) -> int:
        self._seq += 1
        return self._seq

    def _push_new_locked(
        self, worker_fn_name: str, fn: Callable[..., Any], args: tuple,
        caller: Future, priority: int,
    ) -> None:
        handle = _JobHandle(
            worker_fn_name=worker_fn_name, fn=fn, args=tuple(args),
            caller_future=caller, priority=int(priority), seq=self._next_seq_locked(),
            enqueued_at=_time_mod.monotonic(),
        )
        heapq.heappush(self._pending, (handle.priority, handle.seq, handle))

    def _ensure_watchdog_locked(self) -> None:
        if self._watchdog is not None and self._watchdog.is_alive():
            return
        t = threading.Thread(
            target=self._watchdog_loop, name="grib-decode-watchdog", daemon=True,
        )
        self._watchdog = t
        t.start()

    def _pump(self) -> None:
        """Fill freed worker slots with the highest-priority pending jobs."""
        fault = False
        new_futures: list[Future] = []
        failed: list[tuple[Future, BaseException]] = []
        dispatched: list[tuple[str, int, float, int, int]] = []
        with self._cond:
            if self._draining or self._closed:
                return
            workers = self._workers_fn()
            timeout = self._timeout_fn()
            while len(self._inflight) < workers and self._pending:
                _, _, handle = heapq.heappop(self._pending)
                if handle.caller_future.cancelled():
                    continue
                pool = self._pool_factory()
                if pool is None:
                    # Workers dropped to 0 mid-flight; restore and stop.
                    heapq.heappush(self._pending, (handle.priority, handle.seq, handle))
                    break
                try:
                    pf = pool.submit(handle.fn, *handle.args)
                except BrokenProcessPool:
                    heapq.heappush(self._pending, (handle.priority, handle.seq, handle))
                    fault = True
                    break
                except Exception as exc:  # noqa: BLE001 — e.g. unpicklable arg
                    # Defer set_exception until the lock is released: it fires
                    # done-callbacks synchronously, and a caller callback that
                    # re-entered _cond would deadlock.
                    failed.append((handle.caller_future, exc))
                    continue
                now = _time_mod.monotonic()
                _diag_record_dispatch(1)
                _diag_register_workers(pool)
                handle.deadline = now + timeout
                self._inflight[pf] = handle
                new_futures.append(pf)
                waited = now - handle.enqueued_at if handle.enqueued_at else 0.0
                dispatched.append((
                    handle.worker_fn_name, handle.priority, waited,
                    len(self._inflight), len(self._pending),
                ))
            self._cond.notify_all()  # wake watchdog to recompute earliest deadline
        # Resolve failures and attach callbacks OUTSIDE the lock: both fire
        # done-callbacks synchronously in this thread, and _on_done re-acquires
        # the (non-reentrant) lock — doing either under the lock would deadlock.
        for caller, exc in failed:
            if not caller.done():
                caller.set_exception(exc)
        for fn_name, prio, waited, inflight_n, pending_n in dispatched:
            # INFO only under contention (jobs still queued) so a higher-priority
            # job taking the slot is visible in prod logs; DEBUG otherwise.
            logger.log(
                logging.INFO if pending_n else logging.DEBUG,
                "GRIB dispatch: fn=%s prio=%s waited=%.0fms inflight=%d pending=%d",
                fn_name, _priority_name(prio), waited * 1000.0, inflight_n, pending_n,
            )
        for pf in new_futures:
            pf.add_done_callback(self._on_done)
        if fault:
            self._spawn_recovery(_FAULT_CRASH)

    def _on_done(self, pf: Future) -> None:
        do_fault = False
        with self._cond:
            if self._draining or self._closed:
                return  # a teardown / shutdown owns this future
            handle = self._inflight.get(pf)
            if handle is None:
                return
            try:
                exc = pf.exception()
            except CancelledError:
                self._inflight.pop(pf, None)
                return
            if isinstance(exc, BrokenProcessPool):
                # Leave the handle in _inflight so the fault snapshot includes
                # it; _handle_fault decides reschedule-vs-dead-letter uniformly.
                handle.last_exc = exc
                do_fault = True
            else:
                self._inflight.pop(pf, None)
                self._resolve_caller(handle, pf, exc)
        if do_fault:
            # _on_done runs on the pool's executor-manager thread; recovery
            # tears that pool down (joining that very thread), so it must run
            # elsewhere — see _spawn_recovery.
            self._spawn_recovery(_FAULT_CRASH)
        else:
            self._pump()

    def _resolve_caller(
        self, handle: _JobHandle, pf: Future, exc: BaseException | None,
    ) -> None:
        caller = handle.caller_future
        if caller.done():
            return
        if exc is not None:
            caller.set_exception(exc)
            return
        try:
            caller.set_result(pf.result())
        except BaseException as e:  # noqa: BLE001
            caller.set_exception(e)

    def _watchdog_loop(self) -> None:
        while True:
            victim: _JobHandle | None = None
            with self._cond:
                if self._closed:
                    return
                now = _time_mod.monotonic()
                earliest: float | None = None
                for h in self._inflight.values():
                    if h.deadline <= now:
                        victim = h
                        break
                    if earliest is None or h.deadline < earliest:
                        earliest = h.deadline
                if victim is None:
                    wait_s = (
                        _WATCHDOG_IDLE_POLL_S if earliest is None
                        else max(0.0, earliest - now)
                    )
                    self._cond.wait(timeout=wait_s)
                    continue
                victim.last_exc = TimeoutError(
                    f"decode {victim.worker_fn_name!r} exceeded "
                    f"{self._timeout_fn():.0f}s",
                )
            # Release the lock before the (slow) fault handling. The watchdog
            # is its own thread, so a synchronous teardown here is safe (unlike
            # the _on_done path — see _spawn_recovery).
            self._handle_fault(_FAULT_TIMEOUT, victim=victim)

    def _spawn_recovery(self, reason: str, victim: _JobHandle | None = None) -> None:
        """Run fault recovery on a fresh daemon thread.

        Crash faults are detected in ``_on_done`` / a ``_pump`` submit, both of
        which can run on the pool's *executor-manager thread*. Recovery tears
        that pool down — ``shutdown(wait=True)`` joins the manager thread — so
        doing it inline would self-join (RuntimeError) and wedge the dispatcher
        with ``draining`` stuck True. Off-thread teardown sidesteps that. The
        ``draining`` guard in ``_handle_fault`` dedups concurrent spawns.
        """
        t = threading.Thread(
            target=self._handle_fault, args=(reason, victim),
            name="grib-decode-recovery", daemon=True,
        )
        t.start()

    def _handle_fault(self, reason: str, victim: _JobHandle | None = None) -> None:
        """Recover from a pool fault: keep completed, reschedule interrupted,
        dead-letter poison. The single place that decides each job's fate."""
        with self._cond:
            if self._draining or self._closed:
                return  # already being handled / shut down
            if victim is not None and victim not in self._inflight.values():
                # The victim's decode completed in the gap between the watchdog
                # releasing the lock and us acquiring it — _on_done already
                # resolved its caller and reaped it. There is no hang, so a
                # teardown would needlessly disrupt healthy concurrent jobs.
                return
            self._draining = True
            snapshot = list(self._inflight.values())
            self._inflight.clear()

        try:
            # Reuse the existing hang-diagnostics on the live (hung) pool before
            # we tear it down — output is unchanged from the legacy timeout path.
            # Read under the pool lock for consistency with every other access.
            with _DECODE_POOL_LOCK:
                pool = _DECODE_POOL
            if reason == _FAULT_TIMEOUT:
                names = ",".join(sorted({h.worker_fn_name for h in snapshot})) or "?"
                try:
                    _diag_snapshot_workers(pool, hang_context=f"dispatcher:{names}")
                except Exception:  # pragma: no cover — diag must never break recovery
                    logger.warning("dispatcher: hang-diag snapshot failed", exc_info=True)

            # Tear the pool down. TIMEOUT: workers are alive-but-stuck, wait=False
            # so recovery doesn't block on them, plus force=True so the wedged
            # worker is actually KILLed rather than abandoned — an abandoned
            # worker keeps its cfgrib/xarray/MetPy RSS in a cgroup that (per
            # #490) already sits near its limit, and the hang diagnostics above
            # have already been collected off the live pool. Collateral jobs are
            # rescheduled below and decode jobs are idempotent by invariant, so
            # killing is safe. CRASH: workers are dead, wait=True joins fast.
            timed_out = reason == _FAULT_TIMEOUT
            try:
                self._pool_teardown(wait=not timed_out, force=timed_out)
            except Exception:  # pragma: no cover — never leave draining stuck True
                logger.warning("dispatcher: pool teardown failed", exc_info=True)

            rescheduled = 0
            dead = 0
            for h in snapshot:
                if self._closed:
                    # A drain() began mid-recovery: these jobs can't be
                    # rescheduled onto a pool that's going away. Fail them with
                    # the shutdown reason rather than a misleading retry_* code,
                    # so monitoring that discriminates on reason sees the truth.
                    self._dead_letter(h, "dispatcher_shutdown")
                    dead += 1
                elif victim is not None and h is victim:
                    # An identifiable hang: re-running re-hangs, so do NOT retry —
                    # this is what breaks the infinite-teardown loop a corrupt
                    # GRIB would otherwise cause.
                    self._dead_letter(h, "decode_hung")
                    dead += 1
                elif not self._retry_budget_ok():
                    self._dead_letter(h, "retry_budget_exhausted")
                    dead += 1
                elif h.retries >= _retry_cap():
                    self._dead_letter(h, "retry_cap_exhausted")
                    dead += 1
                else:
                    h.retries += 1
                    # Crash collateral may recur → back off with jitter. Timeout
                    # collateral was healthy (a sibling hung) → retry immediately
                    # on the fresh pool.
                    delay = 0.0 if reason == _FAULT_TIMEOUT else _jittered_backoff(h.retries)
                    self._reenqueue(h, after=delay)
                    rescheduled += 1

            logger.warning(
                "GRIB decode dispatcher fault (%s): victim=%s rescheduled=%d "
                "dead_lettered=%d (%s)",
                reason,
                victim.worker_fn_name if victim is not None else "none",
                rescheduled, dead, _diag_pool_summary(pool),
            )
        finally:
            with self._cond:
                self._draining = False
        self._pump()  # rebuilds the pool lazily; resumes pending in priority order

    def _retry_budget_ok(self) -> bool:
        """Sliding-window cap on retry RATE process-wide. Consumes one unit of
        budget when it returns True. Single-threaded: only ``_handle_fault``
        calls it, and the ``_draining`` flag serialises fault handling."""
        budget = _retry_budget()
        if budget <= 0:
            return False
        window = _retry_window_s()
        now = _time_mod.monotonic()
        while self._retry_times and (now - self._retry_times[0]) > window:
            self._retry_times.popleft()
        if len(self._retry_times) >= budget:
            return False
        self._retry_times.append(now)
        return True

    def _reenqueue(self, handle: _JobHandle, *, after: float) -> None:
        """Return an interrupted job to the pending heap (optionally delayed).

        A new ``seq`` puts the retry at the back of its priority level so a
        retried job can't starve fresh same-priority work. If the dispatcher is
        closing, the caller is failed instead of left waiting — both the
        immediate and the delayed path check ``_closed`` under the lock, and a
        backed-off handle is tracked in ``_delayed_handles`` so ``drain()`` can
        release it without waiting for the timer."""
        if after <= 0:
            with self._cond:
                closed = self._closed
                if not closed:
                    handle.seq = self._next_seq_locked()
                    heapq.heappush(self._pending, (handle.priority, handle.seq, handle))
                    self._cond.notify_all()
            if closed:
                self._fail_caller(handle, "dispatcher_shutdown")
            return

        with self._cond:
            closed = self._closed
            if not closed:
                self._delayed_handles.add(handle)
        if closed:
            self._fail_caller(handle, "dispatcher_shutdown")
            return

        def _delayed_push() -> None:
            with self._cond:
                self._delayed_handles.discard(handle)
                closed = self._closed
                if not closed:
                    handle.seq = self._next_seq_locked()
                    heapq.heappush(self._pending, (handle.priority, handle.seq, handle))
                    self._cond.notify_all()
            if closed:
                self._fail_caller(handle, "dispatcher_shutdown")
                return
            self._pump()

        t = threading.Timer(after, _delayed_push)
        t.daemon = True
        t.start()

    def _dead_letter(self, handle: _JobHandle, reason: str) -> None:
        """Give up on a job: fail the caller future + emit a structured WARNING
        and a per-reason counter. The DLQ-equivalent — never a silent drop."""
        _record_dead_letter(reason)
        logger.warning(
            "GRIB decode dead-letter: fn=%s reason=%s retries=%d args=%s last_exc=%r",
            handle.worker_fn_name, reason, handle.retries,
            _summarize_args(handle.args), handle.last_exc,
        )
        if not handle.caller_future.done():
            handle.caller_future.set_exception(
                DecodeDispatchError(reason, handle.worker_fn_name, handle.last_exc),
            )


_DISPATCHER: PriorityDecodeDispatcher | None = None
_DISPATCHER_LOCK = threading.Lock()


def _get_dispatcher() -> PriorityDecodeDispatcher:
    """Lazy process-wide dispatcher singleton (recreated if a prior one was
    drained at shutdown). ``_closed`` is written under the instance's ``_cond``
    but read here under ``_DISPATCHER_LOCK`` — a cross-lock read that is safe
    because a bool load is atomic under the GIL and ``submit_*`` recheck
    ``_closed`` under ``_cond``, so a returned-then-closed instance fails fast."""
    global _DISPATCHER
    with _DISPATCHER_LOCK:
        if _DISPATCHER is None or _DISPATCHER._closed:
            _DISPATCHER = PriorityDecodeDispatcher()
        return _DISPATCHER


def _drain_dispatcher_for_shutdown() -> None:
    with _DISPATCHER_LOCK:
        d = _DISPATCHER
    if d is not None:
        d.drain()


def _dispatch_decode(
    worker_fn_name: str, *args, priority: int | DecodePriority | None = None,
) -> Any:
    """Submit one decode job; block on its result (call-site shape unchanged).

    Routes through the :class:`PriorityDecodeDispatcher` by default. With
    ``GRIB_DECODE_PRIORITY_ENABLED=0`` it falls back to the legacy FIFO path.
    ``priority`` defaults to the ``_DECODE_PRIORITY`` ContextVar (else
    SCHEDULED).
    """
    if not _priority_enabled():
        return _dispatch_decode_legacy(worker_fn_name, *args)
    eff = _resolve_priority(priority)
    return _get_dispatcher().submit_one(worker_fn_name, args, eff).result()


def _corridor_for(route_points: list[RoutePoint]):
    """The active corridor collector (#1131) when it matches these points.

    None (no corridor sampling) outside a briefing fetch, or when the
    enrichment runs on other points than the ones the corridor was laid on.
    """
    from weatherbrief.analysis.cloud_corridor import active_collector

    collector = active_collector()
    if collector is None or collector.geometry.n_points != len(route_points):
        return None
    return collector


def _dispatch_decode_parallel(
    jobs: list[tuple[str, tuple]],
    *,
    priority: int | DecodePriority | None = None,
    return_exceptions: bool = False,
    max_inflight: int | None = None,
) -> list[Any]:
    """Submit a batch of decode jobs; return results in input order.

    Routes through the dispatcher by default (per-job timeout + fault
    rescheduling). With ``GRIB_DECODE_PRIORITY_ENABLED=0`` it falls back to the
    legacy FIFO batch path (one shared deadline).

    ``return_exceptions=True`` (asyncio.gather-style) isolates per-job
    failures: a job that ultimately fails (post-retry dead-letter) yields its
    exception instance in that slot instead of raising and discarding its
    siblings' results. On the legacy path, whose fault handling is shared-fate
    by design (one deadline, batch-wide cancel), a failure is represented as
    the same exception in every slot.

    ``max_inflight`` (#459) throttles concurrency **below** the pool for a
    memory-heavy loop: ``None`` submits the whole batch and lets the pool size
    (``GRIB_DECODE_WORKERS``) bound concurrency; an int keeps at most that many
    jobs in flight, submitting the next as each completes (sliding window). The
    pool is always the hard ceiling — a window ``>=`` the pool size is a no-op.
    Ignored on the legacy FIFO path (a rollback switch); there the pool size
    alone bounds concurrency.
    """
    if not jobs:
        return []
    if not _priority_enabled():
        if not return_exceptions:
            return _dispatch_decode_parallel_legacy(jobs)
        try:
            return _dispatch_decode_parallel_legacy(jobs)
        except Exception as exc:
            return [exc for _ in jobs]
    eff = _resolve_priority(priority)
    dispatcher = _get_dispatcher()
    if max_inflight is not None and 0 < max_inflight < len(jobs):
        return _collect_windowed(dispatcher, jobs, eff, max_inflight, return_exceptions)
    futures = dispatcher.submit_batch(jobs, eff)
    if not return_exceptions:
        return [f.result() for f in futures]
    results: list[Any] = []
    for f in futures:
        try:
            results.append(f.result())
        except Exception as exc:
            results.append(exc)
    return results


def _collect_windowed(
    dispatcher: PriorityDecodeDispatcher,
    jobs: list[tuple[str, tuple]],
    priority: int,
    max_inflight: int,
    return_exceptions: bool,
) -> list[Any]:
    """Sliding-window batch dispatch (below the pool ceiling).

    Keeps at most ``max_inflight`` caller futures outstanding at once,
    submitting the next job as each completes. Results are returned in input
    order. This bounds the number of full GRIB grids decoded concurrently for a
    memory-heavy loop even when the pool (``GRIB_DECODE_WORKERS``) is wider.

    ``return_exceptions`` mirrors :func:`_dispatch_decode_parallel`: on
    ``False`` the first failing job re-raises (siblings still in flight are
    abandoned, exactly as ``[f.result() for f in futures]`` would); on ``True``
    each failure lands as an exception instance in its slot.
    """
    from concurrent.futures import FIRST_COMPLETED
    from concurrent.futures import wait as _futures_wait

    results: list[Any] = [None] * len(jobs)
    fut_to_idx: dict[Future, int] = {}
    live: set[Future] = set()
    next_job = 0

    def _submit(idx: int) -> None:
        name, args = jobs[idx]
        fut = dispatcher.submit_one(name, args, priority)
        fut_to_idx[fut] = idx
        live.add(fut)

    while next_job < len(jobs) and len(live) < max_inflight:
        _submit(next_job)
        next_job += 1

    while live:
        done, live = _futures_wait(live, return_when=FIRST_COMPLETED)
        for fut in done:
            idx = fut_to_idx[fut]
            try:
                results[idx] = fut.result()
            except Exception as exc:
                if not return_exceptions:
                    raise
                results[idx] = exc
            if next_job < len(jobs):
                _submit(next_job)
                next_job += 1
    return results


def _dispatch_decode_legacy(worker_fn_name: str, *args) -> Any:
    """FIFO single-job dispatch — the pre-#171 path (rollback / kill switch).

    Reached when ``GRIB_DECODE_PRIORITY_ENABLED=0``. Submits straight to the
    pool with a per-call ``GRIB_DECODE_TIMEOUT_S`` and resets the pool on
    fault. The priority dispatcher (default) wraps this same pool but adds
    priority ordering + fault rescheduling on top.

    Pool is the default; the in-process fallback exists for tests and as
    a kill switch via ``GRIB_DECODE_WORKERS=0``. Both paths return the
    raw decode result; timing/RSS observability stays on the parent-side
    ``_grib_time`` wraps that surround each call site.

    Two new failure modes vs in-process decode, both reset the pool so
    the next dispatch starts fresh — without this, one bad worker would
    poison every subsequent request until app restart:

    - ``BrokenProcessPool``: worker SIGKILL/OOM/cfgrib segfault. Workers
      are dead, so ``shutdown(wait=True)`` returns fast.
    - ``TimeoutError``: ``GRIB_DECODE_TIMEOUT_S`` (default 300 s)
      exceeded — likely a cfgrib/ECCODES deadlock on a corrupt GRIB.
      Workers are still alive but stuck, so we tear down with
      ``wait=False`` to avoid hanging the recovery path itself.
    """
    from weatherbrief.fetch.grib import decode_worker
    fn = getattr(decode_worker, worker_fn_name)
    pool = _get_decode_pool()
    if pool is None:
        return fn(*args)
    timeout = _decode_timeout_s()
    try:
        future = pool.submit(fn, *args)
        _diag_record_dispatch(1)
        _diag_register_workers(pool)
        return future.result(timeout=timeout)
    except BrokenProcessPool:
        logger.error(
            "GRIB decode pool broken (worker died); resetting for next call (%s)",
            _diag_pool_summary(pool),
        )
        shutdown_decode_pool()
        raise
    except TimeoutError:
        logger.error(
            "GRIB decode pool stuck (worker hung %.0fs on %s); resetting",
            timeout, worker_fn_name,
        )
        _diag_snapshot_workers(pool, hang_context=f"single:{worker_fn_name}")
        # Deliberately non-forcing, unlike the dispatcher's recovery (#451):
        # this rollback path has no rescheduling, so a killed worker's decode
        # is simply lost. Abandoning is the conservative choice for a kill
        # switch that is off in production.
        shutdown_decode_pool(wait=False)
        raise


def _dispatch_decode_parallel_legacy(jobs: list[tuple[str, tuple]]) -> list[Any]:
    """FIFO batch dispatch — the pre-#171 path (rollback / kill switch).

    Reached when ``GRIB_DECODE_PRIORITY_ENABLED=0``.

    Each job is ``(worker_fn_name, args_tuple)``; results are returned in the
    same order. Falls back to sequential in-process execution when the pool
    is disabled (``GRIB_DECODE_WORKERS=0``) so the call sites stay
    correctness-equivalent in tests / kill-switch scenarios.

    Why this exists: ``_dispatch_decode`` submits one job and waits for its
    result, so a sequential ``for`` loop of ``_dispatch_decode`` calls keeps
    only one pool worker busy at a time even when the pool has more. Fanning
    out the whole batch and harvesting results lets the worker count actually
    matter (issue #133).

    Failure modes mirror :func:`_dispatch_decode` — ``BrokenProcessPool`` and
    ``TimeoutError`` reset the pool. A single deadline applies across the
    batch: if the slowest job exceeds ``GRIB_DECODE_TIMEOUT_S``, we tear
    down. Any worker exception (including non-fatal ones like cfgrib parse
    errors) cancels not-yet-started jobs so the pool isn't left burning
    cycles on results no caller will read.
    """
    if not jobs:
        return []

    from weatherbrief.fetch.grib import decode_worker

    pool = _get_decode_pool()
    if pool is None:
        return [getattr(decode_worker, name)(*args) for name, args in jobs]

    timeout = _decode_timeout_s()
    deadline = _time_mod.perf_counter() + timeout

    # Keep ``pool.submit`` inside the try so a ``BrokenProcessPool`` raised
    # mid-batch (worker died between submits) still tears down the pool
    # global — otherwise every subsequent dispatch keeps hitting the same
    # broken pool until the process restarts.
    futures: list[Future[Any]] = []
    results: list[Any] = [None] * len(jobs)
    try:
        futures = [
            pool.submit(getattr(decode_worker, name), *args)
            for name, args in jobs
        ]
        _diag_record_dispatch(len(jobs))
        _diag_register_workers(pool)
        for i, fut in enumerate(futures):
            remaining = max(0.0, deadline - _time_mod.perf_counter())
            results[i] = fut.result(timeout=remaining)
    except BrokenProcessPool:
        for fut in futures:
            fut.cancel()
        logger.error(
            "GRIB decode pool broken during parallel dispatch (%d jobs); resetting (%s)",
            len(jobs), _diag_pool_summary(pool),
        )
        shutdown_decode_pool()
        raise
    except TimeoutError:
        # Note which futures finished before deadline vs are stuck — narrows
        # whether the whole pool stalled or just a single job dragged the
        # shared deadline past.
        done = sum(1 for f in futures if f.done())
        cancelled = 0
        for fut in futures:
            if fut.cancel():
                cancelled += 1
        names = ",".join({name for name, _ in jobs})
        logger.error(
            "GRIB decode pool stuck (%d jobs %s exceeded %.0fs; done=%d cancelled=%d); resetting",
            len(jobs), names, timeout, done, cancelled,
        )
        _diag_snapshot_workers(pool, hang_context=f"parallel:{names}({len(jobs)}j)")
        shutdown_decode_pool(wait=False)
        raise
    except Exception:
        # Non-fatal worker exception (e.g. cfgrib parse error). Cancel
        # pending futures so the pool doesn't keep decoding results the
        # caller will never read, but leave the pool itself intact — the
        # workers are still healthy.
        for fut in futures:
            fut.cancel()
        raise
    return results


def _grib_session() -> requests.Session:
    """Create a requests session with a connection pool sized for parallel GRIB downloads."""
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=4, pool_maxsize=_POOL_MAXSIZE)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _apply_cloud_diagnostics(hourly: HourlyForecast, diag: NWPCloudDiagnostics) -> None:
    """Attach NWP cloud diagnostics, mirroring the shadowed hourly fields.

    Thin wrapper over ``HourlyForecast.attach_nwp_diagnostics`` — the mirror
    logic lives on the model so the spatial-fill path shares it rather than
    reimplementing (and forgetting) half of it.
    """
    hourly.attach_nwp_diagnostics(diag)


def _forecast_hour_to_utc(init_date: str, init_hour: int, fhour: int) -> datetime:
    """Convert a GRIB run + forecast hour to an aware UTC datetime."""
    init_dt = datetime.strptime(f"{init_date}{init_hour:02d}", "%Y%m%d%H").replace(
        tzinfo=timezone.utc,
    )
    return init_dt + timedelta(hours=fhour)


def _run_info_to_timestamp(init_date: str, init_hour: int) -> int:
    """Convert GRIB run info (date string + hour) to a Unix timestamp."""
    return int(
        datetime.strptime(f"{init_date}{init_hour:02d}", "%Y%m%d%H")
        .replace(tzinfo=timezone.utc)
        .timestamp()
    )


def _matches_valid_time(hourly_time: datetime, valid_utc: datetime | None) -> bool:
    """Check if a forecast hourly entry matches the target valid time.

    Compares both date and hour to avoid cross-day collisions when GRIB
    steps span multiple days (e.g. ECMWF steps out to 192h).
    """
    if valid_utc is None:
        return True
    return hourly_time.date() == valid_utc.date() and hourly_time.hour == valid_utc.hour


def enrich_forecasts(
    cross_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    departure_time: datetime,
    *,
    data_dir: Path,
    flight_duration_hours: float = 0.0,
    progress_callback: Callable[[str, str | None], None] | None = None,
    as_of_time: datetime | None = None,
    priority: int | DecodePriority | None = None,
    grib_primary: Collection[ModelSource] = (),
) -> tuple[dict[str, int], dict[str, str], dict[str, str]]:
    """Enrich cross-section forecasts with cloud water from GRIB2 sources.

    Enriches GFS cross-sections with CLWMR/ICMR and cloud diagnostics.
    Enriches ICON cross-sections with QC/QI when the route is within a DWD ICON
    domain — from ICON-D2 (2.2 km) when the whole route fits the D2 domain and
    the flight window is within 48h, otherwise ICON-EU (issue #456).
    Builds the meteofrance slot (sounding, condensate, surface) from
    Météo-France AROME when the fetch gate made it a GRIB-primary skeleton
    and the whole route and window fit AROME (#940).

    This modifies PressureLevelData and HourlyForecast objects in-place.

    Args:
        cross_sections: Route cross-sections to enrich (modified in-place).
        all_forecasts: Waypoint forecasts (also enriched in-place).
        route_points: Route points for spatial interpolation.
        departure_time: Aware UTC datetime of flight departure.
        data_dir: Base data directory for caching.
        flight_duration_hours: Flight duration for per-hour enrichment.
        as_of_time: If set, only use model runs initialized before this time.
        priority: Decode priority for this call's GRIB jobs. ``None`` (default)
            resolves to the ``_DECODE_PRIORITY`` ContextVar set by the entry
            point (INTERACTIVE for user refresh / airport profile, SCHEDULED
            for auto-refresh), else SCHEDULED. The value is published on the
            ContextVar for the duration so Phase-1 worker threads (which inherit
            the context via ``_submit_with_context``) dispatch at the right
            level.
        grib_primary: Slots the fetch gate built as GRIB-primary skeletons
            (#912, #913, #937, #940). A GRIB-primary GFS slot gets its whole
            column and surface from GRIB and never tries HRRR; only a
            GRIB-primary meteofrance slot is built from AROME, and only a
            GRIB-primary ukmo slot from UKV.

    Returns:
        Tuple of (grib_init_times, grib_skip_reasons, grib_sources):
        - grib_init_times: model name → GRIB init Unix timestamp.
        - grib_skip_reasons: model name → skip reason string (e.g. "out_of_range").
        - grib_sources: model name → freshness source key actually used
          (e.g. ``"icon"`` → ``"icon_eu:dwd"`` or ``"icon_d2:dwd"``). Lets pack
          building attribute the icon slot to the right variant.
    """
    timer = _GribTimer()
    token = _GRIB_TIMER.set(timer)
    ptoken = _DECODE_PRIORITY.set(_resolve_priority(priority))
    try:
        return _enrich_forecasts_inner(
            timer, cross_sections, all_forecasts, route_points,
            departure_time, data_dir=data_dir,
            flight_duration_hours=flight_duration_hours,
            progress_callback=progress_callback,
            as_of_time=as_of_time,
            grib_primary=frozenset(grib_primary),
        )
    finally:
        timer.log_summary()
        _DECODE_PRIORITY.reset(ptoken)
        _GRIB_TIMER.reset(token)


def _enrich_forecasts_inner(
    timer: _GribTimer,
    cross_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    departure_time: datetime,
    *,
    data_dir: Path,
    flight_duration_hours: float = 0.0,
    progress_callback: Callable[[str, str | None], None] | None = None,
    as_of_time: datetime | None = None,
    grib_primary: frozenset[ModelSource] = frozenset(),
) -> tuple[dict[str, int], dict[str, str], dict[str, str]]:
    """Inner body of enrich_forecasts; assumes _GRIB_TIMER is set to *timer*."""
    grib_init_times: dict[str, int] = {}
    grib_skip_reasons: dict[str, str] = {}
    # model → freshness source key actually used for the direct-GRIB run. The
    # icon slot varies (icon_eu:dwd vs icon_d2:dwd) so it can't be inferred from
    # the model name alone — pack recording reads this (issue #456).
    grib_sources: dict[str, str] = {}

    timer.rss_mark("enrich_start")

    # Download GFS and ICON-EU in parallel (network-bound), but decode
    # sequentially (memory-bound). ICON-EU decode peaks at ~270MB per
    # variable; overlapping with GFS decode caused OOM.
    # ECMWF GRIB is local disk I/O — runs in parallel with network fetches.
    if progress_callback is not None:
        progress_callback("grib_enrichment", None)

    # Prepare ICON-EU context (run discovery, domain check, etc.). When the
    # context is None, icon_prepare_skip classifies why (out_of_domain /
    # out_of_range / None) so the fetch stage can emit an accurate diagnostic.
    with _grib_time("icon_prepare"):
        icon_ctx, icon_prepare_skip = _prepare_icon_eu(
            cross_sections, route_points, departure_time,
            data_dir=data_dir,
            flight_duration_hours=flight_duration_hours,
            as_of_time=as_of_time,
        )

    # AROME builds the meteofrance slot (#940). None unless the slot is a
    # GRIB-primary skeleton, the feature is on, and the whole route and
    # window fit AROME.
    with _grib_time("arome_prepare"):
        try:
            arome_ctx, arome_prepare_skip = _prepare_arome(
                cross_sections, route_points, departure_time,
                data_dir=data_dir,
                flight_duration_hours=flight_duration_hours,
                as_of_time=as_of_time,
                grib_primary=grib_primary,
            )
        except Exception:
            logger.warning("AROME prepare failed", exc_info=True)
            arome_ctx, arome_prepare_skip = None, None
    # Hold the run dir against a concurrent briefing's TTL purge from the
    # first download to the last decode (phase 1 → phase 2).
    _arome_pin = contextlib.ExitStack()
    if arome_ctx is not None:
        _arome_pin.enter_context(pin_run_dir(arome_ctx.run_dir))
    with _arome_pin:
        return _enrich_forecasts_phases(
            timer, cross_sections, all_forecasts, route_points, departure_time,
            data_dir=data_dir, flight_duration_hours=flight_duration_hours,
            progress_callback=progress_callback, as_of_time=as_of_time,
            grib_init_times=grib_init_times, grib_skip_reasons=grib_skip_reasons,
            grib_sources=grib_sources, icon_ctx=icon_ctx,
            icon_prepare_skip=icon_prepare_skip,
            arome_ctx=arome_ctx, arome_prepare_skip=arome_prepare_skip,
            grib_primary=grib_primary,
        )


def _enrich_forecasts_phases(
    timer: _GribTimer,
    cross_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    departure_time: datetime,
    *,
    data_dir: Path,
    flight_duration_hours: float,
    progress_callback: Callable[[str, str | None], None] | None,
    as_of_time: datetime | None,
    grib_init_times: dict[str, int],
    grib_skip_reasons: dict[str, str],
    grib_sources: dict[str, str],
    icon_ctx: "_IconEuContext | None",
    icon_prepare_skip: str | None,
    arome_ctx: "_AromeContext | None",
    arome_prepare_skip: str | None,
    grib_primary: frozenset[ModelSource] = frozenset(),
) -> tuple[dict[str, int], dict[str, str], dict[str, str]]:
    """Phases 1–2 + time fill of :func:`_enrich_forecasts_inner`."""
    gfs_ts: int | None = None
    icon_ts: int | None = None
    icon_skip: str | None = None

    # Emit the models being enriched as the progress detail, then narrow the
    # list as each phase-1 worker finishes so the display tracks what is
    # still in flight. Done-callbacks run on pool worker threads; the lock
    # is held across the emit so updates can't land out of order.
    pending_labels: list[str] = []
    pending_lock = threading.Lock()

    if progress_callback is not None:
        pending_labels.extend(
            m.value.upper() for m in (ModelSource.GFS, ModelSource.ECMWF)
            if any(cs.model == m for cs in cross_sections)
        )
        if icon_ctx is not None:
            pending_labels.append(icon_ctx.variant.slug.upper())
        if arome_ctx is not None:
            pending_labels.append(model_short_label(ModelSource.METEOFRANCE.value))
        if ModelSource.UKMO in grib_primary and any(
            cs.model == ModelSource.UKMO for cs in cross_sections
        ):
            pending_labels.append(model_short_label(ModelSource.UKMO.value))
        if pending_labels:
            progress_callback("grib_enrichment", ", ".join(pending_labels))

    def _phase1_model_done(label: str) -> Callable[[Future], None]:
        def _cb(_future: Future) -> None:
            if progress_callback is None:
                return
            with pending_lock:
                if label not in pending_labels:
                    return
                pending_labels.remove(label)
                # Skip the empty tail — phase 2 (or the next stage) emits
                # its own detail right after the last worker completes.
                if pending_labels:
                    progress_callback(
                        "grib_enrichment", ", ".join(pending_labels),
                    )
        return _cb

    # Phase 1: Download/decode in parallel — GFS (download+decode),
    # ICON-EU (download-only), ECMWF GRIB (local disk decode).
    # Workers must run inside the parent's contextvars copy so timing/RSS
    # marks land on this call's timer, not on whichever refresh happens to
    # be running in the sibling pipeline thread.
    with _grib_time("phase1_parallel"):
        with ThreadPoolExecutor(max_workers=4) as pool:
            gfs_future = _submit_with_context(
                pool, _enrich_gfs,
                cross_sections, all_forecasts, route_points,
                departure_time, data_dir=data_dir,
                flight_duration_hours=flight_duration_hours,
                as_of_time=as_of_time,
                grib_built=ModelSource.GFS in grib_primary,
            )
            gfs_future.add_done_callback(
                _phase1_model_done(ModelSource.GFS.value.upper())
            )
            ecmwf_future = _submit_with_context(
                pool, _enrich_ecmwf,
                cross_sections, all_forecasts, route_points,
                departure_time,
                flight_duration_hours=flight_duration_hours,
                as_of_time=as_of_time,
            )
            ecmwf_future.add_done_callback(
                _phase1_model_done(ModelSource.ECMWF.value.upper())
            )
            if icon_ctx is not None:
                icon_dl_future = _submit_with_context(
                    pool, _prefetch_icon_eu_data, icon_ctx,
                )
                icon_dl_future.add_done_callback(
                    _phase1_model_done(icon_ctx.variant.slug.upper())
                )
            else:
                icon_dl_future = None
            if arome_ctx is not None:
                arome_dl_future = _submit_with_context(
                    pool, _prefetch_arome_data, arome_ctx,
                )
                arome_dl_future.add_done_callback(_phase1_model_done(model_short_label(ModelSource.METEOFRANCE.value)))
            else:
                arome_dl_future = None
            # UKV (#937): range reads over HTTP plus light numpy, so it runs
            # here beside the downloads; only a GRIB-primary ukmo skeleton is
            # filled (an Open-Meteo ukmo slot is never mixed with UKV).
            if ModelSource.UKMO in grib_primary and any(
                cs.model == ModelSource.UKMO for cs in cross_sections
            ):
                ukmo_future = _submit_with_context(
                    pool, _enrich_ukmo,
                    cross_sections, all_forecasts, route_points, departure_time,
                    data_dir=data_dir, flight_duration_hours=flight_duration_hours,
                    as_of_time=as_of_time,
                )
                ukmo_future.add_done_callback(_phase1_model_done(model_short_label(ModelSource.UKMO.value)))
            else:
                ukmo_future = None

            gfs_ts, gfs_source = gfs_future.result()
            ecmwf_grib_ts = ecmwf_future.result()
            ukmo_ts, ukmo_skip = (
                ukmo_future.result() if ukmo_future is not None else (None, None)
            )
            if icon_dl_future is not None:
                icon_dl_future.result()  # ensure downloads are cached
            if arome_dl_future is not None:
                try:
                    arome_dl_future.result()
                except Exception:
                    # A failed AROME download must never cost the briefing;
                    # decode sees the missing group and skips the slot.
                    logger.warning("AROME prefetch failed", exc_info=True)
    timer.rss_mark("after_phase1")

    if ecmwf_grib_ts is not None:
        grib_init_times["ecmwf"] = ecmwf_grib_ts
        grib_sources["ecmwf"] = "ecmwf:direct"
    if ukmo_ts is not None:
        from weatherbrief.fetch.grib.ukv import UKV_SOURCE_KEY

        grib_init_times[ModelSource.UKMO.value] = ukmo_ts
        grib_sources[ModelSource.UKMO.value] = UKV_SOURCE_KEY
    elif ukmo_skip is not None:
        grib_skip_reasons[ModelSource.UKMO.value] = ukmo_skip

    # Phase 2: Decode ICON sequentially (memory-heavy, GFS is done).
    active_icon_variant = icon_ctx.variant if icon_ctx is not None else None
    with _grib_time("phase2_icon_decode"):
        if icon_ctx is not None:
            if progress_callback is not None:
                progress_callback("grib_enrichment", icon_ctx.variant.slug.upper())
            icon_ts, icon_skip = _decode_and_merge_icon_eu(
                icon_ctx, cross_sections, all_forecasts, route_points,
            )
            # Fallback robustness (#456): if ICON-D2 was selected but produced
            # NO enrichment at all (D2 feed hiccup / decode failure), re-run the
            # whole icon slot on ICON-EU rather than leave it un-enriched — never
            # a half-D2 pack. A partial D2 success (some hours) keeps D2 and lets
            # the normal time/spatial fill cover gaps, same as ICON-EU today.
            if icon_ts is None and active_icon_variant is not None \
                    and active_icon_variant.slug == "icon-d2":
                from weatherbrief.fetch.grib.icon_eu_fetch import ICON_EU
                logger.warning(
                    "ICON-D2 enrichment produced nothing; falling back to ICON-EU",
                )
                eu_ctx, eu_skip = _prepare_icon_eu(
                    cross_sections, route_points, departure_time,
                    data_dir=data_dir, flight_duration_hours=flight_duration_hours,
                    as_of_time=as_of_time, force_variant=ICON_EU,
                )
                if eu_ctx is not None:
                    if progress_callback is not None:
                        progress_callback(
                            "grib_enrichment", eu_ctx.variant.slug.upper(),
                        )
                    _prefetch_icon_eu_data(eu_ctx)
                    icon_ts, icon_skip = _decode_and_merge_icon_eu(
                        eu_ctx, cross_sections, all_forecasts, route_points,
                    )
                    active_icon_variant = eu_ctx.variant
                elif eu_skip is not None:
                    icon_skip = eu_skip
        else:
            icon_ts, icon_skip = None, icon_prepare_skip

    # AROME decode after ICON: sequential for the same memory reason. It
    # reads its group files one message at a time, so its own peak is small.
    arome_ts: int | None = None
    arome_skip: str | None = arome_prepare_skip
    with _grib_time("phase2_arome_decode"):
        if arome_ctx is not None:
            if progress_callback is not None:
                progress_callback("grib_enrichment", model_short_label(ModelSource.METEOFRANCE.value))
            try:
                arome_ts, arome_skip = _decode_and_merge_arome(
                    arome_ctx, cross_sections, all_forecasts, route_points,
                )
            except Exception:
                logger.warning("AROME enrichment failed", exc_info=True)
                arome_ts, arome_skip = None, "no_data"
    timer.rss_mark("after_phase2")

    if gfs_ts is not None:
        grib_init_times["gfs"] = gfs_ts
        # The gfs slot may have been upgraded in place to HRRR (issue #457) —
        # record the source actually used so the freshness bar can badge it.
        grib_sources["gfs"] = gfs_source or "gfs:noaa"
    if icon_ts is not None:
        grib_init_times["icon"] = icon_ts
        if active_icon_variant is not None:
            grib_sources["icon"] = active_icon_variant.source_key
    elif icon_skip is not None:
        grib_skip_reasons["icon"] = icon_skip
    if arome_ts is not None:
        from weatherbrief.fetch.grib.arome_fetch import AROME
        grib_init_times[ModelSource.METEOFRANCE.value] = arome_ts
        grib_sources[ModelSource.METEOFRANCE.value] = AROME.source_key
    elif arome_skip is not None:
        grib_skip_reasons[ModelSource.METEOFRANCE.value] = arome_skip

    # Time-axis fill of all GRIB-enriched fields onto interpolated hours.
    # When the GFS init is known, the cloud-diag pass uses window-midpoint
    # interpolation for low/mid/high cover (issue #148 — averaged-window
    # phantom-layer fix) and the gate drops layers unsupported by RH or
    # condensate. Both are no-ops in the GFS=None fallback.
    #
    # When the gfs slot was sourced from HRRR (#457), NONE of the GFS
    # averaged-window machinery may run: every HRRR field is instantaneous
    # ("6 hour fcst", never "0-6 hour ave"), so window-midpoint resampling
    # would mis-place values and the RH/condensate gate's premise (averaged
    # phantom layers) doesn't exist. Passing gfs_init=None routes the GFS
    # sections onto the plain forward-fill semantics — with HRRR's hourly
    # output the time-fill gap is minimal anyway — and the replaced soundings
    # ride the model-agnostic pressure-level linear interp.
    hrrr_used = grib_sources.get("gfs") == "hrrr:noaa"
    gfs_init_dt: datetime | None = None
    if gfs_ts is not None and not hrrr_used:
        gfs_init_dt = datetime.fromtimestamp(gfs_ts, tz=timezone.utc)
    with _grib_time("propagate_all"):
        from weatherbrief.fetch.grib.fill import (
            apply_gfs_rh_condensate_gate,
            propagate_all,
        )
        propagate_all(cross_sections, all_forecasts, gfs_init=gfs_init_dt)
        if not hrrr_used:
            apply_gfs_rh_condensate_gate(cross_sections, all_forecasts)

    timer.rss_mark("enrich_end")
    return grib_init_times, grib_skip_reasons, grib_sources


# ---------------------------------------------------------------------------
# ECMWF GRIB enrichment (local disk)
# ---------------------------------------------------------------------------


def _enrich_ecmwf(
    cross_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    departure_time: datetime,
    *,
    flight_duration_hours: float = 0.0,
    as_of_time: datetime | None = None,
    ecmwf_data_dir: Path | None = None,
) -> int | None:
    """Enrich ECMWF cross-sections with GRIB pressure-level and surface data.

    Reads ECMWF GRIB files from the ECPDS delivery directory. Uses
    ``ecmwf_data_dir`` if provided, otherwise falls back to the
    ``ECMWF_GRIB_DIR`` env var (separate from the shared ``data_dir``
    because ECMWF data is delivered to its own volume).

    Returns:
        GRIB init Unix timestamp, or None if no ECMWF data found.
    """
    with _grib_time("ecmwf_total"):
        return _enrich_ecmwf_inner(
            cross_sections, all_forecasts, route_points,
            departure_time,
            flight_duration_hours=flight_duration_hours,
            as_of_time=as_of_time,
            ecmwf_data_dir=ecmwf_data_dir,
        )


def _enrich_ecmwf_inner(
    cross_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    departure_time: datetime,
    *,
    flight_duration_hours: float = 0.0,
    as_of_time: datetime | None = None,
    ecmwf_data_dir: Path | None = None,
) -> int | None:
    from weatherbrief.fetch.grib.decode import (
        build_ecmwf_cloud_diagnostics,
        build_ecmwf_surface_snapshot,
    )
    from weatherbrief.fetch.grib.ecmwf_fetch import (
        ecmwf_grib_dir,
        find_best_ecmwf_run,
        scan_ecmwf_files,
    )

    # Only enrich ECMWF model cross-sections
    ecmwf_sections = [cs for cs in cross_sections if cs.model == ModelSource.ECMWF]
    if not ecmwf_sections:
        return None

    grib_dir = ecmwf_data_dir or ecmwf_grib_dir()
    with _grib_time("ecmwf_scan"):
        all_files = scan_ecmwf_files(grib_dir)
    if not all_files:
        logger.info("No ECMWF GRIB data available in %s", grib_dir)
        return None

    # Filter to runs initialized before as_of_time (replay/backtest support)
    if as_of_time is not None:
        all_files = [f for f in all_files if f.base_time <= as_of_time]
        if not all_files:
            logger.info("No ECMWF GRIB runs before as_of_time=%s", as_of_time)
            return None

    # Pick the best run — prefers latest, but falls back to an earlier
    # run with a longer observed horizon when the latest can't cover the
    # full flight window (e.g. a 06/18z short-cutoff run vs an earlier 00/12z).
    flight_end = departure_time + timedelta(hours=max(flight_duration_hours, 1))
    run_files = find_best_ecmwf_run(
        all_files, cover_until=flight_end, data_dir=grib_dir,
    )
    if not run_files:
        logger.info("ECMWF GRIB: no suitable run found")
        return None
    latest_bt = run_files[0].base_time

    # Group files by step_hours, separate a1 (surface) and a2 (pressure)
    files_by_step: dict[int, dict[str, Path]] = {}
    for f in run_files:
        part = "a2" if f.is_pressure_level else "a1" if f.is_surface else None
        if part is not None:
            files_by_step.setdefault(f.step_hours, {})[part] = f.path

    # Compute which forecast steps cover the flight window
    flight_start = departure_time
    flight_end = departure_time + timedelta(hours=max(flight_duration_hours, 1))

    point_lats = [rp.lat for rp in route_points]
    point_lons = [rp.lon for rp in route_points]

    # State for step-difference of accumulated surface fields (tp, sf, conv
    # precip cp) across consecutive a1 files. None = no prior step for that point.
    n_points = len(route_points)
    prev_tp_per_point: list[float | None] = [None] * n_points
    prev_fzra_per_point: list[float | None] = [None] * n_points
    prev_sf_per_point: list[float | None] = [None] * n_points
    prev_cp_per_point: list[float | None] = [None] * n_points  # conv precip (#283)
    prev_a1_valid_utc: datetime | None = None
    # Model orography per point (m MSL), needed to bring ECMWF's AGL freezing
    # level onto the MSL datum every other source uses (#487). Terrain does
    # not change between steps, so it is computed once and reused.
    orography_per_point: list[float | None] = [None] * n_points

    # Filter steps to the flight window (with margin) up-front so we can
    # fan out all decodes in parallel before merging.
    #
    # The margin alone is NOT sufficient to bracket the window, because ECMWF
    # cadence is not uniform: hourly to +90h, 3-hourly to +144h, then 6-hourly
    # to +168h at 00/12z. A flight at +154h with a fixed 3 h margin kept only
    # step 156 — step 150 fell outside `start - 3h` — leaving instantaneous
    # fields with a single anchor (no interpolation) and accumulated fields
    # with no predecessor to de-accumulate against (issue #483).
    #
    # So take the margin window UNION the immediate bracketing steps: the last
    # step at or before the start and the first at or after the end. That is
    # cadence-independent and self-maintaining if ECMWF changes its schedule
    # again. At hourly/3-hourly cadence the brackets already fall inside the
    # margin, so this adds nothing and behaviour is unchanged.
    all_steps = [
        (step_hours, parts, latest_bt + timedelta(hours=step_hours))
        for step_hours, parts in sorted(files_by_step.items())
    ]
    window_steps = _select_ecmwf_window_steps(
        all_steps, flight_start, flight_end, ECMWF_FLIGHT_WINDOW_MARGIN,
    )

    # Build the parallel job batch: one a2 (pressure) and/or one a1 (surface)
    # decode per step. Each step's two decodes are independent of each other,
    # and steps are independent of each other — fan the whole batch out so the
    # decode pool's workers actually parallelise (issue #133).
    job_keys: list[tuple[str, int]] = []  # ("a1"|"a2", step_hours)
    job_list: list[tuple[str, tuple]] = []
    # Corridor cloud (#1131): the a2 decode also reads cc across the track.
    corridor = _corridor_for(route_points)
    for step_hours, parts, _ in window_steps:
        if "a2" in parts:
            job_keys.append(("a2", step_hours))
            if corridor is not None:
                job_list.append((
                    "decode_ecmwf_pressure_corridor",
                    (str(parts["a2"]), point_lats, point_lons,
                     list(corridor.geometry.latitudes), list(corridor.geometry.longitudes),
                     corridor.geometry.samples_per_point),
                ))
            else:
                job_list.append((
                    "decode_ecmwf_pressure",
                    (str(parts["a2"]), point_lats, point_lons),
                ))
        if "a1" in parts:
            job_keys.append(("a1", step_hours))
            job_list.append((
                "decode_ecmwf_surface",
                (str(parts["a1"]), point_lats, point_lons),
            ))

    if job_list:
        with _grib_time("ecmwf_decode_parallel"):
            raw_results = _dispatch_decode_parallel(job_list)
    else:
        raw_results = []

    a2_results: dict[int, tuple[list[dict[int, dict[str, float]]], list[bool]]] = {}
    a1_results: dict[int, tuple[list[dict[str, float]], list[bool]]] = {}
    a2_corridor: dict[int, Any] = {}
    for (kind, step_hours), result in zip(job_keys, raw_results):
        if kind == "a2":
            if corridor is not None:
                pl_data_c, pl_cov_c, a2_corridor[step_hours] = result
                result = (pl_data_c, pl_cov_c)
            a2_results[step_hours] = result
        else:
            a1_results[step_hours] = result
    if corridor is not None:
        for step_hours, _, valid_time in window_steps:
            corridor.add("ecmwf", "ecmwf", valid_time, a2_corridor.get(step_hours))

    enriched_steps = 0
    for step_hours, parts, valid_time in window_steps:
        # Pressure levels (a2) — merge in step order. ``pop`` drops the
        # decoded data from the dict immediately so each step's RSS is
        # reclaimable during the rest of the merge loop, mirroring the
        # per-fhour cleanup in the ICON path. Without this, all decoded
        # steps stay resident until function exit.
        if step_hours in a2_results:
            with _grib_time("ecmwf_a2_merge"):
                pl_data, pl_covered = a2_results.pop(step_hours)
                # Only merge covered points — set uncovered to empty
                for i, cov in enumerate(pl_covered):
                    if not cov:
                        pl_data[i] = {}

                replaced = _replace_pressure_levels_from_grib(
                    ecmwf_sections, all_forecasts, route_points,
                    pl_data, valid_utc=valid_time,
                )
                if replaced > 0:
                    enriched_steps += 1
                del pl_data, pl_covered

        # Surface diagnostics (a1) — must run in step order so the
        # accumulated-precip step-difference state propagates correctly.
        if step_hours in a1_results:
            with _grib_time("ecmwf_a1_merge"):
                sfc_data, sfc_covered = a1_results.pop(step_hours)
                # Orography first: the a2 merge above has just written this
                # step's real `gh` column onto the same hourlies, so
                # z(surface_pressure) is readable now (#487).
                _fill_ecmwf_orography(
                    orography_per_point, ecmwf_sections,
                    sfc_data, sfc_covered, valid_time,
                )
                diagnostics = [
                    build_ecmwf_cloud_diagnostics(
                        raw, terrain_elevation_m=orography_per_point[i],
                    ) if cov else None
                    for i, (raw, cov) in enumerate(zip(sfc_data, sfc_covered))
                ]
                # Convective precip rate (#283): cp is accumulated since init, so
                # difference it against the previous a1 step (mind the variable
                # step cadence) and inject the mm/h rate onto the just-built
                # diagnostics so it rides the same forward-fill / spatial-interp
                # path as the rest of the cloud diagnostics.
                cp_window_h: float | None = None
                if prev_a1_valid_utc is not None:
                    _dh = (valid_time - prev_a1_valid_utc).total_seconds() / 3600.0
                    if _dh > 0:
                        cp_window_h = _dh
                if cp_window_h is not None:
                    # diagnostics, sfc_data and prev_cp_per_point are all sized to
                    # n_points (route_points), so index alignment is guaranteed —
                    # the real per-point guard is the cov/raw/diag_i check below.
                    for i, (raw, cov) in enumerate(zip(sfc_data, sfc_covered)):
                        diag_i = diagnostics[i]
                        if not cov or not raw or diag_i is None:
                            continue
                        cp = raw.get("conv_precip_m")
                        pcp = prev_cp_per_point[i]
                        if cp is not None and pcp is not None:
                            # Reconstruct rather than mutate in place so the
                            # immutability contract of NWPCloudDiagnostics holds
                            # even if it is ever frozen (review #284).
                            diagnostics[i] = diag_i.model_copy(
                                update={
                                    "convective_precip_mm_h":
                                        max(0.0, (cp - pcp) / cp_window_h) * 1000.0
                                }
                            )
                _apply_cloud_diagnostics_to_sections(
                    ecmwf_sections, all_forecasts, route_points,
                    diagnostics, "ecmwf", valid_utc=valid_time,
                )
                # Surface scalars (T/dewpoint, wind/gust, vis, CAPE, MSLP, precip,
                # snow) onto HourlyForecast. Coupled with cloud-diag application —
                # both run together at the same valid_utc so that the forward-fill
                # in fill.py can use ``nwp_cloud_diagnostics is not None`` as the
                # GRIB-anchor detector.
                _apply_ecmwf_surface_to_hourly(
                    ecmwf_sections, all_forecasts, route_points,
                    sfc_data, sfc_covered,
                    valid_utc=valid_time,
                    prev_valid_utc=prev_a1_valid_utc,
                    prev_tp_per_point=prev_tp_per_point,
                    prev_sf_per_point=prev_sf_per_point,
                    prev_cp_per_point=prev_cp_per_point,
                    prev_fzra_per_point=prev_fzra_per_point,
                )
                # Carry this step's cumulative values forward as the next
                # step's predecessors.
                _advance_ecmwf_accumulators(
                    sfc_data, sfc_covered, n_points,
                    prev_tp_per_point=prev_tp_per_point,
                    prev_sf_per_point=prev_sf_per_point,
                    prev_cp_per_point=prev_cp_per_point,
                    prev_fzra_per_point=prev_fzra_per_point,
                )
                prev_a1_valid_utc = valid_time
                del sfc_data, sfc_covered, diagnostics
    _grib_gc("ecmwf")

    if enriched_steps > 0:
        logger.info(
            "ECMWF GRIB full sounding replacement applied (%d steps, base %s)",
            enriched_steps, latest_bt.isoformat(),
        )
        return int(latest_bt.timestamp())

    logger.info("ECMWF GRIB: no matching steps for flight window")
    return None


# ---------------------------------------------------------------------------
# GFS enrichment
# ---------------------------------------------------------------------------


def _enrich_gfs(
    cross_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    departure_time: datetime,
    *,
    data_dir: Path,
    flight_duration_hours: float = 0.0,
    as_of_time: datetime | None = None,
    grib_built: bool = False,
) -> tuple[int | None, str | None]:
    """Enrich the gfs slot — from HRRR when the route/window qualify, else GFS.

    Returns ``(grib_init_ts, source_key)``: the GRIB init Unix timestamp and
    the freshness source key actually used (``"hrrr:noaa"`` / ``"gfs:noaa"``),
    or ``(None, None)`` if enrichment was skipped.
    """
    with _grib_time("gfs_total"):
        return _enrich_gfs_inner(
            cross_sections, all_forecasts, route_points,
            departure_time, data_dir=data_dir,
            flight_duration_hours=flight_duration_hours,
            as_of_time=as_of_time,
            grib_built=grib_built,
        )


def _enrich_gfs_inner(
    cross_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    departure_time: datetime,
    *,
    data_dir: Path,
    flight_duration_hours: float = 0.0,
    as_of_time: datetime | None = None,
    grib_built: bool = False,
) -> tuple[int | None, str | None]:
    from weatherbrief.fetch.grib.grib_fetch import compute_flight_window_hours

    gfs_sections = [cs for cs in cross_sections if cs.model == ModelSource.GFS]
    if not gfs_sections:
        logger.info("No GFS cross-sections to enrich")
        return None, None

    session = _grib_session()

    # A GRIB-primary slot (#913) is told by the fetch gate (``grib_built``),
    # never inferred from the data: an Open-Meteo slot with a few empty hours
    # must keep its HRRR upgrade and CLWMR patch. The gate kept HRRR routes
    # off the GRIB-primary path, so HRRR (which keeps Open-Meteo's surface)
    # never runs on a skeleton.

    # HRRR short-range upgrade (issue #457): when the whole route fits the
    # HRRR CONUS domain AND a run's horizon covers the flight window, the gfs
    # slot is sourced from HRRR (3 km, convection-allowing) as a FULL sounding
    # replacement instead of the GFS patch. All-or-nothing: any gate failure
    # or a completely-failed HRRR enrichment falls back to plain GFS for the
    # whole slot — never a mixed HRRR/GFS briefing.
    if grib_built:
        logger.info("GFS slot built from GRIB (#913): HRRR upgrade not tried")
    else:
        hrrr_ts = _try_enrich_gfs_from_hrrr(
            gfs_sections, all_forecasts, route_points, departure_time,
            data_dir=data_dir, flight_duration_hours=flight_duration_hours,
            as_of_time=as_of_time, session=session,
        )
        if hrrr_ts is not None:
            return hrrr_ts, "hrrr:noaa"

    with _grib_time("gfs_find_run"):
        run_info = find_latest_run(departure_time, session=session, as_of_time=as_of_time)
    if run_info is None:
        logger.warning("No GFS model run found for enrichment")
        return None, None

    init_date, init_hour = run_info
    forecast_hours = compute_flight_window_hours(
        init_date, init_hour, departure_time, flight_duration_hours,
    )

    # Pinned from the first download to the last decode, as for HRRR (PR #508
    # r4): the GRIB-primary sounding (#913) takes long enough that another
    # briefing's purge could otherwise remove this run under it.
    run_dir = cache_dir_for_run(data_dir, init_date, init_hour, model="gfs")
    with pin_run_dir(run_dir):
        purge_old_runs(data_dir, model="gfs")
        return _enrich_gfs_run(
            gfs_sections, all_forecasts, route_points,
            init_date, init_hour, forecast_hours,
            run_dir=run_dir, session=session, grib_built=grib_built,
        )


def _enrich_gfs_run(
    gfs_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    init_date: str,
    init_hour: int,
    forecast_hours: list[int],
    *,
    run_dir: Path,
    session: requests.Session,
    grib_built: bool,
) -> tuple[int | None, str | None]:
    """Body of :func:`_enrich_gfs_inner` once the run is chosen and pinned."""

    point_lats = [rp.lat for rp in route_points]
    point_lons = [rp.lon for rp in route_points]

    # Fetch .idx text (shared by both enrichment paths)
    with _grib_time("gfs_idx_fetch"):
        idx_by_fhour: dict[int, str] = {}
        for fhour in forecast_hours:
            try:
                idx_by_fhour[fhour] = fetch_idx(init_date, init_hour, fhour, session=session)
            except Exception:
                logger.warning("Failed to fetch .idx for f%03d", fhour, exc_info=True)

    if not idx_by_fhour:
        logger.warning("No .idx files retrieved for enrichment")
        return None, None

    # GRIB-primary (#913): hours where some point has no sounding get the
    # full GFS column and surface from GRIB (written only where empty); hours
    # where some point has an Open-Meteo sounding keep the CLMR/ICMR patch
    # exactly as before. A mixed hour (points that fell back to Open-Meteo,
    # then a time-scan re-enrichment) gets both. On an Open-Meteo slot every
    # hour is patched, on a fresh skeleton none.
    full_hours = _gfs_hours_without_sounding(
        gfs_sections, init_date, init_hour, forecast_hours,
    ) if grib_built else []
    patch_hours = [
        f for f in forecast_hours
        if f not in full_hours
        or _gfs_hour_has_sounding(gfs_sections, init_date, init_hour, f)
    ]

    # Run the enrichment paths in parallel — they write to different fields
    # (CLWMR/ICMR on PressureLevelData vs nwp_cloud_diagnostics on
    # HourlyForecast; the GRIB-primary sounding replaces only the levels of
    # hours that have none, and its surface fills empty fields only).
    # Use _submit_with_context so per-fhour _grib_time(...) calls in the inner
    # workers see the same _GRIB_TIMER as the outer enrich_forecasts call.
    with _grib_time("gfs_workers"):
        with ThreadPoolExecutor(max_workers=3) as pool:
            if patch_hours:
                _submit_with_context(
                    pool, _enrich_clwmr_icmr,
                    gfs_sections, all_forecasts, route_points,
                    init_date, init_hour, patch_hours,
                    run_dir, idx_by_fhour, point_lats, point_lons, session,
                )
            _submit_with_context(
                pool, _enrich_cloud_diagnostics,
                gfs_sections, all_forecasts, route_points,
                init_date, init_hour, forecast_hours,
                run_dir, idx_by_fhour, point_lats, point_lons, session,
            )
            if full_hours:
                _submit_with_context(
                    pool, _enrich_gfs_from_grib,
                    gfs_sections, all_forecasts, route_points,
                    init_date, init_hour, full_hours,
                    run_dir, idx_by_fhour, point_lats, point_lons, session,
                )
            # ThreadPoolExecutor.__exit__ waits for all futures to complete

    return _run_info_to_timestamp(init_date, init_hour), "gfs:noaa"


def _try_enrich_gfs_from_hrrr(
    gfs_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    departure_time: datetime,
    *,
    data_dir: Path,
    flight_duration_hours: float,
    as_of_time: datetime | None,
    session: requests.Session,
) -> int | None:
    """Gate + run the HRRR upgrade for the gfs slot (issue #457).

    Returns the HRRR init timestamp when the gate passes AND at least one
    forecast hour was actually merged; None means "use plain GFS". A partial
    HRRR success (some hours merged) counts as success — the normal time and
    spatial fills cover the gaps, same rule as the ICON-D2 slot (#456) — so
    the slot is never left half-HRRR-half-GFS by a late fallback.
    """
    from weatherbrief.fetch.grib.hrrr_fetch import (
        find_latest_hrrr_run,
        hrrr_enabled,
        route_in_hrrr_domain,
    )

    # Kill switch (``WB_HRRR_ENABLED=false``) — forces the plain-GFS path for a
    # route that would otherwise qualify. Same shape as
    # WB_GRIB_PRECACHE_ENABLED. Exists so the HRRR-vs-plain-GFS difference can
    # be measured A/B on one route, and so an S3-side problem can be routed
    # around without a deploy. Read per call, not cached at import.
    if not hrrr_enabled():
        logger.info("HRRR disabled via WB_HRRR_ENABLED; using GFS")
        return None

    try:
        if not route_in_hrrr_domain(route_points):
            return None
    except Exception:
        logger.warning("HRRR domain check failed; using GFS", exc_info=True)
        return None

    cover_until = departure_time + timedelta(hours=flight_duration_hours)
    try:
        with _grib_time("hrrr_find_run"):
            run_info = find_latest_hrrr_run(
                departure_time, session=session, as_of_time=as_of_time,
                cover_until=cover_until,
            )
    except Exception:
        logger.warning("HRRR run discovery failed; using GFS", exc_info=True)
        return None
    if run_info is None:
        # The run-finder returns None both when the window is past every
        # cycle's horizon and when a run should exist but the probe failed —
        # classify deterministically so an S3 outage doesn't masquerade as
        # the expected out-of-range skip (PR #508 review).
        from weatherbrief.fetch.grib.hrrr_fetch import hrrr_window_out_of_range

        if hrrr_window_out_of_range(
            departure_time, flight_duration_hours, as_of_time,
        ):
            logger.info(
                "Flight window beyond HRRR horizon; using GFS",
            )
        else:
            logger.warning(
                "Route in HRRR domain and window within horizon, but no "
                "published run found (probe failure?); using GFS",
            )
        return None

    try:
        return _enrich_gfs_from_hrrr(
            gfs_sections, all_forecasts, route_points, departure_time,
            data_dir=data_dir, flight_duration_hours=flight_duration_hours,
            run_info=run_info, session=session,
        )
    except Exception:
        # Structurally reachable only with the sections un-mutated: the STAGE
        # phase never touches them, and the COMMIT phase catches its own
        # failures and rolls the pack back before returning None (#508 r5) —
        # so this handler only ever sees pre-mutation setup errors, and the
        # plain-GFS fallback below is always clean.
        logger.warning("HRRR enrichment failed; falling back to GFS", exc_info=True)
        return None


def _enrich_gfs_from_hrrr(
    gfs_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    departure_time: datetime,
    *,
    data_dir: Path,
    flight_duration_hours: float,
    run_info: tuple[str, int],
    session: requests.Session,
) -> int | None:
    """Full-sounding replacement of the gfs slot from HRRR (issue #457).

    Follows the ECMWF replacement pattern (`_replace_pressure_levels_from_grib`)
    rather than the GFS patch: the entire ``pressure_levels`` list is rebuilt
    from HRRR's 25-hPa levels (T, Td direct, RH, wind → kt with grid→earth
    rotation, VVEL already Pa/s, HGT direct), and instantaneous cloud
    diagnostics + mixed-layer CAPE/CIN are attached per hour.

    Forecast hours run sequentially (download → pool decode → validate → gc),
    mirroring ``_enrich_clwmr_icmr``: one HRRR fhour decode transiently holds
    ~2× a full-CONUS field per variable, so fanning hours out in parallel
    would multiply peak worker RSS for little wall-clock gain against the
    download-dominated total.

    **Staged commit — the slot is all-or-nothing (PR #508 review 2).** Every
    requested hour is fetched, decoded and validated BEFORE anything is
    written; a single unusable hour returns None and the caller keeps plain
    GFS. Three guarantees follow:

    - *Slot-level, not hour-level.* Partial success used to keep HRRR
      provenance (the #456 rule, inherited from ICON-D2), but the
      pressure-level fill only rebuilds gap hours strictly BETWEEN two
      anchors — hours outside the merged span kept their GFS sounding, and
      ``_fill_clw_hourly`` could forward-fill HRRR condensate onto a GFS
      level. The pack was badged "GFS (HRRR)" over a mixed column. HRRR is a
      genuinely different model (WRF-ARW vs FV3), so the ICON-D2 precedent
      does not carry.
    - *Spatially all-or-nothing.* An hour whose decode covers only SOME route
      points fails the slot. Inside the domain gate this shouldn't happen; it
      guards the gate's pinned grid constants drifting from the real grid.
    - *Structurally complete.* Every level of every column must carry
      temperature, wind, height, humidity and microphysics — a truncated
      artifact decodes to heights-and-nothing-else, and those levels would
      otherwise replace a complete GFS sounding and stay cached.

    Cloud diagnostics remain subordinate throughout: they are optional, so a
    diagnostics failure costs cover/CAPE for that hour, never the slot.
    """
    from weatherbrief.fetch.grib.hrrr_fetch import (
        compute_hrrr_flight_window_hours,
    )

    init_date, init_hour = run_info
    forecast_hours = compute_hrrr_flight_window_hours(
        init_date, init_hour, departure_time, flight_duration_hours,
    )

    # Pin THIS caller's run for the whole stage+commit span, then purge. The
    # pin registry — not a per-call protect argument — is what closes the
    # cross-caller race: during an extended-cycle transition, briefing A can
    # still be decoding the previous run while briefing B (here) selects the
    # fresh successor and purges; A's pin keeps A's directory alive through
    # B's purge, and vice versa. (PR #508 review round 4)
    run_dir = cache_dir_for_run(data_dir, init_date, init_hour, model="hrrr")
    with pin_run_dir(run_dir):
        return _enrich_gfs_from_hrrr_pinned(
            gfs_sections, all_forecasts, route_points,
            init_date, init_hour, forecast_hours,
            data_dir=data_dir, run_dir=run_dir, session=session,
        )


def _enrich_gfs_from_hrrr_pinned(
    gfs_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    init_date: str,
    init_hour: int,
    forecast_hours: list[int],
    *,
    data_dir: Path,
    run_dir: Path,
    session: requests.Session,
) -> int | None:
    """Body of :func:`_enrich_gfs_from_hrrr`, run with ``run_dir`` pinned."""
    purge_old_runs(data_dir, model="hrrr")

    # ---- Phase 1: STAGE. Fetch, decode and validate every requested hour
    # without touching the sections. Nothing here can mutate the pack, so any
    # failure is a clean fall-through to plain GFS. (PR #508 review)
    #
    # Slot-level all-or-nothing is the contract this PR advertises, and it
    # cannot be enforced hour-by-hour: `enriched_hours > 0` flipped provenance
    # to HRRR as soon as ONE hour merged, while the pressure-level fill only
    # rebuilds gap hours strictly BETWEEN two anchors — so hours outside the
    # merged span kept their GFS sounding and `_fill_clw_hourly` could even
    # forward-fill HRRR condensate onto a GFS level. The pack was then badged
    # "GFS (HRRR)" over a genuinely mixed column.
    #
    # Staging is cheap: what is retained per hour is the decoded PER-POINT
    # pressure column (~40 levels x ~10 floats x n_points, well under a MB),
    # not the ~190 MB GRIB, which is decoded and released one hour at a time.
    staged: list[tuple[int, datetime, list, list | None]] = []
    try:
        for fhour in forecast_hours:
            staged.append(
                _stage_one_hrrr_hour(
                    route_points, init_date, init_hour, fhour,
                    run_dir=run_dir, session=session,
                )
            )
            _grib_gc("hrrr_stage_hour")
    except Exception as exc:
        logger.warning(
            "HRRR hour f%s unusable (%s); falling back to GFS for the whole "
            "slot — a partial HRRR window would be badged as a full one",
            forecast_hours[len(staged)] if len(staged) < len(forecast_hours) else "?",
            exc,
        )
        return None
    finally:
        _grib_gc("hrrr_stage_end")

    if not staged:
        logger.warning("HRRR produced no enrichment; falling back to GFS")
        return None

    # ---- Phase 2: COMMIT. Every hour validated, so the mutations below are
    # expected to succeed — but "expected" is not a guarantee, and a raise
    # partway through this loop would leave some hours HRRR-replaced while
    # the caller's blanket handler fell back to plain GFS over them, badged
    # gfs:noaa: the exact mixed-provenance failure staging exists to prevent,
    # just relocated (PR #508 round 5). So the loop is bracketed by an exact
    # rollback journal: a snapshot of every field the commit writes, for
    # every hourly in the gfs slot — whole-reference swaps, so the journal
    # holds references, not copies. On any failure the pack is restored
    # byte-for-byte and the clean GFS fallback proceeds.
    journal = [
        (h, h.nwp_state_snapshot())
        for h in _iter_gfs_slot_hourlies(gfs_sections, all_forecasts)
    ]
    merged_hours = 0
    try:
        for fhour, valid_utc, decoded_points, diagnostics in staged:
            replaced = _replace_pressure_levels_from_grib(
                gfs_sections, all_forecasts, route_points,
                decoded_points, valid_utc=valid_utc,
                model_source=ModelSource.GFS,
            )
            if replaced == 0:
                # No hourly entry carries this valid time. Not a data failure —
                # the window builder can legitimately offer an hour outside the
                # forecast grid — but the diagnostics must not land alone.
                continue
            merged_hours += 1
            if diagnostics is not None:
                _apply_cloud_diagnostics_to_sections(
                    gfs_sections, all_forecasts, route_points,
                    diagnostics, "gfs", valid_utc=valid_utc,
                )
    except Exception:
        for h, snap in journal:
            h.restore_nwp_state(snap)
        logger.warning(
            "HRRR commit failed after %d merged hour(s); rolled back %d "
            "hourlies and falling back to GFS", merged_hours, len(journal),
            exc_info=True,
        )
        return None
    finally:
        staged.clear()
        _grib_gc("hrrr_commit")

    if merged_hours == 0:
        logger.warning(
            "HRRR staged %d hour(s) but none matched a forecast hour; "
            "falling back to GFS", len(forecast_hours),
        )
        return None

    logger.info(
        "HRRR full sounding replacement applied to gfs slot "
        "(%d/%d hours, run %s %02dz)",
        merged_hours, len(forecast_hours), init_date, init_hour,
    )
    return _run_info_to_timestamp(init_date, init_hour)


def _iter_gfs_slot_hourlies(
    gfs_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
):
    """Every HourlyForecast the HRRR commit could touch — the rollback scope."""
    for cs in gfs_sections:
        for wf in cs.point_forecasts:
            yield from wf.hourly
    for wf in all_forecasts:
        if wf.model == ModelSource.GFS:
            yield from wf.hourly


def _download_hrrr_sounding(
    init_date: str,
    init_hour: int,
    fhour: int,
    idx_text: str,
    *,
    run_dir: Path,
    session: requests.Session,
) -> None:
    """Download the HRRR sounding artifact for ``fhour`` into the cache.

    Raises :class:`HrrrIncompleteArtifact` when the ``.idx`` plan is
    deficient or no complete cache entry was committed. Shared by the
    briefing's staging and the flight warm (#929).
    """
    from weatherbrief.fetch.grib.hrrr_fetch import (
        HrrrIncompleteArtifact,
        fetch_hrrr_ranges_to_cache,
        plan_hrrr_sounding_byte_ranges,
        validate_hrrr_sounding_plan,
    )

    ranges = plan_hrrr_sounding_byte_ranges(idx_text)
    validate_hrrr_sounding_plan(ranges)
    with _grib_time("hrrr_sounding_download"):
        ok = fetch_hrrr_ranges_to_cache(
            init_date, init_hour, fhour, ranges, run_dir,
            cache_key(fhour, "HRRR_SOUNDING"),
            session=session, label="sounding",
        )
    if not ok:
        raise HrrrIncompleteArtifact(
            f"HRRR sounding f{fhour:02d} did not commit a cache entry"
        )


def _download_hrrr_cloud_diag(
    init_date: str,
    init_hour: int,
    fhour: int,
    idx_text: str,
    *,
    run_dir: Path,
    session: requests.Session,
) -> None:
    """Download the optional HRRR cloud-diagnostics artifact for ``fhour``."""
    from weatherbrief.fetch.grib.hrrr_fetch import (
        fetch_hrrr_ranges_to_cache,
        plan_hrrr_cloud_diag_byte_ranges,
    )

    diag_ranges = plan_hrrr_cloud_diag_byte_ranges(idx_text)
    if diag_ranges:
        with _grib_time("hrrr_cloud_diag_download"):
            fetch_hrrr_ranges_to_cache(
                init_date, init_hour, fhour, diag_ranges, run_dir,
                cache_key(fhour, "HRRR_CLOUD_DIAG"),
                session=session, label="cloud diag",
            )


def _stage_one_hrrr_hour(
    route_points: list[RoutePoint],
    init_date: str,
    init_hour: int,
    fhour: int,
    *,
    run_dir: Path,
    session: requests.Session,
) -> tuple[int, datetime, list, list | None]:
    """Fetch, decode and VALIDATE one HRRR hour. Mutates nothing.

    Returns ``(fhour, valid_utc, decoded_points, diagnostics_or_None)`` for
    the caller to commit once every hour has passed, or raises
    :class:`HrrrIncompleteArtifact` (or any decode error) to fail the slot.

    Validation is three-stage, each catching what the next cannot:

    1. **Plan** — the ``.idx`` must offer every mandatory variable on every
       level it offers at all, checked before ~190 MB is transferred.
    2. **Download** — any failed byte range aborts the artifact rather than
       committing a truncated file that would then serve as a cache hit.
    3. **Decoded column** — every route point must yield a complete column.
       ``all(decoded_points)`` only proved the dicts were non-empty; a
       truncated artifact decodes to levels with heights and nothing else,
       and those would replace a complete GFS sounding.

    A cached artifact that fails (3) is deleted and re-fetched once: it is
    almost certainly a partial file committed before this validation existed,
    and it would otherwise poison every briefing for the TTL.

    The cloud diagnostics stay SUBORDINATE — they are optional, so their
    failure returns None for that slot rather than failing the hour.
    """
    from weatherbrief.fetch.grib.decode import build_hrrr_cloud_diagnostics
    from weatherbrief.fetch.grib.hrrr_fetch import (
        HrrrIncompleteArtifact,
        fetch_hrrr_idx,
        hrrr_column_incomplete_reason,
    )

    sounding_ck = cache_key(fhour, "HRRR_SOUNDING")
    diag_ck = cache_key(fhour, "HRRR_CLOUD_DIAG")
    point_lats = [rp.lat for rp in route_points]
    point_lons = [rp.lon for rp in route_points]
    valid_utc = _forecast_hour_to_utc(init_date, init_hour, fhour)

    # The .idx is fetched at most once per hour and shared by both artifacts
    # (the sounding may be cached while the diagnostics are not, or vice
    # versa, and the re-fetch path below reuses it a third time).
    idx_cache: list[str | None] = []

    def _idx() -> str:
        if not idx_cache:
            idx_cache.append(
                fetch_hrrr_idx(init_date, init_hour, fhour, session=session)
            )
        return idx_cache[0] or ""

    def _download_sounding() -> None:
        _download_hrrr_sounding(
            init_date, init_hour, fhour, _idx(), run_dir=run_dir, session=session,
        )

    if not is_cached(run_dir, sounding_ck):
        _download_sounding()

    def _decode_sounding() -> list:
        with _grib_time("hrrr_pressure_decode"):
            return _dispatch_decode(
                "decode_hrrr_pressure",
                str(run_dir / sounding_ck), point_lats, point_lons,
            )

    decoded_points = _decode_sounding()
    reason = _hrrr_decode_reason(decoded_points, route_points)
    if reason is not None:
        # Distrust the cached file before distrusting the domain gate: a
        # pre-validation partial artifact looks exactly like this.
        logger.warning(
            "HRRR f%02d cached sounding rejected (%s); re-fetching once",
            fhour, reason,
        )
        del decoded_points
        (run_dir / sounding_ck).unlink(missing_ok=True)
        _download_sounding()
        decoded_points = _decode_sounding()
        reason = _hrrr_decode_reason(decoded_points, route_points)
        if reason is not None:
            del decoded_points
            raise HrrrIncompleteArtifact(f"f{fhour:02d} sounding: {reason}")

    # Diagnostics are optional — a failure here costs cover/CAPE, not the
    # sounding, so it must not fail the slot.
    diagnostics: list | None = None
    try:
        if not is_cached(run_dir, diag_ck):
            _download_hrrr_cloud_diag(
                init_date, init_hour, fhour, _idx(), run_dir=run_dir, session=session,
            )
        if is_cached(run_dir, diag_ck):
            with _grib_time("hrrr_cloud_diag_decode"):
                diag_raw = _dispatch_decode(
                    "decode_hrrr_cloud_diag",
                    str(run_dir / diag_ck), point_lats, point_lons,
                )
            if diag_raw:
                diagnostics = [build_hrrr_cloud_diagnostics(raw) for raw in diag_raw]
            del diag_raw
    except Exception:
        logger.warning(
            "HRRR f%02d cloud diagnostics unavailable (sounding kept)", fhour,
            exc_info=True,
        )
        diagnostics = None

    return fhour, valid_utc, decoded_points, diagnostics


def _hrrr_decode_reason(
    decoded_points: list | None,
    route_points: list[RoutePoint],
) -> str | None:
    """Why a decoded HRRR hour is unusable, or None if every column is good.

    Spatially all-or-nothing: an empty dict means the grid didn't cover that
    point, which the domain gate should make impossible — but if the pinned
    gate constants ever drift from the real grid, failing here keeps the slot
    from going HRRR-at-some-points.
    """
    from weatherbrief.fetch.grib.hrrr_fetch import hrrr_column_incomplete_reason

    if not decoded_points:
        return "decode returned nothing"
    if len(decoded_points) < len(route_points) or not all(decoded_points):
        covered = sum(1 for d in decoded_points if d)
        return f"covered {covered}/{len(route_points)} route points"
    for i, point_data in enumerate(decoded_points):
        why = hrrr_column_incomplete_reason(point_data)
        if why is not None:
            return f"point {i}: {why}"
    return None


# ---------------------------------------------------------------------------
# GRIB-primary GFS slot (#913): full sounding + surface from pgrb2/pgrb2b
# ---------------------------------------------------------------------------

# One file per forecast hour each, route-independent like every GFS key.
# V2 (#411 step 3): the blob gained RWMR/SNMR/GRLE, so a V1 blob cached
# before the deploy must not stand in for the full set.
GFS_SOUNDING_CACHE_KEY = "GFS_SOUNDING_V2"
GFS_SURFACE_CACHE_KEY = "GFS_SURFACE_V1"

# The surface fields a GRIB-primary GFS step writes, into empty fields only.
_GFS_HOURLY_INSTANT_FIELDS: tuple[str, ...] = (
    "temperature_2m_c",
    "dewpoint_2m_c",
    "relative_humidity_2m_pct",
    "wind_speed_10m_kt",
    "wind_direction_10m_deg",
    "wind_gusts_10m_kt",
    "pressure_msl_hpa",
    "surface_pressure_hpa",
    "visibility_m",
    "freezing_level_m",
    "cape_jkg",
    "convective_inhibition_jkg",
    "lifted_index_raw",
    "cloud_cover_pct",
    "cloud_cover_low_pct",
    "cloud_cover_mid_pct",
    "cloud_cover_high_pct",
    # Categorical CFRZR / CICEP at the step (#411 step 3): recorded only.
    "cat_freezing_rain",
    "cat_ice_pellets",
)

# De-accumulated, spread as a per-hour rate over (prev, valid].
_GFS_HOURLY_RATE_FIELDS: tuple[str, ...] = (
    "precipitation_mm",
    "rain_mm",
    "showers_mm",
    "snowfall_cm",
)

# Decoded raw keys every sounding level needs (``gfs_idx.GFS_SOUNDING_MANDATORY``).
_GFS_REQUIRED_DECODED = (
    "raw_temperature_k", "raw_relative_humidity_pct",
    "raw_u_wind_m_s", "raw_v_wind_m_s", "geopotential_height_m",
)


# Concurrent per-hour GFS GRIB-primary downloads (sounding + surface blobs).
_GFS_DOWNLOAD_WORKERS = 4


def gfs_sounding_levels() -> list[int]:
    """The GRIB-primary GFS levels: the ones the Open-Meteo GFS slot carried.

    20 of the 28 are in pgrb2; 875, 825 … 525 hPa only in pgrb2b.
    """
    from weatherbrief.fetch.variables import MODEL_ENDPOINTS

    return sorted(MODEL_ENDPOINTS[ModelSource.GFS.value].pressure_levels, reverse=True)


def _gfs_previous_step(fhour: int) -> int | None:
    """The native GFS step before ``fhour`` (hourly to f120, 3-hourly after)."""
    if fhour <= 0:
        return None
    return fhour - 1 if fhour <= 120 else fhour - 3


def _gfs_hours_without_sounding(
    gfs_sections: list[RouteCrossSection],
    init_date: str,
    init_hour: int,
    forecast_hours: list[int],
) -> list[int]:
    """Forecast hours at which some gfs point has no sounding to patch."""
    out: list[int] = []
    for fhour in forecast_hours:
        valid_utc = _forecast_hour_to_utc(init_date, init_hour, fhour)
        if any(
            _matches_valid_time(h.time, valid_utc) and not h.pressure_levels
            for cs in gfs_sections for wf in cs.point_forecasts for h in wf.hourly
        ):
            out.append(fhour)
    return out


def _gfs_sounding_cache_key(
    fhour: int, levels: list[int], variables: frozenset[str] | None = None,
) -> str:
    """Cache key of a sounding blob; a level or variable subset gets its own file.

    The briefing needs all of ``gfs_sounding_levels()`` and
    ``GFS_SOUNDING_VARIABLES``, so a blob cached for a smaller set (map
    snapshots, #914) must never stand in for it.
    """
    from weatherbrief.fetch.grib.gfs_idx import GFS_SOUNDING_VARIABLES

    full_levels = sorted(levels) == sorted(gfs_sounding_levels())
    full_vars = variables is None or set(variables) == set(GFS_SOUNDING_VARIABLES)
    if full_levels and full_vars:
        return cache_key(fhour, GFS_SOUNDING_CACHE_KEY)
    suffix = "" if full_levels else f"_L{'-'.join(str(p) for p in sorted(levels))}"
    if not full_vars:
        suffix += f"_V{'-'.join(sorted(v.upper() for v in variables))}"
    return cache_key(fhour, f"{GFS_SOUNDING_CACHE_KEY}{suffix}")


def _gfs_hour_has_sounding(
    gfs_sections: list[RouteCrossSection],
    init_date: str,
    init_hour: int,
    fhour: int,
) -> bool:
    """True when some gfs point carries a sounding at ``fhour``."""
    valid_utc = _forecast_hour_to_utc(init_date, init_hour, fhour)
    return any(
        _matches_valid_time(h.time, valid_utc) and h.pressure_levels
        for cs in gfs_sections for wf in cs.point_forecasts for h in wf.hourly
    )


def _gfs_column_problem(
    point_data: dict[int, dict[str, float]], levels: list[int],
) -> str | None:
    """Why a decoded GFS column is not a full sounding, or None."""
    if not point_data:
        return "no levels decoded"
    for level in levels:
        fields = point_data.get(level) or {}
        missing = [k for k in _GFS_REQUIRED_DECODED if fields.get(k) is None]
        if missing:
            return f"{level}hPa missing {'+'.join(missing)}"
    return None


def _gfs_idx_for(
    init_date: str, init_hour: int, fhour: int,
    idx_by_fhour: dict[int, str], session: requests.Session,
    product: str = "pgrb2",
) -> str | None:
    if product == "pgrb2" and fhour in idx_by_fhour:
        return idx_by_fhour[fhour]
    try:
        return fetch_idx(init_date, init_hour, fhour, session=session, product=product)
    except Exception:
        logger.warning("GFS %s .idx f%03d unavailable", product, fhour, exc_info=True)
        return None


def _ensure_gfs_sounding(
    init_date: str, init_hour: int, fhour: int, run_dir: Path,
    idx_by_fhour: dict[int, str], session: requests.Session, levels: list[int],
    variables: frozenset[str] | None = None,
) -> bool:
    """Cache the GRIB-primary sounding blob for ``fhour``; True when on disk.

    pgrb2 then pgrb2b messages, streamed into one file. The plan is checked
    first (every level, every mandatory variable) and any failed byte range
    aborts the file, so a cached blob is always complete: like the HRRR
    sounding, it replaces whole columns.
    """
    import itertools

    from weatherbrief.fetch.grib.cache import put_cached_from_chunks
    from weatherbrief.fetch.grib.gfs_idx import (
        GFS_SOUNDING_VARIABLES,
        gfs_sounding_plan_problem,
    )
    from weatherbrief.fetch.grib.grib_fetch import gfs_grib2_url
    from weatherbrief.fetch.grib.hrrr_fetch import coalesce_ranges, iter_hrrr_range_chunks

    ck = _gfs_sounding_cache_key(fhour, levels, variables)
    if is_cached(run_dir, ck):
        return True
    variables = variables or GFS_SOUNDING_VARIABLES
    plans = []
    for product in ("pgrb2", "pgrb2b"):
        # pgrb2b only when pgrb2 lacks a requested level (875, 825 … 525 hPa).
        if plans and gfs_sounding_plan_problem(plans[0][1], levels) is None:
            break
        idx = _gfs_idx_for(init_date, init_hour, fhour, idx_by_fhour, session, product)
        if idx is None:
            return False
        plans.append((product, plan_byte_ranges(
            idx, target_levels=levels, variables=variables,
        )))
    problem = gfs_sounding_plan_problem([r for _, rs in plans for r in rs], levels)
    if problem is not None:
        logger.warning("GFS sounding f%03d not offered in full: %s", fhour, problem)
        return False
    chunks = itertools.chain.from_iterable(
        iter_hrrr_range_chunks(
            gfs_grib2_url(init_date, init_hour, fhour, product),
            coalesce_ranges(ranges), session,
        )
        for product, ranges in plans
    )
    try:
        with _grib_time("gfs_sounding_download"):
            path = put_cached_from_chunks(run_dir, ck, chunks)
    except Exception:
        logger.warning("GFS sounding f%03d download failed", fhour, exc_info=True)
        return False
    if path is None:
        return False
    logger.info(
        "Downloaded GFS sounding f%03d: %d messages, %.1f MB",
        fhour, sum(len(rs) for _, rs in plans), path.stat().st_size / 1e6,
    )
    return True


def _ensure_gfs_surface(
    init_date: str, init_hour: int, fhour: int, run_dir: Path,
    idx_by_fhour: dict[int, str], session: requests.Session,
) -> bool:
    """Cache the GRIB-primary surface blob for ``fhour``; True when on disk."""
    from weatherbrief.fetch.grib.cache import put_cached_from_chunks
    from weatherbrief.fetch.grib.gfs_idx import (
        GFS_SURFACE_REQUIRED,
        plan_gfs_surface_byte_ranges,
    )
    from weatherbrief.fetch.grib.grib_fetch import gfs_grib2_url
    from weatherbrief.fetch.grib.hrrr_fetch import coalesce_ranges, iter_hrrr_range_chunks

    ck = cache_key(fhour, GFS_SURFACE_CACHE_KEY)
    if is_cached(run_dir, ck):
        return True
    idx = _gfs_idx_for(init_date, init_hour, fhour, idx_by_fhour, session)
    if idx is None:
        return False
    ranges = plan_gfs_surface_byte_ranges(idx, fhour)
    planned = {r.variable for r in ranges}
    missing = [v for v in GFS_SURFACE_REQUIRED if v not in planned and not (v == "APCP" and fhour == 0)]
    if missing:
        logger.warning("GFS surface f%03d: .idx lacks %s", fhour, "+".join(missing))
        return False
    try:
        with _grib_time("gfs_surface_download"):
            path = put_cached_from_chunks(run_dir, ck, iter_hrrr_range_chunks(
                gfs_grib2_url(init_date, init_hour, fhour),
                coalesce_ranges(ranges), session,
            ))
    except Exception:
        logger.warning("GFS surface f%03d download failed", fhour, exc_info=True)
        return False
    return path is not None


def _enrich_gfs_from_grib(
    gfs_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    init_date: str,
    init_hour: int,
    forecast_hours: list[int],
    run_dir: Path,
    idx_by_fhour: dict[int, str],
    point_lats: list[float],
    point_lons: list[float],
    session: requests.Session,
) -> None:
    """Full GFS sounding and surface for hours with no sounding (#913).

    The GRIB-primary counterpart of ``_enrich_clwmr_icmr``. Per forecast hour:
    TMP, RH, UGRD, VGRD, HGT, VVEL, CLMR and ICMR on the 28 Open-Meteo GFS
    levels (pgrb2 + pgrb2b), and the surface messages of
    ``gfs_idx.GFS_SURFACE_FIELDS``. The surface of the step before the
    window is read too, so the first window hour gets its precipitation.

    Downloads run hour by hour; the decodes then go to the pool together.
    Anything that fails leaves those hours empty for that point, and the
    briefing's Open-Meteo fallback (``fill_grib_primary_gaps``) fills them,
    so nothing here raises.
    """
    try:
        _enrich_gfs_from_grib_inner(
            gfs_sections, all_forecasts, route_points, init_date, init_hour,
            forecast_hours, run_dir, idx_by_fhour, point_lats, point_lons, session,
        )
    except Exception:
        logger.warning("GFS GRIB-primary enrichment failed", exc_info=True)


def read_gfs_grib_points(
    init_date: str,
    init_hour: int,
    forecast_hours: list[int],
    point_lats: list[float],
    point_lons: list[float],
    *,
    run_dir: Path,
    session: requests.Session,
    idx_by_fhour: dict[int, str] | None = None,
    sounding: bool = True,
    levels: list[int] | None = None,
    variables: frozenset[str] | None = None,
    every_previous_step: bool = False,
    priority: int | DecodePriority | None = None,
) -> tuple[dict[int, list], dict[int, list], list[int]]:
    """GFS GRIB values at arbitrary points: the briefing's GFS reader (#913).

    Downloads (cached in ``run_dir``, see ``cache.cache_dir_for_run``) and
    decodes, per forecast hour, the surface messages of
    ``gfs_idx.GFS_SURFACE_FIELDS`` and, with ``sounding``, the full column
    on ``levels`` (default ``gfs_sounding_levels()``; a subset cuts the
    byte ranges, skips pgrb2b when pgrb2 has them all, and caches apart).
    ``variables`` narrows the sounding the same way (default
    ``gfs_idx.GFS_SOUNDING_VARIABLES``; the mandatory five are always
    needed). The surface of the native step before the first hour is read
    too, so its precipitation can be differenced; ``every_previous_step``
    reads the step before every hour, for hours that are not contiguous
    (map snapshots, #914). ``priority`` goes to the decode pool (``None``:
    the decode-priority ContextVar).

    Returns ``(sounding_by_fhour, surface_by_fhour, surface_steps)``:
    sounding is ``{fhour: [ {level: {raw key: value}} per point ]}`` (the
    ``decode_gfs_sounding_per_point`` shape), surface is
    ``{fhour: [ {idx var: value} per point ]}`` (feed it to
    ``decode.build_gfs_surface_snapshot`` / ``decode.gfs_surface_rates``),
    and ``surface_steps`` is every step asked for. Hours that fail to
    download or decode are absent; nothing raises for one bad hour.
    Callers hold ``pin_run_dir(run_dir)`` if a purge could run meanwhile.
    """
    levels = levels or gfs_sounding_levels()
    idx_by_fhour = idx_by_fhour if idx_by_fhour is not None else {}
    fhours = sorted(forecast_hours)
    if not fhours:
        return {}, {}, []
    leads = {
        prev for f in (fhours if every_previous_step else fhours[:1])
        if (prev := _gfs_previous_step(f)) is not None and prev not in fhours
    }
    surface_steps = sorted(leads | set(fhours))

    # Hours download side by side (~177 MB each on a cold cache). Each blob
    # streams to disk, never into memory.
    with ThreadPoolExecutor(max_workers=_GFS_DOWNLOAD_WORKERS) as pool:
        snd_futures = {
            f: _submit_with_context(
                pool, _ensure_gfs_sounding,
                init_date, init_hour, f, run_dir, idx_by_fhour, session, levels,
                variables,
            )
            for f in (fhours if sounding else [])
        }
        sfc_futures = {
            f: _submit_with_context(
                pool, _ensure_gfs_surface,
                init_date, init_hour, f, run_dir, idx_by_fhour, session,
            )
            for f in surface_steps
        }
    sounding_hours = _gfs_ready_hours(snd_futures, "sounding")
    surface_hours = _gfs_ready_hours(sfc_futures, "surface")
    jobs = [
        ("decode_gfs_sounding", (str(run_dir / _gfs_sounding_cache_key(f, levels, variables)), point_lats, point_lons))
        for f in sounding_hours
    ] + [
        ("decode_gfs_surface", (str(run_dir / cache_key(f, GFS_SURFACE_CACHE_KEY)), point_lats, point_lons))
        for f in surface_hours
    ]
    with _grib_time("gfs_grib_primary_decode"):
        results = _dispatch_decode_parallel(jobs, priority=priority, return_exceptions=True)
    sounding_by_fhour: dict[int, list] = {}
    surface_by_fhour: dict[int, list] = {}
    for (name, _), fhour, res in zip(jobs, sounding_hours + surface_hours, results):
        if isinstance(res, BaseException) or not res:
            logger.warning("GFS %s f%03d decode failed: %s", name, fhour, res)
            continue
        (sounding_by_fhour if name == "decode_gfs_sounding" else surface_by_fhour)[fhour] = res
    return sounding_by_fhour, surface_by_fhour, surface_steps


def _gfs_ready_hours(futures: dict[int, Future], what: str) -> list[int]:
    """Hours whose blob is on disk; one hour raising loses only that hour."""
    ready: list[int] = []
    for fhour, fut in futures.items():
        try:
            if fut.result():
                ready.append(fhour)
        except Exception:
            logger.warning("GFS %s f%03d failed", what, fhour, exc_info=True)
    missing = [f for f in futures if f not in ready]
    if missing:
        logger.warning(
            "GFS %s: %d/%d hours missing (f%s)", what, len(missing), len(futures),
            ",f".join(f"{f:03d}" for f in missing),
        )
    return ready


def _enrich_gfs_from_grib_inner(
    gfs_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    init_date: str,
    init_hour: int,
    forecast_hours: list[int],
    run_dir: Path,
    idx_by_fhour: dict[int, str],
    point_lats: list[float],
    point_lons: list[float],
    session: requests.Session,
) -> None:
    levels = gfs_sounding_levels()
    fhours = sorted(forecast_hours)
    sounding_by_fhour, surface_by_fhour, surface_steps = read_gfs_grib_points(
        init_date, init_hour, fhours, point_lats, point_lons,
        run_dir=run_dir, session=session, idx_by_fhour=idx_by_fhour, levels=levels,
    )
    sounding_hours = sorted(sounding_by_fhour)

    replaced = 0
    for fhour in fhours:
        decoded = sounding_by_fhour.pop(fhour, None)
        if not decoded:
            continue
        for i, point_data in enumerate(decoded):
            why = _gfs_column_problem(point_data, levels)
            if why is not None:
                logger.warning("GFS f%03d point %d sounding unusable: %s", fhour, i, why)
                decoded[i] = {}
        replaced += _replace_pressure_levels_from_grib(
            gfs_sections, all_forecasts, route_points, decoded,
            valid_utc=_forecast_hour_to_utc(init_date, init_hour, fhour),
            model_source=ModelSource.GFS, only_empty=True,
        )
    _grib_gc("gfs_grib_primary")
    _apply_gfs_surface_to_sections(
        gfs_sections, all_forecasts, route_points, init_date, init_hour,
        surface_by_fhour,
    )
    logger.info(
        "GFS from GRIB (#913): %d hourly soundings, %d/%d sounding hours, "
        "%d/%d surface steps (run %s %02dz)",
        replaced, len(sounding_hours), len(fhours),
        len(surface_by_fhour), len(surface_steps), init_date, init_hour,
    )


def _apply_gfs_surface_to_sections(
    gfs_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    init_date: str,
    init_hour: int,
    surface_by_fhour: dict[int, list[dict[str, float]]],
) -> None:
    """Write GFS surface steps onto the gfs slot's hourlies (#913).

    The ICON pattern (``_apply_icon_surface_to_sections``): instantaneous
    fields on the matching valid hour, precipitation as a per-hour rate over
    ``(prev, valid]``, everything fill-only so an Open-Meteo value already
    there is kept. The leading step only seeds the difference.
    """
    from weatherbrief.fetch.grib.decode import build_gfs_surface_snapshot, gfs_surface_rates
    from weatherbrief.fetch.grib.gfs_idx import GFS_SURFACE_ACCUMULATED

    n_points = len(route_points)
    prev_raw: list[dict[str, float] | None] = [None] * n_points
    prev_valid_utc: datetime | None = None
    wp_idx = {
        rp.waypoint_icao: i for i, rp in enumerate(route_points) if rp.waypoint_icao
    }
    for fhour in sorted(surface_by_fhour):
        points = surface_by_fhour[fhour]
        valid_utc = _forecast_hour_to_utc(init_date, init_hour, fhour)
        window_h = (
            (valid_utc - prev_valid_utc).total_seconds() / 3600.0
            if prev_valid_utc is not None else None
        )
        inst_snaps: list[dict] = []
        rate_snaps: list[dict] = []
        for i in range(n_points):
            raw = points[i] if i < len(points) else {}
            inst_snaps.append({
                k: v for k, v in build_gfs_surface_snapshot(raw).items() if v is not None
            })
            rate_snaps.append(gfs_surface_rates(raw, prev_raw[i], window_h))
            # CPOFP rides along: the next window's frozen share falls back to
            # it when that step has the no-precipitation fill.
            prev_raw[i] = (
                {k: raw[k] for k in GFS_SURFACE_ACCUMULATED if k in raw}
                or None
            )
            if prev_raw[i] is not None and "CPOFP" in raw:
                prev_raw[i]["CPOFP"] = raw["CPOFP"]

        def _write(wf: WaypointForecast, i: int) -> None:
            _write_surface_step(
                wf.hourly, inst_snaps[i], rate_snaps[i],
                inst_fields=_GFS_HOURLY_INSTANT_FIELDS,
                rate_fields=_GFS_HOURLY_RATE_FIELDS,
                valid_utc=valid_utc, prev_valid_utc=prev_valid_utc,
            )

        for cs in gfs_sections:
            for i, wf in enumerate(cs.point_forecasts[:n_points]):
                _write(wf, i)
        for wf in all_forecasts:
            if wf.model != ModelSource.GFS:
                continue
            i = wp_idx.get(wf.waypoint.icao)
            if i is not None:
                _write(wf, i)
        prev_valid_utc = valid_utc


def _fetch_clwmr_icmr_for_fhour(
    init_date: str,
    init_hour: int,
    fhour: int,
    target_levels: list[int],
    run_dir: Path,
    idx_by_fhour: dict[int, str],
    point_lats: list[float],
    point_lons: list[float],
    session: requests.Session,
) -> list[dict[int, dict[str, float]]] | None:
    """Fetch, cache, decode CLWMR/ICMR for a single GFS forecast hour.

    Decode runs in the worker pool (Phase B-3). The parent only ensures the
    file is on disk, then hands the path to the worker — bytes never live in
    the parent process for the decode call.
    """
    ck = cache_key(fhour, "CLWMR_ICMR")
    if not is_cached(run_dir, ck):
        idx_text = idx_by_fhour.get(fhour)
        if idx_text is None:
            return None
        try:
            ranges = plan_byte_ranges(idx_text, target_levels=target_levels)
            if not ranges:
                logger.warning("No CLWMR/ICMR found in .idx for f%03d", fhour)
                return None
            with _grib_time("gfs_clwmr_download"):
                grib_bytes = fetch_byte_ranges(
                    init_date, init_hour, fhour, ranges, session=session,
                )
            if not grib_bytes:
                return None
            put_cached(run_dir, ck, grib_bytes)
            logger.info(
                "Downloaded GRIB2 f%03d: %d ranges, %.1f KB",
                fhour, len(ranges), len(grib_bytes) / 1024,
            )
        except Exception:
            logger.warning("Failed to fetch GRIB2 f%03d", fhour, exc_info=True)
            return None

    cache_path = run_dir / ck
    with _grib_time("gfs_clwmr_decode"):
        return _dispatch_decode(
            "decode_gfs_pressure", str(cache_path), point_lats, point_lons,
        )


def _enrich_clwmr_icmr(
    gfs_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    init_date: str,
    init_hour: int,
    forecast_hours: list[int],
    run_dir: Path,
    idx_by_fhour: dict[int, str],
    point_lats: list[float],
    point_lons: list[float],
    session: requests.Session,
) -> None:
    """Enrich pressure-level data with CLWMR/ICMR from GFS GRIB2."""
    # Extract target pressure levels from existing forecasts: the first hour
    # that has any (a GRIB-built slot, #913, has empty hours outside its
    # window).
    target_levels: list[int] = []
    for cs in gfs_sections:
        for pf in cs.point_forecasts:
            for h in pf.hourly:
                if not h.pressure_levels:
                    continue
                for pl in h.pressure_levels:
                    if pl.pressure_hpa not in target_levels:
                        target_levels.append(pl.pressure_hpa)
                break
            break
    target_levels.sort(reverse=True)

    total_enriched = 0
    for fhour in forecast_hours:
        decoded_points = _fetch_clwmr_icmr_for_fhour(
            init_date, init_hour, fhour, target_levels,
            run_dir, idx_by_fhour, point_lats, point_lons, session,
        )
        if not decoded_points:
            continue

        valid_utc = _forecast_hour_to_utc(init_date, init_hour, fhour)
        total_enriched += _merge_cloud_water_into_sections(
            gfs_sections, all_forecasts, route_points, decoded_points, "gfs",
            valid_utc=valid_utc,
        )
        del decoded_points
        _grib_gc("gfs_clwmr")

    if total_enriched:
        logger.info(
            "GRIB2 GFS enrichment: %d pressure levels enriched with cloud water",
            total_enriched,
        )
    else:
        logger.warning("No GRIB2 CLWMR/ICMR data retrieved for enrichment")


def _ensure_gfs_cloud_diag(
    init_date: str,
    init_hour: int,
    fhour: int,
    run_dir: Path,
    idx_by_fhour: dict[int, str],
    session: requests.Session,
) -> bool:
    """Cache the GFS cloud-diagnostics blob for ``fhour``; True when on disk.

    The download half of :func:`_fetch_cloud_diag_for_fhour`, shared with
    the flight warm (#929).
    """
    ck = cache_key(fhour, "CLOUD_DIAG")
    if is_cached(run_dir, ck):
        return True
    idx_text = idx_by_fhour.get(fhour)
    if idx_text is None:
        return False
    try:
        ranges = plan_cloud_diag_byte_ranges(idx_text)
        if not ranges:
            logger.warning("No cloud diag found in .idx for f%03d", fhour)
            return False
        with _grib_time("gfs_cloud_diag_download"):
            grib_bytes = fetch_cloud_diag_ranges(
                init_date, init_hour, fhour, ranges, session=session,
            )
        if not grib_bytes:
            return False
        put_cached(run_dir, ck, grib_bytes)
        logger.info(
            "Downloaded cloud diag f%03d: %d ranges, %.1f KB",
            fhour, len(ranges), len(grib_bytes) / 1024,
        )
    except Exception:
        logger.warning("Failed to fetch cloud diag f%03d", fhour, exc_info=True)
        return False
    return True


def _fetch_cloud_diag_for_fhour(
    init_date: str,
    init_hour: int,
    fhour: int,
    run_dir: Path,
    idx_by_fhour: dict[int, str],
    point_lats: list[float],
    point_lons: list[float],
    session: requests.Session,
) -> list[dict[str, float]] | None:
    """Fetch, cache, decode cloud diagnostics for a single GFS forecast hour."""
    if not _ensure_gfs_cloud_diag(
        init_date, init_hour, fhour, run_dir, idx_by_fhour, session,
    ):
        return None
    cache_path = run_dir / cache_key(fhour, "CLOUD_DIAG")
    with _grib_time("gfs_cloud_diag_decode"):
        return _dispatch_decode(
            "decode_gfs_cloud_diag", str(cache_path), point_lats, point_lons,
        )


def _apply_cloud_diagnostics_to_sections(
    sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    diagnostics_per_point: list[NWPCloudDiagnostics | None],
    model_value: str,
    valid_utc: datetime | None = None,
) -> int:
    """Merge cloud diagnostics into cross-section and waypoint forecasts.

    Args:
        valid_utc: If set, only enrich hourly entries matching this UTC hour.

    Returns:
        Number of hourly entries enriched.
    """
    enriched_count = 0
    for cs in sections:
        for point_idx, wf in enumerate(cs.point_forecasts):
            if point_idx >= len(diagnostics_per_point):
                break
            diag = diagnostics_per_point[point_idx]
            if diag is None:
                continue
            for hourly in wf.hourly:
                if not _matches_valid_time(hourly.time, valid_utc):
                    continue
                _apply_cloud_diagnostics(hourly, diag)
                enriched_count += 1

    # Also enrich waypoint-only forecasts
    wp_diag_lookup: dict[str, NWPCloudDiagnostics] = {}
    for rp, diag in zip(route_points, diagnostics_per_point):
        if rp.waypoint_icao and diag is not None:
            wp_diag_lookup[rp.waypoint_icao] = diag

    for wf in all_forecasts:
        if wf.model.value != model_value:
            continue
        diag = wp_diag_lookup.get(wf.waypoint.icao)
        if diag is None:
            continue
        for hourly in wf.hourly:
            if not _matches_valid_time(hourly.time, valid_utc):
                continue
            _apply_cloud_diagnostics(hourly, diag)

    return enriched_count


# Instantaneous surface fields written from GRIB at the matching valid_utc.
# Forward-fill in ``fill.py`` propagates these into intermediate hours.
_ECMWF_HOURLY_INSTANT_FIELDS: tuple[str, ...] = (
    "temperature_2m_c",
    "dewpoint_2m_c",
    "wind_speed_10m_kt",
    "wind_direction_10m_deg",
    "wind_gusts_10m_kt",
    "visibility_m",
    "cape_jkg",
    "surface_pressure_hpa",
    "nwp_k_index",
    "nwp_total_totals",
)

# GRIB-primary (#912): the rest of what Open-Meteo used to supply. Written
# only into EMPTY fields, so a slot that has Open-Meteo values keeps them
# exactly as before (the bulk covers stay Open-Meteo's hourly values, see
# "Cloud cover field separation" in fetch.md) and only a GRIB-primary
# skeleton gets filled.
_ECMWF_HOURLY_FILL_INSTANT_FIELDS: tuple[str, ...] = (
    "pressure_msl_hpa",
    "relative_humidity_2m_pct",
    "convective_inhibition_jkg",
    "cloud_cover_pct",
    "cloud_cover_low_pct",
    "cloud_cover_mid_pct",
    "cloud_cover_high_pct",
)

# Window-average surface fields. ECMWF a1 delivers these as cumulative-since-init,
# so we step-difference against the prior a1 file and distribute the per-hour
# rate across every hour in the window — no forward-fill needed.
_ECMWF_HOURLY_RATE_FIELDS: tuple[str, ...] = (
    "precipitation_mm",
    "snowfall_cm",
    # #411 step 2 (§82): ECMWF-only, so overwriting is safe. ``ptype`` is the
    # category at the step's END, held over every hour of the step it closes
    # (the hindcast scored it against that step's mean precip rate), and
    # never interpolated. ``fzra`` is de-accumulated like ``tp``.
    "precip_type_code",
    "freezing_rain_mm",
)

# rain_mm / showers_mm (#912) split the same window: showers = convective
# precip ``cp``, rain = the large-scale LIQUID part (see
# _ecmwf_large_scale_rain_m). Fill-only, like the instant fields above.
_ECMWF_HOURLY_FILL_RATE_FIELDS: tuple[str, ...] = (
    "rain_mm",
    "showers_mm",
)


def _ecmwf_large_scale_rain_m(d_tp: float, d_cp: float, d_sf: float) -> float:
    """Large-scale liquid precipitation over one window, m water (#958).

    ``tp − cp − sf`` removed convective snow twice (``cp`` and ``sf`` both hold
    it), so large-scale rain under a snow shower read as 0. The exact
    ``tp − cp − lsf`` needs ``lsf``, which the a1 feed does not deliver. As for
    GFS (§62), the window's frozen share ``sf / tp`` is applied to the
    large-scale part instead: exact when the window is all rain, all snow,
    all large-scale, or both parts share the frozen share; floored at 0 and
    never above ``tp − sf`` (all liquid).
    """
    if d_tp <= 0:
        return 0.0
    frozen = min(1.0, max(0.0, d_sf / d_tp))
    return max(0.0, d_tp - d_cp) * (1.0 - frozen)


def _copy_fields(hourly: HourlyForecast, snap: dict, fields: tuple[str, ...]) -> None:
    for f in fields:
        v = snap.get(f)
        if v is not None:
            setattr(hourly, f, v)


def _fill_fields(hourly: HourlyForecast, snap: dict, fields: tuple[str, ...]) -> None:
    """Like :func:`_copy_fields`, but only into fields that are still None."""
    for f in fields:
        v = snap.get(f)
        if v is not None and getattr(hourly, f) is None:
            setattr(hourly, f, v)


def _apply_ecmwf_surface_to_hourly(
    ecmwf_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    sfc_data: list[dict[str, float]],
    sfc_covered: list[bool],
    *,
    valid_utc: datetime,
    prev_valid_utc: datetime | None,
    prev_tp_per_point: list[float | None],
    prev_sf_per_point: list[float | None],
    prev_cp_per_point: list[float | None] | None = None,
    prev_fzra_per_point: list[float | None] | None = None,
) -> None:
    """Write decoded ECMWF a1 surface fields onto matching ``HourlyForecast``s.

    Reuses :func:`build_ecmwf_surface_snapshot` for the unit-conversion logic so
    the standalone-verification path and the briefing path stay in sync.

    Instantaneous fields (T/dewpoint, wind/gust, vis, CAPE, MSLP) are written
    only at the hour matching ``valid_utc``. Linear interpolation closes the
    gap to intermediate hours later in :mod:`fetch.grib.fill`, anchored by
    the hours where ``nwp_cloud_diagnostics`` was set in the same loop
    iteration as the surface write — so the two writes must stay coupled.

    Accumulated fields (``tp``, ``sf``) are step-differenced against the prior
    a1 step's cumulative values and distributed evenly as a per-hour rate
    across every hour in ``(prev_valid_utc, valid_utc]``. When no prior step
    is available (first a1 in the processed window), precip/snow are left
    untouched — Open-Meteo's value remains.

    Mutates ``HourlyForecast`` instances in place. Uncovered points (route
    extends outside the ECMWF grid) are skipped, leaving Open-Meteo data.
    """
    from weatherbrief.fetch.grib.decode import build_ecmwf_surface_snapshot

    n = len(sfc_data)
    if n == 0:
        return

    window_hours: float | None = None
    if prev_valid_utc is not None:
        delta_h = (valid_utc - prev_valid_utc).total_seconds() / 3600.0
        if delta_h > 0:
            window_hours = delta_h

    # Build per-point snapshots (instantaneous + per-hour rate). Empty dicts
    # for uncovered/missing points so the indexing stays aligned with route_points.
    inst_snaps: list[dict] = []
    rate_snaps: list[dict] = []
    for i in range(n):
        raw = sfc_data[i]
        if i >= len(sfc_covered) or not sfc_covered[i] or not raw:
            inst_snaps.append({})
            rate_snaps.append({})
            continue

        # Instantaneous: zero out the cumulative fields so the snapshot
        # builder doesn't emit precip/snow values for the per-hour write.
        inst_raw = dict(raw)
        inst_raw["total_precip_m"] = None
        inst_raw["snowfall_m_we"] = None
        inst_snaps.append(build_ecmwf_surface_snapshot(inst_raw))

        rate_raw: dict[str, float] = {}
        rate_extra: dict[str, float] = {}
        if window_hours is not None:
            tp = raw.get("total_precip_m")
            ptp = prev_tp_per_point[i] if i < len(prev_tp_per_point) else None
            d_tp = tp - ptp if tp is not None and ptp is not None else None
            if d_tp is not None:
                rate_raw["total_precip_m"] = max(0.0, d_tp / window_hours)
            sf = raw.get("snowfall_m_we")
            psf = prev_sf_per_point[i] if i < len(prev_sf_per_point) else None
            d_sf = sf - psf if sf is not None and psf is not None else None
            if d_sf is not None:
                rate_raw["snowfall_m_we"] = max(0.0, d_sf / window_hours)
            cp = raw.get("conv_precip_m")
            pcp = (
                prev_cp_per_point[i]
                if prev_cp_per_point is not None and i < len(prev_cp_per_point)
                else None
            )
            d_cp = cp - pcp if cp is not None and pcp is not None else None
            if d_cp is not None:
                rate_extra["showers_mm"] = max(0.0, d_cp / window_hours) * 1000.0
                if d_tp is not None and d_sf is not None:
                    rate_extra["rain_mm"] = (
                        _ecmwf_large_scale_rain_m(d_tp, d_cp, d_sf)
                        / window_hours * 1000.0
                    )
            # Precipitation type (#411): the end-of-step category, held over
            # the step. A non-integer means a blended value slipped through;
            # drop it rather than guess a category.
            ptype = raw.get("precip_type_code")
            if ptype is not None and float(ptype).is_integer():
                rate_extra["precip_type_code"] = int(ptype)
            fz = raw.get("freezing_rain_m")
            pfz = (
                prev_fzra_per_point[i]
                if prev_fzra_per_point is not None and i < len(prev_fzra_per_point)
                else None
            )
            if fz is not None and pfz is not None:
                rate_extra["freezing_rain_mm"] = (
                    max(0.0, (fz - pfz) / window_hours) * 1000.0
                )
        snap = build_ecmwf_surface_snapshot(rate_raw) if rate_raw else {}
        if rate_extra:
            snap = {**snap, **rate_extra}
        rate_snaps.append(snap)

    def _aware(dt: datetime) -> datetime:
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    def _write(hourly_list: list[HourlyForecast], inst: dict, rate: dict) -> None:
        for h in hourly_list:
            if inst and _matches_valid_time(h.time, valid_utc):
                _copy_fields(h, inst, _ECMWF_HOURLY_INSTANT_FIELDS)
                _fill_fields(h, inst, _ECMWF_HOURLY_FILL_INSTANT_FIELDS)
            if rate and prev_valid_utc is not None:
                ht = _aware(h.time)
                if prev_valid_utc < ht <= valid_utc:
                    _copy_fields(h, rate, _ECMWF_HOURLY_RATE_FIELDS)
                    _fill_fields(h, rate, _ECMWF_HOURLY_FILL_RATE_FIELDS)

    # Cross-section route points
    for cs in ecmwf_sections:
        for point_idx, wf in enumerate(cs.point_forecasts):
            if point_idx >= n:
                break
            inst = inst_snaps[point_idx]
            rate = rate_snaps[point_idx]
            if not inst and not rate:
                continue
            _write(wf.hourly, inst, rate)

    # Waypoint-only forecasts (used by per-airport sounding analysis)
    wp_idx_lookup: dict[str, int] = {}
    for rp_idx, rp in enumerate(route_points):
        if rp.waypoint_icao and rp_idx < n:
            wp_idx_lookup[rp.waypoint_icao] = rp_idx

    for wf in all_forecasts:
        if wf.model.value != "ecmwf":
            continue
        idx = wp_idx_lookup.get(wf.waypoint.icao)
        if idx is None:
            continue
        inst = inst_snaps[idx]
        rate = rate_snaps[idx]
        if not inst and not rate:
            continue
        _write(wf.hourly, inst, rate)


def _replace_pressure_levels_from_grib(
    sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    decoded_points: list[dict[int, dict[str, float]]],
    valid_utc: datetime | None = None,
    model_source: ModelSource = ModelSource.ECMWF,
    msl_hpa_per_point: list[float | None] | None = None,
    only_empty: bool = False,
) -> int:
    """Replace pressure_levels on hourly forecasts with full GRIB sounding.

    Unlike _merge_cloud_water_into_sections which patches individual fields
    onto existing levels, this builds complete PressureLevelData objects from
    the GRIB data and replaces the entire pressure_levels list.

    Works for both ECMWF and ICON-EU GRIB data — the decoded dict format
    is model-agnostic after vertical interpolation to pressure levels.

    The hourly's OUTGOING levels are handed to the builder as a geopotential
    reference (#486). They are Open-Meteo's, for the same model, point and
    valid hour, and they carry a real ``geopotential_height_m``; the ICON
    path has no geopotential of its own (DWD ships none on model levels) and
    would otherwise anchor its reconstructed column on ISA. Only the datum is
    borrowed — every layer thickness still comes from the GRIB column.

    A GRIB-primary slot (#912) has no Open-Meteo levels underneath, so
    ``msl_hpa_per_point`` — the model's own MSLP at each route point and this
    valid time — supplies the datum instead. The Open-Meteo reference still
    wins when both exist.

    ``only_empty`` (GFS, #913) writes only hours that carry no levels, so an
    Open-Meteo sounding already there is never replaced.

    Returns:
        Number of hourly entries whose pressure levels were replaced.
    """
    from weatherbrief.fetch.grib.decode import build_pressure_levels_from_grib

    def _msl(point_idx: int) -> float | None:
        if msl_hpa_per_point is None or point_idx >= len(msl_hpa_per_point):
            return None
        return msl_hpa_per_point[point_idx]

    replaced_count = 0
    for cs in sections:
        for point_idx, wf in enumerate(cs.point_forecasts):
            if point_idx >= len(decoded_points):
                break
            point_data = decoded_points[point_idx]
            if not point_data:
                continue

            for hourly in wf.hourly:
                if not _matches_valid_time(hourly.time, valid_utc):
                    continue
                if only_empty and hourly.pressure_levels:
                    continue
                new_levels = build_pressure_levels_from_grib(
                    point_data, _geopotential_reference(hourly), _msl(point_idx),
                )
                if new_levels:
                    hourly.pressure_levels = new_levels
                    replaced_count += 1

    # Also replace for waypoint-only forecasts
    wp_data_lookup: dict[str, tuple[int, dict[int, dict[str, float]]]] = {}
    for rp_idx, (rp, pd) in enumerate(zip(route_points, decoded_points)):
        if rp.waypoint_icao and pd:
            wp_data_lookup[rp.waypoint_icao] = (rp_idx, pd)

    for wf in all_forecasts:
        if wf.model != model_source:
            continue
        found = wp_data_lookup.get(wf.waypoint.icao)
        if not found:
            continue
        rp_idx, point_data = found
        for hourly in wf.hourly:
            if not _matches_valid_time(hourly.time, valid_utc):
                continue
            if only_empty and hourly.pressure_levels:
                continue
            new_levels = build_pressure_levels_from_grib(
                point_data, _geopotential_reference(hourly), _msl(rp_idx),
            )
            if new_levels:
                hourly.pressure_levels = new_levels
                replaced_count += 1

    return replaced_count


def _fill_ecmwf_orography(
    cache: list[float | None],
    sections: list[RouteCrossSection],
    sfc_data: list[dict[str, float]],
    sfc_covered: list[bool],
    valid_utc: datetime | None,
) -> None:
    """Populate per-point model orography (m MSL) in ``cache``, in place.

    Terrain is time-invariant, so each point is computed once — at the first
    step where both its surface pressure and a geopotential column are
    available — and reused for the rest of the run. Points that never
    resolve stay None, and ``build_ecmwf_cloud_diagnostics`` then drops the
    AGL freezing level rather than mislabelling it (#487).
    """
    from weatherbrief.fetch.grib.decode import model_surface_height_m

    if all(v is not None for v in cache):
        return

    for cs in sections:
        for point_idx, wf in enumerate(cs.point_forecasts):
            if point_idx >= len(cache) or cache[point_idx] is not None:
                continue
            if point_idx >= len(sfc_data) or not sfc_covered[point_idx]:
                continue
            sp_pa = sfc_data[point_idx].get("surface_pressure_pa")
            if sp_pa is None:
                continue
            for hourly in wf.hourly:
                if not _matches_valid_time(hourly.time, valid_utc):
                    continue
                cache[point_idx] = model_surface_height_m(
                    hourly.pressure_levels, sp_pa / 100.0,
                )
                break


def _geopotential_reference(hourly: HourlyForecast) -> dict[int, float]:
    """``{pressure_hpa: geopotential height m}`` from an hourly's own levels.

    Read BEFORE the GRIB replacement overwrites them, so these are the
    Open-Meteo values for the same model, point and valid hour (#486).
    Empty when the source didn't deliver heights, in which case
    ``_fill_missing_geopotential_height`` falls back to its ISA anchor.
    """
    return {
        pl.pressure_hpa: pl.geopotential_height_m
        for pl in hourly.pressure_levels
        if pl.geopotential_height_m is not None
    }





def _enrich_cloud_diagnostics(
    gfs_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    init_date: str,
    init_hour: int,
    forecast_hours: list[int],
    run_dir: Path,
    idx_by_fhour: dict[int, str],
    point_lats: list[float],
    point_lons: list[float],
    session: requests.Session,
) -> None:
    """Enrich forecasts with GFS cloud layer diagnostics."""
    from weatherbrief.fetch.grib.decode import build_cloud_diagnostics

    total_enriched = 0
    for fhour in forecast_hours:
        decoded_points = _fetch_cloud_diag_for_fhour(
            init_date, init_hour, fhour,
            run_dir, idx_by_fhour, point_lats, point_lons, session,
        )
        if not decoded_points:
            continue

        diagnostics_per_point = [build_cloud_diagnostics(raw) for raw in decoded_points]
        valid_utc = _forecast_hour_to_utc(init_date, init_hour, fhour)
        total_enriched += _apply_cloud_diagnostics_to_sections(
            gfs_sections, all_forecasts, route_points,
            diagnostics_per_point, "gfs", valid_utc=valid_utc,
        )
        del decoded_points
        del diagnostics_per_point
        _grib_gc("gfs_cloud_diag")

    if total_enriched:
        logger.info("GRIB2 enrichment: %d hourly entries enriched with cloud diagnostics", total_enriched)
    else:
        logger.warning("No cloud diagnostic GRIB2 data retrieved")


# ---------------------------------------------------------------------------
# ICON-EU enrichment
# ---------------------------------------------------------------------------


class _IconEuContext:
    """Holds resolved ICON run info (EU or D2) for split download/decode phases."""

    __slots__ = (
        "init_date", "init_hour", "forecast_hours", "run_dir",
        "levels", "point_lats", "point_lons",
        "session", "variant",
    )

    def __init__(
        self, init_date: str, init_hour: int, forecast_hours: list[int],
        run_dir: Path, levels: list[int],
        point_lats: list[float], point_lons: list[float],
        session: requests.Session, variant,
    ):
        self.init_date = init_date
        self.init_hour = init_hour
        self.forecast_hours = forecast_hours
        self.run_dir = run_dir
        # Every model-level variable is fetched over this full range — the
        # sounding column is never subset per variable (#478).
        self.levels = levels
        self.point_lats = point_lats
        self.point_lons = point_lons
        self.session = session
        # IconVariant (ICON_EU / ICON_D2) chosen for this briefing's icon slot.
        self.variant = variant


def load_d2_validity_mask(
    init_date: str,
    init_hour: int,
    *,
    data_dir: Path,
    session: requests.Session,
    variant,
) -> dict | None:
    """The D2 product's validity mask (#462), cached beside the GRIB cache.

    Built ONCE from a delivered message's bitmap (an invariant of the
    product: any field carries the same bitmap) and saved; None when it
    cannot be had (logged), so callers fail open.
    """
    import numpy as np

    from weatherbrief.fetch.grib.decode import build_d2_validity_mask
    from weatherbrief.fetch.grib.icon_eu_fetch import (
        ensure_icon_native_grid,
        fetch_icon_eu_single_level,
        icon_native_feed,
    )

    native = icon_native_feed()
    cache_root = data_dir / ".cache" / "grib"
    # Native grid (#974): the mask is per cell of the grid it was built on,
    # so it lives in its own file and is rebuilt when DWD changes the grid.
    mask_path = cache_root / (
        f"{variant.slug}-validity-mask-native-v1.npz" if native
        else f"{variant.slug}-validity-mask-v1.npz"
    )
    mask: dict | None = None
    grid = None
    if native:
        grid = ensure_icon_native_grid(variant, init_date, init_hour, session, cache_root)
        if grid is None:
            logger.info("D2 native grid unavailable; keeping footprint-gate behaviour")
            return None
    try:
        if mask_path.exists():
            with np.load(mask_path) as npz:
                if native:
                    mask = {"uuid": str(npz["uuid"]), "valid": npz["valid"]}
                    if mask["uuid"] != grid.uuid:
                        mask = None  # DWD changed the grid: rebuild
                else:
                    mask = {"lats": npz["lats"], "lons": npz["lons"], "valid": npz["valid"]}
    except Exception:
        logger.warning("Failed to load cached D2 validity mask", exc_info=True)
        mask = None

    if mask is None:
        try:
            fetched = fetch_icon_eu_single_level(
                init_date, init_hour, [0], variables=["ceiling"],
                session=session, variant=variant,
            )
            grib_bytes = fetched.get(0)
            if grib_bytes:
                mask = build_d2_validity_mask(grib_bytes)
            if mask is not None:
                mask_path.parent.mkdir(parents=True, exist_ok=True)
                if "uuid" in mask:
                    np.savez_compressed(
                        mask_path, uuid=np.array(mask["uuid"]), valid=mask["valid"],
                    )
                else:
                    np.savez_compressed(
                        mask_path,
                        lats=mask["lats"], lons=mask["lons"], valid=mask["valid"],
                    )
        except Exception:
            logger.warning("Failed to build D2 validity mask", exc_info=True)
            mask = None

    if mask is None:
        logger.info("D2 validity mask unavailable; keeping bbox-gate behaviour")
    elif "uuid" in mask:
        mask["cache_root"] = str(cache_root)  # where its grid lives (#974)
    return mask


def _d2_corridor_mask_ok(
    route_points: list[RoutePoint],
    init_date: str,
    init_hour: int,
    *,
    data_dir: Path,
    session: requests.Session,
    variant,
) -> bool:
    """Domain-gate hardening (#462): corridor-buffer check against the D2 bitmap.

    The D2 regular-lat-lon product masks ~17% of cells (native domain is not a
    lat/lon rectangle, and the delivered files carry no rotated-pole metadata),
    so a route can pass the bbox gate yet clip masked corner cells. The
    validity mask (:func:`load_d2_validity_mask`) is required to hold the
    route's ENTIRE corridor buffer (not just the centreline).

    Returns False only when the mask POSITIVELY shows the corridor clipping
    masked cells (→ caller falls back to ICON-EU, all-or-nothing). Any failure
    to obtain the mask fails OPEN (True, logged): behaviour is then no worse
    than the pre-#462 bbox gate — corner points decode as unavailable rather
    than wrong — and a DWD hiccup on one probe file can't flip the whole slot.
    """
    from weatherbrief.fetch.grib.decode import d2_corridor_fully_valid

    mask = load_d2_validity_mask(
        init_date, init_hour, data_dir=data_dir, session=session, variant=variant,
    )
    if mask is None:
        return True

    ok = d2_corridor_fully_valid(
        mask,
        [rp.lat for rp in route_points],
        [rp.lon for rp in route_points],
    )
    if not ok:
        logger.info(
            "Route corridor clips masked ICON-D2 cells; falling back to ICON-EU",
        )
    return ok


def _prepare_icon_eu(
    cross_sections: list[RouteCrossSection],
    route_points: list[RoutePoint],
    departure_time: datetime,
    *,
    data_dir: Path,
    flight_duration_hours: float = 0.0,
    as_of_time: datetime | None = None,
    force_variant=None,
) -> tuple[_IconEuContext | None, str | None]:
    """Resolve the ICON run (EU or D2) for the icon slot and check eligibility.

    The ``icon`` slot is served by **ICON-D2** (2.2 km, convection-permitting)
    when the *whole* route fits the D2 domain AND a complete D2 run's 48h
    horizon reaches the flight-window end (issue #456 all-or-nothing gate);
    otherwise by **ICON-EU** exactly as before. Never a per-point mix.

    ``force_variant`` pins the variant (used by the total-D2-failure fallback to
    re-run cleanly on ICON-EU) and skips the D2 gate.

    Returns ``(context, skip_reason)``. When the context is None the enrichment
    is skipped; ``skip_reason`` classifies *why* so the fetch stage can emit an
    accurate diagnostic instead of the generic "unavailable for this model"
    warning:

    - ``"out_of_domain"`` — route lies outside the chosen grid (expected for
      non-European routes on the EU fallback).
    - ``"out_of_range"`` — flight window is beyond the chosen model's horizon
      (EU 120h / D2 48h).
    - ``None`` — no ICON sections, or a genuine failure (run-finder raised, or
      a run should exist but couldn't be probed); the generic warning stands.
    """
    from weatherbrief.fetch.grib.icon_eu_fetch import (
        ICON_D2,
        ICON_EU,
        compute_icon_eu_flight_window_hours,
        ensure_icon_native_grid,
        find_latest_icon_eu_run,
        icon_eu_window_out_of_range,
        icon_native_feed,
        route_in_icon_eu_domain,
    )

    icon_sections = [cs for cs in cross_sections if cs.model == ModelSource.ICON]
    if not icon_sections:
        logger.debug("No ICON cross-sections to enrich")
        return None, None

    session = _grib_session()
    cover_until = departure_time + timedelta(hours=flight_duration_hours)

    # Variant selection. Prefer ICON-D2 when the whole route fits its domain and
    # a complete D2 run covers the window; the run is resolved here (not
    # re-probed) so we never pick D2 without a usable run. Otherwise ICON-EU.
    variant = force_variant
    run_info: tuple[str, int] | None = None
    if variant is None:
        variant = ICON_EU
        if route_in_icon_eu_domain(route_points, ICON_D2):
            try:
                d2_run = find_latest_icon_eu_run(
                    departure_time, session=session, as_of_time=as_of_time,
                    cover_until=cover_until, variant=ICON_D2,
                )
            except Exception:
                logger.warning("Failed to find ICON-D2 run; using ICON-EU", exc_info=True)
                d2_run = None
            if d2_run is not None and not _d2_corridor_mask_ok(
                route_points, d2_run[0], d2_run[1],
                data_dir=data_dir, session=session, variant=ICON_D2,
            ):
                # Bbox passed but the corridor buffer clips bitmap-masked
                # corner cells (#462 domain-gate hardening) → same
                # all-or-nothing rule as the bbox gate: the whole slot runs
                # on ICON-EU, never a per-point mix.
                d2_run = None
            if d2_run is not None:
                variant, run_info = ICON_D2, d2_run
                logger.info(
                    "ICON slot sourced from ICON-D2 (route in D2 domain, run %s %02dz)",
                    d2_run[0], d2_run[1],
                )

    if not route_in_icon_eu_domain(route_points, variant):
        logger.info("Route outside %s domain, skipping ICON enrichment", variant.slug)
        return None, "out_of_domain"

    if run_info is None:
        try:
            run_info = find_latest_icon_eu_run(
                departure_time, session=session, as_of_time=as_of_time,
                cover_until=cover_until, variant=variant,
            )
        except Exception:
            logger.warning("Failed to find %s model run", variant.slug, exc_info=True)
            return None, None

    if run_info is None:
        # The run-finder returns None both when the window is past the model's
        # horizon and when a run should exist but the probe failed. Only the
        # former is an expected "out of range" skip — classify deterministically.
        if icon_eu_window_out_of_range(
            departure_time, flight_duration_hours, as_of_time, variant,
        ):
            logger.info("Flight window beyond %s horizon, skipping ICON enrichment", variant.slug)
            return None, "out_of_range"
        logger.info("No %s run found that covers the flight window", variant.slug)
        return None, None

    init_date, init_hour = run_info

    if icon_native_feed() and ensure_icon_native_grid(
        variant, init_date, init_hour, session, data_dir / ".cache" / "grib",
    ) is None:
        # Native feed (#974): without the grid's cell centres nothing decodes.
        # Same outcome as a failed run probe: the generic warning stands.
        return None, None

    forecast_hours = compute_icon_eu_flight_window_hours(
        init_date, init_hour, departure_time, flight_duration_hours, variant,
    )

    purge_old_runs(data_dir, model=variant.slug)
    run_dir = cache_dir_for_run(data_dir, init_date, init_hour, model=variant.slug)
    levels = list(range(variant.level_min, variant.level_max + 1))

    return _IconEuContext(
        init_date=init_date, init_hour=init_hour,
        forecast_hours=forecast_hours, run_dir=run_dir, levels=levels,
        point_lats=[rp.lat for rp in route_points],
        point_lons=[rp.lon for rp in route_points],
        session=session, variant=variant,
    ), None


def _prefetch_icon_eu_data(
    ctx: _IconEuContext,
    *,
    outer_workers: int | None = None,
    abort_if: Callable[[], bool] | None = None,
) -> bool:
    """Download ICON-EU GRIB2 data and cache to disk (no decode).

    Runs in a background thread while GFS enrichment proceeds.

    ``outer_workers`` overrides the concurrent-unit count for discretionary
    callers (the warm loop) that should keep a smaller memory/bandwidth
    footprint than an interactive briefing; ``None`` → the normal
    :func:`_icon_prefetch_workers` budget.

    ``abort_if`` is the warm loop's yield gate. It is consulted before the
    first download and again between every subsequent (fhour, variable) unit,
    but only while units remain to fetch: a True answer stops the prefetch and
    returns ``False``, leaving the units that already finished in the cache.

    Per-unit rather than once-per-call (#501): the single up-front check meant
    a warm pass one job into a flight could not step aside for another ~80 s,
    and that window is where a warming flight overlapping a briefing took the
    container to 5999/6144 MB on 2026-07-26. A fully-warmed context still has
    no jobs and completes regardless of the gate, so a resumption pass keeps
    its free cache-hit fast-forward (issue #490 / PR #498 review).

    Returns ``True`` when the prefetch ran to completion (including the
    no-jobs case), ``False`` when the gate stopped it.
    """
    with _grib_time("icon_prefetch"):
        return _prefetch_icon_eu_data_inner(
            ctx, outer_workers=outer_workers, abort_if=abort_if,
        )


def _icon_prefetch_workers() -> int:
    """Concurrent (fhour, variable) prefetch units. ``GRIB_ICON_PREFETCH_WORKERS``
    overrides; ``1`` restores the previous strictly-serial behaviour."""
    raw = os.environ.get("GRIB_ICON_PREFETCH_WORKERS", "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            logger.warning("Invalid GRIB_ICON_PREFETCH_WORKERS=%r, defaulting to 4", raw)
    return 4


def _prefetch_icon_eu_data_inner(
    ctx: _IconEuContext,
    *,
    outer_workers: int | None = None,
    abort_if: Callable[[], bool] | None = None,
) -> bool:
    """Download all uncached ICON-EU units for this run.

    Cold-cache fetch tail fix: the per-(fhour, variable) downloads used to run
    strictly one after another — 45 sequential units of ~1-3.5s each put the
    fetch stage's 130-226s prod tail almost entirely in this loop. Units are
    independent (distinct cache keys, atomic ``put_cached``), so they now run
    on a small outer pool. Each unit keeps its own inner per-level download
    pool, sized down so outer x inner stays within the session's connection
    pool (_POOL_MAXSIZE) for any worker setting. Memory stays bounded: at
    most ``outer`` per-variable buffers in flight, written to disk on
    completion.
    """
    from weatherbrief.fetch.grib.icon_eu_fetch import (
        fetch_icon_eu_per_level,
        fetch_icon_eu_per_variable,
        fetch_icon_eu_single_level,
        icon_cache_prefix,
        icon_cloud_diag_cache_key,
        icon_eu_previous_step,
        icon_explicit_conv_cache_key,
        icon_model_level_fetch_variables,
        icon_model_level_var_label,
        icon_model_level_var_legacy_label,
        ICON_SURFACE_VARIABLES,
        icon_surface_cache_key,
        icon_surface_steps,
    )
    from weatherbrief.fetch.grib.icon_zarr import (
        cache_model_level_blob,
        cached_model_level_entry,
    )

    variant = ctx.variant
    prefix = icon_cache_prefix(variant)
    diag_key = icon_cloud_diag_cache_key(variant)
    # Per-variant, plus opt-in extras (#530) — NOT the module-level ICON-EU
    # tuple, which would fetch EU's species list for D2 and drop qr/qs/qg.
    model_level_vars = icon_model_level_fetch_variables(variant)

    # Discretionary callers (the warm loop) pass an explicit outer_workers and
    # get HALF the shared connection pool, so a warm pass in flight leaves an
    # interactive briefing's prefetch the other half instead of racing it for
    # all 20 connections. Interactive callers keep the full budget.
    if outer_workers is not None:
        outer = max(1, outer_workers)
        budget = max(1, _POOL_MAXSIZE // 2)
    else:
        outer = _icon_prefetch_workers()
        budget = _POOL_MAXSIZE
    # Keep outer x inner within the connection budget for ALL outer values
    # (default 4 x 5 = 20), not just the default — a user-set
    # GRIB_ICON_PREFETCH_WORKERS must not silently exceed _POOL_MAXSIZE.
    inner = max(1, budget // outer) if outer > 1 else 8

    def _fetch_var(fhour: int, var: str, ck: str) -> None:
        try:
            with _grib_time("icon_prefetch_var"):
                per_var = fetch_icon_eu_per_variable(
                    ctx.init_date, ctx.init_hour, fhour,
                    levels=ctx.levels,
                    variables=[var],
                    session=ctx.session,
                    max_workers=inner,
                    variant=variant,
                )
            data = per_var.get(var)
            if data:
                # Whole-column variants (ICON-EU) convert to zarr (#705). Not
                # waited for: this briefing decodes the GRIB as before and the
                # conversion takes idle pool time, so a cold briefing is never
                # slower; the store serves the next briefing on this run.
                cache_model_level_blob(
                    ctx.run_dir, ck, data,
                    priority=DecodePriority.BACKGROUND, wait=False,
                )
        except Exception:
            logger.warning("Prefetch %s f%03d %s failed", variant.slug, fhour, var, exc_info=True)

    def _fetch_var_levels(fhour: int, var: str, levels: list[int]) -> None:
        # Per-level cache (#469): download the missing (var, level) files and
        # cache each under its own key so a later briefing needing more levels
        # tops up only what it lacks. One download pool for all levels of this
        # variable (same connection budget as _fetch_var).
        try:
            with _grib_time("icon_prefetch_var"):
                per_level = fetch_icon_eu_per_level(
                    ctx.init_date, ctx.init_hour, fhour,
                    levels=levels,
                    variables=[var],
                    session=ctx.session,
                    max_workers=inner,
                    variant=variant,
                )
            for (v, level), data in per_level.items():
                if data:
                    put_cached(
                        ctx.run_dir,
                        cache_key(fhour, icon_model_level_var_label(variant, v, level)),
                        data,
                    )
        except Exception:
            logger.warning(
                "Prefetch %s f%03d %s (per-level) failed",
                variant.slug, fhour, var, exc_info=True,
            )

    def _fetch_diag(fhour: int, ck: str) -> None:
        try:
            with _grib_time("icon_prefetch_cloud_diag"):
                fetched = fetch_icon_eu_single_level(
                    ctx.init_date, ctx.init_hour, [fhour],
                    session=ctx.session,
                    max_workers=inner,
                    variant=variant,
                )
            grib_bytes = fetched.get(fhour)
            if grib_bytes:
                put_cached(ctx.run_dir, ck, grib_bytes)
        except Exception:
            logger.warning("Prefetch %s cloud diag f%03d failed", variant.slug, fhour, exc_info=True)

    def _fetch_expl(fhour: int, var: str, ck: str) -> None:
        # Explicit-convection fields (#462) are fetched one variable per blob:
        # the decoder must know which physical field each blob holds (several
        # are multi-message sub-hourly files selected by stepRange, and DWD's
        # eccodes shortName mappings are not trustworthy for matching).
        try:
            with _grib_time("icon_prefetch_explicit_conv"):
                fetched = fetch_icon_eu_single_level(
                    ctx.init_date, ctx.init_hour, [fhour],
                    variables=[var],
                    session=ctx.session,
                    max_workers=inner,
                    variant=variant,
                )
            grib_bytes = fetched.get(fhour)
            if grib_bytes:
                put_cached(ctx.run_dir, ck, grib_bytes)
        except Exception:
            logger.warning(
                "Prefetch %s explicit-conv %s f%03d failed",
                variant.slug, var, fhour, exc_info=True,
            )

    def _fetch_surface(fhour: int, var: str, ck: str) -> None:
        # One file per surface variable (#912), cached on its own so a failed
        # download is a missing file rather than a short blob.
        try:
            with _grib_time("icon_prefetch_surface"):
                fetched = fetch_icon_eu_single_level(
                    ctx.init_date, ctx.init_hour, [fhour],
                    variables=[var],
                    session=ctx.session,
                    max_workers=1,
                    variant=variant,
                )
            grib_bytes = fetched.get(fhour)
            if grib_bytes:
                put_cached(ctx.run_dir, ck, grib_bytes)
        except Exception:
            logger.warning(
                "Prefetch %s surface %s f%03d failed",
                variant.slug, var, fhour, exc_info=True,
            )

    def _explicit_jobs(fhour: int) -> list[tuple]:
        return [
            (_fetch_expl, fhour, var, ck)
            for var in variant.explicit_conv_variables
            for ck in [cache_key(fhour, icon_explicit_conv_cache_key(var, variant))]
            if not is_cached(ctx.run_dir, ck)
        ]

    jobs: list[tuple] = []
    for fhour in ctx.forecast_hours:
        # Model-level data (t, qv, p, u, v, w, qc, qi, clc) — per variable.
        if variant.per_level_cache:
            # ICON-D2: cache one file per (variable, level), and IGNORE any
            # whole-column blob — both the per-variable one and the even-older
            # combined ``{prefix}_QC_QI_P``. Decode refuses to read them (their
            # level count is unverifiable, #478), so honouring them here would
            # deadlock the hour: prefetch would skip the per-level fetch because
            # a blob "covers" it, decode would then refuse the blob, and the
            # hour would be skipped forever until the blob aged out. Fetch only
            # the levels not already on disk (#469).
            for var in model_level_vars:
                missing = [
                    level for level in ctx.levels
                    if not is_cached(
                        ctx.run_dir,
                        cache_key(fhour, icon_model_level_var_label(variant, var, level)),
                    )
                ]
                if missing:
                    jobs.append((_fetch_var_levels, fhour, var, missing))
        elif is_cached(ctx.run_dir, cache_key(fhour, f"{prefix}_QC_QI_P")):
            # Whole-column variant: the even-older combined blob covers every
            # variable + level, so nothing model-level needs fetching.
            pass
        else:
            for var in model_level_vars:
                ck = cache_key(fhour, icon_model_level_var_legacy_label(variant, var))
                if cached_model_level_entry(ctx.run_dir, ck) is None:
                    jobs.append((_fetch_var, fhour, var, ck))

        # Single-level cloud diagnostics
        diag_ck = cache_key(fhour, diag_key)
        if not is_cached(ctx.run_dir, diag_ck):
            jobs.append((_fetch_diag, fhour, diag_ck))

        # Explicit-convection storm diagnostics (D2 only, #462)
        jobs.extend(_explicit_jobs(fhour))

    # Surface fields (#912), on the window hours plus one leading step for
    # the accumulated precipitation — every variant, D2 included.
    for fhour in icon_surface_steps(ctx.forecast_hours, variant):
        for var in ICON_SURFACE_VARIABLES:
            ck = cache_key(fhour, icon_surface_cache_key(var, variant))
            if not is_cached(ctx.run_dir, ck):
                jobs.append((_fetch_surface, fhour, var, ck))

    # One leading single-level step so the first window hour has a predecessor
    # (variant-level flag, #421/#462): rain_con (EU) needs it to de-accumulate
    # the first hour, and the D2 hourly echo top needs the previous file's
    # three quarter-hour windows. Single-level fetches only —
    # the model-level sounding list above is untouched. Each list is fetched
    # for the lead step only when that list is what needs the predecessor.
    if ctx.forecast_hours and variant.needs_predecessor_step:
        lead = icon_eu_previous_step(min(ctx.forecast_hours), variant)
        if lead is not None and lead not in ctx.forecast_hours:
            if "rain_con" in variant.cloud_diag_variables:
                lead_ck = cache_key(lead, diag_key)
                if not is_cached(ctx.run_dir, lead_ck):
                    jobs.append((_fetch_diag, lead, lead_ck))
            jobs.extend(_explicit_jobs(lead))

    if not jobs:
        return True

    # The yield gate is consulted between every download unit, not just once
    # ahead of the whole list (#501). Checking only once meant a warm pass that
    # had just entered a flight was committed to that flight's entire job list
    # — ~80 s during which its buffers and half the connection pool sit on top
    # of any briefing that starts, straight through the moment that briefing
    # peaks. Per-unit cuts the un-yieldable window to a single (fhour,
    # variable) download.
    #
    # Stopping part-way through a flight is safe: every finished unit is its
    # own atomic `put_cached`, so the next pass rebuilds the job list without
    # it (an `is_cached` skip) and fast-forwards to where this one stopped. The
    # caller leaves the run un-recorded on a False return, so that next pass is
    # guaranteed to come.
    def _yielding(done: int) -> bool:
        """Consult the gate; log and answer True when the pass must stop."""
        if abort_if is None or not abort_if():
            return False
        if done == 0:
            logger.info(
                "%s prefetch aborted before download (%d job(s) pending): "
                "yielding to an interactive refresh",
                variant.slug, len(jobs),
            )
        else:
            logger.info(
                "%s prefetch yielding to an interactive refresh after "
                "%d/%d unit(s): the finished units stay cached",
                variant.slug, done, len(jobs),
            )
        return True

    if _yielding(0):
        return False

    if outer == 1 or len(jobs) == 1:
        for done, (fn, *args) in enumerate(jobs):
            if done and _yielding(done):
                return False
            fn(*args)
        return True

    # Throttle submission to real completions so the gate governs this path
    # too. Interleaving the check between `submit()` calls is NOT enough:
    # submit() is non-blocking, so the whole loop finishes in well under a
    # millisecond while the gate's own state moves on the order of seconds —
    # every check would answer False and the pass would commit to the entire
    # job list anyway, just with a no-op check between each dispatch (PR #504
    # review). Keeping at most `outer` units in flight means the gate is
    # consulted at download-completion cadence, the only cadence at which it
    # can actually interject.
    #
    # Warm callers pass outer_workers=1 today and take the serial branch
    # above; this exists so the gate keeps working if that budget is ever
    # raised back to 2.
    with ThreadPoolExecutor(max_workers=outer, thread_name_prefix="icon-prefetch") as pool:
        pending: set[Future] = set()
        submitted = 0
        for done, (fn, *args) in enumerate(jobs):
            if done and _yielding(done):
                break
            while len(pending) >= outer:
                finished, pending = _futures_wait(
                    pending, return_when=FIRST_COMPLETED,
                )
                for fut in finished:
                    fut.result()  # jobs never raise; .result() surfaces bugs
            pending.add(_submit_with_context(pool, fn, *args))
            submitted += 1
        for fut in pending:
            fut.result()  # job functions never raise; .result() surfaces bugs
        return submitted == len(jobs)


def _decode_and_merge_icon_eu(
    ctx: _IconEuContext,
    cross_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
) -> tuple[int | None, str | None]:
    """Decode cached ICON-EU data and merge into cross-sections.

    Called after prefetch has cached all data to disk.
    """
    from weatherbrief.fetch.grib.icon_eu_fetch import (
        icon_cache_prefix,
        icon_model_level_var_label,
        icon_model_level_var_legacy_label,
    )
    from weatherbrief.fetch.grib.icon_zarr import cached_model_level_entry

    variant = ctx.variant
    prefix = icon_cache_prefix(variant)
    # The REQUIRED set (#530): opt-in extras such as tke are fetched but not
    # decoded, so a missing extra must not fail the completeness check below.
    model_level_vars = variant.model_level_variables
    icon_sections = [cs for cs in cross_sections if cs.model == ModelSource.ICON]

    # CLC-derived cloud layers are a time-VARYING forecast field, so keep each
    # forecast hour's own geometry (keyed by fhour) instead of collapsing to a
    # single per-point set. Each valid time is enriched with its own layers
    # below — reusing one hour's clouds for every hour was stale. (#441 #4)
    n_points = len(ctx.point_lats)
    clc_layers_by_fhour: dict[int, list[dict[str, float]]] = {}
    # Corridor cloud (#1131): CLC across the track, read with the route's P/CLC.
    corridor = _corridor_for(route_points)
    corridor_by_fhour: dict[int, Any] = {}

    # Build per-fhour decode jobs up-front. A given fhour either has the
    # legacy combined cache (one ``decode_icon_legacy`` job) or per-variable
    # caches (one ``decode_icon_chunked`` job); fhours with neither are
    # skipped. The decode bytes are read inside the worker.
    fhour_jobs: dict[int, tuple[str, tuple]] = {}
    for fhour in ctx.forecast_hours:
        # The even-older combined blob. Only whole-column variants may use it:
        # for a per-level variant it would re-open the very ambiguity the
        # per-level layout exists to close (see the per-variable note below).
        if not variant.per_level_cache:
            legacy_ck = cache_key(fhour, f"{prefix}_QC_QI_P")
            if is_cached(ctx.run_dir, legacy_ck):
                fhour_jobs[fhour] = (
                    "decode_icon_legacy",
                    (str(ctx.run_dir / legacy_ck), ctx.point_lats, ctx.point_lons),
                )
                continue

        # Each variable maps to a LIST of cache-file paths the worker
        # concatenates: a one-element whole-column blob (ICON-EU), else one file
        # per model level (ICON-D2 per-level cache, #469).
        #
        # COMPLETENESS (#478). An incomplete hour is SKIPPED for ICON entirely
        # rather than decoded partially: the GRIB sounding REPLACES the
        # Open-Meteo pressure levels wholesale, so a missing variable or a short
        # column silently reads as calm/clear/smooth rather than unavailable —
        # the failure this issue exists to prevent — and a decoded column
        # carries no marker distinguishing "not fetched" from "nothing there".
        # A missing hour is a state the pipeline already handles honestly.
        #
        # Two independent things have to hold:
        #  1. every required variable is present at all (checked for EVERY
        #     variant — a whole-column variant can lose a whole variable just as
        #     easily, and losing u/v alone is enough to flatten CAT to "smooth");
        #  2. for per-level variants, each variable has its FULL level set —
        #     every variable is requested over the same ``ctx.levels``, so this
        #     is just a count.
        #
        # A whole-column blob is NOT verifiable for (2): the writer concatenates
        # whatever levels arrived, so a partial download is cached under a key
        # that reports "present". That ambiguity is exactly why the heavier D2
        # column uses per-level instead — and why per-level variants refuse
        # legacy blobs outright rather than trusting them.
        var_paths: dict[str, list[str]] = {}
        incomplete: list[str] = []
        for var in model_level_vars:
            if not variant.per_level_cache:
                # The zarr store when converted on write (#705), else the blob.
                entry = cached_model_level_entry(
                    ctx.run_dir,
                    cache_key(fhour, icon_model_level_var_legacy_label(variant, var)),
                )
                if entry is not None:
                    var_paths[var] = [str(entry)]
                continue
            level_paths = [
                str(ctx.run_dir / cache_key(
                    fhour, icon_model_level_var_label(variant, var, level),
                ))
                for level in ctx.levels
                if is_cached(ctx.run_dir, cache_key(
                    fhour, icon_model_level_var_label(variant, var, level),
                ))
            ]
            if len(level_paths) < len(ctx.levels):
                incomplete.append(f"{var}:{len(level_paths)}/{len(ctx.levels)}")
                continue
            var_paths[var] = level_paths
        missing_vars = [v for v in model_level_vars if v not in var_paths]
        if var_paths and (incomplete or missing_vars):
            detail = ", ".join(
                incomplete + [f"{v}:absent" for v in missing_vars if v not in
                              {i.split(":")[0] for i in incomplete}]
            )
            logger.warning(
                "%s f%03d: incomplete model-level cache, skipping hour for ICON "
                "(%s) — next briefing refetches what's missing",
                variant.slug, fhour, detail,
            )
            continue
        if var_paths and not missing_vars:
            if corridor is not None:
                fhour_jobs[fhour] = (
                    "decode_icon_chunked_corridor",
                    (var_paths, ctx.point_lats, ctx.point_lons,
                     list(corridor.geometry.latitudes), list(corridor.geometry.longitudes),
                     corridor.geometry.samples_per_point),
                )
            else:
                fhour_jobs[fhour] = (
                    "decode_icon_chunked",
                    (var_paths, ctx.point_lats, ctx.point_lons),
                )

    # Fan out all fhour decodes in parallel — the dominant cost on this path.
    # Sequential dispatch was using only one pool worker even with workers>=2;
    # see issue #133 for the production timing analysis.
    fhours_with_jobs = list(fhour_jobs.keys())
    job_list = [fhour_jobs[fh] for fh in fhours_with_jobs]
    _grib_rss_mark("icon_fhour_pre")
    if job_list:
        with _grib_time("icon_parallel_decode"):
            raw_results = _dispatch_decode_parallel(job_list)
    else:
        raw_results = []
    _grib_rss_mark("icon_fhour_decoded")

    # Normalise: legacy returns just decoded points; chunked returns
    # (decoded, clc_layers). Build a fhour -> (decoded, clc) lookup.
    decoded_by_fhour: dict[int, tuple[
        list[dict[int, dict[str, float]]] | None,
        list[dict[str, float]],
    ] | None] = {}
    for fhour, (worker_name, _), raw in zip(fhours_with_jobs, job_list, raw_results):
        if worker_name == "decode_icon_legacy":
            # Fresh empty list per fhour — sharing a single sentinel would
            # alias all legacy fhours' clc_layers, a latent footgun if any
            # downstream merge ever writes back into the slot.
            decoded_by_fhour[fhour] = (raw, [{} for _ in range(n_points)])
        elif worker_name == "decode_icon_chunked_corridor":
            decoded, clc_layers, corridor_by_fhour[fhour] = raw
            decoded_by_fhour[fhour] = (decoded, clc_layers)
        else:
            decoded, clc_layers = raw
            decoded_by_fhour[fhour] = (decoded, clc_layers)

    # Surface fields (#912) before the sounding: the GRIB-primary column takes
    # its height datum from the model's own MSLP when no Open-Meteo levels sit
    # underneath to borrow one from.
    surface_by_fhour = _decode_icon_surface(ctx)

    # Merge in forecast_hours order so the existing valid-time invariants hold.
    total_enriched = 0
    for fhour in ctx.forecast_hours:
        res = decoded_by_fhour.get(fhour)
        if res is None:
            continue
        decoded_points, clc_layers = res
        if not decoded_points:
            continue

        # Keep THIS forecast hour's own CLC-derived layers (per valid time).
        if any(clc_layers):
            clc_layers_by_fhour[fhour] = clc_layers

        valid_utc = _forecast_hour_to_utc(ctx.init_date, ctx.init_hour, fhour)
        if corridor is not None:
            corridor.add("icon", variant.slug, valid_utc, corridor_by_fhour.pop(fhour, None))
        surface_points = surface_by_fhour.get(fhour) or []
        replaced = _replace_pressure_levels_from_grib(
            icon_sections, all_forecasts, route_points, decoded_points,
            valid_utc=valid_utc, model_source=ModelSource.ICON,
            msl_hpa_per_point=[
                raw.get("pmsl") / 100.0 if raw.get("pmsl") is not None else None
                for raw in surface_points
            ],
        )
        total_enriched += replaced
        del decoded_points
        # Release the decoded_points reference (already del'd locally). The
        # clc_layers list is now owned by ``clc_layers_by_fhour`` (small: a few
        # float bases/tops per point), so it stays alive until enrichment.
        decoded_by_fhour[fhour] = None
    _grib_gc("icon_eu")
    _grib_rss_mark("icon_fhour_post_gc")

    if not total_enriched:
        logger.warning("No %s GRIB2 data retrieved for enrichment", variant.slug)
        if corridor is not None:
            corridor.reset("icon")
        return None, None

    logger.info(
        "GRIB2 ICON full sounding replacement (%s): %d hourly entries replaced",
        variant.slug, total_enriched,
    )

    # Cloud diagnostics (ceiling, convective base/top) from single-level files.
    # Pass CLC-derived layer boundaries to fill missing NWP base/top.
    _enrich_icon_eu_cloud_diagnostics(
        icon_sections, all_forecasts, route_points,
        ctx.init_date, ctx.init_hour, ctx.forecast_hours,
        ctx.run_dir, ctx.point_lats, ctx.point_lons, ctx.session,
        clc_layers_by_fhour=clc_layers_by_fhour, variant=variant,
        surface_by_fhour=surface_by_fhour,
    )

    # Explicit-convection storm diagnostics (ICON-D2 only, #462). Failure here
    # never triggers the total-failure EU fallback: the D2 sounding replacement
    # above already succeeded, and a missing explicit channel is an honest
    # "explicit assessment unavailable" per hour, not a broken slot.
    if variant.explicit_conv_variables:
        _enrich_icon_d2_explicit_convective(
            icon_sections, all_forecasts, route_points,
            ctx.init_date, ctx.init_hour, ctx.forecast_hours,
            ctx.run_dir, ctx.point_lats, ctx.point_lons, ctx.session,
            variant=variant,
        )

    return _run_info_to_timestamp(ctx.init_date, ctx.init_hour), None


def _decode_icon_surface(ctx: _IconEuContext) -> dict[int, list[dict[str, float]]]:
    """Decode the cached ICON surface files for every surface step (#912).

    Returns ``{fhour: [per-point raw dict keyed by DWD variable name]}`` for
    the window hours plus the leading step (accumulation seed). A step with
    no cached surface file is absent. Decodes fan out on the decode pool, one
    job per step; files the prefetch could not get are fetched here first
    (the cache-miss path the cloud diagnostics use too).
    """
    from weatherbrief.fetch.grib.icon_eu_fetch import (
        ICON_SURFACE_VARIABLES,
        fetch_icon_eu_single_level,
        icon_surface_cache_key,
        icon_surface_steps,
    )

    variant = ctx.variant
    steps = icon_surface_steps(ctx.forecast_hours, variant)
    job_steps: list[int] = []
    jobs: list[tuple[str, tuple]] = []
    for fhour in steps:
        var_paths: dict[str, str] = {}
        for var in ICON_SURFACE_VARIABLES:
            ck = cache_key(fhour, icon_surface_cache_key(var, variant))
            if not is_cached(ctx.run_dir, ck):
                try:
                    fetched = fetch_icon_eu_single_level(
                        ctx.init_date, ctx.init_hour, [fhour], variables=[var],
                        session=ctx.session, max_workers=1, variant=variant,
                    )
                    grib_bytes = fetched.get(fhour)
                    if grib_bytes:
                        put_cached(ctx.run_dir, ck, grib_bytes)
                except Exception:
                    logger.warning(
                        "Failed to fetch %s surface %s f%03d",
                        variant.slug, var, fhour, exc_info=True,
                    )
            if is_cached(ctx.run_dir, ck):
                var_paths[var] = str(ctx.run_dir / ck)
        if not var_paths:
            continue
        missing = [v for v in ICON_SURFACE_VARIABLES if v not in var_paths]
        if missing:
            logger.info(
                "%s f%03d surface: %d/%d variables (missing: %s)",
                variant.slug, fhour, len(var_paths), len(ICON_SURFACE_VARIABLES),
                ", ".join(missing),
            )
        job_steps.append(fhour)
        jobs.append(("decode_icon_surface", (var_paths, ctx.point_lats, ctx.point_lons)))

    if not jobs:
        logger.warning("No %s surface fields available", variant.slug)
        return {}
    with _grib_time("icon_surface_decode"):
        results = _dispatch_decode_parallel(jobs)
    return {
        fhour: decoded for fhour, decoded in zip(job_steps, results) if decoded
    }


# Instantaneous ICON surface fields, written at the matching valid hour
# (#912). The cover and CAPE come from the same step's cloud diagnostics
# (clct/clcl/clcm/clch, cape_ml); the rest from the per-variable surface files.
_ICON_HOURLY_INSTANT_FIELDS: tuple[str, ...] = (
    "temperature_2m_c",
    "dewpoint_2m_c",
    "relative_humidity_2m_pct",
    "wind_speed_10m_kt",
    "wind_direction_10m_deg",
    "wind_gusts_10m_kt",
    "pressure_msl_hpa",
    "surface_pressure_hpa",
    "visibility_m",
    "freezing_level_m",
    "cape_jkg",
    "cloud_cover_pct",
    "cloud_cover_low_pct",
    "cloud_cover_mid_pct",
    "cloud_cover_high_pct",
)

# De-accumulated ICON fields, spread as a per-hour rate over (prev, valid].
# rain = grid-scale rain (rain_gsp), showers = the convection scheme's rain +
# snow (rain_con + snow_con), snowfall = all snow (snow_gsp + snow_con) in cm
# at Open-Meteo's 0.7 cm per mm water, as for ECMWF.
_ICON_HOURLY_RATE_FIELDS: tuple[str, ...] = (
    "precipitation_mm",
    "rain_mm",
    "showers_mm",
    "snowfall_cm",
)


def _icon_surface_rates(
    raw: dict[str, float],
    prev: dict[str, float] | None,
    window_h: float | None,
) -> dict[str, float]:
    """Per-hour precipitation rates for one point from two accumulated steps.

    A field is produced only when every component it sums is present at both
    steps: a missing component makes the field None (unknown), never a smaller
    number that would read as drier than the model said.
    """
    from weatherbrief.units import SNOW_CM_PER_MM_WATER

    if prev is None or window_h is None or window_h <= 0:
        return {}

    def _rate(var: str) -> float | None:
        cur, before = raw.get(var), prev.get(var)
        if cur is None or before is None:
            return None
        return max(0.0, (cur - before) / window_h)

    out: dict[str, float] = {}
    tot = _rate("tot_prec")
    if tot is not None:
        out["precipitation_mm"] = tot
    rain = _rate("rain_gsp")
    if rain is not None:
        out["rain_mm"] = rain
    rain_con, snow_con, snow_gsp = _rate("rain_con"), _rate("snow_con"), _rate("snow_gsp")
    if rain_con is not None and snow_con is not None:
        out["showers_mm"] = rain_con + snow_con
    if snow_gsp is not None and snow_con is not None:
        out["snowfall_cm"] = (snow_gsp + snow_con) * SNOW_CM_PER_MM_WATER
    return out


def _icon_diag_surface_fields(diag: NWPCloudDiagnostics | None) -> dict[str, float]:
    """The HourlyForecast cover / CAPE fields an ICON step's diagnostics give."""
    if diag is None:
        return {}
    pairs = (
        ("cloud_cover_pct", diag.total_cover_pct),
        ("cloud_cover_low_pct", diag.low.cover_pct if diag.low else None),
        ("cloud_cover_mid_pct", diag.mid.cover_pct if diag.mid else None),
        ("cloud_cover_high_pct", diag.high.cover_pct if diag.high else None),
        ("cape_jkg", diag.ml_cape_jkg),
    )
    return {k: v for k, v in pairs if v is not None}


def _write_surface_step(
    hourly_list: list[HourlyForecast],
    inst: dict,
    rate: dict,
    *,
    inst_fields: tuple[str, ...],
    rate_fields: tuple[str, ...],
    valid_utc: datetime,
    prev_valid_utc: datetime | None,
) -> None:
    """Fill one GRIB step's surface values into a point's empty hourly fields.

    Instantaneous values land on the hour matching ``valid_utc``; per-hour
    rates on every hour in ``(prev_valid_utc, valid_utc]``. Fill-only: an
    Open-Meteo value already there is kept.
    """
    for h in hourly_list:
        if inst and _matches_valid_time(h.time, valid_utc):
            _fill_fields(h, inst, inst_fields)
        if rate and prev_valid_utc is not None:
            ht = h.time if h.time.tzinfo else h.time.replace(tzinfo=timezone.utc)
            if prev_valid_utc < ht <= valid_utc:
                _fill_fields(h, rate, rate_fields)


def _enrich_icon_eu_cloud_diagnostics(
    icon_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    init_date: str,
    init_hour: int,
    forecast_hours: list[int],
    run_dir: Path,
    point_lats: list[float],
    point_lons: list[float],
    session: requests.Session,
    *,
    clc_layers_by_fhour: dict[int, list[dict[str, float]]] | None = None,
    variant=None,
    surface_by_fhour: dict[int, list[dict[str, float]]] | None = None,
) -> None:
    """Enrich ICON forecasts with single-level cloud diagnostics (ceiling, etc.).

    If *clc_layers_by_fhour* is provided (CLC-derived cloud layer boundaries
    from model-level data, keyed by forecast hour), missing ``base_ft``/
    ``top_ft`` on low/mid/high NWPCloudLayerDiag are filled from THAT forecast
    hour's geometry — clouds evolve over time, so each valid time uses its own.

    *variant* selects ICON-EU vs ICON-D2 URL/cache conventions (defaults to EU).

    *surface_by_fhour* (#912, from :func:`_decode_icon_surface`) is written
    onto the same hourlies afterwards, together with each step's cover and
    CAPE from these diagnostics, so the slot carries every surface field
    without Open-Meteo. Both land before the time fill, which reads the
    diagnostics as its GRIB-anchor marker.
    """
    from weatherbrief.fetch.grib.decode import build_icon_cloud_diagnostics
    from weatherbrief.fetch.grib.icon_eu_fetch import (
        ICON_EU,
        fetch_icon_eu_single_level,
        icon_cloud_diag_cache_key,
        icon_eu_conv_rain_rate_mm_h,
        icon_eu_previous_step,
    )

    if variant is None:
        variant = ICON_EU
    diag_key = icon_cloud_diag_cache_key(variant)

    # Prepend one leading step so the first window hour has a predecessor to
    # de-accumulate rain_con against, then walk steps in sorted order carrying
    # the previous accumulated value + valid time — a direct port of the ECMWF
    # a1 loop (#421). The leading step is a harmless no-op for enrichment:
    # _matches_valid_time never matches an out-of-window hourly, so it only
    # seeds the de-accumulation state.
    steps = sorted(set(forecast_hours))
    if steps and "rain_con" in variant.cloud_diag_variables:
        lead = icon_eu_previous_step(steps[0], variant)
        if lead is not None and lead not in steps:
            steps.insert(0, lead)

    n_points = len(point_lats)
    # None = no prior step for that point (unknown, missing-data-safe for the
    # firing gate). Not 0.0 — a real 0.0 would actively hold a tower down.
    prev_rain_con_per_point: list[float | None] = [None] * n_points
    prev_valid_utc: datetime | None = None
    diag_by_fhour: dict[int, list[NWPCloudDiagnostics | None]] = {}

    total_enriched = 0
    for fhour in steps:
        ck = cache_key(fhour, diag_key)
        if not is_cached(run_dir, ck):
            try:
                fetched = fetch_icon_eu_single_level(
                    init_date, init_hour, [fhour], session=session,
                    variant=variant,
                )
                grib_bytes = fetched.get(fhour)
                if grib_bytes:
                    put_cached(run_dir, ck, grib_bytes)
            except Exception:
                logger.warning("Failed to fetch ICON-EU cloud diagnostics f%03d", fhour, exc_info=True)
                continue
        if not is_cached(run_dir, ck):
            continue

        cache_path = run_dir / ck
        with _grib_time("icon_cloud_diag_decode"):
            decoded_points = _dispatch_decode(
                "decode_icon_cloud_diag",
                str(cache_path), point_lats, point_lons,
            )
        if not decoded_points:
            continue

        diagnostics_per_point = [build_icon_cloud_diagnostics(raw) for raw in decoded_points]

        valid_utc = _forecast_hour_to_utc(init_date, init_hour, fhour)

        # Convective precip rate (#421): rain_con is accumulated since init
        # (kg/m² ≡ mm), so difference it against the previous step and inject the
        # mm/h rate onto the just-built diagnostics so it rides the same
        # forward-fill / spatial-interp path as the rest of the cloud
        # diagnostics. Compute the window from the two valid times — ICON drops
        # to 3-hourly past +78h. The rate helper does the mm/h conversion
        # (already mm — NO ×1000, unlike ECMWF `cp`) and the None-vs-0.0
        # missing-data handling.
        window_h: float | None = None
        if prev_valid_utc is not None:
            _dh = (valid_utc - prev_valid_utc).total_seconds() / 3600.0
            if _dh > 0:
                window_h = _dh
        for i, raw in enumerate(decoded_points):
            diag_i = diagnostics_per_point[i]
            if diag_i is None:
                continue
            rate = icon_eu_conv_rain_rate_mm_h(
                raw.get("conv_rain_kg_m2"), prev_rain_con_per_point[i], window_h,
            )
            if rate is not None:
                # Reconstruct rather than mutate so the NWPCloudDiagnostics
                # immutability contract holds (review #284).
                diagnostics_per_point[i] = diag_i.model_copy(
                    update={"convective_precip_mm_h": rate}
                )
        # Carry this step's cumulative rain_con + valid time forward. Assign
        # unconditionally: a point that lacks rain_con at this step (e.g. the DWD
        # rain_con file failed for this hour while the other cloud-diag vars
        # succeeded, or the point is uncovered) resets its predecessor to None,
        # so the NEXT step differences against nothing → None (missing-data-safe)
        # rather than dividing a multi-step accumulation delta by a single-step
        # window and silently inflating the rate. prev_valid_utc advances every
        # processed step, so a stale predecessor value would otherwise desync
        # from the window (review on 6c5555a).
        for i, raw in enumerate(decoded_points):
            prev_rain_con_per_point[i] = raw.get("conv_rain_kg_m2")
        prev_valid_utc = valid_utc

        # Fill missing layer base/top from THIS forecast hour's CLC geometry.
        clc_for_hour = clc_layers_by_fhour.get(fhour) if clc_layers_by_fhour else None
        if clc_for_hour:
            for pt_idx, diag in enumerate(diagnostics_per_point):
                if diag is None or pt_idx >= len(clc_for_hour):
                    continue
                clc = clc_for_hour[pt_idx]
                if not clc:
                    continue
                for band in ("low", "mid", "high"):
                    layer = getattr(diag, band)
                    if layer.base_ft is None and f"{band}_base_ft" in clc:
                        layer.base_ft = clc[f"{band}_base_ft"]
                    if layer.top_ft is None and f"{band}_top_ft" in clc:
                        layer.top_ft = clc[f"{band}_top_ft"]
        diag_by_fhour[fhour] = diagnostics_per_point

        # Use _apply_cloud_diagnostics_to_sections with GFS-priority guard
        for cs in icon_sections:
            for point_idx, wf in enumerate(cs.point_forecasts):
                if point_idx >= len(diagnostics_per_point):
                    break
                diag = diagnostics_per_point[point_idx]
                if diag is None:
                    continue
                for hourly in wf.hourly:
                    if not _matches_valid_time(hourly.time, valid_utc):
                        continue
                    if hourly.nwp_cloud_diagnostics is None:
                        _apply_cloud_diagnostics(hourly, diag)
                        total_enriched += 1

        # Also enrich waypoint-only forecasts
        wp_diag_lookup: dict[str, NWPCloudDiagnostics] = {}
        for rp, diag in zip(route_points, diagnostics_per_point):
            if rp.waypoint_icao and diag is not None:
                wp_diag_lookup[rp.waypoint_icao] = diag

        for wf in all_forecasts:
            if wf.model.value != "icon":
                continue
            diag = wp_diag_lookup.get(wf.waypoint.icao)
            if diag is None:
                continue
            for hourly in wf.hourly:
                if not _matches_valid_time(hourly.time, valid_utc):
                    continue
                if hourly.nwp_cloud_diagnostics is None:
                    _apply_cloud_diagnostics(hourly, diag)

        del decoded_points
        del diagnostics_per_point
        del wp_diag_lookup
        _grib_gc("icon_eu_cloud_diag")

    if total_enriched:
        logger.info(
            "ICON-EU enrichment: %d hourly entries enriched with cloud diagnostics",
            total_enriched,
        )
    else:
        logger.debug("No ICON-EU cloud diagnostic GRIB2 data retrieved")

    if surface_by_fhour:
        _apply_icon_surface_to_sections(
            icon_sections, all_forecasts, route_points,
            init_date, init_hour, surface_by_fhour, diag_by_fhour,
        )


def _apply_icon_surface_to_sections(
    icon_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    init_date: str,
    init_hour: int,
    surface_by_fhour: dict[int, list[dict[str, float]]],
    diag_by_fhour: dict[int, list[NWPCloudDiagnostics | None]],
) -> None:
    """Write ICON surface fields onto the icon slot's hourlies (#912).

    Walks the surface steps in order. Instantaneous fields go on the matching
    valid hour, into empty fields only: a slot that still has Open-Meteo
    values underneath (not GRIB-primary) keeps them exactly as before, so the
    fallback path is unchanged. Accumulated precipitation is
    differenced against the previous step and spread as a per-hour rate over
    ``(prev, valid]``; the leading step only seeds that difference. A point
    missing a value at one step resets its predecessor, so the next step reads
    unknown rather than a multi-step total divided by one window.
    """
    from weatherbrief.analysis.visibility.selection import derived_visibility_m
    from weatherbrief.fetch.grib.decode import build_icon_surface_snapshot
    from weatherbrief.fetch.grib.icon_eu_fetch import (
        ICON_SURFACE_ACCUMULATED,
        icon_native_feed,
    )

    # The v1 feed has no VIS (#974): the selected derived method stands in,
    # for every hour of the slot (#979 phase 3, meteorology-decisions §89).
    # On the legacy feed DWD's own VIS is used and nothing is derived, so the
    # two never mix inside one slot.
    derive_vis = icon_native_feed()
    n_points = len(route_points)
    prev_raw: list[dict[str, float] | None] = [None] * n_points
    prev_valid_utc: datetime | None = None
    wp_idx = {
        rp.waypoint_icao: i for i, rp in enumerate(route_points) if rp.waypoint_icao
    }
    written = 0
    for fhour in sorted(surface_by_fhour):
        points = surface_by_fhour[fhour]
        diags = diag_by_fhour.get(fhour) or []
        valid_utc = _forecast_hour_to_utc(init_date, init_hour, fhour)
        window_h = (
            (valid_utc - prev_valid_utc).total_seconds() / 3600.0
            if prev_valid_utc is not None else None
        )
        inst_snaps: list[dict] = []
        rate_snaps: list[dict] = []
        for i in range(n_points):
            raw = points[i] if i < len(points) else {}
            inst = {
                k: v for k, v in build_icon_surface_snapshot(raw).items()
                if v is not None
            }
            inst.update(_icon_diag_surface_fields(diags[i] if i < len(diags) else None))
            # On v1 this guard is always true (no VIS). An Open-Meteo value
            # already on a fallback point survives because _write_surface_step
            # fills empty fields only (test_icon_v1_never_overwrites_...).
            if derive_vis and "visibility_m" not in inst:
                vis = derived_visibility_m(ModelSource.ICON.value, inst)
                if vis is not None:
                    inst["visibility_m"] = vis
            if fhour == 0:
                # vmax_10m is the maximum since the previous output step, so
                # step 0 has no gust (DWD publishes 0): leave it empty rather
                # than write a calm the run never forecast, as _icon_rows does
                # for snapshots (#958).
                inst.pop("wind_gusts_10m_kt", None)
            inst_snaps.append(inst)
            rate_snaps.append(_icon_surface_rates(raw, prev_raw[i], window_h))
            prev_raw[i] = (
                {k: raw[k] for k in ICON_SURFACE_ACCUMULATED if k in raw} or None
            )

        def _write(wf: WaypointForecast, i: int) -> None:
            _write_surface_step(
                wf.hourly, inst_snaps[i], rate_snaps[i],
                inst_fields=_ICON_HOURLY_INSTANT_FIELDS,
                rate_fields=_ICON_HOURLY_RATE_FIELDS,
                valid_utc=valid_utc, prev_valid_utc=prev_valid_utc,
            )

        for cs in icon_sections:
            for i, wf in enumerate(cs.point_forecasts[:n_points]):
                _write(wf, i)
                written += 1
        for wf in all_forecasts:
            if wf.model != ModelSource.ICON:
                continue
            i = wp_idx.get(wf.waypoint.icao)
            if i is not None:
                _write(wf, i)
        prev_valid_utc = valid_utc

    logger.info(
        "ICON surface from GRIB: %d steps written onto %d point series",
        len(surface_by_fhour), written,
    )


# ---------------------------------------------------------------------------
# ICON-D2 explicit-convection enrichment (#462)
# ---------------------------------------------------------------------------


def _echo_top_pa_to_ft(pa: float, hourly: HourlyForecast) -> float:
    """Convert an echo-top pressure (Pa) to feet using the hour's own column.

    Height is linear in log-pressure between the two column levels bracketing
    the target. A deep D2 echo can sit ABOVE the aviation pressure slice, so
    the nearest two levels carry a short extrapolation rather than silently
    switching the datum to ISA pressure altitude mid-field (PR #465's
    approach, adopted here): a metre-datum column and an ISA column disagree
    by hundreds of feet, and flipping between them across route points would
    make echo tops incomparable. ISA remains the fallback only when the hour
    has fewer than two usable levels — the ICON model-level replacement
    derives its heights later, in sounding analysis.

    The echo top is a depth/character detail, never a clearance input, so the
    extrapolation's error at the extremes is acceptable and documented.
    """
    import math as _math

    from weatherbrief.models.analysis import pressure_pa_to_altitude_ft

    hpa = pa / 100.0
    levels = sorted(
        (
            lv for lv in hourly.pressure_levels
            if lv.geopotential_height_m is not None and lv.pressure_hpa > 0
        ),
        key=lambda lv: lv.pressure_hpa,  # ascending hPa (high→low altitude)
    )
    if hpa > 0 and len(levels) >= 2:
        if hpa <= levels[0].pressure_hpa:
            pair = (levels[0], levels[1])          # above the slice: extrapolate up
        elif hpa >= levels[-1].pressure_hpa:
            pair = (levels[-2], levels[-1])        # below the slice: extrapolate down
        else:
            pair = next(
                (
                    (above, below)
                    for above, below in zip(levels, levels[1:])
                    if above.pressure_hpa <= hpa <= below.pressure_hpa
                ),
                (levels[0], levels[1]),
            )
        above, below = pair
        span = _math.log(below.pressure_hpa) - _math.log(above.pressure_hpa)
        # Duplicate pressures would divide by zero. Today's level constants are
        # strictly distinct, but this runs inside the per-hour attach loop with
        # no try/except above it, so a degenerate column must not abort the
        # whole enrichment pass (PR #463 review round 2).
        if span != 0.0:
            frac = (_math.log(hpa) - _math.log(above.pressure_hpa)) / span
            z_m = above.geopotential_height_m + frac * (
                below.geopotential_height_m - above.geopotential_height_m
            )
            return round(z_m * _M_TO_FT)
    return round(pressure_pa_to_altitude_ft(pa))


def icon_d2_explicit_conv_var_paths(
    run_dir: Path,
    init_date: str,
    init_hour: int,
    fhour: int,
    session: requests.Session,
    *,
    variant,
    variables: tuple[str, ...] | None = None,
) -> dict[str, str]:
    """Cache step *fhour*'s ICON-D2 explicit-conv files; ``{var: cached path}``.

    One blob per variable under ``icon_explicit_conv_cache_key`` (#462), so the
    briefing prefetch, the briefing enrichment and the snapshot path (#953)
    read and write the same files. *variables* narrows the set (default: all
    of the variant's). A variable whose download fails is logged and left
    out: the payload then reads that channel as unavailable.
    """
    from weatherbrief.fetch.grib.icon_eu_fetch import (
        fetch_icon_eu_single_level,
        icon_explicit_conv_cache_key,
    )

    var_paths: dict[str, str] = {}
    for var in variant.explicit_conv_variables if variables is None else variables:
        ck = cache_key(fhour, icon_explicit_conv_cache_key(var, variant))
        if not is_cached(run_dir, ck):
            try:
                fetched = fetch_icon_eu_single_level(
                    init_date, init_hour, [fhour], variables=[var],
                    session=session, variant=variant,
                )
                grib_bytes = fetched.get(fhour)
                if grib_bytes:
                    put_cached(run_dir, ck, grib_bytes)
            except Exception:
                logger.warning(
                    "Failed to fetch ICON-D2 explicit-conv %s f%03d",
                    var, fhour, exc_info=True,
                )
        if is_cached(run_dir, ck):
            var_paths[var] = str(run_dir / ck)
    return var_paths


@dataclass
class IconD2ExplicitStep:
    """One step's explicit-convection payloads, one per point (#462, #953).

    ``echo_pa`` is the hourly echo-top pressure per point (None when
    incomplete or no echo): its conversion to feet needs the hour's own
    column, so :func:`attach_icon_d2_explicit` does it on attach.
    ``quarters`` is the per-point quarter-window state to seed the next step.
    """

    fhour: int
    payloads: list
    echo_pa: list[float | None]
    quarters: list[dict[int, tuple[float | None, bool]]]


def build_icon_d2_explicit_step(
    fhour: int,
    decoded_points: list[dict] | None,
    n_points: int,
    prev: IconD2ExplicitStep | None = None,
) -> IconD2ExplicitStep:
    """Assemble one step's per-point explicit payloads from its corridor decode.

    The one place the payload is built, for the briefing enrichment and the
    snapshot rows alike (#953):

    - constructs the HOURLY echo top for valid hour H as the minimum pressure
      across the four 15-min windows ending at H−45, H−30, H−15 and H minutes
      — three from file f(H−1) (*prev*, used only when it is step H−1), one
      from f(H). A missing/invalid quarter degrades ``echo_top_complete`` and
      yields no echo top (never a partial min presented as the hourly value);
    - ALWAYS yields a payload per point, even when every channel failed (all
      None, all completeness flags False): payload presence is the
      explicit-convection mode signal (see below).

    *decoded_points* None or empty (no file cached, decode failed) reads as
    every channel unavailable.
    """
    from weatherbrief.models import NWPExplicitConvectiveDiagnostics

    if not decoded_points:
        decoded_points = [{"echotop_quarters": {}} for _ in range(n_points)]
    contiguous = prev is not None and fhour - prev.fhour == 1

    # The four quarter windows covering (H−1, H], as end-minutes since init.
    hour_end_m = fhour * 60
    prev_file_quarter_minutes = (hour_end_m - 45, hour_end_m - 30, hour_end_m - 15)

    payloads: list[NWPExplicitConvectiveDiagnostics] = []
    echo_pa_per_point: list[float | None] = []
    quarters_per_point: list[dict[int, tuple[float | None, bool]]] = []
    for i in range(n_points):
        point = decoded_points[i] if i < len(decoded_points) else {}
        dbz_val, dbz_valid = point.get("dbz_ctmax", (None, False))
        lpi_val, lpi_valid = point.get("lpi_max", (None, False))
        w_val, w_valid = point.get("w_ctmax", (None, False))
        uh_val, uh_valid = point.get("uh_max", (None, False))

        # Hourly echo top: min over exactly the four quarters ending in
        # (H−1, H]. Quarters must all be present AND corridor-valid;
        # value None with valid=True is a real "no echo" quarter.
        quarters: list[tuple[float | None, bool]] = []
        if contiguous and i < len(prev.quarters):
            quarters.extend(
                prev.quarters[i].get(m, (None, False))
                for m in prev_file_quarter_minutes
            )
        else:
            quarters.extend((None, False) for _ in prev_file_quarter_minutes)
        quarters.append(
            point.get("echotop_quarters", {}).get(hour_end_m, (None, False))
        )
        echo_complete = all(valid for _v, valid in quarters)
        echo_pa: float | None = None
        if echo_complete:
            echoes = [v for v, _valid in quarters if v is not None]
            if echoes:
                echo_pa = min(echoes)

        lpi = lpi_val if lpi_valid else None
        w = w_val if w_valid else None
        uh = uh_val if uh_valid else None
        # ALWAYS attach a payload — even when every channel failed. Payload
        # presence is the explicit-convection mode signal: with no payload
        # the analysis layer would silently fall back to the parameterized
        # assess_convective_nwp path, which on D2 (no scheme fields fetched,
        # #461) structurally reads as a QUIET scheme — turning a one-hour
        # fetch hiccup into a fake-quiet convective read instead of
        # "explicit assessment unavailable" (#463 review, Critical 1; the
        # snapshot rows did exactly that until #953).
        payloads.append(NWPExplicitConvectiveDiagnostics(
            source="icon_d2",
            reflectivity_hour_max_dbz=dbz_val if dbz_valid else None,
            lightning_potential_hour_max_jkg=lpi,
            updraft_hour_max_ms=w,
            updraft_helicity_2_8km_hour_max_m2s2=uh,
            detection_complete=dbz_valid,
            strength_complete=(lpi is not None and w is not None),
            echo_top_complete=echo_complete,
        ))
        echo_pa_per_point.append(echo_pa)
        quarters_per_point.append(dict(point.get("echotop_quarters", {})))

    return IconD2ExplicitStep(
        fhour=fhour, payloads=payloads, echo_pa=echo_pa_per_point,
        quarters=quarters_per_point,
    )


def attach_icon_d2_explicit(
    hourly: HourlyForecast, payload, echo_pa: float | None,
) -> bool:
    """Set *hourly*'s explicit payload, with the echo top in feet from its own
    column. False (and no change) when the hour already carries one."""
    if payload is None or hourly.explicit_convective_diagnostics is not None:
        return False
    if echo_pa is not None:
        payload = payload.model_copy(update={
            "echo_top_18dbz_ft": _echo_top_pa_to_ft(echo_pa, hourly),
        })
    hourly.explicit_convective_diagnostics = payload
    return True


def _enrich_icon_d2_explicit_convective(
    icon_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    init_date: str,
    init_hour: int,
    forecast_hours: list[int],
    run_dir: Path,
    point_lats: list[float],
    point_lons: list[float],
    session: requests.Session,
    *,
    variant,
) -> None:
    """Attach :class:`NWPExplicitConvectiveDiagnostics` to ICON-D2 hours (#462).

    Walks forecast hours in order with one leading step prepended (the
    predecessor file provides the three quarter-hour echo-top windows of the
    hour before the window's first hour), decoding each hour's per-variable
    explicit-conv blobs via the corridor-extremum decoder, then builds the
    per-point payloads with :func:`build_icon_d2_explicit_step` (shared with
    the snapshot rows, #953) and converts the echo-top pressure to feet
    against the hour's own column.

    Interval-max semantics: every value attached at hour H describes the
    ``(H−1, H]`` window. Per-hour channel failures produce ``None`` +
    completeness flags — deliberately NO time-axis or spatial fill for these
    fields: a 1-hour interval maximum from a failed hour has no covering
    interval to hold over (contrast the ECMWF gust, whose window spans the
    gap), and corridor extrema are already spatial reductions, so generic
    per-point interpolation must not touch them.
    """
    from weatherbrief.fetch.grib.icon_eu_fetch import icon_eu_previous_step

    steps = sorted(set(forecast_hours))
    if not steps:
        return
    lead = icon_eu_previous_step(steps[0], variant)
    if lead is not None and lead not in steps:
        steps.insert(0, lead)

    n_points = len(point_lats)
    # The previous step's state. None = no usable predecessor (missing-data
    # safe: the first hour then reads echo_top incomplete rather than a
    # fabricated value).
    prev: IconD2ExplicitStep | None = None

    total_enriched = 0
    for fhour in steps:
        # Prefetch normally covers the files; fetched on demand as a fallback
        # (mirrors the cloud-diag loop).
        var_paths = icon_d2_explicit_conv_var_paths(
            run_dir, init_date, init_hour, fhour, session, variant=variant,
        )
        if var_paths:
            with _grib_time("icon_d2_explicit_conv_decode"):
                decoded_points = _dispatch_decode(
                    "decode_icon_d2_explicit_conv",
                    var_paths, point_lats, point_lons,
                )
        else:
            decoded_points = None

        valid_utc = _forecast_hour_to_utc(init_date, init_hour, fhour)
        step = build_icon_d2_explicit_step(fhour, decoded_points, n_points, prev)
        # Carry state forward BEFORE the attach filter so the lead step (and
        # any out-of-window step) still seeds the quarter windows.
        prev = step
        del decoded_points

        if fhour not in forecast_hours:
            continue  # lead step: state seeding only, never attached

        def _attach(hourly: HourlyForecast, idx: int) -> bool:
            return attach_icon_d2_explicit(
                hourly, step.payloads[idx], step.echo_pa[idx],
            )

        for cs in icon_sections:
            for point_idx, wf in enumerate(cs.point_forecasts):
                if point_idx >= len(step.payloads):
                    break
                for hourly in wf.hourly:
                    if _matches_valid_time(hourly.time, valid_utc):
                        if _attach(hourly, point_idx):
                            total_enriched += 1

        wp_idx_lookup: dict[str, int] = {
            rp.waypoint_icao: idx
            for idx, rp in enumerate(route_points)
            if rp.waypoint_icao
        }
        for wf in all_forecasts:
            if wf.model.value != "icon":
                continue
            idx = wp_idx_lookup.get(wf.waypoint.icao)
            if idx is None:
                continue
            for hourly in wf.hourly:
                if _matches_valid_time(hourly.time, valid_utc):
                    _attach(hourly, idx)

        _grib_gc("icon_d2_conv")

    if total_enriched:
        logger.info(
            "ICON-D2 explicit-convection enrichment: %d hourly entries",
            total_enriched,
        )
    else:
        logger.info("ICON-D2 explicit-convection enrichment produced no entries")


# ---------------------------------------------------------------------------
# Shared merge logic
# ---------------------------------------------------------------------------


# Per-level GRIB fields patched onto an EXISTING PressureLevelData: the
# decoded key IS the model attribute name. Both merge loops below walk this
# list, so a field added for one cannot be missed on the other — the drift
# #485 fixed for the cloud diagnostics.
#
# This is the field-PATCH path (GFS cloud-only enrichment). The models that
# replace the whole sounding — ECMWF, ICON, HRRR — go through
# ``decode.build_pressure_levels_from_grib`` instead, which has its own
# passthrough list; both derive their hydrometeor species from
# ``CONDENSATE_LEVEL_FIELDS`` so the two cannot diverge.
_MERGE_LEVEL_FIELDS: tuple[str, ...] = CONDENSATE_LEVEL_FIELDS + (
    "cloud_area_fraction_pct",
)


def _apply_merge_level_fields(
    pl: "PressureLevelData", level_data: dict[str, float],
) -> bool:
    """Copy decoded per-level fields onto one PressureLevelData.

    Returns True when cloud liquid water was set — the historical definition
    of "this level was enriched", kept so the reported count means the same
    thing it always did.
    """
    enriched = False
    for name in _MERGE_LEVEL_FIELDS:
        val = level_data.get(name)
        if val is None:
            continue
        setattr(pl, name, val)
        if name == "cloud_liquid_water_kg_kg":
            enriched = True
    return enriched


def _merge_cloud_water_into_sections(
    sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    decoded_points: list[dict[int, dict[str, float]]],
    model_value: str,
    valid_utc: datetime | None = None,
) -> int:
    """Merge decoded cloud water data into cross-section and waypoint forecasts.

    Used by GFS enrichment (cloud-only, no full sounding replacement).

    Args:
        valid_utc: If set, only enrich hourly entries whose time matches
            this UTC hour. None enriches all hours (backward-compatible).

    Returns:
        Number of pressure levels enriched.
    """
    enriched_count = 0
    for cs in sections:
        for point_idx, wf in enumerate(cs.point_forecasts):
            if point_idx >= len(decoded_points):
                break
            point_data = decoded_points[point_idx]
            if not point_data:
                continue

            for hourly in wf.hourly:
                if not _matches_valid_time(hourly.time, valid_utc):
                    continue
                for pl in hourly.pressure_levels:
                    level_data = point_data.get(pl.pressure_hpa)
                    if level_data is None:
                        continue

                    if _apply_merge_level_fields(pl, level_data):
                        enriched_count += 1

    # Also enrich waypoint-only forecasts
    wp_data_lookup: dict[str, dict[int, dict[str, float]]] = {}
    for rp, pd in zip(route_points, decoded_points):
        if rp.waypoint_icao and pd:
            wp_data_lookup[rp.waypoint_icao] = pd

    for wf in all_forecasts:
        if wf.model.value != model_value:
            continue
        wp_icao = wf.waypoint.icao
        point_data = wp_data_lookup.get(wp_icao)
        if not point_data:
            continue
        for hourly in wf.hourly:
            if not _matches_valid_time(hourly.time, valid_utc):
                continue
            for pl in hourly.pressure_levels:
                level_data = point_data.get(pl.pressure_hpa)
                if level_data is None:
                    continue
                _apply_merge_level_fields(pl, level_data)

    return enriched_count


# ---------------------------------------------------------------------------
# Météo-France AROME (#529, #940) — builds the whole meteofrance slot
# ---------------------------------------------------------------------------


class _AromeContext:
    """Resolved AROME run + window for the split download/decode phases."""

    __slots__ = (
        "init_date", "init_hour", "fhours", "packages", "run_dir", "levels",
        "point_lats", "point_lons", "session",
    )

    def __init__(
        self, init_date: str, init_hour: int, fhours: list[int],
        packages: dict[str, dict[str, list[int]]],
        run_dir: Path, levels: list[int],
        point_lats: list[float], point_lons: list[float],
        session: requests.Session,
    ):
        self.init_date = init_date
        self.init_hour = init_hour
        # The flight-window forecast hours the slot must cover.
        self.fhours = fhours
        # package → group label → forecast hours to read from that file
        # (``arome_package_groups``: SP1 also reads the hour before the window).
        self.packages = packages
        self.run_dir = run_dir
        # Pressure levels of the column: all 24 AROME levels, each required
        # at every route point.
        self.levels = levels
        self.point_lats = point_lats
        self.point_lons = point_lons
        self.session = session

    @property
    def groups(self) -> dict[str, list[int]]:
        """Window group label → window hours (the IP1 files)."""
        return self.packages.get("IP1", {})


# The surface fields a meteofrance step writes, into empty fields only.
_AROME_HOURLY_INSTANT_FIELDS: tuple[str, ...] = (
    "temperature_2m_c",
    "dewpoint_2m_c",
    "relative_humidity_2m_pct",
    "wind_speed_10m_kt",
    "wind_direction_10m_deg",
    "wind_gusts_10m_kt",
    "pressure_msl_hpa",
    "surface_pressure_hpa",
    "cape_jkg",
    "cloud_cover_pct",
    "cloud_cover_low_pct",
    "cloud_cover_mid_pct",
    "cloud_cover_high_pct",
)
_AROME_HOURLY_RATE_FIELDS: tuple[str, ...] = ("precipitation_mm",)


def _prepare_arome(
    cross_sections: list[RouteCrossSection],
    route_points: list[RoutePoint],
    departure_time: datetime,
    *,
    data_dir: Path,
    flight_duration_hours: float = 0.0,
    as_of_time: datetime | None = None,
    grib_primary: Collection[ModelSource] = (),
) -> tuple[_AromeContext | None, str | None]:
    """Decide whether AROME builds the meteofrance slot; resolve its run.

    Only a meteofrance slot the fetch gate built as a GRIB-primary skeleton
    (#940) is in play. Returns ``(ctx, None)`` to proceed, else
    ``(None, skip_reason)``: ``"disabled"`` (``WB_AROME_ENABLED=0``),
    ``"out_of_domain"`` (a route point outside the AROME footprint),
    ``"out_of_range"`` (window beyond the 51 h horizon), ``"no_data"`` (no
    published run found) — or ``(None, None)`` when there is no meteofrance
    slot to build. The slot then stays empty and the fetch drops it: there
    is no Open-Meteo fallback for meteofrance.
    """
    from weatherbrief.fetch.grib.arome_domain import (
        arome_domain_is_provisional,
        route_in_arome_domain,
    )
    from weatherbrief.fetch.grib.arome_fetch import (
        AROME,
        arome_enabled,
        arome_package_groups,
        arome_window_fhours,
        arome_window_out_of_range,
        find_latest_arome_run,
    )
    from weatherbrief.fetch.grib.primary import required_hours, window_end_hour

    if ModelSource.METEOFRANCE not in grib_primary:
        return None, None
    mf_sections = [cs for cs in cross_sections if cs.model == ModelSource.METEOFRANCE]
    if not mf_sections:
        return None, None
    if not arome_enabled():
        return None, "disabled"
    if not route_in_arome_domain(route_points):
        logger.info("AROME skipped: route not fully inside the AROME domain")
        return None, "out_of_domain"
    # The window the slot must cover, through the hour after the arrival:
    # the same hours fill_grib_primary_gaps checks.
    end = window_end_hour(departure_time, flight_duration_hours)
    if arome_window_out_of_range(end, 0.0, as_of_time):
        logger.info("AROME skipped: flight window beyond the %dh horizon", AROME.horizon_h)
        return None, "out_of_range"
    if arome_domain_is_provisional():
        logger.warning(
            "AROME domain table is the provisional placeholder — run "
            "scripts/regen_arome_domain.py to derive it from data",
        )

    session = _grib_session()
    try:
        run = find_latest_arome_run(
            departure_time, session=session, as_of_time=as_of_time, cover_until=end,
        )
    except Exception:
        logger.warning("AROME run discovery failed", exc_info=True)
        run = None
    if run is None:
        logger.warning("AROME: no published run covers the flight window")
        return None, "no_data"
    init_date, init_hour = run

    fhours = arome_window_fhours(
        init_date, init_hour, required_hours(departure_time, flight_duration_hours),
    )
    if not fhours:
        return None, "out_of_range"
    purge_old_runs(data_dir, model=AROME.slug)
    run_dir = cache_dir_for_run(data_dir, init_date, init_hour, model=AROME.slug)
    return _AromeContext(
        init_date, init_hour, fhours, arome_package_groups(fhours), run_dir,
        list(AROME.pressure_levels),
        [rp.lat for rp in route_points], [rp.lon for rp in route_points],
        session,
    ), None


def _prefetch_arome_data(
    ctx: _AromeContext, abort_if: Callable[[], bool] | None = None,
) -> bool:
    """Download every package group the window needs (never all 9 groups).

    Sequential: a typical window is one or two ~650 MB groups across the four
    packages, and one file at a time keeps AROME to a single connection
    beside the ICON and GFS downloads sharing phase 1. Stops at the first
    failed file: decode drops the whole slot on a missing file, so the rest
    would be wasted. ``abort_if`` (the flight warm's limits and yield gate)
    is asked before each file that is not cached yet.

    Returns True when every file is on disk.
    """
    from weatherbrief.fetch.grib.arome_fetch import (
        arome_group_cache_key,
        download_arome_group,
    )
    from weatherbrief.fetch.grib.cache import is_cached

    with _grib_time("arome_download"):
        for package, groups in ctx.packages.items():
            for label in groups:
                if is_cached(ctx.run_dir, arome_group_cache_key(label, package=package)):
                    continue
                if abort_if is not None and abort_if():
                    return False
                if download_arome_group(
                    ctx.init_date, ctx.init_hour, label, ctx.run_dir, ctx.session,
                    package=package,
                ) is None:
                    return False
    return True


def _arome_hour_problem(
    points: list[dict[int, dict[str, float]]] | None,
    levels: list[int],
    n_points: int,
) -> str | None:
    """Why this decoded hour's columns can't be used, or None when complete.

    ``out_of_domain`` when some point decoded nothing at all — its bilinear
    stencil touched AROME's missing-cell mask, i.e. the band table let a
    point through that the data says is outside. ``incomplete`` when a point
    lacks T, RH, wind or geopotential on some level. The condensate (IP2) is
    not required: a level without it is a column without condensate, as on
    the Open-Meteo slot before #529.
    """
    from weatherbrief.fetch.grib.decode import AROME_SOUNDING_REQUIRED

    if points is None or len(points) != n_points:
        return "incomplete"
    for pt in points:
        if not pt:
            return "out_of_domain"
        for level in levels:
            fields = pt.get(level)
            if fields is None or any(f not in fields for f in AROME_SOUNDING_REQUIRED):
                return "incomplete"
            if "raw_geopotential_m2_s2" not in fields and "geopotential_height_m" not in fields:
                return "incomplete"
    return None


def _arome_decode_files(
    ctx: _AromeContext,
    specs: list[tuple[tuple[str, ...], str, tuple]],
) -> list[dict[int, list[dict]]] | None:
    """Decode every group file of every spec in one parallel batch.

    Each spec is ``(packages, worker, extra_args)``. All files go to the
    decode pool together (like GFS and ICON), so the pool size bounds how
    many run at once instead of one file at a time; each worker reads its
    file one message at a time, so the per-worker peak stays small.

    Returns one ``{fhour: [point dict, ...]}`` per spec, in spec order
    (pressure: level → fields; surface: key → value), or None when a file
    is missing or any decode raised (the slot is dropped).
    """
    from weatherbrief.fetch.grib.arome_domain import (
        AROME_EXPECTED_FINITE_FRACTION,
        AROME_FINITE_FRACTION_TOLERANCE,
    )
    from weatherbrief.fetch.grib.arome_fetch import arome_group_cache_key

    jobs: list[tuple[str, tuple]] = []
    owners: list[tuple[int, str, str]] = []  # (spec index, package, label) per job
    for i, (packages, worker, extra) in enumerate(specs):
        for package in packages:
            for label, hours in ctx.packages.get(package, {}).items():
                path = ctx.run_dir / arome_group_cache_key(label, package=package)
                if not path.exists():
                    logger.warning(
                        "AROME %s %s missing after download; meteofrance slot dropped",
                        package, label,
                    )
                    return None
                jobs.append((
                    worker,
                    (str(path), hours, ctx.point_lats, ctx.point_lons, *extra),
                ))
                owners.append((i, package, label))

    results = _dispatch_decode_parallel(jobs, return_exceptions=True)

    merged: list[dict[int, list[dict]]] = [{} for _ in specs]
    for (i, package, label), result in zip(owners, results):
        if isinstance(result, BaseException):
            logger.warning(
                "AROME %s %s decode failed", package, label, exc_info=result,
            )
            return None
        frac = result.get("finite_fraction")
        if frac is not None and abs(frac - AROME_EXPECTED_FINITE_FRACTION) > \
                AROME_FINITE_FRACTION_TOLERANCE:
            logger.warning(
                "AROME finite-cell fraction %.3f differs from the expected "
                "%.3f — the domain may have changed; rerun "
                "scripts/regen_arome_domain.py",
                frac, AROME_EXPECTED_FINITE_FRACTION,
            )
        for fhour, pts in (result.get("points") or {}).items():
            into = merged[i].setdefault(int(fhour), [{} for _ in pts])
            for dst, src in zip(into, pts):
                for k, v in src.items():
                    if isinstance(v, dict):
                        dst.setdefault(k, {}).update(v)
                    else:
                        dst[k] = v
    del results
    _grib_gc("arome")
    return merged


def _decode_and_merge_arome(
    ctx: _AromeContext,
    cross_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
) -> tuple[int | None, str | None]:
    """Decode every window hour, validate, and only then build the slot (#940).

    Staged like HRRR (PR #508): nothing is written until every window hour
    has a complete column at every route point, so the meteofrance slot is
    AROME for the whole window or empty, and an empty slot is dropped by
    the fetch (no Open-Meteo fallback). The column is the ECMWF replacement
    flow (``_replace_pressure_levels_from_grib``) with IP2's condensate on
    the same levels; the surface comes from SP1/SP2. Returns
    ``(init_ts, None)`` on success, ``(None, reason)`` on a skip.
    """
    from weatherbrief.fetch.grib.arome_fetch import (
        AROME_PRESSURE_PACKAGES,
        AROME_SURFACE_PACKAGES,
    )

    mf_sections = [cs for cs in cross_sections if cs.model == ModelSource.METEOFRANCE]
    if not mf_sections:
        return None, None
    n_points = len(route_points)

    with _grib_time("arome_decode"):
        # One batch for pressure and surface: the surface files are small,
        # so decoding them alongside costs little even when a pressure hour
        # then fails validation below.
        decoded = _arome_decode_files(ctx, [
            (AROME_PRESSURE_PACKAGES, "decode_arome_pressure", (ctx.levels,)),
            (AROME_SURFACE_PACKAGES, "decode_arome_surface", ()),
        ])
        if decoded is None:
            return None, "no_data"
        columns, surface = decoded
        for fhour in ctx.fhours:
            problem = _arome_hour_problem(columns.get(fhour), ctx.levels, n_points)
            if problem is not None:
                logger.warning(
                    "AROME f%03d unusable (%s); meteofrance slot dropped", fhour, problem,
                )
                return None, problem

    # Commit. Every window hour validated; the merge only builds levels.
    replaced = 0
    for fhour in ctx.fhours:
        sfc = surface.get(fhour) or [{} for _ in range(n_points)]
        msl = [
            (pt.get("prmsl_pa") / 100.0) if pt.get("prmsl_pa") is not None else None
            for pt in sfc
        ]
        replaced += _replace_pressure_levels_from_grib(
            mf_sections, all_forecasts, route_points, columns[fhour],
            valid_utc=_forecast_hour_to_utc(ctx.init_date, ctx.init_hour, fhour),
            model_source=ModelSource.METEOFRANCE,
            msl_hpa_per_point=msl, only_empty=True,
        )
    del columns
    _apply_arome_surface_to_sections(
        mf_sections, all_forecasts, route_points, ctx, surface,
    )
    logger.info(
        "AROME (#940): %d hourly columns over %d window hours, %d levels "
        "(run %s %02dz)",
        replaced, len(ctx.fhours), len(ctx.levels), ctx.init_date, ctx.init_hour,
    )
    if not replaced:
        # Valid data but no hourly row at any valid time: nothing changed,
        # so the pack must not claim an AROME source.
        return None, "no_data"
    return _run_info_to_timestamp(ctx.init_date, ctx.init_hour), None


def _apply_arome_surface_to_sections(
    mf_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    ctx: _AromeContext,
    surface_by_fhour: dict[int, list[dict[str, float]]],
) -> None:
    """Write AROME surface steps onto the meteofrance slot's hourlies (#940).

    The GFS pattern (``_apply_gfs_surface_to_sections``): instantaneous
    fields on the window hours, precipitation as the hourly difference of
    ``tp`` over ``(prev, valid]``, fill-only. The hour before the window only
    seeds that difference; at forecast hour 0 nothing has accumulated yet,
    so its precipitation is 0.
    """
    from weatherbrief.fetch.grib.decode import (
        AROME_SURFACE_ACCUMULATED,
        arome_surface_rates,
        build_arome_surface_snapshot,
    )

    n_points = len(route_points)
    window = set(ctx.fhours)
    prev_raw: list[dict[str, float] | None] = [None] * n_points
    prev_fhour: int | None = None
    wp_idx = {
        rp.waypoint_icao: i for i, rp in enumerate(route_points) if rp.waypoint_icao
    }
    for fhour in sorted(surface_by_fhour):
        points = surface_by_fhour[fhour]
        valid_utc = _forecast_hour_to_utc(ctx.init_date, ctx.init_hour, fhour)
        if fhour == 0:
            seed = {k: 0.0 for k in AROME_SURFACE_ACCUMULATED}
            prev_raw = [dict(seed) for _ in range(n_points)]
            prev_fhour = -1
        window_h = float(fhour - prev_fhour) if prev_fhour is not None else None
        prev_valid_utc = (
            valid_utc - timedelta(hours=window_h) if window_h is not None else None
        )
        inst_snaps: list[dict] = []
        rate_snaps: list[dict] = []
        for i in range(n_points):
            raw = points[i] if i < len(points) else {}
            inst_snaps.append({
                k: v for k, v in build_arome_surface_snapshot(raw).items()
                if v is not None
            } if fhour in window else {})
            rate_snaps.append(
                arome_surface_rates(raw, prev_raw[i], window_h) if fhour in window else {}
            )
            prev_raw[i] = (
                {k: raw[k] for k in AROME_SURFACE_ACCUMULATED if k in raw} or None
            )
        prev_fhour = fhour
        if fhour not in window:
            continue

        def _write(wf: WaypointForecast, i: int) -> None:
            _write_surface_step(
                wf.hourly, inst_snaps[i], rate_snaps[i],
                inst_fields=_AROME_HOURLY_INSTANT_FIELDS,
                rate_fields=_AROME_HOURLY_RATE_FIELDS,
                valid_utc=valid_utc, prev_valid_utc=prev_valid_utc,
            )

        for cs in mf_sections:
            for i, wf in enumerate(cs.point_forecasts[:n_points]):
                _write(wf, i)
        for wf in all_forecasts:
            if wf.model != ModelSource.METEOFRANCE:
                continue
            i = wp_idx.get(wf.waypoint.icao)
            if i is not None:
                _write(wf, i)


# ---------------------------------------------------------------------------
# UKMO from Met Office UKV 2 km on AWS (#937)
# ---------------------------------------------------------------------------

# Hourly fields a UKV step writes at its valid hour, and the ones it spreads
# as a per-hour amount over the step's period (1 h, or 3 h past +54 h).
_UKV_HOURLY_INSTANT_FIELDS: tuple[str, ...] = (
    "temperature_2m_c", "dewpoint_2m_c", "relative_humidity_2m_pct",
    "pressure_msl_hpa", "surface_pressure_hpa", "wind_speed_10m_kt",
    "wind_direction_10m_deg", "wind_gusts_10m_kt", "visibility_m",
    "cloud_cover_pct", "cloud_cover_low_pct", "cloud_cover_mid_pct",
    "cloud_cover_high_pct", "cape_jkg",
)
_UKV_HOURLY_RATE_FIELDS: tuple[str, ...] = ("precipitation_mm", "rain_mm", "snowfall_cm")


def _enrich_ukmo(
    cross_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    departure_time: datetime,
    *,
    data_dir: Path,
    flight_duration_hours: float = 0.0,
    as_of_time: datetime | None = None,
) -> tuple[int | None, str | None]:
    """Fill the GRIB-primary ``ukmo`` skeleton from UKV (#937).

    All or nothing: every flight-window step must read completely at every
    route point, or nothing is written and the slot stays empty, which the
    fetch stage turns into a failed ``ukmo`` (there is no Open-Meteo
    fallback for this slot). Returns ``(run_timestamp, None)`` on success,
    else ``(None, reason)``.
    """
    with _grib_time("ukmo_total"):
        try:
            return _enrich_ukmo_inner(
                cross_sections, all_forecasts, route_points, departure_time,
                data_dir=data_dir, flight_duration_hours=flight_duration_hours,
                as_of_time=as_of_time,
            )
        except Exception:
            logger.warning("UKV enrichment failed", exc_info=True)
            return None, "no_data"


def _enrich_ukmo_inner(
    cross_sections: list[RouteCrossSection],
    all_forecasts: list[WaypointForecast],
    route_points: list[RoutePoint],
    departure_time: datetime,
    *,
    data_dir: Path,
    flight_duration_hours: float,
    as_of_time: datetime | None,
) -> tuple[int | None, str | None]:
    from weatherbrief.fetch.grib import ukv
    from weatherbrief.fetch.grib.primary import required_hours

    sections = [cs for cs in cross_sections if cs.model == ModelSource.UKMO]
    if not sections:
        return None, None
    if not ukv.route_in_ukv_domain(route_points):
        return None, "out_of_domain"
    hours = required_hours(departure_time, flight_duration_hours)
    runs = ukv.candidate_runs(hours, as_of_time)
    if not runs:
        return None, "out_of_range"

    session = ukv.ukv_session()
    stats = ukv.TransferStats()
    run = None
    for candidate in runs[:3]:
        if ukv.run_has_steps(session, candidate, ukv.native_steps(candidate, hours), stats):
            run = candidate
            break
    if run is None:
        logger.warning("UKV: no complete run covers the window (tried %d)", min(3, len(runs)))
        return None, "no_data"
    steps = ukv.native_steps(run, hours)

    purge_old_runs(data_dir, model=ukv.CACHE_MODEL)
    run_dir = cache_dir_for_run(
        data_dir, run.strftime("%Y%m%d"), run.hour, model=ukv.CACHE_MODEL,
    )
    fetch = ukv.UkvFetch(
        run=run, lats=[rp.lat for rp in route_points], lons=[rp.lon for rp in route_points],
        session=session, run_dir=run_dir, as_of_time=as_of_time, stats=stats,
    )
    with pin_run_dir(run_dir):
        results = ukv.fetch_steps(fetch, steps)
    bad = next((s for s in results if not s.complete), None)
    if bad is not None or len(results) != len(steps):
        logger.warning(
            "UKV run %s: step %s unusable (%s); ukmo slot left empty",
            run.isoformat(), bad.valid_utc.isoformat() if bad else "?",
            bad.problem if bad else "missing",
        )
        if bad is not None and bad.problem and any(
            name in bad.problem for name in ("UkvLayoutChanged", "UnsupportedLayout")
        ):
            # The files changed shape upstream: needs a code fix, not a retry.
            return None, "layout_changed"
        return None, "incomplete"

    targets = [wf for cs in sections for wf in cs.point_forecasts]
    seen = {id(wf) for wf in targets}
    wp_idx = {rp.waypoint_icao: i for i, rp in enumerate(route_points) if rp.waypoint_icao}
    extra = [
        (wf, wp_idx[wf.waypoint.icao]) for wf in all_forecasts
        if wf.model == ModelSource.UKMO and id(wf) not in seen
        and wf.waypoint.icao in wp_idx
    ]
    for step in results:
        _replace_pressure_levels_from_grib(
            sections, [wf for wf, _ in extra], route_points, step.levels,
            valid_utc=step.valid_utc, model_source=ModelSource.UKMO,
        )
        prev_valid = step.valid_utc - timedelta(hours=step.period_h)
        snaps = [ukv.surface_snapshot(raw, step.period_h) for raw in step.surface]
        diags = [ukv.cloud_diagnostics(raw) for raw in step.surface]

        def _write(wf: WaypointForecast, i: int) -> None:
            inst = {k: v for k, v in snaps[i].items() if v is not None}
            _write_surface_step(
                wf.hourly, inst, inst,
                inst_fields=_UKV_HOURLY_INSTANT_FIELDS,
                rate_fields=_UKV_HOURLY_RATE_FIELDS,
                valid_utc=step.valid_utc, prev_valid_utc=prev_valid,
            )
            for h in wf.hourly:
                if _matches_valid_time(h.time, step.valid_utc):
                    _apply_cloud_diagnostics(h, diags[i])

        for cs in sections:
            for i, wf in enumerate(cs.point_forecasts[: len(route_points)]):
                _write(wf, i)
        for wf, i in extra:
            _write(wf, i)

    logger.info(
        "UKV enrichment: run %s, %d steps, %d points, %d requests, %.1f MB "
        "(MO global w from %s, %d/%d steps without w)",
        run.isoformat(), len(results), len(route_points), stats.requests,
        stats.bytes / 1e6, fetch.global_run.isoformat() if fetch.global_run else "none",
        fetch.omega_missing_steps, fetch.omega_steps,
    )
    return int(run.timestamp()), None
