"""Background auto-refresh scheduler.

Polls every 10 minutes for flights with auto_refresh enabled that are due
for a refresh. Runs the briefing pipeline and optionally sends an email.

Scheduling formula
------------------
    next_due = min(next_regular, flight_start − PREFLIGHT_LEAD_HOURS)

where *next_regular* is the next occurrence of the user's preferred hour
after the last refresh.  All comparisons use absolute UTC datetimes, so
there is no hour wrap-around or calendar-day ambiguity.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from flyfun_common.db import SessionLocal
from weatherbrief.db.models import FlightRow, FlightTripRow
from weatherbrief.tasks.refresh_flight_gone import FlightGoneError
from weatherbrief.fetch.variables import is_beyond_forecast_horizon
from weatherbrief import paths

if TYPE_CHECKING:
    from weatherbrief.fetch.freshness.markers import MarkerStore

logger = logging.getLogger(__name__)

#: (UTC day, flight id) already logged as over its refresh quota; pruned to today.
_quota_skip_logged: set[tuple] = set()

_POLL_INTERVAL_SECONDS = 600  # 10 minutes
_STARTUP_DELAY_SECONDS = 30
_PREFLIGHT_LEAD_HOURS = 2

# --- Model-update-aware email timing (issue #192) --------------------------
# When a flight's regular auto-refresh slot is scheduled to fire shortly
# *before* a fresh, horizon-extending model run lands, defer the send so the
# briefing rides the newer run instead of being stale-at-birth. Strictly
# bounded, only ever defers (firing earlier is never useful), and never applied
# on/near the day of the flight — timeliness wins there (the preflight slot
# already guarantees a final refresh near departure).
#
# "Big" run = ECMWF full-horizon 00/12Z delivery (192h, landing ~06:40/18:40
# UTC). The 06/18Z cycles reach only 144h, so waiting for them far out would
# give a *shorter* horizon — they are excluded by next_full_horizon_run().
# ECMWF covers Europe + US and is the horizon-extending primary for both, so it
# is used region-agnostically; region-aware multi-model selection (ICON-EU /
# ARPEGE / GFS) is a documented future extension.
_MODEL_UPDATE_SOURCE = "ecmwf:direct"
_MODEL_UPDATE_MODEL = "ecmwf"
# Only defer when the regular slot is at least this many calendar days before
# the flight. On the day of / day before, timeliness beats freshness.
_MODEL_UPDATE_MIN_DAYS_OUT = 2
# A big run must be expected within this window *after* the regular slot for a
# defer to be worthwhile. Slots earlier than this already ride a fresh run.
_MODEL_UPDATE_WAIT_WINDOW = timedelta(hours=2)
# Buffer after the expected delivery so the run has actually landed + decoded
# before we build the brief (mirrors the forecast-fetch +15m offset).
_MODEL_UPDATE_MARGIN = timedelta(minutes=20)
# Hard cap on how far a slot may be deferred, so a slipping run never delays the
# email indefinitely. >= WAIT_WINDOW + MARGIN so a legitimate wait is never
# clipped, with headroom for a modest slip.
_MODEL_UPDATE_MAX_WAIT = timedelta(hours=2, minutes=30)
_RETENTION_INTERVAL_SECONDS = 86_400  # 24 hours
_RETENTION_STARTUP_DELAY_SECONDS = 120  # let auto-refresh settle first
_VERIF_POLL_SECONDS = 600  # 10 minutes
# Started flights (#812) tick every 5 min: a lighter started-only live pass
# runs half-way between two verification cycles.
_STARTED_TICK_SECONDS = _VERIF_POLL_SECONDS // 2
_VERIF_STARTUP_DELAY_SECONDS = 60  # let auto-refresh settle first
_DIGEST_INTERVAL_SECONDS = 86_400  # 24 hours
_DIGEST_STARTUP_DELAY_SECONDS = 180  # let verification settle first
_EDGE_ALERT_STARTUP_DELAY_SECONDS = 60
_EDGE_ALERT_POLL_SECONDS = 300  # autoban writes the file every 5 min
_STANDALONE_STARTUP_DELAY_SECONDS = 240  # let other loops settle first
# METAR ingest fires every 30 min on :00/:30. Most EU airports issue at HH:20
# and HH:50, so by HH:00/HH:30 aviationweather.gov has fully absorbed the
# previous batch — no offset needed. Decoupled from forecast fetch and scoring
# so the observation table is populated continuously instead of only at
# sample hours.
_METAR_INGEST_INTERVAL_SECONDS = 1800  # 30 minutes
_METAR_INGEST_OFFSET_SECONDS = 0  # fire at :00/:30 sharp
_METAR_INGEST_STARTUP_DELAY_SECONDS = 200  # land before standalone (240s)
# Observed-conditions archive (#575) rides the METAR ingest tick. A normal run
# is a few frames per source; the cap only bounds a wedged child.
_OBSERVED_ARCHIVE_TIMEOUT_S = 20 * 60
# Consecutive METAR ticks on which the previous archive run was still going.
_observed_archive_skipped_ticks = 0
# Verification scoring fires 15 min past each synoptic hour, giving the HH:00
# ingest plenty of margin (METAR fetch is ~30-60s) and ensuring freshly-stored
# METARs are scored against snapshots already in DB.
_VERIFICATION_HOUR_OFFSET_SECONDS = 900  # 15 min
_ECMWF_WATCHER_POLL_SECONDS = 300  # 5 minutes
_ECMWF_WATCHER_STARTUP_DELAY_SECONDS = 15  # run early — other loops may need ready data
_FRESHNESS_LOOP_STARTUP_DELAY_SECONDS = 20  # let ECMWF watcher run once first
# Forecast fetch runs at HH:15 (not on the hour) so Open-Meteo GFS (~+6h45m
# after 00Z/12Z init) and ECMWF direct (~+6h40m) have a margin to land.
_FORECAST_FETCH_HOUR_OFFSET_SECONDS = 900  # 15 min
# If a slow-publisher marker's next_expected falls within this window after the
# offset, wait for it (capped) — saves a stale-init fetch when delivery is
# running a few minutes late.
_FORECAST_FETCH_FRESHNESS_WAIT_MAX_SECONDS = 900  # 15 min
# The markers waited on are those of the source each map model's run is
# chosen from (#957): GFS on NOAA and ICON-EU on DWD while they are GRIB
# snapshot models, their Open-Meteo markers only under WB_GRIB_SNAPSHOTS=0
# (or a list leaving them out); ECMWF always from direct GRIB on disk.
_FORECAST_FETCH_GRIB_SOURCES: dict[str, tuple[str, str]] = {
    "gfs": ("gfs:noaa", "gfs"),
    "icon": ("icon_eu:dwd", "icon_eu"),
}
_FORECAST_FETCH_OPEN_METEO_SOURCES: dict[str, tuple[str, str]] = {
    "gfs": ("gfs:openmeteo", "gfs"),
    "icon": ("icon:openmeteo", "icon"),
}


def _forecast_fetch_freshness_sources() -> list[tuple[str, str]]:
    """(source, marker model) pairs the map cycle's freshness wait watches."""
    from weatherbrief.fetch.grib.primary import grib_snapshot_models

    grib = set(grib_snapshot_models())
    out = [
        _FORECAST_FETCH_GRIB_SOURCES[m] if m in grib
        else _FORECAST_FETCH_OPEN_METEO_SOURCES[m]
        for m in ("gfs", "icon")
    ]
    out.append(("ecmwf:direct", "ecmwf"))
    return out
# Compute offload: if a node has delivered this cycle's snapshots, ingest those
# and skip the local cycle entirely. Directory is where the node's artifacts are
# mounted; absent or empty means offload is not in use and the loop goes
# straight to computing locally (no wait, so non-offload deploys are unaffected).
_SNAPSHOT_INBOX_DIR_DEFAULT = "/app/snapshot_inbox"
# Wait this long past the fetch hour before giving up and computing locally. The
# EU node starts at HH:15; since its map rows come from GRIB (#914) it takes
# ~37 min and lands ~HH:52, which the old HH:50 deadline missed by minutes
# (2026-10-26/27). Generous on purpose: a needless fallback costs a ~25 min local
# cycle and throws the node's work away, while waiting longer costs only slightly
# staler map data, so the asymmetry favours patience.
_ARTIFACT_WAIT_MAX_SECONDS = 4800  # 80 min: deadline HH+1:20
_ARTIFACT_POLL_INTERVAL_SECONDS = 60
# Hewson precompute fires once per init cycle. 08Z and 20Z pick up the 00Z /
# 12Z inits of all 3 models. The hours were set for Open-Meteo's lag (ICON
# ~4.7 h, GFS ~5.7 h, ECMWF IFS ~7.6 h after init, meta.json 2026-10-18); the
# GRIB sources the precompute reads since #911 publish no later (ICON-EU ~3-4 h,
# GFS ~4.5-5 h, ECMWF ECPDS ~6-8 h), so the schedule stands. A late model just
# falls back to its previous init. Must match the compute node's UTC guard
# (flyfun-hewson.sh in roznet/scripts).
_HEWSON_SAMPLE_HOURS_UTC = [8, 20]
_HEWSON_STARTUP_DELAY_SECONDS = 300  # let other loops settle; Hewson is cold-cache anyway
# Compute offload: a home node runs the same precompute at the sample hour and
# rsyncs its hewson/<model>/*.npz tree here. Absent dir = offload not in use,
# and the loop computes locally with no wait (non-offload deploys unaffected).
_HEWSON_INBOX_DIR_DEFAULT = "/app/hewson_inbox"
# Which models the node delivers (comma list, default all). The rest are
# computed here straight away instead of after the full inbox wait — e.g.
# ``gfs,icon`` when the node has no ECMWF a2 files and this box does (#911).
_HEWSON_INBOX_MODELS_ENV = "HEWSON_INBOX_MODELS"
# The node takes ~3 min plus a ~140 MB push. 30 min is generous on purpose and
# still leaves a local fallback (~3 min) done well before the HH+1 forecast cycle.
_HEWSON_INBOX_WAIT_MAX_SECONDS = 1800
# With the GRIB init unknown, a local snapshot this recent counts as this
# cycle's. Current inits are 6-12 h old at a sample hour; the previous cycle's are
# >= 18 h old, so 15 h separates the two.
_HEWSON_UNKNOWN_INIT_MAX_AGE_SECONDS = 15 * 3600
# Usage-analytics rollup runs daily — at the same UTC hour each day so the
# rollup of "yesterday" lands well after the day has actually rolled over.
_ANALYTICS_ROLLUP_INTERVAL_SECONDS = 86_400
_ANALYTICS_ROLLUP_STARTUP_DELAY_SECONDS = 90  # land after retention/scheduler
# Weekly digest fires once a week on Monday at 08:00 UTC by default.
_ANALYTICS_DIGEST_STARTUP_DELAY_SECONDS = 120
# GRIB pre-cache loop polls the freshness MarkerStore every 5 min and pre-fetches
# the airport-profile (forecast-map) byte ranges as soon as a new ICON-EU / GFS
# main run lands. See issue #126.
_GRIB_PRECACHE_POLL_SECONDS = 300
_GRIB_PRECACHE_STARTUP_DELAY_SECONDS = 60  # let freshness loop bootstrap first


async def run_scheduler_loop(app_state) -> None:
    """Main scheduler loop — started as an asyncio task from app lifespan."""
    logger.info("Auto-refresh scheduler started (poll every %ds)", _POLL_INTERVAL_SECONDS)
    await asyncio.sleep(_STARTUP_DELAY_SECONDS)

    while True:
        try:
            await process_auto_refreshes(app_state)
        except Exception:
            logger.error("Auto-refresh cycle failed", exc_info=True)
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)


async def process_auto_refreshes(app_state) -> None:
    """Find due flights and refresh them."""
    db = SessionLocal()
    try:
        due = _find_due_flights(db)
        if not due:
            return
        logger.info("Auto-refresh: %d flight(s) due", len(due))

        # Legs at their own T-2h preflight slot get the flight-day brief
        # (#753) instead of the ordinary refresh notification.
        now_utc = datetime.now(timezone.utc)
        preflight_ids = {row.id for row in due if _is_preflight_slot(row, now_utc)}

        # Open one coalescing window per multi-leg trip in this cycle, so a trip
        # whose three legs all come due sends one push rather than three. The
        # loop below stays exactly as sequential as it was. A preflight leg
        # stays out of it: each leg's flight-day brief is its own (leg 2's T-2h
        # normally falls after leg 1 has landed), never folded into a trip push.
        from weatherbrief.api import trip_refresh

        trip_refresh.open_scheduler_run(
            db, [row for row in due if row.id not in preflight_ids],
        )

        for row in due:
            from weatherbrief.api.limits import refresh_quota_message
            from weatherbrief.api.packs import refresh_registry

            # Scheduled runs count toward the owner's daily refresh quota like
            # any other run. Over it, the flight waits for the next UTC day
            # (it stays due, so the first cycle after midnight picks it up).
            try:
                over_quota = refresh_quota_message(db, row.user_id, row.id)
            except Exception:
                logger.warning("Auto-refresh: quota check failed for %s", row.id, exc_info=True)
                over_quota = None
            if over_quota is not None:
                # Logged once per flight per UTC day: it stays due, so every
                # cycle until midnight would otherwise log it again.
                quota_key = (datetime.now(timezone.utc).date(), row.id)
                if quota_key not in _quota_skip_logged:
                    stale = {k for k in _quota_skip_logged if k[0] != quota_key[0]}
                    _quota_skip_logged.difference_update(stale)
                    _quota_skip_logged.add(quota_key)
                    logger.info("Auto-refresh: skipping %s until 00Z (%s)", row.id, over_quota)
                if row.trip_id:
                    trip_refresh.note_leg_done(db, row.trip_id, row.id, "busy")
                continue

            entry = refresh_registry.try_register(
                row.id, triggered_by="scheduler", user_id=row.user_id,
                source="scheduler",
            )
            if entry is None:
                logger.info("Auto-refresh: skipping %s (refresh already in progress)", row.id)
                # Still report it into any coalescing window: this `continue`
                # bypasses the `finally` below, and a leg left in `pending`
                # means `_finish` never fires — so the trip's single
                # notification is silently lost for the legs that *did*
                # complete, until the staleness window discards their notices.
                if row.trip_id:
                    trip_refresh.note_leg_done(db, row.trip_id, row.id, "busy")
                continue

            preflight = row.id in preflight_ids
            try:
                refresh_registry.set_refreshing(row.id)
                ran = await asyncio.to_thread(
                    _auto_refresh_one, row, app_state, row.user_id,
                    notify=not preflight,
                )
                if preflight:
                    # Sent whether or not the gate let a full run through: the
                    # T-2h brief is the point, not news of a model update. A
                    # pipeline failure raises past this, so the slot is retried
                    # next cycle exactly as before and the brief goes then.
                    # The brief's own failure must not reach the ``except``
                    # below: the slot would stay open and a brief that went
                    # out before the failure would go out again every cycle.
                    try:
                        await asyncio.to_thread(
                            _flight_day_brief, row, app_state, row.user_id,
                            refreshed=ran,
                            present=refresh_registry.is_watched(row.id),
                        )
                        _brief_failures.pop(row.id, None)
                    except Exception:
                        failures = _brief_failures.get(row.id, 0) + 1
                        _brief_failures[row.id] = failures
                        if failures <= _BRIEF_MAX_RETRIES:
                            # Leave the slot open: the next cycle (10 min)
                            # re-runs the gate (a no-op after a full run) and
                            # the brief. Bounded, so a brief that went out
                            # before failing cannot repeat every cycle.
                            logger.error(
                                "Flight-day brief failed for %s (attempt %d), retrying next cycle",
                                row.id, failures, exc_info=True,
                            )
                            refresh_registry.mark_outcome(
                                row.id, "failed", "flight-day brief failed; retrying next cycle",
                            )
                            leg_outcome = "failed"
                            continue
                        logger.error(
                            "Flight-day brief failed for %s (attempt %d), giving up",
                            row.id, failures, exc_info=True,
                        )
                        _brief_failures.pop(row.id, None)
                # Record the refresh timestamp
                mark_db = SessionLocal()
                try:
                    mark_row = mark_db.get(FlightRow, row.id)
                    if mark_row:
                        mark_row.last_auto_refresh_at = datetime.now(timezone.utc)
                        mark_db.commit()
                finally:
                    mark_db.close()
                # "skipped" and "succeeded" are both terminal, but only one of
                # them means a briefing was produced — the durable record has
                # to tell them apart to be worth anything (#499).
                refresh_registry.mark_outcome(
                    row.id, "succeeded" if ran else "skipped",
                    None if ran else (
                        "refresh gate declined a full run; observed-only flight-day brief"
                        if preflight else "refresh gate declined a full run"
                    ),
                )
                leg_outcome = "succeeded" if ran else "skipped"
                logger.info(
                    "Auto-refresh %s: %s", "completed" if ran else "skipped", row.id,
                )
            except FlightGoneError as exc:
                leg_outcome = "skipped"
                refresh_registry.mark_outcome(row.id, "abandoned", str(exc))
                logger.info("Auto-refresh abandoned for %s: %s", row.id, exc)
            except Exception as exc:
                leg_outcome = "failed"
                refresh_registry.mark_outcome(row.id, "failed", str(exc))
                logger.error("Auto-refresh failed for %s", row.id, exc_info=True)
            finally:
                refresh_registry.unregister(row.id)
                if row.trip_id:
                    trip_refresh.note_leg_done(db, row.trip_id, row.id, leg_outcome)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Scheduling helpers
