"""METAR/TAF verification collection — Phase 1.

Collects METAR/TAF observations for flights in their active window
and stores them in the verification database. Observations are
standalone (keyed by icao + observation_time), flights link to them
via flight_verification_map.

Phase 2 adds scoring (model vs METAR, TAF vs METAR).
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session

from weatherbrief.db.models import (
    BriefingPackRow,
    FlightRow,
    FlightVerificationMapRow,
    VerificationCycleRow,
    VerificationObservationRow,
)
from weatherbrief.models.verification import VerificationObservation

logger = logging.getLogger(__name__)

_DEFAULT_CORRIDOR_NM = 15.0
_BATCH_SIZE = 400  # airports per euro_aip call; it batches the requests itself

REPORT_TYPE_METAR = "METAR"
REPORT_TYPE_SPECI = "SPECI"


def routine_observation_filter():
    """SQL predicate matching routine METARs, excluding SPECIs.

    Scoring reads through this so that storing SPECIs cannot move any existing
    metric. SPECIs are issued *because* conditions are significant, which makes
    them a deliberately bad-weather-biased sample: feeding them to the scorers
    would depress measured model skill by an amount that is an artefact of the
    collection policy, not of the models.

    Both scoring paths would be affected, by different mechanisms — the flight
    path creates one score per linked observation, so extra rows are extra
    scores; the standalone path picks the observation *closest* to the cycle
    time from a ±90 min window, so a SPECI can displace the routine report that
    would otherwise have been scored.

    NULL is routine. Rows written before migration 091 are whatever
    ``latest_metar`` returned — overwhelmingly routine, and any stray SPECI
    among them is already reflected in today's numbers. Treating NULL as
    routine is what makes this change exactly behaviour-preserving until
    ``verify backfill-report-type`` is run deliberately.
    """
    return or_(
        VerificationObservationRow.report_type.is_(None),
        VerificationObservationRow.report_type != REPORT_TYPE_SPECI,
    )


def is_routine(report_type: str | None) -> bool:
    """In-Python counterpart of :func:`routine_observation_filter`."""
    return report_type != REPORT_TYPE_SPECI

# METAR/TAF timestamps encode only DDHHMM, so the month and year are inferred
# from context by the parser.  Getting that wrong is silent and corrosive:
# observation_time is the natural key, the dedup bucket key, and what every
# score is joined on, so a wrong month scores an observation against an
# entirely different forecast (issue #519).
#
# A report is always issued shortly *before* we collect it.  A collected-at
# time in the future is therefore impossible and means the date was
# reconstructed wrongly — refuse to store it rather than let it propagate.
# Stale reports are legitimate (a closed aerodrome may not issue for days), so
# those are only logged.
_OBS_MAX_AHEAD = timedelta(hours=6)
_OBS_STALE_WARN = timedelta(days=7)


def _as_utc(dt: datetime) -> datetime:
    """Attach UTC to a naive datetime; pass an aware one through."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def _observation_time_problem(obs_time, collected_at) -> str | None:
    """Return a reason string if `obs_time` cannot be a real observation time.

    Returns None when the time is usable.  A non-None result for a *future*
    time means the row must be dropped; staleness is reported by the caller
    but not treated as fatal.
    """
    if obs_time is None:
        return "missing observation_time"
    obs_time = _as_utc(obs_time)
    if obs_time - collected_at > _OBS_MAX_AHEAD:
        return (
            f"observation_time {obs_time.isoformat()} is ahead of collection "
            f"{collected_at.isoformat()} — month inference likely wrong"
        )
    return None


# ---------------------------------------------------------------------------
# Phase A — Find active flights
# ---------------------------------------------------------------------------


