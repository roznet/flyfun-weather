"""Standalone airport verification pipeline.

Flight-independent NWP accuracy dataset: predict weather at METAR-reporting
airports across Western/Central Europe, then score against actual METARs
at multiple lead times (D-0 through D-7).
"""

from __future__ import annotations

import concurrent.futures
import contextvars
import json
import logging
import os
import threading
import time
from datetime import datetime, time as dt_time, timedelta, timezone
from itertools import batched
from typing import TYPE_CHECKING, Callable

import requests
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from weatherbrief.analysis.visibility import (
    VISIBILITY_INPUT_COLUMNS,
    icon_lowest_level_columns,
    level_850_columns,
    snapshot_input_columns,
)
from weatherbrief.db.models import (
    AirportForecastSnapshotRow,
    TafVerificationScoreRow,
    VerificationCycleRow,
    VerificationObservationRow,
    VerificationScoreRow,
    snapshot_insert_ignore,
    snapshot_natural_key,
)
from weatherbrief.process_memory_sampler import MemorySampler, MemoryPeaks
from weatherbrief.process_rss import current_rss_mb, log_memory
from weatherbrief.tasks.airport_watchlist import WatchlistAirport
from weatherbrief.tasks.forecast_grid import (
    FINE_SAMPLE_HOURS,
    MAP_FORECAST_DAYS,
    all_sample_hours,
    sample_hours_for_day,
)
from weatherbrief import paths

if TYPE_CHECKING:
    from weatherbrief.analysis.sounding.edr import EdrAccumulator
    from weatherbrief.fetch.grib import DecodePriority
    from weatherbrief.tasks.standalone_grib import AirportGribDiagnostics

logger = logging.getLogger(__name__)

# Anomaly thresholds (issue #137). The relative trigger catches gradual
# memory creep (e.g. the 5/7 → 5/8 drift from 2.57 → 2.97 GiB that ended
# in OOM); the absolute trigger catches hitting a tight ceiling regardless
# of trend. Per-source baselining so e.g. ``standalone_forecast`` is
# compared only against itself, not against the lighter ``standalone_light``.
_RSS_ANOMALY_RELATIVE_FACTOR = 1.4
_RSS_ANOMALY_ABSOLUTE_PCT_OF_CGROUP = 0.80
_RSS_ANOMALY_MIN_BASELINE_SAMPLES = 3


def _rss_log(label: str) -> None:
    """Log parent-process RSS at a cycle phase boundary.

    Memory regressions in this cycle have killed the container at the 3 GiB
    cgroup limit (issue #134). Periodic RSS logs make creep visible before
    the next OOM rather than after.
    """
    rss = current_rss_mb()
    if rss is not None:
        logger.info("Standalone cycle RSS @ %s: %dMB", label, int(rss))


def _read_cgroup_limit_mb() -> int | None:
    """Read the container's cgroup memory limit in MB.

    Tries cgroup v2 first (``memory.max``), falls back to v1
    (``memory.limit_in_bytes``). Returns ``None`` outside a container or
    when the limit is unset (cgroup v2 prints "max" in that case).
    """
    for path in (
        "/sys/fs/cgroup/memory.max",
        "/sys/fs/cgroup/memory/memory.limit_in_bytes",
    ):
        try:
            with open(path) as f:
                raw = f.read().strip()
            if raw == "max":
                return None
            return int(raw) // (1024 * 1024)
        except OSError:
            continue
    return None


def _check_memory_anomaly(
    db: Session,
    source: str,
    peaks: MemoryPeaks,
    cycle_started_at: datetime,
) -> None:
    """Emit a WARN log if this cycle's peak memory is anomalously high.

    Two complementary triggers, each comparing against the metric that
    actually matters for the failure mode it's guarding:

    - **Relative** (``peak_rss_mb`` vs RSS baseline): catches gradual creep
      in the parent process. ``peak_rss_mb`` × ``_RSS_ANOMALY_RELATIVE_FACTOR``
      vs the median of the last N same-source cycles' ``peak_rss_mb``.
    - **Absolute** (``peak_cgroup_mb`` vs % of cgroup limit): catches
      approaching the OOM ceiling. The OOM-killer compares the *cgroup
      total* (parent + decode workers + healthcheck) against the limit, so
      this is the metric that decides whether we're about to die. Falls
      back to ``peak_rss_mb`` only when cgroup readings are unavailable
      (e.g. dev outside a container).

    The current cycle's row is excluded from the baseline (``started_at <
    cycle_started_at``) so a single elevated peak doesn't immediately
    pollute its own comparison — important for catching gradual creep
    rather than absorbing it into the rolling median.

    The relative check is skipped until at least
    ``_RSS_ANOMALY_MIN_BASELINE_SAMPLES`` *prior* populated rows exist for
    the same source (otherwise a single high outlier becomes its own
    baseline and suppresses warnings on subsequent runs).
    """
    if peaks.peak_rss_mb is None and peaks.peak_cgroup_mb is None:
        return

    cgroup_limit_mb = _read_cgroup_limit_mb()
    absolute_threshold_mb: int | None = None
    if cgroup_limit_mb is not None:
        absolute_threshold_mb = int(cgroup_limit_mb * _RSS_ANOMALY_ABSOLUTE_PCT_OF_CGROUP)

    # Cgroup total is the metric the OOM-killer compares against the limit;
    # parent RSS is only one of several processes inside the cgroup. Use
    # cgroup when we have it, fall back to RSS when running outside a
    # container.
    peak_for_absolute = peaks.peak_cgroup_mb if peaks.peak_cgroup_mb is not None else peaks.peak_rss_mb

    prev = db.execute(
        select(VerificationCycleRow.peak_rss_mb)
        .where(VerificationCycleRow.source == source)
        .where(VerificationCycleRow.peak_rss_mb.is_not(None))
        .where(VerificationCycleRow.started_at < cycle_started_at)
        .order_by(VerificationCycleRow.started_at.desc())
        .limit(10)
    ).scalars().all()

    relative_threshold_mb: int | None = None
    baseline_mb: int | None = None
    if len(prev) >= _RSS_ANOMALY_MIN_BASELINE_SAMPLES:
        sorted_prev = sorted(prev)
        mid = len(sorted_prev) // 2
        if len(sorted_prev) % 2 == 1:
            baseline_mb = sorted_prev[mid]
        else:
            baseline_mb = (sorted_prev[mid - 1] + sorted_prev[mid]) // 2
        relative_threshold_mb = int(baseline_mb * _RSS_ANOMALY_RELATIVE_FACTOR)

    triggered = False
    if (
        relative_threshold_mb is not None
        and peaks.peak_rss_mb is not None
        and peaks.peak_rss_mb > relative_threshold_mb
    ):
        triggered = True
    if (
        absolute_threshold_mb is not None
        and peak_for_absolute is not None
        and peak_for_absolute > absolute_threshold_mb
    ):
        triggered = True

    if triggered:
        logger.warning(
            "Standalone cycle memory anomaly (source=%s): "
            "peak_rss=%dMB peak_cgroup=%s baseline=%s cgroup_limit=%s "
            "(relative_threshold=%s, absolute_threshold=%s)",
            source,
            peaks.peak_rss_mb,
            peaks.peak_cgroup_mb if peaks.peak_cgroup_mb is not None else "n/a",
            baseline_mb if baseline_mb is not None else "n/a",
            cgroup_limit_mb if cgroup_limit_mb is not None else "n/a",
            relative_threshold_mb if relative_threshold_mb is not None else "n/a",
            absolute_threshold_mb if absolute_threshold_mb is not None else "n/a",
        )

# ---------------------------------------------------------------------------
# Configuration defaults (hardcoded until config table in Step 10)
# ---------------------------------------------------------------------------

STANDALONE_MODELS = ["gfs", "icon", "ecmwf"]

# Region-scoped model sets. EU is the pre-seam default; the US entry lands with
# US onboarding (us-expansion-plan.md steps 3/§model-names) once the `ncep_`
# Open-Meteo models are registered in MODEL_ENDPOINTS — until then an unknown
# region falls back to the EU list, which is harmless because no US cycle runs.
STANDALONE_MODELS_BY_REGION = {
    "eu": STANDALONE_MODELS,
    # "us": ["ncep_gfs025", "ecmwf"],  # ICON is European-domain only
}
# Verification target hours. Derived from the map grid rather than restated:
# a second literal here is a rule that can silently drift out of step with
# forecast_grid, which is the thing that module exists to prevent.
SAMPLE_HOURS_UTC = list(FINE_SAMPLE_HOURS)
FULL_CYCLE_HOURS_UTC = {6, 18}  # legacy: combined fetch+score; kept for CLI/tests, no longer scheduled

# Fetch loop fires ~30 min after each ECMWF delivery (00Z lands ~06:35,
# 12Z lands ~18:35). Picks up the freshest GFS/ICON/ECMWF inits before the
# next verification cycle reads from DB.
FORECAST_FETCH_HOURS_UTC = [7, 19]

# Verification loop fires on the synoptic-bucket hours. cycle_time = wall
# clock, so METARs are pulled near each bucket and scored against whatever
# snapshots are already in DB (most recent fetch wins).
VERIFICATION_HOURS_UTC = [6, 9, 12, 15, 18]

# Per-flight alternates horizon — how far ahead a flight ETA can be fetched.
# The forecast *map* has its own, longer horizon in ``forecast_grid``: it is
# bounded by ECMWF's delivery, not by how far ahead someone files a flight.
MODEL_FORECAST_DAYS = {
    "gfs": 4,
    "icon": 4,
    "ecmwf": 4,
}

_OPEN_METEO_BATCH_SIZE = 100  # airports per Open-Meteo API call (also retry boundary)
_OPEN_METEO_CONCURRENCY = int(os.environ.get("STANDALONE_FETCH_CONCURRENCY", "4"))
_LCL_CONSTANT_FT = 400  # 400 * (T - Td) approximation for LCL in feet
# Profiles per pooled sounding-analysis job (#448 PR B). Amortises IPC over
# ~100 profiles (~5 s of MetPy work per job on the droplet) while keeping
# enough jobs in flight to feed every pool worker.
_SOUNDING_BATCH_SIZE = 100
# Flush pending payloads to the pool once this many accumulate, instead of
# collecting a whole chunk (~3K profiles for a 100-airport GFS chunk) — the
# same bounded-accumulation rationale as the ECMWF per-step merge, plus a
# pipelining win: workers start analysing while the chunk is still parsing.
_SOUNDING_FLUSH_THRESHOLD = _SOUNDING_BATCH_SIZE * 5


def _pooled_soundings_active(pool_soundings: bool) -> bool:
    """Should sounding analysis go to the decode process pool?

    Requires BOTH the caller's opt-in (only the standalone cycle sets it —
    the interactive alternates path shares these fetchers and stays inline)
    AND an enabled pool (``GRIB_DECODE_WORKERS`` > 0; the cycle child gets
    ``STANDALONE_ANALYSIS_WORKERS``, default 2, via the scheduler).
    """
    if not pool_soundings:
        return False
    from weatherbrief.fetch.grib import decode_pool_enabled

    return decode_pool_enabled()


def _analyze_soundings_pooled(
    pending: list[tuple[int, dict]],
    results: list[dict],
    priority: "int | DecodePriority | None" = None,
) -> None:
    """Dispatch pending profiles to the pool in batches; merge fields back.

    ``pending`` pairs an index into ``results`` with a serialised payload
    (see ``build_sounding_payload``). Degradation contract matches the inline
    path, isolated per batch (``return_exceptions=True``): a batch that fails
    post-retry loses only its own ~100 snapshots' sounding fields (they keep
    surface-only data; scoring then skips sounding-based comparisons) — the
    cycle never aborts over sounding analysis.

    ``priority`` follows the same convention as every other dispatch in this
    module: the standalone cycle passes ``DecodePriority.BACKGROUND``
    explicitly (the subprocess path never sets the decode-priority
    ContextVar, so leaving it unset would silently dispatch at SCHEDULED).
    """
    if not pending:
        return
    from weatherbrief.fetch.grib import _dispatch_decode_parallel

    jobs = []
    slices: list[list[tuple[int, dict]]] = []
    for i in range(0, len(pending), _SOUNDING_BATCH_SIZE):
        chunk = pending[i : i + _SOUNDING_BATCH_SIZE]
        slices.append(chunk)
        jobs.append(("analyze_sounding_batch", ([payload for _, payload in chunk],)))

    try:
        batch_results = _dispatch_decode_parallel(
            jobs, priority=priority, return_exceptions=True,
        )
    except Exception:
        logger.warning(
            "Pooled sounding analysis failed for %d profiles; "
            "snapshots keep surface data only",
            len(pending), exc_info=True,
        )
        return

    failed = 0
    for chunk, br in zip(slices, batch_results):
        if isinstance(br, Exception) or br is None:
            failed += len(chunk)
            continue
        for (idx, _), fields in zip(chunk, br):
            if fields:
                results[idx].update(fields)
    if failed:
        logger.warning(
            "Pooled sounding analysis: %d/%d profiles failed dispatch; "
            "their snapshots keep surface data only",
            failed, len(pending),
        )


# ---------------------------------------------------------------------------
# Sounding proxy — lightweight stand-in for SoundingAnalysis at scoring time
# ---------------------------------------------------------------------------

from dataclasses import dataclass, field as dc_field
from typing import Optional


@dataclass
class _IndicesProxy:
    sounding_ceiling_ft: Optional[float] = None


@dataclass
class _CloudLayerProxy:
    base_ft: float = 0.0
    coverage: object = None


@dataclass
class _ConvectiveProxy:
    risk_level: object = None


@dataclass
class _SoundingProxy:
    """Minimal sounding stand-in for reconcile_ceiling and convective scoring.

    Duck-types :class:`SoundingAnalysis` closely enough for the scoring path,
    which means it has to carry every attribute that path touches — including
    ``cloud_layers``, the *active* slot ``_ceiling_from_sounding`` reads. It is
    always the same list as ``dd_cloud_layers``: verification scores from stored
    snapshot columns, which hold one DD-derived ceiling and no NWP layer data at
    all, so there is no cloud-source choice to make here. Realigning that is a
    persistence decision, not a wiring one — see meteorology-decisions.md §1.
    """
    indices: Optional[_IndicesProxy] = None
    dd_cloud_layers: list = dc_field(default_factory=list)
    cloud_layers: list = dc_field(default_factory=list)
    convective: Optional[_ConvectiveProxy] = None


def _build_sounding_proxy(snap: AirportForecastSnapshotRow):
    """Reconstruct a minimal SoundingAnalysis proxy from stored snapshot fields.

    Returns None when no sounding data was stored (backward-compatible fallback).
    """
    if (snap.sounding_ceiling_ft is None
            and snap.sounding_cloud_base_ft is None
            and snap.sounding_convective_risk is None):
        return None

    from weatherbrief.models.analysis import CloudCoverage, ConvectiveRisk

    indices = _IndicesProxy(sounding_ceiling_ft=snap.sounding_ceiling_ft)

    dd_cloud_layers = []
    if snap.sounding_cloud_base_ft is not None:
        dd_cloud_layers = [_CloudLayerProxy(
            base_ft=snap.sounding_cloud_base_ft,
            coverage=CloudCoverage.BKN,
        )]

    convective = None
    if snap.sounding_convective_risk is not None:
        try:
            risk = ConvectiveRisk(snap.sounding_convective_risk)
        except ValueError:
            risk = ConvectiveRisk.NONE
        convective = _ConvectiveProxy(risk_level=risk)

    return _SoundingProxy(
        indices=indices,
        dd_cloud_layers=dd_cloud_layers,
        cloud_layers=dd_cloud_layers,
        convective=convective,
    )


# ---------------------------------------------------------------------------
# Phase A: Fetch forecasts from Open-Meteo + GRIB ceiling
# ---------------------------------------------------------------------------