# ---------------------------------------------------------------------------


def _find_due_flights(db: Session) -> list[FlightRow]:
    """Return flights that are due for auto-refresh.

    A leg is admitted on **either** its own ``auto_refresh`` or its trip's. The
    trip flag has to count on its own because a flight is created with
    ``auto_refresh`` off and joining a trip does not turn it on: filtering on
    the per-leg flag alone left a trip whose legs were all off with nothing to
    hand ``_with_trip_mates``, so the trip toggle was inert. On/off is the
    trip's decision for its members; the *hour* stays per-leg, and whichever
    leg comes due first pulls in the rest.
    """
    now_utc = datetime.now(timezone.utc)

    stmt = (
        select(FlightRow)
        .outerjoin(FlightTripRow, FlightRow.trip_id == FlightTripRow.id)
        .where(
            or_(
                FlightRow.auto_refresh.is_(True),
                FlightTripRow.auto_refresh.is_(True),
            )
        )
        .where(FlightRow.departure_time >= now_utc)
    )
    rows = db.execute(stmt).scalars().all()

    from weatherbrief.fetch.freshness.markers import get_store
    store = get_store()
    defer_cache: dict[str, bool] = {}

    due: list[FlightRow] = []
    for row in rows:
        flight_start = _flight_start_dt(row)
        if flight_start is None:
            continue

        # Flight already started — no auto-refresh (manual still works)
        if now_utc >= flight_start:
            continue

        # Beyond the forecast horizon — no model reaches the date yet, so a
        # refresh would only build an empty pack. Skip until the flight crosses
        # into range; the next due slot after that generates the first briefing.
        if is_beyond_forecast_horizon(flight_start.date(), now_utc.date()):
            continue

        # Model-update-aware timing (issue #192) applies to the silent
        # NULL-default majority (Lever 2: snap out of the pre-delivery
        # dead-zone) and to explicit-hour users who opted in (Lever 1).
        apply_mu = row.auto_refresh_hour is None or _user_defers_for_model_update(
            db, row.user_id, defer_cache,
        )

        due_at = _next_due_at(
            row, flight_start, now_utc,
            apply_model_update=apply_mu, store=store,
        )
        if due_at is not None and now_utc >= due_at:
            due.append(row)

    return _with_trip_mates(db, due, now_utc)


def _with_trip_mates(
    db: Session, due: list[FlightRow], now_utc: datetime,
) -> list[FlightRow]:
    """Extend a due list with the still-future trip-mates of any due leg.

    This is what gives a **trip** auto-refresh, and it needs no new machinery:
    ``process_auto_refreshes`` is already a strictly sequential ``for`` loop, so
    the added legs are already correctly paced — one at a time, never a fan-out.

    It exists because per-leg ``auto_refresh_hour`` is exactly wrong for a
    trip. It defaults to *that leg's* departure − 1 h, so Sunday's return would
    auto-refresh Sunday morning, long after the decision was actually made on
    Friday. Refreshing the whole chain when any member comes due brings the
    return forward to the commit point that matters.

    Only future legs are pulled in (a flown leg's briefing is history), and the
    trip must have ``auto_refresh`` on — a trip is opt-in exactly like a flight.
    Beyond-horizon legs are skipped for the same reason the per-flight path
    skips them: the pipeline would only build an empty pack.
    """
    if not due:
        return due

    from weatherbrief.db.models import FlightTripRow

    trip_ids = {row.trip_id for row in due if row.trip_id}
    if not trip_ids:
        return due

    enabled = set(
        db.execute(
            select(FlightTripRow.id).where(
                FlightTripRow.id.in_(trip_ids),
                FlightTripRow.auto_refresh.is_(True),
            )
        ).scalars().all()
    )
    if not enabled:
        return due

    seen = {row.id for row in due}
    mates = db.execute(
        select(FlightRow)
        .where(FlightRow.trip_id.in_(enabled))
        .order_by(FlightRow.departure_time.asc())
    ).scalars().all()

    extra: list[FlightRow] = []
    for mate in mates:
        if mate.id in seen:
            continue
        start = _flight_start_dt(mate)
        if start is None or now_utc >= start:
            continue
        if is_beyond_forecast_horizon(start.date(), now_utc.date()):
            continue
        seen.add(mate.id)
        extra.append(mate)

    if extra:
        logger.info(
            "Auto-refresh: pulling in %d trip-mate(s) for %d trip(s)",
            len(extra), len(enabled),
        )

    # Drop any leg a live trip refresh has already queued. Such a leg is not yet
    # in ``refresh_registry`` (nothing claims it until the driver's turn), so the
    # admission check above cannot see it — and running it here, under the
    # uncapped "scheduler" trigger, would put a second leg of the same trip in
    # flight beside the driver's current one.
    from weatherbrief.api import trip_refresh

    candidates = due + extra
    claimed = trip_refresh.legs_claimed_by_a_live_run(
        db, [row.id for row in candidates],
    )
    if claimed:
        logger.info(
            "Auto-refresh: %d leg(s) left to an in-flight trip refresh", len(claimed),
        )
    return [row for row in candidates if row.id not in claimed]


def _user_defers_for_model_update(
    db: Session, user_id: str, cache: dict[str, bool],
) -> bool:
    """Return the user's opt-in "defer for imminent model update" toggle.

    Cached per scheduler cycle so a batch of one user's flights costs a single
    preferences read. Defaults to ``False`` (current behaviour) on any error.
    """
    if user_id in cache:
        return cache[user_id]
    try:
        from weatherbrief.api.preferences import load_defer_email_for_model_update

        value = load_defer_email_for_model_update(db, user_id)
    except Exception:
        logger.warning("Could not load defer preference for %s", user_id, exc_info=True)
        value = False
    cache[user_id] = value
    return value


def _next_due_at(
    row: FlightRow,
    flight_start_dt: datetime,
    now_utc: datetime,
    *,
    apply_model_update: bool = False,
    store: "MarkerStore | None" = None,
) -> datetime | None:
    """Absolute UTC datetime when the next auto-refresh is due.

    Formula: ``min(next_regular, flight_start − PREFLIGHT_LEAD_HOURS)``

    *next_regular* is the next occurrence of the user's preferred hour
    (``auto_refresh_hour``, defaulting to ``target_time_utc − 1``).

    Always returns a time strictly before ``flight_start_dt`` (since
    *preflight* is ``flight_start − PREFLIGHT_LEAD_HOURS``).

    When ``apply_model_update`` is set (issue #192 — NULL-default snap or the
    opt-in account toggle), the *regular* term may be deferred a bounded amount
    so the briefing rides an imminent horizon-extending model run instead of
    being stale-at-birth. Only the regular term is touched; *preflight* is left
    untouched, and the deferral never applies within
    ``_MODEL_UPDATE_MIN_DAYS_OUT`` of the flight.
    """
    effective_hour = row.auto_refresh_hour
    if effective_hour is None:
        effective_hour = (row.departure_time.hour - 1) % 24

    preflight = flight_start_dt - timedelta(hours=_PREFLIGHT_LEAD_HOURS)

    # Determine the base date for the next regular refresh slot
    if row.last_auto_refresh_at is None:
        base_date = now_utc.date()
    else:
        base_date = row.last_auto_refresh_at.date() + timedelta(days=1)

    regular = datetime(
        base_date.year, base_date.month, base_date.day,
        effective_hour, tzinfo=timezone.utc,
    )

    if apply_model_update:
        regular = _defer_regular_for_model_update(
            regular, flight_start_dt, store,
        )

    # If we already refreshed at or after the pre-flight time, that slot is
    # satisfied — only the regular schedule matters from here on.
    last_refresh = row.last_auto_refresh_at
    if last_refresh is not None and last_refresh.tzinfo is None:
        last_refresh = last_refresh.replace(tzinfo=timezone.utc)
    if last_refresh is not None and last_refresh >= preflight:
        return regular

    return min(regular, preflight)


#: Flight-day brief failures per flight in this process: the preflight slot
#: stays open for this many retries (one per cycle), then is marked done.
_BRIEF_MAX_RETRIES = 2
_brief_failures: dict[str, int] = {}


def _is_preflight_slot(row: FlightRow, now_utc: datetime) -> bool:
    """Is this due flight being refreshed for its T-2h preflight slot (#753)?

    True once ``flight_start − PREFLIGHT_LEAD_HOURS`` has passed and no
    auto-refresh has run since — the same condition under which
    ``_next_due_at`` still offers the preflight term. A regular slot that
    happens to be due at the same moment is served by this one run, so the
    brief wins. A trip-mate pulled in by ``_with_trip_mates`` is not at its
    own preflight (it would be due on its own if it were), so it keeps the
    ordinary notification.
    """
    flight_start = _flight_start_dt(row)
    if flight_start is None or now_utc >= flight_start:
        return False
    preflight = flight_start - timedelta(hours=_PREFLIGHT_LEAD_HOURS)
    if now_utc < preflight:
        return False
    last = row.last_auto_refresh_at
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return last is None or last < preflight


def _defer_regular_for_model_update(
    regular: datetime,
    flight_start_dt: datetime,
    store: "MarkerStore | None",
) -> datetime:
    """Defer the regular slot to ride an imminent full-horizon model run.

    Returns a time ``>= regular`` (deferring earlier is never useful), bounded
    by ``_MODEL_UPDATE_MAX_WAIT``. Returns ``regular`` unchanged when:

    - the slot is within ``_MODEL_UPDATE_MIN_DAYS_OUT`` of the flight (day-of /
      day-before — timeliness wins);
    - no full-horizon run lands within ``_MODEL_UPDATE_WAIT_WINDOW`` after the
      slot (it already rides a fresh run, or the next big run is far off);
    - the imminent big run is already in hand (e.g. it arrived early); or
    - the marker can't confirm the schedule (missing / stale heartbeat).

    Mirrors the forecast-fetch loop's bounded "wait for a slow marker before
    firing" pattern (``_wait_for_marker_freshness``), plus the day-of asymmetry.
    """
    # Day-of / day-before: never defer — the preflight slot owns this window.
    if (flight_start_dt.date() - regular.date()).days < _MODEL_UPDATE_MIN_DAYS_OUT:
        return regular

    from weatherbrief.fetch.freshness import LOOP_INTERVAL
    from weatherbrief.fetch.freshness.markers import get_store
    from weatherbrief.fetch.freshness.registry import (
        next_cycle_init_after,
        next_full_horizon_run,
    )

    target_init, target_delivery = next_full_horizon_run(_MODEL_UPDATE_SOURCE, regular)
    # Slot already rides a fresh run, or the next big run is beyond the window.
    if target_delivery - regular > _MODEL_UPDATE_WAIT_WINDOW:
        return regular

    if store is None:
        store = get_store()
    marker = store.get_sync(_MODEL_UPDATE_SOURCE, _MODEL_UPDATE_MODEL)
    if marker is None or marker.is_stale(LOOP_INTERVAL):
        return regular  # can't confirm an imminent delivery — don't gamble

    if marker.init >= target_init:
        return regular  # the big run is already in hand

    # Slip-aware: if the marker's next expected delivery is for the very cycle
    # we're waiting on, respect a late-running run (still capped by MAX_WAIT).
    delivery = target_delivery
    if next_cycle_init_after(_MODEL_UPDATE_SOURCE, marker.init) == target_init:
        delivery = max(delivery, marker.next_expected)

    deferred = min(delivery + _MODEL_UPDATE_MARGIN, regular + _MODEL_UPDATE_MAX_WAIT)
    # next_full_horizon_run guarantees delivery > regular and both margin/max-wait
    # are positive, so the deferred time is always strictly after the slot.
    logger.info(
        "Auto-refresh: deferring regular slot %s → %s for imminent %s %02dZ run",
        regular.isoformat(), deferred.isoformat(), _MODEL_UPDATE_MODEL, target_init.hour,
    )
    return deferred


def _flight_start_dt(row: FlightRow) -> datetime | None:
    """Return the absolute UTC flight-start datetime.

    Returns ``None`` if departure_time is not set.
    """
    dt = row.departure_time
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


# ---------------------------------------------------------------------------
# Pipeline execution
# ---------------------------------------------------------------------------