def find_verifiable_flights(db: Session) -> list[FlightRow]:
    """Find flights in the observation window with at least one briefing pack.

    Window: departure_time - 1h  ≤  now  ≤  departure_time + duration + 1h
    """
    now = datetime.now(timezone.utc)

    stmt = (
        select(FlightRow)
        .join(BriefingPackRow)
        .where(
            FlightRow.verification_status.is_(None)
            | ~FlightRow.verification_status.in_(["complete", "scored"])
        )
        .where(FlightRow.departure_time <= now + timedelta(hours=1))
        .distinct()
    )
    rows = db.execute(stmt).scalars().all()

    active: list[FlightRow] = []
    for row in rows:
        dep = row.departure_time
        if dep is not None and dep.tzinfo is None:
            dep = dep.replace(tzinfo=timezone.utc)
        if dep is None:
            continue
        flight_end = dep + timedelta(hours=row.flight_duration_hours or 0)
        window_end = flight_end + timedelta(hours=1)
        if now <= window_end:
            active.append(row)

    return active


# ---------------------------------------------------------------------------
# Phase A — Gather & deduplicate airports
# ---------------------------------------------------------------------------


def _resolve_corridor_airports(
    flight_row: FlightRow,
    airports_db_path: str,
    corridor_nm: float,
) -> list[tuple[str, float]]:
    """Resolve corridor airports for a flight via local spatial query.

    Uses model.find_airports_near_route() which queries the local SQLite
    airport database — no network calls. METAR/TAF fetching happens only
    once, later in Phase B.

    Returns list of (icao, distance_from_route_nm).
    """
    from weatherbrief.airports import _load_airport_model, resolve_waypoints, route_navpoints

    waypoints_raw = json.loads(flight_row.waypoints_json or "[]")
    if len(waypoints_raw) < 2:
        return []

    route_icaos = [
        wp.get("icao", wp) if isinstance(wp, dict) else wp
        for wp in waypoints_raw
    ]

    # Place navaids and fixes too, so the corridor follows the filed route
    # (a code is otherwise placed only if it is an airport). Runs once per
    # flight — the result is cached in flight_verification_map.
    route_points: list = route_icaos
    try:
        route_points = route_navpoints(resolve_waypoints(route_icaos, airports_db_path)[0])
    except KeyError:
        logger.warning(
            "Verification: could not resolve route %s; using its airports only",
            "-".join(route_icaos),
        )

    model = _load_airport_model(airports_db_path)
    nearby = model.find_airports_near_route(route_points, distance_nm=corridor_nm)

    airports: list[tuple[str, float]] = []
    for entry in nearby:
        airport = entry["airport"]
        airports.append((airport.ident, entry["segment_distance_nm"]))

    return airports


def gather_airports(
    flights: list[FlightRow],
    db: Session,
    airports_db_path: str,
    corridor_nm: float = _DEFAULT_CORRIDOR_NM,
) -> dict[str, set[str]]:
    """Gather all corridor airports across active flights, deduplicated.

    For flights with verification_status=NULL (first cycle), runs a spatial
    query and caches (flight_id, icao, distance) in flight_verification_map.
    For flights with verification_status="collecting", reads cached ICAOs.

    Returns:
        dict mapping icao → set of flight_ids that need it.
    """
    icao_to_flights: dict[str, set[str]] = {}

    for row in flights:
        if row.verification_status == "collecting":
            # Read cached ICAOs from map
            cached = db.execute(
                select(FlightVerificationMapRow.icao)
                .where(FlightVerificationMapRow.flight_id == row.id)
                .distinct()
            ).scalars().all()
            for icao in cached:
                icao_to_flights.setdefault(icao, set()).add(row.id)
        else:
            # First cycle — spatial query, cache results, set status
            try:
                airports = _resolve_corridor_airports(
                    row, airports_db_path, corridor_nm,
                )
            except Exception:
                logger.warning(
                    "Failed to resolve corridor airports for %s", row.id,
                    exc_info=True,
                )
                continue

            for icao, distance in airports:
                icao_to_flights.setdefault(icao, set()).add(row.id)
                # Cache in map (observation_id=NULL for now)
                existing = db.execute(
                    select(FlightVerificationMapRow)
                    .where(FlightVerificationMapRow.flight_id == row.id)
                    .where(FlightVerificationMapRow.icao == icao)
                    .where(FlightVerificationMapRow.observation_id.is_(None))
                ).scalar_one_or_none()
                if existing is None:
                    db.add(FlightVerificationMapRow(
                        flight_id=row.id,
                        icao=icao,
                        distance_from_route_nm=distance,
                    ))

            row.verification_status = "collecting"

    db.flush()
    return icao_to_flights