def _fetch_forecasts_for_model(
    model: str,
    init_time: datetime,
    airports: list[WatchlistAirport],
    session: requests.Session,
    sample_hours: list[int] | None = None,
    edr_acc: "EdrAccumulator | None" = None,
    days: int | None = None,
    pool_soundings: bool = False,
    grib_diag: "Callable[[], _GribDiagLookup | None] | None" = None,
    skip_hour: "Callable[[str, datetime], bool] | None" = None,
) -> tuple[list[dict], int]:
    """Fetch Open-Meteo surface forecasts for all airports for one model.

    Returns (snapshots, api_call_count) — list of dicts with airport ICAO
    and per-sample-hour values, plus the number of actual HTTP requests made.

    ``sample_hours`` given as a flat list applies to every day — the route
    alternates stage passes the flight's ETA hour that way to fetch off-grid
    hours (issue #210, "Seam 1"). Left as ``None`` it means "the map's grid",
    which varies by day: the far day is sampled at three hours rather than
    five because ECMWF only delivers 6-hourly steps out there (#415).

    ``days`` likewise defaults to the alternates horizon; the map cycle passes
    its own, longer per-model horizon.

    ``grib_diag`` returns the model's GRIB cloud diagnostics (or None). Each
    chunk calls it after its Open-Meteo response arrives and before its
    sounding pass, and attaches the matching diagnostics to the hour so the
    convective NWP track runs on the model's own scheme output (#635). It is a
    callable rather than a value so the GRIB fetch can run concurrently with
    the Open-Meteo fetch — see :func:`fetch_model_snapshots`, the entry point
    that wires it. ``session`` is not used here (Open-Meteo has its own client),
    which is what lets that concurrent GRIB fetch own it.

    ``skip_hour(icao, valid_time)`` drops an hour before its row is built, so
    the GRIB-primary fallback (#914) runs no sounding pass for the hours GRIB
    already covered.
    """
    from weatherbrief.models.analysis import ModelSource, RoutePoint
    from weatherbrief.fetch.open_meteo import OpenMeteoClient

    # A flat list applies to all days; None means the map's per-day grid.
    explicit_hours = set(sample_hours) if sample_hours is not None else None

    # What Open-Meteo is asked to materialise. This must stay a real set even
    # on the per-day-grid path: it is a parse-time memory bound (#236), not a
    # correctness filter. The per-day grid is a subset of the superset, so
    # filtering to the superset here discards nothing the loop below wants —
    # while leaving it None would parse every hour of a now-6-day horizon.
    hour_filter = explicit_hours if explicit_hours is not None else set(all_sample_hours())

    model_source = ModelSource(model)
    forecast_days = _forecast_days(model, days)

    start_date = init_time.strftime("%Y-%m-%d")
    end_dt = init_time + timedelta(days=forecast_days)
    end_date = end_dt.strftime("%Y-%m-%d")

    client = OpenMeteoClient(timeout=60)

    chunks: list[list[WatchlistAirport]] = [
        list(c) for c in batched(airports, _OPEN_METEO_BATCH_SIZE)
    ]
    total_chunks = len(chunks)

    def _fetch_one_chunk(
        chunk_idx: int, chunk_list: list[WatchlistAirport],
    ) -> tuple[list[dict], int]:
        # Reset thread-local call count so the caller can attribute HTTP
        # calls — including failed retries — back to this chunk after the
        # pool joins. The shared `client.call_count` is racy under threads.
        client._reset_thread_call_count()
        chunk_num = chunk_idx + 1
        points = [
            RoutePoint(
                lat=a.lat, lon=a.lon,
                distance_from_origin_nm=0.0,
                waypoint_icao=a.icao,
            )
            for a in chunk_list
        ]

        # Time the whole retry ladder, not just the successful attempt: a
        # chunk that needed retries took that long to deliver useful data,
        # and that's the signal we want surfaced when scanning logs for
        # slow chunks.
        chunk_started = time.monotonic()
        forecasts = None
        for attempt in range(3):
            try:
                # hour_filter drops non-sample hours at parse time — without
                # it, ~80% of the response (a 6-day hourly horizon at up to
                # 28 pressure levels) was materialised as Pydantic objects
                # only to be discarded by the loop below, and those objects
                # stayed alive across the chunk's sounding analysis in up to
                # _OPEN_METEO_CONCURRENCY threads at once (issue #236).
                forecasts = client.fetch_multi_point(
                    points, model_source,
                    start_date=start_date, end_date=end_date,
                    hour_filter=hour_filter,
                )
                break
            except Exception:
                if attempt < 2:
                    wait = 5 * (attempt + 1)
                    logger.warning(
                        "Open-Meteo %s chunk %d airports attempt %d/3 failed, "
                        "retrying in %ds",
                        model, len(chunk_list), attempt + 1, wait,
                    )
                    time.sleep(wait)
                else:
                    logger.warning(
                        "Open-Meteo %s fetch failed for chunk of %d airports "
                        "after 3 attempts",
                        model, len(chunk_list), exc_info=True,
                    )
        if forecasts is None:
            return [], client._thread_call_count()

        logger.info(
            "Model %s chunk %d/%d: processing %d airports (fetch %.1fs)",
            model, chunk_num, total_chunks, len(chunk_list),
            time.monotonic() - chunk_started,
        )
        # Time the post-fetch loop separately: sounding analysis is the
        # dominant cycle cost (85–92% of each model leg, #448) and was
        # previously log-silent.
        analysis_started = time.monotonic()
        chunk_results: list[dict] = []
        # Pooled path (#448 PR B): collect payloads during the loop, dispatch
        # in batches after it, merge scalar fields back by index. Inline path
        # (pool disabled, or interactive alternates caller) is unchanged.
        pooled = _pooled_soundings_active(pool_soundings)
        pending_soundings: list[tuple[int, dict]] = []
        init_date = init_time.date()
        # Blocks until the concurrent GRIB fetch is done. Has to sit before
        # the loop: the sounding pass below is where the diagnostics are read.
        lookup = grib_diag() if grib_diag is not None else None
        for airport, wpf in zip(chunk_list, forecasts):
            # Filter to sample hours only
            for hourly in wpf.hourly:
                utc_hour = hourly.time.hour if hasattr(hourly.time, 'hour') else None
                if utc_hour is None:
                    continue
                day_offset = (hourly.time.date() - init_date).days
                # Enforce the horizon here rather than trusting Open-Meteo to
                # honour end_date. The horizons are load-bearing now — ICON is
                # cut at 4 days because its ceiling GRIB stops at 120h — so a
                # row past the horizon is a bug, not a bonus.
                if not _keeps_hour(day_offset, utc_hour, forecast_days, explicit_hours):
                    continue
                if skip_hour is not None and skip_hour(airport.icao, hourly.time):
                    continue

                # Open-Meteo reports hourly totals: a 1 h precipitation period.
                snap = _snapshot_row(airport.icao, model, init_time, hourly)

                # Model-native diagnostics on the hour before the sounding pass,
                # as the ECMWF GRIB-first path does, so `assess_convective_nwp`
                # runs on GFS/ICON's own convective scheme (#635). Via attach,
                # never direct assignment (it mirrors the freezing level). The
                # pooled payload dumps the whole hour, diagnostics included, so
                # both branches below see them.
                if lookup is not None:
                    cd = lookup.get(airport.icao, hourly.time)
                    if cd is not None and cd.diagnostics is not None:
                        hourly.attach_nwp_diagnostics(cd.diagnostics)

                # Sounding analysis on pressure levels (already fetched):
                # pooled → defer to a process-pool batch; else inline.
                if pooled and getattr(hourly, "pressure_levels", None):
                    from weatherbrief.analysis.sounding.snapshot_fields import (
                        build_sounding_payload,
                    )

                    pending_soundings.append(
                        (len(chunk_results), build_sounding_payload(hourly, model))
                    )
                else:
                    _enrich_with_sounding(snap, hourly, model, edr_acc=edr_acc)

                chunk_results.append(snap)

                # Bounded accumulation + pipelining: flush to the pool once
                # enough payloads pile up (after the append — the last
                # pending index refers to the snap just appended) instead of
                # collecting the whole ~3K-profile chunk. Mirrors the ECMWF
                # per-step merge rationale.
                if len(pending_soundings) >= _SOUNDING_FLUSH_THRESHOLD:
                    from weatherbrief.fetch.grib import DecodePriority

                    _analyze_soundings_pooled(
                        pending_soundings, chunk_results,
                        priority=DecodePriority.BACKGROUND,
                    )
                    pending_soundings.clear()
        if pending_soundings:
            from weatherbrief.fetch.grib import DecodePriority

            # Explicit BACKGROUND, mirroring the GRIB leg: pooled
            # soundings only run for the standalone cycle (see
            # _pooled_soundings_active), and the subprocess path never sets
            # the decode-priority ContextVar.
            _analyze_soundings_pooled(
                pending_soundings, chunk_results,
                priority=DecodePriority.BACKGROUND,
            )
        logger.info(
            "Model %s chunk %d/%d: analyzed %d snapshots in %.1fs%s",
            model, chunk_num, total_chunks, len(chunk_results),
            time.monotonic() - analysis_started,
            " (pooled)" if pooled else "",
        )
        return chunk_results, client._thread_call_count()

    all_results: list[dict] = []
    if not chunks:
        return all_results, client.call_count

    # Unlike the briefing-side parallel fetch (tasks/fetch.py), this path
    # doesn't gate on `client.has_api_key`. The briefing gate exists
    # because briefings fire per-user-action on any deployment — including
    # local dev without a key — so the gate keeps free-tier dev runs from
    # tripping rate limits. Standalone is different: it's a scheduled
    # server-side cycle (twice daily), and a deployment that runs it at
    # all is expected to have the paid key set. Without the key the cycle
    # would still complete (peak ~4 in-flight requests, well under
    # 600/min), but the daily call budget for verification at full
    # watchlist scale belongs in a paid plan regardless of parallelism.
    max_workers = max(1, min(_OPEN_METEO_CONCURRENCY, total_chunks))
    total_calls = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [
            executor.submit(_fetch_one_chunk, idx, chunk)
            for idx, chunk in enumerate(chunks)
        ]
        for future in concurrent.futures.as_completed(futures):
            try:
                chunk_results, chunk_calls = future.result()
                all_results.extend(chunk_results)
                total_calls += chunk_calls
            except Exception:
                # Per-chunk retries already logged inside the worker. A leak
                # here is unexpected — note it but don't abort other chunks.
                logger.warning(
                    "Open-Meteo %s chunk worker raised unexpectedly",
                    model, exc_info=True,
                )

    # Replace the racy aggregate with the summed per-thread totals so the
    # caller sees the correct count of HTTP calls made under concurrency.
    client.call_count = total_calls
    return all_results, client.call_count


def _snapshot_row(
    icao: str,
    model: str,
    init_time: datetime,
    hourly,
    precip_period_h: int = 1,
) -> dict:
    """The surface columns of one snapshot row, from one ``HourlyForecast``.

    Shared by the Open-Meteo chunk loop and the ICON GRIB builder (#914), so
    both write the same columns. ``hourly.precipitation_mm`` / ``snowfall_cm``
    are totals over ``precip_period_h`` hours ending at the valid time; the
    sounding columns are added later by the sounding pass.
    """
    # LCL from T-Td
    lcl_ft = None
    if hourly.temperature_2m_c is not None and hourly.dewpoint_2m_c is not None:
        spread = hourly.temperature_2m_c - hourly.dewpoint_2m_c
        if spread >= 0:
            lcl_ft = _LCL_CONSTANT_FT * spread

    return {
        **snapshot_input_columns(hourly),
        "icao": icao,
        "model": model,
        "model_init_time": init_time,
        "forecast_hour": hourly.time,
        "temperature_2m_c": hourly.temperature_2m_c,
        "dewpoint_2m_c": hourly.dewpoint_2m_c,
        "visibility_m": hourly.visibility_m,
        # NULL: the model's own visibility. The ICON GRIB builder sets the
        # derived method's name when it fills visibility_m itself (#974).
        "visibility_method": None,
        "wind_speed_10m_kt": hourly.wind_speed_10m_kt,
        "wind_direction_10m_deg": hourly.wind_direction_10m_deg,
        "wind_gusts_10m_kt": hourly.wind_gusts_10m_kt,
        "precipitation_mm": hourly.precipitation_mm,
        "snowfall_cm": hourly.snowfall_cm,
        "precip_period_h": precip_period_h,
        "cape_jkg": hourly.cape_jkg,
        "cloud_cover_pct": hourly.cloud_cover_pct,
        "cloud_cover_low_pct": hourly.cloud_cover_low_pct,
        "cloud_cover_mid_pct": hourly.cloud_cover_mid_pct,
        "cloud_cover_high_pct": hourly.cloud_cover_high_pct,
        "lcl_ft": lcl_ft,
    }


def _enrich_with_sounding(
    snap: dict, hourly, model: str, edr_acc: "EdrAccumulator | None" = None,
) -> None:
    """Run sounding analysis on pressure-level data and store results in snap dict.

    Fails silently — surface data is preserved even if sounding analysis fails.

    When ``edr_acc`` is supplied (standalone calibration path only), the full
    per-level Richardson distribution is fed into the EDR calibration
    accumulator (issue #221). The accumulation shares this function's
    fail-silent try, so it can never break a forecast run.
    """
    # Implementation lives in analysis/sounding/snapshot_fields.py so the
    # inline path and the pooled batch worker (#448 PR B) share one code
    # path — including the parked EDR harvest (#221) and the fail-silent
    # contract. This wrapper only keeps the historical call shape.
    from weatherbrief.analysis.sounding.snapshot_fields import (
        compute_snapshot_sounding_fields,
    )

    snap.update(compute_snapshot_sounding_fields(hourly, model, edr_acc=edr_acc))


def _grib_step_snapper(model: str):
    """Return ``fhour -> published fhour`` for *model*'s GRIB output grid.

    Only ICON needs one today (hourly to +78 h, 3-hourly to +120 h). Everything
    else gets identity: GFS is hourly across the range this grid samples, and
    ECMWF never reaches here (it takes the local-GRIB path above).
    """
    if model != "icon":
        return lambda fhour: fhour

    from weatherbrief.fetch.grib.icon_eu_fetch import _snap_to_icon_eu_grid

    return _snap_to_icon_eu_grid


# Models whose cloud diagnostics come from the Open-Meteo-leg GRIB fetch.
# ECMWF is not here: it takes the GRIB-first path (fetch_ecmwf_grib_snapshots),
# and its Open-Meteo fallback has no cloud-diag GRIB feed at all.
_GRIB_DIAG_MODELS = frozenset({"gfs", "icon"})


def _forecast_days(model: str, days: int | None) -> int:
    """Horizon in days for *model*: ``days`` when given, else the alternates default."""
    return days if days is not None else MODEL_FORECAST_DAYS.get(model, 7)


def _keeps_hour(
    day_offset: int, utc_hour: int, forecast_days: int,
    explicit_hours: "set[int] | None",
) -> bool:
    """Is (day offset, UTC hour) a sample ``_fetch_forecasts_for_model`` keeps?

    Within the horizon, and in the flat ``explicit_hours`` list when given,
    else in the map's per-day grid. The one filter both the Open-Meteo loop and
    the GRIB planner (:func:`_planned_valid_times`) read, so the GRIB hours
    cannot drift from the hours that get a snapshot (#635).
    """
    if day_offset < 0 or day_offset > forecast_days:
        return False
    if explicit_hours is not None:
        return utc_hour in explicit_hours
    return utc_hour in sample_hours_for_day(day_offset)


def _planned_valid_times(
    init_time: datetime, forecast_days: int, sample_hours: list[int] | None,
    only_valid_time: datetime | None = None,
) -> list[datetime]:
    """Valid times ``_fetch_forecasts_for_model`` will keep, known up front.

    Shares that function's per-hour filter (:func:`_keeps_hour`) so the GRIB
    fetch can be planned before the Open-Meteo response exists. Hours before ``init_time`` are
    dropped, as the GRIB planning always did. ``only_valid_time`` keeps just
    that hour (when it is one of them): the caller reads nothing else.
    """
    init_date = init_time.date()
    explicit_hours = set(sample_hours) if sample_hours is not None else None
    out: list[datetime] = []
    for day_offset in range(forecast_days + 1):
        day = init_date + timedelta(days=day_offset)
        for hour in range(24):
            if not _keeps_hour(day_offset, hour, forecast_days, explicit_hours):
                continue
            valid = datetime.combine(day, dt_time(hour), tzinfo=init_time.tzinfo)
            if valid >= init_time:
                out.append(valid)
    if only_valid_time is not None:
        wanted = _snapshot_hour_key("", only_valid_time)
        out = [v for v in out if _snapshot_hour_key("", v) == wanted]
    return out


@dataclass
class _GribDiagLookup:
    """One model run's GRIB cloud diagnostics, addressable by (ICAO, valid time).

    Owns the step snap so every reader resolves a valid time to the same
    published GRIB step. ``by_fhour`` is keyed by the *snapped* step; looking
    an hour up by its raw offset would miss every hour that got snapped and
    silently drop data already downloaded.
    """

    init_time: datetime
    snap_step: Callable[[int], int]
    icao_to_idx: dict[str, int]
    by_fhour: dict[int, list["AirportGribDiagnostics"]]

    def get(self, icao: str, valid_time: datetime) -> "AirportGribDiagnostics | None":
        idx = self.icao_to_idx.get(icao)
        if idx is None:
            return None
        offset = int((valid_time - self.init_time).total_seconds() / 3600)
        if offset < 0:
            return None
        rows = self.by_fhour.get(self.snap_step(offset))
        if rows is None or idx >= len(rows):
            return None
        return rows[idx]


def _icon_diag_max_hour(init_hour: int) -> int:
    from weatherbrief.fetch.grib.icon_eu_fetch import icon_eu_model_level_max_hour

    return icon_eu_model_level_max_hour(init_hour)


def grib_diag_steps(
    model: str, init_time: datetime, valid_times: list[datetime],
) -> tuple[list[int], list[int]]:
    """``(steps, beyond)``: the GRIB cloud-diag steps for *valid_times*.

    Each offset from init is snapped to the model's own output grid. The
    verification grid samples daily, so offsets land 24 h apart (4, 28, 52,
    76, 100 …) with no regard for where a model thins out. ICON-EU is hourly
    only to +78 h and 3-hourly after, so f100 is simply not a published step:
    it 404'd ten times per run AND left the far-day sample with no ICON cloud
    diagnostics at all. Snapping to the nearest real step costs an hour of
    currency at four days out and returns actual data.

    GFS needs no equivalent today, though the map cycle does reach its coarse
    region (MAP_FORECAST_DAYS["gfs"] = 6, so offsets run to ~160 h, past the
    hourly-to-+120 h limit): every sample hour (FINE/COARSE_SAMPLE_HOURS) is a
    multiple of 3 and GFS inits are 6-hourly, so each offset already lands on
    GFS's 3-hourly grid. An off-grid sample hour would need
    ``grib_fetch._snap_to_gfs_grid`` here.

    ICON-EU's cloud-diag GRIB stops at 120 h (main cycles): a step past that
    is nine guaranteed 404s per hour, so those go to ``beyond``, not
    ``steps``. Shared with the flight pre-warm (#929).
    """
    snap_step = _grib_step_snapper(model)
    fhour_set: set[int] = set()
    for valid in valid_times:
        offset = int((valid - init_time).total_seconds() / 3600)
        if offset >= 0:
            fhour_set.add(snap_step(offset))
    steps = sorted(fhour_set)
    beyond: list[int] = []
    if model == "icon" and steps:
        from weatherbrief.tasks.standalone_grib import datetime_to_init_parts

        max_hour = _icon_diag_max_hour(datetime_to_init_parts(init_time)[1])
        beyond = [h for h in steps if h > max_hour]
        steps = [h for h in steps if h <= max_hour]
    return steps, beyond