def _auto_refresh_one(
    flight_row: FlightRow,
    app_state,
    user_id: str,
    *,
    triggered_by: str = "scheduler",
    notify: bool = True,
) -> bool:
    """Run the briefing pipeline for a single flight (called in a thread).

    ``notify=False`` skips the ordinary refresh notification: the preflight
    slot sends the flight-day brief in its place (#753), so a full run there
    produces one notification, not two.

    ``triggered_by`` is the usage attribution recorded on the briefing —
    ``"scheduler"`` for the auto-refresh loop, ``"resume"`` when the boot-time
    reconciliation pass re-runs a refresh interrupted by a container restart
    (issue #499). Both share the same gate-then-run body.

    Returns **True** when the pipeline actually ran and persisted a pack, and
    **False** when the call short-circuited (the refresh gate no longer wants a
    full run, or ``AIRPORTS_DB`` isn't configured). Callers need the difference
    to close the durable job row honestly — a gated skip is the routine case
    for a flight that already has a recent pack, and recording it as
    ``succeeded`` would make the post-mortem record lie (issue #499).
    """
    from weatherbrief.api.packs import (
        _finalize_refresh, _gated_progress, _notify_refresh_complete, _post_refresh_live_update,
        _prepare_refresh, gated_data_status, refresh_registry,
    )
    from weatherbrief.tasks.refresh_flight_gone import (
        FlightGoneError, discard_refresh_for_gone_flight,
    )
    from weatherbrief.storage.flights import _row_to_flight, list_packs

    db = SessionLocal()
    try:
        flight = _row_to_flight(flight_row)

        # Tiered refresh gate: the scheduler applies the same
        # full/none policy as the manual button but never the realtime
        # fallback — live METAR/TAF is the verification loop's job.
        packs = list_packs(db, flight_row.id)
        if packs:
            latest = packs[0]
            # A resume is recovering a refresh the client already asked for, so
            # it needs the same params-change override `decide_resume` applied
            # to let it through (#552). Without it the two gates disagree: the
            # override is the *only* reason the resume was authorised, and this
            # re-check — pure model-freshness — would skip the run it authorised,
            # leaving the pack stale for the edited departure/route. The routine
            # scheduler cycle deliberately stays un-overridden: an edit there is
            # already followed by a client-driven refresh, so forcing a full run
            # per edited flight would just buy a second one.
            decision = gated_data_status(
                latest, flight,
                params_override=(triggered_by == "resume"),
                gramet_override=(triggered_by == "resume"),
            ).refresh_decision
            if decision.mode != "full":
                logger.info(
                    "Auto-refresh: gate=%s for %s (%s), skipping",
                    decision.mode, flight_row.id, decision.reason,
                )
                return False

        db_path = getattr(app_state, "db_path", "")
        if not db_path:
            logger.warning("Auto-refresh: AIRPORTS_DB not configured, skipping %s", flight_row.id)
            return False

        route, fetch_ts, pack_path, options, resolved_as_of = _prepare_refresh(
            flight, db_path, user_id, flight_row.id, db=db, is_privileged=True,
        )

        from weatherbrief.fetch.grib import DecodePriority, set_decode_priority
        from weatherbrief.pipeline import execute_briefing

        # Auto-refresh decode work is SCHEDULED — below interactive user
        # refreshes / airport profiles, above background standalone cycles.
        # Runs in asyncio.to_thread, which copies the context, so this set is
        # isolated to the cycle and visible to enrich_forecasts.
        set_decode_priority(DecodePriority.SCHEDULED)

        try:
            result = execute_briefing(
                route=route,
                departure_time=flight.departure_time,
                options=options,
                # Nobody streams a scheduled or resumed refresh, but a user who
                # opens the briefing while one runs polls /refresh/status —
                # without this they watch "Starting refresh" for the whole
                # pipeline. It also keeps the durable job row's heartbeat and
                # last-stage moving, so a resumed run that dies again still
                # records where (#499), and stops the run early if the flight
                # is moved/deleted meanwhile.
                progress_callback=_gated_progress(flight_row.id),
            )

            # Capture timing before unregister
            queue_wait, total_elapsed = refresh_registry.get_timing(flight_row.id)
            result.usage.elapsed_seconds = total_elapsed
            result.usage.queue_wait_seconds = queue_wait
            result.usage.triggered_by = triggered_by

            meta = _finalize_refresh(
                flight_row.id, flight, fetch_ts, pack_path, result, db,
                user_id=user_id,
                as_of_time=resolved_as_of,
            )
            db.commit()
        except Exception as exc:
            # A flight moved/deleted mid-run surfaces as FlightGoneError so
            # every caller (scheduler, trip, resume) records it as abandoned
            # rather than failed; anything else propagates unchanged.
            if discard_refresh_for_gone_flight(flight_row.id, pack_path, exc):
                if isinstance(exc, FlightGoneError):
                    raise
                raise FlightGoneError(flight_row.id) from exc
            raise

        # Inside the live window, the new pack's live layer before notifying
        # (#898). The preflight slot's flight-day brief refreshes it again
        # right after: a duplicate fetch, accepted as cheap.
        _post_refresh_live_update(
            flight_row.id, db_path, as_of_time=resolved_as_of,
            progress_callback=lambda stage, detail=None: (
                refresh_registry.update_progress(flight_row.id, stage, detail)
            ),
        )

        # Briefing-refresh notifications (email + APNs push) fire from the shared
        # ``_notify_refresh_complete`` sink AFTER commit, so the same hook covers
        # auto / in-app / Siri / MCP refreshes without notifying about a pack that
        # could still roll back or holding the transaction open across network
        # I/O. A scheduled refresh normally has no one watching, so presence
        # (read inside the sink) is false and it notifies — unless a user happens
        # to be on that flight's briefing polling status as it lands.
        if notify:
            _notify_refresh_complete(
                db, flight, meta, pack_path, user_id=user_id,
            )
        return True

    finally:
        db.close()


def _flight_day_brief(
    flight_row: FlightRow,
    app_state,
    user_id: str,
    *,
    refreshed: bool,
    present: bool = False,
) -> bool:
    """Send the T-2h flight-day brief for one flight (#753; called in a thread).

    Runs after the preflight slot's ``_auto_refresh_one``, whatever it
    decided: on the latest pack (the one it just built, or the existing one
    when the gate declined), the observed layer is refreshed so ``live.json``
    is anchored to the pack the email describes — a new pack resets the live
    layer, and the email must not describe the old one — then the Observed
    highlight is written if it is due, then the brief goes out.

    Uses ``run_realtime_refresh`` and ``ensure_highlight`` directly, never
    ``LiveTick``: the live-alert push (#754) fires only from the tick, so this
    refresh never pushes an alert. Each step degrades on its own: a failed
    observed refresh sends the brief from whatever live layer is stored, a
    missing highlight just omits its line. Returns True when a channel was
    attempted.
    """
    from weatherbrief.api.packs import _profile_cloud_source
    from weatherbrief.notify.dispatch import effective_notify_override, notify_flight_day
    from weatherbrief.storage.flights import (
        _resolve_artifact_path, _row_to_flight, ensure_utc, list_packs,
    )
    from weatherbrief.tasks.live_layer import (
        LIVE_FROZEN_FILE, flight_dir_for_pack, live_for_pack, live_summary,
    )

    db = SessionLocal()
    try:
        flight = _row_to_flight(flight_row)
        packs = list_packs(db, flight_row.id)
        if not packs or not packs[0].artifact_path:
            logger.warning("Flight-day brief: no pack for %s, nothing to send", flight_row.id)
            return False
        latest = packs[0]
        pack_dir = Path(_resolve_artifact_path(latest.artifact_path))
        flight_dir = flight_dir_for_pack(pack_dir)

        db_path = getattr(app_state, "db_path", "")
        frozen = (flight_dir / LIVE_FROZEN_FILE).exists()
        if not db_path or frozen:
            # Traceable when "Observed now" is stale or empty in the email.
            logger.warning(
                "Flight-day brief: observed refresh skipped for %s (%s); sending from the stored layer",
                flight_row.id, "live layer frozen" if frozen else "AIRPORTS_DB not configured",
            )
        else:
            from weatherbrief.tasks.route_weather import run_realtime_refresh

            try:
                run_realtime_refresh(
                    pack_dir, db_path,
                    cloud_source=_profile_cloud_source(db, flight_row, user_id),
                    flight_id=flight_row.id,
                    pack_timestamp=ensure_utc(latest.fetch_timestamp).isoformat(),
                )
            except Exception:
                logger.warning(
                    "Flight-day brief: observed refresh failed for %s", flight_row.id,
                    exc_info=True,
                )

            try:
                from weatherbrief.tasks.live_highlight import (
                    charge_highlight, ensure_highlight, highlight_enabled,
                )

                layer = live_for_pack(pack_dir)
                if highlight_enabled() and layer is not None:
                    outcome = ensure_highlight(flight_dir, layer)
                    charge_highlight(db, user_id, flight_row.id, outcome.usage)
                    db.commit()
            except Exception:
                logger.warning(
                    "Flight-day brief: highlight failed for %s", flight_row.id, exc_info=True,
                )
                db.rollback()

        sent = notify_flight_day(
            db, flight, latest, pack_dir,
            user_id=user_id,
            refreshed=refreshed,
            # The brief goes to the flight's owner: everything (#760).
            live=live_summary(pack_dir, position_sharing="full"),
            present=present,
            override=effective_notify_override(db, flight),
        )
        db.commit()
        return sent
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Verification loop
# ---------------------------------------------------------------------------


async def run_verification_loop(app_state) -> None:
    """Collect METAR/TAF observations for active flights.

    Polls every 10 minutes for flights in their observation window
    (departure-1h to flight_end+1h) and archives METAR/TAF data. Half-way
    between two cycles, the live tick runs again for the started flights
    only (#812), so they tick every 5 minutes.
    """
    logger.info("Verification loop started (poll every %ds)", _VERIF_POLL_SECONDS)
    await asyncio.sleep(_VERIF_STARTUP_DELAY_SECONDS)

    while True:
        try:
            await asyncio.to_thread(_run_verification_once, app_state)
        except Exception:
            logger.error("Verification cycle failed", exc_info=True)
        await asyncio.sleep(_STARTED_TICK_SECONDS)
        try:
            await asyncio.to_thread(_run_started_tick_once, app_state)
        except Exception:
            logger.error("Started-flights live tick failed", exc_info=True)
        await asyncio.sleep(_VERIF_POLL_SECONDS - _STARTED_TICK_SECONDS)


def _run_started_tick_once(app_state) -> None:
    """The live tick for started flights only (#812; called in a thread).
    No verification fetch to share: the tick fetches its own reports, one
    batch whatever the number of flights."""
    db_path = getattr(app_state, "db_path", "")
    if not db_path:
        return

    from weatherbrief.tasks.live_tick import LiveTick, live_enabled

    if not live_enabled():
        return
    db = SessionLocal()
    try:
        LiveTick().run(db, db_path, started_only=True)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _run_verification_once(app_state) -> None:
    """Execute a single verification collection cycle (called in a thread).

    The live-layer tick (#637) rides the same cycle: verification's METAR/TAF
    fetch feeds the tick's shared cache, then every flight in its live window
    gets its live layer refreshed from it. The tick runs even when the
    verification pass raised, and its own failure never fails the cycle.
    """
    db_path = getattr(app_state, "db_path", "")
    if not db_path:
        return

    from weatherbrief.tasks.live_tick import LiveTick, live_enabled
    from weatherbrief.tasks.verification import collect_and_store

    tick = LiveTick() if live_enabled() else None
    db = SessionLocal()
    try:
        try:
            result = collect_and_store(
                db, db_path, report_sink=tick.sink if tick is not None else None,
            )
            if result["flights"] > 0:
                logger.info(
                    "Verification cycle: %d flight(s), %d airport(s), "
                    "%d observation(s) stored, %d finalized",
                    result["flights"], result["airports"],
                    result["observations"], result["finalized"],
                )
        except Exception:
            db.rollback()
            if tick is None:
                raise
            logger.error("Verification cycle failed; running the live tick anyway", exc_info=True)
        if tick is not None:
            try:
                tick.run(db, db_path)
            except Exception:
                db.rollback()
                logger.error("Live tick failed", exc_info=True)
            # After the tick, so a landing it just committed closes the
            # window on this cycle (#1023).
            try:
                from weatherbrief.tasks.debrief_close import run_debrief_close

                run_debrief_close(db)
            except Exception:
                db.rollback()
                logger.error("Debrief close failed", exc_info=True)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Digest loop
# ---------------------------------------------------------------------------


async def run_digest_loop(app_state) -> None:
    """Send daily verification digest email at a fixed UTC hour.

    Waits until the target hour (default 06:00 UTC), sends the digest,
    then sleeps until the same hour the next day.
    """
    target_hour = int(os.environ.get("DIGEST_HOUR_UTC", "8"))
    logger.info("Digest loop started (daily at %02d:00 UTC)", target_hour)
    await asyncio.sleep(_DIGEST_STARTUP_DELAY_SECONDS)

    while True:
        now = datetime.now(timezone.utc)
        next_run = now.replace(hour=target_hour, minute=0, second=0, microsecond=0)
        if next_run <= now:
            next_run += timedelta(days=1)
        wait_seconds = (next_run - now).total_seconds()
        logger.info("Digest: next send at %s (in %.0fs)", next_run.isoformat(), wait_seconds)
        await asyncio.sleep(wait_seconds)

        try:
            await asyncio.to_thread(_run_digest_once)
        except Exception:
            logger.error("Digest cycle failed", exc_info=True)


def _run_digest_once() -> None:
    """Execute a single admin digest send (called in a thread)."""
    from weatherbrief.notify.admin_digest_email import send_admin_digest
    from weatherbrief.notify.admin_email import get_admin_emails
    from weatherbrief.tasks.admin_digest_stats import get_admin_digest_data

    admin_emails = get_admin_emails()
    if not admin_emails:
        logger.debug("Digest: no admin emails configured, skipping")
        return

    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=24)
    date_label = now.strftime("%Y-%m-%d")
    base_url = os.environ.get("WEATHERBRIEF_BASE_URL", "https://weather.flyfun.aero")

    db = SessionLocal()
    try:
        data = get_admin_digest_data(
            db, since, now, period_label=date_label, base_url=base_url,
        )
        send_admin_digest(admin_emails, data)
        logger.info("Admin digest: sent to %d admin(s)", len(admin_emails))
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Edge alert loop
# ---------------------------------------------------------------------------


async def run_edge_alert_loop(app_state) -> None:
    """Mail the admins each new edge alert, within minutes of the attack."""
    from weatherbrief.tasks.edge_alerts import mail_new_edge_alerts

    logger.info("Edge alert loop started (every %ds)", _EDGE_ALERT_POLL_SECONDS)
    await asyncio.sleep(_EDGE_ALERT_STARTUP_DELAY_SECONDS)
    while True:
        try:
            await asyncio.to_thread(mail_new_edge_alerts)
        except Exception:
            logger.error("Edge alert check failed", exc_info=True)
        await asyncio.sleep(_EDGE_ALERT_POLL_SECONDS)


# ---------------------------------------------------------------------------
# Retention loop
# ---------------------------------------------------------------------------


async def run_retention_loop(app_state) -> None:
    """Periodic retention — started as an asyncio task from app lifespan.

    Runs once per day, purging old pack artifacts according to the
    tiered retention policy (see :mod:`weatherbrief.tasks.retention`).
    """
    logger.info("Retention loop started (every %ds)", _RETENTION_INTERVAL_SECONDS)
    await asyncio.sleep(_RETENTION_STARTUP_DELAY_SECONDS)

    while True:
        try:
            await asyncio.to_thread(_run_retention_once)
        except Exception:
            logger.error("Retention cycle failed", exc_info=True)
        await asyncio.sleep(_RETENTION_INTERVAL_SECONDS)