# ---------------------------------------------------------------------------
# Phase B — Batch fetch METAR/TAF
# ---------------------------------------------------------------------------


def _resolve_taf(raw, now: datetime):
    """The airport's latest TAF, or None if its issue time is untrustworthy.

    Resolved once per airport rather than once per report: the TAF is the same
    for every METAR/SPECI in the fetch window, and only the *applicable trend*
    within it depends on the observation time.
    """
    taf = raw.latest_taf
    # taf_issue_time comes from the same day-of-month inference as the
    # METAR time and is itself part of uq_taf_verif_key on
    # taf_verification_scores, so it needs the same guard. A bad issue
    # time makes the whole TAF untrustworthy as a key, but says nothing
    # about the METAR — drop the TAF fields and keep the observation.
    if taf is not None and taf.observation_time is not None:
        taf_problem = _observation_time_problem(taf.observation_time, now)
        if taf_problem is not None:
            logger.error(
                "Dropping %s TAF: %s (raw: %s)",
                raw.icao, taf_problem, (taf.raw_text or "")[:80],
            )
            return None
    return taf


def _build_observation(
    icao: str,
    metar,
    taf,
    now: datetime,
) -> VerificationObservation | None:
    """Build one observation from a single METAR or SPECI report.

    Returns None when the report's timestamp fails the natural-key guard, so
    one bad report drops without taking the airport's other reports with it.
    """
    from euro_aip.briefing.weather.analysis import WeatherAnalyzer

    from weatherbrief.tasks.metar_clouds import metar_cloud_fields

    # Guard the natural key at the boundary — see _observation_time_problem.
    problem = _observation_time_problem(metar.observation_time, now)
    if problem is not None:
        logger.error(
            "Rejecting %s observation: %s (raw: %s)",
            icao, problem, (metar.raw_text or "")[:80],
        )
        return None

    obs_age = now - _as_utc(metar.observation_time)
    if obs_age > _OBS_STALE_WARN:
        logger.warning(
            "%s observation is %s old at collection (raw: %s)",
            icao, obs_age, (metar.raw_text or "")[:80],
        )

    # euro_aip hands back a WeatherType enum; tolerate a plain string or a
    # missing attribute so one odd report cannot fail the whole airport.
    raw_type = getattr(metar, "report_type", None)
    report_type = getattr(raw_type, "value", raw_type) or REPORT_TYPE_METAR

    obs = VerificationObservation(
        icao=icao,
        observation_time=_as_utc(metar.observation_time),
        collected_at=now,
        metar_raw=metar.raw_text,
        report_type=report_type,
        ceiling_ft=metar.ceiling_ft,
        visibility_m=metar.visibility_meters,
        wind_dir=metar.wind_direction,
        wind_speed_kt=metar.wind_speed,
        wind_gust_kt=metar.wind_gust,
        temperature_c=metar.temperature,
        dewpoint_c=metar.dewpoint,
        qnh=metar.altimeter,
        weather=list(metar.weather_conditions) if metar.weather_conditions else [],
    )

    if metar.flight_category is not None:
        obs.flight_category = metar.flight_category.value

    # Re-parsed from the raw text rather than read off `metar`, so ingest and
    # `verify backfill-cloud-layers` cannot disagree (#793).
    clouds = metar_cloud_fields(metar.raw_text, obs.observation_time)
    if clouds is not None:
        obs.cloud_layers = clouds["cloud_layers"]
        obs.lowest_cloud_base_ft = clouds["lowest_cloud_base_ft"]
        obs.convective_cloud = clouds["convective_cloud"]

    # A TAF whose validity does not contain the observation is not a forecast
    # for it — aviationweather.gov hands back the latest TAF however old, so
    # scoring it against this METAR would grade an expired forecast (#610).
    if taf is not None and WeatherAnalyzer.taf_covers(taf, _as_utc(metar.observation_time)):
        obs.taf_raw = taf.raw_text
        if taf.observation_time is not None:
            # `_as_utc` here is load-bearing, not belt-and-braces: this
            # is an *assignment*, and Pydantic only runs field
            # validators on assignment under
            # `validate_assignment=True`, which this model does not set
            # — so `VerificationObservation._aware_utc` covers the
            # constructor path only. A naive value would otherwise reach
            # the `TZDateTime` column and raise `StatementError`, which
            # the flush below catches only as `IntegrityError`, taking
            # down the whole batch rather than this one row.
            obs.taf_issue_time = _as_utc(taf.observation_time)

        applicable = WeatherAnalyzer.find_applicable_taf(
            taf, metar.observation_time,
        )
        if applicable is not None:
            obs.taf_applicable = applicable.raw_text
            if applicable.flight_category is not None:
                obs.taf_flight_category = applicable.flight_category.value
            obs.taf_ceiling_ft = getattr(applicable, "ceiling_ft", None)
            obs.taf_visibility_m = getattr(applicable, "visibility_meters", None)
            obs.taf_wind_dir = applicable.wind_direction
            obs.taf_wind_speed_kt = applicable.wind_speed
            obs.taf_wind_gust_kt = applicable.wind_gust

    return obs