def _fetch_grib_diagnostics(
    model: str,
    init_time: datetime,
    airports: list[WatchlistAirport],
    session: requests.Session,
    valid_times: list[datetime],
    priority: "int | DecodePriority | None" = None,
) -> _GribDiagLookup | None:
    """Fetch and decode GFS/ICON GRIB cloud diagnostics for *valid_times*.

    Returns None for a model without this feed, when no hour is in range, or
    when the fetch fails (logged). Never raises: a missing GRIB leg costs the
    native columns and the NWP convective track, never the snapshots.

    ``priority`` is forwarded to the GFS/ICON cloud-diag fetchers. ``None``
    (default) falls through to the decode-priority ContextVar — the interactive
    alternates path inherits INTERACTIVE; the standalone cycle passes
    ``DecodePriority.BACKGROUND`` explicitly.
    """
    if model not in _GRIB_DIAG_MODELS:
        return None

    from weatherbrief.tasks.standalone_grib import (
        datetime_to_init_parts,
        fetch_gfs_cloud_diag,
        fetch_icon_cloud_diag,
    )

    init_date, init_hour = datetime_to_init_parts(init_time)

    # Offsets snapped to the model's own output grid (see grib_diag_steps).
    snap_step = _grib_step_snapper(model)
    forecast_hours, beyond = grib_diag_steps(model, init_time, valid_times)
    if beyond:
        logger.info(
            "ICON-EU cloud diag: %d forecast hour(s) beyond the %dh horizon "
            "(%s) — no ceiling available, skipping",
            len(beyond), _icon_diag_max_hour(init_hour), ", ".join(f"{h}h" for h in beyond),
        )
    if not forecast_hours:
        return None

    lats = [a.lat for a in airports]
    lons = [a.lon for a in airports]

    fetch_fn = fetch_gfs_cloud_diag if model == "gfs" else fetch_icon_cloud_diag

    try:
        grib_data = fetch_fn(
            init_date, init_hour, forecast_hours, lats, lons, session=session,
            priority=priority,
        )
    except Exception:
        logger.warning("GRIB enrichment failed for %s", model, exc_info=True)
        return None

    return _GribDiagLookup(
        init_time=init_time,
        snap_step=snap_step,
        icao_to_idx={a.icao: i for i, a in enumerate(airports)},
        by_fhour=grib_data,
    )


def _apply_grib_columns(
    snapshots: list[dict], model: str, lookup: _GribDiagLookup,
    skip: "set[tuple[str, int]] | None" = None,
) -> None:
    """Copy the persisted GRIB columns onto the snapshot dicts in-place.

    Runs after the sounding pass (inline and pooled alike), so where the GRIB
    carried a value it is what the row records — the model's own number, as it
    always was for GFS/ICON, even where the native assessment reported a
    different envelope (e.g. an ICON top below the LCL, which the assessment
    drops). ``nwp_conv_method`` is the sounding pass's and is never touched.
    Rows keyed in ``skip`` (ICON-D2 rows, #928, which carry D2's own columns)
    are left alone.
    """
    for snap in snapshots:
        if snap["model"] != model:
            continue
        if skip and _snapshot_hour_key(snap["icao"], snap["forecast_hour"]) in skip:
            continue
        cd = lookup.get(snap["icao"], snap["forecast_hour"])
        if cd is None:
            continue
        snap["nwp_ceiling_ft"] = cd.nwp_ceiling_ft
        snap["cloud_base_ft"] = cd.cloud_base_ft

        # Convective ingredients (#565/#566). Written only when the GRIB
        # actually carried a value, so an hour the cloud-diag fetch missed
        # leaves the field alone instead of blanking it with None. (Never
        # ECMWF — its diagnostics arrive inline from the GRIB-first path.)
        # `getattr` defaults, not direct access: this loop must not raise on a
        # DTO that predates these fields.
        for key, attr in (
            ("nwp_conv_cover_pct", "convective_cover_pct"),
            ("nwp_conv_base_ft", "convective_base_ft"),
            ("nwp_conv_top_ft", "convective_top_ft"),
            ("nwp_conv_precip_mm_h", "convective_precip_mm_h"),
            ("nwp_ml_cape_jkg", "ml_cape_jkg"),
            ("nwp_ml_cin_jkg", "ml_cin_jkg"),
        ):
            value = getattr(cd, attr, None)
            if value is not None:
                snap[key] = value


def _enrich_with_grib(
    snapshots: list[dict],
    model: str,
    init_time: datetime,
    airports: list[WatchlistAirport],
    session: requests.Session,
    priority: "int | DecodePriority | None" = None,
) -> None:
    """Fetch GRIB cloud diagnostics for existing snapshots and copy the columns.

    The after-the-fact half only: the hours' sounding pass has already run, so
    this records the GRIB columns but cannot feed the convective NWP track.
    The cycle and alternates go through :func:`fetch_model_snapshots`, which
    attaches the diagnostics before the sounding pass (#635).
    """
    valid_times = sorted({s["forecast_hour"] for s in snapshots if s["model"] == model})
    lookup = _fetch_grib_diagnostics(
        model, init_time, airports, session, valid_times, priority=priority,
    )
    if lookup is not None:
        _apply_grib_columns(snapshots, model, lookup)


def fetch_model_snapshots(
    model: str,
    init_time: datetime,
    airports: list[WatchlistAirport],
    session: requests.Session,
    sample_hours: list[int] | None = None,
    edr_acc: "EdrAccumulator | None" = None,
    days: int | None = None,
    pool_soundings: bool = False,
    priority: "int | DecodePriority | None" = None,
    only_valid_time: datetime | None = None,
) -> tuple[list[dict], int]:
    """Open-Meteo snapshots for one model, graded with its GRIB diagnostics.

    The GFS/ICON entry point for both the standalone cycle and alternates.
    The GRIB cloud-diag fetch does not depend on Open-Meteo, so it starts
    first on its own thread and runs alongside the Open-Meteo chunk fetches;
    each chunk waits for it only just before its sounding pass, which reads the
    diagnostics (#635). Wall time is therefore max(GRIB, Open-Meteo) + the
    sounding pass, where the old order paid all three in series.

    Before #635 the GRIB leg ran after the sounding pass, so GFS/ICON rows had
    no native convective assessment (``nwp_conv_method`` NULL) while ECMWF's
    GRIB-first path did — the cross-model columns compared methods, not just
    models. Other models (and ECMWF's Open-Meteo fallback) pass straight
    through to ``_fetch_forecasts_for_model``.

    Arguments are ``_fetch_forecasts_for_model``'s, plus ``priority`` for the
    GRIB decodes (see :func:`_fetch_grib_diagnostics`), and
    ``only_valid_time``: the one hour the caller will read (alternates' ETA).
    It limits the GRIB fetches to that hour instead of the sample hour on every
    day of the horizon. The Open-Meteo request is unchanged by it: Open-Meteo
    bills a window of up to 14 days as one, so a shorter window saves nothing.

    For a model in ``WB_GRIB_SNAPSHOTS`` (ICON and GFS, #914) GRIB is the primary
    source and Open-Meteo only fills what GRIB left short — see
    :func:`_fetch_grib_primary_snapshots`.
    """
    if model not in _GRIB_DIAG_MODELS:
        return _fetch_forecasts_for_model(
            model, init_time, airports, session, sample_hours,
            edr_acc=edr_acc, days=days, pool_soundings=pool_soundings,
        )

    from weatherbrief.fetch.grib.primary import grib_snapshot_models

    if model in grib_snapshot_models():
        return _fetch_grib_primary_snapshots(
            model, init_time, airports, session, sample_hours,
            edr_acc=edr_acc, days=days, pool_soundings=pool_soundings,
            priority=priority, only_valid_time=only_valid_time,
        )

    valid_times = _planned_valid_times(
        init_time, _forecast_days(model, days), sample_hours, only_valid_time,
    )

    def _resolve(future: "concurrent.futures.Future") -> _GribDiagLookup | None:
        # _fetch_grib_diagnostics already never raises; this guards the thread
        # plumbing itself so a failure there degrades like a GRIB miss.
        try:
            return future.result()
        except Exception:
            logger.warning("GRIB diagnostics thread failed for %s", model, exc_info=True)
            return None

    # copy_context: the GRIB thread must see the caller's decode-priority
    # ContextVar (alternates relies on it to decode at INTERACTIVE).
    # If the Open-Meteo leg raises, leaving this block still waits for the GRIB
    # thread: a running future can't be cancelled (cancel_futures only drops
    # queued ones), and it owns ``session``. So a slow GRIB decode delays the
    # error by up to that decode, never past it.
    ctx = contextvars.copy_context()
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=1, thread_name_prefix=f"grib-diag-{model}",
    ) as executor:
        future = executor.submit(
            ctx.run, _fetch_grib_diagnostics,
            model, init_time, airports, session, valid_times, priority,
        )
        snapshots, api_calls = _fetch_forecasts_for_model(
            model, init_time, airports, session, sample_hours,
            edr_acc=edr_acc, days=days, pool_soundings=pool_soundings,
            grib_diag=lambda: _resolve(future),
        )
        lookup = _resolve(future)

    if lookup is not None:
        _apply_grib_columns(snapshots, model, lookup)
    return snapshots, api_calls


# ---------------------------------------------------------------------------
# GRIB-primary GFS/ICON snapshots (#914)
# ---------------------------------------------------------------------------

# A GRIB point-hour needs at least this many pressure levels to count as a
# sounding; below it the point goes to the Open-Meteo fallback. Half of ICON-EU's
# 16 requested levels (D2 has 11, GFS 28): enough for the lite sounding's
# layers and parcel. GFS columns come whole or not at all (the reader refuses
# a plan missing any level), so for GFS the floor only guards the decode.
_MIN_GRIB_SNAPSHOT_LEVELS = 8

# More than this share of airports on the Open-Meteo fallback, on a call with
# at least this many airports, logs GRIB_PRIMARY_FALLBACK_HIGH. ICON-EU's
# domain leaves ~2 % of the watchlist outside it every cycle.
_FALLBACK_ALERT_SHARE = 0.10
_FALLBACK_ALERT_MIN_AIRPORTS = 50

# An airport is served by ICON-D2 (#928) when every D2 cell within this radius
# carries data: bilinear needs its four neighbours (2.2 km cells), and the
# margin keeps the masked corners of the product out.
_D2_POINT_RADIUS_NM = 5.0


def _snapshot_hour_key(icao: str, valid: datetime) -> tuple[str, int]:
    """(ICAO, UTC epoch hour): one key for GRIB and Open-Meteo rows alike."""
    if valid.tzinfo is None:
        valid = valid.replace(tzinfo=timezone.utc)
    return icao, int(valid.timestamp() // 3600)


def _fetch_grib_primary_snapshots(
    model: str,
    init_time: datetime,
    airports: list[WatchlistAirport],
    session: requests.Session,
    sample_hours: list[int] | None = None,
    edr_acc: "EdrAccumulator | None" = None,
    days: int | None = None,
    pool_soundings: bool = False,
    priority: "int | DecodePriority | None" = None,
    only_valid_time: datetime | None = None,
) -> tuple[list[dict], int]:
    """GRIB-primary snapshots (ICON, GFS), Open-Meteo for the rest.

    Same contract as :func:`fetch_model_snapshots` (snapshot dicts, Open-Meteo
    HTTP calls). The model's GRIB cloud diagnostics (the #635 feed) run on
    their own thread while the sounding/surface GRIB downloads, and are
    attached before the sounding pass, as on the Open-Meteo path.

    Coverage is per (airport, valid hour): a point-hour with the required
    surface fields and a sounding of at least ``_MIN_GRIB_SNAPSHOT_LEVELS``
    levels is covered. An airport with any planned hour uncovered goes to
    Open-Meteo, and only its uncovered hours are taken from that response, so a
    GRIB outage degrades to today's Open-Meteo snapshots one airport at a time
    and a fully covered cycle costs zero Open-Meteo calls. Hours off the
    model's published GRIB grid (an alternates ETA hour past ICON's hourly
    range) are uncovered by construction.
    """
    from weatherbrief.fetch.grib.primary import grib_snapshot_drill

    forecast_days = _forecast_days(model, days)
    valid_times = _planned_valid_times(
        init_time, forecast_days, sample_hours, only_valid_time,
    )

    def _resolve(future: "concurrent.futures.Future") -> _GribDiagLookup | None:
        try:
            return future.result()
        except Exception:
            logger.warning("GRIB diagnostics thread failed for %s", model, exc_info=True)
            return None

    t_start = time.monotonic()
    ctx = contextvars.copy_context()
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=1, thread_name_prefix=f"grib-diag-{model}",
    ) as executor:
        future = executor.submit(
            ctx.run, _fetch_grib_diagnostics,
            model, init_time, airports, session, valid_times, priority,
        )
        resolved: list[_GribDiagLookup | None] = []

        def _lookup() -> _GribDiagLookup | None:
            # Resolved once: a failed diagnostics thread warns once.
            if not resolved:
                resolved.append(_resolve(future))
            return resolved[0]

        own_columns: set[tuple[str, int]] = set()
        try:
            snapshots, own_columns = _build_grib_snapshots(
                model, init_time, airports, valid_times, _lookup,
                edr_acc=edr_acc, pool_soundings=pool_soundings, priority=priority,
            )
        except Exception:
            # Never worse than before #914: a builder bug falls back whole. The
            # token is distinct from the per-cycle summary so it can be alerted
            # on: it means the full Open-Meteo price for this model.
            logger.error(
                "GRIB_PRIMARY_BUILDER_FAILED %s snapshots: all %d airports to "
                "Open-Meteo", model, len(airports), exc_info=True,
            )
            snapshots = []
        lookup = _lookup()

    drill = grib_snapshot_drill(model)
    if drill is not None:
        drilled = {
            a.icao for i, a in enumerate(airports) if drill == "all" or i % 2 == 0
        }
        snapshots = [s for s in snapshots if s["icao"] not in drilled]
        logger.warning(
            "GRIB-primary %s snapshots: failure drill (%s) dropped %d airport(s)",
            model, drill, len(drilled),
        )

    covered = {_snapshot_hour_key(s["icao"], s["forecast_hour"]) for s in snapshots}
    planned = {_snapshot_hour_key(a.icao, v) for a in airports for v in valid_times}
    uncovered = [
        a for a in airports
        if any(_snapshot_hour_key(a.icao, v) not in covered for v in valid_times)
    ]
    t_grib = time.monotonic() - t_start

    api_calls = 0
    if uncovered:
        fallback, api_calls = _fetch_forecasts_for_model(
            model, init_time, uncovered, session, sample_hours,
            edr_acc=edr_acc, days=days, pool_soundings=pool_soundings,
            grib_diag=lambda: lookup,
            # Only the hours GRIB left short; with ``only_valid_time`` only that
            # hour (the alternates ETA), not the sample hour on every day.
            skip_hour=lambda icao, valid: (
                _snapshot_hour_key(icao, valid) in covered
                or _snapshot_hour_key(icao, valid) not in planned
            ),
        )
        snapshots.extend(fallback)

    if lookup is not None:
        _apply_grib_columns(snapshots, model, lookup, skip=own_columns)

    logger.info(
        "GRIB-primary %s snapshots: %d/%d airports fully from GRIB "
        "(%d point-hours, %.1fs), %d to Open-Meteo fallback (%d calls)",
        model, len(airports) - len(uncovered), len(airports), len(covered),
        t_grib, len(uncovered), api_calls,
    )
    if (
        drill is None
        and len(airports) >= _FALLBACK_ALERT_MIN_AIRPORTS
        and len(uncovered) > _FALLBACK_ALERT_SHARE * len(airports)
    ):
        # A DWD outage or a late run silently costs the pre-#914 Open-Meteo
        # price; the token makes that alertable. Map cycles only: an
        # alternates search has too few airports for a share to mean much.
        logger.warning(
            "GRIB_PRIMARY_FALLBACK_HIGH %s snapshots: %d/%d airports to "
            "Open-Meteo (%d calls)", model, len(uncovered), len(airports), api_calls,
        )
    return snapshots, api_calls


@dataclass(frozen=True)
class IconSnapshotFetchPlan:
    """What an ICON GRIB-primary snapshot fetch downloads (#914, #928).

    ``eu_steps`` / ``d2_steps`` map each planned valid time to its published
    step, of the ICON-EU run and of the ICON-D2 run ``d2_init`` (#936; its
    own init, newer than ICON-EU's when D2 published sooner). ``d2_steps`` is
    empty when ICON-D2 serves no airport. ``d2_airports`` are the airports
    ICON-D2 serves; ``eu_first`` the ICON-EU steps fetched up front (a D2
    shortfall is topped up from EU afterwards).
    """

    init_date: str
    init_hour: int
    eu_steps: dict[datetime, int]
    d2_steps: dict[datetime, int]
    d2_airports: list[WatchlistAirport]
    eu_first: list[int]
    d2_init: datetime

    @property
    def d2_init_parts(self) -> tuple[str, int]:
        from weatherbrief.tasks.standalone_grib import datetime_to_init_parts

        return datetime_to_init_parts(self.d2_init)


def icon_snapshot_fetch_plan(
    init_time: datetime,
    airports: list[WatchlistAirport],
    valid_times: list[datetime],
    d2_init: datetime | None = None,
) -> IconSnapshotFetchPlan | None:
    """The ICON-D2 / ICON-EU split of a snapshot fetch, before any download.

    The one planner :func:`_build_grib_snapshots` and the flight pre-warm
    (#929) share, so the warm downloads the files the alternates search
    reads. *init_time* is the ICON-EU run; the D2 run is *d2_init* when
    given (the warm's D2 pass), else :func:`icon_d2_run` picks the newest
    published one (#936). Inside the ICON-D2 domain and the D2 run's 48 h a
    point-hour is D2's; ICON-EU is fetched up front only where D2 can't
    serve: steps past the D2 horizon, or every step when some airport is
    outside D2 (EU files are whole-grid, so the bytes are per step, not per
    airport). None when no valid time is on either grid.
    """
    from weatherbrief.fetch.grib.icon_eu_fetch import ICON_D2, ICON_EU
    from weatherbrief.fetch.grib.primary import grib_snapshot_d2_enabled
    from weatherbrief.tasks.standalone_grib import datetime_to_init_parts

    init_date, init_hour = datetime_to_init_parts(init_time)
    eu_steps = _icon_snapshot_steps(init_time, valid_times, ICON_EU)
    d2_steps: dict[datetime, int] = {}
    if grib_snapshot_d2_enabled():
        if d2_init is None:
            d2_init = icon_d2_run(
                init_time, cover_until=max(valid_times) if valid_times else None,
            )
        d2_steps = _icon_snapshot_steps(d2_init, valid_times, ICON_D2)
    d2_init = d2_init or init_time
    d2_airports = (
        _icon_d2_airports(airports, *datetime_to_init_parts(d2_init))
        if d2_steps else []
    )
    if not d2_airports:
        d2_steps = {}
    if not eu_steps and not d2_steps:
        return None
    d2_icaos = {a.icao for a in d2_airports}
    d2_step_set = set(d2_steps.values())
    some_outside = any(a.icao not in d2_icaos for a in airports)
    eu_first = sorted({
        fhour for fhour in eu_steps.values()
        if some_outside or fhour not in d2_step_set
    })
    return IconSnapshotFetchPlan(
        init_date=init_date, init_hour=init_hour, eu_steps=eu_steps,
        d2_steps=d2_steps, d2_airports=d2_airports, eu_first=eu_first,
        d2_init=d2_init,
    )