def _run_retention_once() -> None:
    """Execute a single retention pass (called in a thread)."""
    from weatherbrief.tasks.retention import RetentionConfig, run_retention

    db = SessionLocal()
    try:
        config = RetentionConfig.from_env()
        run_retention(db, config)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    # Purge expired magic-link tokens and old consume-attempt rows.
    # flyfun-common ships the helper but does not schedule — consumer
    # apps own the cadence. 24h cutoff: tokens themselves expire in
    # 15 min, but we keep recent rows in-window so the rate limiter
    # has data to count against.
    try:
        from flyfun_common.auth.magic_link import purge_expired_magic_link_tokens

        db = SessionLocal()
        try:
            deleted = purge_expired_magic_link_tokens(db, older_than_hours=24)
            db.commit()
            if deleted:
                logger.info("Purged %d expired magic-link tokens", deleted)
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
    except Exception:
        logger.error("Magic-link token purge failed", exc_info=True)

    # Signup log (#1065): the limits look back 7 days; 90 days of history
    # for the admin digest and investigations.
    try:
        from flyfun_common.auth import purge_old_signup_events

        db = SessionLocal()
        try:
            deleted = purge_old_signup_events(db)
            db.commit()
            if deleted:
                logger.info("Purged %d old signup events", deleted)
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
    except Exception:
        logger.error("Signup event purge failed", exc_info=True)

    # Purge old ECMWF deliveries. Readers always pick max(base_time) of
    # ready runs, so older inits are never consulted; 36 h keeps the latest
    # run plus ~24 h of prior runs as headroom for in-flight deliveries.
    try:
        from weatherbrief.fetch.grib.ecmwf_watcher import purge_old_ecmwf_deliveries

        purge_old_ecmwf_deliveries(max_age_hours=36)
    except Exception:
        logger.error("ECMWF delivery purge failed", exc_info=True)

    # Purge old GRIB download cache; per-model TTL in MODEL_TTL_SECONDS plus the
    # size cap (issue #475). This daily pass enforces the cap (enforce_cap=True)
    # — the expensive recursive size walk belongs on a schedule, not the
    # per-briefing enrichment path — and also collects models with no live
    # traffic (e.g. icon-d2 when precache is disabled). The warm loop enforces
    # the cap more frequently after each warm.
    try:
        from weatherbrief.fetch.grib.cache import purge_old_runs

        data_dir = paths.data_dir()
        for model in ("gfs", "icon-eu", "icon-d2", "hrrr", "arome", "ukv"):
            removed = purge_old_runs(data_dir, model=model, enforce_cap=True)
            if removed:
                logger.info("Purged %d old %s GRIB cache dirs", removed, model)
    except Exception:
        logger.error("GRIB cache purge failed", exc_info=True)

    # Surface-chart caches (#1116): with WB_CHARTS_KEEP_GB, the newest cycles
    # of DWD / Met Office / Météo-France within that disk budget; unset, the
    # old backstop (count eviction lives in each refresh; DWD cycles older
    # than 14 days are wiped here).
    try:
        from weatherbrief.tasks.chart_collect import enforce_chart_retention

        evicted = enforce_chart_retention(paths.data_dir())
        for slug, names in evicted.items():
            logger.info("Chart retention: evicted %d %s cycles", len(names), slug)
    except Exception:
        logger.error("Chart cache retention failed", exc_info=True)

    # Verification data tiering (#522), in dependency order:
    #
    #   1. airport summary rollups        — the climatology gate raw pruning
    #                                       requires
    #   2. verification monthly rollup    — Phase 4, gated off by default
    #   3. Parquet archive                — Phase 2, gated off by default;
    #                                       writes the manifests step 4 needs
    #   4. raw prune                      — Phase 3, no-op until
    #                                       VERIFICATION_RAW_RETENTION_DAYS < 9999
    #
    # Order matters between 3 and 4 only: nothing is deletable before it is
    # archived. Each step is wrapped independently so a single failure doesn't
    # skip the others — and a failed archive simply leaves its month
    # undeletable, which is the safe direction.
    try:
        from weatherbrief.tasks.airport_summary import (
            rollup_all_complete_days,
            rollup_all_complete_months,
        )

        db = SessionLocal()
        try:
            n_months = rollup_all_complete_months(db)
            n_days = rollup_all_complete_days(db)
            db.commit()
            if n_months or n_days:
                logger.info(
                    "Airport summary rollup: %d months, %d days",
                    n_months, n_days,
                )
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
    except Exception:
        logger.error("Airport summary rollup failed", exc_info=True)

    try:
        from weatherbrief.tasks.verification_rollup import (
            prune_daily_stats,
            run_monthly_rollup,
        )
        from weatherbrief.tasks.verification_tiering import monthly_rollup_enabled

        if monthly_rollup_enabled():
            db = SessionLocal()
            try:
                n = run_monthly_rollup(db)
                # Ageing out daily stats is a separate opt-in (default 0) and
                # runs after the monthly rollup on purpose: it refuses to
                # prune a month the rollup hasn't summarised, so doing it in
                # this order means a month becomes prunable in the same pass
                # that makes it safe to prune.
                pruned = prune_daily_stats(db)
                db.commit()
                if n or pruned:
                    logger.info(
                        "Verification monthly rollup: %d rows, "
                        "daily-stats pruned: %d rows", n, pruned,
                    )
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()
    except Exception:
        logger.error("Verification monthly rollup failed", exc_info=True)

    try:
        from weatherbrief.tasks.archive import run_archive
        from weatherbrief.tasks.verification_tiering import archive_enabled

        if archive_enabled():
            db = SessionLocal()
            try:
                result = run_archive(db)
                db.commit()
                written = {k: v for k, v in result["archived"].items() if v}
                if written or result["errors"]:
                    logger.info(
                        "Verification archive: %s (errors=%d)",
                        written or "nothing new", result["errors"],
                    )
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()
    except Exception:
        logger.error("Verification archive failed", exc_info=True)

    try:
        from weatherbrief.tasks.retention import prune_raw_observations

        db = SessionLocal()
        try:
            result = prune_raw_observations(db)
            db.commit()
            if any(v for v in result.values()):
                logger.info(
                    "Raw retention: pruned obs=%d scores=%d taf=%d map=%d",
                    result["observations"], result["scores"],
                    result["taf_scores"], result["map_rows"],
                )
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
    except Exception:
        logger.error("Raw observation retention failed", exc_info=True)


# ---------------------------------------------------------------------------
# METAR ingest, forecast fetch, and standalone verification loops
#
# Three independent loops driven by the standalone subsystem:
#
#   * METAR ingest fires every 30 min at :00/:30 sharp. Most EU airports
#     issue METARs at HH:20/HH:50, so by HH:00/HH:30 aviationweather has
#     fully absorbed them. Pulls METAR/TAF for the watchlist and upserts
#     into verification_observations. Source tag: 'metar_ingest'.
#   * Forecast fetch fires at FORECAST_FETCH_HOURS_UTC + 15 min (07:15/19:15)
#     so Open-Meteo GFS (~+6h45m) and ECMWF direct (~+6h40m) deliveries have
#     landed. Additionally waits up to 15 min more if a marker's next_expected
#     is within the window. Stores fresh snapshots only.
#   * Verification fires at VERIFICATION_HOURS_UTC + 15 min (e.g. 06:15,
#     09:15, ...) so the HH:00 METAR ingest has fully landed. Reads
#     observations + snapshots already in DB and scores them — does NOT
#     call aviationweather.gov (METAR ingest owns that).
#
# Decoupled so observations accumulate continuously, scoring runs on a
# synoptic cadence, and forecast fetch waits for the late ECMWF delivery.
# ---------------------------------------------------------------------------


async def run_metar_ingest_loop(app_state) -> None:
    """Fetch METAR/TAF for the airport watchlist every 30 min.

    Disableable via ``DISABLE_METAR_INGEST=1`` env var.
    """
    if os.environ.get("DISABLE_METAR_INGEST", "").strip() in ("1", "true"):
        logger.info("METAR ingest disabled via env var")
        return

    logger.info(
        "METAR ingest loop started (every %ds, offset +%ds)",
        _METAR_INGEST_INTERVAL_SECONDS, _METAR_INGEST_OFFSET_SECONDS,
    )
    await asyncio.sleep(_METAR_INGEST_STARTUP_DELAY_SECONDS)

    archive_task: asyncio.Task | None = None
    try:
        while True:
            try:
                sleep_secs = _seconds_until_next_30min_boundary(
                    _METAR_INGEST_OFFSET_SECONDS,
                )
                logger.info(
                    "METAR ingest: sleeping %ds until next ingest tick", sleep_secs,
                )
                await asyncio.sleep(sleep_secs)
                await asyncio.to_thread(_run_metar_ingest_once, app_state)
                archive_task = _start_observed_archive(app_state, archive_task)
                # Advance past the current bucket so we don't re-trigger immediately
                await asyncio.sleep(60)
            except Exception:
                logger.error("METAR ingest cycle failed", exc_info=True)
                await asyncio.sleep(900)
    finally:
        if archive_task is not None and not archive_task.done():
            archive_task.cancel()


def _start_observed_archive(
    app_state, previous: asyncio.Task | None,
) -> asyncio.Task | None:
    """Launch the observed archive beside the ingest loop, never inline.

    A separate task so a slow or wedged archive child cannot delay the next
    METAR tick. At most one at a time: if the previous run is still going,
    this tick's work is left to it (it picks up every pending frame anyway).
    Two skipped ticks in a row is a warning: CTTH frames are kept for one hour,
    so a run wedged that long is about to lose cloud tops.
    """
    global _observed_archive_skipped_ticks
    if previous is not None and not previous.done():
        _observed_archive_skipped_ticks += 1
        log = logger.warning if _observed_archive_skipped_ticks >= 2 else logger.info
        log(
            "Observed archive: previous run still in progress (%d tick(s) skipped), "
            "not starting another",
            _observed_archive_skipped_ticks,
        )
        return previous
    _observed_archive_skipped_ticks = 0
    return asyncio.create_task(_run_observed_archive_after_ingest(app_state))


async def _run_observed_archive_after_ingest(app_state) -> None:
    """Archive observed conditions at the watchlist (#575), after METAR ingest.

    Rides the ingest tick so observations of both kinds land on the same
    30-minute cadence. Every 30 min is also what the frame store's retention
    demands: CTTH frames are kept for one hour, so a slower cadence would lose
    cloud tops outright.

    Never raises: a failure here must not push the METAR loop into its
    15-minute error back-off. Runs in a child process for the same reason the
    standalone cycles do (#236) — a sampled frame's window is tens to hundreds
    of MB transient, and the uvicorn heap never gives a peak back.
    """
    from weatherbrief.tasks.verification_tiering import observed_archive_enabled

    if not observed_archive_enabled():
        return
    try:
        if not _standalone_subprocess_enabled():
            await asyncio.to_thread(_run_observed_archive_once, app_state)
            return
        cmd = [
            sys.executable, "-m", "weatherbrief.verify",
            "observed-archive", "run", "--background",
        ]
        proc = await asyncio.create_subprocess_exec(*cmd)
        try:
            returncode = await asyncio.wait_for(
                proc.wait(), timeout=_OBSERVED_ARCHIVE_TIMEOUT_S,
            )
        except asyncio.TimeoutError:
            logger.error(
                "Observed archive subprocess exceeded %ds, killed",
                _OBSERVED_ARCHIVE_TIMEOUT_S,
            )
            await _terminate_subprocess(proc)
            return
        except asyncio.CancelledError:
            if proc.returncode is None:
                proc.terminate()
            raise
        if returncode != 0:
            logger.error("Observed archive subprocess exited with code %d", returncode)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.error("Observed archive run failed", exc_info=True)


def _run_observed_archive_once(app_state) -> None:
    """In-process observed archive run (``STANDALONE_SUBPROCESS=0`` rollback)."""
    db_path = getattr(app_state, "db_path", "")
    if not db_path:
        logger.warning("Observed archive: no AIRPORTS_DB configured")
        return

    from weatherbrief.tasks.airport_watchlist import (
        get_configs_dir,
        load_watchlist_with_coords,
    )
    from weatherbrief.tasks.observed_archive import (
        run_observed_archive,
        stations_from_watchlist,
    )

    stations = stations_from_watchlist(
        load_watchlist_with_coords(get_configs_dir(), db_path)
    )
    if not stations:
        return
    result = run_observed_archive(stations)
    logger.info(
        "Observed archive: frames %s, compacted %s, %d errors",
        result.frames, result.compacted, len(result.errors),
    )


def _seconds_until_next_30min_boundary(offset_seconds: int) -> float:
    """Seconds until the next ``:offset_minutes`` past either ``:00`` or ``:30``.

    For ``offset_seconds=300`` (5 min), fires at ``HH:05`` and ``HH:35``.
    Must be ``< 1800`` (30 min) — anything larger lands in the next bucket
    and would silently overflow ``minute=30+offset_minutes`` past 59.
    """
    if not 0 <= offset_seconds < 1800:
        raise ValueError(
            f"offset_seconds must be in [0, 1800), got {offset_seconds}"
        )
    now = datetime.now(timezone.utc)
    offset_minutes = offset_seconds // 60
    candidates = [
        now.replace(minute=offset_minutes, second=0, microsecond=0),
        now.replace(minute=30 + offset_minutes, second=0, microsecond=0),
    ]
    candidates = [c for c in candidates if c > now]
    if candidates:
        return (min(candidates) - now).total_seconds()
    # Both offsets in this hour have passed — first slot of the next hour
    next_hour = (now + timedelta(hours=1)).replace(
        minute=offset_minutes, second=0, microsecond=0,
    )
    return (next_hour - now).total_seconds()


def _run_metar_ingest_once(app_state) -> None:
    """Execute a single METAR ingest cycle (called in a thread)."""
    db_path = getattr(app_state, "db_path", "")
    if not db_path:
        logger.warning("METAR ingest: no AIRPORTS_DB configured")
        return

    from weatherbrief.tasks.airport_watchlist import (
        get_configs_dir,
        load_watchlist_with_coords,
    )
    from weatherbrief.tasks.standalone_verification import run_metar_ingest_cycle

    try:
        airports = load_watchlist_with_coords(get_configs_dir(), db_path)
    except FileNotFoundError:
        logger.warning(
            "METAR ingest: airport watchlist not found. "
            "Run: python -m weatherbrief.verify discover"
        )
        return

    if not airports:
        logger.warning("METAR ingest: empty watchlist")
        return

    result = run_metar_ingest_cycle(airports, db_path)
    logger.info(
        "METAR ingest cycle: %d airports, %d new observations (%dms)",
        result["airports"], result["observations_stored"], result["duration_ms"],
    )


# ---------------------------------------------------------------------------
# Forecast fetch + standalone verification loops
# ---------------------------------------------------------------------------