def fetch_observations_batch(
    icaos: list[str],
    airports_db_path: str,
    *,
    report_sink=None,
) -> list[VerificationObservation]:
    """Fetch current METAR/TAF for a list of ICAOs.

    Chunks into calls of 400 airports; ``euro_aip`` splits them further to stay
    under aviationweather.gov's cap of 400 reports per answer.
    Returns parsed VerificationObservation objects for airports with METARs.

    Every report in the fetch window is returned, not just the most recent
    one. ``euro_aip`` already fetches three hours of history and already
    distinguishes SPECI from METAR; taking only ``latest_metar`` discarded
    roughly five reports in six, and with them every SPECI that a routine
    report happened to follow. SPECIs are issued *because* conditions changed
    significantly, so they are exactly the observations worth keeping.

    De-duplication against what is already stored is ``store_observations``'
    job — this function is a pure read.

    ``report_sink(icao, reports)`` (optional) receives every fetched airport's
    raw euro_aip reports, so the live-layer tick (#637) can reuse this fetch
    instead of making its own. It changes nothing about what is returned.
    An airport whose METAR or TAF request failed is not passed to it, so the
    tick asks for it again; reports we did get for it are still returned.
    """
    from euro_aip.briefing.weather.route_weather import RouteWeatherService
    from weatherbrief.airports import _load_airport_model

    model = _load_airport_model(airports_db_path)
    service = RouteWeatherService()
    now = datetime.now(timezone.utc)
    all_obs: list[VerificationObservation] = []

    # Process in chunks
    for i in range(0, len(icaos), _BATCH_SIZE):
        chunk = icaos[i : i + _BATCH_SIZE]

        try:
            result = service.fetch_route_weather(
                route_icaos=chunk,
                corridor_nm=1,  # minimal corridor — just enough to find the airports themselves
                model=model,
            )
        except Exception:
            logger.warning(
                "METAR/TAF fetch failed for chunk %d-%d", i, i + len(chunk),
                exc_info=True,
            )
            continue

        failed = set(result.metar_failed or ()) | set(result.taf_failed or ())
        for raw in result.airports:
            if report_sink is not None and raw.icao not in failed:
                try:
                    report_sink(raw.icao, raw.reports.all())
                except Exception:
                    logger.warning("report_sink failed for %s", raw.icao, exc_info=True)
            # `.metars()` is METAR *and* SPECI; chronological keeps the
            # insertion order deterministic for the bucket filter downstream.
            reports = raw.reports.metars().chronological().all()
            if not reports:
                continue  # Skip airports without METAR

            taf = _resolve_taf(raw, now)

            for metar in reports:
                obs = _build_observation(raw.icao, metar, taf, now)
                if obs is not None:
                    all_obs.append(obs)

    return all_obs


