"""API endpoints for briefing packs (fetch history + refresh)."""

from __future__ import annotations

import asyncio
import json as json_mod
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import AsyncGenerator, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func as sa_func
from sqlalchemy.orm import Session

from flyfun_common.auth import is_dev_mode
from weatherbrief.api.security import audit_pack_access
from weatherbrief.db.models import BriefingUsageRow
from weatherbrief.connectors.views import (
    advisory_detail as _advisory_detail,
    convective_detail as _convective_detail,
    CONVECTIVE_NOTE,
)
from weatherbrief.api.throttle import generation_slot, pdf_limiter, plot_limiter

from weatherbrief.api.validation import WAYPOINT_RE
from weatherbrief import paths

# Input validation for path-sensitive parameters
_MODEL_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _validate_icao(icao: str) -> str:
    """Validate and sanitize waypoint code used in file paths."""
    if not WAYPOINT_RE.match(icao):
        raise HTTPException(status_code=400, detail="Invalid waypoint code")
    return icao


def _validate_model(model: str) -> str:
    """Validate and sanitize model name used in file paths."""
    if not _MODEL_RE.match(model):
        raise HTTPException(status_code=400, detail="Invalid model name")
    return model
from weatherbrief.api._chart_manifest import PackChartsManifest, build_pack_charts_manifest
from weatherbrief.api.flights import _load_flight_or_404, _load_owned_flight
from flyfun_common.db import current_user_id, get_db, SessionLocal
from weatherbrief.digest.llm_digest import LongRangeDigest, ecmwf_grib_horizon_days
from weatherbrief.fetch.freshness import registry as freshness_registry
from weatherbrief.tasks.artifacts import parse_target_time as _parse_target_time
from weatherbrief.tasks.outputs import (
    GRAMET_DAILY_LIMIT,
    GRAMET_DISABLED,
    GRAMET_FAILED,
    GRAMET_HISTORICAL,
    GRAMET_NOT_LINKED,
)
from weatherbrief.storage.sounding_profiles import (
    build_sounding_sidecar,
    load_or_build_sounding_profile,
    read_sounding_sidecar,
    sidecar_sounding_profile,
)
from weatherbrief.tasks.route_weather import run_realtime_refresh
from weatherbrief.tasks.refresh_flight_gone import (
    check_flight_at_stage,
    close_failed_refresh,
)
from weatherbrief.models.live import (
    LiveChanges,
    LiveLayerResponse,
    LiveProgress,
    LiveTickResponse,
    LiveTicksResponse,
    RecapResponse,
)
from weatherbrief.tasks.live_layer import highlight_updated_at_iso, live_updated_at_iso
from weatherbrief.models.observations import RefreshDelta, RouteObservations, RouteSigmets
from weatherbrief.models.observed import ObservedConditions
from weatherbrief.observed.collect import observed_enabled
from weatherbrief.models import (
    AdvisorySummary,
    BriefingPackMeta,
    DiagnosticPublic,
    Flight,
    FlexibilityMode,
    # Imported eagerly so an ImportError surfaces at module load rather than
    # being silently swallowed by the broad except in _assessment_from_advisories.
    RouteAdvisoriesManifest as _RouteAdvisoriesManifest,
    RouteWindOverlay,
)
from weatherbrief.storage.flights import (
    compute_aircraft_params_hash,
    compute_flight_params_hash,
    ensure_utc,
    list_packs,
    load_pack_meta,
    pack_dir_for,
    pack_has_advisories,
    save_pack_meta,
    update_pack_meta,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Refresh Registry — prevents duplicate refreshes, tracks status
# ---------------------------------------------------------------------------


class RefreshEntry(BaseModel):
    """Status entry for an active refresh."""

    flight_id: str
    user_id: str | None = None
    status: str = "queued"  # "queued" | "refreshing"
    # "user" | "scheduler" — only the queue-cap bypass cares (scheduler skips
    # the cap). The *granular* notification source (user/siri/mcp) rides on
    # ``BriefingUsage.triggered_by`` instead, so client-declared sources still
    # go through the per-user cap.
    triggered_by: str = "user"
    stage: str | None = None
    detail: str | None = None
    queued_at: str = ""  # ISO timestamp
    queued_at_mono: float = 0.0  # monotonic clock for accurate elapsed measurement
    refreshing_at_mono: float | None = None
    # True while the refresh is admitted but held back behind the same user's
    # running one (issue #1103): it is not yet in the executor.
    waiting_for_own: bool = False


class UserQueueLimitError(Exception):
    """Raised when a user already has the maximum number of active refreshes."""

    def __init__(self, user_id: str, current_count: int, limit: int) -> None:
        self.user_id = user_id
        self.current_count = current_count
        self.limit = limit
        super().__init__(f"User {user_id} already has {current_count} active refresh(es) (limit {limit})")


class _RefreshRegistry:
    """Thread-safe in-memory registry of active refreshes.

    When ``durable`` is set, every state transition is mirrored into the
    ``briefing_refresh_jobs`` table (issue #499) so a refresh killed mid-flight
    leaves a record that boot-time reconciliation can resume. The mirror is
    strictly best-effort — see :mod:`weatherbrief.storage.refresh_jobs`. It
    defaults off so a bare ``_RefreshRegistry()`` (tests, ad-hoc use) stays a
    pure in-memory object; the process-wide :data:`refresh_registry` singleton
    is the durable one.
    """

    MAX_QUEUE_DEPTH = 5
    #: One active refresh per user. The executor has two workers, so a cap
    #: of two let one user hold both; at one, every user's refresh can start
    #: beside someone else's, and one user can never fill the queue alone.
    # One *running* refresh per user. The user endpoints may admit more behind
    # it (``MAX_PER_USER_ADMITTED``); those wait in the owner's lane and never
    # take a second worker. The daily refresh quota counts admitted jobs, so it
    # holds for requests made one after another; two requests in the same
    # instant can both pass the quota check (at most the admitted cap).
    MAX_PER_USER = 1

    #: How many refreshes one user may have admitted at once when the caller
    #: lets them wait (issue #1103): the one running plus the ones held behind
    #: it. A held refresh is not in the executor and does not count toward
    #: ``MAX_QUEUE_DEPTH``, so waiting costs other users nothing; it starts
    #: only when the user's running one ends, keeping ``MAX_PER_USER`` as the
    #: cap on what one user has *running*. Sized for a 3-leg day created back
    #: to back.
    MAX_PER_USER_ADMITTED = 3

    #: Trigger classes that bypass the queue-depth and per-user caps. The
    #: scheduler is a system actor, and a resume is finishing work the user
    #: already asked for — neither should be turned away by a busy queue.
    UNCAPPED_TRIGGERS = frozenset({"scheduler", "resume"})

    #: Minimum spacing between durable heartbeat writes. Progress callbacks
    #: fire per pipeline stage; the heartbeat only needs to be fresh enough to
    #: tell a live refresh from a dead one.
    HEARTBEAT_MIN_INTERVAL = 15.0

    #: How long after the last "watch-contact" (SSE keepalive or per-flight
    #: status poll) a flight still counts as actively watched. Must exceed the
    #: 15s SSE keepalive so a user who stays on the briefing is never seen as
    #: absent during a quiet pipeline phase; small enough that leaving well
    #: before completion still notifies. Poll cadence is 3s, keepalive 15s.
    WATCH_PRESENCE_TTL = 30.0

    def __init__(self, durable: bool = False) -> None:
        self._lock = threading.Lock()
        self._durable = durable
        self._entries: dict[str, RefreshEntry] = {}
        # flight_id -> briefing_refresh_jobs.id for the live refresh, and the
        # outcome recorded for it (set by mark_outcome, consumed by unregister).
        self._job_ids: dict[str, int] = {}
        self._outcomes: dict[str, tuple[str, str | None]] = {}
        # flight_id -> monotonic ts of the last durable heartbeat write.
        self._heartbeats: dict[str, float] = {}
        # flight_id -> monotonic ts of the last UI watch-contact for that flight
        # (SSE keepalive or /packs/refresh/status poll). Drives notification
        # presence: "was the user watching THIS refresh finish?" — the same
        # signal for web and iOS, and robust to the stream->poll handoff on
        # navigate-away-and-back (the poll keeps it fresh). The list poll
        # (/refresh/active) deliberately does NOT touch this — being on the list
        # is not the same as viewing the briefing.
        self._watched: dict[str, float] = {}
        # Monotonic ts of the moment the registry last went empty. Drives
        # `idle_seconds()`, which the discretionary GRIB warm loop polls so it
        # can yield to interactive work (issue #490). None until the first
        # refresh of the process has finished.
        self._idle_since: float | None = None
        # Issue #1103 per-user lane. ``_released`` holds the flights whose run
        # is in (or handed to) the executor; ``_held`` maps a flight waiting
        # behind its owner's running refresh to the callable that starts it.
        # An entry registered with ``wait_behind_own`` sits in neither until
        # its endpoint calls ``start_or_hold``.
        self._released: set[str] = set()
        self._held: dict[str, Callable[[], object]] = {}

    def touch_watch(self, flight_id: str) -> None:
        """Record a UI watch-contact for ``flight_id`` (stream keepalive/status poll)."""
        with self._lock:
            self._watched[flight_id] = time.monotonic()

    def is_watched(self, flight_id: str, ttl: float | None = None) -> bool:
        """Was this flight's refresh watched within ``ttl`` seconds (default TTL)?"""
        ttl = self.WATCH_PRESENCE_TTL if ttl is None else ttl
        with self._lock:
            ts = self._watched.get(flight_id)
            return ts is not None and (time.monotonic() - ts) < ttl

    def try_register(
        self, flight_id: str, triggered_by: str = "user",
        user_id: str | None = None,
        *,
        source: str | None = None,
        as_of_date: date | None = None,
        attempt: int = 1,
        wait_behind_own: bool = False,
    ) -> RefreshEntry | None:
        """Atomically register a refresh.

        Returns the entry on success, or None if the flight is already active.
        Raises ``QueueFullError`` when the queue depth exceeds the cap
        (``UNCAPPED_TRIGGERS`` bypass it).
        Raises ``UserQueueLimitError`` when a user already has
        ``MAX_PER_USER`` active refreshes — or, with ``wait_behind_own``,
        ``MAX_PER_USER_ADMITTED``.

        ``wait_behind_own`` (issue #1103, the two user refresh endpoints) lets
        a user's second refresh in instead of refusing it. The caller must then
        start it through :meth:`start_or_hold`, which runs it at once or holds
        it until the user's running refresh ends. Every other caller (trip
        legs, scheduler, resume) starts its own run and is treated as running
        from registration.

        ``source``, ``as_of_date`` and ``attempt`` are recorded on the durable
        job row only — they carry the attribution and retry count a resume
        after a container restart needs, and don't affect in-memory behaviour.
        """
        with self._lock:
            if flight_id in self._entries:
                return None
            if triggered_by not in self.UNCAPPED_TRIGGERS:
                user_count = 0
                if user_id is not None:
                    user_count = sum(
                        1 for e in self._entries.values() if e.user_id == user_id
                    )
                will_wait = user_count >= self.MAX_PER_USER
                if will_wait:
                    if not wait_behind_own:
                        raise UserQueueLimitError(user_id, user_count, self.MAX_PER_USER)
                    if user_count >= self.MAX_PER_USER_ADMITTED:
                        raise UserQueueLimitError(
                            user_id, user_count, self.MAX_PER_USER_ADMITTED,
                        )
                else:
                    # Only runs headed for the executor count toward the queue
                    # depth: a held refresh waits in its owner's lane and takes
                    # no one else's place.
                    depth = len(self._entries) - len(self._held)
                    if depth >= self.MAX_QUEUE_DEPTH:
                        raise QueueFullError(depth)
            now_mono = time.monotonic()
            entry = RefreshEntry(
                flight_id=flight_id,
                user_id=user_id,
                status="queued",
                triggered_by=triggered_by,
                queued_at=datetime.now(tz=timezone.utc).isoformat(),
                queued_at_mono=now_mono,
            )
            self._entries[flight_id] = entry
            if not wait_behind_own:
                self._released.add(flight_id)

        # Durable mirror outside the lock — the registry lock is polled by the
        # GRIB warm loop and must never be held across DB I/O.
        if self._durable:
            from weatherbrief.storage import refresh_jobs

            job_id = refresh_jobs.record_queued(
                flight_id,
                user_id=user_id,
                triggered_by=triggered_by,
                source=source,
                as_of_date=as_of_date,
                attempt=attempt,
            )
            if job_id is not None:
                with self._lock:
                    self._job_ids[flight_id] = job_id
        return entry

    def start_or_hold(self, flight_id: str, start: Callable[[], object]) -> bool:
        """Start a ``wait_behind_own`` refresh now, or hold it behind its owner's.

        ``start`` hands the run to the executor. It is called at once (outside
        the lock) when the owner has fewer than ``MAX_PER_USER`` refreshes
        running; otherwise it is kept and called by :meth:`unregister` when
        the owner's running refresh ends. Returns True when started now, False
        when held. A held run's queue wait (``get_timing``) includes the hold.
        """
        with self._lock:
            entry = self._entries.get(flight_id)
            if entry is None:
                return False
            running = sum(
                1 for fid in self._released
                if fid != flight_id
                and (e := self._entries.get(fid)) is not None
                and e.user_id == entry.user_id
            )
            if entry.user_id is not None and running >= self.MAX_PER_USER:
                self._held[flight_id] = start
                entry.waiting_for_own = True
                entry.stage = "waiting_for_own"
                return False
            self._released.add(flight_id)
        self._call_start(flight_id, start)
        return True

    def is_waiting_for_own(self, flight_id: str) -> bool:
        with self._lock:
            return flight_id in self._held

    def _call_start(self, flight_id: str, start: Callable[[], object]) -> None:
        try:
            start()
        except Exception as exc:  # executor shut down: close the entry, don't leak it
            logger.error("Could not start refresh for %s", flight_id, exc_info=True)
            self.mark_outcome(flight_id, "failed", f"could not start: {exc}")
            self.unregister(flight_id)

    def _next_held_locked(self, user_id: str | None) -> tuple[str, Callable[[], object]] | None:
        """Pop the oldest held refresh of ``user_id`` if it may run now."""
        if user_id is None:
            return None
        running = sum(
            1 for fid in self._released
            if (e := self._entries.get(fid)) is not None and e.user_id == user_id
        )
        if running >= self.MAX_PER_USER:
            return None
        held = [
            self._entries[fid] for fid in self._held
            if fid in self._entries and self._entries[fid].user_id == user_id
        ]
        if not held:
            return None
        nxt = min(held, key=lambda e: e.queued_at_mono)
        start = self._held.pop(nxt.flight_id)
        nxt.waiting_for_own = False
        nxt.stage = None
        self._released.add(nxt.flight_id)
        return nxt.flight_id, start

    def set_refreshing(self, flight_id: str) -> None:
        with self._lock:
            if flight_id in self._entries:
                self._entries[flight_id].status = "refreshing"
                self._entries[flight_id].refreshing_at_mono = time.monotonic()
            job_id = self._job_ids.get(flight_id)
        if self._durable and job_id is not None:
            from weatherbrief.storage import refresh_jobs

            refresh_jobs.record_running(job_id)

    def get_timing(self, flight_id: str) -> tuple[float, float]:
        """Return (queue_wait_seconds, total_elapsed_seconds) for a flight.

        Must be called before unregister().
        """
        with self._lock:
            entry = self._entries.get(flight_id)
            if entry is None:
                return (0.0, 0.0)
            now = time.monotonic()
            total_elapsed = now - entry.queued_at_mono
            queue_wait = (
                (entry.refreshing_at_mono - entry.queued_at_mono)
                if entry.refreshing_at_mono is not None
                else total_elapsed
            )
            return (round(queue_wait, 2), round(total_elapsed, 2))

    def update_progress(self, flight_id: str, stage: str, detail: str | None = None) -> None:
        with self._lock:
            if flight_id in self._entries:
                self._entries[flight_id].stage = stage
                self._entries[flight_id].detail = detail
            job_id = self._job_ids.get(flight_id)
            due = False
            if job_id is not None:
                last = self._heartbeats.get(flight_id)
                now_mono = time.monotonic()
                due = last is None or (now_mono - last) >= self.HEARTBEAT_MIN_INTERVAL
                if due:
                    self._heartbeats[flight_id] = now_mono
        if self._durable and due:
            from weatherbrief.storage import refresh_jobs

            refresh_jobs.record_heartbeat(job_id, stage)

    def note_pack_path(self, flight_id: str, pack_path) -> None:
        """Record the pack directory a live refresh is writing into.

        Called from ``_prepare_refresh``, the one place every refresh path
        creates its pack dir — so a refresh killed before it writes its row
        still leaves a durable pointer at the orphan artifacts.
        """
        with self._lock:
            job_id = self._job_ids.get(flight_id)
        if self._durable and job_id is not None:
            from weatherbrief.storage import refresh_jobs

            refresh_jobs.record_pack_path(job_id, str(pack_path))

    def mark_outcome(self, flight_id: str, status: str, error: str | None = None) -> None:
        """Record how a refresh ended; ``unregister`` closes the row with it.

        Split from ``unregister`` on purpose: callers close the registry entry
        in a ``finally``, which is exactly what does *not* run when the process
        is killed. An unmarked entry therefore closes as ``failed``, and an
        entry never closed at all stays non-terminal — the orphan the resume
        pass looks for.
        """
        with self._lock:
            if flight_id in self._job_ids:
                self._outcomes[flight_id] = (status, error)

    def unregister(self, flight_id: str) -> None:
        with self._lock:
            removed = self._entries.pop(flight_id, None)
            self._watched.pop(flight_id, None)
            self._heartbeats.pop(flight_id, None)
            job_id = self._job_ids.pop(flight_id, None)
            outcome = self._outcomes.pop(flight_id, None)
            self._released.discard(flight_id)
            self._held.pop(flight_id, None)
            if removed is not None and not self._entries:
                self._idle_since = time.monotonic()
            # The owner's lane may now have room for the next held refresh.
            nxt = self._next_held_locked(removed.user_id) if removed is not None else None
        if self._durable and job_id is not None:
            from weatherbrief.storage import refresh_jobs

            status, error = outcome or (
                "failed", "refresh ended without recording an outcome",
            )
            refresh_jobs.record_finished(job_id, status, error)
        if nxt is not None:
            self._call_start(*nxt)

    # An entry older than this no longer counts as "active" for idle_seconds:
    # real refreshes finish in ~3-5 min and even a deep queue drains well
    # inside 30 min, so anything older is a leaked entry (a path that died
    # between register and its finally). Without this bound, one leak would
    # pin idle_seconds at 0.0 and silently disable GRIB warming until the
    # next restart (#490 follow-up). The queue display deliberately still
    # shows the leaked entry — only the warm-loop signal ignores it.
    STALE_ENTRY_SECONDS = 30 * 60

    def idle_seconds(self) -> float | None:
        """How long the briefing pipeline has been idle, in seconds.

        ``0.0`` while any refresh is queued or running, otherwise the seconds
        since the last one finished, or ``None`` when no refresh has run since
        process start. Read by the GRIB warm loop, which is discretionary and
        must not compete with an interactive briefing for memory or bandwidth
        (issue #490 — the 2026-07-23 05:09Z OOM).

        Entries older than :data:`STALE_ENTRY_SECONDS` are treated as leaked,
        not active: the pipeline counts as idle since the newest of them
        crossed the staleness bound (or since the registry last emptied,
        whichever is more recent activity).
        """
        with self._lock:
            now = time.monotonic()
            newest_entry: float | None = None
            for entry in self._entries.values():
                if now - entry.queued_at_mono < self.STALE_ENTRY_SECONDS:
                    return 0.0
                if newest_entry is None or entry.queued_at_mono > newest_entry:
                    newest_entry = entry.queued_at_mono
            candidates = []
            if self._idle_since is not None:
                candidates.append(now - self._idle_since)
            if newest_entry is not None:
                candidates.append(now - (newest_entry + self.STALE_ENTRY_SECONDS))
            if not candidates:
                return None
            return max(0.0, min(candidates))

    def get(self, flight_id: str) -> RefreshEntry | None:
        with self._lock:
            entry = self._entries.get(flight_id)
            return entry.model_copy() if entry else None

    def get_all_active(self) -> list[RefreshEntry]:
        with self._lock:
            return [e.model_copy() for e in self._entries.values()]

    def queue_snapshot(self) -> dict[str, int]:
        """Return counts of queued vs refreshing entries (for metrics)."""
        with self._lock:
            queued = sum(1 for e in self._entries.values() if e.status == "queued")
            refreshing = sum(1 for e in self._entries.values() if e.status == "refreshing")
            return {"queued": queued, "refreshing": refreshing}


class QueueFullError(Exception):
    """Raised when the refresh queue is at capacity."""

    def __init__(self, current_depth: int) -> None:
        self.current_depth = current_depth
        super().__init__(f"Refresh queue full ({current_depth} active)")


#: The process-wide registry. Durable: every transition is mirrored into
#: ``briefing_refresh_jobs`` so an interrupted refresh can be resumed at boot.
refresh_registry = _RefreshRegistry(durable=True)

router = APIRouter(prefix="/flights/{flight_id}/packs", tags=["packs"])


class ModelStatus(BaseModel):
    """Per-(model, source) freshness detail (issue #108)."""

    source: str  # registry key, e.g. "ecmwf:direct"
    pack_init: int | None = None  # Unix ts of the init the pack was built from
    latest_available: int  # Unix ts of latest known init for this source
    next_expected: str  # ISO datetime — wallclock when next run is expected
    # Provider-reported publish wallclock when known.  OM: from meta.json's
    # last_run_availability_time.  Direct GRIB: NOAA's S3 Last-Modified,
    # DWD's HTTP Last-Modified, ECMWF's local sentinel mtime.
    published_at: str | None = None
    state: str  # "current" | "stale" | "awaiting" | "delayed"
    # True when this source's latest available run reaches the flight's end
    # time.  Drives the tiered refresh gate: only models whose
    # latest run covers the flight count toward the refresh threshold.
    covers_horizon: bool = False


class ModelSourceDetail(BaseModel):
    """One (model, source) row for the freshness info popover.

    Distinct from :class:`ModelStatus` because a single pack-model can have
    *multiple* contributing sources (Open-Meteo as base + direct GRIB
    enrichment); ``models`` only carries the primary, while ``sources``
    enumerates every contributing path.
    """

    model: str  # pack-model name, e.g. "gfs"
    source: str  # registry key, e.g. "gfs:noaa"
    provider: str  # human display name: "NOAA", "DWD", "ECMWF", "Open-Meteo"
    role: str  # "primary" (in pack.model_sources) | "base" (OM under direct)
    init: int  # Unix ts of the run as it landed in the pack
    # Provider-reported publish wallclock — populated for all sources now
    # (OM meta.json; direct GRIB Last-Modified or sentinel mtime).
    published_at: str | None = None
    next_expected: str  # ISO datetime
    state: str  # "current" | "stale" | "awaiting" | "delayed"


class RefreshDecision(BaseModel):
    """Outcome of the tiered refresh gate."""

    mode: Literal["full", "realtime", "none"]
    reason: str
    needed: int          # models-updated threshold, capped by n_eligible
    n_eligible: int      # selected models whose latest run covers the flight
    n_updated: int       # eligible models with a newer-than-pack covering run
    days_out: int
    # ISO wallclock when enough not-yet-updated covering models will have
    # refreshed to cross the threshold — populated when mode != "full".
    eta_useful: str | None = None
    # Covering models not yet updated, soonest-first — the runs the user is
    # waiting on before a full refresh becomes worthwhile. Drives the freshness
    # bar's "awaiting {models}" hint.
    pending_models: list[str] = Field(default_factory=list)


class DataStatus(BaseModel):
    """Model freshness status.

    Back-compat fields (``fresh``, ``stale_models``, ``model_init_times``,
    ``next_expected_update``, ``next_expected_model``) are preserved so
    existing clients keep working.  ``models`` and ``marker_health`` are
    additive (issue #108).  ``sources`` enumerates every contributing
    (model, source) pair for the freshness info popover.
    """

    fresh: bool  # True = all models up to date for the flight horizon
    stale_models: list[str] = Field(default_factory=list)
    model_init_times: dict[str, int] = Field(default_factory=dict)  # latest known init per model
    next_expected_update: str | None = None  # earliest ISO datetime across sources
    next_expected_model: str | None = None  # which model updates next
    marker_health: str = "ok"  # "ok" | "suspect"
    models: dict[str, ModelStatus] = Field(default_factory=dict)
    sources: list[ModelSourceDetail] = Field(default_factory=list)
    # Tiered refresh gate outcome for the *current* lead time — what pressing
    # the refresh button will actually do (full pipeline / cheap real-time /
    # no-op).  Lets the freshness UI agree with the button instead of relying
    # on the raw ``fresh`` min-rule.  Populated when a flight is in context
    # (e.g. ``GET /packs/freshness``); ``None`` from contexts without a flight.
    refresh_decision: RefreshDecision | None = None


def _provider_label(source: str) -> str:
    """Human display name for a source key (fallback to the Title-cased suffix).

    Single source of truth is
    :data:`weatherbrief.fetch.freshness.registry.SOURCE_REGISTRY[source].provider_label`
    so the freshness popover, the data-sources API, and the help page all
    use the same label.  Falls back defensively so legacy packs with an
    unknown source key still render.
    """
    cfg = freshness_registry.SOURCE_REGISTRY.get(source)
    if cfg is not None and cfg.provider_label:
        return cfg.provider_label
    return source.split(":", 1)[-1].title()


class ChartTimeResponse(BaseModel):
    """A forecast chart's model run and valid time (ISO 8601 Z)."""

    init_time: str
    lead_h: int
    valid_time: str
    time_source: str  # "ocr" | "last_modified"


class PackMetaResponse(BaseModel):
    """Pack metadata in API responses."""

    flight_id: str
    fetch_timestamp: str
    days_out: int
    is_historical: bool = False
    has_gramet: bool
    # Why there is no GRAMET (#994), so the apps can say it instead of hiding
    # the section: not_linked / disabled / historical / daily_limit / failed /
    # expired, or refresh_to_fetch (built before the owner linked Autorouter or
    # turned GRAMET on; a refresh now fetches it). None when the pack has a
    # GRAMET, and when the reason is unknown (pre-#994 pack, mid-refresh).
    gramet_status: str | None = None
    has_skewt: bool
    has_digest: bool
    # True when the LLM digest was requested for this pack. False = the profile
    # had AI off, so the UI shows "AI summary off" + a Generate button instead
    # of a "generating" spinner. Defaults True for legacy packs.
    llm_digest_requested: bool = True
    has_advisories: bool = False
    has_alt_advisories: bool = False
    assessment: str | None
    assessment_reason: str | None
    # Long-range outlook (beyond the GRIB horizon), shown instead of the
    # traffic-light assessment: TRENDING_SETTLED / MIXED_SIGNALS / TRENDING_UNSETTLED.
    outlook: str | None = None
    outlook_reason: str | None = None
    alt_assessment: str | None = None
    alt_assessment_reason: str | None = None
    model_init_times: dict[str, int] = Field(default_factory=dict)
    grib_init_times: dict[str, int] = Field(default_factory=dict)
    models_skipped_region: list[str] = Field(default_factory=list)
    # NOTE: DiagnosticPublic (not Diagnostic) — strips `detail` and
    # `request_id` so we don't ship stack traces or upstream API
    # correlation ids to authenticated clients. The full Diagnostic
    # stays in the DB and on disk for debugging.
    diagnostics: list[DiagnosticPublic] = Field(default_factory=list)
    data_status: DataStatus | None = None
    # DWD Surface Analysis & Forecast — frontend uses these to decide
    # whether to render the section, which chart to default-select, and
    # to compute the "Issued Xh ago" caption client-side.
    dwd_charts_run_cycle: str | None = None
    dwd_charts_default_id: str | None = None
    dwd_charts_in_coverage: bool = False
    dwd_charts_within_horizon: bool = False
    # Per forecast chart id: the ICON run it was drawn from and its valid time,
    # read off the chart at refresh. Not stored on the pack — looked up in the
    # shared cache the bytes come from. Empty when the cycle predates stamping
    # or was evicted; the caption then falls back to "Issued Xh ago".
    dwd_charts_times: dict[str, ChartTimeResponse] = Field(default_factory=dict)
    # Met Office surface-pressure charts — second front-chart source.
    # ``metoffice_charts_public`` is env-derived (same for all users); the
    # frontend shows the source toggle when (admin OR this flag).
    metoffice_charts_run_cycle: str | None = None
    metoffice_charts_default_id: str | None = None
    metoffice_charts_in_coverage: bool = False
    metoffice_charts_within_horizon: bool = False
    metoffice_charts_public: bool = False
    # Météo-France TEMSI. Zone slug -> chosen validity; empty means no chart
    # (unconfigured, route outside French airspace, or — most often — the
    # briefing was built beyond TEMSI's ~3h horizon). The frontend keys the
    # section off this map, not off a run cycle.
    meteofrance_charts_options: list[dict[str, str]] = Field(default_factory=list)
    meteofrance_charts_default_id: str | None = None
    meteofrance_charts_in_coverage: bool = False
    meteofrance_charts_within_horizon: bool = False
    # The same charts as one server-built list (#799): which sources this pack
    # shows, each chart's label/caption/URL/overlay key and an immutable cache
    # key. iOS renders this instead of re-deriving the web's gating rules from
    # the flat fields above (which stay for the web). None only on responses
    # built before the field existed.
    charts: PackChartsManifest | None = None
    # Live flight Flexibility mode (timing scenarios). Injected fresh from the
    # flight row at serve time — NOT baked into the stored pack — so clients gate
    # the timing-scenario panel on the CURRENT value even when viewing an old
    # pack. None on legacy/un-enriched responses; clients then fall back to the
    # flight object's own flexibility.
    flexibility: FlexibilityMode | None = None
    # When the flight's live observation layer (#637) belongs to this pack:
    # when it last changed. Read off a small sidecar at serve time, never
    # stored on the pack. Clients compare it to what they hold to decide
    # whether to fetch ``GET /flights/{id}/live`` — a realtime refresh keeps
    # the pack timestamp, so ``fetch_timestamp`` alone cannot signal it.
    live_updated_at: str | None = None
    # #815: a highlight patched in after the tick's commit moves this, not
    # ``live_updated_at``; clients fetch ``/live`` when either moves.
    highlight_updated_at: str | None = None


def _live_meteofrance_options(
    meta: BriefingPackMeta,
) -> tuple[list[dict[str, str]], str | None]:
    """Stored TEMSI options, minus any whose chart bytes have been evicted.

    The pack *records* what was offered when the briefing was built — the same
    contract ``dwd_charts_*`` and ``metoffice_charts_*`` keep, and the reason
    those live in the DB at all. What differs is lifetime: the TEMSI cache
    holds ~48h of validities while a briefing lives indefinitely, and TEMSI's
    ~3h horizon means its options go stale far sooner than a +108h DWD
    forecast's do. Filtering on the way out keeps the record intact on the pack
    while stopping the picker offering a tab that would 410.

    Returns the surviving options and a default that points at one of them.
    """
    stored = meta.meteofrance_charts_options or []
    if not stored:
        return [], None

    from weatherbrief.fetch.meteofrance_charts import resolve_chart_path

    data_dir = paths.data_dir()
    live = [
        o for o in stored
        if o.get("zone")
        and o.get("run_cycle")
        and resolve_chart_path(data_dir, o["run_cycle"], o["zone"]) is not None
    ]

    default = meta.meteofrance_charts_default_id
    if default not in {f"{o['zone']}|{o['run_cycle']}" for o in live}:
        # The chart we meant to open on is gone. Options keep their
        # nearest-to-ETD order, so the first survivor is the next best.
        default = f"{live[0]['zone']}|{live[0]['run_cycle']}" if live else None
    return live, default


def _dwd_chart_times(meta: BriefingPackMeta) -> dict[str, ChartTimeResponse]:
    """The pack's DWD forecast charts' run and valid times, from the shared cache."""
    if not meta.dwd_charts_run_cycle:
        return {}

    from weatherbrief.fetch.dwd_charts import forecast_stamps

    data_dir = paths.data_dir()
    return {
        cid: ChartTimeResponse(**stamp.to_meta())
        for cid, stamp in forecast_stamps(data_dir, meta.dwd_charts_run_cycle).items()
    }


# Reasons a refresh can now fix once the owner links Autorouter / turns
# GRAMET on (#994). The others (failed, daily_limit, ...) are not re-tried by
# the refresh gate, so a failing Autorouter never loops paid refreshes.
_GRAMET_FIXABLE_REASONS = frozenset({GRAMET_NOT_LINKED, GRAMET_DISABLED})


def _gramet_owner_can_fetch(db: Session, flight) -> bool:
    """Would a refresh of ``flight`` now fetch a GRAMET for its owner?

    Linked Autorouter, GRAMET on in the flight's profile, not historical.
    The daily limit is left out: it resets daily and the next refresh
    records it as the reason if it still applies.
    """
    from weatherbrief.api.preferences import has_autorouter_link
    from weatherbrief.api.profiles import load_profile_context

    owner = flight.user_id
    if not owner or _classify_refresh_time(flight)[0]:
        return False
    if not has_autorouter_link(db, owner):
        return False
    settings = load_profile_context(db, flight.profile_id, owner).settings
    return bool(settings.get("gramet_enabled", True))


def _no_token_gramet_reason(db: Session | None, user_id: str) -> str:
    """Why a refresh that got no Autorouter token has no GRAMET (#994).

    A link that exists but yields no token (dev creds that no longer
    exchange) is ``failed``, not ``not_linked``: the refresh gate's override
    trusts ``has_autorouter_link``, so recording ``not_linked`` there would
    force a full run on every Refresh.
    """
    from weatherbrief.api.preferences import has_autorouter_link

    if db is not None and has_autorouter_link(db, user_id):
        return GRAMET_FAILED
    return GRAMET_NOT_LINKED


def _gramet_status(meta: BriefingPackMeta, owner_can_fetch: bool | None = None) -> str | None:
    """The ``gramet_status`` the apps show in place of a missing GRAMET (#994).

    ``owner_can_fetch`` is ``_gramet_owner_can_fetch`` for the flight, when the
    caller computed it (the read endpoints, for the flight's owner); None
    means "not known here" and the stored reason is reported as is.
    """
    if meta.has_gramet:
        return None
    reason = meta.gramet_skip_reason
    if reason in _GRAMET_FIXABLE_REASONS and owner_can_fetch:
        return "refresh_to_fetch"
    return reason


def _owner_can_fetch_for_viewer(db: Session, flight, viewer_id: str) -> bool | None:
    """``_gramet_owner_can_fetch`` for the owner viewing their flight, else None.

    A viewer of someone else's flight can't link the owner's Autorouter or
    refresh their flight, so they get the stored reason only.
    """
    if not flight.user_id or flight.user_id != viewer_id:
        return None
    try:
        return _gramet_owner_can_fetch(db, flight)
    except Exception:
        logger.warning("GRAMET status lookup failed for %s", flight.id, exc_info=True)
        return None


def _meta_to_response(
    meta: BriefingPackMeta,
    data_status: DataStatus | None = None,
    flexibility: FlexibilityMode | None = None,
    departure_time: datetime | None = None,
    chart_cycle_memo: dict | None = None,
    gramet_owner_can_fetch: bool | None = None,
) -> PackMetaResponse:
    """``departure_time`` (the flight's current ETD) only shapes the charts
    manifest: TEMSI captions name their gap to departure, and the offline
    prefetch subset is picked around it. Omit it where no flight is at hand.
    ``chart_cycle_memo`` is shared across a list of packs (see
    ``build_pack_charts_manifest``)."""
    has_advisories = pack_has_advisories(meta.artifact_path)
    mf_options, mf_default = _live_meteofrance_options(meta)
    metoffice_public = _metoffice_public()
    charts = build_pack_charts_manifest(
        meta,
        data_dir=paths.data_dir(),
        meteofrance_options=mf_options,
        meteofrance_default_id=mf_default,
        metoffice_public=metoffice_public,
        departure_time=departure_time,
        cycle_memo=chart_cycle_memo,
    )

    return PackMetaResponse(
        flight_id=meta.flight_id,
        fetch_timestamp=meta.fetch_timestamp.isoformat(),
        days_out=meta.days_out,
        is_historical=meta.is_historical,
        has_gramet=meta.has_gramet,
        gramet_status=_gramet_status(meta, gramet_owner_can_fetch),
        has_skewt=meta.has_skewt,
        has_digest=meta.has_digest,
        llm_digest_requested=meta.llm_digest_requested,
        has_advisories=has_advisories,
        has_alt_advisories=meta.has_alt_advisories,
        assessment=meta.assessment,
        assessment_reason=meta.assessment_reason,
        outlook=meta.outlook,
        outlook_reason=meta.outlook_reason,
        alt_assessment=meta.alt_assessment,
        alt_assessment_reason=meta.alt_assessment_reason,
        model_init_times=meta.model_init_times,
        grib_init_times=meta.grib_init_times,
        models_skipped_region=meta.models_skipped_region,
        diagnostics=[d.to_public() for d in meta.diagnostics],
        data_status=data_status,
        dwd_charts_run_cycle=meta.dwd_charts_run_cycle,
        dwd_charts_default_id=meta.dwd_charts_default_id,
        dwd_charts_in_coverage=meta.dwd_charts_in_coverage,
        dwd_charts_within_horizon=meta.dwd_charts_within_horizon,
        dwd_charts_times=_dwd_chart_times(meta),
        metoffice_charts_run_cycle=meta.metoffice_charts_run_cycle,
        metoffice_charts_default_id=meta.metoffice_charts_default_id,
        metoffice_charts_in_coverage=meta.metoffice_charts_in_coverage,
        metoffice_charts_within_horizon=meta.metoffice_charts_within_horizon,
        metoffice_charts_public=metoffice_public,
        meteofrance_charts_options=mf_options,
        meteofrance_charts_default_id=mf_default,
        meteofrance_charts_in_coverage=meta.meteofrance_charts_in_coverage,
        meteofrance_charts_within_horizon=meta.meteofrance_charts_within_horizon,
        charts=charts,
        flexibility=flexibility,
        live_updated_at=live_updated_at_iso(meta.artifact_path),
        highlight_updated_at=highlight_updated_at_iso(meta.artifact_path),
    )

    try:
        from weatherbrief.storage.flights import _resolve_artifact_path
        from weatherbrief.tasks.live_layer import live_updated_at_for_pack

        ts = live_updated_at_for_pack(_resolve_artifact_path(artifact_path))
        return ts.isoformat() if ts is not None else None
    except Exception:
        logger.warning("live_updated_at lookup failed for %s", artifact_path, exc_info=True)
        return None


@router.get("", response_model=list[PackMetaResponse])
def list_flight_packs(
    flight_id: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """List all packs (history) for a flight. Any authenticated user can view."""
    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    packs = list_packs(db, flight_id)
    # Every pack carries its charts manifest (iOS switches to a history entry
    # as is); packs of one run cycle share its disk reads.
    chart_cycle_memo: dict = {}
    # Only the latest pack can say "refresh to fetch": a refresh adds a new
    # pack, it never changes an older one, which keeps its stored reason.
    can_fetch = (
        _owner_can_fetch_for_viewer(db, flight, user_id)
        if packs and not packs[0].has_gramet else None
    )
    return [_meta_to_response(
        p, flexibility=flight.flexibility, departure_time=flight.departure_time,
        chart_cycle_memo=chart_cycle_memo,
        gramet_owner_can_fetch=can_fetch if i == 0 else None,
    ) for i, p in enumerate(packs)]


@router.get("/latest", response_model=PackMetaResponse)
def get_latest_pack(
    flight_id: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the most recent pack for a flight. Any authenticated user can view."""
    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    packs = list_packs(db, flight_id)
    if not packs:
        raise HTTPException(status_code=404, detail="No packs yet for this flight")
    latest = packs[0]
    return _meta_to_response(
        latest, flexibility=flight.flexibility, departure_time=flight.departure_time,
        gramet_owner_can_fetch=(
            None if latest.has_gramet else _owner_can_fetch_for_viewer(db, flight, user_id)
        ),
    )


@router.get("/freshness", response_model=DataStatus)
def get_freshness(
    flight_id: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Check whether the latest pack's data is still fresh."""
    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    packs = list_packs(db, flight_id)
    if not packs:
        return DataStatus(fresh=False)

    # Attach the tiered-gate outcome for the current lead time so the freshness
    # UI reflects what the refresh button will actually do (and not just the
    # raw min-rule ``fresh`` flag). The params-change override applies here too,
    # not only on the refresh endpoints: without it the bar reports "up to date"
    # right after a parameter edit while pressing the button runs a full refresh
    # — the banner-disagrees-with-the-button symptom this gate exists to remove.
    return gated_data_status(packs[0], flight)


# Pack-model name -> freshness source key when GRIB enrichment succeeds for
# that model.  Single source of truth: used by both ``_finalize_refresh``
# (records ``model_sources`` on new packs) and ``_backfill_sources`` (infers
# source for legacy packs missing the column).
#
# The icon slot's default here is ICON-EU; when a briefing was actually
# enriched from ICON-D2 the pipeline reports it via ``result.grib_sources``,
# which ``_finalize_refresh`` prefers over this static map (issue #456).
# Legacy packs (pre-#456) predate ICON-D2, so ``icon → icon_eu:dwd`` remains
# correct for ``_backfill_sources``.
_DIRECT_SOURCE_KEYS: dict[str, str] = {
    "ecmwf": "ecmwf:direct",
    "gfs": "gfs:noaa",
    "icon": "icon_eu:dwd",
}

# Candidate (pack-model -> source) pairs used to evaluate a *from-scratch* pack
# — one that recorded no model data because every model was out of horizon when
# it was first built (e.g. a flight set up weeks ahead).  Such a pack has no
# recorded model set to gate against, so the refresh gate would otherwise be
# permanently stuck at "no model covers" even after a model comes into range.
# Each model's candidate is the GRIB source its slot is built from (#957), not
# Open-Meteo's, which only a fallback reads now: gfs:noaa (16 d), ecmwf:direct
# (192 h at 00/12z), icon_eu:dwd (120 h at 00/12z).  ECMWF's direct horizon is
# shorter than Open-Meteo's 10 d, so a far-out flight becomes eligible from
# GFS first and from ECMWF only at ~8 d.  See ``_build_data_status``'
# from-scratch branch.
_SCRATCH_CANDIDATES: dict[str, str] = {
    "gfs": "gfs:noaa",
    "ecmwf": "ecmwf:direct",
    "icon": "icon_eu:dwd",
}


def model_for_source(source: str) -> str:
    """Return the model name keyed in the marker store for ``source``.

    The store keys by ``(source, model_from_source_prefix)`` -- e.g.
    ``("icon_eu:dwd", "icon_eu")``.  Pack-side ``model_sources`` may map
    pack-model ``"icon"`` to source ``"icon_eu:dwd"``; we strip the suffix
    here to find the matching marker.
    """
    return source.split(":", 1)[0]


# Source-key suffix decides which pack init-time field carries the pack's init.
# Direct sources record into ``grib_init_times``; Open-Meteo records into
# ``model_init_times``.
def _pack_init_for_source(pack: BriefingPackMeta, model: str, source: str) -> int | None:
    if source.endswith(":openmeteo"):
        return pack.model_init_times.get(model)
    return pack.grib_init_times.get(model) or pack.model_init_times.get(model)


def _no_open_meteo_part(pack: BriefingPackMeta, model: str) -> bool:
    """True when *model*'s slot in *pack* had no Open-Meteo base (#940, #957).

    A slot built wholly from GRIB (AROME's meteofrance, UKV's ukmo, a
    GRIB-primary ECMWF/ICON/GFS slot with no fallback point) records its GRIB
    run as its ``model_init_times`` entry, so there is no Open-Meteo "base"
    row to show. Open-Meteo's init on the same run as GRIB reads the same way:
    the basis line collapses that case to the primary anyway.
    """
    grib = pack.grib_init_times.get(model)
    return grib is not None and pack.model_init_times.get(model) == grib


def _backfill_sources(pack: BriefingPackMeta) -> dict[str, str]:
    """Infer ``model_sources`` for legacy packs created before issue #108.

    A model with a ``grib_init_times`` entry was direct-GRIB enriched; the
    rest came from Open-Meteo.  Direct-source mapping comes from the
    module-level :data:`_DIRECT_SOURCE_KEYS` so it stays in sync with
    pack-recording in :func:`_finalize_refresh`.
    """
    if pack.model_sources:
        # A source retired from the registry (``ukmo:openmeteo``, #937) is
        # left out: unknown freshness for that model, rather than a KeyError
        # on every registry lookup below. Rebuilding the pack records the
        # current source.
        return {
            m: src for m, src in pack.model_sources.items()
            if src in freshness_registry.SOURCE_REGISTRY
        }
    out: dict[str, str] = {}
    all_models = set(pack.model_init_times) | set(pack.grib_init_times)
    for model in all_models:
        if model in pack.grib_init_times and model in _DIRECT_SOURCE_KEYS:
            out[model] = _DIRECT_SOURCE_KEYS[model]
        else:
            src = f"{model}:openmeteo"
            if src in freshness_registry.SOURCE_REGISTRY:
                out[model] = src
    return out


def _inline_check(
    source: str, model: str,
) -> tuple[datetime, datetime, datetime | None] | None:
    """Best-effort one-shot dynamic check used when the marker is suspect.

    Falls back to the registry's expected delivery time if the dynamic
    check fails — better than reporting nothing.  Returns
    ``(init, next_expected, published_at)`` aware UTC datetimes;
    ``published_at`` may still be ``None`` if the dispatch couldn't
    determine one (e.g. ECMWF sentinel race, missing HTTP header).
    """
    from weatherbrief.fetch.freshness import registry
    from weatherbrief.fetch.freshness.sources import check_source as _sync_check

    observed = _sync_check(source, model)
    if observed is None:
        # Last-resort: synthesize from registry
        init, nxt = registry.initial_marker_for(source)
        return init, nxt, None
    return (
        observed.init,
        registry.next_run_after(source, observed.init),
        observed.published_at,
    )


def _build_data_status(pack: BriefingPackMeta, flight: Flight) -> DataStatus:
    """Marker-based freshness for one pack (issue #108).

    Pure compute when markers are healthy: zero HTTP fan-out.  For each
    (model, source) recorded on the pack:

    1. Read the marker (or backfill via inline check if suspect/missing).
    2. Pack is stale for this source iff:
       - ``marker.init > pack.init`` AND
       - the new run's horizon reaches the flight's end time.
    """
    from datetime import timedelta as _td

    from weatherbrief.fetch.freshness import LOOP_INTERVAL, registry
    from weatherbrief.fetch.freshness.markers import get_store

    sources = _backfill_sources(pack)
    from_scratch = not sources
    if from_scratch:
        # The pack recorded no model data — every model was out of horizon when
        # it was first built.  There is no pack model set to gate against, so
        # evaluate the candidate primaries against the current horizon instead.
        # A covering run we have never fetched is treated as actionable
        # ("stale") below, so the refresh gate runs a full from-scratch refresh
        # once the flight comes into range — and still returns "none" (nothing
        # eligible) while every model is still out of horizon.
        sources = dict(_SCRATCH_CANDIDATES)

    flight_end = flight.departure_time + _td(hours=flight.flight_duration_hours or 0)
    store = get_store()

    models_out: dict[str, ModelStatus] = {}
    sources_out: list[ModelSourceDetail] = []
    next_expected_candidates: list[tuple[datetime, str]] = []
    health = "ok"
    any_stale = False
    stale_models: list[str] = []

    def _resolve_marker(source: str, model: str) -> tuple[datetime, datetime, datetime | None] | None:
        """Return (init, next_expected, published_at) or None on suspect+failure."""
        nonlocal health
        marker = store.get_sync(source, model_for_source(source))
        if marker is None or marker.is_stale(LOOP_INTERVAL):
            health = "suspect"
            return _inline_check(source, model_for_source(source))
        return marker.init, marker.next_expected, marker.published_at

    for model, source in sources.items():
        resolved = _resolve_marker(source, model)
        if resolved is None:
            continue
        init, nxt, published_at = resolved

        pack_init_ts = _pack_init_for_source(pack, model, source)
        horizon = registry.run_horizon(source, init)
        run_covers_flight = (init + horizon) >= flight_end

        if pack_init_ts is None:
            if from_scratch and run_covers_flight:
                # No data ever fetched for this model and a run now covers the
                # flight — a full refresh will finally produce it.  Mark it
                # actionable so the gate runs the pipeline from scratch.
                state = "stale"
                any_stale = True
                stale_models.append(model)
            else:
                state = "current"
        elif int(init.timestamp()) > pack_init_ts and run_covers_flight:
            state = "stale"
            any_stale = True
            stale_models.append(model)
        elif int(init.timestamp()) > pack_init_ts:
            # Newer run exists but doesn't cover the flight → not actionable.
            state = "current"
        else:
            now = datetime.now(timezone.utc)
            state = "delayed" if now > nxt else "awaiting"

        published_at_iso = published_at.isoformat() if published_at else None
        models_out[model] = ModelStatus(
            source=source,
            pack_init=pack_init_ts,
            latest_available=int(init.timestamp()),
            next_expected=nxt.isoformat(),
            published_at=published_at_iso,
            state=state,
            covers_horizon=run_covers_flight,
        )
        next_expected_candidates.append((nxt, model))

        # Primary row in the popover-friendly list — uses the run that
        # actually landed in the pack (pack_init_ts) so the popover shows
        # what the pilot is looking at, not just what's now-available.
        sources_out.append(ModelSourceDetail(
            model=model,
            source=source,
            provider=_provider_label(source),
            role="primary",
            init=pack_init_ts if pack_init_ts is not None else int(init.timestamp()),
            published_at=published_at_iso,
            next_expected=nxt.isoformat(),
            state=state,
        ))

        # When the primary is direct GRIB, Open-Meteo may also have
        # contributed: the surface base of an Open-Meteo-first slot, or the
        # fallback points of a GRIB-primary one.  Surface that as a "base" row
        # so the popover honestly shows both sources, and only then (#957):
        # a slot built wholly from GRIB has none (``_no_open_meteo_part``).
        if not source.endswith(":openmeteo"):
            om_source = f"{model}:openmeteo"
            om_pack_init = pack.model_init_times.get(model)
            if (
                _no_open_meteo_part(pack, model)
                or om_source not in freshness_registry.SOURCE_REGISTRY
            ):
                om_pack_init = None
            if om_pack_init is not None:
                om_resolved = _resolve_marker(om_source, model)
                if om_resolved is not None:
                    om_init, om_nxt, om_pub = om_resolved
                    om_pub_iso = om_pub.isoformat() if om_pub else None
                    # Compute the OM base's actual marker state instead of
                    # hardcoding "current" — the popover should honestly
                    # reflect a delayed OM publish, even when the pack's
                    # primary direct source is fine.
                    om_now = datetime.now(timezone.utc)
                    if int(om_init.timestamp()) > om_pack_init:
                        om_horizon = registry.run_horizon(om_source, om_init)
                        om_state = (
                            "stale" if (om_init + om_horizon) >= flight_end
                            else "current"
                        )
                    elif om_now > om_nxt:
                        om_state = "delayed"
                    else:
                        om_state = "current" if int(om_init.timestamp()) == om_pack_init else "awaiting"
                    sources_out.append(ModelSourceDetail(
                        model=model,
                        source=om_source,
                        provider=_provider_label(om_source),
                        role="base",
                        init=om_pack_init,
                        published_at=om_pub_iso,
                        next_expected=om_nxt.isoformat(),
                        state=om_state,
                    ))

    next_time = None
    next_model = None
    if next_expected_candidates:
        next_expected_candidates.sort(key=lambda c: c[0])
        next_time, next_model = next_expected_candidates[0]

    return DataStatus(
        fresh=not any_stale,
        stale_models=stale_models,
        model_init_times={m: s.latest_available for m, s in models_out.items()},
        next_expected_update=next_time.isoformat() if next_time else None,
        next_expected_model=next_model,
        marker_health=health,
        models=models_out,
        sources=sources_out,
    )




# ---------------------------------------------------------------------------
# Tiered refresh gating
# ---------------------------------------------------------------------------

# How many *eligible* models (latest run covers the flight) must have a newer
# covering run before a manual refresh runs the full pipeline.  Stricter the
# further out the flight is — a single model tick shouldn't trigger a full
# token+compute+disk refresh of a multi-day-out picture.  Capped by the number
# of eligible models so small selections still work (see ``decide_refresh``).
_REFRESH_THRESHOLD_DEFAULT = 3  # days_out >= 2
_REFRESH_THRESHOLD_BY_DAYS_OUT = {0: 1, 1: 2}


def _refresh_threshold(days_out: int) -> int:
    """Models-updated threshold for a given lead time (uncapped)."""
    if days_out <= 0:
        return _REFRESH_THRESHOLD_BY_DAYS_OUT[0]
    return _REFRESH_THRESHOLD_BY_DAYS_OUT.get(days_out, _REFRESH_THRESHOLD_DEFAULT)


def _days_out_now(flight: Flight, now: datetime | None = None) -> int:
    """Lead time in whole days from now (UTC) to the flight's departure date.

    ``now`` overrides the reference instant so a caller that already pinned one
    (e.g. ``decide_resume``) gets the same answer from every check it makes,
    instead of this one silently re-reading the wall clock.
    """
    now = now or datetime.now(timezone.utc)
    return (flight.departure_time.date() - now.date()).days


def pending_coverage_date(flight: Flight, as_of: datetime | None = None) -> date | None:
    """Coverage-start date if the flight is beyond the booking horizon, else None.

    Beyond the dual-model horizon no model run reaches the flight date, so a
    refresh can only produce an empty pack. Callers use this to short-circuit
    the pipeline (returning a benign "pending coverage" no-op) until the flight
    crosses into range. The returned date is when the first briefing becomes
    available (departure − horizon).

    ``as_of`` pins the reference date: pass the refresh's ``as_of_date`` so a
    caller backtesting a still-future flight (e.g. the ``investigateflight``
    skill, simulating the coverage that would exist at that pinned date) is
    evaluated as of that date rather than being unconditionally shunted into the
    no-op by wall-clock "now". Defaults to now.
    """
    from weatherbrief.fetch.variables import (
        coverage_start_date,
        is_beyond_forecast_horizon,
    )

    ref = (as_of or datetime.now(timezone.utc)).date()
    if not is_beyond_forecast_horizon(flight.departure_time.date(), ref):
        return None
    return coverage_start_date(flight.departure_time.date())


def _realtime_what(observed: bool) -> str:
    """What a gated D-0 press actually refreshes, for the reason line."""
    return "METAR/TAF and observed conditions" if observed else "METAR/TAF"


def refresh_counting_models(
    model_names: list[str], advisory_models: list[str] | None,
) -> list[str]:
    """The pack models whose newer runs count toward a full refresh (#940).

    The flight's advisory models, resolved exactly as the advisories resolve
    them (``None`` → every model; an empty intersection → every model), so
    the refresh gate and the grades agree on the default. Display-only
    models (``meteofrance``, ``ukmo``, ``gem`` on the system profiles) still
    update whenever a refresh runs for another reason.
    """
    from weatherbrief.tasks.advise import _compute_advisory_model_names

    return _compute_advisory_model_names(list(model_names), advisory_models)


def resolve_flight_advisory_models(flight: Flight) -> list[str] | None:
    """``advisory_models`` of the profile the flight's refresh would load.

    The same profile lookup as the refresh path (``load_profile_context``,
    falling back to the user's default profile). None (every model) when the
    profile sets none or cannot be read: the gate then counts every model,
    as it did before #940.
    """
    from weatherbrief.api.profiles import load_profile_context

    db = None
    try:
        db = SessionLocal()
        settings = load_profile_context(
            db, getattr(flight, "profile_id", None), getattr(flight, "user_id", ""),
        ).settings
        models = settings.get("advisory_models")
        return list(models) if models else None
    except Exception:
        # Warning, not debug: None widens the refresh gate to every model.
        logger.warning("advisory_models lookup failed for %s; counting every model",
                       getattr(flight, "id", "?"), exc_info=True)
        return None
    finally:
        if db is not None:
            db.close()


def decide_refresh(
    status: DataStatus,
    days_out: int,
    *,
    observed: bool = False,
    advisory_models: list[str] | None = None,
) -> RefreshDecision:
    """Decide whether a manual refresh runs the full pipeline, a cheap
    real-time observations refresh, or nothing.

    Pure function of the per-model freshness states already computed by
    :func:`_build_data_status` (which encodes flight-horizon coverage in each
    ``ModelStatus.covers_horizon``).  The gate is progressively stricter the
    further out the flight is:

    - ``needed = min(threshold[days_out], n_eligible)`` with threshold
      ``{>=2: 3, 1: 2, 0: 1}``.
    - ``full`` when ``n_updated >= needed`` (enough covering models have a
      newer run to be worth a full re-run).
    - ``realtime`` at D-0 when not ``full`` — a D-0 press always at least
      pulls fresh METAR/TAF (the caller runs ``run_realtime_refresh``).
    - ``none`` otherwise — a no-op carrying a reason and the ETA of the next
      useful update.

    ``observed`` says whether this deployment collects observed conditions
    (#574), and changes only the wording: the same cheap path re-samples radar,
    lightning and cloud tops from local frames, so a reason that named METAR/TAF
    alone would under-report what the press actually did.  It is a parameter
    rather than an ``observed_enabled()`` call so this stays a pure function of
    its arguments.

    The ``min(..., n_eligible)`` cap means small model selections still work:
    2 models selected -> D-2/D-1 both need both; 1 model -> every press runs.

    Only the flight's ``advisory_models`` count toward ``n_eligible`` /
    ``n_updated`` (#940, :func:`refresh_counting_models`; None = every
    model): at D-0 one model is enough, so AROME's 3-hourly runs would
    otherwise turn every press on a meteofrance flight into a full refresh.
    """
    counting = set(refresh_counting_models(list(status.models), advisory_models))
    items = [(name, ms) for name, ms in status.models.items() if name in counting]
    n_eligible = sum(1 for _, ms in items if ms.covers_horizon)
    n_updated = sum(1 for _, ms in items if ms.covers_horizon and ms.state == "stale")
    threshold = _refresh_threshold(days_out)

    # No model's latest run reaches the flight horizon yet — a full refresh
    # can't help, so never "full" (n_updated is necessarily 0 here too).
    if n_eligible == 0:
        # days_out <= 0 (not just == 0): an in-progress flight refreshed after
        # crossing UTC midnight has days_out == -1 but is still live (see
        # _classify_refresh_time) and must still get the realtime METAR/TAF
        # fallback rather than a silent no-op. Matches _refresh_threshold's <= 0.
        if days_out <= 0:
            return RefreshDecision(
                mode="realtime",
                reason=(
                    f"D-0: refreshing live {_realtime_what(observed)} "
                    "(no model run covers the flight horizon)"
                ),
                needed=threshold, n_eligible=0, n_updated=0, days_out=days_out,
            )
        return RefreshDecision(
            mode="none",
            reason="No model run covers the flight horizon yet",
            needed=threshold, n_eligible=0, n_updated=0, days_out=days_out,
            eta_useful=status.next_expected_update,
        )

    needed = min(threshold, n_eligible)

    # Covering models not yet updated, soonest-first. The k-th entry is when the
    # threshold will be crossed (a full refresh becomes worthwhile); the names
    # are the runs the user is waiting on, surfaced in the freshness bar.
    pending = sorted(
        (datetime.fromisoformat(ms.next_expected), ms.next_expected, name)
        for name, ms in items
        if ms.covers_horizon and ms.state != "stale" and ms.next_expected
    )
    pending_models = [name for _, _, name in pending]

    if n_updated >= needed:
        return RefreshDecision(
            mode="full",
            reason=(
                f"{n_updated} of {n_eligible} covering model(s) have a newer "
                f"run (need {needed}) — running full refresh"
            ),
            needed=needed, n_eligible=n_eligible, n_updated=n_updated, days_out=days_out,
            pending_models=pending_models,
        )

    # Not enough covering models updated: the k-th pending run crosses threshold.
    k = needed - n_updated
    eta_useful = pending[k - 1][1] if 0 < k <= len(pending) else None

    if days_out <= 0:  # includes in-progress flights past UTC midnight (days_out == -1)
        return RefreshDecision(
            mode="realtime",
            reason=(
                f"D-0: only {n_updated} of {needed} covering model(s) updated "
                f"— refreshing live {_realtime_what(observed)}"
            ),
            needed=needed, n_eligible=n_eligible, n_updated=n_updated, days_out=days_out,
            eta_useful=eta_useful, pending_models=pending_models,
        )

    return RefreshDecision(
        mode="none",
        reason=(
            f"Only {n_updated} of {needed} covering model(s) updated for a "
            f"D-{days_out} flight — no refresh needed"
        ),
        needed=needed, n_eligible=n_eligible, n_updated=n_updated, days_out=days_out,
        eta_useful=eta_useful, pending_models=pending_models,
    )


def apply_params_change_override(
    decision: RefreshDecision,
    latest: BriefingPackMeta,
    flight: Flight,
) -> RefreshDecision:
    """Force a full refresh when the newest pack was built for *different* flight
    parameters (issue #552).

    :func:`decide_refresh` is a pure function of model-run freshness and knows
    nothing about the flight itself having changed. Right after a departure-time,
    duration, altitude or route edit there is no new model run, so it answers
    ``none`` (or ``realtime`` at D-0) and the endpoint hands the OLD pack back as
    ``complete``. The client — which the PATCH just told ``refetch_needed`` —
    then reports "Briefing regenerated" over a briefing computed for the previous
    departure time. ``force=true`` is admin-gated, so no client could work around
    it.

    Comparing the pack's stamped parameter hash with the flight's current one
    closes that. It is stateless and self-healing: it needs no edit bookkeeping,
    and it catches an edit made on another device or through the MCP tools just
    as well as one made here.

    A pack with no stamp (written before migration 088) is left alone —
    treating NULL as "changed" would force one full refresh for every legacy pack
    the first time its owner pressed the button.
    """
    if decision.mode == "full" or latest.flight_params_hash is None:
        return decision
    current = compute_flight_params_hash(flight)
    if latest.flight_params_hash == current:
        return decision
    logger.info(
        "Refresh gate for %s: forcing full — pack params hash %s != current %s",
        flight.id, latest.flight_params_hash, current,
    )
    # Clear the "what are we waiting on" fields along with the mode: they describe
    # a *model-run* wait that no longer gates anything, and a "full" decision that
    # still lists pending models is internally inconsistent for any client reading
    # DataStatus.refresh_decision.
    return decision.model_copy(update={
        "mode": "full",
        "reason": (
            "Flight parameters changed since this briefing was built "
            "— running full refresh"
        ),
        "eta_useful": None,
        "pending_models": [],
    })


def apply_aircraft_change_override(
    decision: RefreshDecision,
    latest: BriefingPackMeta,
    flight: Flight,
) -> RefreshDecision:
    """Force a full refresh when the newest pack was built for a different
    aircraft (#1170).

    Since #1005 the aircraft sets the climb and descent path stored in the
    pack, and ``advisories/recalculate`` reuses that stored path. An aircraft
    edit (performance, cruise speed, ceiling, FIKI), a different aircraft on
    the flight, or a new default for a flight without its own aircraft, with
    no newer model run, would otherwise leave the old path in place: ``none``
    before the day, METAR/TAF only on it.

    Kept apart from :func:`apply_params_change_override` and its hash on
    purpose: folding the aircraft into ``compute_flight_params_hash`` would make
    every stamped pack differ from its flight. A pack with no stamp (before
    migration 131) is left alone, and so is a failed lookup: neither may read
    as "changed".
    """
    stamp = getattr(latest, "aircraft_params_hash", None)  # tests pass stand-ins
    if decision.mode == "full" or stamp is None:
        return decision
    db = None
    try:
        db = SessionLocal()
        current = _current_aircraft_params_hash(db, flight)
    except Exception:
        logger.warning("Aircraft refresh-gate check failed for %s",
                       getattr(flight, "id", "?"), exc_info=True)
        return decision
    finally:
        if db is not None:
            db.close()
    if current == stamp:
        return decision
    logger.info(
        "Refresh gate for %s: forcing full — pack aircraft hash %s != current %s",
        flight.id, stamp, current,
    )
    return decision.model_copy(update={
        "mode": "full",
        "reason": "Aircraft changed since this briefing was built — running full refresh",
        "eta_useful": None,
        "pending_models": [],
    })


_RESOLVE = object()


def apply_gramet_override(
    decision: RefreshDecision,
    latest: BriefingPackMeta,
    flight: Flight,
) -> RefreshDecision:
    """Force a full refresh when the newest pack has no GRAMET only because the
    owner had not linked Autorouter, or had GRAMET off, and now could (#994).

    Without it, a Refresh right after linking answers "already fresh" until a
    model updates, and the pilot never sees the GRAMET they just enabled. It is
    one shot: the new pack has a GRAMET or a reason outside
    ``_GRAMET_FIXABLE_REASONS`` (failed, daily_limit), so a failing Autorouter
    never loops paid refreshes. Packs from before #994 (no reason) are left
    alone, like legacy packs in :func:`apply_params_change_override`.
    """
    reason = getattr(latest, "gramet_skip_reason", None)  # tests pass stand-ins
    if (
        decision.mode == "full"
        or getattr(latest, "has_gramet", False)
        or reason not in _GRAMET_FIXABLE_REASONS
    ):
        return decision
    db = None
    try:
        db = SessionLocal()
        can_fetch = _gramet_owner_can_fetch(db, flight)
    except Exception:
        logger.warning("GRAMET refresh-gate check failed for %s", getattr(flight, "id", "?"),
                       exc_info=True)
        can_fetch = False
    finally:
        if db is not None:
            db.close()
    if not can_fetch:
        return decision
    logger.info(
        "Refresh gate for %s: forcing full — pack has no GRAMET (%s), now fetchable",
        flight.id, reason,
    )
    return decision.model_copy(update={
        "mode": "full",
        "reason": "GRAMET can now be fetched for this flight — running full refresh",
        "pending_models": [],
        "eta_useful": None,
    })


def gated_data_status(
    latest: BriefingPackMeta,
    flight: Flight,
    *,
    now: datetime | None = None,
    params_override: bool = True,
    gramet_override: bool = True,
    advisory_models: "list[str] | None | object" = _RESOLVE,
) -> DataStatus:
    """Single entry point for "what would a refresh do for this flight right now?".

    Bundles the three steps every consumer of the tiered gate needs — build the
    per-model :class:`DataStatus`, run :func:`decide_refresh` for the current
    lead time, apply :func:`apply_params_change_override` — and returns the
    status with ``refresh_decision`` populated.

    It exists because the override was *opt-in* at six separate call sites, and
    three of them only became correct via follow-up commits after the fact
    (issue #558). The failure it prevents is silent: a flight whose parameters
    were just edited has, by construction, no new model run behind it, so the
    bare gate answers ``none`` and the caller hands back a pack computed for the
    *previous* departure time — labelled up to date, with nothing anywhere
    reporting an error.

    ``params_override=False`` is the one deliberate exception, taken by the
    routine scheduler cycle: an edit there is already followed by a
    client-driven refresh, so forcing a full run per edited flight would only
    buy a second one. Making it an argument keeps that exclusion visible at the
    single site that wants it rather than an invisible omission at the five
    that don't.

    The same flag covers :func:`apply_aircraft_change_override` (#1170): an
    aircraft edit is a flight edit for this purpose, and the routine cycle
    must not run an extra full refresh for it, nor open a DB session per
    flight to look the aircraft up.

    ``gramet_override`` (:func:`apply_gramet_override`, #994) is left off by
    the routine scheduler cycle for the same reason: the owner's own Refresh
    after linking Autorouter fetches the GRAMET, and the cycle would otherwise
    look up Autorouter links for every never-linked user's flights each pass.

    ``now`` pins the reference instant for the lead-time computation, so a
    caller with its own clock (the resume path) stays deterministic under test.

    ``advisory_models`` is the flight's profile setting (#940); left out, it
    is read from the profile here (:func:`resolve_flight_advisory_models`),
    so every caller counts the same models toward a full refresh.

    Callers keep their own ``list_packs``/``if packs:`` guard: several need the
    pack itself afterwards, and "no pack at all" is not a question for the gate.
    """
    if advisory_models is _RESOLVE:
        advisory_models = resolve_flight_advisory_models(flight)
    status = _build_data_status(latest, flight)
    decision = decide_refresh(
        status, _days_out_now(flight, now), observed=observed_enabled(),
        advisory_models=advisory_models,
    )
    if params_override:
        decision = apply_params_change_override(decision, latest, flight)
        decision = apply_aircraft_change_override(decision, latest, flight)
    if gramet_override:
        decision = apply_gramet_override(decision, latest, flight)
    status.refresh_decision = decision
    return status


def _can_force_refresh(request: Request, db: Session) -> bool:
    """Return True if the user is allowed to force-refresh (admin or dev mode)."""
    if is_dev_mode():
        return True
    from weatherbrief.api.admin import is_admin_request
    return is_admin_request(request, db)


# --- Stage metadata for SSE progress ---

_STAGE_LABELS: dict[str, str] = {
    "route_interpolation": "Interpolating route",
    "elevation_profile": "Fetching terrain data",
    "fetch_forecasts": "Fetching forecasts",
    "grib_enrichment": "Downloading detailed weather data",
    "waypoint_analysis": "Analyzing waypoints",
    "route_analysis": "Analyzing route points",
    "route_advisories": "Evaluating route advisories",
    "alt_advisories": "Evaluating alt-time advisories",
    "route_weather": "Fetching METAR/TAF observations",
    "save_snapshot": "Saving snapshot",
    "fetch_gramet": "Fetching GRAMET",
    "generate_skewt": "Generating Skew-T",
    "briefing_ready": "Briefing ready",
    "llm_digest": "Generating AI digest",
    "live_observations": "Updating live observations",
    "waiting_for_own": "Waiting for your other briefing refresh to finish",
}

_STAGE_PROGRESS: dict[str, float] = {
    "route_interpolation": 0.05,
    "elevation_profile": 0.08,
    "fetch_forecasts": 0.40,
    "grib_enrichment": 0.45,
    "waypoint_analysis": 0.50,
    "route_analysis": 0.58,
    "route_advisories": 0.62,
    "alt_advisories": 0.63,
    "route_weather": 0.64,
    "save_snapshot": 0.65,
    "fetch_gramet": 0.75,
    "generate_skewt": 0.85,
    # The SSE handler emits a dedicated `briefing_ready` event instead of a
    # generic `progress` event for this stage (see refresh_briefing_stream),
    # so this entry is only consumed by the polling /refresh/status endpoint
    # to surface the stage label between provisional persist and digest.
    "briefing_ready": 0.88,
    "llm_digest": 0.95,
    "live_observations": 0.98,
}


# Grace period after a flight's estimated arrival during which it still counts
# as "in progress" for refresh purposes. A pilot who refreshes shortly after
# (or during) the flight legitimately wants a fresh, full briefing — paid API,
# LLM digest, GRAMET, no admin gate — for the remaining route, not the degraded
# historical path. Only once the flight is well past does it become historical.
_INFLIGHT_GRACE = timedelta(hours=3)

# Hard upper bound on the live window, measured from departure. `flight_duration_hours`
# is user-supplied and not upper-bounded server-side (the web UI caps it at 12h, but
# the API doesn't enforce that), so a large value would otherwise keep a flight
# classified "in progress" indefinitely — never admin-gated, never dropping to the
# free archive path, always spending on the paid API + LLM digest + GRAMET. Cap the
# live window so a flight is "in progress" for at most this long after departure,
# regardless of the stored duration.
_MAX_INFLIGHT_WINDOW = timedelta(hours=12)


def _classify_refresh_time(flight, now: datetime | None = None) -> tuple[bool, datetime | None]:
    """Classify a flight for refresh, returning ``(is_historical, grib_as_of)``.

    - Not yet departed → ``(False, None)``: normal live refresh.
    - In progress or within the post-arrival grace window →
      ``(False, departure_time)``: still a live refresh (paid API + digest),
      but GRIB run-selection is pinned to the departure time so the chosen run
      actually forecasts the flight window. Without this, run-selection would
      pick the freshest run — whose init can fall *after* the window — and
      the forecast-hour window would clamp every pre-init hour to f000 (the
      analysis snapshot), silently mis-enriching the flight.
    - Well past (beyond estimated arrival + grace, or past the max window) →
      ``(True, None)``: historical archive path (free API, no digest, admin-only).

    The live window is ``min(duration + grace, _MAX_INFLIGHT_WINDOW)`` from
    departure, so an unbounded/oversized ``flight_duration_hours`` can't keep a
    flight "in progress" (and off the historical cost ceiling) forever.
    """
    now = now or datetime.now(timezone.utc)
    if flight.departure_time >= now:
        return False, None
    duration_h = flight.flight_duration_hours or 0.0
    live_window = min(timedelta(hours=duration_h) + _INFLIGHT_GRACE, _MAX_INFLIGHT_WINDOW)
    if now <= flight.departure_time + live_window:
        return False, flight.departure_time
    return True, None


def _build_route_config(flight, db_path):
    """Build a RouteConfig from a flight, resolving waypoints."""
    from weatherbrief.airports import resolve_waypoints
    from weatherbrief.models import RouteConfig

    if not flight.waypoints:
        raise ValueError("Flight has no waypoints defined")
    waypoint_objs, rejected = resolve_waypoints(flight.waypoints, db_path)
    if rejected:
        logger.warning(
            "Flight %s: briefing route dropped %d waypoint(s) from %s: %s",
            getattr(flight, "id", "?"), len(rejected), flight.waypoints,
            [(r.name, r.reason) for r in rejected],
        )
    return RouteConfig(
        name=flight.route_name or " \u2192 ".join(flight.waypoints),
        waypoints=waypoint_objs,
        cruise_altitude_ft=flight.cruise_altitude_ft,
        flight_ceiling_ft=flight.flight_ceiling_ft,
        flight_duration_hours=flight.flight_duration_hours,
        level_changes=list(getattr(flight, "level_changes", None) or []),
    )


def _resolve_cruise_ias_kt(db, flight):
    """Resolve the flight's cruise IAS (kt) for the headwind advisory's TAS.

    Speed comes only from the aircraft (#777): the flight's own, else — for a
    NULL ``aircraft_id`` — the owner's default aircraft
    (``resolve_flight_aircraft``). Returns ``None`` when nothing usable is
    known (no DB, speedless aircraft), and the advisory keeps its generic
    default.
    """
    from weatherbrief.atmo import resolve_cruise_speed_ias

    aircraft_speed = None
    if db is not None:
        try:
            from weatherbrief.storage.aircraft import resolve_flight_aircraft

            ac = resolve_flight_aircraft(db, flight)
            if ac is not None:
                aircraft_speed = ac.cruise_speed_kt
        except Exception:
            logger.warning("cruise IAS: aircraft lookup failed", exc_info=True)

    return resolve_cruise_speed_ias(aircraft_speed)


def _flight_profile_says_fiki(db, flight) -> bool:
    """The flight's profile (its own, else the owner's default) still says FIKI (#850)."""
    from weatherbrief.analysis.advisories.aircraft_icing import profile_declares_fiki
    from weatherbrief.api.profiles import _get_default_profile
    from weatherbrief.storage.flights import load_profile

    try:
        profile = load_profile(db, flight.profile_id) if flight.profile_id else None
        if profile is None or profile.user_id != flight.user_id:
            profile = _get_default_profile(db, flight.user_id)
    except KeyError:
        profile = _get_default_profile(db, flight.user_id)
    return profile is not None and profile_declares_fiki(profile.settings, profile.system_template_key)


def _equipage_for_aircraft(db, flight, ac, *, profile_fiki: bool = True):
    """Build the ``AircraftEquipage`` for an already resolved aircraft row.

    The shared core of :func:`_resolve_equipage` and the refresh gate's
    :func:`_current_aircraft_params_hash`. Raises on a failed lookup: callers
    decide what a failure means. ``profile_fiki=False`` skips the profile read
    (the gate's hash leaves that field out).
    """
    from weatherbrief.models import AircraftEquipage
    from weatherbrief.storage.aircraft import aircraft_performance

    if ac is not None and not ac.is_placeholder:
        fiki = bool(ac.is_fiki)
        return AircraftEquipage(
            known=True, fiki=fiki, ceiling_ft=ac.ceiling_ft,
            profile_fiki=profile_fiki and not fiki and _flight_profile_says_fiki(db, flight),
            performance=aircraft_performance(ac),
        )
    if ac is not None:
        # The placeholder: unknown aircraft, but its cruise speed
        # still picks trainer vs high-performance (#1005).
        return AircraftEquipage(performance=aircraft_performance(ac))
    return AircraftEquipage()


def _resolve_equipage(db, flight):
    """The flight's aircraft equipage for the icing card (#827).

    Same resolution path as the cruise speed (``resolve_flight_aircraft``). No
    DB, no aircraft, the synthesised placeholder, or a failed lookup all give an
    *unknown* aircraft, which the card grades as non-FIKI and labels so.
    """
    from weatherbrief.models import AircraftEquipage

    if db is not None:
        try:
            from weatherbrief.storage.aircraft import resolve_flight_aircraft

            return _equipage_for_aircraft(db, flight, resolve_flight_aircraft(db, flight))
        except Exception:
            logger.warning("equipage: aircraft lookup failed", exc_info=True)
    return AircraftEquipage()


def _current_aircraft_params_hash(db, flight) -> str:
    """Hash of the aircraft *flight* resolves to now, as the pack stamp has it (#1170).

    Same resolution as :func:`_resolve_equipage` and :func:`_resolve_cruise_ias_kt`
    (a flight without an aircraft uses the owner's default), hashed by
    ``compute_aircraft_params_hash``. Raises on a failed lookup, unlike those
    two: a failure must not read as "the aircraft changed".
    """
    from weatherbrief.atmo import resolve_cruise_speed_ias
    from weatherbrief.storage.aircraft import resolve_flight_aircraft

    ac = resolve_flight_aircraft(db, flight)
    equipage = _equipage_for_aircraft(db, flight, ac, profile_fiki=False)
    ias = resolve_cruise_speed_ias(ac.cruise_speed_kt if ac is not None else None)
    return compute_aircraft_params_hash(equipage, ias)


def _aircraft_params_stamp(db, flight, equipage, cruise_ias_kt: float | None) -> str | None:
    """The pack's aircraft stamp, or ``None`` ("don't know") after a failed lookup.

    ``_resolve_equipage`` and ``_resolve_cruise_ias_kt`` hide a failed lookup
    behind an unknown aircraft. Stamping that would read as "aircraft changed"
    at the next gate check and run one needless full refresh. So the stamp is
    kept only when the lookup that raises agrees with what the briefing uses.
    """
    if db is None:
        return None
    try:
        current = _current_aircraft_params_hash(db, flight)
    except Exception:
        logger.warning("aircraft stamp: lookup failed, pack left unstamped", exc_info=True)
        return None
    used = compute_aircraft_params_hash(equipage, cruise_ias_kt)
    return used if used == current else None


def _write_pack_resolved_settings(pack_path: Path, profile_ctx, *, written_by: str) -> None:
    """Write ``resolved_settings.json`` for a pack (#1059). Never fails a refresh.

    *written_by* (``"refresh"`` or ``"recalculate_advisories"``) tells the two
    apart: a recalculation re-grades ``route_advisories.json`` with the profile
    as it is now, while the pack's other artifacts keep the refresh's settings.
    A failed write is logged as an error: without the record the eval re-run
    grades this pack with whatever the defaults are later.
    """
    from weatherbrief.analysis.advisories.profile_defaults import write_resolved_settings

    try:
        write_resolved_settings(
            pack_path, profile_ctx.resolved,
            profile_id=profile_ctx.profile_id,
            written_at=datetime.now(tz=timezone.utc).isoformat(),
            written_by=written_by,
        )
    except Exception:
        logger.error(
            "resolved_settings.json write failed for %s (profile %s): eval re-runs of "
            "this pack will grade with later defaults", pack_path, profile_ctx.profile_id,
            exc_info=True,
        )


def _prepare_refresh(flight, db_path, user_id, flight_id, db=None, *, is_privileged=False, as_of_time=None):
    """Shared setup for both sync and streaming refresh endpoints.

    If a DB session is provided, loads user preferences (models, autorouter
    credentials) and applies them to the BriefingOptions.
    """
    from weatherbrief.fetch.variables import MODEL_ENDPOINTS
    from weatherbrief.models import ModelSource
    from weatherbrief.pipeline import BriefingOptions

    route = _build_route_config(flight, db_path)

    fetch_ts = datetime.now(tz=timezone.utc)
    pack_path = pack_dir_for(user_id, flight_id, fetch_ts)
    pack_path.mkdir(parents=True, exist_ok=True)
    # Every refresh path funnels through here, so this is the one place that
    # can tell the durable job row where its artifacts are going (issue #499).
    refresh_registry.note_pack_path(flight_id, pack_path)

    # Load settings from the flight's profile (falls back to user default profile)
    autorouter_creds = None
    models = None
    advisory_models = None
    flight_rules = None
    adv_config: dict = {}
    do_gramet = True
    gramet_skip_reason: str | None = None  # why do_gramet is False (#994)
    do_llm_digest = True
    do_icing_enhance = True
    auto_front_detection = True  # front-detection artifact (#195); default-on
    compute_alternates = True  # weather-based divert candidates, D-2 inward (#210); default-on (graduated)
    icing_method = None
    corridor_grading = False
    cloud_source = None
    convective_method = None
    digest_guidance = None
    locale = None
    units_region = "auto"
    profile_name_for_digest = None
    profile_settings: dict = {}
    declared_approach_icaos: list[str] = []
    if db is not None:
        from weatherbrief.api.preferences import (
            load_autorouter_token,
            load_declared_approaches,
            load_units_region,
            load_user_locale,
        )
        from weatherbrief.api.profiles import load_profile_context

        autorouter_creds = load_autorouter_token(db, user_id)
        locale = load_user_locale(db, user_id)
        units_region = load_units_region(db, user_id)
        declared_approach_icaos = load_declared_approaches(db, user_id)
        # Resolved settings: code defaults -> template -> stored overrides
        # (#1059). Recorded in the pack so investigations and eval reruns read
        # what this briefing was graded with, not the profile as it is later.
        profile_ctx = load_profile_context(db, flight.profile_id, user_id)
        profile_settings = profile_ctx.settings
        profile_name_for_digest = profile_ctx.name
        _write_pack_resolved_settings(pack_path, profile_ctx, written_by="refresh")

        profile_models = profile_settings.get("models")
        if profile_models:
            valid = {m.value for m in ModelSource} & set(MODEL_ENDPOINTS)
            models = [ModelSource(m) for m in profile_models if m in valid]

        advisory_models = profile_settings.get("advisory_models")  # may be None

        # Service toggles from profile
        do_gramet = profile_settings.get("gramet_enabled", True)
        if not do_gramet:
            gramet_skip_reason = GRAMET_DISABLED
        do_llm_digest = profile_settings.get("llm_digest_enabled", True)
        do_icing_enhance = profile_settings.get("icing_severity_enhance", False)
        auto_front_detection = profile_settings.get("auto_front_detection", True)
        compute_alternates = profile_settings.get("compute_alternates", True)
        icing_method = profile_settings.get("icing_method")
        cloud_source = profile_settings.get("cloud_source")
        convective_method = profile_settings.get("convective_method")
        corridor_grading = bool(profile_settings.get("corridor_grading", False))
        flight_rules = profile_settings.get("flight_rules")  # "vfr_only" or "vfr_ifr"
        digest_guidance = profile_settings.get("digest_guidance")
        adv_config = profile_settings.get("advisories", {})

    # Check rate limits before running the pipeline
    if db is not None:
        from weatherbrief.api.usage import check_rate_limits, check_service_limits

        check_rate_limits(db, user_id, bypass=is_privileged)

        # Gracefully skip optional services that have hit their daily limit
        limits = check_service_limits(db, user_id)
        if do_gramet and not limits["gramet"]:
            logger.info("GRAMET daily limit reached for %s — skipping", user_id)
            do_gramet = False
            gramet_skip_reason = GRAMET_DAILY_LIMIT
        if not limits["llm_digest"]:
            logger.info("LLM digest daily limit reached for %s — skipping", user_id)
            do_llm_digest = False
        if do_llm_digest:
            from weatherbrief.api.limits import llm_budget_exhausted

            if llm_budget_exhausted(db, user_id=user_id):
                # The briefing still runs; the pack comes out without an AI
                # summary, and the on-demand "Generate" path says why.
                logger.info("Daily LLM budget reached — no AI summary for %s", flight_id)
                do_llm_digest = False

    # Classify by flight time. A just-departed / in-progress flight stays on the
    # live path (paid API + LLM digest + GRAMET); only a well-past flight becomes
    # historical (free archive API, no digest/GRAMET).
    is_historical, inflight_as_of = _classify_refresh_time(flight)
    if is_historical:
        do_gramet = False
        gramet_skip_reason = GRAMET_HISTORICAL
        do_llm_digest = False
    elif do_gramet and not autorouter_creds:
        # run_gramet would skip anyway; record why so the apps can say it.
        do_gramet = False
        gramet_skip_reason = _no_token_gramet_reason(db, user_id)
    # Pin GRIB run-selection to departure for an in-progress flight so the run
    # covers the window instead of clamping pre-init hours to f000. An explicit
    # admin as_of_date (already in `as_of_time`) takes precedence.
    if as_of_time is None and inflight_as_of is not None:
        as_of_time = inflight_as_of

    options = BriefingOptions(
        enrich_grib=True,
        fetch_gramet=do_gramet,
        gramet_skip_reason=gramet_skip_reason,
        generate_skewt=False,
        generate_llm_digest=do_llm_digest,
        output_dir=pack_path,
        autorouter_token=autorouter_creds,
        user_id=user_id,
        airports_db_path=db_path,
        declared_approach_icaos=declared_approach_icaos,
        icing_severity_enhance=do_icing_enhance,
        auto_front_detection=auto_front_detection,
        compute_alternates=compute_alternates,
        historical_mode=is_historical,
    )
    if as_of_time:
        options.as_of_time = as_of_time
    # NOTE: options.alt_departure_time is deliberately NOT set anymore — the
    # synchronous in-pipeline alt stage is retired. Alternate-time grading now
    # runs in the timing-scenario background job (``tasks/time_scan_runner``,
    # queued by ``_persist_pack_finalize``), gated on Flight.flexibility, and
    # still writes route_advisories_alt.json + the pack-row alt fields. The
    # BriefingOptions field stays for direct pipeline callers (tests/debug).
    if icing_method:
        options.icing_method = icing_method
    options.corridor_grading = corridor_grading
    if cloud_source:
        options.cloud_source = cloud_source
    if convective_method:
        options.convective_method = convective_method
    if models:
        options.models = models
    if advisory_models:
        options.advisory_models = advisory_models
    if flight_rules:
        options.flight_rules = flight_rules
    if adv_config.get("aggregation"):
        options.advisory_aggregation = adv_config["aggregation"]
    if adv_config.get("enabled") is not None:
        options.advisory_enabled = adv_config["enabled"]
    if adv_config.get("params"):
        options.advisory_params = adv_config["params"]
    if locale:
        options.locale = locale
    # Resolve an 'auto' units preference against the route's detected region so
    # the LLM prompt formats visibility in US units for US flights.
    from weatherbrief.fetch.variables import ModelRegion, detect_model_region
    from weatherbrief.units import resolve_units_region

    # Mixed/transatlantic routes (ModelRegion.GLOBAL) resolve to europe here, so a
    # US pilot's 'auto' digest on an EGLL->KJFK leg gets metric visibility. Matches
    # the frontend (regionFromIcaos returns null -> europe). Forced us/europe wins.
    detected = "us" if detect_model_region(route) == ModelRegion.NORTH_AMERICA else "europe"
    options.units_region = resolve_units_region(units_region, detected)
    options.profile_id = flight.profile_id
    options.profile_name = profile_name_for_digest
    options.cruise_speed_ias_kt = _resolve_cruise_ias_kt(db, flight)
    options.equipage = _resolve_equipage(db, flight)
    # What the refresh gate compares with the flight's aircraft next time (#1170).
    options.aircraft_params_hash = _aircraft_params_stamp(
        db, flight, options.equipage, options.cruise_speed_ias_kt,
    )
    if digest_guidance:
        options.guidance_key = digest_guidance

    # Return the *resolved* as_of_time (may have been set to the in-progress GRIB
    # pin above) so callers finalize the pack with the same value the pipeline
    # used — otherwise _build_pack_meta recomputes days_out from "today" and a
    # cross-midnight in-progress pack gets a negative/stale lead time.
    return route, fetch_ts, pack_path, options, as_of_time


def _measure_pack_size(pack_path: Path) -> int:
    """Sum file sizes under a pack directory."""
    total = 0
    for dirpath, _dirnames, filenames in os.walk(pack_path):
        for f in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                pass
    return total


def _charge_briefing_cost(
    db: Session,
    user_id: str,
    usage,
    result_size_bytes: int,
    usage_row_id: int,
) -> None:
    """Compute and charge the cost for a briefing. Failures are logged but never block."""
    try:
        from weatherbrief.api.credits import charge_briefing, get_active_cost_config
        from weatherbrief.costs import compute_cost, config_from_row

        config_row = get_active_cost_config(db)
        if not config_row:
            return

        config, config_id = config_from_row(config_row)
        breakdown = compute_cost(
            input_tokens=usage.llm_input_tokens or 0,
            output_tokens=usage.llm_output_tokens or 0,
            result_size_bytes=result_size_bytes,
            config=config,
            config_id=config_id,
            cache_read_tokens=usage.llm_cache_read_tokens or 0,
            cache_write_tokens=usage.llm_cache_write_tokens or 0,
        )
        charge_briefing(db, user_id, usage_row_id, breakdown)
        logger.info(
            "Charged $%.4f to %s (usage #%d)",
            breakdown.total_usd, user_id, usage_row_id,
        )
    except Exception:
        logger.warning("Failed to charge briefing cost for %s", user_id, exc_info=True)


def _build_pack_meta(
    flight_id: str,
    flight: Flight,
    fetch_ts: datetime,
    pack_path: Path,
    result: "BriefingResult",
    *,
    as_of_time: datetime | None = None,
    provisional: bool = False,
) -> BriefingPackMeta:
    """Build a ``BriefingPackMeta`` from a (possibly partial) ``BriefingResult``.

    Pure: builds the model object only — does not touch the DB.

    When ``provisional=True`` (called between phase 6 and phase 7), the LLM
    digest hasn't run yet, so ``has_digest`` is forced to False and the
    assessment is derived from the route advisories rather than the digest.

    When ``provisional=False`` (called after phase 7), ``has_digest`` reflects
    whether the digest succeeded and the assessment prefers the digest's
    output (falling back to the advisories-derived value when the digest
    failed).
    """
    if as_of_time:
        days_out = (flight.departure_time.date() - as_of_time.date()).days
    else:
        days_out = (flight.departure_time.date() - datetime.now(timezone.utc).date()).days

    # model_init_times: the run each fetched slot carries (#957). A slot
    # Open-Meteo served (up front, or as a GRIB-primary fallback for some
    # points) records Open-Meteo's init, read by the fetch alongside that
    # request; a slot built wholly from GRIB records its GRIB run, which is
    # also how ``_no_open_meteo_part`` tells the freshness popover there is
    # no Open-Meteo base to show. Only fetched slots: a skipped model must not
    # appear once with an init and once tagged "skipped".
    om_init_times = result.open_meteo_init_times or {}
    init_times: dict[str, int] = {}
    for m in result.models_fetched:
        if m in om_init_times:
            init_times[m] = om_init_times[m]
        elif m in result.grib_init_times:
            # Built from GRIB, or Open-Meteo's meta.json unreadable: the GRIB
            # run is the best record of what the slot shows.
            init_times[m] = result.grib_init_times[m]

    # model_sources records which freshness source produced each model's data.
    # Default = Open-Meteo for every fetched model; overridden to the matching
    # direct-GRIB source where GRIB enrichment succeeded.  Used by the
    # marker-based freshness check (issue #108).
    model_sources: dict[str, str] = {m: f"{m}:openmeteo" for m in init_times}
    grib_sources = result.grib_sources or {}
    for m in result.grib_init_times:
        # Prefer the source the enrichment actually used (icon may be D2 or EU,
        # #456); fall back to the static default for legacy results.
        key = grib_sources.get(m) or _DIRECT_SOURCE_KEYS.get(m)
        if key:
            model_sources[m] = key

    # Derive alt assessment from alt advisory result if available
    alt_assessment = None
    alt_assessment_reason = None
    has_alt_advisories = False
    if result.alt_advisory_result and result.alt_advisory_result.manifest:
        has_alt_advisories = True
        from weatherbrief.tasks.advise import derive_assessment_from_advisories
        alt_assessment, alt_assessment_reason = derive_assessment_from_advisories(
            result.alt_advisory_result.manifest,
        )

    from weatherbrief.tasks.advise import ASSESSMENT_UNAVAILABLE

    # Assessment: prefer the digest's, fall back to the advisories manifest.
    # The manifest is in-memory on the BriefingResult after phase 3; only
    # fall through to the on-disk read when callers (e.g. legacy unit tests)
    # provide a result that doesn't carry the manifest.
    assessment: str | None = None
    assessment_reason: str | None = None
    outlook: str | None = None
    outlook_reason: str | None = None
    if not provisional and result.digest:
        # A long-range digest carries an ``outlook`` instead of a GREEN/AMBER/RED
        # assessment; keep them mutually exclusive so the UI shows one or the other.
        if isinstance(result.digest, LongRangeDigest):
            outlook = result.digest.outlook
            outlook_reason = result.digest.outlook_reason
        else:
            assessment = result.digest.assessment
            assessment_reason = result.digest.assessment_reason
    # Fall back to the advisory-derived assessment only in the short-range regime.
    # A long-range pack must never show a GREEN/AMBER/RED verdict — not even a
    # *provisional* one (before its digest runs, both assessment and outlook are
    # None, which would otherwise trip this fallback and flash a traffic light on
    # a D-8+ flight). Gate on the regime via days_out, not on digest presence.
    is_long_range = days_out > ecmwf_grib_horizon_days()
    derived_assessment: str | None = None
    derived_reason: str | None = None
    if not is_long_range:
        derived_assessment, derived_reason = _assessment_from_advisories(
            result.route_advisories_manifest, pack_path,
        )
    if assessment is None and outlook is None and not is_long_range:
        assessment, assessment_reason = derived_assessment, derived_reason

    # #392: absent data must never read as a verdict — not even the LLM's. The
    # digest narrates the advisories; it cannot conjure data we don't have, and
    # its schema only lets it answer GREEN/AMBER/RED, so an empty manifest gets
    # a confident traffic light out of it. The deterministic derivation is the
    # one that knows whether anything actually graded, so it wins here.
    #
    # In practice the pipeline skips the digest entirely in this case (see
    # pipeline.py phase 7) — this clamp is the backstop that also covers the
    # on-demand /digest/generate path and any caller that hands us a digest.
    if derived_assessment == ASSESSMENT_UNAVAILABLE and outlook is None:
        assessment, assessment_reason = derived_assessment, derived_reason

    # Compact RED/AMBER breakdown for the flights-list card chips. Denormalized
    # from the same in-memory manifest used for the assessment above — the list
    # path reads it straight from the DB column, never re-parsing the JSON.
    advisory_summary = _advisory_summary_from_manifest(
        result.route_advisories_manifest, pack_path,
    )

    has_digest = False if provisional else (result.digest_path is not None)

    return BriefingPackMeta(
        flight_id=flight_id,
        fetch_timestamp=fetch_ts,
        days_out=days_out,
        has_gramet=result.gramet_path is not None,
        gramet_skip_reason=None if result.gramet_path is not None else result.gramet_skip_reason,
        has_skewt=len(result.skewt_paths) > 0,
        has_digest=has_digest,
        llm_digest_requested=result.llm_digest_requested,
        assessment=assessment,
        assessment_reason=assessment_reason,
        advisory_summary=advisory_summary,
        outlook=outlook,
        outlook_reason=outlook_reason,
        # NULL on the provisional pass (digest hasn't run); set on finalize from
        # the run_digest-controlled run_id (trace correlation).
        digest_trace_id=result.digest_trace_id,
        artifact_path=str(pack_path),
        model_init_times=init_times,
        grib_init_times=result.grib_init_times,
        model_sources=model_sources,
        models_skipped_region=result.models_skipped_region,
        diagnostics=list(result.diagnostics),
        alt_assessment=alt_assessment,
        alt_assessment_reason=alt_assessment_reason,
        has_alt_advisories=has_alt_advisories,
        dwd_charts_run_cycle=result.dwd_charts_run_cycle,
        dwd_charts_default_id=result.dwd_charts_default_id,
        dwd_charts_in_coverage=result.dwd_charts_in_coverage,
        dwd_charts_within_horizon=result.dwd_charts_within_horizon,
        metoffice_charts_run_cycle=result.metoffice_charts_run_cycle,
        metoffice_charts_default_id=result.metoffice_charts_default_id,
        metoffice_charts_in_coverage=result.metoffice_charts_in_coverage,
        metoffice_charts_within_horizon=result.metoffice_charts_within_horizon,
        meteofrance_charts_options=result.meteofrance_charts_options,
        meteofrance_charts_default_id=result.meteofrance_charts_default_id,
        meteofrance_charts_in_coverage=result.meteofrance_charts_in_coverage,
        meteofrance_charts_within_horizon=result.meteofrance_charts_within_horizon,
        # What this briefing was computed *for*. The refresh gate compares it
        # with the flight's current parameters so an edit forces a full re-run
        # even before any new model run lands (#552).
        flight_params_hash=compute_flight_params_hash(flight),
        # The aircraft it was computed with, resolved in _prepare_refresh; the
        # gate forces a full re-run when the flight's aircraft changes (#1170).
        aircraft_params_hash=getattr(result, "aircraft_params_hash", None),
    )


def _assessment_from_advisories(
    manifest: "RouteAdvisoriesManifest | None",
    pack_path: Path,
) -> tuple[str | None, str | None]:
    """Derive (assessment, reason) from advisories.

    Prefers the in-memory manifest; falls back to reading
    ``route_advisories.json`` from disk only when the caller didn't supply
    one (legacy callers / tests that hand-build a partial BriefingResult).
    Returns ``(None, None)`` if no manifest is available so the pack row
    falls back to NULL — the briefing UI handles missing assessments
    gracefully.
    """
    from weatherbrief.tasks.advise import derive_assessment_from_advisories

    if manifest is not None:
        try:
            return derive_assessment_from_advisories(manifest)
        except Exception:
            # Broad catch is intentional: derive_assessment_from_advisories
            # iterates over advisory entries and could raise anything an
            # individual evaluator surfaces (AttributeError on a malformed
            # status enum, KeyError on a missing field, etc.). Provisional
            # persist must never abort the pipeline — fall back to NULL.
            # Don't narrow this to (ValueError, AttributeError); a future
            # change to the manifest format would silently bubble through.
            logger.warning(
                "Could not derive assessment from in-memory manifest — falling back to NULL",
                exc_info=True,
            )
            return (None, None)

    adv_path = Path(pack_path) / "route_advisories.json"
    if not adv_path.exists():
        return (None, None)
    try:
        loaded = _RouteAdvisoriesManifest.model_validate_json(adv_path.read_text())
        return derive_assessment_from_advisories(loaded)
    except Exception:
        # Same broad catch as the in-memory path above: I/O can raise OSError,
        # validation can raise ValueError, and derive_assessment_from_advisories
        # can raise AttributeError/KeyError on malformed entries. Persisting
        # the pack must never abort because of an assessment-derivation hiccup.
        logger.warning(
            "Could not derive assessment from %s — falling back to NULL",
            adv_path, exc_info=True,
        )
        return (None, None)


def _advisory_summary_from_manifest(
    manifest: "_RouteAdvisoriesManifest | None",
    pack_path: Path,
) -> "AdvisorySummary | None":
    """Denormalize a compact RED/AMBER summary for the flights-list card.

    Prefers the in-memory manifest; falls back to reading
    ``route_advisories.json`` from disk only when the caller didn't supply
    one (legacy callers / tests that hand-build a partial BriefingResult).
    Returns ``None`` when no manifest is available — the card renders nothing
    in that case, same as for old packs without the column. Broad ``except``
    mirrors ``_assessment_from_advisories``: persisting the pack must never
    abort because of a summary-derivation hiccup.
    """
    from weatherbrief.tasks.advise import summarize_advisories

    if manifest is not None:
        try:
            return summarize_advisories(manifest)
        except Exception:
            logger.warning(
                "Could not summarize advisories from in-memory manifest — leaving NULL",
                exc_info=True,
            )
            return None

    adv_path = Path(pack_path) / "route_advisories.json"
    if not adv_path.exists():
        return None
    try:
        loaded = _RouteAdvisoriesManifest.model_validate_json(adv_path.read_text())
        return summarize_advisories(loaded)
    except Exception:
        logger.warning(
            "Could not summarize advisories from %s — leaving NULL",
            adv_path, exc_info=True,
        )
        return None


def _persist_pack_provisional(
    flight_id: str,
    flight: Flight,
    fetch_ts: datetime,
    pack_path: Path,
    result: "BriefingResult",
    db: Session,
    *,
    as_of_time: datetime | None = None,
) -> BriefingPackMeta:
    """Insert a provisional pack row at the briefing_ready milestone.

    The LLM digest hasn't run yet — ``has_digest=False`` and the assessment
    comes from advisories. ``_persist_pack_finalize`` will update this row
    once the digest completes (or update with ``has_digest=False`` if it
    fails). The row is inserted unconditionally; if a row with the same
    ``(flight_id, fetch_timestamp)`` already exists (which shouldn't happen
    in practice — each refresh allocates a fresh timestamp), the SQL layer
    will surface the conflict.
    """
    meta = _build_pack_meta(
        flight_id, flight, fetch_ts, pack_path, result,
        as_of_time=as_of_time,
        provisional=True,
    )
    save_pack_meta(db, meta)
    logger.info("Provisional pack persisted for %s: %s", flight_id, fetch_ts)
    return meta


def _persist_pack_finalize(
    flight_id: str,
    flight: Flight,
    fetch_ts: datetime,
    pack_path: Path,
    result: "BriefingResult",
    db: Session,
    *,
    user_id: str | None = None,
    as_of_time: datetime | None = None,
) -> BriefingPackMeta:
    """Finalize the pack row after phase 7 — update if a provisional row
    exists, otherwise insert. Logs usage and charges credits.
    """
    meta = _build_pack_meta(
        flight_id, flight, fetch_ts, pack_path, result,
        as_of_time=as_of_time,
        provisional=False,
    )
    if not update_pack_meta(db, meta):
        # Sync /refresh, scheduler, or a provisional persist that failed
        # silently — log so we can correlate with any earlier "Provisional
        # pack persist failed" warning.
        logger.info(
            "No provisional row for %s @ %s — inserting directly",
            flight_id, fetch_ts,
        )
        save_pack_meta(db, meta)

    # Past-flights record (#1031): route and forecast tags follow each new
    # pack until the departure. Never fails the finalize.
    from weatherbrief.storage.flight_facts import safe_update_flight_facts

    safe_update_flight_facts(db, flight_id)

    # Log usage and charge credits
    from weatherbrief.api.usage import log_api_usage, log_briefing_usage

    log_api_usage(
        db,
        service="open_meteo",
        pipeline="briefing",
        api_calls=result.usage.open_meteo_calls,
        weighted_calls=result.usage.open_meteo_weighted_calls,
        user_id=user_id,
        flight_id=flight_id,
    )
    log_api_usage(
        db,
        service="open_meteo",
        pipeline="alternates",
        api_calls=result.usage.alternates_open_meteo_calls,
        weighted_calls=result.usage.alternates_open_meteo_weighted_calls,
        user_id=user_id,
        flight_id=flight_id,
    )
    if user_id is not None:
        pack_size = _measure_pack_size(pack_path)
        usage_row_id = log_briefing_usage(
            db, user_id, flight_id, result.usage, result_size_bytes=pack_size,
        )
        _charge_briefing_cost(db, user_id, result.usage, pack_size, usage_row_id)

    # Timing-scenario scan (Flexibility): queued AFTER the briefing is fully
    # persisted so it never delays or fails a refresh. All three refresh paths
    # (streaming, sync, scheduler) converge here — one wire. The runner itself
    # skips (with a terminal "skipped" status) when flexibility is "none".
    # Known-benign race: the caller commits `db` just after we return, while
    # the job (own session) needs the pack row only at its END — seconds of
    # grading vs microseconds to commit. If the row were ever missed, the
    # job's pack_row-is-None guard skips the alt-field update and the web
    # poll's loadAltAdvisories path still surfaces the artifact.
    try:
        from weatherbrief.tasks.time_scan_runner import schedule_time_scan

        schedule_time_scan(flight_id, Path(pack_path), fetch_ts)
    except Exception:
        logger.warning("time-scan: post-refresh scheduling failed", exc_info=True)

    # NOTE: briefing-refresh notifications are emitted by the callers via
    # ``_notify_refresh_complete`` *after* they commit — never here. Sending
    # (SMTP + per-device APNs) inside this pre-commit function would notify the
    # user about a pack that could still roll back and would hold the DB
    # transaction open across slow network I/O. The single-sink guarantee is
    # preserved by routing all three refresh paths through that one helper.
    logger.info("Briefing refreshed for %s: %s", flight_id, fetch_ts)
    return meta


def _finalize_refresh(
    flight_id: str,
    flight: Flight,
    fetch_ts: datetime,
    pack_path: Path,
    result: "BriefingResult",
    db: Session,
    user_id: str | None = None,
    as_of_time: datetime | None = None,
) -> BriefingPackMeta:
    """Backwards-compatible single-shot persist (no provisional row).

    Used by the synchronous ``/refresh`` endpoint and the auto-refresh
    scheduler — paths that don't speak SSE and so can't render a partial
    briefing. There's no benefit to a provisional row in those paths.
    """
    return _persist_pack_finalize(
        flight_id, flight, fetch_ts, pack_path, result, db,
        user_id=user_id,
        as_of_time=as_of_time,
    )


def _gated_progress(flight_id: str):
    """Progress callback shared by every full-refresh path.

    Advances the registry (stage labels for pollers, durable heartbeat) and, at
    the gate stages, stops the pipeline with ``FlightGoneError`` if the flight
    was moved or deleted meanwhile — see ``tasks/refresh_flight_gone.py`` for
    why that can never abandon a refresh that would have succeeded.
    """
    def callback(stage: str, detail: str | None = None) -> None:
        refresh_registry.update_progress(flight_id, stage, detail)
        check_flight_at_stage(flight_id, stage)

    return callback


#: Refresh sources a *client* may declare via ``?source=`` on the refresh
#: endpoints. ``scheduler`` is set internally (never accepted from a client, so
#: a caller can't spoof the auto-refresh trigger); anything unrecognised falls
#: back to ``user`` (a plain in-app manual refresh). The distinction only
#: affects *presence* eligibility: a ``user`` refresh whose UI stream is still
#: connected at completion counts as "the user watched it finish" and suppresses
#: the notification; ``siri``/``mcp`` are non-UI, so they always notify.
_CLIENT_REFRESH_SOURCES = frozenset({"user", "siri", "mcp"})


def _normalize_source(source: str | None) -> str:
    """Clamp a client-declared refresh source to the allowed set (default user)."""
    return source if source in _CLIENT_REFRESH_SOURCES else "user"


def _post_refresh_live_update(
    flight_id: str, db_path: str, *, as_of_time, progress_callback=None,
) -> None:
    """After a full refresh commits, build the new pack's live layer when the
    flight is inside its live window (#898), before the refresh reports
    complete. Shared by every full-refresh path (streaming, queued,
    scheduler). Never raises, never pushes: a failure leaves the tick to
    catch up."""
    from weatherbrief.tasks.live_tick import live_enabled, run_post_refresh_update

    if as_of_time is not None or not live_enabled():
        return
    run_post_refresh_update(
        flight_id, db_path, as_of=as_of_time, progress_callback=progress_callback,
    )


def _notify_refresh_complete(
    db: Session,
    flight: Flight,
    meta: BriefingPackMeta,
    pack_path,
    *,
    user_id: str | None = None,
) -> None:
    """Emit briefing-refresh notifications (email + APNs push) + badge, AFTER commit.

    The single sink for all three refresh paths (scheduler, sync, streaming). Must
    be called by the caller once the pack transaction has committed — so we never
    notify about a pack that could still roll back, and never hold the pack
    transaction open across SMTP/APNs I/O. Records its own badge write on ``db``
    and commits it; fully best-effort (a notification must never break a refresh).

    Presence — "was the user actively watching this refresh finish?" — is read
    uniformly here from the watch-contact registry: any surface (web or iOS)
    holding the SSE stream or polling ``/packs/refresh/status`` within
    ``WATCH_PRESENCE_TTL`` counts. When present, the single WHEN decision in
    ``notify_briefing_refresh`` suppresses the notification on every channel —
    the user already saw it. The entry is still registered here (``unregister``
    runs in the caller's ``finally``, after this returns).
    """
    notify_user_id = user_id or flight.user_id
    if not notify_user_id:
        return
    try:
        from weatherbrief.api import trip_refresh
        from weatherbrief.notify.dispatch import (
            effective_notify_override,
            notify_briefing_refresh,
        )

        present = refresh_registry.is_watched(flight.id)

        # Trip coalescing + override precedence, both from this one seam.
        # A leg inside a live trip refresh must not fire its own push: the WHEN
        # decision still runs (and still advances the badge, which counts
        # unopened *flights*), but delivery is deferred to the trip driver,
        # which sends one notification when the chain lands.
        active = trip_refresh.active_run_for_flight(db, flight.id)
        active_run_id = active[0].refresh_id if active is not None else None
        # Precedence: an explicit per-flight override wins, else the trip's,
        # else the account scope.
        override = effective_notify_override(db, flight)

        outcome = notify_briefing_refresh(
            db, flight, meta, Path(pack_path),
            user_id=notify_user_id,
            present=present,
            override=override,
            deliver=active is None,
        )
        if active is not None:
            trip_row, _state = active
            trip_refresh.record_leg_notice(
                db, trip_row, flight.id,
                # The run observed above, so a run that closes and reopens
                # between that read and this write cannot inherit the notice.
                run_id=active_run_id,
                label=" → ".join(flight.waypoints) or flight.route_name,
                qualified=outcome.qualified,
                assessment=outcome.assessment,
                outlook=outcome.outlook,
                worsened_message=outcome.worsened_message,
                badge=outcome.badge,
            )
        db.commit()
    except Exception:
        logger.warning(
            "post-commit notify failed for %s", getattr(flight, "id", "?"), exc_info=True,
        )
        db.rollback()


class RefreshAccepted(BaseModel):
    """Response for accepted (queued) or gated refresh requests."""

    status: Literal["queued", "already_fresh", "realtime", "pending_coverage"]
    flight_id: str
    message: str
    # Tiered refresh gate detail — present when the request was gated to a
    # real-time-only refresh or skipped entirely.  Only ever "realtime" or
    # "none" here (the "full" decision proceeds to the pipeline instead).
    mode: Literal["realtime", "none"] | None = None
    reason: str | None = None
    eta_useful: str | None = None  # ISO wallclock of next useful model update
    # Queued behind the same user's running refresh; starts when it ends (#1103).
    waiting_for_own: bool = False
    observations: RouteObservations | None = None  # updated obs (realtime mode)
    sigmets: RouteSigmets | None = None  # updated SIGMETs (realtime mode)
    delta: RefreshDelta | None = None  # worsening summary (realtime mode)
    # Re-sampled observed conditions (#574).  ``run_realtime_refresh`` computes
    # this on every gated D-0 press and writes it to the live layer; carrying
    # it here is what lets a client update the radar / lightning / cloud-top
    # picture from the refresh response instead of re-fetching the snapshot —
    # which, on iOS, a cached pack would have served stale anyway.
    observed: ObservedConditions | None = None
    # The flight's live layer after this refresh (#637): its timestamp and the
    # significant changes since the briefing (both directions).
    live_updated_at: datetime | None = None
    changes: LiveChanges | None = None


def _profile_cloud_source(db, flight, user_id: str) -> str | None:
    """The flight profile's cloud grading source, or None for the default.

    ``run_realtime_refresh`` recomputes the observation comparison, whose model
    flight category must be graded on the same cloud source as the advisories —
    otherwise a briefing can show a VFR headline beside a "model says IFR,
    conflicting" comparison for the same airport and hour. Every caller needs
    this, so it lives here once: the lookup was originally inlined at the manual
    refresh endpoint only, and the two call sites in the
    tiered refresh gate silently kept grading on the default (PR #559 review).

    Never raises — a profile lookup failure degrades to the declared default
    rather than failing the refresh.
    """
    try:
        from weatherbrief.api.profiles import load_profile_settings

        return load_profile_settings(db, flight.profile_id, user_id).get("cloud_source")
    except Exception:
        logger.warning("Profile lookup failed; using the default cloud source",
                       exc_info=True)
        return None


@router.post(
    "/refresh",
    response_model=RefreshAccepted,
    status_code=202,
    responses={
        200: {"model": RefreshAccepted, "description": "Data already fresh"},
    },
)
def refresh_briefing(
    flight_id: str,
    request: Request,
    force: bool = False,
    as_of_date: str | None = None,
    source: str = "user",
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Trigger a new briefing fetch for a flight.

    Queues the pipeline and returns immediately with 202. Poll
    ``GET .../refresh/status`` or call ``get_briefing`` to check
    progress.

    ``?source=`` declares who triggered the refresh (``user`` in-app manual,
    ``siri``, or ``mcp``) so briefing-refresh email skips the user's own manual
    refresh but still fires for Siri/MCP. Unknown values clamp to ``user``.

    Checks model freshness first and skips the pipeline if data
    hasn't changed (returns 200).  Pass ``?force=true`` (admin/dev
    only) to bypass.
    Pass ``?as_of_date=YYYY-MM-DD`` to pin model-run selection to that date
    (a backtest of the forecast as it stood then); it works for any of the
    caller's own flights, not just historical ones. In-progress flights are
    already auto-pinned to their departure, and only well-past (historical)
    flights are admin-gated.
    Returns 409 if a refresh is already in progress for this flight.
    """
    flight = _load_owned_flight(db, flight_id, user_id)

    is_historical, _ = _classify_refresh_time(flight)

    # Parse and validate as_of_date for historical refreshes
    as_of_time = None
    if as_of_date:
        try:
            as_of_time = datetime.fromisoformat(as_of_date + "T23:59:00+00:00")
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid as_of_date format (expected YYYY-MM-DD)")
        if as_of_time.date() > flight.departure_time.date():
            raise HTTPException(status_code=400, detail="as_of_date must be on or before the departure date")

    if force and not _can_force_refresh(request, db):
        raise HTTPException(status_code=403, detail="Force refresh requires admin access")

    # Historical flights require admin access
    if is_historical and not _can_force_refresh(request, db):
        raise HTTPException(status_code=403, detail="Historical flight refresh requires admin access")

    db_path = request.app.state.db_path
    if not db_path:
        raise HTTPException(status_code=503, detail="AIRPORTS_DB not configured")

    # Beyond the booking horizon: no model reaches the date yet, so running the
    # pipeline would only produce an empty pack. Return a benign pending-coverage
    # no-op; the flight briefs automatically once it crosses into range. A pinned
    # as_of_date is honored (backtest of coverage as it would stand then).
    coverage_date = pending_coverage_date(flight, as_of=as_of_time)
    if coverage_date is not None:
        logger.info("Refresh gate for %s: pending_coverage (available %s)", flight_id, coverage_date)
        return Response(
            content=RefreshAccepted(
                status="pending_coverage",
                flight_id=flight_id,
                message=(
                    f"No weather model reaches {flight.departure_time.strftime('%d/%m/%Y')} "
                    f"yet — coverage begins {coverage_date.strftime('%d/%m/%Y')}."
                ),
                mode="none",
                reason="pending_coverage",
                eta_useful=coverage_date.isoformat(),
            ).model_dump_json(),
            status_code=200,
            media_type="application/json",
        )

    # Tiered refresh gate: full -> pipeline, realtime -> cheap
    # METAR/TAF refresh, none -> 200 no-op (skip for historical flights).
    if not force and not is_historical:
        packs = list_packs(db, flight_id)
        if packs:
            latest = packs[0]
            status = gated_data_status(latest, flight)
            decision = status.refresh_decision
            if decision.mode != "full":
                logger.info(
                    "Refresh gate for %s: mode=%s (%s)",
                    flight_id, decision.mode, decision.reason,
                )
                observations = None
                sigmets = None
                delta = None
                observed = None
                live_updated_at = None
                changes = None
                resp_status = "already_fresh"
                resp_mode = decision.mode
                if decision.mode == "realtime":
                    try:
                        result = run_realtime_refresh(
                            Path(latest.artifact_path), db_path,
                            cloud_source=_profile_cloud_source(db, flight, user_id),
                            flight_id=flight_id,
                            pack_timestamp=ensure_utc(latest.fetch_timestamp).isoformat(),
                        )
                        observations = result.observations
                        sigmets = result.sigmets
                        delta = result.delta
                        observed = result.observed
                        live_updated_at = result.live_updated_at
                        changes = result.changes
                        resp_status = "realtime"
                    except Exception:
                        # Degrade to a no-op so status and mode agree.
                        logger.warning(
                            "Real-time refresh failed for %s — returning no-op",
                            flight_id, exc_info=True,
                        )
                        resp_mode = "none"
                return Response(
                    content=RefreshAccepted(
                        status=resp_status,
                        flight_id=flight_id,
                        message=decision.reason,
                        mode=resp_mode,
                        reason=decision.reason,
                        eta_useful=decision.eta_useful,
                        observations=observations,
                        sigmets=sigmets,
                        delta=delta,
                        observed=observed,
                        live_updated_at=live_updated_at,
                        changes=changes,
                    ).model_dump_json(),
                    status_code=200,
                    media_type="application/json",
                )

    # A leg promised to a live trip refresh belongs to that driver: refreshing
    # it here too would put two legs of the same trip in flight at once, which
    # the serial design exists to prevent. The registry cannot see it — nothing
    # claims a pending leg until the driver's turn — so it is checked
    # explicitly. 409, the same status a duplicate refresh already returns.
    from weatherbrief.api import trip_refresh as _trip_refresh

    if _trip_refresh.leg_is_claimed(db, flight_id):
        raise HTTPException(
            status_code=409,
            detail=(
                "This flight is part of a trip refresh that is already running. "
                "Wait for the trip to finish."
            ),
        )

    # Daily refresh-run quota (per user and per flight), before the run is
    # admitted: the registry's durable row is what the quota counts.
    from weatherbrief.api.limits import check_refresh_quota

    check_refresh_quota(db, user_id, flight_id)

    # Duplicate / queue-depth check
    try:
        entry = refresh_registry.try_register(
            flight_id, triggered_by="user", user_id=user_id,
            source=_normalize_source(source),
            as_of_date=as_of_time.date() if as_of_time else None,
            wait_behind_own=True,
        )
    except QueueFullError:
        raise HTTPException(status_code=503, detail="Server busy, too many queued refreshes")
    except UserQueueLimitError as exc:
        raise _user_refresh_limit(exc, user_id, flight_id, source)
    if entry is None:
        raise HTTPException(status_code=409, detail="Refresh already in progress")

    # Prepare pipeline inputs while we still have the request-scoped DB
    is_privileged = _can_force_refresh(request, db)
    try:
        route, fetch_ts, pack_path, options, resolved_as_of = _prepare_refresh(
            flight, db_path, user_id, flight_id, db=db,
            is_privileged=is_privileged,
            as_of_time=as_of_time,
        )
    except Exception as exc:
        refresh_registry.mark_outcome(flight_id, "failed", f"refresh setup failed: {exc}")
        refresh_registry.unregister(flight_id)
        raise

    # Fire pipeline in background — uses its own DB session (same as /refresh/stream)
    def run_pipeline() -> None:
        # User refresh is the highest-priority decode workload. Set it *inside*
        # run_pipeline: this runs in _refresh_executor and run_in_executor does
        # not copy the caller's context, so the value must be established past
        # that boundary for enrich_forecasts to see it.
        from weatherbrief.fetch.grib import DecodePriority, set_decode_priority
        set_decode_priority(DecodePriority.INTERACTIVE)
        refresh_registry.set_refreshing(flight_id)
        try:
            from weatherbrief.pipeline import execute_briefing

            result = execute_briefing(
                route=route,
                departure_time=flight.departure_time,
                options=options,
                # No SSE stream here, but a client polling /refresh/status still
                # wants stage labels instead of a dead progress bar — and the
                # durable job row needs its heartbeat and last-stage to advance
                # so an interrupted run records where it died (#499). It also
                # stops the run early if the flight is moved/deleted meanwhile.
                progress_callback=_gated_progress(flight_id),
            )
            queue_wait, total_elapsed = refresh_registry.get_timing(flight_id)
            result.usage.elapsed_seconds = total_elapsed
            result.usage.queue_wait_seconds = queue_wait
            result.usage.triggered_by = _normalize_source(source)

            thread_db = SessionLocal()
            try:
                meta = _finalize_refresh(
                    flight_id, flight, fetch_ts, pack_path, result, thread_db,
                    user_id=user_id,
                    as_of_time=resolved_as_of,
                )
                thread_db.commit()
                _post_refresh_live_update(
                    flight_id, db_path, as_of_time=resolved_as_of,
                    progress_callback=lambda stage, detail=None: (
                        refresh_registry.update_progress(flight_id, stage, detail)
                    ),
                )
                # Notify AFTER commit (single sink). This non-streaming path has
                # no UI stream, so presence comes only from a concurrent
                # per-flight status poll (rare) — otherwise it notifies.
                _notify_refresh_complete(
                    thread_db, flight, meta, pack_path, user_id=user_id,
                )
            finally:
                thread_db.close()
            refresh_registry.mark_outcome(flight_id, "succeeded")
            logger.info("Background refresh complete for %s", flight_id)
        except Exception as exc:
            close_failed_refresh(
                refresh_registry, flight_id, pack_path, exc,
                label="Background refresh", log=logger,
            )
        finally:
            refresh_registry.unregister(flight_id)

    started = refresh_registry.start_or_hold(
        flight_id, lambda: _refresh_executor.submit(run_pipeline),
    )

    return RefreshAccepted(
        status="queued",
        flight_id=flight_id,
        message=(
            "Briefing refresh queued. Poll get_briefing or refresh/status for progress."
            if started else
            f"{WAITING_FOR_OWN_LABEL}: this briefing refresh is queued and starts "
            "when it ends. Poll get_briefing or refresh/status for progress."
        ),
        waiting_for_own=not started,
    )


_refresh_executor = ThreadPoolExecutor(max_workers=2)

#: Shown while a user's refresh waits behind their own running one (#1103).
WAITING_FOR_OWN_LABEL = _STAGE_LABELS["waiting_for_own"]


def _user_refresh_limit(
    exc: UserQueueLimitError, user_id: str, flight_id: str, source: str | None,
) -> HTTPException:
    """The 429 for a user over their refresh cap, logged as a ``LIMIT_HIT``.

    Shared by the queued and streaming endpoints so both are counted (#1103:
    the stream path used to refuse without logging, hiding app-side hits).
    """
    from weatherbrief.api.limits import log_limit_hit

    log_limit_hit(
        "refresh_in_progress", user_id, f"{exc.current_count} of {exc.limit}",
        flight=flight_id, source=source,
    )
    return HTTPException(
        status_code=429,
        detail=(
            f"You already have {exc.current_count} refresh(es) in progress or waiting "
            f"(limit {exc.limit}). Wait for one to finish."
        ),
    )


async def _event_loop() -> asyncio.AbstractEventLoop:
    """The server's event loop, for a handler that itself runs in a thread."""
    return asyncio.get_running_loop()


@router.post("/refresh/stream")
def refresh_briefing_stream(
    flight_id: str,
    request: Request,
    force: bool = False,
    as_of_date: str | None = None,
    source: str = "user",
    user_id: str = Depends(current_user_id),
    loop: asyncio.AbstractEventLoop = Depends(_event_loop),
):
    """Stream briefing refresh progress via Server-Sent Events.

    Checks model freshness first and returns immediately if data
    hasn't changed.  Pass ``?force=true`` (admin/dev only) to bypass.
    Pass ``?as_of_date=YYYY-MM-DD`` to pin model-run selection to that date
    (a backtest of the forecast as it stood then); it works for any of the
    caller's own flights, not just historical ones. In-progress flights are
    already auto-pinned to their departure, and only well-past (historical)
    flights are admin-gated.
    ``?source=`` declares who triggered the refresh (``user`` in-app manual,
    ``siri``); it only affects whether the completion emails (a user's own
    in-app manual refresh doesn't email — they're already looking).
    Returns an SSE error event if a refresh is already in progress.
    """
    # Manage our own DB session: a ``Depends(get_db, scope="function")``
    # session is closed before the long-lived StreamingResponse body runs.
    db = SessionLocal()
    registered = False
    try:
        flight = _load_owned_flight(db, flight_id, user_id)

        is_historical, _ = _classify_refresh_time(flight)

        # Parse and validate as_of_date for historical refreshes
        as_of_time = None
        if as_of_date:
            try:
                as_of_time = datetime.fromisoformat(as_of_date + "T23:59:00+00:00")
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid as_of_date format (expected YYYY-MM-DD)")
            if as_of_time.date() > flight.departure_time.date():
                raise HTTPException(status_code=400, detail="as_of_date must be on or before the departure date")

        if force and not _can_force_refresh(request, db):
            raise HTTPException(status_code=403, detail="Force refresh requires admin access")

        # Historical flights require admin access
        if is_historical and not _can_force_refresh(request, db):
            raise HTTPException(status_code=403, detail="Historical flight refresh requires admin access")

        db_path = request.app.state.db_path
        if not db_path:
            raise HTTPException(status_code=503, detail="AIRPORTS_DB not configured")

        # Beyond the booking horizon: no model reaches the date yet. Emit a
        # complete event with no pack and a pending-coverage decision so the
        # client can render its pending state without treating it as an error.
        # A pinned as_of_date is honored (backtest of coverage as it would stand).
        coverage_date = pending_coverage_date(flight, as_of=as_of_time)
        if coverage_date is not None:
            logger.info(
                "Refresh gate for %s (stream): pending_coverage (available %s)",
                flight_id, coverage_date,
            )
            available_iso = coverage_date.isoformat()
            # `reason` is a human sentence (clients that surface a no-op banner
            # show it verbatim); `available_date` is the machine-readable field.
            pending_reason = (
                f"No weather model reaches {flight.departure_time.strftime('%d/%m/%Y')} "
                f"yet — coverage begins {coverage_date.strftime('%d/%m/%Y')}."
            )

            async def pending_generator() -> AsyncGenerator[str, None]:
                event = {
                    "type": "complete",
                    "pack": None,
                    "refresh_decision": {
                        "mode": "none",
                        "reason": pending_reason,
                        "available_date": available_iso,
                    },
                }
                yield f"event: complete\ndata: {json_mod.dumps(event, default=str)}\n\n"

            return StreamingResponse(
                pending_generator(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        # Tiered refresh gate: full -> pipeline, realtime -> cheap
        # METAR/TAF refresh, none -> complete no-op (skip for historical).
        if not force and not is_historical:
            packs = list_packs(db, flight_id)
            if packs:
                latest = packs[0]
                status = gated_data_status(latest, flight)
                decision = status.refresh_decision
                if decision.mode != "full":
                    logger.info(
                        "Refresh gate for %s (stream): mode=%s (%s)",
                        flight_id, decision.mode, decision.reason,
                    )
                    obs_payload = None
                    sigmets_payload = None
                    delta_payload = None
                    observed_payload = None
                    live_updated_at_payload = None
                    changes_payload = None
                    effective_mode = decision.mode
                    if decision.mode == "realtime":
                        try:
                            result = run_realtime_refresh(
                                Path(latest.artifact_path), db_path,
                                cloud_source=_profile_cloud_source(db, flight, user_id),
                                flight_id=flight_id,
                                pack_timestamp=ensure_utc(latest.fetch_timestamp).isoformat(),
                            )
                            obs_payload = result.observations.model_dump(mode="json")
                            if result.sigmets is not None:
                                sigmets_payload = result.sigmets.model_dump(mode="json")
                            if result.delta is not None:
                                delta_payload = result.delta.model_dump(mode="json")
                            if result.observed is not None:
                                observed_payload = result.observed.model_dump(mode="json")
                            if result.live_updated_at is not None:
                                live_updated_at_payload = result.live_updated_at.isoformat()
                            if result.changes is not None:
                                changes_payload = result.changes.model_dump(mode="json")
                        except Exception:
                            # Degrade to a no-op so consumers don't treat the
                            # null observations as a successful realtime refresh.
                            logger.warning(
                                "Real-time refresh failed for %s (stream) — completing no-op",
                                flight_id, exc_info=True,
                            )
                            effective_mode = "none"
                    # Carry the (effective) decision on the pack's data_status
                    # too, so the client's freshness bar reflects the gate
                    # outcome without a follow-up /freshness call.
                    status.refresh_decision = decision.model_copy(
                        update={"mode": effective_mode},
                    )
                    pack_resp = _meta_to_response(
                        latest, data_status=status, flexibility=flight.flexibility,
                        departure_time=flight.departure_time,
                    ).model_dump(mode="json")
                    decision_payload = decision.model_dump(mode="json")
                    decision_payload["mode"] = effective_mode

                    async def gate_generator() -> AsyncGenerator[str, None]:
                        event = {
                            "type": "complete",
                            "pack": pack_resp,
                            "refresh_decision": decision_payload,
                            "observations": obs_payload,
                            "sigmets": sigmets_payload,
                            "delta": delta_payload,
                            "observed": observed_payload,
                            "live_updated_at": live_updated_at_payload,
                            "changes": changes_payload,
                        }
                        yield f"event: complete\ndata: {json_mod.dumps(event, default=str)}\n\n"

                    return StreamingResponse(
                        gate_generator(),
                        media_type="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
                    )

        # Same trip-driver guard as the queued path, delivered as an SSE error
        # so a client that already opened the stream handles it gracefully.
        from weatherbrief.api import trip_refresh as _trip_refresh

        if _trip_refresh.leg_is_claimed(db, flight_id):
            async def trip_busy_generator() -> AsyncGenerator[str, None]:
                event = {
                    "type": "error",
                    "message": (
                        "This flight is part of a trip refresh that is already "
                        "running. Wait for the trip to finish."
                    ),
                }
                yield f"event: error\ndata: {json_mod.dumps(event, default=str)}\n\n"

            return StreamingResponse(
                trip_busy_generator(),
                media_type="text/event-stream",
                status_code=409,
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        # Daily refresh-run quota, as on the queued path.
        from weatherbrief.api.limits import check_refresh_quota

        check_refresh_quota(db, user_id, flight_id)

        # Duplicate / queue-depth check — return SSE error so clients
        # that already opened the stream can handle it gracefully.
        try:
            entry = refresh_registry.try_register(
                flight_id, triggered_by="user", user_id=user_id,
                source=_normalize_source(source),
                as_of_date=as_of_time.date() if as_of_time else None,
                wait_behind_own=True,
            )
        except QueueFullError:
            async def busy_generator() -> AsyncGenerator[str, None]:
                event = {"type": "error", "message": "Server busy, too many queued refreshes"}
                yield f"event: error\ndata: {json_mod.dumps(event, default=str)}\n\n"

            return StreamingResponse(
                busy_generator(),
                media_type="text/event-stream",
                status_code=503,
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        except UserQueueLimitError as exc:
            raise _user_refresh_limit(exc, user_id, flight_id, source)
        if entry is None:
            async def duplicate_generator() -> AsyncGenerator[str, None]:
                event = {"type": "error", "message": "Refresh already in progress"}
                yield f"event: error\ndata: {json_mod.dumps(event, default=str)}\n\n"

            return StreamingResponse(
                duplicate_generator(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        registered = True

        route, fetch_ts, pack_path, options, resolved_as_of = _prepare_refresh(
            flight, db_path, user_id, flight_id, db=db,
            is_privileged=_can_force_refresh(request, db),
            as_of_time=as_of_time,
        )
    except Exception as exc:
        if registered:
            refresh_registry.mark_outcome(
                flight_id, "failed", f"refresh setup failed: {exc}",
            )
            refresh_registry.unregister(flight_id)
        raise
    finally:
        db.close()

    queue: asyncio.Queue = asyncio.Queue()

    gated_progress = _gated_progress(flight_id)

    def progress_callback(stage: str, detail: str | None = None) -> None:
        gated_progress(stage, detail)
        # briefing_ready emits a dedicated SSE event with the provisional pack
        # metadata (handled by briefing_ready_callback below). Skip the generic
        # progress event so clients don't see two notifications for the same
        # milestone.
        if stage == "briefing_ready":
            return
        label = _STAGE_LABELS.get(stage, stage)
        progress = _STAGE_PROGRESS.get(stage, 0.0)
        event = {
            "type": "progress",
            "stage": stage,
            "detail": detail,
            "label": label,
            "progress": progress,
        }
        asyncio.run_coroutine_threadsafe(queue.put(event), loop)

    def briefing_ready_callback(result: "BriefingResult") -> None:
        """Persist the provisional pack row and emit the briefing_ready SSE event.

        Runs in the pipeline worker thread, between phase 6 and phase 7.
        Failures here are logged but never bubble back into the pipeline —
        the digest still runs and ``_persist_pack_finalize`` will insert
        the row at the end if the provisional persist failed.
        """
        thread_db = SessionLocal()
        try:
            try:
                meta = _persist_pack_provisional(
                    flight_id, flight, fetch_ts, pack_path, result, thread_db,
                    # Use the resolved as_of (incl. the in-progress GRIB pin), same as
                    # _persist_pack_finalize below — otherwise the provisional pack
                    # persists a stale/negative days_out for a cross-midnight
                    # in-progress flight until the final persist overwrites it.
                    as_of_time=resolved_as_of,
                )
                thread_db.commit()
            except Exception:
                # Explicit rollback before close so a failed flush/commit
                # leaves no half-written state lingering in the session.
                thread_db.rollback()
                logger.warning(
                    "Provisional pack persist failed for %s — digest will still run",
                    flight_id, exc_info=True,
                )
                return
        finally:
            thread_db.close()
        event = {
            "type": "briefing_ready",
            "pack": _meta_to_response(
                meta, departure_time=flight.departure_time,
            ).model_dump(mode="json"),
        }
        asyncio.run_coroutine_threadsafe(queue.put(event), loop)

    def run_pipeline() -> None:
        # User refresh (streaming): INTERACTIVE. Set past the _refresh_executor
        # boundary — see the non-streaming run_pipeline for why the priority
        # must be established here rather than inherited.
        from weatherbrief.fetch.grib import DecodePriority, set_decode_priority
        set_decode_priority(DecodePriority.INTERACTIVE)
        refresh_registry.set_refreshing(flight_id)
        try:
            from weatherbrief.pipeline import execute_briefing

            result = execute_briefing(
                route=route,
                departure_time=flight.departure_time,
                options=options,
                progress_callback=progress_callback,
                briefing_ready_callback=briefing_ready_callback,
            )
            # Capture timing before unregister
            queue_wait, total_elapsed = refresh_registry.get_timing(flight_id)
            result.usage.elapsed_seconds = total_elapsed
            result.usage.queue_wait_seconds = queue_wait
            result.usage.triggered_by = _normalize_source(source)

            # Use a dedicated DB session — the request-scoped one isn't thread-safe
            thread_db = SessionLocal()
            try:
                meta = _persist_pack_finalize(
                    flight_id, flight, fetch_ts, pack_path, result, thread_db,
                    user_id=user_id,
                    as_of_time=resolved_as_of,
                )
                thread_db.commit()
                _post_refresh_live_update(
                    flight_id, db_path, as_of_time=resolved_as_of,
                    progress_callback=progress_callback,
                )
                # Notify AFTER commit (single sink). Presence (was the user
                # watching this stream/poll finish?) is read from the watch
                # registry inside — the entry is still registered until the
                # finally below.
                _notify_refresh_complete(
                    thread_db, flight, meta, pack_path,
                    user_id=user_id,
                )
            finally:
                thread_db.close()
            complete_event = {
                "type": "complete",
                "pack": _meta_to_response(
                    meta, flexibility=flight.flexibility,
                    departure_time=flight.departure_time,
                ).model_dump(mode="json"),
                "elapsed_seconds": total_elapsed,
            }
            refresh_registry.mark_outcome(flight_id, "succeeded")
            asyncio.run_coroutine_threadsafe(queue.put(complete_event), loop)
        except Exception as exc:
            if close_failed_refresh(
                refresh_registry, flight_id, pack_path, exc,
                label="Streaming refresh", log=logger,
            ):
                message = "This flight was moved or deleted, so its refresh was stopped."
            else:
                message = str(exc)
            error_event = {"type": "error", "message": message}
            asyncio.run_coroutine_threadsafe(queue.put(error_event), loop)
        finally:
            refresh_registry.unregister(flight_id)

    started = refresh_registry.start_or_hold(
        flight_id, lambda: _refresh_executor.submit(run_pipeline),
    )
    if not started:
        # Held behind this user's running refresh (#1103). Every client shows a
        # progress event's label, so this needs no client change.
        queue.put_nowait({
            "type": "progress",
            "stage": "waiting_for_own",
            "detail": None,
            "label": WAITING_FOR_OWN_LABEL,
            "progress": 0.0,
        })

    # Long pipeline phases (fetch, LLM digest) can run 30-60s without emitting a
    # progress event. A POST stream that sits idle that long gets reaped by Safari
    # and reverse proxies, surfacing as "Load failed" on the client. Send a
    # comment-line keepalive on idle so bytes keep flowing.
    HEARTBEAT_INTERVAL = 15.0

    async def event_generator() -> AsyncGenerator[str, None]:
        while True:
            # Each iteration = the client is still consuming the stream. Record
            # a watch-contact so the completion notify knows the user is present
            # (see _notify_refresh_complete). Bounded by HEARTBEAT_INTERVAL, so
            # the last touch is at most ~15s old — well inside WATCH_PRESENCE_TTL.
            refresh_registry.touch_watch(flight_id)
            try:
                event = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_INTERVAL)
            except asyncio.TimeoutError:
                yield ": ping\n\n"
                continue
            event_type = event.get("type", "progress")
            data = json_mod.dumps(event, default=str)
            yield f"event: {event_type}\ndata: {data}\n\n"
            if event_type in ("complete", "error"):
                break

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


def _interrupted_refresh_status(
    db: Session, flight_id: str, user_id: str,
) -> dict | None:
    """Client-visible fallback when there's no in-memory entry (issue #499).

    After a container restart the in-memory registry is empty, so a poll would
    otherwise report ``{"active": false}`` — indistinguishable from "you never
    asked". The durable job row still knows a refresh was in flight, so report
    ``interrupted`` (a resume is coming) or ``abandoned`` (we gave up) instead.

    Bounded by the same ``STALE_ENTRY_SECONDS`` the warm loop uses, so a leaked
    row can never pin a flight as permanently active. Returns None when there's
    nothing meaningful to say.
    """
    try:
        from weatherbrief.storage.refresh_jobs import (
            TERMINAL_STATUSES,
            latest_job_for_flight,
        )
        from weatherbrief.tasks.refresh_resume import resume_max_attempts

        job = latest_job_for_flight(db, flight_id)
        if job is None or job.user_id != user_id:
            return None

        now = datetime.now(timezone.utc)
        marker = job.finished_at or job.heartbeat_at or job.started_at or job.created_at
        if marker.tzinfo is None:
            marker = marker.replace(tzinfo=timezone.utc)
        if (now - marker).total_seconds() > _RefreshRegistry.STALE_ENTRY_SECONDS:
            return None

        max_attempts = resume_max_attempts()
        if job.status not in TERMINAL_STATUSES:
            # Non-terminal with no live entry: the process that owned it died.
            return {
                "active": True,
                "status": "interrupted",
                "stage": job.stage,
                "label": _STAGE_LABELS.get(job.stage, job.stage) if job.stage else None,
                "detail": None,
                "progress": _STAGE_PROGRESS.get(job.stage, 0.0) if job.stage else 0.0,
                "triggered_by": job.triggered_by,
                "queued_at": job.created_at.isoformat(),
                "attempt": job.attempt,
                "max_attempts": max_attempts,
                "will_retry": job.attempt < max_attempts,
            }
        if job.status == "abandoned":
            return {
                "active": False,
                "status": "abandoned",
                "attempt": job.attempt,
                "max_attempts": max_attempts,
                "will_retry": False,
                "last_error": job.last_error,
            }
    except Exception:
        logger.debug("refresh-status job fallback failed", exc_info=True)
    return None


@router.get("/refresh/status")
def get_refresh_status(
    flight_id: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the refresh status for a specific flight."""
    # Same visibility as the briefing itself: a private flight's refresh state
    # is not anyone else's business.
    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    entry = refresh_registry.get(flight_id)
    if entry is None:
        return _interrupted_refresh_status(db, flight_id, user_id) or {"active": False}
    # Polling this per-flight endpoint means the user is on THIS briefing
    # watching the refresh — record a watch-contact for notification presence.
    # (The list poll, /refresh/active, deliberately does not.) Owner only: the
    # watch suppresses the owner's completion notification, so a viewer's poll
    # must not count as the owner being present.
    if flight.user_id == user_id:
        refresh_registry.touch_watch(flight_id)
    label = _STAGE_LABELS.get(entry.stage, entry.stage) if entry.stage else None
    # Mirror the fraction the SSE stream emits (_STAGE_PROGRESS) so a client that
    # polls status (e.g. after navigating away and back) can drive the progress
    # bar instead of being stuck at 0%.
    progress = _STAGE_PROGRESS.get(entry.stage, 0.0) if entry.stage else 0.0
    return {
        "active": True,
        "status": entry.status,
        "stage": entry.stage,
        "label": label,
        "detail": entry.detail,
        "progress": progress,
        "triggered_by": entry.triggered_by,
        "queued_at": entry.queued_at,
    }


# --- Global refresh status router (not per-flight) ---

refresh_router = APIRouter(prefix="/refresh", tags=["refresh"])


@refresh_router.get("/active")
def get_active_refreshes(
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Return the caller's active refreshes: their own flights' plus the public
    flights they subscribe to (both appear in their flight list).

    Never other users' entries, and never ``user_id``: a global list would hand
    every signed-in user the flight IDs (route + date) and user IDs of everyone
    currently refreshing.
    """
    entries = refresh_registry.get_all_active()
    others = {e.flight_id for e in entries if e.user_id != user_id}
    visible_subscribed: set[str] = set()
    if others:
        from weatherbrief.db.models import FlightRow, FlightSubscriptionRow

        visible_subscribed = {
            fid for (fid,) in (
                db.query(FlightSubscriptionRow.flight_id)
                .join(FlightRow, FlightRow.id == FlightSubscriptionRow.flight_id)
                .filter(
                    FlightSubscriptionRow.user_id == user_id,
                    FlightSubscriptionRow.flight_id.in_(others),
                    FlightRow.private.is_(False),
                )
                .all()
            )
        }
    return [
        e.model_dump(exclude={"user_id"})
        for e in entries
        if e.user_id == user_id or e.flight_id in visible_subscribed
    ]


@refresh_router.get("/stats")
def get_refresh_stats(
    _user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Return average refresh time (7-day window) for the progress hint."""
    since = datetime.now(timezone.utc) - timedelta(days=7)
    row = (
        db.query(
            sa_func.count().label("total"),
            sa_func.avg(BriefingUsageRow.elapsed_seconds).label("avg_elapsed"),
        )
        .filter(
            BriefingUsageRow.timestamp >= since,
            BriefingUsageRow.elapsed_seconds.isnot(None),
        )
        .one()
    )
    total = row.total or 0
    avg_elapsed = round(float(row.avg_elapsed), 0) if row.avg_elapsed else None
    return {
        "avg_elapsed_seconds": avg_elapsed,
        "sample_size": total,
    }


@router.get("/{timestamp}", response_model=PackMetaResponse)
def get_pack(
    request: Request,
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get a specific pack's metadata. Any authenticated user can view."""
    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    try:
        meta = load_pack_meta(db, flight_id, timestamp)
    except KeyError:
        raise HTTPException(status_code=404, detail="Pack not found")
    audit_pack_access(user_id, flight_id, "get_pack", request)
    return _meta_to_response(
        meta, flexibility=flight.flexibility, departure_time=flight.departure_time,
        gramet_owner_can_fetch=(
            None if meta.has_gramet else _owner_can_fetch_for_viewer(db, flight, user_id)
        ),
    )


@router.get("/{timestamp}/snapshot")
def get_snapshot(
    request: Request,
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the briefing JSON for a pack (route + analyses + observations, no forecasts)."""
    audit_pack_access(user_id, flight_id, "get_snapshot", request)
    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)
    # The pack is immutable; when the flight's live layer (#637) belongs to
    # this pack, serve the newest observations over it, as the in-place patch
    # used to — clients that only read the snapshot keep working.
    from weatherbrief.tasks.artifacts import load_briefing
    from weatherbrief.tasks.live_layer import live_for_pack, overlay_live, sharing_for_viewer

    layer = live_for_pack(pack_dir)
    if layer is not None:
        data = load_briefing(pack_dir)
        if data is not None:
            sharing = sharing_for_viewer(flight.user_id, user_id, flight.position_sharing)
            return JSONResponse(
                content=json_mod.loads(json_mod.dumps(overlay_live(data, layer, sharing), default=str))
            )
    # Prefer briefing.json, fall back to legacy snapshot.json for old packs
    briefing_path = pack_dir / "briefing.json"
    if briefing_path.exists():
        return FileResponse(briefing_path, media_type="application/json")
    snapshot_path = pack_dir / "snapshot.json"
    if snapshot_path.exists():
        return FileResponse(snapshot_path, media_type="application/json")
    raise HTTPException(status_code=404, detail="Snapshot not found")


@router.post("/{timestamp}/observations/refresh")
def refresh_observations(
    flight_id: str,
    timestamp: str,
    request: Request,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Re-fetch METAR/TAF observations + route SIGMETs and update snapshot
    without full pipeline.

    Only available for D-0 briefings where observations are meaningful.
    Re-runs route_weather + observation_comparison and route SIGMETs using
    existing forecast data, then folds the result into the flight's live
    layer (#637) when this is the latest pack. The pack itself is not
    modified. Returns the ``RealtimeRefreshResult``.
    """
    flight = _load_owned_flight(db, flight_id, user_id)  # authz: owner only
    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)

    from weatherbrief.tasks.artifacts import load_briefing

    briefing_data = load_briefing(pack_dir)
    if not briefing_data:
        raise HTTPException(status_code=404, detail="Snapshot not found")

    days_out = briefing_data.get("days_out")
    if days_out is not None and days_out != 0:
        raise HTTPException(status_code=400, detail="METAR/TAF refresh only available for D-0 briefings")

    db_path = getattr(request.app.state, "db_path", "")
    if not db_path:
        raise HTTPException(status_code=503, detail="Airport database not configured")

    # Only the flight's latest pack owns the live layer; refreshing an older
    # pack returns fresh data without overwriting the latest one's layer.
    packs = list_packs(db, flight_id)
    latest = packs[0] if packs else None
    from weatherbrief.storage.flights import _resolve_artifact_path

    is_latest = (
        latest is not None
        and bool(latest.artifact_path)
        and Path(_resolve_artifact_path(latest.artifact_path)).name == Path(pack_dir).name
    )

    try:
        result = run_realtime_refresh(
            pack_dir, db_path,
            cloud_source=_profile_cloud_source(db, flight, user_id),
            persist=is_latest,
            flight_id=flight_id,
            pack_timestamp=ensure_utc(latest.fetch_timestamp).isoformat() if is_latest else None,
        )
        return result.model_dump(mode="json")
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Observation refresh failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Observation refresh failed")


@router.get("/{timestamp}/gramet")
def get_gramet(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the GRAMET cross-section for a pack (PDF, with PNG fallback for old packs)."""
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    pdf_path = pack_dir / "gramet.pdf"
    if pdf_path.exists():
        return FileResponse(pdf_path, media_type="application/pdf")
    # Fallback to PNG for packs generated before the PDF switch
    png_path = pack_dir / "gramet.png"
    if png_path.exists():
        return FileResponse(png_path, media_type="image/png")
    raise HTTPException(status_code=404, detail="GRAMET not available")


@router.get("/{timestamp}/gramet.png")
def get_gramet_png(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the GRAMET cross-section as a PNG image.

    If the stored artifact is a PDF, converts the first page to PNG once and
    keeps it as ``gramet.png`` in the pack dir (#799), so later requests serve
    the file instead of re-rendering. Retention already deletes ``gramet.png``
    with the PDF. If it's already a PNG, serves it directly.
    """
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)

    # Prefer existing PNG
    png_path = pack_dir / "gramet.png"
    if png_path.exists():
        return FileResponse(png_path, media_type="image/png")

    # Convert PDF first page to PNG
    pdf_path = pack_dir / "gramet.pdf"
    if pdf_path.exists():
        try:
            import fitz  # PyMuPDF

            doc = fitz.open(str(pdf_path))
            page = doc[0]
            pix = page.get_pixmap(matrix=fitz.Matrix(2, 2))
            png_bytes = pix.tobytes("png")
            doc.close()
        except ImportError:
            raise HTTPException(
                status_code=500,
                detail="PyMuPDF not available for PDF-to-PNG conversion",
            )
        try:
            from weatherbrief.fetch.chart_cache import atomic_write_bytes

            atomic_write_bytes(png_path, png_bytes)
        except OSError:
            # Read-only or full disk: still answer, just render again next time.
            logger.warning("Could not cache %s", png_path, exc_info=True)
        return Response(content=png_bytes, media_type="image/png")

    raise HTTPException(status_code=404, detail="GRAMET not available")


@router.get("/{timestamp}/skewt/{icao}/{model}")
def get_skewt(
    flight_id: str, timestamp: str, icao: str, model: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get a Skew-T image for a waypoint, generating on-demand if needed."""
    icao, model = _validate_icao(icao), _validate_model(model)
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    skewt_path = pack_dir / "skewt" / f"{icao}_{model}.png"
    if skewt_path.exists():
        return FileResponse(skewt_path, media_type="image/png")

    # Rate limit only uncached (expensive) generations
    plot_limiter.check(user_id)

    # On-demand generation from split files (forecasts.json + briefing.json)
    from weatherbrief.tasks.artifacts import load_briefing, load_forecasts as load_forecasts_json

    briefing_data = load_briefing(pack_dir)
    forecasts_data = load_forecasts_json(pack_dir)
    if not forecasts_data:
        raise HTTPException(status_code=404, detail="Skew-T not available")

    try:
        target_dt = _parse_target_time(briefing_data or forecasts_data)
    except (ValueError, KeyError):
        raise HTTPException(status_code=404, detail="Skew-T not available")

    # Extract analysis data for enhanced overlays
    from weatherbrief.models.analysis import SoundingAnalysis
    cruise_altitude_ft = (briefing_data or forecasts_data).get("route", {}).get("cruise_altitude_ft")
    sa = None
    if briefing_data:
        for wa_data in briefing_data.get("analyses", []):
            if wa_data.get("waypoint", {}).get("icao") == icao:
                sounding_data = wa_data.get("sounding", {}).get(model)
                if sounding_data:
                    try:
                        sa = SoundingAnalysis.model_validate(sounding_data)
                    except Exception:
                        pass
                break

    # Find matching forecast
    from weatherbrief.models import WaypointForecast
    for wf_data in forecasts_data.get("forecasts", []):
        if wf_data.get("waypoint", {}).get("icao") == icao and wf_data.get("model") == model:
            wf = WaypointForecast.model_validate(wf_data)
            hourly = wf.at_time(target_dt)
            if not hourly or not hourly.pressure_levels:
                break
            with generation_slot():
                try:
                    from weatherbrief.digest.skewt import generate_skewt
                    generate_skewt(hourly, icao, model, skewt_path,
                                   analysis=sa, cruise_altitude_ft=cruise_altitude_ft)
                    return FileResponse(skewt_path, media_type="image/png")
                except Exception as exc:
                    logger.warning("Skew-T generation failed for %s/%s: %s", icao, model, exc)
                    raise HTTPException(status_code=500, detail=f"Skew-T generation failed: {exc}" if is_dev_mode() else "Skew-T generation failed")

    raise HTTPException(status_code=404, detail="Skew-T not available")


@router.get("/{timestamp}/hodograph/{icao}/{model}")
def get_hodograph(
    flight_id: str, timestamp: str, icao: str, model: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get a hodograph image for a waypoint, generating on-demand if needed."""
    icao, model = _validate_icao(icao), _validate_model(model)
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    hodo_path = pack_dir / "skewt" / f"{icao}_{model}_hodo.png"
    if hodo_path.exists():
        return FileResponse(hodo_path, media_type="image/png")

    # Rate limit only uncached (expensive) generations
    plot_limiter.check(user_id)

    # On-demand generation from forecasts file
    from weatherbrief.tasks.artifacts import load_briefing, load_forecasts as load_forecasts_json

    forecasts_data = load_forecasts_json(pack_dir)
    if not forecasts_data:
        raise HTTPException(status_code=404, detail="Hodograph not available")

    # Parse target time — prefer briefing (has analyses), fall back to forecasts metadata
    briefing_data = load_briefing(pack_dir)
    try:
        target_dt = _parse_target_time(briefing_data or forecasts_data)
    except (ValueError, KeyError):
        raise HTTPException(status_code=404, detail="Hodograph not available")

    # Find matching forecast
    from weatherbrief.models import WaypointForecast
    for wf_data in forecasts_data.get("forecasts", []):
        if wf_data.get("waypoint", {}).get("icao") == icao and wf_data.get("model") == model:
            wf = WaypointForecast.model_validate(wf_data)
            hourly = wf.at_time(target_dt)
            if not hourly or not hourly.pressure_levels:
                break
            with generation_slot():
                try:
                    from weatherbrief.digest.skewt import generate_hodograph
                    generate_hodograph(hourly, icao, model, hodo_path)
                    return FileResponse(hodo_path, media_type="image/png")
                except Exception as exc:
                    logger.warning("Hodograph generation failed for %s/%s: %s", icao, model, exc)
                    raise HTTPException(status_code=500, detail=f"Hodograph generation failed: {exc}" if is_dev_mode() else "Hodograph generation failed")

    raise HTTPException(status_code=404, detail="Hodograph not available")


@router.get("/{timestamp}/route-analyses")
def get_route_analyses(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the route analyses JSON for a pack."""
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    ra_path = pack_dir / "route_analyses.json"
    if not ra_path.exists():
        raise HTTPException(status_code=404, detail="Route analyses not available")
    return FileResponse(ra_path, media_type="application/json")


_COMPARE_CACHE: "OrderedDict[tuple[str, float, tuple[str, ...]], dict]" = OrderedDict()
_COMPARE_CACHE_MAX = 32
_COMPARE_CACHE_LOCK = threading.Lock()


def _compare_agreement_cached(ra_path: Path, models: tuple[str, ...]) -> dict:
    """Build (or reuse) the compare-agreement payload for one pack + model set.

    Keyed on the file's mtime (ns) and size so a re-written pack never serves
    stale counts, even within the filesystem's timestamp granularity.
    The cache is small and per process: a pack's compare view is usually
    opened a few times in a row with the same models.
    """
    from weatherbrief.analysis.compare_agreement import build_compare_agreement

    models = tuple(dict.fromkeys(models))  # a,a and a are the same request
    st = ra_path.stat()
    key = (str(ra_path), st.st_mtime_ns, st.st_size, models)
    with _COMPARE_CACHE_LOCK:
        hit = _COMPARE_CACHE.get(key)
        if hit is not None:
            _COMPARE_CACHE.move_to_end(key)  # least recently used goes first
    if hit is not None:
        return hit
    manifest = json_mod.loads(ra_path.read_text())
    payload = build_compare_agreement(manifest, list(models) or None)
    with _COMPARE_CACHE_LOCK:
        _COMPARE_CACHE[key] = payload
        _COMPARE_CACHE.move_to_end(key)
        while len(_COMPARE_CACHE) > _COMPARE_CACHE_MAX:
            _COMPARE_CACHE.popitem(last=False)
    return payload


@router.get("/{timestamp}/compare-agreement")
def get_compare_agreement(
    flight_id: str,
    timestamp: str,
    models: str = Query("", description="Comma-separated models to compare; empty = all"),
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    """Model agreement for the cross-section compare view (#1043).

    Per route point and comparable layer: agreement intervals (tier, majority
    severity, worst, per-model values) and level-line min/max/mean, over the
    models the viewer selected. Clients only paint this; see
    ``analysis/compare_agreement.py`` for the rules.
    """
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    ra_path = pack_dir / "route_analyses.json"
    if not ra_path.exists():
        raise HTTPException(status_code=404, detail="Route analyses not available")
    chosen = tuple(m.strip() for m in models.split(",") if m.strip())
    try:
        return _compare_agreement_cached(ra_path, chosen)
    except (json_mod.JSONDecodeError, OSError):
        raise HTTPException(status_code=404, detail="Route analyses not readable")
    except (ValueError, TypeError, AttributeError, KeyError):
        # A manifest shape the builder does not handle: a bug, not a missing file.
        logger.error("compare-agreement build failed for %s/%s", flight_id, timestamp, exc_info=True)
        raise HTTPException(status_code=500, detail="Model agreement could not be computed")


_ROUTE3D_CACHE: "OrderedDict[tuple[str, int, int], dict]" = OrderedDict()
_ROUTE3D_CACHE_MAX = 32
_ROUTE3D_CACHE_LOCK = threading.Lock()


def build_route_3d(manifest: dict) -> dict:
    """The flight's path placed on its route, for the 3D Synoptic view (#1089).

    Reads the pack's stored ``flight_path`` (whatever ``flight_path_mode``: it
    is only drawn) and the route points; see ``flight_path.geo_samples``. A
    pack built before #1005 has no path: ``samples`` is empty and ``note``
    says why (the clients draw no route).
    """
    from weatherbrief.analysis.flight_path import geo_samples
    from weatherbrief.models.flight_path import FlightPath

    dep = manifest.get("departure_time")
    pts = manifest.get("analyses") or []
    out: dict = {
        "origin": (pts[0].get("waypoint_icao") if pts else None),
        "destination": (pts[-1].get("waypoint_icao") if pts else None),
        "departure_time": dep, "cruise_altitude_ft": manifest.get("cruise_altitude_ft"),
        "flight_path_mode": manifest.get("flight_path_mode"), "samples": [], "note": None,
    }
    raw = manifest.get("flight_path")
    if not raw:
        out["note"] = "This briefing has no climb and descent profile (built before November 2026)."
        return out
    try:
        path = FlightPath.model_validate(raw)
    except ValueError:  # pydantic ValidationError: a corrupt stored path
        logger.warning("route-3d: unreadable flight_path in a pack; drawing no route")
        out["note"] = "This briefing's climb and descent profile could not be read."
        return out
    route = [(a["lat"], a["lon"], a.get("distance_from_origin_nm") or 0.0) for a in manifest.get("analyses") or []]
    samples = geo_samples(path, route)
    out.update(
        preset=path.performance.preset, toc_nm=path.toc_nm, tod_nm=path.tod_nm,
        total_nm=path.total_distance_nm, peak_ft=path.peak_ft,
        duration_s=samples[-1][3] if samples else 0.0, samples=samples,
    )
    return out


@router.get("/{timestamp}/route-3d")
def get_route_3d(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    """The flight path on its route for the 3D Synoptic view (#1089):
    ``samples`` ``[lat, lon, altitude_ft, time_s, distance_nm]``, times in
    seconds after ``departure_time``. Clients only draw it."""
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    ra_path = pack_dir / "route_analyses.json"
    if not ra_path.exists():
        raise HTTPException(status_code=404, detail="Route analyses not available")
    st = ra_path.stat()
    key = (str(ra_path), st.st_mtime_ns, st.st_size)
    with _ROUTE3D_CACHE_LOCK:
        payload = _ROUTE3D_CACHE.get(key)
        if payload is not None:
            _ROUTE3D_CACHE.move_to_end(key)
    if payload is None:
        try:
            payload = build_route_3d(json_mod.loads(ra_path.read_text()))
        except (json_mod.JSONDecodeError, OSError):
            raise HTTPException(status_code=404, detail="Route analyses not readable")
        with _ROUTE3D_CACHE_LOCK:
            _ROUTE3D_CACHE[key] = payload
            while len(_ROUTE3D_CACHE) > _ROUTE3D_CACHE_MAX:
                _ROUTE3D_CACHE.popitem(last=False)
    # Coverage changes as runs land and age out: never cached with the path.
    return {**payload, **route_3d_coverage(payload.get("departure_time"))}


def route_3d_coverage(departure_time: str | None, now_s: float | None = None) -> dict:
    """Whether the 3D route view can open on this flight's departure.

    ``atmos3d_kept_covered`` (#1142): a kept run, the newest or an older one,
    has the step the view opens on (``atmos3d.departure_step``); clients from
    #1142 on read it. ``atmos3d_covered`` keeps the older rule (newest run
    only) for app versions already installed, which open on the newest run:
    were it widened, their button would open a past flight on another time.
    ``atmos3d_note`` is what a greyed-out button shows, the right one for
    whichever field the client reads.
    """
    import time
    from datetime import datetime, timezone

    from weatherbrief.api.atmos3d import (
        NOT_KEPT_NOTE, NOT_YET_NOTE, UPDATE_APP_NOTE, kept_runs_cover, runs_cover,
    )

    covered = kept = False
    dep_s: float | None = None
    if departure_time:
        try:
            dep = datetime.fromisoformat(departure_time.replace("Z", "+00:00"))
            if dep.tzinfo is None:
                dep = dep.replace(tzinfo=timezone.utc)
            dep_s = dep.timestamp()
            covered = runs_cover(dep_s)
            kept = kept_runs_cover(dep_s)
        except (ValueError, TypeError, AttributeError):
            covered = kept = False
    if covered and kept:
        note = None
    elif kept:
        note = UPDATE_APP_NOTE
    elif dep_s is not None and dep_s > (time.time() if now_s is None else now_s):
        note = NOT_YET_NOTE
    else:
        note = NOT_KEPT_NOTE
    return {"atmos3d_covered": covered, "atmos3d_kept_covered": kept, "atmos3d_note": note}


@router.get("/{timestamp}/inspector-rows")
def get_inspector_rows(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
) -> Response:
    """Point-inspector rows for the phones' full-screen cross-section (#963).

    Every band, line and column fact per (model, route point), worded on the
    server so web, iOS and Android say the same thing; plus the observed rows
    from the live-overlaid snapshot. See ``storage/inspector_rows.py``.
    """
    from weatherbrief.storage.inspector_rows import load_inspector_rows
    from weatherbrief.tasks.artifacts import load_briefing
    from weatherbrief.tasks.live_layer import live_for_pack, overlay_live, sharing_for_viewer

    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    snapshot = load_briefing(pack_dir)
    layer = live_for_pack(pack_dir)
    if snapshot is not None and layer is not None:
        sharing = sharing_for_viewer(flight.user_id, user_id, flight.position_sharing)
        snapshot = overlay_live(snapshot, layer, sharing)
    try:
        payload = load_inspector_rows(pack_dir, snapshot)
    except (ValueError, TypeError, AttributeError, KeyError, OSError):
        # Same set as the bundle path. 404 on purpose: the phones fall back to
        # the chip readout on 404; the log line is what flags a builder bug.
        logger.error("inspector-rows failed for %s/%s", flight_id, timestamp, exc_info=True)
        raise HTTPException(status_code=404, detail="Route analyses not readable")
    if payload is None:
        raise HTTPException(status_code=404, detail="Route analyses not available")
    # Already JSON-shaped (built from JSON files); serialise once instead of
    # dumps → loads → FastAPI's encoder. default=str covers a stray datetime
    # from the live overlay's observed block.
    return Response(content=json_mod.dumps(payload, default=str, separators=(",", ":")),
                    media_type="application/json")


@router.get("/{timestamp}/alternates")
def get_alternates(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the weather-based alternates block from a pack's snapshot (#210/#249).

    The ``RouteAlternates`` block lives on the analysis snapshot (``alternates``
    key of ``briefing.json``), not a standalone artifact. We extract just that
    block so connectors (web already reads it from the snapshot bundle; iOS /
    MCP / ChatGPT use this endpoint) don't have to pull the whole snapshot.

    404 when the pack predates split storage, has no snapshot, or alternates
    were not computed (``compute_alternates`` off, or the destination forecast
    wasn't marginal enough to surface diverts).
    """
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    snap_path = pack_dir / "briefing.json"
    if not snap_path.exists():
        snap_path = pack_dir / "snapshot.json"
    if not snap_path.exists():
        raise HTTPException(status_code=404, detail="Snapshot not available")
    try:
        snapshot = json_mod.loads(snap_path.read_text())
    except (json_mod.JSONDecodeError, OSError, ValueError):
        raise HTTPException(status_code=404, detail="Snapshot not readable")
    alternates = snapshot.get("alternates")
    if not alternates:
        raise HTTPException(
            status_code=404, detail="No weather alternates computed for this briefing"
        )
    return alternates


@router.get("/{timestamp}/advisories")
def get_advisories(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the route advisories JSON for a pack."""
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    adv_path = pack_dir / "route_advisories.json"
    if not adv_path.exists():
        raise HTTPException(status_code=404, detail="Route advisories not available")
    return FileResponse(adv_path, media_type="application/json")


@router.get("/{timestamp}/advisories/{advisory_id}/detail")
def get_advisory_detail(
    flight_id: str,
    timestamp: str,
    advisory_id: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    """Per-advisory drill-down for the iOS "why it's RED" ladder (§4.6).

    The one backend touch of the iOS modernisation epic (#285): exposes the
    same shaping the MCP/ChatGPT connectors already use — ``advisory_detail``
    plus, for the convective advisory, ``convective_detail`` (the CAPE-vs-cover
    reconciliation) — over REST so the iOS client doesn't re-derive it. Reuses
    the pure functions in ``connectors/views.py`` (one source of truth across
    web/iOS/MCP/ChatGPT).
    """
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    adv_path = pack_dir / "route_advisories.json"
    if not adv_path.exists():
        raise HTTPException(status_code=404, detail="Route advisories not available")

    advisories = json_mod.loads(adv_path.read_text())
    adv = next(
        (a for a in advisories.get("advisories", []) if a.get("advisory_id") == advisory_id),
        None,
    )
    if adv is None:
        available = [a.get("advisory_id") for a in advisories.get("advisories", [])]
        raise HTTPException(
            status_code=404,
            detail=f"Advisory '{advisory_id}' not found. Available: {', '.join(available)}",
        )

    catalog = {c.get("id"): c for c in advisories.get("catalog", [])}
    result = _advisory_detail(adv, catalog.get(advisory_id))

    # The convective advisory carries the richest fill: per-model CAPE-vs-cover
    # reconciliation (the "RED under blue sky" story with peak location + ETA).
    if advisory_id == "convective":
        ra_path = pack_dir / "route_analyses.json"
        if ra_path.exists():
            route_analyses = json_mod.loads(ra_path.read_text())
            models = [m.get("model") for m in adv.get("per_model", []) if m.get("model")]
            result["convective"] = _convective_detail(route_analyses, models)
            result["convective_note"] = CONVECTIVE_NOTE

    return result


@router.get("/{timestamp}/route-fronts")
def get_route_fronts(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the front-detection artifact (``route_fronts.json``) for a pack.

    Written only when the ``auto_front_detection`` preference is on
    (the default) — 404 otherwise. The data half of #195; visualization /
    advisory wiring is Part 2 (#196).
    """
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    fronts_path = pack_dir / "route_fronts.json"
    if not fronts_path.exists():
        raise HTTPException(status_code=404, detail="Route fronts not available")
    return FileResponse(fronts_path, media_type="application/json")


@router.get("/{timestamp}/advisories/alt")
def get_alt_advisories(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the alt-departure route advisories JSON for a pack."""
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    adv_path = pack_dir / "route_advisories_alt.json"
    if not adv_path.exists():
        raise HTTPException(status_code=404, detail="Alt advisories not available")
    return FileResponse(adv_path, media_type="application/json")


@router.get("/{timestamp}/time-options")
def get_time_options(
    flight_id: str,
    timestamp: str,
    request: Request,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Timing-scenario scan for a pack — status + result, poll-friendly.

    Response shape: ``{"status": <TimeScanStatus fields>, "scan": <TimeWindowScan|null>}``.
    The client polls after ``briefing_ready`` (the refresh SSE stream closes
    before the background scan finishes, so there is no push channel) and stops
    on a terminal status (``done`` / ``failed`` / ``skipped``).

    Lazy-schedules the scan when the flight has Flexibility set but this pack
    has no status yet — covers "pilot enabled Flexibility after the briefing
    ran" without a re-refresh.
    """
    from weatherbrief.tasks.artifacts import load_time_options, load_time_scan_status
    from weatherbrief.tasks.time_scan_runner import (
        reconcile_stale_confirms,
        reconcile_stale_scan,
        schedule_time_scan,
        status_mode_is_stale,
    )

    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)

    # A restart mid-scan / mid-confirm orphans "running" statuses and
    # confirm_pending flags — clear them here so pollers don't see an eternal
    # "Scenarios running…" / "checking all models…".
    scan_was_stale = reconcile_stale_scan(pack_dir)
    reconcile_stale_confirms(pack_dir)
    status = load_time_scan_status(pack_dir)
    scan = load_time_options(pack_dir)

    # Lazy/recovery scheduling is OWNER-only — scans are accounted against the
    # owner's usage, and every other scan-triggering endpoint (rescan, confirm)
    # is owner-gated; a shared-flight viewer must not spend the owner's quota.
    is_owner = flight.user_id == user_id
    never_scanned = status is None and scan is None
    # Flexibility edited after this pack's scan finished (e.g. briefed under
    # "none" → terminal "skipped", then switched to a day scan): re-scan the
    # same pack rather than waiting for a new briefing, which a gated refresh
    # may never build.
    mode_changed = status_mode_is_stale(status, flight.flexibility)
    if never_scanned or scan_was_stale or mode_changed:
        if is_owner and flight.flexibility != "none":
            try:
                fetch_ts = datetime.fromisoformat(timestamp)
            except ValueError:
                raise HTTPException(status_code=422, detail="Invalid pack timestamp")
            db_path = getattr(request.app.state, "db_path", "")
            schedule_time_scan(flight_id, pack_dir, fetch_ts, db_path=db_path)
            status = load_time_scan_status(pack_dir)
        elif never_scanned:
            raise HTTPException(status_code=404, detail="Timing options not available")

    return {
        "status": status.model_dump(mode="json") if status else None,
        "scan": scan.model_dump(mode="json") if scan else None,
    }


@router.post("/{timestamp}/time-options/rescan", status_code=202)
def rescan_time_options(
    flight_id: str,
    timestamp: str,
    request: Request,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Re-queue the timing scan for a pack (owner only).

    Used by the "Set as alternate time" flow after a flight PATCH: the changed
    alternate must be re-graded and ``route_advisories_alt.json`` re-persisted.
    Cheap when nothing changed — the runner's decision-H reuse check skips the
    decode for a scan that is still valid.
    """
    from weatherbrief.tasks.time_scan_runner import schedule_time_scan

    flight = _load_owned_flight(db, flight_id, user_id)
    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)
    if flight.flexibility == "none":
        raise HTTPException(status_code=409, detail="Flight has Flexibility 'none'")
    try:
        fetch_ts = datetime.fromisoformat(timestamp)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid pack timestamp")
    db_path = getattr(request.app.state, "db_path", "")
    schedule_time_scan(flight_id, pack_dir, fetch_ts, db_path=db_path)
    return {"status": "queued"}


class TimeConfirmRequest(BaseModel):
    """Body for the on-tap multi-model confirm — identifies the candidate."""

    departure_time: str  # ISO-8601 of the candidate departure to confirm


@router.post("/{timestamp}/time-options/confirm", status_code=202)
def confirm_time_option(
    flight_id: str,
    timestamp: str,
    body: TimeConfirmRequest,
    request: Request,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Queue the multi-model check of one provisional candidate.

    The deferred cost the plan gates on demonstrated user intent: fetches
    GFS+ICON for the candidate's shifted flight window (roughly one
    briefing-equivalent, tens of seconds to minutes), so it runs on the
    background queue — 202 immediately, the client keeps polling
    ``GET .../time-options`` until the candidate carries ``confirmed``.
    """
    from weatherbrief.tasks.time_scan_runner import schedule_time_confirm

    flight = _load_owned_flight(db, flight_id, user_id)
    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)

    try:
        cand_time = datetime.fromisoformat(body.departure_time)
    except ValueError:
        raise HTTPException(status_code=422, detail="departure_time must be ISO-8601")

    db_path = getattr(request.app.state, "db_path", "")
    outcome = schedule_time_confirm(flight.id, pack_dir, cand_time, db_path=db_path)
    if outcome == "busy":
        # One confirm at a time per pack — each costs a briefing-equivalent
        # of GFS+ICON fetch; don't let a tap-happy user stack them.
        raise HTTPException(
            status_code=429,
            detail="A model check is already running for this briefing — wait for it to finish",
        )
    if outcome == "invalid":
        raise HTTPException(
            status_code=409,
            detail="No such candidate, or it is already confirmed",
        )
    return {"status": "queued"}


@router.post("/{timestamp}/advisories/alt/compute")
def compute_alt_advisories(
    flight_id: str,
    timestamp: str,
    request: Request,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Compute alt-departure advisories on-demand from existing pack data.

    Uses the flight's ``alt_departure_time`` to re-run analysis and
    advisories against the already-fetched forecast data.  Updates
    the pack meta with the alt assessment.
    """
    from weatherbrief.tasks.advise import derive_assessment_from_advisories, run_alt_from_pack

    flight = _load_owned_flight(db, flight_id, user_id)
    if not flight.alt_departure_time:
        raise HTTPException(status_code=422, detail="Flight has no alt departure time set")

    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)
    ra_path = pack_dir / "route_analyses.json"
    if not ra_path.exists():
        raise HTTPException(status_code=404, detail="Route analyses not available for alt computation")

    db_path = getattr(request.app.state, "db_path", "")
    route = _build_route_config(flight, db_path)

    # Load advisory profile
    enabled_ids, enabled_map, user_params, aggregation, adv_models, icing_method, cloud_source, convective_method, recompute_conds, locale, _auto_front_detection, declared_approaches = \
        _load_advisory_profile(db, flight, user_id, request, pack_dir)

    advisory_result = run_alt_from_pack(
        pack_dir=pack_dir,
        alt_departure_time=flight.alt_departure_time,
        route=route,
        advisory_models=adv_models,
        enabled_ids=enabled_ids,
        advisory_enabled=enabled_map,
        user_params=user_params,
        aggregation=aggregation,
        airport_conditions_recompute=recompute_conds,
        # Destination approach data for approach_feasibility (#509).
        airports_db_path=db_path,
        declared_approach_icaos=declared_approaches,
        icing_method=icing_method,
        cloud_source=cloud_source,
        convective_method=convective_method,
        corridor_grading=_profile_corridor_grading(db, flight, user_id),
        locale=locale,
    )

    if advisory_result.manifest is None:
        raise HTTPException(status_code=500, detail=advisory_result.error or "Alt advisory evaluation failed")

    # Update pack meta with alt assessment
    alt_assessment, alt_assessment_reason = derive_assessment_from_advisories(advisory_result.manifest)
    from weatherbrief.db.models import BriefingPackRow
    from sqlalchemy import select

    naive_ts = datetime.fromisoformat(timestamp).replace(tzinfo=None)
    stmt = select(BriefingPackRow).where(
        BriefingPackRow.flight_id == flight_id,
        BriefingPackRow.fetch_timestamp == naive_ts,
    )
    pack_row = db.execute(stmt).scalar_one_or_none()
    if pack_row:
        pack_row.alt_assessment = alt_assessment
        pack_row.alt_assessment_reason = alt_assessment_reason
        pack_row.has_alt_advisories = True
        db.flush()

    return advisory_result.manifest.model_dump()


def _recompute_airport_conditions(
    pack_dir: Path,
    flight,
    manifest,
    cross_sections: list,
    db_path: str = "",
    models: list[str] | None = None,
):
    """Recompute airport conditions from existing analysis data.

    Tries to reuse runway data from the previous advisory manifest.
    Falls back to computing from flight waypoints + airports DB.
    Returns None if computation fails or data is unavailable.

    Args:
        models: Model list to evaluate. Defaults to manifest.models if not set.
    """
    from weatherbrief.analysis.airport_conditions import compute_airport_conditions
    from weatherbrief.models import RouteAdvisoriesManifest

    effective_models = models or manifest.models

    try:
        adv_path = pack_dir / "route_advisories.json"
        prev_manifest = (
            RouteAdvisoriesManifest.model_validate_json(adv_path.read_text())
            if adv_path.exists() else None
        )

        def _elevations(icaos: list[str]) -> dict[str, float | None] | None:
            if not db_path:
                return None
            # Elevation is an enhancement, not required: on failure the ceiling
            # stays datum-naive rather than aborting the whole recompute (which
            # the outer except would otherwise turn into a None result). Matches
            # the resilience pattern used at the other elevation call sites. (#441)
            try:
                from weatherbrief.airports import get_airport_elevations
                return get_airport_elevations(icaos, db_path)
            except Exception:
                logger.warning("Elevation lookup failed; recompute stays datum-naive", exc_info=True)
                return None

        if prev_manifest and prev_manifest.airport_conditions:
            prev_dep = prev_manifest.airport_conditions.departure
            prev_arr = prev_manifest.airport_conditions.arrival
            runway_data = {
                prev_dep.icao: prev_dep.runway_ends,
                prev_arr.icao: prev_arr.runway_ends,
            }
            return compute_airport_conditions(
                analyses=manifest.analyses,
                cross_sections=cross_sections,
                models=effective_models,
                dep_icao=prev_dep.icao,
                dep_name=prev_dep.name,
                arr_icao=prev_arr.icao,
                arr_name=prev_arr.name,
                runway_data=runway_data,
                airport_elevations=_elevations([prev_dep.icao, prev_arr.icao]),
            )

        if flight.waypoints and len(flight.waypoints) >= 2:
            dep_icao = flight.waypoints[0]
            arr_icao = flight.waypoints[-1]
            runway_data = None
            if db_path:
                from weatherbrief.airports import get_runway_ends

                runway_data = get_runway_ends([dep_icao, arr_icao], db_path)
            return compute_airport_conditions(
                analyses=manifest.analyses,
                cross_sections=cross_sections,
                models=effective_models,
                dep_icao=dep_icao,
                dep_name=dep_icao,
                arr_icao=arr_icao,
                arr_name=arr_icao,
                runway_data=runway_data,
                airport_elevations=_elevations([dep_icao, arr_icao]),
            )
    except Exception:
        logger.warning("Airport conditions computation failed in recalculate", exc_info=True)

    return None


def _owned_flight_pack_with_analyses(db, flight_id, timestamp, user_id):
    """Owner-gate a flight, resolve its pack dir, and require route_analyses.json.

    Shared prologue for the advisory recalculate + preview endpoints — both are
    owner-only and both re-evaluate from the pack's persisted route analyses, so
    both need exactly this (flight ownership, pack dir, analyses-on-disk 404).
    Kept in one place so the validation can't drift between the two endpoints.
    """
    flight = _load_owned_flight(db, flight_id, user_id)
    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)
    if not (pack_dir / "route_analyses.json").exists():
        raise HTTPException(status_code=404, detail="Route analyses not available")
    return flight, pack_dir


def _load_advisory_profile(
    db, flight, user_id, request, pack_dir, *, db_path: str = "",
    profile_id: int | None = None,
):
    """Load advisory profile settings and build a recompute-conditions callback.

    Shared by recalculate_advisories and altitude_table endpoints.
    Returns (enabled_ids, enabled_map, user_params, aggregation, adv_models,
    icing_method, cloud_source, convective_method, recompute_conds_callback,
    locale, auto_front_detection, declared_approach_icaos).

    Note the last two are *account*-level, not profile-level: ``locale`` and the
    declared unpublished approaches (#510) are facts about the pilot, not about
    a flight profile. They ride here because this is the one place every
    advisory re-run path — recalculate, settings preview, alt departure and the
    background timing scan — resolves its inputs, and an advisory that reads
    them has to be fed by all four or it contradicts the briefing beside it.

    ``enabled_map`` is the raw ``{id: bool}`` map (``None`` when the profile has
    no advisory customization). It is threaded through to the front advisory so
    an explicit ``fronts: false`` opt-out is honored independently of the
    ``auto_front_detection`` master (issue #196, model B).

    ``request`` may be ``None`` for non-request callers (the timing-scan
    background runner) — pass ``db_path`` explicitly then.

    ``profile_id`` overrides the flight's bound profile. Only the settings-page
    preview passes it: that page edits an *arbitrary* profile, which is usually
    not the one attached to the flight whose pack supplies the preview weather
    (#390 review). Every other caller evaluates the flight as it will actually be
    briefed, so they leave it ``None`` and get ``flight.profile_id``. Callers
    passing it MUST have owner-gated the profile first — this function's
    ``load_profile_settings`` silently degrades an unowned id to empty settings.
    """
    from weatherbrief.analysis.advisories import resolve_enabled_ids
    from weatherbrief.api.preferences import load_declared_approaches, load_user_locale
    from weatherbrief.api.profiles import load_profile_settings
    from weatherbrief.models import AdvisoryAggregation

    effective_profile_id = profile_id if profile_id is not None else flight.profile_id
    profile_settings = load_profile_settings(db, effective_profile_id, user_id)
    adv_config = profile_settings.get("advisories", {})
    enabled_map = adv_config.get("enabled")
    # Treat the saved map as overrides, not an allow-list: advisories absent from
    # it fall back to default_enabled, matching the settings UI. Keeps new
    # default-on advisories visible on customized profiles without a re-save.
    enabled_ids = resolve_enabled_ids(enabled_map)
    user_params = adv_config.get("params") or {}
    aggregation = AdvisoryAggregation(adv_config.get("aggregation", "majority"))

    adv_models = profile_settings.get("advisory_models")
    icing_method = profile_settings.get("icing_method")
    cloud_source = profile_settings.get("cloud_source")
    convective_method = profile_settings.get("convective_method")
    auto_front_detection = bool(profile_settings.get("auto_front_detection", True))
    if request is not None:
        db_path = getattr(request.app.state, "db_path", "") or db_path
    locale = load_user_locale(db, user_id)
    declared_approach_icaos = load_declared_approaches(db, user_id)

    def recompute_conds(rp_analyses, cross_sections, advisory_model_names):
        from types import SimpleNamespace

        proxy = SimpleNamespace(analyses=rp_analyses, models=advisory_model_names)
        return _recompute_airport_conditions(
            pack_dir, flight, proxy, cross_sections,
            db_path=db_path, models=advisory_model_names,
        )

    return enabled_ids, enabled_map, user_params, aggregation, adv_models, icing_method, cloud_source, convective_method, recompute_conds, locale, auto_front_detection, declared_approach_icaos


def _profile_corridor_grading(db, flight, user_id, *, profile_id: int | None = None) -> bool:
    """Whether the profile grades en-route cloud and icing on the corridor (#1138).

    Read beside :func:`_load_advisory_profile` (whose positional return many
    callers unpack) by every advisory re-run path, with the same profile rule.
    """
    from weatherbrief.api.profiles import load_profile_settings

    effective_profile_id = profile_id if profile_id is not None else flight.profile_id
    return bool(load_profile_settings(db, effective_profile_id, user_id).get("corridor_grading", False))


class RecalculateAdvisoriesResponse(BaseModel):
    """Envelope returned by /advisories/recalculate.

    ``wind_overlay`` is populated only when the request altitude differs
    from the manifest's baked cruise altitude — otherwise the manifest's
    existing ``wind_components`` are correct and no overlay is sent.
    """
    manifest: _RouteAdvisoriesManifest
    wind_overlay: RouteWindOverlay | None = None


@router.post("/{timestamp}/advisories/recalculate", response_model=RecalculateAdvisoriesResponse)
def recalculate_advisories(
    flight_id: str,
    timestamp: str,
    request: Request,
    cruise_altitude_ft: int | None = None,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Recalculate route advisories from existing analysis data.

    Re-evaluates all advisory logic without re-fetching forecasts or
    re-running the full analysis pipeline. Useful when advisory logic
    or user parameters change.

    Persists ``route_advisories.json`` (and the fronts side effect) only when
    the graded altitude is the flight's saved ``cruise_altitude_ft`` (or no
    altitude is passed). Any other altitude is a what-if (the web altitude
    lever probes here for its wind overlay) and is computed with
    ``persist=False``, so the stored briefing that every other reader trusts
    (flight-day diff, email, MCP, report) stays graded at the planned altitude
    (#871).
    """
    from weatherbrief.tasks.advise import run_advisories_from_pack

    # Owner-only: this endpoint *persists* recomputed advisories/fronts into the
    # pack dir, so a mere viewer of a shared flight must not be able to overwrite
    # the owner's stored artifacts under the viewer's own profile/thresholds.
    # (Mirror of compute_alt_advisories, which is also owner-gated.)
    flight, pack_dir = _owned_flight_pack_with_analyses(db, flight_id, timestamp, user_id)

    enabled_ids, enabled_map, user_params, aggregation, adv_models, icing_method, cloud_source, convective_method, recompute_conds, locale, auto_front_detection, declared_approaches = \
        _load_advisory_profile(db, flight, user_id, request, pack_dir)

    persist = cruise_altitude_ft is None or cruise_altitude_ft == flight.cruise_altitude_ft

    # Front detection (#196): keep route_fronts.json in sync with
    # the auto_front_detection master so the overlays + advisory data follow the
    # pref on recalc. Recompute reads the precomputed Hewson snapshot — no
    # re-fetch. The advisory task then picks up (or no longer finds) the artifact;
    # whether the *grade* surfaces from a present artifact is then decided by the
    # independent per-profile fronts toggle (enabled_map, model B).
    # A what-if altitude skips this like preview_advisories: it would rewrite
    # route_fronts.json labelled at the probed altitude.
    if persist and auto_front_detection:
        try:
            # A new altitude only relabels each model's primary level; the
            # detection itself is altitude-independent and costs ~20 s.
            from weatherbrief.tasks.fronts import refresh_fronts_for_altitude

            refresh_fronts_for_altitude(
                pack_dir,
                advisory_models=adv_models,
                cruise_altitude_ft=cruise_altitude_ft,
            )
        except Exception:
            logger.warning("Front detection recompute failed during recalculate", exc_info=True)
    elif persist:
        # Pref off → drop any stale artifact so the advisory disappears.
        # Tolerate races / permission issues — a leftover artifact is not fatal.
        try:
            (pack_dir / "route_fronts.json").unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "Could not remove stale route_fronts.json in %s", pack_dir, exc_info=True,
            )

    advisory_result = run_advisories_from_pack(
        pack_dir,
        cruise_altitude_ft=cruise_altitude_ft,
        flight_ceiling_ft=flight.flight_ceiling_ft,
        advisory_models=adv_models,
        enabled_ids=enabled_ids,
        advisory_enabled=enabled_map,
        user_params=user_params,
        aggregation=aggregation,
        airport_conditions_recompute=recompute_conds,
        # Destination approach data for approach_feasibility (#509). The recalc
        # path has no resolved RouteConfig, so the evaluator's arrival ICAO comes
        # from the recomputed airport conditions — but the nav.db path still has
        # to be handed down, or the advisory silently degrades on recalculate.
        airports_db_path=getattr(request.app.state, "db_path", ""),
        # ... and the same for the user's declared unpublished approaches
        # (#510), or a declared field reverts to RED on every recalculate.
        declared_approach_icaos=declared_approaches,
        icing_method=icing_method,
        cloud_source=cloud_source,
        convective_method=convective_method,
        corridor_grading=_profile_corridor_grading(db, flight, user_id),
        locale=locale,
        cruise_speed_ias_kt=_resolve_cruise_ias_kt(db, flight),
        equipage=_resolve_equipage(db, flight),
        flight_duration_hours=flight.flight_duration_hours,
        persist=persist,
    )

    if advisory_result.manifest is None:
        raise HTTPException(status_code=500, detail=advisory_result.error or "Advisory evaluation failed")

    if persist:
        # The stored route_advisories.json was just re-graded with the profile
        # as it is now: keep the pack's settings record in step (#1059).
        from weatherbrief.api.profiles import load_profile_context

        _write_pack_resolved_settings(
            pack_dir, load_profile_context(db, flight.profile_id, user_id),
            written_by="recalculate_advisories",
        )

    return RecalculateAdvisoriesResponse(
        manifest=advisory_result.manifest,
        wind_overlay=advisory_result.wind_overlay,
    )


class PreviewAdvisoriesRequest(BaseModel):
    """Draft settings for the non-persisting advisory preview (#387, slice 4).

    Two modes, distinguished by which fields are *present* in the JSON (not by
    their value — an explicit ``null`` is a meaningful draft value, e.g.
    ``advisory_models: null`` meaning "all models"):

    * **Baseline** — send only ``profile_id``. Every axis then comes from that
      profile's saved settings: the "before" side of the settings-page diff.
    * **Draft** — send ``profile_id`` plus the axes being edited. Any axis left
      out still falls back to that profile's saved value.

    ``profile_id`` is the profile *being edited*, which is generally NOT the
    profile bound to the flight whose pack supplies the preview weather. Omitting
    it falls back to the flight's own profile.
    """

    profile_id: int | None = None
    enabled: dict[str, bool] | None = None
    params: dict[str, dict[str, float]] | None = None
    # Constrained so a typo'd value fails validation (422) rather than being
    # silently ignored and falling back to the saved aggregation (#390 review).
    aggregation: Literal["worst", "majority"] | None = None
    # Engine axes. These live on the same settings form as the advisory params
    # and materially change how the same weather is graded (icing/cloud/
    # convective method, which models vote), so the preview must evaluate the
    # *draft* values — otherwise it silently previews something other than what
    # Save will produce (#390 review).
    advisory_models: list[str] | None = None
    icing_method: str | None = None
    cloud_source: str | None = None  # #410 — bare "dd"/"nwp" (was fused cloud_method)
    convective_method: str | None = None
    corridor_grading: bool | None = None  # #1138


@router.post("/{timestamp}/advisories/preview", response_model=RecalculateAdvisoriesResponse)
def preview_advisories(
    flight_id: str,
    timestamp: str,
    request: Request,
    body: PreviewAdvisoriesRequest,
    cruise_altitude_ft: int | None = None,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Preview advisories under *draft* settings WITHOUT persisting (#387, slice 4).

    The settings page needs to show "what would change" before the pilot saves,
    but :func:`recalculate_advisories` reads the *saved* profile and **writes**
    the recomputed artifacts into the pack (owner-gated for that reason) — it
    cannot preview a draft. This endpoint instead takes explicit
    ``{enabled, params, aggregation}`` overrides in the body, runs the evaluators
    with ``persist=False``, and returns the manifest. It writes nothing: no
    ``route_advisories.json``, and it deliberately skips the fronts recompute
    side-effect that recalculate performs.

    Settings are resolved against ``body.profile_id`` — the profile *being
    edited* — not the profile bound to the flight supplying the pack: the two are
    usually different for a multi-profile pilot, and grading under the flight's
    profile would preview an engine config the pilot never asked for (#390
    review). Any axis absent from the body falls back to that profile's saved
    value, so a body of just ``{profile_id}`` yields the saved-settings baseline.
    Owner-only like recalculate, though nothing is persisted.
    """
    from weatherbrief.analysis.advisories import resolve_enabled_ids
    from weatherbrief.api.profiles import load_profile
    from weatherbrief.models import AdvisoryAggregation
    from weatherbrief.tasks.advise import run_advisories_from_pack

    flight, pack_dir = _owned_flight_pack_with_analyses(db, flight_id, timestamp, user_id)

    # Owner-gate the previewed profile. _load_advisory_profile would silently fall
    # back to empty settings for someone else's id (previewing catalog defaults
    # rather than erroring), so reject it here instead.
    if body.profile_id is not None:
        try:
            previewed_profile = load_profile(db, body.profile_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Profile not found")
        if previewed_profile.user_id != user_id:
            raise HTTPException(status_code=404, detail="Profile not found")

    (_saved_enabled_ids, saved_enabled_map, saved_params, saved_agg, saved_models,
     saved_icing, saved_cloud, saved_convective, recompute_conds, locale,
     _auto_front, declared_approaches) = _load_advisory_profile(
        db, flight, user_id, request, pack_dir, profile_id=body.profile_id,
    )

    # Draft overrides from the body; fall back to the previewed profile's saved
    # value for any axis the caller did not send. Keyed on *presence* in the JSON
    # rather than on None, so an explicit null (e.g. advisory_models: null = "all
    # models") reads as a draft value instead of "not overridden".
    sent = body.model_fields_set
    enabled_map = body.enabled if "enabled" in sent else saved_enabled_map
    enabled_ids = resolve_enabled_ids(enabled_map)
    user_params = body.params if "params" in sent else saved_params
    # body.aggregation is already validated to worst/majority/None by Pydantic.
    aggregation = AdvisoryAggregation(body.aggregation) if body.aggregation else saved_agg
    adv_models = body.advisory_models if "advisory_models" in sent else saved_models
    icing_method = body.icing_method if "icing_method" in sent else saved_icing
    cloud_source = body.cloud_source if "cloud_source" in sent else saved_cloud
    convective_method = (
        body.convective_method if "convective_method" in sent else saved_convective
    )
    corridor_grading = (
        bool(body.corridor_grading) if "corridor_grading" in sent
        else _profile_corridor_grading(db, flight, user_id, profile_id=body.profile_id)
    )

    # NOTE: no fronts recompute and persist=False — a preview must never touch
    # the pack dir.
    advisory_result = run_advisories_from_pack(
        pack_dir,
        cruise_altitude_ft=cruise_altitude_ft,
        flight_ceiling_ft=flight.flight_ceiling_ft,
        advisory_models=adv_models,
        enabled_ids=enabled_ids,
        advisory_enabled=enabled_map,
        user_params=user_params,
        aggregation=aggregation,
        airport_conditions_recompute=recompute_conds,
        # Destination approach data for approach_feasibility (#509) — the
        # evaluator degrades to UNAVAILABLE without it, so the preview would
        # otherwise show a grey card the real briefing grades.
        airports_db_path=getattr(request.app.state, "db_path", ""),
        declared_approach_icaos=declared_approaches,
        icing_method=icing_method,
        cloud_source=cloud_source,
        convective_method=convective_method,
        corridor_grading=corridor_grading,
        locale=locale,
        cruise_speed_ias_kt=_resolve_cruise_ias_kt(db, flight),
        equipage=_resolve_equipage(db, flight),
        flight_duration_hours=flight.flight_duration_hours,
        persist=False,
    )

    if advisory_result.manifest is None:
        raise HTTPException(status_code=500, detail=advisory_result.error or "Advisory preview failed")

    return RecalculateAdvisoriesResponse(
        manifest=advisory_result.manifest,
        wind_overlay=advisory_result.wind_overlay,
    )


def _build_snapshot_from_pack(pack_dir: Path, briefing_data: dict):
    """Reconstruct the full ForecastSnapshot (briefing + forecasts) from a pack.

    Mirrors ``storage.snapshots.load_snapshot`` but keyed by an explicit pack
    directory and a pre-loaded briefing dict. New packs split forecasts into
    ``forecasts.json``; legacy packs keep everything in ``snapshot.json`` (which
    both ``load_briefing`` and ``load_forecasts`` fall back to). Returns None
    when the snapshot can't be validated.
    """
    from weatherbrief.models import ForecastSnapshot
    from weatherbrief.tasks.artifacts import load_forecasts

    merged = dict(briefing_data)
    if not merged.get("forecasts"):
        forecasts = load_forecasts(pack_dir)
        if forecasts is not None:
            merged["forecasts"] = forecasts.get("forecasts", [])
    try:
        return ForecastSnapshot.model_validate(merged)
    except Exception:
        logger.warning("Could not reconstruct snapshot from %s", pack_dir, exc_info=True)
        return None


@router.post("/{timestamp}/digest/generate", response_model=PackMetaResponse)
def generate_digest(
    flight_id: str,
    timestamp: str,
    request: Request,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Generate the AI summary for an existing pack on demand.

    For packs whose profile had the AI summary toggled off (e.g. a "quick
    refresh" profile), this runs ONLY the LLM digest against the
    already-computed pack data — no re-fetch, no re-analysis. It's a paid LLM
    call, so it's gated by the same per-user rate + daily service limits and
    charged the same as a refresh digest.
    """
    from weatherbrief.api.usage import (
        check_rate_limits,
        check_service_limits,
        log_briefing_usage,
    )
    from weatherbrief.tasks.artifacts import load_briefing
    from weatherbrief.tasks.outputs import run_llm_digest

    flight = _load_owned_flight(db, flight_id, user_id)  # authz: owner only
    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)
    meta = _load_pack_meta_or_404(db, flight_id, timestamp)

    # Already has a summary — nothing to do. Return current meta so the client
    # simply re-renders (keeps the action idempotent).
    if meta.has_digest:
        return _meta_to_response(
            meta, flexibility=flight.flexibility, departure_time=flight.departure_time,
        )

    briefing_data = load_briefing(pack_dir)
    if not briefing_data:
        raise HTTPException(status_code=404, detail="Pack data not available for summary generation")
    snapshot = _build_snapshot_from_pack(pack_dir, briefing_data)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Pack data not available for summary generation")

    # Gate on the same limits as a refresh — this is a real (paid) LLM call.
    check_rate_limits(db, user_id)
    if not check_service_limits(db, user_id)["llm_digest"]:
        raise HTTPException(status_code=429, detail="Daily AI summary limit reached. Try again tomorrow.")
    from weatherbrief.api.limits import LLM_BUDGET_MESSAGE, llm_budget_exhausted

    if llm_budget_exhausted(db, user_id=user_id):
        raise HTTPException(status_code=429, detail=LLM_BUDGET_MESSAGE)

    # Profile context drives the guidance preset, flight rules, locale, units —
    # mirror the subset of _prepare_refresh that the digest depends on.
    from weatherbrief.api.preferences import load_units_region, load_user_locale
    from weatherbrief.api.profiles import load_profile_context
    from weatherbrief.fetch.variables import ModelRegion, detect_model_region
    from weatherbrief.pipeline import BriefingUsage, _load_previous_digest
    from weatherbrief.units import resolve_units_region

    profile_ctx = load_profile_context(db, flight.profile_id, user_id)
    flight_rules = profile_ctx.settings.get("flight_rules")
    guidance_key = profile_ctx.settings.get("digest_guidance")
    locale = load_user_locale(db, user_id)

    db_path = getattr(request.app.state, "db_path", "")
    route = _build_route_config(flight, db_path)
    detected = "us" if detect_model_region(route) == ModelRegion.NORTH_AMERICA else "europe"
    units_region = resolve_units_region(load_units_region(db, user_id), detected)

    # Advisories + the prior day's digest enrich the prompt (both optional).
    route_advisories = None
    adv_path = pack_dir / "route_advisories.json"
    if adv_path.exists():
        try:
            route_advisories = _RouteAdvisoriesManifest.model_validate_json(adv_path.read_text())
        except Exception:
            logger.warning("Could not load advisories for on-demand digest", exc_info=True)
    previous_digest = _load_previous_digest(pack_dir, snapshot.days_out)

    # #392: refuse to narrate a pack whose advisories all came back ungradeable.
    # The pipeline already skips the digest for these and the web hides the
    # Generate button, but the endpoint is reachable directly — and letting it
    # through would overwrite the honest UNAVAILABLE with an LLM GREEN derived
    # from an empty manifest.
    #
    # Only when a manifest exists and graded nothing. A pack with no advisories
    # file at all is the pre-existing NULL-assessment case (advisories are an
    # optional prompt input), and that path keeps working as before.
    from weatherbrief.tasks.advise import advisories_ungradeable

    if advisories_ungradeable(route_advisories):
        raise HTTPException(
            status_code=422,
            detail=(
                "No advisory could be graded for this pack — there is no weather "
                "data to summarise"
            ),
        )

    try:
        target_time = _parse_target_time(briefing_data)
    except (ValueError, KeyError):
        raise HTTPException(status_code=404, detail="Pack data not available for summary generation")

    with generation_slot():
        digest_result = run_llm_digest(
            snapshot=snapshot,
            target_time=target_time,
            pack_dir=pack_dir,
            route_advisories=route_advisories,
            flight_rules=flight_rules,
            previous_digest=previous_digest,
            locale=locale,
            units_region=units_region,
            profile_id=flight.profile_id,
            profile_name=profile_ctx.name,
            guidance_key=guidance_key,
        )

    if digest_result.diagnostic is not None:
        raise HTTPException(status_code=502, detail=digest_result.diagnostic.message)
    if digest_result.path is None:
        raise HTTPException(status_code=500, detail="Summary generation failed")

    # Promote the pack to "has digest" and prefer the digest's assessment.
    # A long-range digest carries an outlook instead of a GREEN/AMBER/RED
    # assessment — mirror the _build_pack_meta branch so the on-demand
    # "Generate" path doesn't AttributeError on LongRangeDigest.
    meta.has_digest = True
    if digest_result.digest is not None:
        if isinstance(digest_result.digest, LongRangeDigest):
            meta.outlook = digest_result.digest.outlook
            meta.outlook_reason = digest_result.digest.outlook_reason
        else:
            meta.assessment = digest_result.digest.assessment
            meta.assessment_reason = digest_result.digest.assessment_reason
    update_pack_meta(db, meta)

    # Log + charge the LLM call (same accounting as the refresh path). get_db
    # commits on success.
    usage = BriefingUsage(
        llm_digest=bool(digest_result.llm_model),
        llm_model=digest_result.llm_model,
        llm_input_tokens=digest_result.llm_input_tokens,
        llm_output_tokens=digest_result.llm_output_tokens,
        llm_cache_read_tokens=digest_result.llm_cache_read_tokens,
        llm_cache_write_tokens=digest_result.llm_cache_write_tokens,
        triggered_by="user",
    )
    pack_size = _measure_pack_size(pack_dir)
    usage_row_id = log_briefing_usage(db, user_id, flight_id, usage, result_size_bytes=pack_size)
    _charge_briefing_cost(db, user_id, usage, pack_size, usage_row_id)

    logger.info("On-demand digest generated for %s @ %s", flight_id, timestamp)
    return _meta_to_response(
        meta, flexibility=flight.flexibility, departure_time=flight.departure_time,
    )


@router.get("/{timestamp}/advisories/altitude-table")
def get_altitude_table(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Return the precomputed altitude table persisted at refresh (#259).

    404 for packs predating the precompute (the client falls back to the POST
    sweep endpoint). No recompute — this is the cheap, cached path the lever
    indexes into.
    """
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    path = pack_dir / "altitude_table.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Altitude table not available")
    return FileResponse(path, media_type="application/json")


@router.post("/{timestamp}/advisories/altitude-table")
def altitude_table(
    flight_id: str,
    timestamp: str,
    request: Request,
    step_ft: int = 2000,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Compute altitude advisory table — sweep altitude-dependent advisories across altitudes."""
    from weatherbrief.tasks.advise import run_altitude_table_from_pack

    if step_ft < 500 or step_ft > 5000:
        raise HTTPException(status_code=422, detail="step_ft must be between 500 and 5000")

    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)

    ra_path = pack_dir / "route_analyses.json"
    if not ra_path.exists():
        raise HTTPException(status_code=404, detail="Route analyses not available")

    # The altitude table sweeps only altitude-dependent advisories, but
    # ifr_feasibility (one of them) folds in both ends' IFR availability (#863),
    # so the nav.db path and the declared approaches go down as on recalc.
    enabled_ids, _enabled_map, user_params, aggregation, adv_models, icing_method, cloud_source, convective_method, recompute_conds, locale, _auto_front_detection, declared_approaches = \
        _load_advisory_profile(db, flight, user_id, request, pack_dir)

    result = run_altitude_table_from_pack(
        pack_dir,
        cruise_altitude_ft=flight.cruise_altitude_ft,
        flight_ceiling_ft=flight.flight_ceiling_ft,
        step_ft=step_ft,
        advisory_models=adv_models,
        enabled_ids=enabled_ids,
        user_params=user_params,
        aggregation=aggregation,
        airport_conditions_recompute=recompute_conds,
        icing_method=icing_method,
        cloud_source=cloud_source,
        convective_method=convective_method,
        corridor_grading=_profile_corridor_grading(db, flight, user_id),
        locale=locale,
        cruise_speed_ias_kt=_resolve_cruise_ias_kt(db, flight),
        equipage=_resolve_equipage(db, flight),
        flight_duration_hours=flight.flight_duration_hours,
        airports_db_path=getattr(request.app.state, "db_path", ""),
        declared_approach_icaos=declared_approaches,
    )

    return result.model_dump()


@router.get("/{timestamp}/elevation")
def get_elevation(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the elevation profile JSON for a pack."""
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    path = pack_dir / "elevation_profile.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Elevation profile not available")
    projected = _elevation_wire_projection(path)
    if projected is not None:
        return projected
    return FileResponse(path, media_type="application/json")


def _elevation_wire_projection(path: Path) -> dict | None:
    """Display-safe elevation JSON when the stored profile has unknown samples.

    Packs since #807 store terrain voids as ``elevation_ft: null``; the web and
    iOS clients decode it as a number, so voids are filled for drawing and
    flagged (``elevation_known``, ``missing_point_count``). ``None`` when the
    profile is complete — the file is then served as-is.
    """
    from weatherbrief.fetch.elevation import display_elevation_profile
    from weatherbrief.models import ElevationProfile

    try:
        profile = ElevationProfile.model_validate_json(path.read_text())
    except (ValueError, OSError):
        return None
    if profile.terrain_complete or not profile.points:
        return None
    return display_elevation_profile(profile)


@router.get("/{timestamp}/bundle")
def get_bundle(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Download a complete pack as a single gzipped JSON bundle for offline use.

    Returns a JSON object keyed by cache endpoint name, gzip-compressed.
    Includes all data files plus pre-computed sounding profiles
    for every (point, model) combination.
    """
    import gzip
    import json

    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)

    bundle: dict[str, object] = {}

    # Fixed endpoints — map cache key to server file (with fallbacks)
    file_map = {
        "advisories": ["route_advisories.json"],
        "snapshot": ["briefing.json", "snapshot.json"],
        "route-analyses": ["route_analyses.json"],
        "elevation": ["elevation_profile.json"],
        "digest": ["digest.json"],
        "altitude-table": ["altitude_table.json"],
    }
    for endpoint, filenames in file_map.items():
        for filename in filenames:
            path = pack_dir / filename
            if path.exists():
                projected = (
                    _elevation_wire_projection(path) if endpoint == "elevation" else None
                )
                bundle[endpoint] = projected if projected is not None else json.loads(path.read_text())
                break

    # Same live overlay as GET .../snapshot, so a download carries the newest
    # observations at download time (#637).
    if isinstance(bundle.get("snapshot"), dict):
        from weatherbrief.tasks.live_layer import live_for_pack, overlay_live, sharing_for_viewer

        layer = live_for_pack(pack_dir)
        if layer is not None:
            owner = _load_flight_or_404(db, flight_id, viewer_id=user_id)
            sharing = sharing_for_viewer(owner.user_id, user_id, owner.position_sharing)
            bundle["snapshot"] = json.loads(
                json.dumps(overlay_live(bundle["snapshot"], layer, sharing), default=str)
            )

    # Model agreement for the compare view over the default model set (all of
    # route_analyses.models, what the phones request when no model chip is
    # unticked), so compare draws offline (#1046). Same cached builder as
    # GET .../compare-agreement with no models, so the two answers are equal.
    # A failure leaves the key out: clients treat it as an old bundle.
    ra_path = pack_dir / "route_analyses.json"
    if "route-analyses" in bundle and ra_path.exists():
        try:
            bundle["compare-agreement"] = _compare_agreement_cached(ra_path, ())
        except (ValueError, TypeError, AttributeError, KeyError, OSError):
            logger.error(
                "bundle compare-agreement failed for %s/%s", flight_id, timestamp, exc_info=True
            )

    # Point-inspector rows (#963) for the phones' full-screen view, so the
    # inspector reads offline too. Observed rows come from the snapshot just
    # overlaid above. A failure leaves the key out: clients fall back to the
    # chip readout, as for an old bundle.
    try:
        from weatherbrief.storage.inspector_rows import load_inspector_rows

        snap = bundle.get("snapshot")
        rows = load_inspector_rows(pack_dir, snap if isinstance(snap, dict) else None)
        if rows is not None:
            bundle["inspector-rows"] = rows
    except (ValueError, TypeError, AttributeError, KeyError, OSError):
        logger.error("bundle inspector-rows failed for %s/%s", flight_id, timestamp, exc_info=True)

    # Sounding profiles for every (point, model) combination. Prefer the
    # gzipped sidecar written at refresh time (no MetPy recompute → the slow
    # "Preparing…" phase vanishes); fall back to building them on the fly for
    # packs that predate the sidecar.
    sidecar = read_sounding_sidecar(pack_dir)
    if sidecar is not None:
        bundle.update(sidecar)
    else:
        ra_data = bundle.get("route-analyses")
        cs_path = pack_dir / "cross_section.json"
        if ra_data and cs_path.exists():
            cs_data = json.loads(cs_path.read_text())
            bundle.update(build_sounding_sidecar(ra_data, cs_data))

    payload = json.dumps(bundle, separators=(",", ":")).encode()
    compressed = gzip.compress(payload)

    # X-Uncompressed-Length lets the client show accurate download progress:
    # Content-Length is the compressed size, but URLSession transparently
    # decompresses, so the client counts decompressed bytes against this total.
    return Response(
        content=compressed,
        media_type="application/json",
        headers={
            "Content-Encoding": "gzip",
            "X-Uncompressed-Length": str(len(payload)),
        },
    )


@router.get("/{timestamp}/skewt/route/{point_index}/{model}")
def get_route_skewt(
    flight_id: str, timestamp: str, point_index: int, model: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get an on-demand Skew-T for a route point.

    Generates and caches the PNG on first request.
    """
    model = _validate_model(model)
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)

    # Cache path
    cache_dir = pack_dir / "skewt" / "route"
    cache_path = cache_dir / f"pt{point_index:02d}_{model}.png"
    if cache_path.exists():
        return FileResponse(cache_path, media_type="image/png")

    # Rate limit only uncached (expensive) generations
    plot_limiter.check(user_id)

    # Load route analyses to get the interpolated time
    import json
    ra_path = pack_dir / "route_analyses.json"
    if not ra_path.exists():
        raise HTTPException(status_code=404, detail="Route analyses not available")

    ra_data = json.loads(ra_path.read_text())
    analyses = ra_data.get("analyses", [])
    point_data = next((a for a in analyses if a["point_index"] == point_index), None)
    if point_data is None:
        raise HTTPException(status_code=404, detail=f"Point index {point_index} not found")

    # Load cross-section to get forecast data
    cs_path = pack_dir / "cross_section.json"
    if not cs_path.exists():
        raise HTTPException(status_code=404, detail="Cross-section data not available")

    cs_data = json.loads(cs_path.read_text())
    cross_sections = cs_data.get("cross_sections", [])
    cs_match = next((cs for cs in cross_sections if cs["model"] == model), None)
    if cs_match is None:
        raise HTTPException(status_code=404, detail=f"Model {model} not found in cross-section")

    if point_index >= len(cs_match["point_forecasts"]):
        raise HTTPException(status_code=404, detail=f"Point index {point_index} out of range")

    # Find closest forecast hour to the interpolated time
    from weatherbrief.models import WaypointForecast
    wf = WaypointForecast.model_validate(cs_match["point_forecasts"][point_index])
    interp_time_str = point_data["interpolated_time"]
    interp_time = datetime.fromisoformat(interp_time_str)
    hourly = wf.at_time(interp_time)
    if not hourly or not hourly.pressure_levels:
        raise HTTPException(status_code=404, detail="No forecast data at this point/time")

    # Extract analysis data for enhanced overlays
    from weatherbrief.models.analysis import SoundingAnalysis
    sa = None
    sounding_data = point_data.get("sounding", {}).get(model)
    if sounding_data:
        try:
            sa = SoundingAnalysis.model_validate(sounding_data)
        except Exception:
            pass
    cruise_altitude_ft = ra_data.get("cruise_altitude_ft")

    # Generate Skew-T
    with generation_slot():
        try:
            from weatherbrief.digest.skewt import generate_skewt
            dist = point_data.get("distance_from_origin_nm")
            total = ra_data.get("total_distance_nm")
            dist_label = f"{dist:.0f}nm/{total:.0f}nm" if dist is not None and total else None
            icao = point_data.get("waypoint_icao")
            label = f"{icao} ({dist_label})" if icao and dist_label else icao or dist_label or f"pt{point_index:02d}"
            generate_skewt(hourly, label, model, cache_path,
                           analysis=sa, cruise_altitude_ft=cruise_altitude_ft)
        except Exception as exc:
            logger.warning("Route Skew-T generation failed: %s", exc, exc_info=True)
            raise HTTPException(status_code=500, detail=f"Skew-T generation failed: {exc}" if is_dev_mode() else "Skew-T generation failed")

    return FileResponse(cache_path, media_type="image/png")


@router.get("/{timestamp}/sounding-profile/{point_index}/{model}")
def get_sounding_profile(
    flight_id: str, timestamp: str, point_index: int, model: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get raw sounding profile data (T, Td, wind at pressure levels) for a route point.

    Used by iOS app for client-side Skew-T rendering.
    """
    import json

    model = _validate_model(model)
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)

    # Sidecar first: route_analyses.json and the ~17 MB cross_section.json are
    # only needed to recompute on a sidecar miss. Parsing them on every call
    # made a scrub burst (one request per route point) GIL-bound for seconds
    # each, holding pooled DB connections until the pool ran out (11-26 06:17Z).
    result = sidecar_sounding_profile(pack_dir, point_index, model)
    if result is not None:
        return result

    ra_path = pack_dir / "route_analyses.json"
    if not ra_path.exists():
        raise HTTPException(status_code=404, detail="Route analyses not available")
    ra_data = json.loads(ra_path.read_text())
    cs_path = pack_dir / "cross_section.json"
    cs_data = json.loads(cs_path.read_text()) if cs_path.exists() else {}

    result = load_or_build_sounding_profile(pack_dir, ra_data, cs_data, point_index, model)
    if result is None:
        raise HTTPException(status_code=404, detail=f"No sounding data for point {point_index}/{model}")
    return result


@router.get("/{timestamp}/hodograph/route/{point_index}/{model}")
def get_route_hodograph(
    flight_id: str, timestamp: str, point_index: int, model: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get an on-demand hodograph for a route point.

    Generates and caches the PNG on first request.
    """
    model = _validate_model(model)
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)

    # Cache path
    cache_dir = pack_dir / "skewt" / "route"
    cache_path = cache_dir / f"pt{point_index:02d}_{model}_hodo.png"
    if cache_path.exists():
        return FileResponse(cache_path, media_type="image/png")

    # Rate limit only uncached (expensive) generations
    plot_limiter.check(user_id)

    # Load route analyses to get the interpolated time
    import json
    ra_path = pack_dir / "route_analyses.json"
    if not ra_path.exists():
        raise HTTPException(status_code=404, detail="Route analyses not available")

    ra_data = json.loads(ra_path.read_text())
    analyses = ra_data.get("analyses", [])
    point_data = next((a for a in analyses if a["point_index"] == point_index), None)
    if point_data is None:
        raise HTTPException(status_code=404, detail=f"Point index {point_index} not found")

    # Load cross-section to get forecast data
    cs_path = pack_dir / "cross_section.json"
    if not cs_path.exists():
        raise HTTPException(status_code=404, detail="Cross-section data not available")

    cs_data = json.loads(cs_path.read_text())
    cross_sections = cs_data.get("cross_sections", [])
    cs_match = next((cs for cs in cross_sections if cs["model"] == model), None)
    if cs_match is None:
        raise HTTPException(status_code=404, detail=f"Model {model} not found in cross-section")

    if point_index >= len(cs_match["point_forecasts"]):
        raise HTTPException(status_code=404, detail=f"Point index {point_index} out of range")

    # Find closest forecast hour to the interpolated time
    from weatherbrief.models import WaypointForecast
    wf = WaypointForecast.model_validate(cs_match["point_forecasts"][point_index])
    interp_time_str = point_data["interpolated_time"]
    interp_time = datetime.fromisoformat(interp_time_str)
    hourly = wf.at_time(interp_time)
    if not hourly or not hourly.pressure_levels:
        raise HTTPException(status_code=404, detail="No forecast data at this point/time")

    # Generate hodograph
    with generation_slot():
        try:
            from weatherbrief.digest.skewt import generate_hodograph
            dist = point_data.get("distance_from_origin_nm")
            total = ra_data.get("total_distance_nm")
            dist_label = f"{dist:.0f}nm/{total:.0f}nm" if dist is not None and total else None
            icao = point_data.get("waypoint_icao")
            label = f"{icao} ({dist_label})" if icao and dist_label else icao or dist_label or f"pt{point_index:02d}"
            generate_hodograph(hourly, label, model, cache_path)
        except Exception as exc:
            logger.warning("Route hodograph generation failed: %s", exc, exc_info=True)
            raise HTTPException(status_code=500, detail=f"Hodograph generation failed: {exc}" if is_dev_mode() else "Hodograph generation failed")

    return FileResponse(cache_path, media_type="image/png")


@router.get("/{timestamp}/digest")
def get_digest(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the LLM digest markdown for a pack."""
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    digest_path = pack_dir / "digest.md"
    if not digest_path.exists():
        raise HTTPException(status_code=404, detail="Digest not available")
    return FileResponse(digest_path, media_type="text/markdown")


@router.get("/{timestamp}/digest/json")
def get_digest_json(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the structured LLM digest as JSON."""
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    json_path = pack_dir / "digest.json"
    if not json_path.exists():
        raise HTTPException(status_code=404, detail="Structured digest not available")
    return FileResponse(json_path, media_type="application/json")


@router.get("/{timestamp}/digest/context")
def get_digest_context(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the exact plain-text context that was fed to the LLM digest.

    This is ``digest_context.txt`` — the byte-faithful input the digest LLM
    saw (every advisory, route stats, raw DWD overview). Written per pack at
    digest time (``tasks/outputs.py``); 404 for older packs that predate it
    or when the digest was not generated.
    """
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    ctx_path = pack_dir / "digest_context.txt"
    if not ctx_path.exists():
        raise HTTPException(status_code=404, detail="Digest context not available")
    return FileResponse(ctx_path, media_type="text/plain")


@router.get("/{timestamp}/dwd-chart/{chart_id}")
def get_dwd_chart(
    flight_id: str,
    timestamp: str,
    chart_id: str,
    w: int | None = Query(None, description="Downscaled width; only the analysis at 1600"),
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Serve a DWD surface chart PNG for this pack.

    Looks up the bytes in the shared ``DATA_DIR/dwd_charts/<run_cycle>/``
    cache. Returns 410 (Gone) when the cache has been evicted — the
    frontend renders an "unavailable" placeholder for that chart.

    ``?w=1600`` on the analysis serves its downscaled copy (#799) — the full
    chart is 4389 px / ~4.8 MB, which is what iOS asks to avoid. No other
    width or chart is offered (400).

    Auth: any authenticated user can view (matches dwd-overview).
    """
    from weatherbrief.api._chart_serving import SOURCES, serve_chart_bytes, serve_small_dwd_analysis

    # Auth + flight/pack existence check. We don't need the pack_dir
    # itself — chart bytes live in the shared cache, not the pack — so
    # avoid _get_pack_dir's requirement that the artifact directory exist.
    _load_flight_or_404(db, flight_id, viewer_id=user_id)
    meta = _load_pack_meta_or_404(db, flight_id, timestamp)

    if not meta.dwd_charts_run_cycle:
        raise HTTPException(
            status_code=404, detail="DWD charts not available for this pack",
        )

    data_dir = paths.data_dir()
    if w is not None:
        return serve_small_dwd_analysis(data_dir, meta.dwd_charts_run_cycle, chart_id, w)
    return serve_chart_bytes(
        data_dir, SOURCES["dwd"], meta.dwd_charts_run_cycle, chart_id, immutable=False,
    )


@router.get("/{timestamp}/dwd-chart-overlay")
def get_dwd_chart_overlay(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Compute the route-overlay JSON for the DWD chart section.

    Pre-projects each waypoint into native pixel coordinates for both
    chart types (analysis 4389×3114 and icon 800×653). Frontend renders
    these as an SVG polyline with markers, scaling via SVG ``viewBox``.

    Computed on-demand from the briefing snapshot — projection is cheap
    (sub-ms per waypoint) and this avoids a per-pack file artifact, so
    the overlay works for packs created before this feature shipped.
    Falls back to live waypoint resolution when ``briefing.json`` is
    missing (very old / partial packs).
    """
    from weatherbrief.fetch.dwd_charts import build_route_overlay

    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)

    waypoints = _pack_waypoints(pack_dir)

    if not waypoints:
        # No briefing.json or no waypoints in it — pack predates the
        # split-storage era. Section will just render without the overlay.
        raise HTTPException(
            status_code=404, detail="No waypoints available for overlay",
        )

    overlay = build_route_overlay(waypoints)
    return JSONResponse(
        content=overlay,
        headers={"Cache-Control": "public, max-age=3600"},
    )


def _metoffice_public() -> bool:
    """Env-flag: is the Met Office source released to non-admin users yet?"""
    from weatherbrief.fetch.metoffice_charts import public_enabled
    return public_enabled()


def _metoffice_charts_allowed(request: Request, db: Session) -> bool:
    """Gate: Met Office charts are admin-only until ``METOFFICE_CHARTS_PUBLIC=1``.

    Returns True if the public flag is set, or the caller is an admin (dev
    mode counts as admin). The caller must already be authenticated.
    """
    from weatherbrief.api._chart_serving import metoffice_charts_allowed

    return metoffice_charts_allowed(request, db)


@router.get("/{timestamp}/metoffice-chart/{chart_id}")
def get_metoffice_chart(
    flight_id: str,
    timestamp: str,
    chart_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Serve a Met Office surface-pressure chart GIF for this pack.

    Mirror of :func:`get_dwd_chart` against the
    ``DATA_DIR/metoffice_charts/<run_cycle>/`` cache. Gated to admins until
    ``METOFFICE_CHARTS_PUBLIC=1`` (Met Office reuse authorisation pending).
    Returns 410 (Gone) when the cache has been evicted.
    """
    from weatherbrief.api._chart_serving import SOURCES, serve_chart_bytes

    if not _metoffice_charts_allowed(request, db):
        raise HTTPException(status_code=403, detail="Met Office charts not available")

    _load_flight_or_404(db, flight_id, viewer_id=user_id)
    meta = _load_pack_meta_or_404(db, flight_id, timestamp)

    if not meta.metoffice_charts_run_cycle:
        raise HTTPException(
            status_code=404, detail="Met Office charts not available for this pack",
        )

    data_dir = paths.data_dir()
    return serve_chart_bytes(
        data_dir, SOURCES["metoffice"], meta.metoffice_charts_run_cycle, chart_id,
        immutable=False,
    )


@router.get("/{timestamp}/metoffice-chart-overlay")
def get_metoffice_chart_overlay(
    flight_id: str,
    timestamp: str,
    request: Request,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Compute the route-overlay JSON for the Met Office chart section.

    Mirror of :func:`get_dwd_chart_overlay`. Returns ``{}`` (200) when the
    chart isn't calibrated, so the frontend renders the chart without an
    overlay rather than erroring. Same admin/flag gate as the chart bytes.
    """
    from weatherbrief.fetch.metoffice_charts import build_route_overlay

    if not _metoffice_charts_allowed(request, db):
        raise HTTPException(status_code=403, detail="Met Office charts not available")

    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)

    waypoints = _pack_waypoints(pack_dir)

    if not waypoints:
        raise HTTPException(
            status_code=404, detail="No waypoints available for overlay",
        )

    overlay = build_route_overlay(waypoints)
    return JSONResponse(
        content=overlay,
        headers={"Cache-Control": "public, max-age=3600"},
    )


def _pack_waypoints(pack_dir) -> list[tuple[str, float, float]]:
    """Waypoints from the pack's briefing.json, or [] if unreadable."""
    briefing_path = pack_dir / "briefing.json"
    if not briefing_path.exists():
        return []
    out: list[tuple[str, float, float]] = []
    try:
        data = json_mod.loads(briefing_path.read_text())
        for wp in (data.get("route") or {}).get("waypoints") or []:
            if "icao" in wp and "lat" in wp and "lon" in wp:
                out.append((wp["icao"], float(wp["lat"]), float(wp["lon"])))
    except (json_mod.JSONDecodeError, OSError, TypeError, ValueError):
        logger.warning("Failed to parse briefing.json for waypoints", exc_info=True)
    return out


def _meteofrance_licence_allows_pack(pack_dir) -> bool:
    """Re-check the French-airspace licence at serve time, from the pack route.

    The pipeline already applied this gate when it chose the validities, so a
    pack for a non-French route stores no zone cycles and 404s before reaching
    here. This is the second lock: the licence governs *redistribution*, so it
    is worth enforcing where the bytes actually leave the server, not only
    where they were selected. Fails closed on an unreadable route.
    """
    from weatherbrief.fetch.meteofrance_charts import route_licence_allows
    from weatherbrief.models import RouteConfig, Waypoint

    waypoints = _pack_waypoints(pack_dir)
    if len(waypoints) < 2:
        return False
    route = RouteConfig(
        name="licence-check",
        waypoints=[Waypoint(icao=i, name=i, lat=la, lon=lo) for i, la, lo in waypoints],
    )
    return route_licence_allows(route)


@router.get("/{timestamp}/meteofrance-chart/{run_cycle}/{zone}")
def get_meteofrance_chart(
    flight_id: str,
    timestamp: str,
    run_cycle: str,
    zone: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Serve a Météo-France TEMSI chart PNG for this pack.

    Addressed by ``(run_cycle, zone)`` rather than a forecast offset, because
    AEROWEB keys charts by absolute valid time: ``run_cycle`` IS the validity
    and ``zone`` is ``france`` (SFC-FL150) or ``euroc`` (FL100-FL450).

    The pair must be one this pack actually offers. That is not just input
    validation — the offered set is what the licence and horizon checks were
    applied to, so honouring an arbitrary cached validity would serve bytes
    those checks never saw.

    404 when this pack has no TEMSI: no access code, route outside French
    airspace, or — the common case — the briefing was built more than a few
    hours before departure, since TEMSI only runs ~3h ahead.
    """
    from weatherbrief.api._chart_serving import SOURCES, serve_chart_bytes

    _load_flight_or_404(db, flight_id, viewer_id=user_id)
    meta = _load_pack_meta_or_404(db, flight_id, timestamp)

    offered = {
        (o.get("zone"), o.get("run_cycle"))
        for o in (meta.meteofrance_charts_options or [])
    }
    if (zone, run_cycle) not in offered:
        raise HTTPException(
            status_code=404,
            detail="Météo-France TEMSI not available for this pack",
        )

    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)
    if not _meteofrance_licence_allows_pack(pack_dir):
        raise HTTPException(
            status_code=404,
            detail="Météo-France TEMSI not available for this pack",
        )

    data_dir = paths.data_dir()
    return serve_chart_bytes(
        data_dir, SOURCES["meteofrance"], run_cycle, zone, immutable=False,
    )


@router.get("/{timestamp}/meteofrance-chart-overlay")
def get_meteofrance_chart_overlay(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Route-overlay JSON for the TEMSI section, keyed by zone.

    Mirror of :func:`get_dwd_chart_overlay`, with the same French-airspace
    gate as the bytes — the overlay reveals the route's geometry against a
    licensed chart, so it travels with it.
    """
    from weatherbrief.fetch.meteofrance_charts import build_route_overlay

    meta = _load_pack_meta_or_404(db, flight_id, timestamp)
    if not meta.meteofrance_charts_options:
        raise HTTPException(
            status_code=404,
            detail="Météo-France TEMSI not available for this pack",
        )

    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)
    if not _meteofrance_licence_allows_pack(pack_dir):
        raise HTTPException(
            status_code=404,
            detail="Météo-France TEMSI not available for this pack",
        )

    waypoints = _pack_waypoints(pack_dir)
    if not waypoints:
        raise HTTPException(
            status_code=404, detail="No waypoints available for overlay",
        )

    return JSONResponse(
        content=build_route_overlay(waypoints),
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.get("/{timestamp}/dwd-overview")
def get_dwd_overview(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Get the translated DWD synoptic overview for this pack."""
    pack_dir = _get_pack_dir_released(db, flight_id, timestamp, viewer_id=user_id)
    path = pack_dir / "dwd_overview.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="DWD overview not available")
    return FileResponse(path, media_type="application/json")


@router.get("/{timestamp}/report.html")
def get_report_html(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """View a self-contained HTML briefing report. Any authenticated user can view."""
    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)
    meta = _load_pack_meta_or_404(db, flight_id, timestamp)

    from weatherbrief.report.render import render_html
    from weatherbrief.tasks.live_layer import sharing_for_viewer

    html = render_html(pack_dir, flight, meta, position_sharing=sharing_for_viewer(
        flight.user_id, user_id, flight.position_sharing,
    ))
    return HTMLResponse(content=html)


@router.get("/{timestamp}/report.pdf")
def get_report_pdf(
    flight_id: str,
    timestamp: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Download a PDF briefing report. Any authenticated user can view."""
    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)
    meta = _load_pack_meta_or_404(db, flight_id, timestamp)

    pdf_limiter.check(user_id)

    from weatherbrief.report.render import render_pdf

    import re

    from weatherbrief.tasks.live_layer import sharing_for_viewer

    with generation_slot():
        pdf_bytes = render_pdf(pack_dir, flight, meta, position_sharing=sharing_for_viewer(
            flight.user_id, user_id, flight.position_sharing,
        ))
    route_slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", flight.route_name or "-".join(flight.waypoints))[:80]
    filename = f"briefing_{route_slug}_{flight.target_date}_d{meta.days_out}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/{timestamp}/email")
def send_email(
    flight_id: str,
    timestamp: str,
    request: Request,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Send briefing email to the current user. Any authenticated user can send."""
    from weatherbrief.api.limits import is_exempt
    from weatherbrief.api.throttle import email_burst_limiter, email_daily_limiter

    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)
    meta = _load_pack_meta_or_404(db, flight_id, timestamp)
    if not is_exempt(db, user_id):
        email_burst_limiter.check(user_id)
        email_daily_limiter.check(user_id)

    from weatherbrief.db.models import UserRow
    from weatherbrief.notify.email import send_briefing_email

    # Build base URL for briefing link in email
    base_url = str(request.base_url).rstrip("/")
    if not is_dev_mode():
        base_url = base_url.replace("http://", "https://")

    try:
        user = db.query(UserRow).filter(UserRow.id == user_id).first()
        if not user or not user.email:
            raise HTTPException(
                status_code=400,
                detail="No email address on file. Update your profile to send emails.",
            )
        recipients = [user.email]
        from weatherbrief.notify.dispatch import (
            flight_day_email_applies,
            send_flight_day_email_on_request,
        )

        if flight_day_email_applies(flight, meta):
            # Flight day: the same observed-first email the T-2h brief sends
            # (#753), so pressing Email while watching gets that brief.
            send_flight_day_email_on_request(
                db, flight, meta, pack_dir,
                recipients=recipients, recipient_user_id=user_id, base_url=base_url,
            )
        else:
            send_briefing_email(recipients, flight, meta, pack_dir, base_url=base_url)
        return {"status": "sent", "recipients": recipients}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error("Email send failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Email send failed: {exc}" if is_dev_mode() else "Email send failed")


# --- Helpers ---


def _load_pack_meta_or_404(db: Session, flight_id: str, timestamp: str) -> BriefingPackMeta:
    """Load pack metadata or raise 404."""
    try:
        return load_pack_meta(db, flight_id, timestamp)
    except KeyError:
        raise HTTPException(status_code=404, detail="Pack not found")


def _get_pack_dir_released(
    db: Session, flight_id: str, timestamp: str, *, viewer_id: str | None = None,
) -> Path:
    """:func:`_get_pack_dir`, then return the pooled DB connection.

    For read-only GET handlers whose only DB use is this lookup and which then
    read pack files from disk. ``get_db`` holds its connection until the handler
    returns, so a slow file read (big JSON parse, PNG render) would otherwise
    pin one of the pool's 15 connections for its whole duration — a burst of
    such requests then starves every other endpoint (11-26 06:17Z incident).
    ``get_db``'s own commit/close afterwards are no-ops on the closed session.
    Don't use it in a handler that touches ``db`` or an ORM object afterwards.
    """
    pack_dir = _get_pack_dir(db, flight_id, timestamp, viewer_id=viewer_id)
    db.close()
    return pack_dir


def _get_pack_dir(db: Session, flight_id: str, timestamp: str, *, viewer_id: str | None = None):
    """Resolve the pack directory for any flight.

    Uses the stored artifact_path from the DB (authoritative), falling back
    to reconstructing the path from user_id/flight_id/timestamp if needed.
    """
    _load_flight_or_404(db, flight_id, viewer_id=viewer_id)
    # Prefer the stored artifact_path — it always matches the real directory.
    try:
        meta = load_pack_meta(db, flight_id, timestamp)
        if meta.artifact_path:
            p = Path(meta.artifact_path)
            if p.exists():
                return p
    except KeyError:
        pass
    # Fallback: reconstruct (works for new packs where timestamp has full precision)
    flight = _load_flight_or_404(db, flight_id, viewer_id=viewer_id)
    pack_path = pack_dir_for(flight.user_id, flight_id, timestamp)
    if not pack_path.exists():
        raise HTTPException(status_code=404, detail="Pack not found")
    return pack_path




# ---------------------------------------------------------------------------
# Live observation layer (#637)
# ---------------------------------------------------------------------------

live_router = APIRouter(prefix="/flights", tags=["live"])


@live_router.get("/{flight_id}/live/summary")
def get_live_summary(
    flight_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
    pack_timestamp: str | None = None,
) -> dict:
    """The compact live block agents get with a briefing (#641).

    ``live_layer.live_summary`` for the flight's latest pack, or for
    ``pack_timestamp`` when given — the MCP server passes the pack it already
    resolved, so ``live.digest_written_at`` matches the digest the agent reads.
    The ChatGPT action calls the helper in-process. ``live`` is null when
    nothing live exists for that pack.
    """
    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    audit_pack_access(user_id, flight_id, "get_live_summary", request)
    if pack_timestamp:
        pack_ts = pack_timestamp
    else:
        packs = list_packs(db, flight_id)
        if not packs:
            raise HTTPException(status_code=404, detail="No packs yet for this flight")
        pack_ts = ensure_utc(packs[0].fetch_timestamp).isoformat()

    from weatherbrief.tasks.live_layer import live_summary, sharing_for_viewer

    # Same pack-dir resolution as the ChatGPT action, so both agents read the
    # same layer.
    try:
        pack_dir = _get_pack_dir(db, flight_id, pack_ts, viewer_id=user_id)
    except HTTPException as e:
        logger.warning("Live summary: pack %s of flight %s unresolved (%s)", pack_ts, flight_id, e.detail)
        pack_dir = None
    live = live_summary(pack_dir, position_sharing=sharing_for_viewer(
        flight.user_id, user_id, flight.position_sharing,
    ))
    if live is not None:
        from weatherbrief.tasks.live_timing import record_delivery_for_pack

        # The MCP server is this endpoint's caller: an agent delivery (#751).
        record_delivery_for_pack(db, flight_id=flight_id, user_id=user_id, platform="agent",
                                 pack_dir=pack_dir)
    return {"flight_id": flight_id, "pack_timestamp": pack_ts, "live": live}


@live_router.get("/{flight_id}/live", response_model=LiveLayerResponse)
def get_live_layer(
    flight_id: str,
    request: Request,
    source: Literal["push"] | None = Query(default=None),
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """The newest observations for the flight's latest pack.

    Display data (route METAR/TAF, SIGMETs, observed radar/lightning/tops),
    each with its own ``*_updated_at``, plus the significant changes since the
    briefing. Readable by anyone who can view the flight; cheap — no fetch,
    just the stored layer. When nothing live exists for the latest pack yet,
    every block is null and clients keep the pack's own observations.

    ``?source=push`` marks the fetch a live-alert push tap made (#754): one
    ``LIVE_PUSH_OPENED`` log line, so opens can be counted against pushes.
    """
    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    audit_pack_access(user_id, flight_id, "get_live", request)
    if source == "push":
        logger.info("LIVE_PUSH_OPENED flight=%s user=%s", flight_id, user_id)
    packs = list_packs(db, flight_id)
    if not packs:
        raise HTTPException(status_code=404, detail="No packs yet for this flight")
    latest = packs[0]
    pack_ts = ensure_utc(latest.fetch_timestamp).isoformat()

    from weatherbrief.storage.flights import _resolve_artifact_path
    from weatherbrief.tasks.live_layer import live_for_pack, redact_live, sharing_for_viewer
    from weatherbrief.tasks.live_trail import trails_for_pack

    layer = None
    if latest.artifact_path:
        pack_dir = _resolve_artifact_path(latest.artifact_path)
        layer = live_for_pack(pack_dir)
    if layer is None:
        return LiveLayerResponse(flight_id=flight_id, pack_timestamp=pack_ts)

    from weatherbrief.api.client_info import request_client
    from weatherbrief.tasks.live_timing import platform_of, record_delivery

    # The device hop (#751): one row per new version this client receives.
    record_delivery(db, flight_id=flight_id, user_id=user_id,
                    platform=platform_of(request_client(request)[0]), served=layer.live_updated_at)
    # Trails are computed here, at read time, from the history (#669):
    # live.json is written before the history, so a stored trail would lag.
    # A viewer who is not the owner (a shared link, a follower) gets the
    # progress the owner shares (#760); the share pages read this endpoint.
    return redact_live(LiveLayerResponse(
        flight_id=flight_id,
        pack_timestamp=pack_ts,
        live_updated_at=layer.live_updated_at,
        highlight_updated_at=layer.highlight_updated_at,
        route_observations=layer.route_observations,
        observations_updated_at=layer.observations_updated_at,
        route_sigmets=layer.route_sigmets,
        sigmets_updated_at=layer.sigmets_updated_at,
        observed_conditions=layer.observed_conditions,
        observed_updated_at=layer.observed_updated_at,
        storms=layer.storms,
        # The highlight's gate state (#706) is the server's regeneration
        # baseline, uncapped over the route: no client reads it.
        glance=(layer.glance.model_copy(update={"highlight": layer.glance.highlight.model_copy(update={"gate": None})})
                if layer.glance and layer.glance.highlight else layer.glance),
        ribbon=layer.ribbon,
        progress=layer.progress,
        changes=trails_for_pack(pack_dir, layer.changes),
        last_refresh_delta=layer.last_refresh_delta,
    ), sharing_for_viewer(flight.user_id, user_id, flight.position_sharing))


class LiveProgressRequest(BaseModel):
    """``POST /flights/{id}/live/progress`` (#760)."""

    event: Literal["takeoff", "landed"]
    # When it happened; now when omitted. Ignored with ``clear``.
    at: datetime | None = None
    # Withdraw the entry of this kind (a mistaken press): back to the plan.
    clear: bool = False


class LiveProgressResult(BaseModel):
    flight_id: str
    # The progress the next tick will use, as of now (owner view).
    progress: LiveProgress | None = None


#: A take-off / landing time may run ahead of the server clock by this much
#: (a phone clock a little fast); beyond it, an entry is in the future.
_PROGRESS_CLOCK_SKEW = timedelta(minutes=5)


@live_router.post("/{flight_id}/live/progress", response_model=LiveProgressResult)
def post_live_progress(
    flight_id: str,
    req: LiveProgressRequest,
    request: Request,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Record the pilot's take-off or landing (#760), owner only.

    Appended to the flight's live history; a later entry of the same kind
    replaces the earlier one, ``clear`` withdraws it. No refetch and no
    recompute: the next live tick (10 min) measures everything from it. The
    response is the progress the tick will use, so the client can confirm.

    A take-off is accepted from the start of the live window to
    ``MAX_TAKEOFF_DELAY_H`` after the planned departure (the latest pack's);
    a landing must come after the (effective) departure, and a take-off edit
    or clear may not leave a recorded landing before it. Neither may be in
    the future. 409 when the latest pack cannot be read (nothing written).
    """
    from weatherbrief.analysis.flight_progress import FlightProgress, ProgressEvent
    from weatherbrief.models.analysis import RouteConfig
    from weatherbrief.storage.flights import _resolve_artifact_path
    from weatherbrief.tasks.artifacts import load_briefing
    from weatherbrief.tasks.live_layer import (
        flight_dir_for_pack,
        progress_block,
        record_progress_event,
    )
    from weatherbrief.tasks.live_tick import MAX_TAKEOFF_DELAY_H, live_window_hours

    _load_owned_flight(db, flight_id, user_id)  # authz: owner only
    audit_pack_access(user_id, flight_id, "post_live_progress", request)
    packs = list_packs(db, flight_id)
    if not packs or not packs[0].artifact_path:
        raise HTTPException(status_code=404, detail="No packs yet for this flight")
    pack_dir = Path(_resolve_artifact_path(packs[0].artifact_path))
    flight_dir = flight_dir_for_pack(pack_dir)

    # One planned departure for the checks, the response and the next tick:
    # the latest pack's, which is what the tick measures from (the flight's
    # own departure can have been edited since). Read before anything is
    # written, so an unreadable pack refuses the entry instead of storing it
    # with no confirmation.
    try:
        briefing = load_briefing(pack_dir) or {}
        route = RouteConfig.model_validate(briefing["route"])
        planned = _parse_target_time(briefing)
    except Exception:
        logger.warning("Live progress: latest pack of %s unreadable", flight_id, exc_info=True)
        raise HTTPException(status_code=409, detail="The flight's latest briefing cannot be read; refresh it first")

    now = datetime.now(timezone.utc)
    at = None if req.clear else ensure_utc(req.at) if req.at is not None else now
    event = ProgressEvent(kind=req.event, at=at, recorded_at=now)
    before_h, _ = live_window_hours()

    def check(events):
        """The entry against what is already recorded; runs under the
        flight's lock, so a concurrent post cannot slip past it."""
        before = FlightProgress.from_route(route, planned, now, events)
        after = FlightProgress.from_route(route, planned, now, (*events, event))
        if at is not None:
            if at > now + _PROGRESS_CLOCK_SKEW:
                raise HTTPException(status_code=422, detail=f"{req.event} time is in the future")
            if req.event == "takeoff" and not (
                planned - timedelta(hours=before_h) <= at <= planned + timedelta(hours=MAX_TAKEOFF_DELAY_H)
            ):
                raise HTTPException(
                    status_code=422,
                    detail=(f"take-off must be within {before_h:g} h before to {MAX_TAKEOFF_DELAY_H:g} h "
                            "after the planned departure; change the flight's departure time instead"),
                )
            if req.event == "landed" and after.landed_at is None:
                raise HTTPException(
                    status_code=422,
                    detail="landing must be after the departure (record the take-off first)",
                )
        if req.event == "takeoff" and before.landed_at is not None and after.landed_at is None:
            # The recorded landing would no longer follow the departure and
            # would silently stop counting: make the pilot fix it first.
            raise HTTPException(
                status_code=422,
                detail="this take-off would come after the recorded landing; correct or clear the landing first",
            )
        return after

    try:
        after = record_progress_event(flight_dir, event, check=check)
    except OSError:
        logger.exception("Live progress write failed for flight %s", flight_id)
        raise HTTPException(status_code=500, detail="Could not record the entry")
    logger.info("LIVE_PROGRESS flight=%s event=%s at=%s clear=%s", flight_id, req.event,
                at.isoformat() if at else None, req.clear)
    return LiveProgressResult(flight_id=flight_id, progress=progress_block(after))


class LivePositionFix(BaseModel):
    """One GPS fix from the app (#761). ``along_nm`` / ``cross_track_nm`` are
    the device's own projection: kept as a cross-check, never used."""

    # NaN / Infinity would be written to the history (and is not valid JSON).
    model_config = ConfigDict(allow_inf_nan=False)

    at: datetime
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    # Bounded to what a GA aircraft (or a phone in one) can show.
    alt_ft: float | None = Field(default=None, ge=-2000, le=60000)
    # Null when the device has no valid speed / course.
    gs_kt: float | None = Field(default=None, ge=0, le=600)
    track_deg: float | None = Field(default=None, ge=0, le=360)
    h_accuracy_m: float = Field(ge=0, le=100000)
    along_nm: float | None = None
    cross_track_nm: float | None = None


class LivePositionRequest(BaseModel):
    """``POST /flights/{id}/live/position`` (#761): the newest fix plus up to
    a few recent ones, and ``landed`` when the app detected the landing."""

    fixes: list[LivePositionFix] = Field(default_factory=list, max_length=5)
    landed: bool = False


class IgnoredFix(BaseModel):
    at: datetime
    # future | outside_window | accuracy | duplicate | too_close | limit
    reason: str


class LivePositionResult(BaseModel):
    flight_id: str
    accepted: int = 0
    ignored: list[IgnoredFix] = Field(default_factory=list)
    landed_recorded: bool = False
    # The progress the next tick will use, as of now (owner view).
    progress: LiveProgress | None = None


#: Fixes with a worse horizontal accuracy are ignored (#761): iOS's
#: approximate location (km-scale) and network-only positions.
MAX_FIX_ACCURACY_M = 1000.0
#: The server's own spacing (the app spaces its fixes too, but a client is not
#: trusted to): a fix this close to one already recorded adds nothing.
MIN_FIX_SPACING = timedelta(seconds=30)
#: A flight's history keeps at most this many app fixes (one a minute for
#: 10 h); beyond, fixes are ignored.
MAX_FIXES_PER_FLIGHT = 600
#: The device's own along-route projection is logged when it disagrees with
#: the server's by more than this (a cross-check, #761).
_FIX_XCHECK_NM = 5.0


def _fix_event(f: LivePositionFix, track, elevation, now: datetime):
    """``f`` as an app fix event projected on ``track``, with the terrain
    under it from ``elevation`` (None: no heights, read by speed)."""
    from weatherbrief.analysis.advisories._helpers import terrain_at_distance
    from weatherbrief.analysis.flight_progress import EVENT_FIX, SOURCE_APP, FixData, ProgressEvent

    p = track.project(f.lat, f.lon)
    terrain = terrain_at_distance(elevation, p.along_nm)
    return ProgressEvent(
        kind=EVENT_FIX, at=ensure_utc(f.at), recorded_at=now, source=SOURCE_APP, lat=f.lat, lon=f.lon,
        fix=FixData(
            alt_ft=f.alt_ft, gs_kt=f.gs_kt, track_deg=f.track_deg, h_accuracy_m=f.h_accuracy_m,
            terrain_ft=round(terrain) if terrain is not None else None,
            along_nm=round(p.along_nm, 2), cross_nm=round(p.offtrack_nm, 2),
            course_deg=round(p.track_deg, 1), route_nm=round(track.total_nm, 2),
            client_along_nm=f.along_nm, client_cross_nm=f.cross_track_nm,
        ),
    )


#: How far back the owner's previous flight may have departed for a fix on
#: the ground at this one's departure to close it (#812).
_PREVIOUS_FLIGHT_LOOKBACK = timedelta(hours=24)
#: At most this many of them are read (each a briefing and elevation load,
#: inline in the Start post).
_PREVIOUS_FLIGHT_SCAN = 3


def _close_previous_flight(db: Session, flight, fixes: list, now: datetime) -> bool:
    """Record ``fixes`` on the owner's previous flight when one of them is on
    the ground at this flight's departure and at that flight's destination,
    and that flight is still in its live window without a landing (#812).
    There the fix infers the landing by that flight's own rule (the earlier
    of the fix and its expected arrival), as if the app had posted it to it.
    Only the newest such flight. Returns True when a fix was recorded.
    """
    from sqlalchemy import select as sa_select

    from weatherbrief.analysis.flight_progress import (
        EVENT_FIX,
        SOURCE_APP,
        FlightProgress,
        first_landing_at,
        on_ground_at_departure,
    )
    from weatherbrief.analysis.route_geometry import RouteTrack
    from weatherbrief.db.models import FlightRow
    from weatherbrief.models.analysis import RouteConfig
    from weatherbrief.storage.flights import _resolve_artifact_path
    from weatherbrief.tasks.artifacts import load_briefing, load_elevation_profile
    from weatherbrief.tasks.live_layer import flight_dir_for_pack, record_progress_events
    from weatherbrief.tasks.live_tick import live_window_end, live_window_hours

    # ``fixes`` are the accepted ones, already within MAX_FIX_ACCURACY_M:
    # filter here too if that ever changes, or a poor fix lands another flight.
    at_departure = [e for e in fixes if on_ground_at_departure(e)]
    if not at_departure or flight.departure_time is None:
        return False
    departure = ensure_utc(flight.departure_time)
    rows = db.execute(
        sa_select(FlightRow)
        .where(FlightRow.user_id == flight.user_id, FlightRow.id != flight.id,
               FlightRow.departure_time < departure,
               FlightRow.departure_time >= departure - _PREVIOUS_FLIGHT_LOOKBACK)
        .order_by(FlightRow.departure_time.desc())
        .limit(_PREVIOUS_FLIGHT_SCAN)
    ).scalars().all()
    before_h, after_h = live_window_hours()
    for row in rows:
        packs = list_packs(db, row.id)
        if not packs or not packs[0].artifact_path:
            continue
        pack_dir = Path(_resolve_artifact_path(packs[0].artifact_path))
        try:
            briefing = load_briefing(pack_dir) or {}
            route = RouteConfig.model_validate(briefing["route"])
            planned = _parse_target_time(briefing)
            track = RouteTrack.from_route(route)
        except (KeyError, TypeError, ValueError, ValidationError, OSError):
            logger.warning("Live position: previous flight %s unreadable, not checked for a landing",
                           row.id, exc_info=True)
            continue
        try:
            elevation = load_elevation_profile(pack_dir)
        except (ValueError, ValidationError, OSError):
            elevation = None
        candidates = [_fix_event(
            LivePositionFix(at=e.at, lat=e.lat, lon=e.lon, alt_ft=e.fix.alt_ft, gs_kt=e.fix.gs_kt,
                            track_deg=e.fix.track_deg, h_accuracy_m=e.fix.h_accuracy_m),
            track, elevation, now) for e in at_departure]
        landing = first_landing_at(candidates, track.total_nm)
        if landing is None:
            continue
        event = next(e for e in candidates if e.at == landing)

        def select_landing(recorded, event=event, route=route, planned=planned):
            progress = FlightProgress.from_route(route, planned, now, recorded)
            window_end = live_window_end(planned, route.flight_duration_hours, after_h, recorded, now)
            known = {e.at for e in recorded if e.kind == EVENT_FIX and e.source == SOURCE_APP}
            if (progress.landed_at is not None or event.at in known
                    or not planned - timedelta(hours=before_h) <= event.at <= window_end):
                return [], False
            return [event], True

        try:
            recorded = record_progress_events(flight_dir_for_pack(pack_dir), select_landing)
        except OSError:
            logger.warning("Live position: could not record the landing fix on %s", row.id, exc_info=True)
            return False
        logger.info("LIVE_POSITION_PREVIOUS flight=%s previous=%s at=%s recorded=%s",
                    flight.id, row.id, event.at.isoformat(), recorded)
        return recorded
    return False


@live_router.post("/{flight_id}/live/position", response_model=LivePositionResult)
def post_live_position(
    flight_id: str,
    req: LivePositionRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Record the app's GPS fixes (#761), owner only.

    Each accepted fix is one ``fix`` progress event in the flight's history,
    projected on the latest pack's route here (the device's projection is a
    cross-check only), with the terrain elevation under it from the pack's
    profile (so its altitude reads as a height). Ignored, and listed with a
    reason: a fix in the future, outside the live window, with a horizontal
    accuracy worse than ``MAX_FIX_ACCURACY_M``, already recorded (the app
    resends its unsent fixes), within ``MIN_FIX_SPACING`` of a recorded one,
    or past ``MAX_FIXES_PER_FLIGHT``. The app only reads ``accepted``: a fix
    ignored here (``too_close`` included, under the app's own 60 s spacing
    only when two sources post close together) is simply not resent.
    ``landed`` records an app landing at the first fix of the batch on the
    ground at the destination (#812; the newest fix's time when none is),
    unless a landing is already in effect or it would not follow the
    departure; a manual landing always wins over it.

    The first fix on the ground at the departure is the app's Start (#812):
    it re-times the flight, and the live layer is updated at once
    (``live_tick.run_start_update``, after the response). Other fixes wait
    for the next tick. The Start fix, when it is also at the destination of
    the owner's previous flight, still in its live window, is recorded on
    that flight too, where it infers the landing
    (#812: pilots rarely open the app after landing). 409 when the latest
    pack cannot be read (nothing written).
    """
    from weatherbrief.analysis.flight_progress import (
        EVENT_FIX,
        EVENT_LANDED,
        SOURCE_APP,
        FlightProgress,
        ProgressEvent,
        first_landing_at,
    )
    from weatherbrief.analysis.route_geometry import RouteTrack
    from weatherbrief.models.analysis import RouteConfig
    from weatherbrief.storage.flights import _resolve_artifact_path
    from weatherbrief.tasks import live_tick
    from weatherbrief.tasks.artifacts import load_briefing, load_elevation_profile
    from weatherbrief.tasks.live_layer import (
        flight_dir_for_pack,
        progress_block,
        record_progress_events,
    )
    from weatherbrief.tasks.live_tick import live_window_end, live_window_hours

    flight = _load_owned_flight(db, flight_id, user_id)  # authz: owner only
    audit_pack_access(user_id, flight_id, "post_live_position", request)
    packs = list_packs(db, flight_id)
    if not packs or not packs[0].artifact_path:
        raise HTTPException(status_code=404, detail="No packs yet for this flight")
    pack_dir = Path(_resolve_artifact_path(packs[0].artifact_path))
    flight_dir = flight_dir_for_pack(pack_dir)
    try:
        briefing = load_briefing(pack_dir) or {}
        route = RouteConfig.model_validate(briefing["route"])
        planned = _parse_target_time(briefing)
        track = RouteTrack.from_route(route)
    except (KeyError, TypeError, ValueError, ValidationError, OSError):
        logger.warning("Live position: latest pack of %s unreadable", flight_id, exc_info=True)
        raise HTTPException(status_code=409, detail="The flight's latest briefing cannot be read; refresh it first")
    try:
        elevation = load_elevation_profile(pack_dir)
    except (ValueError, ValidationError, OSError):
        logger.warning("Live position: elevation profile of %s unreadable", flight_id, exc_info=True)
        elevation = None  # no heights: the fixes are read by their speed

    now = datetime.now(timezone.utc)
    before_h, after_h = live_window_hours()
    # Projected (and the terrain looked up) before taking the flight's lock;
    # only the checks against what is recorded run under it.
    projected = {id(f): _fix_event(f, track, elevation, now) for f in req.fixes}

    def select(recorded):
        """The fixes worth recording, against what is already recorded;
        runs under the flight's lock."""
        window_end = live_window_end(planned, route.flight_duration_hours, after_h, recorded, now)
        start = planned - timedelta(hours=before_h)
        known = {e.at for e in recorded if e.kind == EVENT_FIX and e.source == SOURCE_APP}
        accepted, ignored = [], []
        for f in sorted(req.fixes, key=lambda f: f.at):
            at = ensure_utc(f.at)
            reason = None
            if at > now + _PROGRESS_CLOCK_SKEW:
                reason = "future"
            elif not start <= at <= window_end:
                reason = "outside_window"
            elif f.h_accuracy_m > MAX_FIX_ACCURACY_M:
                reason = "accuracy"
            elif at in known:
                reason = "duplicate"
            elif any(abs(at - k) < MIN_FIX_SPACING for k in known):
                reason = "too_close"
            elif len(known) >= MAX_FIXES_PER_FLIGHT:
                reason = "limit"
            if reason is not None:
                ignored.append(IgnoredFix(at=at, reason=reason))
                continue
            known.add(at)
            event = projected[id(f)]
            if f.along_nm is not None and abs(f.along_nm - event.fix.along_nm) > _FIX_XCHECK_NM:
                logger.info("LIVE_POSITION_XCHECK flight=%s at=%s server_along=%.1f client_along=%.1f",
                            flight_id, at.isoformat(), event.fix.along_nm, f.along_nm)
            accepted.append(event)
        events = [*recorded, *accepted]
        landed_event = None
        if req.landed:
            # The first fix on the ground at the destination, not the newest
            # (#812): the app's batch can run on minutes past the landing.
            usable = [projected[id(f)] for f in req.fixes if f.h_accuracy_m <= MAX_FIX_ACCURACY_M]
            newest = max((ensure_utc(f.at) for f in req.fixes), default=now)
            at = min(first_landing_at(usable, track.total_nm) or newest, now)
            before = FlightProgress.from_route(route, planned, now, events)
            candidate = ProgressEvent(kind=EVENT_LANDED, at=at, recorded_at=now, source=SOURCE_APP)
            after = FlightProgress.from_route(route, planned, now, (*events, candidate))
            # Against the entered / app landings only: one inferred from a
            # fix at the destination is an estimate the app's replaces.
            if (before.landing_event_at is None and after.landing_event_at is not None
                    and start <= at <= window_end):
                landed_event = candidate
                events.append(candidate)
        new = accepted + ([landed_event] if landed_event is not None else [])
        progress = FlightProgress.from_route(route, planned, now, events)
        # Start (#812): the first ground fix at the departure.
        started = (FlightProgress.from_route(route, planned, now, recorded).start_fix is None
                   and progress.start_fix is not None)
        return new, (accepted, ignored, landed_event is not None, progress, started)

    try:
        accepted, ignored, landed, progress, started = record_progress_events(flight_dir, select)
    except OSError:
        logger.exception("Live position write failed for flight %s", flight_id)
        raise HTTPException(status_code=500, detail="Could not record the fixes")
    newest_age = (now - accepted[-1].at).total_seconds() / 60.0 if accepted else None
    logger.info(
        "LIVE_POSITION flight=%s accepted=%d ignored=%s landed=%s newest_age_min=%s source=%s started=%s",
        flight_id, len(accepted), ",".join(i.reason for i in ignored) or "-", landed,
        f"{newest_age:.1f}" if newest_age is not None else "-", progress.source, started,
    )
    db_path = getattr(request.app.state, "db_path", "")
    if started and db_path:
        # After the response: the app gets its confirmation now, and the
        # updated /live a few seconds later.
        background_tasks.add_task(live_tick.run_start_update, flight_id, db_path)
    if started:
        # On the Start fix only: one fix is enough to land the previous
        # flight, and later apron fixes would only repeat the lookup.
        try:
            _close_previous_flight(db, flight, accepted, now)
        except Exception:
            # Never worth the fixes just recorded on this flight.
            logger.warning("Live position: previous-flight landing check failed for %s", flight_id,
                           exc_info=True)
    return LivePositionResult(
        flight_id=flight_id, accepted=len(accepted), ignored=ignored, landed_recorded=landed,
        progress=progress_block(progress),
    )


# ---------------------------------------------------------------------------
# Debrief: replay and observed recap (#711)
# ---------------------------------------------------------------------------


def _live_flight_dir(db: Session, flight_id: str):
    """The flight's directory for its live files, 404 without a pack."""
    from weatherbrief.tasks.live_recap import flight_dir_of, flight_packs

    packs = flight_packs(db, flight_id)
    if not packs:
        raise HTTPException(status_code=404, detail="No packs yet for this flight")
    return flight_dir_of(packs)


@live_router.get("/{flight_id}/live/ticks", response_model=LiveTicksResponse)
def get_live_ticks(
    flight_id: str,
    request: Request,
    segments: bool = Query(default=False, description="Include each tick's radar lane (distance x time grid)"),
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """The recorded ticks of the flight's live window, oldest first: each
    one's time, radar frame valid time, pack and planned position (flown NM).
    Empty when nothing was recorded (no live window, or flown before per-tick
    snapshots existed). ``segments=1`` adds each tick's radar lane."""
    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    audit_pack_access(user_id, flight_id, "get_live_ticks", request)
    from weatherbrief.tasks.live_layer import redact_tick_index, sharing_for_viewer
    from weatherbrief.tasks.live_snapshots import load_snapshots, tick_index

    flight_dir = _live_flight_dir(db, flight_id)
    snapshots = load_snapshots(flight_dir) if flight_dir is not None else []
    sharing = sharing_for_viewer(flight.user_id, user_id, flight.position_sharing)
    return {"flight_id": flight_id,
            "ticks": redact_tick_index(tick_index(snapshots, segments=segments), sharing)}


@live_router.get("/{flight_id}/live/at", response_model=LiveTickResponse)
def get_live_at(
    flight_id: str,
    request: Request,
    tick: datetime = Query(..., description="ISO time of a recorded tick; the last tick at or before it is served"),
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """The Observed section as it stood at a recorded tick, in the ``/live``
    shape (single-tick replay). 404 when no tick was recorded at or before
    ``tick``."""
    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    audit_pack_access(user_id, flight_id, "get_live_at", request)
    from weatherbrief.tasks.live_layer import redact_tick, sharing_for_viewer
    from weatherbrief.tasks.live_snapshots import find_tick, load_snapshots, tick_view

    flight_dir = _live_flight_dir(db, flight_id)
    snapshots = load_snapshots(flight_dir) if flight_dir is not None else []
    snap = find_tick(snapshots, ensure_utc(tick))
    if snap is None:
        raise HTTPException(status_code=404, detail="No observations recorded at or before this time")
    return redact_tick(
        LiveTickResponse(flight_id=flight_id, **tick_view(flight_dir, snap)),
        sharing_for_viewer(flight.user_id, user_id, flight.position_sharing),
    )


@live_router.get("/{flight_id}/recap", response_model=RecapResponse)
def get_recap(
    flight_id: str,
    request: Request,
    pack: str | None = Query(default=None, description="Pack timestamp for the forecast row"),
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """The debrief's observed recap, computed on request: per ribbon segment
    the observation nearest the time the aircraft was there, the alert
    markers, and the forecast row of ``pack`` (default: the newest pack before
    departure). ``status`` says when there is nothing to show and why
    (``no_live_window`` / ``not_recorded`` / ``untimed``)."""
    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    audit_pack_access(user_id, flight_id, "get_recap", request)
    from weatherbrief.tasks.live_layer import sharing_for_viewer
    from weatherbrief.tasks.live_recap import RECAP_NOTE, recap_for_flight

    # The recap is the flight's times along the route: hidden when the owner
    # shares no progress.
    if sharing_for_viewer(flight.user_id, user_id, flight.position_sharing) == "none":
        return RecapResponse(flight_id=flight_id, note=RECAP_NOTE, status="not_shared",
                             message="The pilot does not share this flight's progress.")

    # No packs is "no_live_window", as /recap/summary and get_briefing say.
    try:
        return recap_for_flight(db, flight_id, pack_ts=pack)
    except KeyError:
        raise HTTPException(status_code=404, detail="Pack not found")


@live_router.get("/{flight_id}/recap/summary")
def get_recap_summary(
    flight_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    """The compact recap agents get next to ``live`` in ``get_briefing``
    (``live_recap.recap_summary``); ``recap`` is null before departure or
    when nothing was recorded."""
    flight = _load_flight_or_404(db, flight_id, viewer_id=user_id)
    audit_pack_access(user_id, flight_id, "get_recap_summary", request)
    from weatherbrief.tasks.live_layer import sharing_for_viewer
    from weatherbrief.tasks.live_recap import recap_summary

    if sharing_for_viewer(flight.user_id, user_id, flight.position_sharing) == "none":
        return {"flight_id": flight_id, "recap": None}
    return {"flight_id": flight_id, "recap": recap_summary(db, flight_id)}