async def run_forecast_fetch_loop(app_state) -> None:
    """Fetch standalone forecast snapshots at configured fetch hours.

    Disableable via DISABLE_FORECAST_FETCH=1 env var.
    """
    from weatherbrief.tasks.standalone_verification import FORECAST_FETCH_HOURS_UTC

    if os.environ.get("DISABLE_FORECAST_FETCH", "").strip() in ("1", "true"):
        logger.info("Forecast fetch disabled via env var")
        return

    logger.info(
        "Forecast fetch loop started (fetch hours: %s UTC)",
        FORECAST_FETCH_HOURS_UTC,
    )
    await asyncio.sleep(_STANDALONE_STARTUP_DELAY_SECONDS)

    # A restart inside a fetch hour's artifact window (a deploy at 19:02, say)
    # would otherwise sleep to the NEXT fetch hour and silently drop this one:
    # the node's artifact sits in the inbox un-ingested, no local fallback runs
    # and no healthcheck fails. Resume the interrupted slot instead.
    resume_slot = _forecast_slot_in_window(FORECAST_FETCH_HOURS_UTC)
    if resume_slot is not None and await asyncio.to_thread(
        _forecast_slot_done, resume_slot,
    ):
        resume_slot = None

    while True:
        try:
            if resume_slot is not None:
                elapsed = (datetime.now(timezone.utc) - resume_slot).total_seconds()
                logger.warning(
                    "Forecast fetch: resuming the %s slot interrupted by a "
                    "restart (%d min in)",
                    resume_slot.strftime("%H:%MZ"), elapsed // 60,
                )
                resume_slot = None
            else:
                sleep_secs = _seconds_until_next_sample_hour(
                    FORECAST_FETCH_HOURS_UTC,
                )
                logger.info(
                    "Forecast fetch: sleeping %ds until next fetch hour", sleep_secs,
                )
                await asyncio.sleep(sleep_secs)
                elapsed = 0.0
            # Anchored to the top of the hour even when resuming, so both the
            # artifact deadline and the fallback offset keep their HH:MM marks.
            hour_start = time.monotonic() - elapsed
            # Compute offload first: if a node delivers this cycle's artifact,
            # ingesting it replaces the local cycle entirely. Polls from the top
            # of the hour, so the node's HH:15 start has the whole window to
            # land. A no-op (returns immediately) when no inbox is mounted.
            if not await _try_ingest_snapshot_artifact(
                wait_seconds=max(0.0, _ARTIFACT_WAIT_MAX_SECONDS - elapsed),
            ):
                # Sleep only the REMAINDER of the offset. Waiting for an artifact
                # has usually already consumed it, and the offset exists solely to
                # let the publishers land by HH:15 — sleeping a further 15 min at
                # the deadline would just delay the fallback for nothing.
                remaining = _FORECAST_FETCH_HOUR_OFFSET_SECONDS - (
                    time.monotonic() - hour_start
                )
                if remaining > 0:
                    await asyncio.sleep(remaining)
                await _wait_for_marker_freshness(
                    _FORECAST_FETCH_FRESHNESS_WAIT_MAX_SECONDS
                )
                await _run_standalone_cycle_supervised(
                    app_state,
                    fetch_forecasts=True,
                    score_observations=False,
                )
            await asyncio.sleep(60)  # advance past the current hour
        except Exception:
            logger.error("Forecast fetch cycle failed", exc_info=True)
            await asyncio.sleep(900)