# ---------------------------------------------------------------------------
# Phase C — Store & link
# ---------------------------------------------------------------------------


def _should_skip_for_bucket_dedup(
    db: Session, icao: str, obs_time: datetime,
) -> bool:
    """30-min bucket filter: keep at most one *routine* observation per airport
    per 30-minute bucket (``[HH:00, HH:30)`` and ``[HH:30, HH+1:00)``).

    Returns True if a routine observation already exists for this
    (icao, bucket) — the caller should skip this observation. Once an
    observation is stored it is never replaced, since scores or FK references
    may already point to it.

    METARs are normally issued every 30 minutes, so one per bucket is very
    nearly lossless for routine reports; the filter exists to stop the ingest
    loop (firing every 30 min over a 3-hour fetch window) from re-storing what
    it already has.

    **SPECIs are exempt at both ends**, and both halves matter:

    - a SPECI is never *skipped*, because it is issued precisely when
      conditions changed significantly — thunderstorm onset, ceiling collapse,
      visibility crossing a threshold — which is the truth signal the
      convective and ceiling verification work needs;
    - a SPECI never *claims* a bucket either. Without that, an early SPECI
      would block the routine METAR behind it, which is the original bug
      inverted: the caller would keep one report per bucket as before, just a
      different one, and the routine baseline every existing score is built on
      would start disappearing.

    Caller must therefore pass only routine observations here.
    """
    bucket_minute = 0 if obs_time.minute < 30 else 30
    bucket_start = obs_time.replace(minute=bucket_minute, second=0, microsecond=0)
    bucket_end = bucket_start + timedelta(minutes=30)
    existing = db.execute(
        select(VerificationObservationRow.id)
        .where(VerificationObservationRow.icao == icao)
        .where(VerificationObservationRow.observation_time >= bucket_start)
        .where(VerificationObservationRow.observation_time < bucket_end)
        .where(routine_observation_filter())
        .limit(1)
    ).scalar_one_or_none()

    return existing is not None


def _flight_windows(
    db: Session, flight_ids: set[str],
) -> dict[str, tuple[datetime, datetime]]:
    """Observation window per flight: departure-1h .. departure+duration+1h.

    The same bounds :func:`find_verifiable_flights` and
    :func:`finalize_completed_flights` use, so linkage cannot outlive
    eligibility.

    ``flights.departure_time`` is NOT NULL, so every live flight gets an
    entry. A missing one therefore means the flight row itself is gone, and
    the caller declines to link rather than guessing.
    """
    if not flight_ids:
        return {}

    rows = db.execute(
        select(FlightRow).where(FlightRow.id.in_(flight_ids))
    ).scalars().all()

    windows: dict[str, tuple[datetime, datetime]] = {}
    for row in rows:
        dep = row.departure_time
        if dep is None:
            continue
        if dep.tzinfo is None:
            dep = dep.replace(tzinfo=timezone.utc)
        end = dep + timedelta(hours=row.flight_duration_hours or 0)
        windows[row.id] = (dep - timedelta(hours=1), end + timedelta(hours=1))
    return windows