def _build_grib_snapshots(
    model: str,
    init_time: datetime,
    airports: list[WatchlistAirport],
    valid_times: list[datetime],
    grib_diag: "Callable[[], _GribDiagLookup | None]",
    edr_acc: "EdrAccumulator | None" = None,
    pool_soundings: bool = False,
    priority: "int | DecodePriority | None" = None,
) -> tuple[list[dict], set[tuple[str, int]]]:
    """Covered snapshot rows for *model* built from its GRIB alone (#914).

    ICON: inside the ICON-D2 domain and the D2 run's 48 h (#928) a row comes
    from ICON-D2, as Open-Meteo's ``icon_seamless`` served it; elsewhere, or
    where D2 fell short, from ICON-EU. GFS: #913's NOAA reader. A point-hour
    no source covers is simply absent.

    Returns the rows and the ``_snapshot_hour_key`` of those that carry their
    own GRIB columns already (the D2 rows: their ceiling and convective
    columns are D2's, not the ICON-EU diagnostics the caller applies).
    """
    from weatherbrief.analysis.sounding.snapshot_fields import build_sounding_payload
    from weatherbrief.fetch.grib import DecodePriority

    if model == "icon":
        built, own_keys, own_lookup, summary = _icon_candidates(
            model, init_time, airports, valid_times, grib_diag, priority,
        )
    elif model == "gfs":
        built, own_keys, own_lookup, summary = _gfs_candidates(
            model, init_time, airports, valid_times, grib_diag, priority,
        )
    else:
        return [], set()
    if not built and summary is None:
        return [], set()

    pooled = _pooled_soundings_active(pool_soundings)
    results: list[dict] = []
    pending: list[tuple[int, dict]] = []
    analysis_started = time.monotonic()
    for snap, hourly in built:
        if pooled:
            pending.append((len(results), build_sounding_payload(hourly, model)))
        else:
            _enrich_with_sounding(snap, hourly, model, edr_acc=edr_acc)
        results.append(snap)
        if len(pending) >= _SOUNDING_FLUSH_THRESHOLD:
            _analyze_soundings_pooled(pending, results, priority=DecodePriority.BACKGROUND)
            pending.clear()
    if pending:
        _analyze_soundings_pooled(pending, results, priority=DecodePriority.BACKGROUND)
    if own_lookup is not None and own_keys:
        # After the sounding pass, as the caller does for the rest.
        # ``results`` keeps ``built``'s order (the pooled pass writes by
        # index) and ``built`` puts the own-column rows first: keep both true.
        _apply_grib_columns(results[:len(own_keys)], model, own_lookup)
    logger.info(
        "Model %s GRIB: analyzed %d snapshots (%s) in %.1fs%s",
        model, len(results), summary, time.monotonic() - analysis_started,
        " (pooled)" if pooled else "",
    )
    return results, own_keys


def _icon_candidates(model, init_time, airports, valid_times, grib_diag, priority):
    """ICON ``(snap, hourly)`` candidates: D2 first, then EU for the rest (#928).

    Returns ``(built, d2_keys, d2_lookup, summary)``; ``summary`` is None when
    no step was in range (nothing was fetched).
    """
    from weatherbrief.fetch.grib.icon_eu_fetch import ICON_D2, ICON_EU

    plan = icon_snapshot_fetch_plan(init_time, airports, valid_times)
    if plan is None:
        return [], set(), None, None
    init_date, init_hour = plan.init_date, plan.init_hour
    d2_init = plan.d2_init
    d2_date, d2_hour = plan.d2_init_parts
    eu_steps, d2_steps = plan.eu_steps, plan.d2_steps
    d2_airports, eu_first = plan.d2_airports, plan.eu_first

    # D2 fields, D2 cloud diagnostics and EU fields download side by side,
    # each on its own session: the caller's belongs to the EU cloud-diag
    # thread. Each task gets the caller's context (decode priority).
    def _submit(pool, fn, *args):
        return pool.submit(contextvars.copy_context().run, fn, *args)

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=3, thread_name_prefix="grib-icon-snap",
    ) as pool:
        d2_list = sorted(set(d2_steps.values()))
        d2_fields_f = _submit(
            pool, _fetch_icon_fields, d2_date, d2_hour, d2_list, d2_airports,
            ICON_D2, priority,
        ) if d2_steps else None
        d2_lookup_f = _submit(
            pool, _fetch_icon_d2_lookup, d2_init, d2_airports, d2_list, priority,
        ) if d2_steps else None
        eu_fields_f = _submit(
            pool, _fetch_icon_fields, init_date, init_hour, eu_first, airports,
            ICON_EU, priority,
        ) if eu_first else None
        d2_fields = d2_fields_f.result() if d2_fields_f is not None else {}
        d2_lookup = d2_lookup_f.result() if d2_lookup_f is not None else None
        eu_fields = eu_fields_f.result() if eu_fields_f is not None else {}
    lookup = grib_diag()

    built: list[tuple[dict, object]] = []
    d2_keys: set[tuple[str, int]] = set()
    # D2 rows carry the D2 run's own init (#936): model_init_time stays true.
    for snap, hourly in _icon_rows(
        model, d2_init, d2_airports, d2_steps, d2_fields, d2_lookup,
    ):
        d2_keys.add(_snapshot_hour_key(snap["icao"], snap["forecast_hour"]))
        built.append((snap, hourly))
    n_d2 = len(built)
    if d2_airports and d2_steps and n_d2 == 0:
        # Every D2 airport is on EU (or worse): a D2 outage, a late run or a
        # failed diagnostics fetch, told apart from "no airport inside D2".
        logger.warning(
            "ICON_D2_SNAPSHOTS_EMPTY %s%02dz: 0 D2 rows for %d airport(s) in the "
            "domain (%d/%d D2 steps, diagnostics %s); ICON-EU instead",
            d2_date, d2_hour, len(d2_airports), len(d2_fields), len(d2_list),
            "ok" if d2_lookup is not None else "failed",
        )
    short_steps = sorted({
        fhour for valid, fhour in eu_steps.items()
        if fhour not in eu_fields
        and any(_snapshot_hour_key(a.icao, valid) not in d2_keys for a in d2_airports)
    } - set(eu_first))
    if short_steps:
        eu_fields = {**eu_fields, **_fetch_icon_fields(
            init_date, init_hour, short_steps, airports, ICON_EU, priority,
        )}
    for snap, hourly in _icon_rows(
        model, init_time, airports, eu_steps, eu_fields, lookup,
        skip=d2_keys,
    ):
        built.append((snap, hourly))
    summary = (
        f"{n_d2} ICON-D2 {d2_date}{d2_hour:02d}z from {len(d2_airports)}/{len(airports)} "
        f"airports, {len(built) - n_d2} ICON-EU {init_date}{init_hour:02d}z; "
        f"{len(d2_fields)} D2 + {len(eu_fields)} EU step(s); "
        # #979 phase 0: how many rows carry the lowest-level inputs, so a
        # missing model-level feed shows in the cycle log.
        f"visibility inputs on "
        f"{sum(1 for s, _ in built if s.get('lowest_level_cloud_water_kg_kg') is not None)}"
        f"/{len(built)} rows"
    )
    return built, d2_keys, d2_lookup, summary