def _expected_cycle_init(now: datetime | None = None) -> datetime:
    """The model init this fetch cycle should be delivering (00Z or 12Z, today).

    Floors to the last 12-hourly synoptic boundary, so the 07Z cycle expects 00Z
    and the 19Z cycle expects 12Z. Yesterday's leftover artifact therefore fails
    the comparison and cannot be mistaken for this cycle's work.
    """
    now = now or datetime.now(timezone.utc)
    return now.replace(
        hour=(now.hour // 12) * 12, minute=0, second=0, microsecond=0, tzinfo=None,
    )


def _ingest_artifact_blocking(path: str) -> tuple[int, int]:
    """Import an artifact and rebuild the serving cache. Runs off the event loop.

    Returns (rows_inserted, rows_skipped). `ingest-artifact` upserts snapshots and
    writes the cycle row but does NOT refresh the forecast-map cache, so the map
    would keep serving the previous cycle without the rebuild.
    """
    from weatherbrief.tasks.snapshot_artifact import import_snapshots

    db = SessionLocal()
    try:
        result = import_snapshots(db, path)
    finally:
        db.close()

    airports_db = os.environ.get("AIRPORTS_DB", "")
    if airports_db:
        from weatherbrief.tasks.cache_builder import rebuild_all

        db = SessionLocal()
        try:
            rebuild_all(db, airports_db)
        finally:
            db.close()
    else:
        logger.warning(
            "Artifact ingested but AIRPORTS_DB is unset — forecast map cache "
            "not rebuilt; the map will serve the previous cycle"
        )
    return result.rows_inserted, result.rows_skipped


async def _ping_ingest_healthcheck(
    suffix: str = "", detail: str = "", env: str = "INGEST_HEALTHCHECK_URL",
) -> None:
    """Ping the ingest deadman, if one is configured. Never raises.

    The node's own deadman only proves it computed and pushed. It says nothing
    about whether the serving box ingested, so this closes the case where the
    node is green while the droplet silently falls back every cycle — the exact
    shape of a week-long outage that no monitor caught.

    Unset ``INGEST_HEALTHCHECK_URL`` means no pings at all, so dev and
    non-offload deployments are unaffected. A monitoring call must never be able
    to break the thing it monitors, hence the blanket except. ``env`` names the
    variable holding the URL, so each offloaded job (forecast cycle, Hewson
    precompute) alerts on its own check.
    """
    url = os.environ.get(env, "").strip()
    if not url:
        return
    try:
        import httpx

        await asyncio.to_thread(
            httpx.post, url.rstrip("/") + suffix, content=detail[:10_000],
            timeout=15,
        )
    except Exception:  # noqa: BLE001 — monitoring must never break the cycle
        # Never log the URL itself: it carries the ping key.
        logger.warning("Ingest healthcheck ping failed (non-fatal)", exc_info=True)


def _forecast_slot_in_window(
    fetch_hours: list[int], now: datetime | None = None,
) -> datetime | None:
    """The fetch hour whose artifact-wait window ``now`` falls inside, or None.

    The window runs from the top of the fetch hour for
    ``_ARTIFACT_WAIT_MAX_SECONDS`` — the span a restart can interrupt.
    """
    now = now or datetime.now(timezone.utc)
    for hour in fetch_hours:
        slot = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if slot <= now < slot + timedelta(seconds=_ARTIFACT_WAIT_MAX_SECONDS):
            return slot
    return None


def _forecast_slot_done(slot: datetime) -> bool:
    """Whether a forecast cycle (imported or local) already completed for ``slot``.

    Both write their ``verification_cycles`` row on success only, so a cycle the
    restart killed leaves nothing and the slot is correctly re-run.
    """
    from weatherbrief.db.models import VerificationCycleRow
    from weatherbrief.tasks.snapshot_artifact import IMPORT_CYCLE_SOURCE

    db = SessionLocal()
    try:
        row = db.execute(
            select(VerificationCycleRow.id).where(
                VerificationCycleRow.source.in_(
                    (IMPORT_CYCLE_SOURCE, "standalone_forecast"),
                ),
                VerificationCycleRow.started_at >= slot.replace(tzinfo=None),
            ).limit(1)
        ).first()
        return row is not None
    finally:
        db.close()


async def _try_ingest_snapshot_artifact(
    wait_seconds: float = _ARTIFACT_WAIT_MAX_SECONDS,
) -> bool:
    """Wait for an off-box node's artifact for this cycle and ingest it.

    Returns True when snapshots were ingested (so the caller skips the local
    cycle), False to fall back to computing locally. Returns False *immediately*
    when no inbox is configured, so deployments without compute offload keep
    their existing timing. ``wait_seconds`` is shorter than the full window when
    resuming a slot a restart interrupted, so the deadline stays at HH+1:20.
    """
    from weatherbrief.tasks.snapshot_artifact import (
        ArtifactValidationError,
        find_ingestable_artifact,
    )

    inbox = os.environ.get("SNAPSHOT_INBOX_DIR", _SNAPSHOT_INBOX_DIR_DEFAULT).strip()
    if not inbox or not os.path.isdir(inbox):
        return False

    min_init = _expected_cycle_init()
    deadline = time.monotonic() + wait_seconds
    # A corrupt drop must not be retried forever, nor block a good artifact that
    # arrives later in the same window.
    rejected: set[str] = set()
    logger.info(
        "Snapshot inbox %s: waiting up to %d min for an artifact with init >= %s",
        inbox, int(wait_seconds) // 60, min_init,
    )

    while True:
        path = await asyncio.to_thread(
            find_ingestable_artifact, inbox, min_init, skip=rejected,
        )
        if path:
            try:
                inserted, skipped = await asyncio.to_thread(
                    _ingest_artifact_blocking, path,
                )
                logger.info(
                    "Ingested off-box snapshots from %s (inserted=%d skipped=%d) "
                    "— skipping the local forecast cycle",
                    os.path.basename(path), inserted, skipped,
                )
                await _ping_ingest_healthcheck(
                    detail=f"ingested {os.path.basename(path)} "
                           f"inserted={inserted} skipped={skipped}",
                )
                return True
            except ArtifactValidationError:
                logger.warning(
                    "Rejected artifact %s; will keep waiting for another",
                    os.path.basename(path), exc_info=True,
                )
                rejected.add(path)
                continue
            except Exception:
                logger.error(
                    "Artifact ingest failed for %s — falling back to the local "
                    "cycle", os.path.basename(path), exc_info=True,
                )
                await _ping_ingest_healthcheck(
                    "/fail", f"ingest failed for {os.path.basename(path)}",
                )
                return False

        if time.monotonic() >= deadline:
            logger.warning(
                "No artifact with init >= %s after %d min — running the local "
                "forecast cycle as fallback", min_init,
                int(wait_seconds) // 60,
            )
            # /fail rather than letting the period lapse: falling back is a
            # definite event, so alert now instead of waiting out the grace
            # window. This is also what would surface a node whose schedule has
            # drifted off the ingest window (e.g. at a DST change) — it pushes
            # fine and pings its own deadman green, so nothing else would catch it.
            await _ping_ingest_healthcheck(
                "/fail", f"no artifact with init >= {min_init} — computing locally",
            )
            return False
        await asyncio.sleep(_ARTIFACT_POLL_INTERVAL_SECONDS)


async def _wait_for_marker_freshness(max_wait_seconds: float) -> None:
    """Sleep up to ``max_wait_seconds`` if a tracked marker is about to publish.

    For each (source, model) in :func:`_forecast_fetch_freshness_sources`, if
    its ``next_expected`` falls between *now* and *now+max_wait_seconds*, hold
    off until the latest such time so the fetch picks up the fresh init rather
    than the previous one. Capped at ``max_wait_seconds`` so a long-slipping
    provider doesn't block the cycle indefinitely.
    """
    from weatherbrief.fetch.freshness.markers import get_store

    store = get_store()
    now = datetime.now(timezone.utc)
    deadline = now + timedelta(seconds=max_wait_seconds)
    target = now
    waited_for: list[str] = []
    for source, model in _forecast_fetch_freshness_sources():
        marker = store.get_sync(source, model)
        if marker is None:
            continue
        if now < marker.next_expected <= deadline:
            if marker.next_expected > target:
                target = marker.next_expected
            waited_for.append(f"{source}/{model}@{marker.next_expected.isoformat()}")

    wait = (target - now).total_seconds()
    if wait > 0:
        logger.info(
            "Forecast fetch: freshness wait %.0fs for %s",
            wait, ", ".join(waited_for),
        )
        await asyncio.sleep(wait)


async def run_standalone_verification_loop(app_state) -> None:
    """Score METAR/TAF observations at configured verification hours.

    Reads forecast snapshots already in DB (populated by the fetch loop) —
    does not call Open-Meteo / GRIB. Disableable via
    DISABLE_STANDALONE_VERIFICATION=1 env var.
    """
    from weatherbrief.tasks.standalone_verification import VERIFICATION_HOURS_UTC

    if os.environ.get("DISABLE_STANDALONE_VERIFICATION", "").strip() in ("1", "true"):
        logger.info("Standalone verification disabled via env var")
        return

    logger.info(
        "Standalone verification loop started (verification hours: %s UTC)",
        VERIFICATION_HOURS_UTC,
    )
    await asyncio.sleep(_STANDALONE_STARTUP_DELAY_SECONDS)

    while True:
        try:
            sleep_secs = _seconds_until_next_sample_hour(VERIFICATION_HOURS_UTC)
            logger.info(
                "Standalone verification: sleeping %ds until next verification hour",
                sleep_secs,
            )
            await asyncio.sleep(sleep_secs)
            # Offset by 15 min so the HH:00 METAR ingest (~30-60s fetch) has
            # fully landed before scoring picks the nearest obs.
            await asyncio.sleep(_VERIFICATION_HOUR_OFFSET_SECONDS)
            await _run_standalone_cycle_supervised(
                app_state,
                fetch_forecasts=False,
                score_observations=True,
            )
            await asyncio.sleep(60)  # advance past the current offset
        except Exception:
            logger.error("Standalone verification cycle failed", exc_info=True)
            await asyncio.sleep(900)


def _seconds_until_next_sample_hour(sample_hours: list[int]) -> float:
    """Compute seconds until the next sample hour (top of the hour).

    If we are exactly on a sample hour, returns 0 so the cycle runs immediately.
    """
    now = datetime.now(timezone.utc)
    for hour in sorted(sample_hours):
        candidate = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if candidate >= now:
            return (candidate - now).total_seconds()

    # Next sample hour is tomorrow's first
    tomorrow = now + timedelta(days=1)
    first_hour = min(sample_hours)
    candidate = tomorrow.replace(hour=first_hour, minute=0, second=0, microsecond=0)
    return (candidate - now).total_seconds()


# Hard ceiling on a standalone cycle subprocess. Generous — forecast cycles
# run ~70 min in production — but finite: an in-process cycle that hung used
# to wedge its thread invisibly forever; the subprocess gets killed and logged.
_STANDALONE_SUBPROCESS_TIMEOUT_S = int(
    os.environ.get("STANDALONE_SUBPROCESS_TIMEOUT_S", str(3 * 3600))
)


def _standalone_subprocess_enabled() -> bool:
    """Rollback switch for subprocess cycle isolation (issue #236).

    ``STANDALONE_SUBPROCESS=0`` reverts to running cycles in-process via
    ``asyncio.to_thread`` — same pattern as ``GRIB_DECODE_PRIORITY_ENABLED``.
    """
    return os.environ.get("STANDALONE_SUBPROCESS", "").strip() not in ("0", "false")


async def _run_standalone_cycle_supervised(
    app_state,
    *,
    fetch_forecasts: bool,
    score_observations: bool,
) -> None:
    """Run one standalone cycle, isolated in a child process when enabled.

    Why a subprocess (issue #236): the forecast cycle's transient working set
    (concurrent Open-Meteo chunk parsing + 46K sounding analyses) ratchets the
    long-lived uvicorn process's heap high-water mark. CPython/glibc never
    return that peak to the OS, so it became permanent anon memory (~3 GB)
    that the host pushed to swap. A short-lived child returns the entire peak
    on exit. Side benefits: a hung cycle is killable, and an OOM mid-cycle
    kills the disposable child (which raises its own oom_score_adj via
    ``--background``) instead of the web process.

    The child is the existing CLI — ``python -m weatherbrief.verify
    standalone`` — so the production code path and manual/worktree debugging
    are literally the same command. Results flow through the DB exactly as
    before; ``--with-rollup`` moves the post-cycle rollup + cache rebuild
    into the child too, keeping their memory out of the parent as well.
    """
    db_path = getattr(app_state, "db_path", "")
    if not db_path:
        logger.warning("Standalone cycle: no AIRPORTS_DB configured")
        return

    if not _standalone_subprocess_enabled():
        await asyncio.to_thread(
            _run_standalone_once, app_state, fetch_forecasts, score_observations,
        )
        return

    if fetch_forecasts and score_observations:
        cycle_type, mode_flag = "full", None
    elif fetch_forecasts:
        cycle_type, mode_flag = "forecast", "--forecast-only"
    else:
        cycle_type, mode_flag = "light", "--light"

    cmd = [
        sys.executable, "-m", "weatherbrief.verify", "standalone",
        "--with-rollup", "--background",
    ]
    if mode_flag:
        cmd.append(mode_flag)

    # The child gets its own small process pool (#448 PR B): the forecast
    # cycle's dominant cost is ~56K GIL-bound sounding analyses, so the child
    # runs STANDALONE_ANALYSIS_WORKERS pool workers (default 2) for pooled
    # sounding batches + GRIB decode. This is a deliberate, bounded second
    # pool in the cgroup — the child and its workers are reniced
    # (--background), so interactive work preempts them, and a worker OOM
    # kills only the disposable child's pool, never the web app's. Set
    # STANDALONE_ANALYSIS_WORKERS=0 to restore the old inline behaviour.
    analysis_workers = os.environ.get("STANDALONE_ANALYSIS_WORKERS", "2").strip() or "2"
    env = {**os.environ, "GRIB_DECODE_WORKERS": analysis_workers}

    launched_at = datetime.now(timezone.utc)
    t_start = time.monotonic()
    logger.info(
        "Standalone %s cycle: launching subprocess (%s)",
        cycle_type, " ".join(cmd[2:]),
    )
    # stdout/stderr inherited — the child's log lines flow straight to the
    # container's log stream alongside the parent's.
    #
    # start_new_session puts the child in its own process group (#451) so we
    # can signal the whole tree. Without it, killing the child leaves its
    # sounding/decode pool workers — 275 MB–1 GB of anon memory apiece —
    # running in the same cgroup, reparented and unowned. That matters most on
    # the path we actually see in prod: the cgroup OOM killer SIGKILLs the
    # child (11 times in the 9 days to 2026-07-27), the supervisor observes
    # only a returncode, and the orphans it never hears about make the *next*
    # cycle likelier to die the same way.
    proc = await asyncio.create_subprocess_exec(*cmd, env=env, start_new_session=True)
    pgid = _child_pgid(proc)

    error_message: str | None = None
    try:
        returncode = await asyncio.wait_for(
            proc.wait(), timeout=_STANDALONE_SUBPROCESS_TIMEOUT_S,
        )
    except asyncio.TimeoutError:
        error_message = (
            f"standalone {cycle_type} subprocess exceeded "
            f"{_STANDALONE_SUBPROCESS_TIMEOUT_S}s, killed"
        )
        logger.error(error_message)
        try:
            await _terminate_subprocess(proc, pgid)
        except asyncio.CancelledError:
            # Cancelled (app shutdown) while waiting out the SIGTERM grace
            # period. A sibling `except CancelledError` would not catch this
            # (each try matches once), and another awaiting cleanup would
            # just re-open the race — escalate synchronously and re-raise.
            if proc.returncode is None:
                proc.kill()
            _killpg(
                pgid, signal.SIGKILL,
                f"app shutdown during {cycle_type} timeout kill",
            )
            raise
        returncode = proc.returncode
    except asyncio.CancelledError:
        # App shutdown: don't leave the cycle running against a stopping
        # container. terminate() is synchronous, so there is no window for a
        # second cancellation; the child exits on SIGTERM unreaped (the OS /
        # container teardown collects it), and the cycle is idempotent
        # end-to-end (UPSERT/dup-check) so the next fire re-does the
        # truncated work. The group SIGTERM covers the pool workers, which
        # the child's own teardown would otherwise have to outlive.
        if proc.returncode is None:
            proc.terminate()
        _killpg(pgid, signal.SIGTERM, f"app shutdown during {cycle_type} cycle")
        raise

    # The child is gone (clean exit, crash, OOM kill, or the timeout kill
    # above). Anything still alive in its group is by definition an orphaned
    # descendant of a process that no longer exists, so SIGKILL is the whole
    # cleanup. On the happy path the child's own
    # `shutdown_decode_pool(force=True)` (#450) already cleared them and this
    # signals nothing.
    _killpg(
        pgid, signal.SIGKILL,
        f"orphaned pool workers outlived the {cycle_type} cycle child "
        f"(rc={returncode})",
    )

    if returncode == 0:
        return

    if error_message is None:
        error_message = (
            f"standalone {cycle_type} subprocess exited with code {returncode}"
        )
        logger.error(error_message)
    _ensure_failed_cycle_recorded(cycle_type, launched_at, t_start, error_message)


def _child_pgid(proc: asyncio.subprocess.Process) -> int | None:
    """The child's process-group id, or None if it is already gone.

    Launched with ``start_new_session=True`` the child leads its own group, so
    this is just its pid — but read it from the OS rather than assuming, so a
    caller that drops ``start_new_session`` can't silently turn a group kill
    into a kill of whatever group the parent happens to be in.
    """
    try:
        pgid = os.getpgid(proc.pid)
    except OSError:  # already reaped, or no permission — nothing to signal
        return None
    if pgid == os.getpgrp():
        # Not a new session after all — signalling this group would hit the
        # supervisor itself. Refuse rather than shoot the web app.
        logger.warning(
            "Standalone child %d shares the supervisor's process group %d — "
            "skipping group cleanup",
            proc.pid, pgid,
        )
        return None
    return pgid


def _killpg(pgid: int | None, sig: int, reason: str) -> None:
    """Signal every survivor in the child's process group. Never raises.

    ``ProcessLookupError`` — the normal case after a clean cycle — means the
    group is already empty, i.e. nothing was orphaned. Only a signal that
    actually lands gets logged, so silence here means a clean cycle.

    Safe against pid reuse: Linux keeps a ``struct pid`` allocated for as long
    as any process uses it as its pgrp, so the number cannot be handed to a new
    process while the orphans we are aiming at are still alive. Once they exit
    the group is empty and the call is a no-op.
    """
    if pgid is None:
        return
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        return  # group empty — nothing to clean up
    except OSError as exc:
        logger.warning("Could not signal process group %d (%s): %s", pgid, reason, exc)
        return
    logger.warning(
        "Sent %s to process group %d (%s)", signal.Signals(sig).name, pgid, reason,
    )


async def _terminate_subprocess(
    proc: asyncio.subprocess.Process, pgid: int | None = None,
) -> None:
    """Terminate a child, escalating to SIGKILL after a 30 s grace period.

    The grace-period SIGTERM goes to the whole group when we know it: a pool
    worker that gets SIGTERM at the same time as its parent can exit tidily,
    whereas one that only learns of the death when its parent vanishes will sit
    in ``call_queue.get()`` (or a native cfgrib call) indefinitely.
    """
    if proc.returncode is not None:
        return
    proc.terminate()
    _killpg(pgid, signal.SIGTERM, "standalone cycle timeout: terminating the tree")
    try:
        await asyncio.wait_for(proc.wait(), timeout=30)
    except asyncio.TimeoutError:
        proc.kill()
        _killpg(pgid, signal.SIGKILL, "standalone cycle timeout: grace period expired")
        await proc.wait()


def _ensure_failed_cycle_recorded(
    cycle_type: str,
    launched_at: datetime,
    t_start: float,
    error_message: str,
) -> None:
    """Record a failed VerificationCycleRow unless the child already wrote one.

    The cycle records its own failures from inside the child
    (``_record_failed_cycle`` on the exception path), but a child killed by a
    signal — OOM kill, supervisor timeout — never reaches that path. Without
    this, such cycles would vanish from the ``verification_cycles`` audit
    trail, which the memory-anomaly baseline and admin dashboard rely on.
    """
    from weatherbrief.db.models import VerificationCycleRow
    from weatherbrief.tasks.standalone_verification import _record_failed_cycle

    source = f"standalone_{cycle_type}"
    try:
        db = SessionLocal()
        try:
            # Aware-UTC comparison param — same convention as the
            # _check_memory_anomaly baseline query on this table.
            existing = db.execute(
                select(VerificationCycleRow.id)
                .where(VerificationCycleRow.source == source)
                .where(VerificationCycleRow.started_at >= launched_at)
                .limit(1)
            ).scalar_one_or_none()
        finally:
            db.close()
    except Exception:
        logger.warning(
            "Could not check for existing %s cycle row", source, exc_info=True,
        )
        return
    if existing is not None:
        return
    _record_failed_cycle(
        launched_at, t_start, cycle_type, 0, error_message=error_message,
    )


def _run_standalone_once(
    app_state,
    fetch_forecasts: bool,
    score_observations: bool,
) -> None:
    """Execute a single standalone cycle (called in a thread).

    In-process fallback path (``STANDALONE_SUBPROCESS=0``) for
    :func:`_run_standalone_cycle_supervised`; the scheduled default runs the
    cycle in a subprocess instead.
    """
    db_path = getattr(app_state, "db_path", "")
    if not db_path:
        logger.warning("Standalone cycle: no AIRPORTS_DB configured")
        return

    # Standalone fetch/verification is the lowest-priority decode workload, so
    # a concurrent user refresh or auto-refresh always takes the next freed
    # worker slot ahead of it. Runs in asyncio.to_thread (context is copied),
    # so this set is isolated to the cycle. The explicit BACKGROUND on the
    # standalone-verification _dispatch_decode calls is belt-and-suspenders for
    # any decode that runs off this context.
    from weatherbrief.fetch.grib import DecodePriority, set_decode_priority
    set_decode_priority(DecodePriority.BACKGROUND)

    from weatherbrief.tasks.airport_watchlist import (
        get_configs_dir,
        load_watchlist_with_coords,
    )
    from weatherbrief.tasks.standalone_verification import (
        run_post_cycle_tasks,
        run_standalone_cycle,
    )

    try:
        airports = load_watchlist_with_coords(get_configs_dir(), db_path)
    except FileNotFoundError:
        logger.warning(
            "Standalone cycle: airport watchlist not found. "
            "Run: python -m weatherbrief.verify discover"
        )
        return

    if not airports:
        logger.warning("Standalone cycle: empty watchlist")
        return

    result = run_standalone_cycle(
        airports, db_path,
        fetch_forecasts=fetch_forecasts,
        score_observations=score_observations,
    )
    logger.info(
        "Standalone %s cycle: %d models, %d snapshots, "
        "%d observations, %d scores (%dms)",
        result["cycle_type"],
        result["models_fetched"], result["snapshots_stored"],
        result["observations_stored"], result["scores_created"],
        result["duration_ms"],
    )

    # Daily-stats rollup + dashboard cache rebuild. Shared with the CLI's
    # --with-rollup so the subprocess path behaves identically.
    run_post_cycle_tasks(db_path, result["cycle_type"])


# ---------------------------------------------------------------------------
# ECMWF delivery watcher loop
# ---------------------------------------------------------------------------


async def run_ecmwf_watcher_loop(app_state) -> None:
    """Watch for complete ECMWF deliveries — started as an asyncio task."""
    logger.info(
        "ECMWF watcher started (poll every %ds)", _ECMWF_WATCHER_POLL_SECONDS,
    )
    await asyncio.sleep(_ECMWF_WATCHER_STARTUP_DELAY_SECONDS)

    while True:
        try:
            newly_ready = await asyncio.to_thread(_run_ecmwf_watcher_once)
            if newly_ready:
                logger.info(
                    "ECMWF watcher: %d new run(s) ready: %s",
                    len(newly_ready),
                    ", ".join(bt.isoformat() for bt in newly_ready),
                )
        except Exception:
            logger.error("ECMWF watcher cycle failed", exc_info=True)
        await asyncio.sleep(_ECMWF_WATCHER_POLL_SECONDS)


def _run_ecmwf_watcher_once() -> list[datetime]:
    """Execute a single ECMWF completeness check (called in a thread)."""
    from weatherbrief.fetch.grib.ecmwf_watcher import check_ecmwf_completeness

    return check_ecmwf_completeness()


# ---------------------------------------------------------------------------
# Freshness marker loop (issue #108)
# ---------------------------------------------------------------------------


async def run_freshness_loop(app_state) -> None:
    """Marker-based freshness loop — started as an asyncio task.

    Bootstraps the in-memory ``MarkerStore`` from the registry, then runs a
    dynamic readiness check on each (source, model) only when its marker's
    ``next_expected`` has passed.  Most ticks are no-ops and produce no I/O.
    """
    from weatherbrief.fetch.freshness import LOOP_INTERVAL
    from weatherbrief.fetch.freshness.markers import get_store
    from weatherbrief.fetch.freshness.sources import all_tracked_sources

    poll_seconds = int(LOOP_INTERVAL.total_seconds())
    logger.info("Freshness loop started (poll every %ds)", poll_seconds)
    store = get_store()
    await store.bootstrap(all_tracked_sources())
    await asyncio.sleep(_FRESHNESS_LOOP_STARTUP_DELAY_SECONDS)

    while True:
        try:
            await _run_freshness_check_once()
        except Exception:
            logger.error("Freshness loop cycle failed", exc_info=True)
        await asyncio.sleep(poll_seconds)


async def _run_freshness_check_once() -> None:
    """Run a single freshness-loop tick.

    For every (source, model) marker:
    - If ``next_expected`` hasn't elapsed yet, just bump ``last_check``
      so the heartbeat stays fresh — no I/O.  Without this, sources whose
      next-expected is hours away would have stale heartbeats and force
      every freshness HTTP call into the inline-fallback (sync I/O on the
      event loop) until the loop got around to checking them.
    - Otherwise, run the dynamic ``check_source`` (offloaded to a thread)
      and either advance the marker or record a slip.

    An advance is also the moment we learn when a run actually landed, so it
    is where the durable ``model_delivery_log`` row is written (issue #515).
    The scheduler owns that write rather than ``MarkerStore.update``: the
    marker modules are deliberately I/O-free, and everything the row needs is
    already in hand here — the pre-update marker snapshot (for
    ``last_absent_at``), the registry expectation, and the instrument the
    dispatch used.
    """
    from weatherbrief.fetch.freshness.markers import get_store
    from weatherbrief.fetch.freshness.registry import expected_delivery_for_init
    from weatherbrief.fetch.freshness.sources import all_tracked_sources, check_source
    from weatherbrief.storage.model_delivery import record_delivery

    store = get_store()
    now = datetime.now(timezone.utc)
    for source, model in all_tracked_sources():
        marker = store.get_sync(source, model)
        if marker is None:
            continue
        if now < marker.next_expected:
            await store.mark_check(source, model, now=now)
            continue
        observed = await asyncio.to_thread(check_source, source, model)
        if observed is None:
            await store.mark_check(source, model, now=now)
            continue
        # Snapshot before ``update`` overwrites it: the last probe that came
        # back *without* this run is the lower bound on when it arrived.
        last_absent_at = marker.last_probe_at
        advanced = observed.init > marker.init
        await store.update(
            source, model, observed.init, now=now,
            published_at=observed.published_at,
            data_end=observed.data_end,
        )
        if advanced:
            # Expectation is frozen here, at observation time — recomputing it
            # later against recalibrated constants would erase the drift this
            # table exists to measure.
            await asyncio.to_thread(
                partial(
                    record_delivery,
                    source=source,
                    model=model,
                    cycle_init=observed.init,
                    expected_at=expected_delivery_for_init(source, observed.init),
                    published_at=observed.published_at,
                    detected_at=now,
                    last_absent_at=last_absent_at,
                    observed_via=observed.observed_via,
                )
            )


# ---------------------------------------------------------------------------
# Observed-frame collector loop (#574)
# ---------------------------------------------------------------------------
#
# One loop for four streams on three different cadences (radar 5 min, rain
# rate 15 min, lightning and cloud tops 10 min).  It ticks every minute and
# asks ``due_sources`` which streams should have published a frame we do not
# hold — so a 5-minute stream and a 15-minute one share a loop without either
# polling blind.
#
# Deliberately *not* aligned to :00: the CTTH pull moves ~71 MB every ten
# minutes and inbound peaks at ~34× the mean during the GRIB decode cycle.
# Nothing is network-bound at current levels, but there is no reason to stack
# them on the same second.

_OBSERVED_TICK_SECONDS = 60
_OBSERVED_STARTUP_DELAY_SECONDS = 45


async def run_observed_collect_loop(app_state) -> None:
    """Keep the observed-frame store current.

    Off unless ``WB_OBSERVED_ENABLED`` is set — the collector needs EUMETSAT
    credentials and a few hundred MB of disk, so a deployment opts in.
    ``WB_OBSERVED_SOURCES`` narrows the set (radar-only is a perfectly good
    half of the feature).
    """
    from weatherbrief.observed.collect import (
        collect_once,
        due_sources,
        enabled_sources,
        observed_enabled,
    )
    from weatherbrief.observed.frames import FrameStore

    if not observed_enabled():
        logger.info("Observed-frame collection disabled (WB_OBSERVED_ENABLED unset)")
        return

    try:
        sources = enabled_sources()
    except ValueError:
        logger.error("Observed-frame collection not started", exc_info=True)
        return

    store = FrameStore()
    logger.info(
        "Observed-frame collector started (sources: %s, tick %ds)",
        ", ".join(sources), _OBSERVED_TICK_SECONDS,
    )
    await asyncio.sleep(_OBSERVED_STARTUP_DELAY_SECONDS)
    volumes = None

    while True:
        try:
            volumes = await _collect_radar_volumes(volumes)
            due = await asyncio.to_thread(due_sources, store, sources=sources)
            if due:
                results = await asyncio.to_thread(
                    collect_once, store, sources=tuple(due)
                )
                for result in results:
                    if result.fetched or result.failed:
                        logger.info(
                            "Observed %s: %d fetched (%.1f MB), %d skipped, "
                            "%d not published, %d failed, %d purged%s",
                            result.source, result.fetched,
                            result.bytes_in / 1_000_000, result.skipped,
                            result.missing, result.failed, result.purged,
                            f" — {result.errors[0]}" if result.errors else "",
                        )
            await asyncio.sleep(_OBSERVED_TICK_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("Observed-frame collection cycle failed", exc_info=True)
            await asyncio.sleep(300)


async def _collect_radar_volumes(collector):
    """One pass of the single-site radar volume collector (#1093).

    Off unless ``WB_RADAR_VOLUMES``; fetches only the radars the live tick
    demanded, so with no live flight it is a file read. Never raises.
    Returns the collector to reuse (it remembers when each radar was listed).
    """
    try:
        from weatherbrief.observed.volumes import VolumeCollector, volumes_enabled

        if not volumes_enabled():
            return collector
        collector = collector or VolumeCollector()
        result = await asyncio.to_thread(collector.run)
        if result.fetched or result.failed:
            logger.info(
                "Radar volumes: %d radars, %d listed, %d fetched (%.1f MB), %d failed, %d purged%s",
                result.radars, result.listed, result.fetched, result.bytes_in / 1_000_000,
                result.failed, result.purged, f" — {result.errors[0]}" if result.errors else "",
            )
    except Exception:
        logger.error("Radar volume collection failed", exc_info=True)
    return collector


# ---------------------------------------------------------------------------
# Cell overlay ingest (#656)
# ---------------------------------------------------------------------------
#
# The home node rsyncs one display file per radar frame into CELLS_INBOX_DIR;
# this moves the valid ones into DATA_DIR/observed/cells/display and purges
# that store at 24 h. The inbox scan is a listing of a handful of names, so it
# runs every 5 s (#666: ingest latency was up to 30 s of a ~4.5-min budget);
# the purges, which list the whole 24-h store, once a minute.

_CELLS_INGEST_TICK_SECONDS = 5
_CELLS_PURGE_EVERY_TICKS = 12


async def run_cells_ingest_loop(app_state) -> None:
    """Ingest pushed cell display files.  Off unless ``WB_CELLS_INGEST_ENABLED``."""
    from weatherbrief.observed.cells_display import (
        DisplayStore,
        cells_ingest_enabled,
        inbox_dir,
        ingest,
        purge_rejected,
    )

    if not cells_ingest_enabled():
        logger.info("Cell overlay ingest disabled (WB_CELLS_INGEST_ENABLED unset)")
        return
    inbox = inbox_dir()
    store = DisplayStore()
    logger.info("Cell overlay ingest started (inbox %s, store %s)", inbox, store.root)
    if not inbox.is_dir():
        logger.warning("Cell overlay inbox %s does not exist yet; waiting for it", inbox)

    tick = 0
    while True:
        try:
            result = await asyncio.to_thread(ingest, inbox, store)
            purged = 0
            if tick % _CELLS_PURGE_EVERY_TICKS == 0:
                purged = await asyncio.to_thread(store.purge)
                purged += await asyncio.to_thread(purge_rejected, inbox)
            tick += 1
            if result.accepted or result.rejected or purged:
                logger.info(
                    "Cell overlay: %d ingested (%s), %d rejected, %d expired, %d purged",
                    len(result.accepted), result.accepted[-1] if result.accepted else "-",
                    len(result.rejected), result.expired, purged,
                )
            await asyncio.sleep(_CELLS_INGEST_TICK_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("Cell overlay ingest cycle failed", exc_info=True)
            await asyncio.sleep(300)


# ---------------------------------------------------------------------------
# Hewson precompute loop
# ---------------------------------------------------------------------------


async def run_hewson_precompute_loop(app_state) -> None:
    """Fire Hewson diagnostic precompute at fixed UTC hours.

    Runs at ``_HEWSON_SAMPLE_HOURS_UTC`` (08Z / 20Z by default), chosen to
    sit ~8 h after each ``00Z/12Z`` init, once Open-Meteo has published all 3
    models (ECMWF IFS is last, ~7.6 h after init). See
    ``designs/future/hewson-fields-aviation-advisories.md`` § 6.1.

    The heavy lifting is in :func:`weatherbrief.hewson.precompute.run_once`,
    which is also the CLI entry point — so debugging and ad-hoc re-runs
    exercise identical code.

    Disableable via ``DISABLE_HEWSON_PRECOMPUTE=1``.
    """
    if os.environ.get("DISABLE_HEWSON_PRECOMPUTE", "").strip() in ("1", "true"):
        logger.info("Hewson precompute disabled via env var")
        return

    logger.info(
        "Hewson precompute loop started (sample hours: %s UTC)",
        _HEWSON_SAMPLE_HOURS_UTC,
    )
    await asyncio.sleep(_HEWSON_STARTUP_DELAY_SECONDS)
    # Readers (fronts, map overlay) take the terrain cache as is; it is only
    # rewritten by a local precompute, which never runs while the node delivers
    # everything. Rebuild it now if the grid changed (#911).
    try:
        from weatherbrief.hewson.precompute import ensure_terrain_cache

        await asyncio.to_thread(ensure_terrain_cache)
    except Exception:
        logger.error("Hewson terrain cache check failed", exc_info=True)
    # Pick up anything the node pushed while this process was down (a deploy
    # inside the wait window would otherwise leave fronts a cycle stale).
    await _ingest_hewson_inbox_now()

    while True:
        try:
            sleep_secs = _seconds_until_next_sample_hour(_HEWSON_SAMPLE_HOURS_UTC)
            logger.info(
                "Hewson precompute: sleeping %ds until next sample hour",
                sleep_secs,
            )
            await asyncio.sleep(sleep_secs)
            # Compute offload first; only the models the node did not deliver
            # are computed here. None = no inbox mounted → compute everything.
            missing = await _try_ingest_hewson_snapshots()
            if missing is None:
                await asyncio.to_thread(_run_hewson_precompute_once)
            elif missing:
                await asyncio.to_thread(_run_hewson_precompute_once, sorted(missing))
            else:
                from weatherbrief.hewson.precompute import purge_old_snapshots

                await asyncio.to_thread(purge_old_snapshots)
            # Advance past the current sample hour before the next loop so
            # we don't re-trigger in the same minute.
            await asyncio.sleep(60)
        except Exception:
            logger.error("Hewson precompute cycle failed", exc_info=True)
            # Back off 15 min on failure (same as standalone verification)
            await asyncio.sleep(900)


def _hewson_inbox_dir() -> str | None:
    """The mounted Hewson inbox, or None when offload is not in use.

    In use = the inbox holds at least one model directory. The compose default
    mounts an empty dir whether or not a node exists, and an empty inbox must
    not cost every cycle a 30-min wait; once a node has pushed, its mirror keeps
    the model dirs even when it later goes dark, so the wait-then-fallback path
    still covers an outage.
    """
    from weatherbrief.hewson.precompute import DEFAULT_MODELS

    inbox = os.environ.get("HEWSON_INBOX_DIR", _HEWSON_INBOX_DIR_DEFAULT).strip()
    if not inbox or not os.path.isdir(inbox):
        return None
    if not any(os.path.isdir(os.path.join(inbox, m)) for m in DEFAULT_MODELS):
        return None
    return inbox


async def _ingest_hewson_inbox_now() -> None:
    """One immediate, non-waiting inbox pass. Never raises."""
    inbox = _hewson_inbox_dir()
    if not inbox:
        return
    from weatherbrief.hewson.inbox import ingest_inbox

    try:
        result = await asyncio.to_thread(ingest_inbox, inbox)
        if result.ingested:
            logger.info("Hewson inbox: startup pass ingested %s", result.ingested)
    except Exception:
        logger.error("Hewson inbox: startup pass failed", exc_info=True)


def _hewson_inbox_models() -> list[str]:
    """Models the node is expected to deliver (``HEWSON_INBOX_MODELS``)."""
    from weatherbrief.hewson.precompute import DEFAULT_MODELS

    raw = os.environ.get(_HEWSON_INBOX_MODELS_ENV, "").strip()
    if not raw:
        return list(DEFAULT_MODELS)
    wanted = {tok.strip() for tok in raw.split(",") if tok.strip()}
    unknown = wanted - set(DEFAULT_MODELS)
    if unknown:
        logger.warning(
            "%s: ignoring unknown model(s) %s", _HEWSON_INBOX_MODELS_ENV, sorted(unknown),
        )
    models = [m for m in DEFAULT_MODELS if m in wanted]
    if not models:
        # A typo must not silently turn the offload off.
        logger.warning(
            "%s=%r names no known model; expecting all of %s",
            _HEWSON_INBOX_MODELS_ENV, raw, list(DEFAULT_MODELS),
        )
        return list(DEFAULT_MODELS)
    return models


def _hewson_expected_inits(models: list[str]) -> dict[str, int]:
    """Each model's current GRIB init (unix), as the node resolves it; 0 when unknown.

    The same resolution ``run_once`` does (#911): ECMWF from this box's
    ECMWF_GRIB_DIR, GFS / ICON-EU by HEAD probes, so nothing is downloaded.
    Taken ONCE at the top of the sample hour, the same moment the node reads it.
    Re-reading at each poll would be wrong: a run that lands during the 30 min
    wait would demand an init the node never saw and force a needless local run.
    """
    from weatherbrief.hewson.grib_source import (
        expected_init,
        forecast_step_hours,
        resolve_run,
    )
    from weatherbrief.hewson.precompute import (
        DEFAULT_FORECAST_DAYS,
        DEFAULT_LEVELS,
        DEFAULT_STRIDE_HOURS,
    )

    hours = forecast_step_hours(DEFAULT_FORECAST_DAYS, DEFAULT_STRIDE_HOURS)
    out: dict[str, int] = {}
    for m in models:
        try:
            run = resolve_run(m, hours, DEFAULT_LEVELS)
        except Exception:
            logger.warning("Hewson inbox: %s GRIB run unresolved", m, exc_info=True)
            run = None
        if run is None:
            out[m] = 0
            continue
        # A run behind the current cycle here (this box's ECMWF delivery
        # failed too) is not what the node should deliver: an old snapshot on
        # disk would count as delivered and nothing would be reported. Wait for
        # the cycle's init instead; the node either has it or fails, and the
        # local fallback logs the stale-init error.
        out[m] = max(run.init_unix, int(expected_init(m).timestamp()))
    return out


async def _try_ingest_hewson_snapshots() -> set[str] | None:
    """Wait for the node's Hewson snapshots for this cycle and ingest them.

    Returns None when no inbox is mounted (caller computes everything, no
    wait), else the set of models still missing at the end — empty when the
    node delivered all of them. Models outside ``HEWSON_INBOX_MODELS`` are
    never waited for and always come back as missing (computed here). A model
    counts as delivered once a local snapshot reaches the GRIB init resolved at
    the top of the hour; when that init is unknown, once a snapshot was
    ingested this cycle or a local one is recent enough to be this cycle's
    (startup pass, earlier poll).
    """
    inbox = _hewson_inbox_dir()
    if not inbox:
        return None

    from weatherbrief.hewson.inbox import ingest_inbox, newest_local_init
    from weatherbrief.hewson.precompute import DEFAULT_MODELS, _init_to_iso_z

    models = _hewson_inbox_models()
    local_only = {m for m in DEFAULT_MODELS if m not in models}
    if not models:
        return local_only
    expected = await asyncio.to_thread(_hewson_expected_inits, models)
    ingested: set[str] = set()
    rejected: set[Path] = set()
    deadline = time.monotonic() + _HEWSON_INBOX_WAIT_MAX_SECONDS
    logger.info(
        "Hewson inbox %s: waiting up to %d min for %s%s",
        inbox, _HEWSON_INBOX_WAIT_MAX_SECONDS // 60,
        ", ".join(
            f"{m}>={_init_to_iso_z(i)}" if i else f"{m}(init unknown)"
            for m, i in expected.items()
        ),
        f" (computed here: {', '.join(sorted(local_only))})" if local_only else "",
    )

    def _missing() -> set[str]:
        out = set()
        recent = time.time() - _HEWSON_UNKNOWN_INIT_MAX_AGE_SECONDS
        for m in models:
            have = newest_local_init(m)
            if expected[m]:
                if have is None or have < expected[m]:
                    out.add(m)
            elif m not in ingested and (have is None or have < recent):
                out.add(m)
        return out

    while True:
        try:
            result = await asyncio.to_thread(ingest_inbox, inbox, skip=rejected)
            ingested.update(result.ingested)
            rejected.update(result.rejected)
        except Exception:
            # A broken inbox must not cost the cycle: fall through to the
            # deadline and the local fallback.
            logger.error("Hewson inbox: ingest pass failed", exc_info=True)
        missing = await asyncio.to_thread(_missing)
        if not missing:
            logger.info(
                "Hewson inbox: all models delivered off-box — skipping the "
                "local precompute",
            )
            await _ping_ingest_healthcheck(
                detail=f"ingested {sorted(ingested)}",
                env="HEWSON_INGEST_HEALTHCHECK_URL",
            )
            return set(local_only)
        if time.monotonic() >= deadline:
            logger.warning(
                "Hewson inbox: %s not delivered after %d min — computing "
                "locally as fallback", sorted(missing),
                _HEWSON_INBOX_WAIT_MAX_SECONDS // 60,
            )
            # Name rejections: a corrupt delivery and no delivery need
            # different fixes, and both end here.
            await _ping_ingest_healthcheck(
                "/fail",
                f"missing {sorted(missing)}, rejected {len(rejected)} "
                f"({', '.join(sorted(p.name for p in rejected)) or '-'}) "
                f"— computing locally",
                env="HEWSON_INGEST_HEALTHCHECK_URL",
            )
            return missing | local_only
        await asyncio.sleep(_ARTIFACT_POLL_INTERVAL_SECONDS)


# ---------------------------------------------------------------------------
# 3D atmosphere snapshot ingest (#1071)
# ---------------------------------------------------------------------------

_ATMOS3D_INGEST_TICK_SECONDS = 600


async def run_atmos3d_ingest_loop(app_state) -> None:
    """Ingest the compute node's 3D atmosphere runs, then purge old ones.

    The node builds them in its Hewson 08Z/20Z loop and mirrors
    ``<DATA_DIR>/atmos3d`` into ``ATMOS3D_INBOX_DIR``. A pass only copies runs
    the box does not have, so a 10-min tick is cheap, and a run lands within
    minutes of its push whatever the Hewson wait does. No local fallback: the
    Synoptic 3D view shows the newest ingested run with its init stamped.
    """
    from weatherbrief.atmos3d.build import purge_old_runs
    from weatherbrief.atmos3d.inbox import ingest_inbox, inbox_dir

    rejected: set[tuple[Path, int]] = set()
    while True:
        try:
            inbox = inbox_dir()
            if inbox is not None:
                result = await asyncio.to_thread(ingest_inbox, inbox, skip=rejected)
                rejected.update(result.rejected_keys)
                if result.ingested or result.rejected:
                    logger.info(
                        "atmos3d inbox: ingested %s, rejected %s, purged %d",
                        result.ingested, [f"{p.parent.name}/{p.name}" for p in result.rejected], result.purged,
                    )
            else:
                from weatherbrief.atmos3d.frame import MODELS

                for model in MODELS:
                    await asyncio.to_thread(purge_old_runs, model=model)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("atmos3d ingest cycle failed", exc_info=True)
        await asyncio.sleep(_ATMOS3D_INGEST_TICK_SECONDS)


# ---------------------------------------------------------------------------
# Surface-chart collector (#1116)
# ---------------------------------------------------------------------------

_CHART_COLLECT_TICK_SECONDS = 30 * 60
_CHART_COLLECT_STARTUP_DELAY_SECONDS = 90


async def run_chart_collect_loop(app_state) -> None:
    """Fetch the DWD / Met Office / Météo-France charts every 30 min.

    Briefings alone left cycles nobody asked for unfetched, and each source
    serves only its latest chart. Due-gated per source
    (:mod:`weatherbrief.tasks.chart_collect`), so most ticks send no request
    to DWD or the Met Office. Started only when ``WB_CHART_COLLECT`` is on.
    """
    from weatherbrief.tasks.chart_collect import collect_once

    logger.info("Chart collector started (tick %ds)", _CHART_COLLECT_TICK_SECONDS)
    await asyncio.sleep(_CHART_COLLECT_STARTUP_DELAY_SECONDS)
    while True:
        try:
            result = await asyncio.to_thread(collect_once, paths.data_dir())
            if result.changed:
                logger.info("Chart collect: %s", result.summary())
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("Chart collect cycle failed", exc_info=True)
        await asyncio.sleep(_CHART_COLLECT_TICK_SECONDS)


# ---------------------------------------------------------------------------
# GRIB pre-cache loop (issue #126)
# ---------------------------------------------------------------------------


async def run_grib_precache_loop(app_state) -> None:
    """Watch MarkerStore; pre-cache each new main-cycle ICON-EU/GFS run.

    Event-driven: piggybacks on the freshness loop's marker advancement.
    When a marker advances to a main-cycle init (00/06/12/18 Z) we pre-fetch
    the 9 ICON-EU pressure-level variables × the 64 forecast hours covering
    the ``/maps.html`` D-0..D-3 controls (and the GFS equivalent). Bytes
    land in the shared GRIB byte-range cache so flight briefings overlapping
    the same window also benefit.

    Before those sweeps, every new run of ICON-D2, ICON-EU, GFS, HRRR and
    AROME warms the upcoming flights it would serve (#929, ``flight_warm``), within
    per-pass byte, time, disk and flight limits.

    Disable via ``WB_GRIB_PRECACHE_ENABLED=false`` (default in dev).
    """
    from weatherbrief.fetch.grib.cache import purge_old_runs
    from weatherbrief.fetch.grib.flight_warm import warm_flights
    from weatherbrief.fetch.grib.precache import (
        MAIN_CYCLE_HOURS,
        precache_gfs_run,
        precache_icon_eu_run,
        should_warm,
    )
    from weatherbrief.fetch.freshness.markers import get_store

    logger.info(
        "GRIB pre-cache loop started (poll every %ds)",
        _GRIB_PRECACHE_POLL_SECONDS,
    )
    await asyncio.sleep(_GRIB_PRECACHE_STARTUP_DELAY_SECONDS)

    data_dir = paths.data_dir()
    last_done: dict[str, str] = {}  # source_key -> "YYYYMMDD_HHz"
    # (freshness source key, freshness model key, cache slug, precache fn).
    # The cache slug is the wall-clock warming-window key (issue #475): "icon-eu"
    # and "icon-d2" are gated to 03Z-21Z, "gfs" is ungated.
    targets = [
        ("icon_eu:dwd", "icon_eu", "icon-eu", precache_icon_eu_run),
        ("gfs:noaa", "gfs", "gfs", precache_gfs_run),
    ]
    main_cycles = set(MAIN_CYCLE_HOURS)
    # Flight warm (#929): (freshness source key, freshness model key, warm
    # source = cache slug). Every published run of each model, not only main
    # cycles: the briefing lands on the freshest run, so that is the one to warm.
    flight_targets = [
        ("icon_d2:dwd", "icon_d2", "icon-d2"),
        ("icon_eu:dwd", "icon_eu", "icon-eu"),
        ("gfs:noaa", "gfs", "gfs"),
        ("hrrr:noaa", "hrrr", "hrrr"),
        # AROME (#940): meteofrance flights about D-2 inward.
        ("arome:mf", "arome", "arome"),
    ]
    # What deferred attempts at a run already spent, so a resumed pass stays
    # inside one budget: slug -> (run key, bytes, seconds).
    warm_carry: dict[str, tuple[str, int, float]] = {}

    while True:
        try:
            now = datetime.now(timezone.utc)
            store = get_store()
            # Flight warms first: near-100% hit rate on the briefings that will
            # actually run, ahead of the blanket airport-profile sweeps.
            for source_key, model, slug in flight_targets:
                # Each source on its own: a failing warm (DB error, a purge
                # raising) must not cost the other sources or the sweeps below.
                try:
                    marker = store.get_sync(source_key, model)
                    if marker is None:
                        continue
                    key = marker.init.strftime("%Y%m%d_%Hz")
                    done_key = f"{slug}:flights"
                    if not should_warm(slug, key, last_done.get(done_key), now):
                        continue
                    carry_key, carried_bytes, carried_s = warm_carry.get(
                        slug, (key, 0, 0.0),
                    )
                    if carry_key != key:
                        carried_bytes, carried_s = 0, 0.0
                    db_path = getattr(app_state, "db_path", "")
                    stats = await asyncio.to_thread(
                        warm_flights, slug, marker.init, db_path,
                        carried_bytes=carried_bytes, carried_seconds=carried_s,
                    )
                    if stats.get("deferred"):
                        # Yielded to an interactive briefing (#490): leave
                        # last_done alone so the next tick resumes this run.
                        warm_carry[slug] = (
                            key, stats["bytes_downloaded"], stats["wall_seconds"],
                        )
                        continue
                    if stats.get("low_disk"):
                        # Not started; retried each tick until space frees up.
                        continue
                    warm_carry.pop(slug, None)
                    # Enforce the size cap once per warm, off the per-briefing
                    # hot path (#475): with two live runs each model stays
                    # under its cap.
                    await asyncio.to_thread(
                        purge_old_runs, data_dir, slug, enforce_cap=True,
                    )
                    last_done[done_key] = key
                except Exception:
                    logger.error("Flight warm %s cycle failed", slug, exc_info=True)

            for source_key, model, slug, fn in targets:
                marker = store.get_sync(source_key, model)
                if marker is None or marker.init.hour not in main_cycles:
                    continue
                key = marker.init.strftime("%Y%m%d_%Hz")
                # Skip (do NOT record last_done) when this run is already warmed
                # or the wall-clock warming window is closed — a skipped pass is
                # never backfilled; the next in-window tick warms the freshest
                # run then.
                if not should_warm(slug, key, last_done.get(source_key), now):
                    continue
                logger.info(
                    "Pre-caching %s %s for airport-profile",
                    source_key, key,
                )
                stats = await asyncio.to_thread(fn, marker.init)
                if stats.get("deferred"):
                    # Yielded to an interactive briefing mid-pass (issue #490).
                    # Leave last_done alone (and skip the cap walk) so the next
                    # tick resumes this same run — everything already fetched is
                    # an is_cached skip, so resuming is cheap.
                    logger.info(
                        "Pre-cache %s %s deferred to interactive refresh: %s",
                        source_key, key, stats,
                    )
                    continue
                logger.info(
                    "Pre-cache %s %s done: %s",
                    source_key, key, stats,
                )
                # Enforce the size cap once per warm, off the per-briefing hot
                # path (issue #475). A no-op recursive walk for uncapped models
                # (icon-eu/gfs) but keeps the cap tracking the warming cadence
                # for any capped model warmed here.
                await asyncio.to_thread(
                    purge_old_runs, data_dir, slug, enforce_cap=True,
                )
                last_done[source_key] = key

        except Exception:
            logger.error("GRIB pre-cache loop cycle failed", exc_info=True)
        await asyncio.sleep(_GRIB_PRECACHE_POLL_SECONDS)


def _run_hewson_precompute_once(models: list[str] | None = None) -> None:
    """Execute a single Hewson precompute cycle (called in a thread).

    ``models`` restricts the run (compute-offload fallback for the models the
    node did not deliver); None means every default model.

    After the compute + write, persists the Open-Meteo call count to
    ``ApiUsageRow`` via :func:`weatherbrief.api.usage.log_api_usage` so
    the precompute's API consumption shows up in the shared usage
    dashboard alongside the other pipelines (briefing / verification /
    standalone). Matches the pattern in
    :mod:`weatherbrief.tasks.standalone_verification`.
    """
    from weatherbrief.fetch.open_meteo import open_meteo_meter
    from weatherbrief.hewson import run_once

    with open_meteo_meter() as om_meter:
        result = run_once(models)
    logger.info(
        "Hewson precompute: %d written, %d skipped, %d purged, "
        "%d Open-Meteo calls (%.1fs)",
        len([p for p in result.snapshots.values() if p is not None]),
        len(result.skipped),
        result.purged,
        result.api_calls_total,
        result.elapsed_seconds,
    )

    if result.api_calls_total > 0:
        from flyfun_common.db import SessionLocal

        from weatherbrief.api.usage import log_api_usage

        db = SessionLocal()
        try:
            log_api_usage(
                db,
                service="open_meteo",
                pipeline="hewson_precompute",
                api_calls=result.api_calls_total,
                weighted_calls=om_meter.usage.weight,
            )
            db.commit()
        except Exception:
            db.rollback()
            logger.error(
                "Hewson precompute: failed to log API usage", exc_info=True,
            )
        finally:
            db.close()


# ---------------------------------------------------------------------------
# Node usage push (#922): a dev server reports its usage to prod
# ---------------------------------------------------------------------------

_USAGE_PUSH_STARTUP_DELAY_SECONDS = 60
_USAGE_PUSH_INTERVAL_SECONDS = 3600


async def run_usage_push_loop(app_state) -> None:
    """Push this node's usage rows to prod at startup, then hourly.

    Only started when the push is configured (``node_usage.push_config``).
    ``push`` never raises; the guard is for anything around it.
    """
    from weatherbrief.node_usage import push_once

    logger.info("Usage push loop started (every %ds)", _USAGE_PUSH_INTERVAL_SECONDS)
    await asyncio.sleep(_USAGE_PUSH_STARTUP_DELAY_SECONDS)
    while True:
        try:
            await asyncio.to_thread(push_once)
        except Exception:
            logger.error("Usage push failed", exc_info=True)
        await asyncio.sleep(_USAGE_PUSH_INTERVAL_SECONDS)


# ---------------------------------------------------------------------------
# Usage analytics: daily rollup + weekly digest
# ---------------------------------------------------------------------------


async def run_analytics_rollup_loop(app_state) -> None:
    """Daily rollup of yesterday + raw-event retention purge."""
    logger.info(
        "Analytics rollup loop started (every %ds)",
        _ANALYTICS_ROLLUP_INTERVAL_SECONDS,
    )
    await asyncio.sleep(_ANALYTICS_ROLLUP_STARTUP_DELAY_SECONDS)

    while True:
        try:
            await asyncio.to_thread(_run_analytics_rollup_once)
        except Exception:
            logger.error("Analytics rollup cycle failed", exc_info=True)
        await asyncio.sleep(_ANALYTICS_ROLLUP_INTERVAL_SECONDS)


def _run_analytics_rollup_once() -> None:
    from weatherbrief.analytics.rollup import run_rollup_and_retention

    db = SessionLocal()
    try:
        run_rollup_and_retention(db)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


async def run_analytics_digest_loop(app_state) -> None:
    """Weekly digest — fires Monday at the configured UTC hour.

    Log-only for v1 (no email). Pure read against rollup tables, so it
    survives raw-event retention.
    """
    target_hour = int(os.environ.get("ANALYTICS_DIGEST_HOUR_UTC", "8"))
    logger.info(
        "Analytics digest loop started (Mondays at %02d:00 UTC)", target_hour,
    )
    await asyncio.sleep(_ANALYTICS_DIGEST_STARTUP_DELAY_SECONDS)

    while True:
        now = datetime.now(timezone.utc)
        # Days until next Monday at target hour. Monday = weekday 0.
        days_ahead = (0 - now.weekday()) % 7
        next_run = now.replace(
            hour=target_hour, minute=0, second=0, microsecond=0,
        ) + timedelta(days=days_ahead)
        if next_run <= now:
            next_run += timedelta(days=7)
        wait_seconds = (next_run - now).total_seconds()
        logger.info(
            "Analytics digest: next emit at %s (in %.0fs)",
            next_run.isoformat(), wait_seconds,
        )
        await asyncio.sleep(wait_seconds)

        try:
            await asyncio.to_thread(_run_analytics_digest_once)
        except Exception:
            logger.error("Analytics digest cycle failed", exc_info=True)


def _run_analytics_digest_once() -> None:
    from weatherbrief.analytics.digest import build_and_emit_digest

    db = SessionLocal()
    try:
        build_and_emit_digest(db)
    finally:
        db.close()