def store_observations(
    observations: list[VerificationObservation],
    icao_to_flights: dict[str, set[str]],
    db: Session,
) -> int:
    """Store observations and create flight linkages.

    Deduplicates on (icao, observation_time), then applies the
    one-per-30-min-bucket filter to *routine* reports only, so HH:00 and HH:30
    METARs both land. SPECIs bypass the bucket entirely — see
    :func:`_should_skip_for_bucket_dedup` — and are stored but deliberately
    not linked to flights, because ``score_flight`` scores one row per linked
    observation. Returns count of newly inserted observations.
    """
    inserted = 0
    windows = _flight_windows(
        db, {fid for fids in icao_to_flights.values() for fid in fids},
    )

    for obs in observations:
        # Exact dedup: check if this METAR already stored
        existing = db.execute(
            select(VerificationObservationRow)
            .where(VerificationObservationRow.icao == obs.icao)
            .where(VerificationObservationRow.observation_time == obs.observation_time)
        ).scalar_one_or_none()

        if existing is not None:
            obs_row_id = existing.id
        else:
            # One-per-30-min-bucket filter: keep first arrival per bucket.
            # SPECIs bypass it entirely — see _should_skip_for_bucket_dedup.
            if is_routine(obs.report_type) and _should_skip_for_bucket_dedup(
                db, obs.icao, obs.observation_time,
            ):
                continue

            row = VerificationObservationRow(
                icao=obs.icao,
                observation_time=obs.observation_time,
                collected_at=obs.collected_at,
                metar_raw=obs.metar_raw,
                report_type=obs.report_type,
                flight_category=obs.flight_category,
                ceiling_ft=obs.ceiling_ft,
                visibility_m=obs.visibility_m,
                wind_dir=obs.wind_dir,
                wind_speed_kt=obs.wind_speed_kt,
                wind_gust_kt=obs.wind_gust_kt,
                temperature_c=obs.temperature_c,
                dewpoint_c=obs.dewpoint_c,
                qnh=obs.qnh,
                weather=obs.weather_json(),
                cloud_layers=obs.cloud_layers,
                lowest_cloud_base_ft=obs.lowest_cloud_base_ft,
                convective_cloud=obs.convective_cloud,
                taf_raw=obs.taf_raw,
                taf_applicable=obs.taf_applicable,
                taf_issue_time=obs.taf_issue_time,
                taf_flight_category=obs.taf_flight_category,
                taf_ceiling_ft=obs.taf_ceiling_ft,
                taf_visibility_m=obs.taf_visibility_m,
                taf_wind_dir=obs.taf_wind_dir,
                taf_wind_speed_kt=obs.taf_wind_speed_kt,
                taf_wind_gust_kt=obs.taf_wind_gust_kt,
            )
            # The savepoint has to open *before* the row is added:
            # `begin_nested()` autoflushes pending state, so adding first put
            # the INSERT outside the `try` below and neither handler could see
            # it — the exception escaped `store_observations` and failed the
            # whole chunk. Adding inside the savepoint is what makes
            # `nested.commit()` the statement that raises.
            nested = db.begin_nested()
            try:
                db.add(row)
                nested.commit()  # flushes within savepoint
            except IntegrityError:
                nested.rollback()
                # Rolling the savepoint back already evicts the pending row;
                # expunging it again raises "not present in this Session".
                if row in db:
                    db.expunge(row)
                # Lost the race — another cycle inserted this observation
                existing = db.execute(
                    select(VerificationObservationRow)
                    .where(VerificationObservationRow.icao == obs.icao)
                    .where(VerificationObservationRow.observation_time == obs.observation_time)
                ).scalar_one_or_none()
                if existing is not None:
                    obs_row_id = existing.id
                else:
                    continue
            except StatementError:
                # Bad value for a column type — in practice a naive datetime
                # reaching a `TZDateTime` column, which raises `ValueError` in
                # the bind processor and surfaces here wrapped. Without this
                # clause the exception escapes the whole chunk (every airport
                # in the batch) instead of dropping the one bad observation:
                # `IntegrityError` above is the insert-race path and does not
                # match. Must stay *after* it — `IntegrityError` is itself a
                # `StatementError` subclass, so the reverse order would
                # swallow the race recovery.
                nested.rollback()
                if row in db:
                    db.expunge(row)
                logger.error(
                    "Skipping %s observation at %s — could not be stored",
                    obs.icao, obs.observation_time, exc_info=True,
                )
                continue
            else:
                obs_row_id = row.id
                inserted += 1

        # Link to flights. Two filters, for two different reasons.
        #
        # SPECIs are stored but never linked: score_flight scores one row per
        # linked observation, so linking them would add extra,
        # bad-weather-biased scores to every flight. They stay available to
        # offline analysis through the observation table.
        #
        # Routine reports are linked only inside the flight's own window. The
        # fetch returns euro_aip's full ~3-hour history, so without this a
        # flight's first cycle would link METARs from before its window even
        # opened, and two flights with overlapping corridors would each pick
        # up the other's earlier observations — scored in Phase D against
        # forecast hours that have nothing to do with them.
        flight_ids = (
            icao_to_flights.get(obs.icao, set())
            if is_routine(obs.report_type)
            else set()
        )
        for flight_id in flight_ids:
            window = windows.get(flight_id)
            if window is None or not (window[0] <= obs.observation_time <= window[1]):
                continue
            existing_link = db.execute(
                select(FlightVerificationMapRow)
                .where(FlightVerificationMapRow.flight_id == flight_id)
                .where(FlightVerificationMapRow.icao == obs.icao)
                .where(FlightVerificationMapRow.observation_id == obs_row_id)
            ).scalar_one_or_none()
            if existing_link is None:
                # Find distance from the cache row
                cache_row = db.execute(
                    select(FlightVerificationMapRow)
                    .where(FlightVerificationMapRow.flight_id == flight_id)
                    .where(FlightVerificationMapRow.icao == obs.icao)
                    .where(FlightVerificationMapRow.observation_id.is_(None))
                ).scalar_one_or_none()
                distance = cache_row.distance_from_route_nm if cache_row else None

                db.add(FlightVerificationMapRow(
                    flight_id=flight_id,
                    icao=obs.icao,
                    observation_id=obs_row_id,
                    distance_from_route_nm=distance,
                ))

    return inserted