def _gfs_candidates(model, init_time, airports, valid_times, grib_diag, priority):
    """GFS ``(snap, hourly)`` candidates from #913's reader (#914).

    GFS carries its own TCDC / CAPE in the surface blob, as on Open-Meteo, so
    the cloud diagnostics only attach (ceiling, convective track); they are
    not needed for coverage.
    """
    from weatherbrief.fetch.grib.grib_fetch import GFS_HORIZON_H, _snap_to_gfs_grid
    from weatherbrief.tasks.standalone_grib import (
        datetime_to_init_parts,
        fetch_gfs_snapshot_fields,
    )

    init_date, init_hour = datetime_to_init_parts(init_time)
    step_of: dict[datetime, int] = {}
    for valid in valid_times:
        # Floors to the hour: valid_times are whole hours (map grid, alternates
        # ETA hour), and an off-grid offset fails the snap check below.
        offset = int((valid - init_time).total_seconds() // 3600)
        # Published steps only (hourly to f120, 3-hourly to f384); step 0 too,
        # covered without precipitation as for ICON.
        if 0 <= offset <= GFS_HORIZON_H and _snap_to_gfs_grid(offset) == offset:
            step_of[valid] = offset
    if not step_of:
        return [], set(), None, None
    fields = fetch_gfs_snapshot_fields(
        init_date, init_hour, sorted(set(step_of.values())),
        [a.lat for a in airports], [a.lon for a in airports], priority=priority,
    )
    lookup = grib_diag()

    built: list[tuple[dict, object]] = []
    for valid, fhour in step_of.items():
        step = fields.get(fhour)
        if step is None:
            continue
        for i, airport in enumerate(airports):
            hourly = _gfs_grib_hourly(valid, step, i)
            if hourly is None:
                continue
            cd = lookup.get(airport.icao, valid) if lookup is not None else None
            if cd is not None and cd.diagnostics is not None:
                hourly.attach_nwp_diagnostics(cd.diagnostics)
            if not _grib_hour_covered(hourly, analysis_step=fhour == 0):
                continue
            built.append((_snapshot_row(airport.icao, model, init_time, hourly), hourly))
    return built, set(), None, f"{len(fields)}/{len(set(step_of.values()))} GFS step(s)"


def _icon_snapshot_steps(
    init_time: datetime, valid_times: list[datetime], variant,
) -> dict[datetime, int]:
    """``valid -> step`` for the planned hours *variant* publishes.

    Only published steps: an off-grid hour would need time interpolation the
    Open-Meteo fallback already does for us. Step 0 is published and is a
    planned hour whenever a sample hour equals the init hour (06/12/18Z runs
    on the map grid), so it must be covered too, or every airport would fall
    back at the full Open-Meteo price. *init_time* is the variant's own run
    (ICON-D2's is usually newer than ICON-EU's, #936), so offsets and the
    horizon are that run's.
    """
    from weatherbrief.fetch.grib.icon_eu_fetch import (
        _snap_to_icon_eu_grid,
        icon_eu_model_level_max_hour,
    )

    max_hour = icon_eu_model_level_max_hour(init_time.hour, variant)
    out: dict[datetime, int] = {}
    for valid in valid_times:
        offset = int((valid - init_time).total_seconds() // 3600)
        if 0 <= offset <= max_hour and _snap_to_icon_eu_grid(offset, variant) == offset:
            out[valid] = offset
    return out


# The D2 validity mask is a product invariant (#462), so the mask and each
# airport's verdict are kept for the process: alternates searches and map
# cycles otherwise re-read the mask and re-scan the grid per airport.
_D2_MASK: dict | None = None
_D2_POINT_OK: dict[tuple[float, float], bool] = {}


def _icon_d2_airports(
    airports: list[WatchlistAirport], init_date: str, init_hour: int,
) -> list[WatchlistAirport]:
    """The airports ICON-D2 serves: in its bbox and, when the product's
    validity mask can be had, with every cell around them carrying data.
    Without the mask (logged) the bbox alone decides; a masked corner point
    then decodes short and goes to ICON-EU by the coverage rule anyway."""
    from weatherbrief.fetch.grib import load_d2_validity_mask
    from weatherbrief.fetch.grib.decode import d2_corridor_fully_valid
    from weatherbrief.fetch.grib.icon_eu_fetch import ICON_D2

    v = ICON_D2
    inside = [
        a for a in airports
        if v.lat_min <= a.lat <= v.lat_max and v.lon_min <= a.lon <= v.lon_max
    ]
    if not inside:
        return []
    global _D2_MASK
    mask = _D2_MASK
    if mask is None:
        # Serial, before the parallel downloads: one small DWD file on the
        # first call ever, the cached .npz on the first call per process.
        # A failure is not memoised, so the next call tries again.
        try:
            with requests.Session() as session:
                mask = load_d2_validity_mask(
                    init_date, init_hour,
                    data_dir=paths.data_dir(),
                    session=session, variant=v,
                )
        except Exception:
            logger.warning("ICON-D2 validity mask failed; bbox only", exc_info=True)
            mask = None
        if mask is None:
            return inside
        _D2_MASK = mask
    out = []
    for a in inside:
        key = (a.lat, a.lon)
        ok = _D2_POINT_OK.get(key)
        if ok is None:
            ok = d2_corridor_fully_valid(
                mask, [a.lat], [a.lon], radius_nm=_D2_POINT_RADIUS_NM,
            )
            _D2_POINT_OK[key] = ok
        if ok:
            out.append(a)
    return out


# The D2 run ICON snapshots read is the newest one published, as Open-Meteo's
# icon_seamless served it, but never one this far or more past the ICON-EU
# init: rows of one map cycle then stay inside snapshot_runs' cycle spread.
_D2_RUN_MAX_LEAD = timedelta(hours=12)
# D2 runs seen on DWD and the last hour each was seen through, kept for the
# process: a published hour stays published, so alternates searches don't
# re-probe it.
_D2_RUN_PUBLISHED: dict[datetime, int] = {}
# Not yet published (run, last hour) → monotonic time to ask again: during a
# DWD outage or before a run is up, each flight's search would otherwise pay
# every candidate's HEADs again (the 404 TTL of the step fetches, likewise).
_D2_RUN_MISSING_TTL_S = 600.0
_D2_RUN_MISSING: dict[tuple[datetime, int], float] = {}
_D2_RUN_LOCK = threading.Lock()


def icon_d2_run(
    eu_init: datetime,
    now: datetime | None = None,
    cover_until: datetime | None = None,
) -> datetime:
    """The ICON-D2 run the snapshots of ICON-EU run *eu_init* read (#936).

    The newest D2 run (every 3 h) that is past the publication delay and on
    DWD, from *eu_init* up to ``_D2_RUN_MAX_LEAD`` after it. On DWD means the
    run-finder's probe answers for f000 and for the run's last hour towards
    *cover_until* (DWD uploads a run hour by hour). *eu_init* itself when
    none newer is, or with ``WB_GRIB_SNAPSHOTS_D2_RUN=eu`` (#928's choice). A
    D2 step the chosen run still lacks falls to ICON-EU.
    """
    from weatherbrief.fetch.grib import _grib_session
    from weatherbrief.fetch.grib.icon_eu_fetch import (
        ICON_D2,
        bracket_icon_eu_forecast_hours,
        probe_icon_run,
    )
    from weatherbrief.fetch.grib.primary import grib_snapshot_d2_latest_run
    from weatherbrief.tasks.standalone_grib import datetime_to_init_parts

    if not grib_snapshot_d2_latest_run():
        return eu_init
    now = now or datetime.now(timezone.utc)
    newest = min(
        now - timedelta(hours=ICON_D2.publish_delay_hours),
        eu_init + _D2_RUN_MAX_LEAD - timedelta(seconds=1),
    )
    candidates = []
    run = newest.replace(minute=0, second=0, microsecond=0)
    while run > eu_init:
        if run.hour in ICON_D2.cycles:
            candidates.append(run)
        run -= timedelta(hours=1)
    if not candidates:
        return eu_init
    with _grib_session() as session:
        for run in candidates:
            init_date, init_hour = datetime_to_init_parts(run)
            last_hour = (
                bracket_icon_eu_forecast_hours(init_date, init_hour, cover_until, ICON_D2)[1]
                if cover_until is not None and cover_until > run else 0
            )
            with _D2_RUN_LOCK:
                if _D2_RUN_PUBLISHED.get(run, -1) >= last_hour:
                    return run
                if _D2_RUN_MISSING.get((run, last_hour), 0.0) > time.monotonic():
                    continue
            if probe_icon_run(
                init_date, init_hour, session, ICON_D2, last_hour=last_hour,
            ) is not None:
                with _D2_RUN_LOCK:
                    for old in [r for r in _D2_RUN_PUBLISHED if r < run - timedelta(days=2)]:
                        del _D2_RUN_PUBLISHED[old]
                    _D2_RUN_PUBLISHED[run] = max(_D2_RUN_PUBLISHED.get(run, 0), last_hour)
                return run
            with _D2_RUN_LOCK:
                now_s = time.monotonic()
                for k in [k for k, until in _D2_RUN_MISSING.items() if until <= now_s]:
                    del _D2_RUN_MISSING[k]
                _D2_RUN_MISSING[(run, last_hour)] = now_s + _D2_RUN_MISSING_TTL_S
    return eu_init


def _fetch_icon_fields(init_date, init_hour, steps, airports, variant, priority):
    from weatherbrief.tasks.standalone_grib import fetch_icon_snapshot_fields

    return fetch_icon_snapshot_fields(
        init_date, init_hour, steps,
        [a.lat for a in airports], [a.lon for a in airports],
        session=None, priority=priority, variant=variant,
    )


def _fetch_icon_d2_lookup(init_time, airports, steps, priority) -> "_GribDiagLookup | None":
    """ICON-D2's own cloud diagnostics (cover, ceiling, CAPE) at *airports*,
    with its explicit-convection payload on every point (#953)."""
    from weatherbrief.fetch.grib import _grib_session
    from weatherbrief.fetch.grib.icon_eu_fetch import ICON_D2
    from weatherbrief.tasks.standalone_grib import (
        datetime_to_init_parts,
        fetch_icon_cloud_diag,
    )

    init_date, init_hour = datetime_to_init_parts(init_time)
    try:
        with _grib_session() as session:
            by_fhour = fetch_icon_cloud_diag(
                init_date, init_hour, steps,
                [a.lat for a in airports], [a.lon for a in airports],
                session=session, priority=priority, variant=ICON_D2,
            )
    except Exception:
        logger.warning("ICON-D2 cloud diagnostics failed", exc_info=True)
        return None
    return _GribDiagLookup(
        init_time=init_time,
        snap_step=lambda fhour: fhour,
        icao_to_idx={a.icao: i for i, a in enumerate(airports)},
        by_fhour=by_fhour,
    )


def _icon_rows(
    model: str,
    init_time: datetime,
    airports: list[WatchlistAirport],
    step_of: dict[datetime, int],
    fields: dict,
    lookup: "_GribDiagLookup | None",
    skip: "set[tuple[str, int]] | None" = None,
):
    """``(snap, hourly)`` for each covered point-hour of one ICON variant.

    Cover and CAPE come from the variant's own cloud diagnostics (#912),
    attached before the sounding pass; a point-hour without them is not
    covered (cloud cover is required) and is left to the next source.
    """
    from weatherbrief.analysis.visibility.selection import (
        derived_visibility_m,
        derived_visibility_method,
    )
    from weatherbrief.fetch.grib import _icon_diag_surface_fields, attach_icon_d2_explicit
    from weatherbrief.fetch.grib.icon_eu_fetch import icon_native_feed

    # DWD's native-grid feed has no VIS (#974): the selected derived method
    # fills it, as the briefing does (_apply_icon_surface_to_sections), so
    # map, outlook and alternates read the same ICON visibility as briefings.
    # The legacy feed keeps DWD's own VIS and nothing is derived.
    derive_vis = icon_native_feed()
    for valid, fhour in step_of.items():
        step = fields.get(fhour)
        if step is None:
            continue
        for i, airport in enumerate(airports):
            if skip and _snapshot_hour_key(airport.icao, valid) in skip:
                continue
            hourly = _icon_grib_hourly(valid, step, i)
            if hourly is None:
                continue
            if fhour == 0:
                # vmax_10m is the maximum since the previous output step, so at
                # step 0 it is no gust at all (ICON-D2 publishes 0): None, as
                # precipitation, rather than a calm the run never forecast.
                hourly.wind_gusts_10m_kt = None
            cd = lookup.get(airport.icao, valid) if lookup is not None else None
            if cd is not None and cd.diagnostics is not None:
                for key, value in _icon_diag_surface_fields(cd.diagnostics).items():
                    setattr(hourly, key, value)
                hourly.attach_nwp_diagnostics(cd.diagnostics)
            if cd is not None and cd.explicit_convective is not None:
                # ICON-D2 (#953): graded through the explicit storm fields,
                # as the briefing grades a D2 hour.
                attach_icon_d2_explicit(
                    hourly, cd.explicit_convective, cd.explicit_echo_top_pa,
                )
            if not _grib_hour_covered(hourly, analysis_step=fhour == 0):
                continue
            # Per-hour rates over the step window, recorded as a 1 h period:
            # what Open-Meteo gave for ICON and what scoring and the airport
            # profile read (they ignore precip_period_h, #415). A 3 h total
            # past +78 h would read as three times the rain there.
            snap = _snapshot_row(airport.icao, model, init_time, hourly)
            # Lowest-model-level hydrometeors and cover (#979 phase 0).
            snap.update(icon_lowest_level_columns(
                step.surface[i] if i < len(step.surface) else None,
            ))
            if derive_vis and snap.get("visibility_m") is None:
                vis = derived_visibility_m(model, snap)
                if vis is not None:
                    # visibility_method marks it derived: the experiment's
                    # ``native`` never scores it (visibility_verification).
                    snap["visibility_m"] = vis
                    snap["visibility_method"] = derived_visibility_method(model)
                    hourly.visibility_m = vis
            yield snap, hourly


def _gfs_grib_hourly(valid: datetime, step, i: int):
    """``HourlyForecast`` for point *i* of a GFS step, or None.

    Surface from #913's decoders (``build_gfs_surface_snapshot`` +
    ``gfs_surface_rates``), sounding from the NOAA column, which carries its
    own geopotential height, so it needs no MSL datum. None when the point has
    no surface values or too few levels.
    """
    from weatherbrief.fetch.grib.decode import (
        build_gfs_surface_snapshot,
        build_pressure_levels_from_grib,
        gfs_surface_rates,
    )
    from weatherbrief.models.analysis import HourlyForecast

    raw = step.surface[i] if i < len(step.surface) else {}
    if not raw:
        return None
    point_levels = step.pressure[i] if i < len(step.pressure) else {}
    if len(point_levels) < _MIN_GRIB_SNAPSHOT_LEVELS:
        return None
    levels = build_pressure_levels_from_grib(point_levels)
    if len(levels) < _MIN_GRIB_SNAPSHOT_LEVELS:
        return None
    inst = {k: v for k, v in build_gfs_surface_snapshot(raw).items() if v is not None}
    prev = (
        step.prev_surface[i]
        if step.prev_surface is not None and i < len(step.prev_surface)
        else None
    )
    # Hourly rate over the step window, as for ICON (3 h past f120).
    rates = gfs_surface_rates(raw, prev, step.window_h)
    return HourlyForecast(time=valid, pressure_levels=levels, **inst, **rates)


def _icon_grib_hourly(valid: datetime, step, i: int):
    """``HourlyForecast`` for point *i* of an ICON step, or None.

    Surface from the #912 decoders (instantaneous fields + de-accumulated
    rates), sounding from the pressure-level files with the model's own MSL
    pressure as the height datum. None when the point has no surface values
    or too few levels; cover and CAPE are added by the caller from the cloud
    diagnostics.
    """
    from weatherbrief.fetch.grib import _icon_surface_rates
    from weatherbrief.fetch.grib.decode import (
        build_icon_surface_snapshot,
        build_pressure_levels_from_grib,
    )
    from weatherbrief.models.analysis import HourlyForecast

    raw = step.surface[i] if i < len(step.surface) else {}
    if not raw:
        return None
    inst = build_icon_surface_snapshot(raw)
    point_levels = step.pressure[i] if i < len(step.pressure) else {}
    if len(point_levels) < _MIN_GRIB_SNAPSHOT_LEVELS:
        return None
    levels = build_pressure_levels_from_grib(
        point_levels, msl_pressure_hpa=inst.get("pressure_msl_hpa"),
    )
    if len(levels) < _MIN_GRIB_SNAPSHOT_LEVELS:
        return None
    prev = (
        step.prev_surface[i]
        if step.prev_surface is not None and i < len(step.prev_surface)
        else None
    )
    rates = _icon_surface_rates(raw, prev, step.window_h)
    return HourlyForecast(time=valid, pressure_levels=levels, **inst, **rates)


def _grib_hour_covered(hourly, analysis_step: bool = False) -> bool:
    """Does a GRIB-built hour carry what a snapshot row needs? (#914)

    The fields #912 requires of a GRIB-primary briefing hour, so a map row and
    a briefing hour count as covered by the same rule. Except precipitation at
    step 0 (``analysis_step``): accumulation is 0 at init, so the run has no
    rate for that hour and the row records None rather than a made-up 0.
    """
    from weatherbrief.fetch.grib.primary import _REQUIRED_HOURLY_FIELDS

    return all(
        getattr(hourly, f, None) is not None
        for f in _REQUIRED_HOURLY_FIELDS
        if not (analysis_step and f == "precipitation_mm")
    )


# ---------------------------------------------------------------------------
# Phase A (ECMWF GRIB-first): decode local a1+a2 files into snapshot dicts
# ---------------------------------------------------------------------------

def select_grib_snapshot_init(
    model: str,
    days: int,
    now: datetime | None = None,
    session: requests.Session | None = None,
) -> datetime | None:
    """The newest GFS or ICON-EU run published on its GRIB source for the map.

    The map cycle's run for a GRIB-primary snapshot model, chosen from the
    source it reads (NOAA's bucket, DWD Open Data) rather than Open-Meteo's
    metadata, which lags it: GFS 12z still showed 06z at 18:43Z on 2026-10-28,
    so the evening map read a run 6 h older than needed and a node prefetch
    could not know which run the cycle would ask for (meteorology-decisions
    §70). Newest first over two days, a run counts once it is past the
    model's publication delay, its horizon reaches the map's last valid time
    (``_planned_valid_times``), and both f000 and that last step answer a HEAD
    (each source uploads a run step by step). None when no run qualifies or
    the source is unreachable; the caller then falls back to Open-Meteo's
    init.
    """
    from weatherbrief.fetch.grib import _grib_session
    from weatherbrief.fetch.grib.grib_fetch import (
        GFS_HORIZON_H,
        GFS_PUBLISH_DELAY_HOURS,
        probe_gfs_run,
    )
    from weatherbrief.fetch.grib.icon_eu_fetch import (
        ICON_EU,
        bracket_icon_eu_forecast_hours,
        icon_eu_model_level_max_hour,
        probe_icon_run,
    )
    from weatherbrief.tasks.standalone_grib import datetime_to_init_parts

    if model not in ("gfs", "icon"):
        raise ValueError(f"no GRIB run selection for {model!r}")
    if session is None:
        with _grib_session() as own_session:
            return select_grib_snapshot_init(model, days, now, own_session)

    now = now or datetime.now(timezone.utc)
    if model == "gfs":
        cycles, delay_h = (18, 12, 6, 0), GFS_PUBLISH_DELAY_HOURS
    else:
        cycles, delay_h = ICON_EU.cycles, ICON_EU.publish_delay_hours
    for days_back in range(2):
        day = (now - timedelta(days=days_back)).replace(
            minute=0, second=0, microsecond=0,
        )
        for cycle in cycles:
            init = day.replace(hour=cycle)
            if init > now or now - init < timedelta(hours=delay_h):
                continue
            planned = _planned_valid_times(init, days, None)
            if not planned:
                continue
            last_hour = int((planned[-1] - init).total_seconds() // 3600)
            init_date, init_hour = datetime_to_init_parts(init)
            if model == "gfs":
                if last_hour > GFS_HORIZON_H:
                    continue
                found = probe_gfs_run(init_date, init_hour, session, last_hour=last_hour)
            else:
                if last_hour > icon_eu_model_level_max_hour(cycle, ICON_EU):
                    continue
                last_step = bracket_icon_eu_forecast_hours(
                    init_date, init_hour, planned[-1], ICON_EU,
                )[1]
                found = probe_icon_run(
                    init_date, init_hour, session, ICON_EU, last_hour=last_step,
                )
            if found is not None:
                return init
    return None


def _open_meteo_init(model: str) -> datetime | None:
    """Open-Meteo's current init for *model* (its ``meta.json``), or None.

    Only for a map or alternates pass that will actually read Open-Meteo: a
    model off GRIB snapshots (``WB_GRIB_SNAPSHOTS``), or the fallback when its
    GRIB source has no usable run (#957). The GRIB legs never ask.
    """
    from weatherbrief.fetch.model_status import fetch_model_metadata

    try:
        meta = fetch_model_metadata([model]).get(model)
    except Exception:
        # One model's fallback must not abort the cycle's other models.
        logger.warning("Open-Meteo metadata for %s failed", model, exc_info=True)
        return None
    if meta is None:
        logger.warning("No Open-Meteo metadata for model %s", model)
        return None
    return datetime.fromtimestamp(meta.last_init_time, tz=timezone.utc)


def _snapshot_init_time(
    model: str,
    days: int,
    session: requests.Session | None = None,
) -> datetime | None:
    """The run a GFS/ICON map cycle (and alternates) reads.

    For a model on GRIB-primary snapshots, the newest run on its GRIB source
    (:func:`select_grib_snapshot_init`); Open-Meteo's init only when none
    qualifies. Other models, and the kill switch ``WB_GRIB_SNAPSHOTS=0``, keep
    Open-Meteo's init. None when neither source answers: the caller skips the
    model.
    """
    from weatherbrief.fetch.grib.primary import grib_snapshot_models

    if model not in grib_snapshot_models():
        return _open_meteo_init(model)
    grib_init = select_grib_snapshot_init(model, days, session=session)
    if grib_init is None:
        om_init = _open_meteo_init(model)
        logger.warning(
            "GRIB run selection %s: no run published through the map horizon, "
            "using Open-Meteo's init %s", model, om_init,
        )
        return om_init
    logger.info("GRIB run selection %s: %s", model, grib_init)
    return grib_init


# A map ECMWF run older than this is logged as a warning: the 00/06/12/18z
# runs land ~7 h after init, so the newest usable one is normally < 14 h old.
_ECMWF_STALE_RUN_AGE = timedelta(hours=24)


def _select_ecmwf_grib_run(days: int):
    """The ECMWF run on local disk a map cycle (or alternates) reads.

    The newest ready run whose observed horizon reaches the last valid time
    the map plans for that run (``_planned_valid_times``), the rule briefings
    use (:func:`find_best_ecmwf_run`); when no ready run reaches it, the one
    reaching furthest. Open-Meteo's init plays no part (#957): before, a ready
    run older than Open-Meteo's was refused, so a lagging or unreachable
    ``meta.json`` cost the map its ECMWF rows.

    Returns the chosen run's files, or None when no ready run is on disk; the
    caller then falls back to Open-Meteo.
    """
    from weatherbrief.fetch.grib.ecmwf_fetch import (
        ecmwf_grib_dir,
        find_best_ecmwf_run,
        scan_ecmwf_files,
    )

    grib_dir = ecmwf_grib_dir()
    all_files = scan_ecmwf_files(grib_dir)
    if not all_files:
        return None

    def _last_planned(base_time: datetime) -> datetime | None:
        planned = _planned_valid_times(base_time, days, None)
        return planned[-1] if planned else None

    run_files = find_best_ecmwf_run(all_files, _last_planned, data_dir=grib_dir)
    if not run_files:
        return None
    base_time = run_files[0].base_time
    if base_time.tzinfo is None:
        base_time = base_time.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - base_time
    if age > _ECMWF_STALE_RUN_AGE:
        # With no Open-Meteo floor any more, a stuck ECMWF sync would leave
        # the map on an old run silently: make it loud.
        logger.warning(
            "ECMWF run selection: newest usable run on disk is %s, %.0f h old "
            "(ECMWF sync stuck?)", base_time.isoformat(), age.total_seconds() / 3600,
        )
    return run_files


def resolve_snapshot_run(
    model: str,
    days: int,
    session: requests.Session | None = None,
) -> tuple[datetime | None, list | None]:
    """The run a map cycle or alternates pass reads for *model*, chosen from GRIB.

    ECMWF: the local GRIB run (:func:`_select_ecmwf_grib_run`), returned with
    its files. GFS/ICON: :func:`_snapshot_init_time`. Open-Meteo's ``meta.json``
    is asked only when the GRIB choice finds nothing, or for a model off GRIB
    snapshots (#957).

    Returns ``(init_time, ecmwf_run_files)``; the files are None except for an
    ECMWF run on disk. ``init_time`` None means no source answered and the
    caller skips the model.
    """
    if model == "ecmwf":
        run_files = _select_ecmwf_grib_run(days)
        if run_files is not None:
            init_time = run_files[0].base_time
            if init_time.tzinfo is None:
                init_time = init_time.replace(tzinfo=timezone.utc)
            return init_time, run_files
        logger.info("ECMWF: no ready GRIB run on disk, using Open-Meteo")
        return _open_meteo_init(model), None
    return _snapshot_init_time(model, days, session=session), None


def fetch_ecmwf_grib_snapshots(
    run_files: list,
    airports: list[WatchlistAirport],
    sample_hours: list[int] | None,
    days: int,
    edr_acc: "EdrAccumulator | None" = None,
    priority: "int | DecodePriority | None" = None,
    pool_soundings: bool = False,
) -> list[dict]:
    """Decode an ECMWF run on disk into standalone-snapshot dicts.

    For each (day_offset × sample_hour) inside the run's horizon, opens the
    matching a1 (surface) and a2 (pressure-level) files once and extracts
    values for all ``airports``. Sounding-derived columns come from
    ``analyze_sounding_lite`` on the GRIB-native pressure-level profile.

    ``tp``, ``sf`` and ``cp`` arrive accumulated from init in the a1 GRIB, so
    this fetcher also decodes the preceding *delivered* step and stores the
    delta, together with the window that delta covers (``precip_period_h``):
    1 h in the hourly region, 3 h or 6 h further out where ECMWF thins its
    cadence.

    The a1 fields are also assembled into ``NWPCloudDiagnostics`` and attached
    to the ``HourlyForecast`` the sounding pass runs on (#581). ECMWF takes
    this GRIB-first path instead of ``_enrich_with_grib``, so this is the only
    place the model-native convective ingredients — ML-CAPE/CIN, K-index,
    Total Totals, the ``hcct`` tower, the ``cp`` rate — can reach a snapshot
    row. Both builders were correct in isolation before #581; the hand-off
    between them was where every one of those columns was lost.

    Args:
        run_files: ECMWFFileInfo list scoped to one run (single base_time).
        airports: Watchlist airports to decode for.
        sample_hours: UTC hours to sample, applied to every day. ``None`` means
            the map's per-day grid (five hours near, three at the far day).
        days: Forecast horizon in days from init.
        priority: Decode priority for the dispatched a1/a2 jobs. ``None``
            (default) falls through to the decode-priority ContextVar via
            ``_resolve_priority`` — the interactive alternates path inherits
            INTERACTIVE; the standalone cycle passes
            ``DecodePriority.BACKGROUND`` explicitly.

    Returns:
        Snapshot dicts with the same shape as ``_fetch_forecasts_for_model``
        produces. Empty list when run_files has no usable steps.
    """
    from datetime import time as dt_time

    from weatherbrief.fetch.grib import (
        _decode_workers_ecmwf,
        _dispatch_decode_parallel,
    )
    from weatherbrief.fetch.grib.decode import (
        build_ecmwf_cloud_diagnostics,
        build_ecmwf_surface_snapshot,
        build_pressure_levels_from_grib,
        model_surface_height_m,
    )
    from weatherbrief.models.analysis import HourlyForecast

    if not run_files:
        return []

    # Group files by step_hours, separate a1 (surface) and a2 (pressure)
    files_by_step: dict[int, dict[str, object]] = {}
    for f in run_files:
        part = "a2" if f.is_pressure_level else "a1" if f.is_surface else None
        if part is not None:
            files_by_step.setdefault(f.step_hours, {})[part] = f.path

    if not files_by_step:
        return []

    init_time = run_files[0].base_time
    if init_time.tzinfo is None:
        init_time = init_time.replace(tzinfo=timezone.utc)

    lats = [a.lat for a in airports]
    lons = [a.lon for a in airports]
    n = len(airports)
    empty: list[dict] = [{} for _ in range(n)]

    snapshots: list[dict] = []
    max_step = max(files_by_step.keys())
    delivered_steps = sorted(files_by_step)
    # Decode is logged per file by the worker; the per-step airport loop
    # (sounding analysis, ~92% of this leg per #448) was log-silent — track it.
    analysis_s = 0.0
    steps_processed = 0
    pooled = _pooled_soundings_active(pool_soundings)

    def _previous_delivered_step(step_h: int) -> int | None:
        """Nearest delivered step before ``step_h``, for the accumulation diff.

        ``tp``/``sf`` accumulate from init, so a per-period value needs the
        preceding step. That is *not* ``step_h - 1`` outside the hourly region:
        ECMWF delivers 3-hourly past 90 h and 6-hourly past 144 h. Reaching for
        an undelivered step used to yield the empty sentinel, which silently
        skipped the diff and left the value accumulated-since-init (#415).
        """
        prev = [s for s in delivered_steps if s < step_h]
        return prev[-1] if prev else None

    # Fan the whole run's a1/a2 decodes out through the pool in one batch (#459)
    # instead of walking one blocking dispatch per step — the ~6 min ECMWF leg
    # sat ~70% idle because only one decode worker was ever busy. Enumerate the
    # (day_offset × sample_hour) grid to the set of delivered steps we touch:
    # each target step plus the previous delivered step its tp/sf accumulation
    # diff reads.
    def _iter_delivered_samples():
        """Yield ``(target_dt, step_h)`` for every sampled, delivered step.

        Single source of truth for the (day_offset × sample_hour) grid and its
        delivered-step filter: the decode precompute and the snapshot loop both
        consume this, so the two enumerations cannot drift apart — a step
        sampled by one but not the other would resolve to the ``empty``/``None``
        cache sentinel and degrade data silently (the #415 failure shape).
        """
        for day_offset in range(days + 1):
            target_date = (init_time + timedelta(days=day_offset)).date()
            hours = (
                sample_hours if sample_hours is not None
                else sample_hours_for_day(day_offset)
            )
            for hour in hours:
                target_dt = datetime.combine(
                    target_date, dt_time(hour, 0, 0), tzinfo=timezone.utc,
                )
                step_h = int((target_dt - init_time).total_seconds() / 3600)
                if step_h <= 0 or step_h > max_step or step_h not in files_by_step:
                    continue
                yield target_dt, step_h

    a1_needed: set[int] = set()
    a2_needed: set[int] = set()
    for _target_dt, step_h in _iter_delivered_samples():
        a1_needed.add(step_h)
        prev_step = _previous_delivered_step(step_h)
        if prev_step is not None:
            a1_needed.add(prev_step)
        if files_by_step[step_h].get("a2") is not None:
            a2_needed.add(step_h)

    # A step lacking an a1 file resolves to the empty sentinel without a decode
    # (matches the old per-step short-circuit in ``_decode_a1``).
    a1_steps = sorted(
        s for s in a1_needed if files_by_step.get(s, {}).get("a1") is not None
    )
    a2_steps = sorted(a2_needed)

    decode_jobs: list[tuple[str, tuple]] = [
        ("decode_ecmwf_surface", (str(files_by_step[s]["a1"]), lats, lons))
        for s in a1_steps
    ]
    decode_jobs += [
        ("decode_ecmwf_pressure", (str(files_by_step[s]["a2"]), lats, lons))
        for s in a2_steps
    ]

    # ``max_inflight`` throttles concurrency *below* the pool for a
    # memory-constrained host via GRIB_DECODE_WORKERS_ECMWF; unset → the pool
    # (GRIB_DECODE_WORKERS) bounds it. Same explicit priority as the per-step
    # sounding merge below.
    ecmwf_window = _decode_workers_ecmwf()
    t_decode = time.monotonic()
    decoded = (
        _dispatch_decode_parallel(
            decode_jobs, priority=priority, return_exceptions=True,
            max_inflight=ecmwf_window,
        )
        if decode_jobs
        else []
    )
    decode_s = time.monotonic() - t_decode

    # ``empty`` is shared read-only across steps with no/failed a1 — never
    # mutated, so aliasing it is safe (as the old cache did).
    a1_cache: dict[int, list[dict[str, float]]] = {}
    for step_h, res in zip(a1_steps, decoded):
        if isinstance(res, Exception):
            logger.warning("ECMWF a1 decode failed for step %dh", step_h, exc_info=res)
            a1_cache[step_h] = empty
        else:
            data, _ = res
            a1_cache[step_h] = data
    a2_cache: dict[int, list[dict[int, dict[str, float]]] | None] = {}
    for step_h, res in zip(a2_steps, decoded[len(a1_steps):]):
        if isinstance(res, Exception):
            logger.warning("ECMWF a2 decode failed for step %dh", step_h, exc_info=res)
            a2_cache[step_h] = None
        else:
            pl_data, _ = res
            a2_cache[step_h] = pl_data

    for target_dt, step_h in _iter_delivered_samples():
        cur_a1 = a1_cache.get(step_h, empty)
        prev_step = _previous_delivered_step(step_h)
        prev_a1 = (
            a1_cache.get(prev_step, empty) if prev_step is not None else None
        )
        # Window the accumulation actually covers: 1 h inside the hourly
        # region, 3 h or 6 h further out. Recorded per row so a 6 h total is
        # never mistaken for an hourly one.
        precip_period_h = (step_h - prev_step) if prev_step is not None else None

        pl_data = a2_cache.get(step_h)

        t_step = time.monotonic()
        step_pending: list[tuple[int, dict]] = []
        for i, airport in enumerate(airports):
            cur_raw = cur_a1[i] if i < len(cur_a1) else {}
            snap_fields = build_ecmwf_surface_snapshot(cur_raw)

            prev_raw = (
                prev_a1[i]
                if prev_a1 is not None and i < len(prev_a1)
                else None
            )

            # Step-diff for accumulated fields (precipitation, snowfall)
            if prev_raw is not None:
                prev_fields = build_ecmwf_surface_snapshot(prev_raw)
                cur_pp = snap_fields.get("precipitation_mm")
                prev_pp = prev_fields.get("precipitation_mm")
                if cur_pp is not None and prev_pp is not None:
                    snap_fields["precipitation_mm"] = max(0.0, cur_pp - prev_pp)
                cur_sf = snap_fields.get("snowfall_cm")
                prev_sf = prev_fields.get("snowfall_cm")
                if cur_sf is not None and prev_sf is not None:
                    snap_fields["snowfall_cm"] = max(0.0, cur_sf - prev_sf)

            # Convective precip rate (#283/#581): ``cp`` is accumulated since
            # init, like tp/sf above, so difference it over the same delivered
            # window. Mirrors the briefing path's injection onto the
            # diagnostics (see ``_enrich_ecmwf``) so both feed
            # ``assess_convective_nwp`` the same mm/h.
            conv_precip_mm_h: float | None = None
            if prev_raw is not None and precip_period_h:
                cur_cp = cur_raw.get("conv_precip_m")
                prev_cp = prev_raw.get("conv_precip_m")
                if cur_cp is not None and prev_cp is not None:
                    conv_precip_mm_h = (
                        max(0.0, (cur_cp - prev_cp) / precip_period_h) * 1000.0
                    )

            # LCL from T-Td spread
            t = snap_fields.get("temperature_2m_c")
            d = snap_fields.get("dewpoint_2m_c")
            lcl_ft = None
            if t is not None and d is not None:
                spread = t - d
                if spread >= 0:
                    lcl_ft = _LCL_CONSTANT_FT * spread

            # Pressure levels first: the model's own orography is read off the
            # geopotential column, and the cloud diagnostics below need it to
            # put ECMWF's AGL ``deg0l`` on the MSL datum every other writer of
            # ``freezing_level_ft`` uses (#487).
            levels: list = []
            if pl_data is not None and i < len(pl_data) and pl_data[i]:
                try:
                    levels = build_pressure_levels_from_grib(pl_data[i])
                except Exception:
                    logger.warning(
                        "ECMWF pressure-level build failed for %s step %dh",
                        airport.icao, step_h, exc_info=True,
                    )
                    levels = []

            # Model-native cloud + convective diagnostics (#581). ECMWF takes
            # the GRIB-first path, so nothing else builds these for the
            # standalone cycle: without them ``analyze_sounding_lite`` sees no
            # diagnostics, ``assess_convective_nwp`` returns None, and every
            # model-native ingredient column (nwp_ml_cape_jkg, nwp_conv_*)
            # stores NULL on the one model whose GRIB actually carries them.
            sp_hpa = snap_fields.get("surface_pressure_hpa")
            terrain_m = (
                model_surface_height_m(levels, sp_hpa)
                if levels and sp_hpa is not None
                else None
            )
            diag = build_ecmwf_cloud_diagnostics(
                cur_raw, terrain_elevation_m=terrain_m,
            )
            if diag is not None and conv_precip_mm_h is not None:
                # Rebuild rather than mutate, matching the briefing path's
                # immutability contract for NWPCloudDiagnostics.
                diag = diag.model_copy(
                    update={"convective_precip_mm_h": conv_precip_mm_h}
                )

            snap = {
                "icao": airport.icao,
                "model": "ecmwf",
                "model_init_time": init_time,
                "forecast_hour": target_dt,
                "temperature_2m_c": snap_fields.get("temperature_2m_c"),
                "dewpoint_2m_c": snap_fields.get("dewpoint_2m_c"),
                "visibility_m": snap_fields.get("visibility_m"),
                "wind_speed_10m_kt": snap_fields.get("wind_speed_10m_kt"),
                "wind_direction_10m_deg": snap_fields.get("wind_direction_10m_deg"),
                "wind_gusts_10m_kt": snap_fields.get("wind_gusts_10m_kt"),
                "precipitation_mm": snap_fields.get("precipitation_mm"),
                "snowfall_cm": snap_fields.get("snowfall_cm"),
                "precip_period_h": precip_period_h,
                "cape_jkg": snap_fields.get("cape_jkg"),
                "cloud_cover_pct": snap_fields.get("cloud_cover_pct"),
                "cloud_cover_low_pct": snap_fields.get("cloud_cover_low_pct"),
                # Also fed to the HourlyForecast below (#805), as GFS/ICON's
                # are: build_nwp_cloud_layers reads all three bands.
                "cloud_cover_mid_pct": snap_fields.get("cloud_cover_mid_pct"),
                "cloud_cover_high_pct": snap_fields.get("cloud_cover_high_pct"),
                "nwp_ceiling_ft": snap_fields.get("nwp_ceiling_ft"),
                "cloud_base_ft": snap_fields.get("cloud_base_ft"),
                "lcl_ft": lcl_ft,
                # Model-native stability indices (#294). The builder emits
                # these from the same kx/totalx the diagnostics read; before
                # #581 the snap dict simply did not copy them across.
                "nwp_k_index": snap_fields.get("nwp_k_index"),
                "nwp_total_totals": snap_fields.get("nwp_total_totals"),
                # NOTE: `nwp_cin_jkg` and `nwp_lifted_index` stay NULL for
                # ECMWF on purpose. Both pair with the model's own `cape_jkg`,
                # which here is `mucape` (nwp_cape_type='mu'), and ECMWF's a1
                # carries neither an MU CIN nor a lifted index — only the
                # mixed-layer pair, which lands in nwp_ml_cape/cin_jkg below.
                # Filling them from mlcin100 would mix parcel types, the exact
                # confusion nwp_cape_type exists to prevent.
                # Visibility-derivation inputs (#979 phase 0): surface
                # pressure and the 850 hPa level. ECMWF's own ``vis`` is the
                # visibility_m above.
                "surface_pressure_hpa": sp_hpa,
                **level_850_columns(levels, sp_hpa),
            }

            # Ingredient columns straight off the diagnostics, so a row whose
            # a2 file is missing (no pressure levels → no sounding pass) still
            # records what the a1 GRIB delivered. Written only where the GRIB
            # carried a value, mirroring `_apply_grib_columns` for GFS/ICON; the
            # sounding pass below re-derives the same numbers from the same
            # diagnostics when it does run.
            if diag is not None:
                for key, value in (
                    ("nwp_ml_cape_jkg", diag.ml_cape_jkg),
                    ("nwp_ml_cin_jkg", diag.ml_cin_jkg),
                ):
                    if value is not None:
                        snap[key] = value

            # Sounding analysis on a2 pressure levels for sounding-derived columns
            if levels:
                hourly = HourlyForecast(
                    time=target_dt,
                    temperature_2m_c=snap_fields.get("temperature_2m_c"),
                    dewpoint_2m_c=snap_fields.get("dewpoint_2m_c"),
                    surface_pressure_hpa=sp_hpa,
                    wind_speed_10m_kt=snap_fields.get("wind_speed_10m_kt"),
                    wind_direction_10m_deg=snap_fields.get("wind_direction_10m_deg"),
                    cape_jkg=snap_fields.get("cape_jkg"),
                    cloud_cover_pct=snap_fields.get("cloud_cover_pct"),
                    cloud_cover_low_pct=snap_fields.get("cloud_cover_low_pct"),
                    # Mid/high too, for GFS/ICON parity in nwp_layer_* (#805).
                    # Changed ECMWF's nwp_layer_* definition from 2026-10-18;
                    # see designs/metar-taf-accuracy.md.
                    cloud_cover_mid_pct=snap_fields.get("cloud_cover_mid_pct"),
                    cloud_cover_high_pct=snap_fields.get("cloud_cover_high_pct"),
                    # Read by analyze_sounding_lite onto
                    # ThermodynamicIndices.nwp_k_index / nwp_total_totals.
                    nwp_k_index=snap_fields.get("nwp_k_index"),
                    nwp_total_totals=snap_fields.get("nwp_total_totals"),
                    pressure_levels=levels,
                )
                if diag is not None:
                    # Via attach, never direct assignment: it mirrors the MSL
                    # freezing level onto `freezing_level_m`, which is what
                    # feeds indices.nwp_freezing_level_ft and the convective
                    # tower assessment.
                    hourly.attach_nwp_diagnostics(diag)
                if pooled:
                    from weatherbrief.analysis.sounding.snapshot_fields import (
                        build_sounding_payload,
                    )

                    step_pending.append(
                        (len(snapshots), build_sounding_payload(hourly, "ecmwf"))
                    )
                else:
                    _enrich_with_sounding(snap, hourly, "ecmwf", edr_acc=edr_acc)

            snapshots.append(snap)

        # Merge per step (not per run) so pending payloads stay bounded
        # at ~len(airports) and results land before the next decode.
        # Same explicit priority as this function's own a1/a2 decodes.
        _analyze_soundings_pooled(step_pending, snapshots, priority=priority)

        analysis_s += time.monotonic() - t_step
        steps_processed += 1

    logger.info(
        "ECMWF GRIB leg: %d steps, %d snapshots, decode %.0fs "
        "(%d a1 + %d a2, %s), sounding analysis %.0fs%s",
        steps_processed, len(snapshots), decode_s, len(a1_steps), len(a2_steps),
        f"max_inflight={ecmwf_window}" if ecmwf_window else "full pool",
        analysis_s, " (pooled)" if pooled else "",
    )
    return snapshots


# ---------------------------------------------------------------------------
# Phase B: Store forecast snapshots in DB
# ---------------------------------------------------------------------------

def _normalize_key(icao: str, model: str, init_time: datetime, fhour: datetime) -> tuple:
    """Normalize a snapshot key for consistent comparison.

    Thin alias for the shared :func:`snapshot_natural_key` so the standalone
    inserter and the artifact importer share one dedup technique.
    """
    return snapshot_natural_key(icao, model, init_time, fhour)


def _store_snapshots(snapshots: list[dict], db, region: str = "eu") -> int:
    """Insert new forecast snapshot rows, skipping duplicates. Returns count of new rows.

    ``region`` tags every stored row (EU/US seam). The final write is an
    INSERT-OR-IGNORE (``snapshot_insert_ignore``), so a concurrent writer on the
    same natural key is a no-op rather than an ``IntegrityError``.
    """
    if not snapshots:
        return 0

    # Bulk-fetch existing keys in one query
    snap_keys = [
        (s["icao"], s["model"], s["model_init_time"], s["forecast_hour"])
        for s in snapshots
    ]
    # Deduplicate input keys for the query
    unique_keys = list({k for k in snap_keys})

    existing_keys: set[tuple] = set()
    # Query in chunks to stay within SQL parameter limits
    for i in range(0, len(unique_keys), 500):
        chunk = unique_keys[i : i + 500]
        rows = db.execute(
            select(
                AirportForecastSnapshotRow.icao,
                AirportForecastSnapshotRow.model,
                AirportForecastSnapshotRow.model_init_time,
                AirportForecastSnapshotRow.forecast_hour,
            ).where(
                tuple_(
                    AirportForecastSnapshotRow.icao,
                    AirportForecastSnapshotRow.model,
                    AirportForecastSnapshotRow.model_init_time,
                    AirportForecastSnapshotRow.forecast_hour,
                ).in_(chunk)
            )
        ).all()
        for r in rows:
            existing_keys.add(_normalize_key(*r))

    # Bulk executemany insert (#448): building 15–20K ORM objects and pushing
    # them through the unit-of-work cost ~1–2 min/cycle. The in-memory key
    # dedup above already guarantees uniqueness (uq_afs_key backs it up), so
    # plain dict rows through a Core insert are equivalent and far cheaper.
    now = datetime.now(timezone.utc)
    rows: list[dict] = []
    for snap in snapshots:
        key = _normalize_key(
            snap["icao"], snap["model"],
            snap["model_init_time"], snap["forecast_hour"],
        )
        if key in existing_keys:
            continue
        existing_keys.add(key)  # prevent duplicates within same batch

        rows.append({
            "icao": snap["icao"],
            "region": region,
            "model": snap["model"],
            "model_init_time": snap["model_init_time"],
            "forecast_hour": snap["forecast_hour"],
            "fetched_at": now,
            "temperature_2m_c": snap.get("temperature_2m_c"),
            "dewpoint_2m_c": snap.get("dewpoint_2m_c"),
            "visibility_m": snap.get("visibility_m"),
            "visibility_method": snap.get("visibility_method"),
            "wind_speed_10m_kt": snap.get("wind_speed_10m_kt"),
            "wind_direction_10m_deg": snap.get("wind_direction_10m_deg"),
            "wind_gusts_10m_kt": snap.get("wind_gusts_10m_kt"),
            "precipitation_mm": snap.get("precipitation_mm"),
            "snowfall_cm": snap.get("snowfall_cm"),
            "precip_period_h": snap.get("precip_period_h"),
            "cape_jkg": snap.get("cape_jkg"),
            "cloud_cover_pct": snap.get("cloud_cover_pct"),
            "cloud_cover_low_pct": snap.get("cloud_cover_low_pct"),
            "cloud_cover_mid_pct": snap.get("cloud_cover_mid_pct"),
            "cloud_cover_high_pct": snap.get("cloud_cover_high_pct"),
            "nwp_ceiling_ft": snap.get("nwp_ceiling_ft"),
            "cloud_base_ft": snap.get("cloud_base_ft"),
            "lcl_ft": snap.get("lcl_ft"),
            "sounding_ceiling_ft": snap.get("sounding_ceiling_ft"),
            "sounding_cloud_base_ft": snap.get("sounding_cloud_base_ft"),
            "freezing_level_ft": snap.get("freezing_level_ft"),
            "sounding_cape_jkg": snap.get("sounding_cape_jkg"),
            "sounding_cin_jkg": snap.get("sounding_cin_jkg"),
            "sounding_lifted_index": snap.get("sounding_lifted_index"),
            "sounding_lfc_ft": snap.get("sounding_lfc_ft"),
            "sounding_el_ft": snap.get("sounding_el_ft"),
            "sounding_convective_risk": snap.get("sounding_convective_risk"),
            "nwp_layer_ceiling_ft": snap.get("nwp_layer_ceiling_ft"),
            "nwp_layer_source": snap.get("nwp_layer_source"),
            "sounding_lowest_base_ft": snap.get("sounding_lowest_base_ft"),
            "nwp_layer_lowest_base_ft": snap.get("nwp_layer_lowest_base_ft"),
            # Convective ingredients (#565)
            "nwp_conv_method": snap.get("nwp_conv_method"),
            "nwp_conv_risk": snap.get("nwp_conv_risk"),
            "nwp_conv_cover_pct": snap.get("nwp_conv_cover_pct"),
            "nwp_conv_base_ft": snap.get("nwp_conv_base_ft"),
            "nwp_conv_top_ft": snap.get("nwp_conv_top_ft"),
            "nwp_conv_precip_mm_h": snap.get("nwp_conv_precip_mm_h"),
            "nwp_ml_cape_jkg": snap.get("nwp_ml_cape_jkg"),
            "nwp_ml_cin_jkg": snap.get("nwp_ml_cin_jkg"),
            "nwp_cape_type": snap.get("nwp_cape_type"),
            "nwp_cin_jkg": snap.get("nwp_cin_jkg"),
            "nwp_lifted_index": snap.get("nwp_lifted_index"),
            "nwp_k_index": snap.get("nwp_k_index"),
            "nwp_total_totals": snap.get("nwp_total_totals"),
            # Visibility-derivation inputs (#979 phase 0)
            **{c: snap.get(c) for c in VISIBILITY_INPUT_COLUMNS},
        })

    snapshot_insert_ignore(db, rows)
    return len(rows)


# ---------------------------------------------------------------------------
# Phase C: Fetch METAR + TAF
# ---------------------------------------------------------------------------

#: METAR history the ingest asks for. It runs every 30 min, so 2 h still covers
#: a missed run or two; 3 h took a third more requests, for reports nearly all
#: stored already.
_METAR_INGEST_HOURS = 2


def _fetch_and_store_observations(
    airports: list[WatchlistAirport],
    airports_db_path: str,
    db,
) -> int:
    """Fetch current METARs for all watchlist airports and store them.

    Reuses the existing flight verification infrastructure.
    """
    from weatherbrief.tasks.verification import fetch_observations_batch, store_observations

    icaos = [a.icao for a in airports]
    observations = fetch_observations_batch(
        icaos, airports_db_path, metar_hours=_METAR_INGEST_HOURS,
    )
    return store_observations(observations, {}, db)


# ---------------------------------------------------------------------------
# Phase D: Score against stored forecasts
# ---------------------------------------------------------------------------

def _snapshot_to_hourly(snap: AirportForecastSnapshotRow):
    """Convert a DB snapshot row to a minimal HourlyForecast for scoring."""
    from weatherbrief.models.analysis import HourlyForecast, NWPCloudDiagnostics

    nwp_diag = None
    if snap.nwp_ceiling_ft is not None:
        nwp_diag = NWPCloudDiagnostics(ceiling_ft=snap.nwp_ceiling_ft)

    return HourlyForecast(
        time=snap.forecast_hour,
        temperature_2m_c=snap.temperature_2m_c,
        dewpoint_2m_c=snap.dewpoint_2m_c,
        visibility_m=snap.visibility_m,
        wind_speed_10m_kt=snap.wind_speed_10m_kt,
        wind_direction_10m_deg=snap.wind_direction_10m_deg,
        wind_gusts_10m_kt=snap.wind_gusts_10m_kt,
        precipitation_mm=snap.precipitation_mm,
        snowfall_cm=snap.snowfall_cm,
        # precip_period_h is deliberately not carried into HourlyForecast: that
        # model is shared with the briefing pipeline, where precipitation is
        # always hourly. Scoring still reads a 3h/6h ECMWF total as if it were
        # hourly — see #415; the window is on the row for that fix to use.
        cape_jkg=snap.cape_jkg,
        cloud_cover_pct=snap.cloud_cover_pct,
        cloud_cover_low_pct=snap.cloud_cover_low_pct,
        nwp_cloud_diagnostics=nwp_diag,
    )



def _score_cycle(
    cycle_time: datetime,
    airports: list[WatchlistAirport],
    airports_db_path: str,
    db,
) -> int:
    """Score observations at cycle_time against all matching forecast snapshots.

    Returns number of scores created.
    """
    from weatherbrief.airports import get_airport_elevations, get_runway_ends
    from weatherbrief.tasks.scoring import (
        _score_model_vs_metar,
        _score_taf_vs_metar,
        model_cloud_base_agl,
    )
    from weatherbrief.tasks.verification import routine_observation_filter
    from weatherbrief.tasks.visibility_verification import score_payload

    coords = {a.icao: (a.lat, a.lon) for a in airports}

    # Fetch all snapshots that predict within ±90 min of cycle_time
    window_start = cycle_time - timedelta(minutes=90)
    window_end = cycle_time + timedelta(minutes=90)

    matching_snapshots = db.execute(
        select(AirportForecastSnapshotRow)
        .where(AirportForecastSnapshotRow.forecast_hour.between(window_start, window_end))
        .order_by(
            AirportForecastSnapshotRow.icao,
            AirportForecastSnapshotRow.model,
            AirportForecastSnapshotRow.model_init_time,
        )
    ).scalars().all()

    if not matching_snapshots:
        logger.info("No forecast snapshots matching cycle time %s", cycle_time)
        return 0

    # Fetch observations around cycle_time. Routine METARs only: the lookup
    # below keeps whichever observation is *closest* to cycle_time, so a SPECI
    # — issued because conditions changed significantly — would displace the
    # routine report that would otherwise have been scored, biasing standalone
    # accuracy toward bad weather as an artefact of collection policy.
    obs_rows = db.execute(
        select(VerificationObservationRow)
        .where(VerificationObservationRow.observation_time.between(window_start, window_end))
        .where(routine_observation_filter())
    ).scalars().all()

    if not obs_rows:
        logger.info("No observations near cycle time %s", cycle_time)
        return 0

    # Build lookup: icao → observation (closest to cycle_time)
    obs_by_icao: dict[str, VerificationObservationRow] = {}
    for obs in obs_rows:
        icao = obs.icao
        if icao not in obs_by_icao:
            obs_by_icao[icao] = obs
        else:
            # Keep the one closest to cycle_time
            existing_delta = abs((obs_by_icao[icao].observation_time - cycle_time).total_seconds())
            new_delta = abs((obs.observation_time - cycle_time).total_seconds())
            if new_delta < existing_delta:
                obs_by_icao[icao] = obs

    # Load runway data for wind advisory scoring
    unique_icaos = list(set(obs_by_icao.keys()))
    runway_map = get_runway_ends(unique_icaos, airports_db_path)
    # Field elevation for the ceiling AGL conversion, mirroring score_flight
    # (#441 #3). Enhancement, not required: on failure scoring stays datum-naive.
    try:
        elev_map = get_airport_elevations(unique_icaos, airports_db_path)
    except Exception:
        logger.warning("Elevation lookup failed; standalone scoring stays datum-naive", exc_info=True)
        elev_map = {}

    # Bulk-fetch existing score keys to avoid per-row duplicate checks
    existing_score_keys: set[tuple] = set()
    score_key_rows = db.execute(
        select(
            VerificationScoreRow.icao,
            VerificationScoreRow.observation_time,
            VerificationScoreRow.model,
            VerificationScoreRow.model_init_time,
        ).where(
            VerificationScoreRow.source == "standalone",
            VerificationScoreRow.observation_time.between(window_start, window_end),
        )
    ).all()
    for r in score_key_rows:
        existing_score_keys.add((r[0], r[1], r[2], r[3]))

    existing_taf_keys: set[tuple] = set()
    taf_key_rows = db.execute(
        select(
            TafVerificationScoreRow.icao,
            TafVerificationScoreRow.observation_time,
            TafVerificationScoreRow.taf_issue_time,
        ).where(
            TafVerificationScoreRow.source == "standalone",
            TafVerificationScoreRow.observation_time.between(window_start, window_end),
        )
    ).all()
    for r in taf_key_rows:
        existing_taf_keys.add((r[0], r[1], r[2]))

    scores_created = 0
    visibility_failures = 0

    for snap in matching_snapshots:
        obs = obs_by_icao.get(snap.icao)
        if obs is None:
            continue

        # Compute days_out
        days_out = (snap.forecast_hour.date() - snap.model_init_time.date()).days

        # Check duplicate via in-memory set — both sides are TZDateTime reads,
        # so they are uniformly aware UTC and compare directly.
        score_key = (snap.icao, obs.observation_time, snap.model, snap.model_init_time)
        if score_key in existing_score_keys:
            continue

        weather = json.loads(obs.weather) if obs.weather else []
        runway_ends = runway_map.get(snap.icao, [])

        hourly = _snapshot_to_hourly(snap)
        # Reconstruct sounding proxy from stored snapshot fields (no API call)
        sounding_proxy = _build_sounding_proxy(snap)
        score_row = _score_model_vs_metar(
            obs_row=obs,
            obs_weather=weather,
            sounding=sounding_proxy,
            hourly=hourly,
            runway_ends=runway_ends,
            model=snap.model,
            model_init_time=snap.model_init_time,
            days_out=days_out,
            source="standalone",
            field_elevation_ft=elev_map.get(snap.icao),
            # Also yields lowest_base_delta_ft (#793), shared with the flight
            # path since #806.
            cloud_base_ft=snap.cloud_base_ft,
        )

        if score_row is not None:
            # Add cloud_base and LCL deltas, both against the AGL METAR ceiling.
            # cloud_base_ft carries the model's datum — MSL for GFS/ICON/HRRR,
            # AGL for ECMWF — so it is converted first; lcl_ft is the Espy
            # surface approximation, a height above the station and therefore
            # already AGL, so it differences directly. (#441 #3)
            cloud_base_agl = model_cloud_base_agl(
                snap.cloud_base_ft, snap.model, elev_map.get(snap.icao),
            )
            if obs.ceiling_ft is not None:
                obs_ceiling_ft = float(obs.ceiling_ft)
                if cloud_base_agl is not None:
                    score_row.cloud_base_delta_ft = cloud_base_agl - obs_ceiling_ft
                if snap.lcl_ft is not None:
                    score_row.lcl_delta_ft = snap.lcl_ft - obs_ceiling_ft
            # Every derived-visibility / fog method on this snapshot (#979).
            # Never costs the score: a method failure leaves the column NULL.
            try:
                lat, lon = coords.get(snap.icao, (None, None))
                score_row.visibility_methods = score_payload(snap, lat, lon)
            except Exception:
                visibility_failures += 1
                if visibility_failures == 1:
                    logger.warning("VISIBILITY_METHODS_FAILED %s %s",
                                   snap.icao, snap.model, exc_info=True)
            db.add(score_row)
            existing_score_keys.add(score_key)
            scores_created += 1

    # TAF scoring
    for obs in obs_by_icao.values():
        if obs.taf_issue_time is None:
            continue

        taf_key = (obs.icao, obs.observation_time, obs.taf_issue_time)
        if taf_key in existing_taf_keys:
            continue

        weather = json.loads(obs.weather) if obs.weather else []
        runway_ends = runway_map.get(obs.icao, [])

        taf_row = _score_taf_vs_metar(obs, weather, runway_ends, source="standalone")
        if taf_row is not None:
            db.add(taf_row)
            existing_taf_keys.add(taf_key)
            scores_created += 1

    db.flush()
    if visibility_failures:
        logger.warning("VISIBILITY_METHODS_FAILED on %d scores this cycle "
                       "(first traceback above)", visibility_failures)
    return scores_created


# ---------------------------------------------------------------------------
# Phase E: Prune old forecast snapshots
# ---------------------------------------------------------------------------

def _prune_old_snapshots(db, retention_days: int = 10) -> int:
    """Delete forecast snapshots older than retention_days.

    Once the Parquet archive is running (#522 Phase 2 enabled), a day is only
    deleted after it has a snapshot manifest — snapshots are the only record
    of what a forecast actually *said*, so losing an unarchived day means
    losing the ability to ever re-score it. A missing manifest stalls that
    day's prune and warns rather than deleting.

    With the archive off, this is the pre-#522 single-statement delete: there
    would never be a manifest, and gating on one would turn a bounded 10-day
    table into an unbounded one.
    """
    from weatherbrief.tasks.verification_tiering import (
        snapshot_prune_requires_archive,
    )

    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)

    if not snapshot_prune_requires_archive():
        result = db.execute(
            AirportForecastSnapshotRow.__table__.delete().where(
                AirportForecastSnapshotRow.fetched_at < cutoff
            )
        )
        return result.rowcount or 0

    from weatherbrief.tasks.archive import snapshot_day_archived

    earliest = db.execute(
        select(func.min(AirportForecastSnapshotRow.fetched_at))
    ).scalar()
    if earliest is None:
        return 0
    if earliest.tzinfo is None:
        earliest = earliest.replace(tzinfo=timezone.utc)

    deleted = 0
    stalled: list[str] = []
    day = earliest.date()
    cutoff_date = cutoff.date()
    while day < cutoff_date:
        ok, reason = snapshot_day_archived(db, day)
        if not ok:
            stalled.append(reason)
            day += timedelta(days=1)
            continue
        day_start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        result = db.execute(
            AirportForecastSnapshotRow.__table__.delete().where(
                AirportForecastSnapshotRow.fetched_at >= day_start,
                AirportForecastSnapshotRow.fetched_at < day_start + timedelta(days=1),
            )
        )
        deleted += result.rowcount or 0
        day += timedelta(days=1)

    if stalled:
        logger.warning(
            "Snapshot prune: %d day(s) past retention are not safely archived "
            "— left in place. First: %s. Run `verify archive run` and "
            "`verify archive verify`.",
            len(stalled), stalled[0],
        )
    return deleted


# ---------------------------------------------------------------------------
# Main cycle orchestrator
# ---------------------------------------------------------------------------

def run_standalone_cycle(
    airports: list[WatchlistAirport],
    airports_db_path: str,
    *,
    fetch_forecasts: bool = True,
    score_observations: bool = True,
    pool_soundings: bool = False,
    region: str = "eu",
) -> dict:
    """Run one standalone cycle.

    Three modes by flag combination:

      * ``fetch_forecasts=True, score_observations=True`` → ``"full"``: combined
        fetch + score (legacy; used by CLI and manual runs).
      * ``fetch_forecasts=True, score_observations=False`` → ``"forecast"``:
        fetch + store snapshots only. Used by the forecast-fetch loop, which
        fires after ECMWF deliveries land.
      * ``fetch_forecasts=False, score_observations=True`` → ``"light"``:
        Score-only. Reads observations already stored in the DB (populated
        by :func:`run_metar_ingest_cycle`) — does NOT call aviationweather.gov.

    The remaining ``(False, False)`` combination is rejected.

    Note: METAR fetch is owned by :func:`run_metar_ingest_cycle`, which fires
    every 30 min on its own loop. Scoring cycles only read from DB.

    ``pool_soundings`` opts sounding analysis into the decode process pool
    (#448 PR B). Only the standalone CLI passes ``True`` — its process owns
    a disposable pool. The scheduler's in-process fallback
    (``STANDALONE_SUBPROCESS=0``) keeps the default ``False``: it runs inside
    the uvicorn process, where pooling would stream ~560 BACKGROUND batch
    jobs into the web app's interactive decode pool for the whole fetch
    phase — far beyond the accepted handful of decode dispatches.

    ``region`` selects the model set (``STANDALONE_MODELS_BY_REGION``, EU default)
    and tags every stored snapshot row (EU/US seam). Callers pass a concrete
    region; only ``eu`` is onboarded today.

    Returns a summary dict with counts and timing.
    """
    if not fetch_forecasts and not score_observations:
        raise ValueError("must enable at least one of fetch_forecasts or score_observations")

    # Guard the region at the library boundary, not just in the CLI: an
    # unonboarded region would fetch the EU watchlist with the fallback EU model
    # set and tag every stored row with the caller's region string — silently
    # mislabeling data. Fail loudly for ANY caller (scheduler, admin hub, script,
    # test), not only cmd_standalone. Onboarding a region = add its model set here
    # (and a region-aware watchlist).
    if region not in STANDALONE_MODELS_BY_REGION:
        raise ValueError(
            f"region {region!r} is not onboarded — no model set in "
            f"STANDALONE_MODELS_BY_REGION (have {sorted(STANDALONE_MODELS_BY_REGION)}). "
            "Add its model set and a region-aware watchlist before running it."
        )

    from flyfun_common.db import SessionLocal
    from weatherbrief.fetch.grib import DecodePriority
    from weatherbrief.fetch.open_meteo import open_meteo_meter

    if fetch_forecasts and score_observations:
        cycle_type = "full"
    elif fetch_forecasts:
        cycle_type = "forecast"
    else:
        cycle_type = "light"

    t_start = time.monotonic()
    now = datetime.now(timezone.utc)

    from weatherbrief.fetch.grib import _grib_session

    db = SessionLocal()
    # Pooled for the parallel GRIB downloads it is handed to (a plain
    # Session's 10 connections overflowed: "Connection pool is full").
    session = _grib_session()

    # Sample parent RSS + cgroup memory every 5s for the entire cycle so
    # transient peaks during fetch (e.g. concurrent in-flight Open-Meteo
    # chunks at ~2.5 GiB) are visible, not just the post-`del snapshots`
    # plateau the boundary log lines capture. Persisted in the cycle row.
    memory_sampler = MemorySampler(interval_seconds=5.0)
    memory_sampler.start()

    try:
        models_fetched = 0
        snapshots_stored = 0
        total_api_calls = 0
        total_weighted_calls = 0.0
        obs_stored = 0
        scores_created = 0
        pruned = 0

        _rss_log(f"start ({cycle_type})")

        if fetch_forecasts:
            # EDR calibration accumulator (issue #221) no longer instantiated
            # (#448): it iterated every derived level of ~56K soundings per
            # cycle while collecting nothing — `analyze_sounding_lite` never
            # computes Richardson, so every level was dropped on arrival. The
            # `edr_acc` plumbing below is retained for a future subsampled
            # calibration design; passing None short-circuits it entirely.
            edr_acc = None

            # Phase A+B: Fetch and store forecasts per model. One model at a
            # time to bound memory — each model's snapshots are stored and
            # freed before the next fetch.
            models = STANDALONE_MODELS_BY_REGION.get(region, STANDALONE_MODELS)
            for model in models:
                # The run comes from the model's GRIB source: ECMWF's ready run
                # on disk, GFS/ICON the newest published through the map
                # horizon. Open-Meteo's meta.json is asked only when GRIB has
                # no run, or for a model off GRIB snapshots (#957), so its lag
                # or an outage no longer costs the map rows GRIB can build.
                map_days = MAP_FORECAST_DAYS.get(model, 4)
                init_time, grib_run_files = resolve_snapshot_run(
                    model, map_days, session=session,
                )
                if init_time is None:
                    logger.warning("No run found for model %s, skipping", model)
                    continue

                existing = db.execute(
                    select(AirportForecastSnapshotRow.id)
                    .where(AirportForecastSnapshotRow.model == model)
                    .where(AirportForecastSnapshotRow.model_init_time == init_time)
                    .limit(1)
                ).scalar_one_or_none()

                if existing is not None:
                    logger.info("Model %s init %s already stored, skipping fetch", model, init_time)
                    continue

                if grib_run_files is not None:
                    logger.info(
                        "Fetching ECMWF forecasts via GRIB (init %s) for %d airports",
                        init_time, len(airports),
                    )
                    snapshots = fetch_ecmwf_grib_snapshots(
                        grib_run_files, airports,
                        None,  # per-day grid: five hours near, three at the far day
                        map_days,
                        edr_acc=edr_acc,
                        # Standalone cycle decode stays deprioritised behind any
                        # interactive briefing. (The cycle ContextVar also
                        # resolves to BACKGROUND; explicit here for clarity.)
                        priority=DecodePriority.BACKGROUND,
                        pool_soundings=pool_soundings,
                    )
                    api_calls = 0
                    logger.info(
                        "Model ecmwf: %d snapshot values from GRIB (%d files)",
                        len(snapshots), len(grib_run_files),
                    )
                else:
                    logger.info("Fetching %s forecasts (init %s) for %d airports",
                                model, init_time, len(airports))
                    # GFS/ICON GRIB diagnostics are fetched alongside and
                    # attached before the sounding pass (#635).
                    with open_meteo_meter() as om_meter:
                        snapshots, api_calls = fetch_model_snapshots(
                            model, init_time, airports, session, edr_acc=edr_acc,
                            days=map_days,
                            pool_soundings=pool_soundings,
                            priority=DecodePriority.BACKGROUND,
                        )
                    total_api_calls += api_calls
                    total_weighted_calls += om_meter.usage.weight
                    logger.info("Model %s: %d snapshot values from Open-Meteo (%d API calls)",
                                model, len(snapshots), api_calls)

                stored = _store_snapshots(snapshots, db, region=region)
                db.commit()
                snapshots_stored += stored
                logger.info("Model %s: stored %d snapshots", model, stored)
                del snapshots
                models_fetched += 1
                _rss_log(f"after {model}")

        else:
            logger.info("Skipping forecast fetch (score-only cycle)")

        t_fetch_done = time.monotonic()

        if score_observations:
            # Phase D: Score against snapshots + observations already in DB.
            # METAR fetch is owned by run_metar_ingest_cycle on its own loop —
            # this cycle is a pure-DB operation now.
            t_obs_done = time.monotonic()
            scores_created = _score_cycle(now, airports, airports_db_path, db)
            t_score_done = time.monotonic()
            logger.info("Created %d scores", scores_created)
        else:
            t_obs_done = t_fetch_done
            t_score_done = t_fetch_done
            logger.info("Skipping observations + scoring (fetch-only cycle)")

        # Phase E: Prune (always — cheap, keeps the table bounded).
        pruned = _prune_old_snapshots(db)
        if pruned:
            logger.info("Pruned %d old forecast snapshots", pruned)

        # Log API usage
        if total_api_calls > 0:
            from weatherbrief.api.usage import log_api_usage
            log_api_usage(
                db,
                service="open_meteo",
                pipeline="verification",
                api_calls=total_api_calls,
                weighted_calls=total_weighted_calls,
            )

        # Record cycle metrics
        t_end = time.monotonic()
        duration_ms = int((t_end - t_start) * 1000)

        # Stop the sampler before building the cycle row so peaks land in the
        # same DB transaction as the rest of the metrics.
        peaks = memory_sampler.stop()
        cycle_source = f"standalone_{cycle_type}"

        cycle_row = VerificationCycleRow(
            started_at=now,
            duration_ms=duration_ms,
            source=cycle_source,
            # fetch+store is interleaved per model, so combined into phase_fetch
            phase_fetch_ms=int((t_fetch_done - t_start) * 1000),
            phase_gather_ms=int((t_obs_done - t_fetch_done) * 1000),
            phase_score_ms=int((t_score_done - t_obs_done) * 1000),
            airports=len(airports),
            observations_stored=obs_stored,
            scored=scores_created,
            peak_rss_mb=peaks.peak_rss_mb,
            peak_cgroup_mb=peaks.peak_cgroup_mb,
        )
        db.add(cycle_row)
        db.commit()

        _rss_log(f"end ({cycle_type})")
        # The sampled peaks ride the boundary line rather than a bespoke log of
        # their own. This cycle had the windowed figures all along, yet its
        # boundary line still ended in the bare since-container-start peak —
        # the exact ambiguity #506 removes, left standing at the one call site
        # that could already have avoided it (PR #507 review).
        log_memory(
            f"standalone {cycle_type}", logger,
            task_peak_rss_mb=peaks.peak_rss_mb,
            task_peak_cgroup_mb=peaks.peak_cgroup_mb,
            task_peak_samples=peaks.samples,
        )

        # Anomaly check runs after commit so the current cycle's row exists
        # in the table — keeps the baseline query consistent across cycles.
        # Failures here must not propagate (they'd mark a successful cycle as
        # failed in `_record_failed_cycle`).
        try:
            _check_memory_anomaly(db, cycle_source, peaks, cycle_started_at=now)
        except Exception:
            logger.warning("Memory anomaly check failed", exc_info=True)

        return {
            "cycle_type": cycle_type,
            "models_fetched": models_fetched,
            "snapshots_stored": snapshots_stored,
            "observations_stored": obs_stored,
            "scores_created": scores_created,
            "pruned": pruned,
            "duration_ms": duration_ms,
        }

    except Exception:
        db.rollback()
        # Best-effort sampler stop on the error path so the daemon thread
        # doesn't outlive the cycle. Peaks aren't persisted in the failed
        # cycle row (kept simple — the DB-side _record_failed_cycle uses a
        # fresh session for isolation).
        try:
            memory_sampler.stop()
        except Exception:
            pass
        # Record the failure in a separate session so the error row survives
        _record_failed_cycle(now, t_start, cycle_type, len(airports))
        raise
    finally:
        session.close()
        db.close()


# ---------------------------------------------------------------------------
# METAR ingest cycle — fires every 30 min, decoupled from scoring
# ---------------------------------------------------------------------------


def run_standalone_prefetch(
    airports: list[WatchlistAirport],
    *,
    pool_soundings: bool = False,
    region: str = "eu",
) -> dict:
    """Warm the GRIB caches the next forecast cycle reads; store nothing.

    A compute node's forecast cycle is bound by its download link: since the
    map rows come from GRIB (#914) it pulls ~9 GB of GFS and ICON before it can
    push, which made it land past the droplet's ingest deadline. Those runs are
    published hours before the 07/19Z cycle, so the node runs this an hour
    earlier and the cycle itself reads a warm cache.

    Runs the cycle's own GFS/ICON legs (:func:`fetch_model_snapshots`, same
    run from :func:`select_grib_snapshot_init`, same arguments) and discards the rows, so
    every download, cloud-diag file, reduced GFS column and ICON zarr lands
    under exactly the keys the cycle looks up. Only models in
    ``WB_GRIB_SNAPSHOTS``: for the others there is nothing to warm, only
    Open-Meteo calls to repeat. ECMWF arrives by rsync, outside this. A model
    whose run is already stored is skipped, as the cycle would skip it, and so
    is one with no GRIB run published through the map horizon: the cycle would
    then fall back to Open-Meteo's init, and guessing that run here could cost
    its GBs for nothing.

    Writes no snapshot and no cycle row. Returns a per-model summary.
    """
    if region not in STANDALONE_MODELS_BY_REGION:
        raise ValueError(f"region {region!r} is not onboarded")

    from flyfun_common.db import SessionLocal
    from weatherbrief.fetch.grib import DecodePriority, _grib_session
    from weatherbrief.fetch.grib.primary import grib_snapshot_models

    t_start = time.monotonic()
    enabled = grib_snapshot_models()
    models = [m for m in STANDALONE_MODELS_BY_REGION[region] if m in enabled]
    summary: dict[str, str] = {}
    if not models:
        logger.info("Prefetch: no GRIB snapshot model enabled, nothing to warm")
        return {"models": summary, "duration_ms": 0}

    db = SessionLocal()
    session = _grib_session()
    try:
        for model in models:
            days = MAP_FORECAST_DAYS.get(model, 4)
            init_time = select_grib_snapshot_init(model, days, session=session)
            if init_time is None:
                logger.warning("Prefetch: no %s GRIB run published through the "
                               "map horizon, skipping", model)
                summary[model] = "no GRIB run published"
                continue
            existing = db.execute(
                select(AirportForecastSnapshotRow.id)
                .where(AirportForecastSnapshotRow.model == model)
                .where(AirportForecastSnapshotRow.model_init_time == init_time)
                .limit(1)
            ).scalar_one_or_none()
            if existing is not None:
                logger.info("Prefetch: %s init %s already stored, skipping", model, init_time)
                summary[model] = "already stored"
                continue
            t_model = time.monotonic()
            logger.info("Prefetch: warming %s (init %s) for %d airports",
                        model, init_time, len(airports))
            snapshots, _ = fetch_model_snapshots(
                model, init_time, airports, session,
                days=days,
                pool_soundings=pool_soundings,
                priority=DecodePriority.BACKGROUND,
            )
            elapsed = time.monotonic() - t_model
            logger.info("Prefetch: %s init %s warm in %.0fs (%d rows discarded)",
                        model, init_time, elapsed, len(snapshots))
            summary[model] = f"warm in {elapsed:.0f}s"
            del snapshots
    finally:
        session.close()
        db.close()

    return {"models": summary, "duration_ms": int((time.monotonic() - t_start) * 1000)}


def run_metar_ingest_cycle(
    airports: list[WatchlistAirport],
    airports_db_path: str,
) -> dict:
    """Fetch METAR/TAF for the watchlist and upsert into verification_observations.

    Called from the 30-min METAR ingest loop. Does no forecast fetch and no
    scoring — those are owned by the forecast-fetch and verification loops
    respectively. The 30-min bucket dedup in :func:`store_observations`
    means cycles firing at HH:05 and HH:35 each insert at most one row per
    airper-bucket, so SPECIs land alongside regular reports.

    Returns a summary dict; persists a row in ``verification_cycles`` with
    ``source='metar_ingest'``.
    """
    from flyfun_common.db import SessionLocal

    t_start = time.monotonic()
    started_at = datetime.now(timezone.utc)

    db = SessionLocal()
    try:
        try:
            obs_stored = _fetch_and_store_observations(
                airports, airports_db_path, db,
            )
            db.commit()
        except Exception:
            db.rollback()
            _record_failed_cycle(
                started_at, t_start, "metar_ingest", len(airports),
            )
            raise

        duration_ms = int((time.monotonic() - t_start) * 1000)

        cycle_row = VerificationCycleRow(
            started_at=started_at,
            duration_ms=duration_ms,
            source="metar_ingest",
            phase_fetch_ms=duration_ms,
            airports=len(airports),
            observations_stored=obs_stored,
            scored=0,
        )
        db.add(cycle_row)
        db.commit()

        return {
            "cycle_type": "metar_ingest",
            "airports": len(airports),
            "observations_stored": obs_stored,
            "duration_ms": duration_ms,
        }
    finally:
        db.close()


def run_post_cycle_tasks(airports_db_path: str, cycle_type: str) -> None:
    """Daily-stats rollup + dashboard cache rebuild after a standalone cycle.

    Shared by the scheduler's in-process fallback path and the CLI
    (``--with-rollup``) so the subprocess path (#236) keeps post-cycle
    behaviour identical. Each step is independently fail-safe — a rollup
    failure must not block the cache rebuild, and neither failure marks
    the cycle itself as failed.

    Cycle-aware (#448): each cycle type only rebuilds what it can have
    changed. Forecast cycles write snapshots but create no scores, so the
    rollup and the stats/leaderboard caches are input-unchanged; light
    cycles score but don't touch snapshots, so the forecast_map cache is
    input-unchanged. The legacy combined ``full`` cycle rebuilds everything.

    Caveat: the "input-unchanged" invariant holds for standalone-source
    stats only. Flight-source scores accumulate continuously on the 10-min
    ``run_verification_loop``, so skipping the stats rebuild on forecast
    cycles means ``stats:flight:*`` refreshes on light cycles only (5x/day
    instead of 7x). Acceptable: ``is_stale()`` trips on the cached entry and
    the admin dashboard falls back to a live query, which is cheap for the
    small flight source.
    """
    from flyfun_common.db import SessionLocal

    include_score_stats = cycle_type != "forecast"
    include_forecast_map = cycle_type != "light"

    # Roll up freshly-scored days into verification_daily_stats BEFORE the
    # cache rebuild so the cache reflects today's scores. Idempotent — re-
    # rolls "yesterday" once per cycle, plus any older missing days. Cheap
    # (~12K rows/day, pure SQL).
    if include_score_stats:
        try:
            from weatherbrief.tasks.verification_daily_rollup import (
                rollup_today_and_pending,
            )

            rollup_db = SessionLocal()
            try:
                n_rows = rollup_today_and_pending(rollup_db)
                rollup_db.commit()
                if n_rows:
                    logger.info(
                        "Standalone %s cycle: %d daily-stats rows rolled up",
                        cycle_type, n_rows,
                    )
            except Exception:
                rollup_db.rollback()
                raise
            finally:
                rollup_db.close()
        except Exception:
            logger.error("verification_daily_stats rollup failed", exc_info=True)
    else:
        logger.info(
            "Standalone %s cycle: skipping rollup + stats/leaderboard cache "
            "(cycle creates no scores)",
            cycle_type,
        )

    try:
        from weatherbrief.tasks.cache_builder import rebuild_all

        cache_db = SessionLocal()
        try:
            cache_result = rebuild_all(
                cache_db, airports_db_path,
                include_forecast_map=include_forecast_map,
                include_score_stats=include_score_stats,
            )
            logger.info(
                "Standalone %s cycle: cache rebuilt (%dms)",
                cycle_type, cache_result["duration_ms"],
            )
        finally:
            cache_db.close()
    except Exception:
        logger.error("Cache rebuild failed", exc_info=True)


def _record_failed_cycle(
    started_at: datetime,
    t_start: float,
    cycle_type: str,
    airport_count: int,
    error_message: str | None = None,
) -> None:
    """Commit a VerificationCycleRow with error info using a fresh session.

    ``error_message`` overrides the default traceback capture — used by the
    scheduler's subprocess supervisor (#236), which records failures for
    child cycles that died without reaching their own exception path (e.g.
    SIGKILL from the OOM killer, or a supervisor timeout).
    """
    import traceback

    from flyfun_common.db import SessionLocal

    duration_ms = int((time.monotonic() - t_start) * 1000)
    error_msg = (error_message or traceback.format_exc())[-500:]  # last 500 chars

    # New metar_ingest cycle keeps its bare source name; the legacy
    # standalone cycles prefix it for backward-compat with existing queries.
    source = cycle_type if cycle_type == "metar_ingest" else f"standalone_{cycle_type}"

    try:
        err_db = SessionLocal()
        cycle_row = VerificationCycleRow(
            started_at=started_at,
            duration_ms=duration_ms,
            source=source,
            phase_fetch_ms=0,
            phase_find_ms=0,
            phase_gather_ms=0,
            phase_score_ms=0,
            phase_finalize_ms=0,
            airports=airport_count,
            observations_stored=0,
            scored=0,
            error=error_msg,
        )
        err_db.add(cycle_row)
        err_db.commit()
        err_db.close()
        logger.info("Recorded failed %s cycle in DB (%dms)", cycle_type, duration_ms)
    except Exception:
        logger.warning("Failed to record error cycle row", exc_info=True)