# ---------------------------------------------------------------------------
# Phase E — Finalize completed flights
# ---------------------------------------------------------------------------


def finalize_completed_flights(db: Session) -> int:
    """Mark 'collecting' flights past their window as verification_complete.

    Queries the DB directly for flights still in 'collecting' status whose
    observation window has closed (now > departure + duration + 1h).

    Returns count of flights finalized.
    """
    now = datetime.now(timezone.utc)

    stmt = (
        select(FlightRow)
        .where(FlightRow.verification_status == "collecting")
        .where(FlightRow.departure_time.isnot(None))
    )
    rows = db.execute(stmt).scalars().all()

    finalized = 0
    for row in rows:
        dep = row.departure_time
        if dep is not None and dep.tzinfo is None:
            dep = dep.replace(tzinfo=timezone.utc)
        flight_end = dep + timedelta(hours=row.flight_duration_hours or 0)
        if now > flight_end + timedelta(hours=1):
            row.verification_status = "complete"
            finalized += 1

    return finalized


# ---------------------------------------------------------------------------
# Top-level collection orchestrator
# ---------------------------------------------------------------------------


def _ms_since(t0: float) -> int:
    """Milliseconds elapsed since monotonic timestamp *t0*."""
    return int((time.monotonic() - t0) * 1000)


def collect_and_store(
    db: Session,
    airports_db_path: str,
    corridor_nm: float = _DEFAULT_CORRIDOR_NM,
    *,
    report_sink=None,
) -> dict:
    """Run one complete collection cycle.

    ``report_sink`` is forwarded to :func:`fetch_observations_batch` (the
    live-layer tick shares this cycle's fetch).

    Returns summary dict with counts.
    """
    cycle_start = time.monotonic()
    started_at = datetime.now(timezone.utc)
    timings: dict[str, int] = {}

    # Phase E — finalize flights past their window (runs independently)
    t0 = time.monotonic()
    finalized = finalize_completed_flights(db)
    if finalized:
        db.commit()
    timings["finalize"] = _ms_since(t0)

    t0 = time.monotonic()
    scored = _score_completed(db, airports_db_path)
    timings["score"] = _ms_since(t0)

    # Phase A — find active flights
    t0 = time.monotonic()
    flights = find_verifiable_flights(db)
    timings["find"] = _ms_since(t0)

    if not flights:
        # No active flights — skip metrics row
        return {"flights": 0, "airports": 0, "observations": 0, "finalized": finalized, "scored": scored}

    t0 = time.monotonic()
    icao_to_flights = gather_airports(flights, db, airports_db_path, corridor_nm)
    timings["gather"] = _ms_since(t0)

    if not icao_to_flights:
        _record_cycle(db, started_at, cycle_start, timings,
                      flights=len(flights), airports=0, inserted=0,
                      finalized=finalized, scored=scored)
        return {"flights": len(flights), "airports": 0, "observations": 0, "finalized": finalized, "scored": scored}

    unique_icaos = sorted(icao_to_flights.keys())
    logger.info(
        "Verification: %d flight(s), %d unique airport(s)",
        len(flights), len(unique_icaos),
    )

    # Phase B — fetch METARs
    t0 = time.monotonic()
    observations = fetch_observations_batch(
        unique_icaos, airports_db_path, report_sink=report_sink,
    )
    timings["fetch"] = _ms_since(t0)

    # Phase C — store observations
    t0 = time.monotonic()
    inserted = store_observations(observations, icao_to_flights, db)
    timings["store"] = _ms_since(t0)

    _record_cycle(db, started_at, cycle_start, timings,
                  flights=len(flights), airports=len(unique_icaos),
                  inserted=inserted, finalized=finalized, scored=scored)

    db.commit()

    logger.info(
        "Verification: %d observations stored, %d flights finalized, %d scored",
        inserted, finalized, scored,
    )

    return {
        "flights": len(flights),
        "airports": len(unique_icaos),
        "observations": inserted,
        "finalized": finalized,
        "scored": scored,
    }


def _record_cycle(
    db: Session,
    started_at: datetime,
    cycle_start: float,
    timings: dict[str, int],
    *,
    flights: int,
    airports: int,
    inserted: int,
    finalized: int,
    scored: int,
) -> None:
    """Insert a verification_cycles row with timing metrics."""
    db.add(VerificationCycleRow(
        started_at=started_at,
        duration_ms=_ms_since(cycle_start),
        phase_finalize_ms=timings.get("finalize", 0),
        phase_find_ms=timings.get("find", 0),
        phase_gather_ms=timings.get("gather", 0),
        phase_fetch_ms=timings.get("fetch", 0),
        phase_store_ms=timings.get("store", 0),
        phase_score_ms=timings.get("score", 0),
        flights=flights,
        airports=airports,
        observations_stored=inserted,
        finalized=finalized,
        scored=scored,
    ))


def _score_completed(db: Session, airports_db_path: str) -> int:
    """Score any flights with verification_status='complete'.

    Returns count of flights scored.
    """
    from weatherbrief.tasks.scoring import score_completed_flights

    try:
        result = score_completed_flights(db, airports_db_path)
        db.commit()
        return result["flights_scored"]
    except Exception:
        logger.warning("Scoring cycle failed", exc_info=True)
        db.rollback()
        return 0
