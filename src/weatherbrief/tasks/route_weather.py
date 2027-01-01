"""Route METAR/TAF fetch and observation-vs-model comparison.

Only used on D-0 (day of flight) when real observations add value.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from weatherbrief.models.analysis import RouteConfig, WaypointForecast
from weatherbrief.models.airport_conditions import RunwayEnd
from weatherbrief.models.observations import (
    AirportObservation,
    ObservationComparison,
    RealtimeRefreshResult,
    RouteObservations,
    RouteSigmets,
    SigmetAlongRoute,
    as_utc,
)

logger = logging.getLogger(__name__)


class SigmetSourceUnavailable(Exception):
    """A shared SIGMET source that already logged its upstream failure.

    :func:`run_realtime_refresh` skips the SIGMET step quietly on this, so a
    once-per-tick outage isn't re-logged with a traceback for every flight.
    """

# Flight category severity: higher index = worse conditions
_CATEGORY_ORDER = {"VFR": 0, "MVFR": 1, "IFR": 2, "LIFR": 3}


def _worst_category(categories: list[str]) -> str | None:
    """Return the most restrictive flight category from a list."""
    valid = [c for c in categories if c in _CATEGORY_ORDER]
    if not valid:
        return None
    return max(valid, key=lambda c: _CATEGORY_ORDER[c])


def _find_nearest_waypoint(
    enroute_distance_nm: float | None,
    route: RouteConfig,
    route_distances: list[float],
) -> str:
    """Find the route waypoint closest to a given enroute distance."""
    if enroute_distance_nm is None or not route_distances:
        return route.origin.icao
    best_idx = 0
    best_delta = abs(route_distances[0] - enroute_distance_nm)
    for i, d in enumerate(route_distances[1:], 1):
        delta = abs(d - enroute_distance_nm)
        if delta < best_delta:
            best_delta = delta
            best_idx = i
    return route.waypoints[best_idx].icao


# Route-distance math now lives in analysis.route_geometry so the alternates
# stage doesn't reach into this module's privates. Kept as a module-level alias
# for the existing internal callers (and tests that import it from here).
from weatherbrief.analysis.route_geometry import (  # noqa: E402
    compute_route_distances as _compute_route_distances,
)


#: A METAR's visibility tops out at 9999 ("10 km or more"); CAVOK reads 10000.
METAR_VISIBILITY_CAP_M = 9999


#: The METAR is compared with the model at its own time only when a model hour
#: is this close to it (half a 3-hourly step). ``at_time`` clamps to the
#: forecast's first/last hour, which would otherwise pass for a same-time
#: comparison (#1105).
METAR_MODEL_HOUR_MAX_GAP = timedelta(minutes=90)


def _sounding_at_hour(hourly, model_name: str, cloud_source: str | None):
    """A sounding for a model hour the pipeline did not analyse (#1105: the
    METAR's hour), with its cloud axis resolved like the advisories'
    (``cloud_source``), for ``reconcile_ceiling``. None when the hour has no
    usable profile or the analysis fails: the ceiling then comes from the
    model's own cloud diagnostics alone."""
    if not hourly.pressure_levels:
        return None
    try:
        from weatherbrief.analysis.sounding import analyze_sounding
        from weatherbrief.tasks.advise import resolve_sounding

        sounding = analyze_sounding(hourly.pressure_levels, hourly, model_key=model_name)
        return resolve_sounding(sounding, cloud_source) if sounding is not None else None
    except Exception:
        logger.warning(
            "Sounding at the METAR hour failed for %s %s; ceiling from the "
            "model's cloud diagnostics only", model_name, hourly.time, exc_info=True,
        )
        return None


def _interpolate_airport_time(
    departure: datetime,
    duration_hours: float,
    enroute_distance_nm: float | None,
    total_distance_nm: float,
) -> datetime:
    """Compute estimated time at an airport based on its enroute distance."""
    if (
        total_distance_nm <= 0
        or duration_hours <= 0
        or enroute_distance_nm is None
    ):
        return departure
    # Clamped both ways: an airport behind the departure (a negative along-
    # track position, #790) is "at departure", not before it.
    fraction = max(0.0, min(enroute_distance_nm / total_distance_nm, 1.0))
    return departure + timedelta(hours=fraction * duration_hours)


def _airport_position(model, icao: str) -> tuple[float | None, float | None]:
    """(lat, lon) of an airport from the euro_aip model, (None, None) when it
    cannot be placed. Never raises: a position is a nice-to-have (#688)."""
    try:
        airport = model.airports.where(ident=icao).first()
        lat, lon = airport.latitude_deg, airport.longitude_deg
    except Exception:
        return None, None
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        return float(lat), float(lon)
    return None, None


def _route_locator(route: RouteConfig, observations: RouteObservations | None):
    """The route locator (#790) for a classification outside the live tick;
    None when it cannot be built (the rows then read "N NM along")."""
    try:
        from weatherbrief.analysis.route_locator import for_route

        return for_route(route, observations)
    except Exception:
        logger.warning("Route locator failed — NM-along wording", exc_info=True)
        return None


def _airport_town(model, icao: str) -> str | None:
    """nav.db's ``municipality`` for an airport ("Middelburg"), for the route
    locator's wording (#790). Never raises."""
    try:
        town = model.airports.where(ident=icao).first().municipality
    except Exception:
        return None
    return town.strip() if isinstance(town, str) and town.strip() else None


# Default wind advisory thresholds (matching airport_wind evaluator defaults)
_XWIND_GREEN = 15
_XWIND_RED = 25
_GUST_GREEN = 25
_GUST_RED = 35


def _wind_advisory_status(
    crosswind_kt: float | None,
    gust_kt: float | None,
) -> str:
    """Determine wind advisory status: 'green', 'amber', or 'red'."""
    status = "green"
    if crosswind_kt is not None:
        if crosswind_kt >= _XWIND_RED:
            return "red"
        if crosswind_kt >= _XWIND_GREEN:
            status = "amber"
    if gust_kt is not None:
        if gust_kt >= _GUST_RED:
            return "red"
        if gust_kt >= _GUST_GREEN:
            status = "amber"
    return status


def compute_wind_advisory(
    wind_dir: int | float | None,
    wind_speed_kt: int | float | None,
    wind_gust_kt: int | float | None,
    runway_ends: list[RunwayEnd],
) -> tuple[str | None, str | None, float | None, float | None]:
    """Compute wind advisory from wind and runway data.

    Returns:
        (advisory_status, best_runway_id, crosswind_kt, headwind_kt)
        or (None, None, None, None) if data is insufficient.
    """
    if wind_dir is None or wind_speed_kt is None or not runway_ends:
        return None, None, None, None

    from weatherbrief.analysis.airport_conditions import best_runway_of, compute_runway_winds

    all_runways = compute_runway_winds(runway_ends, float(wind_speed_kt), float(wind_dir))
    best = best_runway_of(all_runways)
    if best is None:
        return None, None, None, None

    advisory = _wind_advisory_status(best.crosswind_kt, wind_gust_kt)
    return advisory, best.runway_id, best.crosswind_kt, best.headwind_kt


def _applicable_taf_lines(
    taf,  # WeatherReport
    target_time: datetime,
) -> list[int]:
    """Return 0-based line indices within taf.raw_text that are applicable at target_time.

    Always includes line 0 (base conditions). For each applicable trend,
    finds matching line(s) by validity period string. PROB lines preceding
    a matched TEMPO line are also included. A finished BECMG still applies,
    unless a later FM replaced it (§32, #1175 item 1).
    """
    from euro_aip.briefing.weather.analysis import WeatherAnalyzer

    raw = taf.raw_text
    if not raw:
        return []

    lines = raw.splitlines()
    if not lines:
        return []

    result = {0}  # base conditions always applicable

    applicable = WeatherAnalyzer.applicable_trends(taf, target_time)
    last_fm = max(
        (
            t.validity_start for t in taf.trends
            if (t.trend_type or "").upper() == "FM"
            and t.validity_start is not None
            and t.validity_start <= target_time
        ),
        default=None,
    )
    finished = [
        t for t in taf.trends
        if (t.trend_type or "").upper() == "BECMG"
        and t.validity_start is not None
        and t.validity_end is not None
        and t.validity_end <= target_time
        and (last_fm is None or t.validity_start >= last_fm)
    ]

    for trend in [*applicable, *finished]:
        vs = trend.validity_start
        ve = trend.validity_end
        if vs is None:
            continue
        # Build validity token like "2409/2411"
        if ve is not None:
            token = f"{vs.day:02d}{vs.hour:02d}/{ve.day:02d}{ve.hour:02d}"
        else:
            # FM group: "FM2409" style
            token = f"FM{vs.day:02d}{vs.hour:02d}"

        for i, line in enumerate(lines):
            stripped = line.strip()
            if token in stripped:
                result.add(i)
                # Include preceding PROB line if present
                if i > 0 and lines[i - 1].strip().startswith("PROB"):
                    result.add(i - 1)

    return sorted(result)


def run_route_weather(
    route: RouteConfig,
    target_time: datetime,
    corridor_nm: float,
    airports_db_path: str,
    *,
    source=None,
    pinned_proxies: dict[str, tuple[str | None, str | None]] | None = None,
    eta=None,
    previous: RouteObservations | None = None,
) -> RouteObservations:
    """Fetch METAR/TAF for airports along a route via euro_aip RouteWeatherService.

    Args:
        route: Flight route configuration.
        target_time: Flight departure/target time (for TAF matching).
        corridor_nm: Corridor half-width for airport search.
        airports_db_path: Path to euro_aip SQLite database.
        source: Optional euro_aip weather source (``fetch_weather_result``,
            or ``fetch_weather`` when it cannot tell a failed request). The
            live tick passes a cache-backed one so every flight is served from
            one shared fetch; default is aviationweather.gov.
        pinned_proxies: The previous observation-proxy pick per terminal
            (#767, ``obs_proxy.pins_from``), kept while it still qualifies.
        eta: Optional ``along_nm -> datetime | None``, the flight's own ETA
            at a point (``FlightProgress.eta``, #812), so TAF-at-ETA is read
            at the time the ribbon shows. Without it (or when it gives
            None), ``target_time`` plus the airport's share of the planned
            duration.
        previous: The block before this fetch. An airport whose METAR (or
            TAF) request failed gets its previous METAR (or TAF) from it.

    Returns:
        RouteObservations with per-airport METAR/TAF data. ``metar_failed`` /
        ``taf_failed`` name the airports whose request failed.
    """
    from euro_aip.briefing.weather.route_weather import RouteWeatherService

    from weatherbrief.airports import _load_airport_model, route_navpoints

    model = _load_airport_model(airports_db_path)

    route_icaos = route_navpoints(route.waypoints)
    route_distances = _compute_route_distances(route)
    total_distance = route_distances[-1] if route_distances else 0.0
    duration_hours = route.flight_duration_hours

    service = RouteWeatherService(source=source)
    result = service.fetch_route_weather(
        route_icaos=route_icaos,
        corridor_nm=corridor_nm,
        model=model,
    )

    # None (the source cannot tell) reads as answered, as before.
    metar_failed, taf_failed = list(result.metar_failed or ()), list(result.taf_failed or ())
    if metar_failed or taf_failed:
        logger.warning(
            "METAR/TAF fetch failed on the route: METAR %d, TAF %d of %d airport(s): %s",
            len(metar_failed), len(taf_failed), len(result.airports),
            ", ".join(sorted({*metar_failed, *taf_failed})[:5]),
        )

    fetched_at = datetime.now(timezone.utc)
    airports: list[AirportObservation] = []
    etas: list[datetime] = []  # each airport's ETA, for the TAF wind sample
    metar_categories: list[str] = []
    taf_categories: list[str] = []
    all_phenomena: list[str] = []

    for raw in result.airports:
        before = previous.airport(raw.icao) if previous is not None else None
        if before is not None:
            _add_previous_reports(
                raw, before, metar=raw.icao in metar_failed, taf=raw.icao in taf_failed,
            )
        # euro_aip ≥ 0.23 projects the airport onto the route (#790); its
        # legacy enroute distance pushes off-track airports forward and puts
        # one behind the departure ahead of it.
        along_track = getattr(raw, "along_track_nm", None)
        along = along_track if along_track is not None else raw.enroute_distance_nm
        nearest_wp = _find_nearest_waypoint(along, route, route_distances)

        # Compute per-airport ETA based on its position along the route
        airport_time = (eta(along) if eta is not None and along is not None else None) or (
            _interpolate_airport_time(target_time, duration_hours, along, total_distance)
        )
        if duration_hours > 0 and along is not None:
            offset_hours = (airport_time - target_time).total_seconds() / 3600
            eta_hour_offset = round(offset_hours)
        else:
            eta_hour_offset = None

        lat, lon = _airport_position(model, raw.icao)
        obs = AirportObservation(
            icao=raw.icao,
            name=raw.name,
            distance_from_route_nm=raw.distance_from_route_nm,
            enroute_distance_nm=raw.enroute_distance_nm,
            along_track_nm=along_track,
            cross_track_nm=getattr(raw, "cross_track_nm", None),
            route_end=getattr(raw, "route_end", None),
            municipality=_airport_town(model, raw.icao),
            nearest_waypoint_icao=nearest_wp,
            eta_hour_offset=eta_hour_offset,
            lat=lat,
            lon=lon,
        )

        metar = raw.latest_metar
        if metar is not None:
            obs.has_metar = True
            obs.metar_raw = metar.raw_text
            obs.metar_time = metar.observation_time
            if metar.flight_category is not None:
                obs.metar_flight_category = metar.flight_category.value
                metar_categories.append(metar.flight_category.value)
            obs.metar_ceiling_ft = metar.ceiling_ft
            obs.metar_visibility_m = metar.visibility_meters
            obs.metar_wind_dir = metar.wind_direction
            obs.metar_wind_speed_kt = metar.wind_speed
            obs.metar_wind_gust_kt = metar.wind_gust
            obs.metar_wind_variable_from = metar.wind_variable_from
            obs.metar_wind_variable_to = metar.wind_variable_to
            obs.metar_weather = list(metar.weather_conditions)
            obs.metar_temperature_c = metar.temperature
            obs.metar_dewpoint_c = metar.dewpoint
            obs.metar_qnh = metar.altimeter
            all_phenomena.extend(metar.weather_conditions)
            _apply_metar_history(obs, raw)
            if before is not None and raw.icao in metar_failed and obs.metar_time == before.metar_time:
                # Only the latest report was carried over, not the one before.
                obs.metar_previous_flight_category = before.metar_previous_flight_category
                obs.metar_previous_time = before.metar_previous_time

        taf = raw.latest_taf
        if taf is not None:
            obs.has_taf = True
            obs.taf_issue_time = taf.observation_time
            _apply_taf_at_eta(obs, taf, airport_time)
            _apply_taf_hours(obs, taf, fetched_at, airport_time)
            _apply_taf_trend(obs, taf, fetched_at, airport_time)
            if obs.taf_flight_category_at_eta is not None:
                taf_categories.append(obs.taf_flight_category_at_eta)

        airports.append(obs)
        etas.append(airport_time)

    # De-duplicate phenomena
    unique_phenomena = sorted(set(all_phenomena))

    # Compute runway-relative wind advisories for METAR and TAF
    try:
        from weatherbrief.airports import get_runways as _get_runways

        obs_icaos = list({a.icao for a in airports})
        runway_info = _get_runways(obs_icaos, airports_db_path)

        for obs, eta in zip(airports, etas):
            apply_runway_winds(obs, runway_info.get(obs.icao, []), eta)
    except Exception:
        logger.warning("Failed to compute observation wind advisories", exc_info=True)

    route_obs = RouteObservations(
        corridor_nm=corridor_nm,
        fetch_time=fetched_at,
        airports_found=len(airports),
        airports_with_metar=sum(1 for a in airports if a.has_metar),
        # Count TAFs that say something about the flight, not expired ones.
        airports_with_taf=sum(1 for a in airports if a.has_taf and a.taf_valid_at_eta),
        airports=airports,
        worst_metar_category=_worst_category(metar_categories),
        worst_taf_category=_worst_category(taf_categories),
        phenomena_along_route=unique_phenomena,
        metar_failed=metar_failed,
        taf_failed=taf_failed,
    )
    if previous is not None and not route_obs.metars_refreshed:
        # Every METAR is a previous one: so is the time shown for the table.
        route_obs.fetch_time = previous.fetch_time
    _apply_terminal_proxies(
        route_obs, route, airports_db_path, dict(zip((a.icao for a in airports), etas)),
        pinned_proxies,
    )
    return route_obs


def _apply_terminal_proxies(
    route_obs: RouteObservations,
    route: RouteConfig,
    airports_db_path: str,
    eta_by_icao: dict[str, datetime],
    pinned: dict[str, tuple[str | None, str | None]] | None,
) -> None:
    """Pick a proxy station for a departure/destination with no METAR/TAF of
    its own (#767), then lay the station's winds over the field's runways for
    the dials. Never raises: a failure leaves the field unproxied, as before."""
    if not route.waypoints:
        return
    try:
        from weatherbrief.airports import get_airport_elevations
        from weatherbrief.analysis.obs_proxy import apply_obs_proxies, load_overrides

        terminals = [route.waypoints[0].icao, route.waypoints[-1].icao]
        bare = [
            i for i in terminals
            if (f := route_obs.airport(i)) is not None and not (f.has_metar and f.has_taf)
        ]
        if not bare:
            return
        elevations = get_airport_elevations([a.icao for a in route_obs.airports], airports_db_path)
        proxied = apply_obs_proxies(
            route_obs, bare, elevations=elevations, now=datetime.now(timezone.utc),
            overrides=load_overrides(), pinned=pinned,
        )
    except Exception:
        logger.warning("Observation proxy resolution failed", exc_info=True)
        return
    from weatherbrief.analysis.runway_wind import picture_for_observation

    for icao in proxied:
        term = route_obs.terminal(icao)
        field = term.field if term is not None else None
        if field is None or field.runway_wind is None:
            continue
        try:
            field.runway_wind = picture_for_observation(
                term.effective(), field.runway_wind.runways, eta_by_icao.get(field.icao),
            )
        except Exception:
            logger.warning("Failed to build the proxied wind picture for %s", icao, exc_info=True)


def apply_runway_winds(obs: AirportObservation, runways, eta: datetime | None) -> None:
    """The runway + wind picture (#758) and the METAR / TAF-at-ETA wind
    advisories on ``obs``'s runways. Nothing without a runway end that has a
    heading. Shared by the route briefing and the map's Now card."""
    from weatherbrief.analysis.runway_wind import runway_ends_of

    rwy_ends = runway_ends_of(runways)
    if not rwy_ends:
        return
    _attach_runway_wind(obs, runways, eta)

    adv, rwy_id, xw, hw = compute_wind_advisory(
        obs.metar_wind_dir, obs.metar_wind_speed_kt, obs.metar_wind_gust_kt, rwy_ends,
    )
    if adv is not None:
        obs.metar_wind_advisory = adv
        obs.metar_best_runway_id = rwy_id
        obs.metar_crosswind_kt = xw
        obs.metar_headwind_kt = hw

    adv, rwy_id, xw, hw = compute_wind_advisory(
        obs.taf_wind_dir, obs.taf_wind_speed_kt, obs.taf_wind_gust_kt, rwy_ends,
    )
    if adv is not None:
        obs.taf_wind_advisory = adv
        obs.taf_best_runway_id = rwy_id
        obs.taf_crosswind_kt = xw
        obs.taf_headwind_kt = hw


def _attach_runway_wind(obs: AirportObservation, runways, eta: datetime | None) -> None:
    """Attach the runway + wind picture (#758). A failure costs the picture,
    never the airport's advisories or the rest of the corridor."""
    from weatherbrief.analysis.runway_wind import picture_for_observation

    try:
        obs.runway_wind = picture_for_observation(obs, runways, eta)
    except Exception:
        logger.warning("Failed to build the runway wind picture for %s", obs.icao, exc_info=True)


def _add_previous_reports(raw, before: AirportObservation, *, metar: bool, taf: bool) -> None:
    """Give an airport whose request failed the METAR and/or TAF it had before.

    Parsed again from the stored text and added to ``raw.reports``, so what is
    derived from them (TAF at the current ETA, runway winds, proxies) is worked
    out like for any other airport. The latest report still wins, so one that
    did arrive (an airport fetched under two codes) is not replaced. A stored
    text that cannot be read costs this airport its report, never the route.
    """
    from euro_aip.briefing.weather.collection import WeatherCollection
    from euro_aip.briefing.weather.parser import WeatherParser

    kept = []
    # The day of month in the text is resolved against the report's own time.
    for wanted, text, seen_at, parse in (
        (metar, before.metar_raw, before.metar_time, WeatherParser.parse_metar),
        (taf, before.taf_raw, before.taf_issue_time, WeatherParser.parse_taf),
    ):
        if not wanted or not text:
            continue
        try:
            report = parse(text, reference=seen_at)
        except Exception:
            logger.warning("Previous report of %s could not be read: %s", before.icao, text[:80], exc_info=True)
            continue
        if report is not None:
            kept.append(report)
    if kept:
        raw.reports = WeatherCollection([*raw.reports.all(), *kept])


def _apply_metar_history(obs: AirportObservation, raw) -> None:
    """Record the latest report's type and the report before it.

    ``raw.reports`` holds the whole fetch window (3 h of METAR/SPECI), so the
    previous report comes for free. The live layer's hysteresis reads these
    (#637); nothing else does. Defensive throughout: one odd report must not
    cost the airport its observation.
    """
    try:
        reports = raw.reports.metars().chronological().all()
    except Exception:
        return
    if not reports:
        return
    latest = reports[-1]
    raw_type = getattr(latest, "report_type", None)
    report_type = getattr(raw_type, "value", raw_type)
    if isinstance(report_type, str) and report_type:
        obs.metar_report_type = report_type.upper()
    # The report before the latest *in time*: a duplicate of the latest (the
    # same bulletin under an alias code) is not a second opinion.
    latest_time = getattr(latest, "observation_time", None)
    earlier = [
        r for r in reports[:-1]
        if latest_time is None
        or (r.observation_time is not None and r.observation_time < latest_time)
    ]
    if earlier:
        prev = earlier[-1]
        cat = getattr(prev, "flight_category", None)
        if cat is not None:
            obs.metar_previous_flight_category = getattr(cat, "value", cat)
        obs.metar_previous_time = getattr(prev, "observation_time", None)


def _apply_taf_at_eta(obs: AirportObservation, taf, eta: datetime) -> None:
    """Fill ``obs``'s TAF fields from ``taf`` read at the airport's ETA.

    Reads the TAF the way a pilot does (``analysis.taf_reading.read_taf_at``,
    shared with the historical map): prevailing conditions with BECMG/FM
    applied, the worst TEMPO/PROB group at ETA, and significant weather. A
    TAF whose validity does not contain the ETA keeps its raw text and
    validity window, and leaves every at-ETA field empty (#610).
    """
    from weatherbrief.analysis.taf_reading import read_taf_at

    obs.taf_raw = taf.raw_text
    obs.taf_valid_from = taf.validity_start
    obs.taf_valid_to = taf.validity_end
    reading = read_taf_at(taf, eta)
    obs.taf_valid_at_eta = reading is not None
    if reading is None:
        return

    obs.taf_prevailing_category_at_eta = reading.prevailing_category
    obs.taf_temporary_category_at_eta = reading.temporary_category
    obs.taf_temporary_type = reading.temporary_type
    obs.taf_trend_type = reading.trend_type
    obs.taf_flight_category_at_eta = reading.flight_category
    obs.taf_significant_weather = reading.significant_weather
    obs.taf_wind_dir = reading.wind_dir
    obs.taf_wind_speed_kt = reading.wind_speed_kt
    obs.taf_wind_gust_kt = reading.wind_gust_kt
    obs.taf_wind_variable_from = reading.wind_variable_from
    obs.taf_wind_variable_to = reading.wind_variable_to

    obs.taf_applicable_lines = _applicable_taf_lines(taf, eta)


def _apply_taf_hours(obs: AirportObservation, taf, now: datetime, eta: datetime) -> None:
    """The TAF hour by hour for the airport card (#880). A failure costs the
    strip, never the airport."""
    from weatherbrief.analysis.taf_reading import read_taf_hours

    try:
        obs.taf_hours = read_taf_hours(taf, now, eta)
    except Exception:
        logger.warning("Failed to read the TAF by hour for %s", obs.icao, exc_info=True)


def _apply_taf_trend(obs: AirportObservation, taf, now: datetime, eta: datetime) -> None:
    """The TAF's BECMG/FM changes up to ETA + 1 h and their direction
    (#1105). A failure costs the trend, never the airport."""
    from weatherbrief.analysis.taf_reading import read_taf_trend

    try:
        obs.taf_trend = read_taf_trend(taf, now, eta)
    except Exception:
        logger.warning("Failed to read the TAF trend for %s", obs.icao, exc_info=True)


def _classify_discrepancy(
    obs_cat: str | None,
    model_cat: str | None,
) -> str:
    """Classify the discrepancy between observed and model flight categories.

    Returns one of: CONFIRMING, SIGNIFICANT, CONFLICTING.
    """
    if obs_cat is None or model_cat is None:
        return "CONFIRMING"  # can't compare
    obs_idx = _CATEGORY_ORDER.get(obs_cat.upper(), -1)
    model_idx = _CATEGORY_ORDER.get(model_cat.upper(), -1)
    if obs_idx < 0 or model_idx < 0:
        return "CONFIRMING"
    diff = abs(obs_idx - model_idx)
    if diff == 0:
        return "CONFIRMING"
    if diff == 1:
        return "SIGNIFICANT"
    return "CONFLICTING"


def run_observation_comparison(
    observations: RouteObservations,
    snapshot_forecasts: list[WaypointForecast],
    target_time: datetime,
    route: RouteConfig,
    runway_data: dict[str, list[RunwayEnd]] | None = None,
    route_analyses: list | None = None,
    airport_elevations: dict[str, float | None] | None = None,
    cloud_source: str | None = None,
) -> RouteObservations:
    """Compare METAR observations against model predictions at nearest waypoints.

    Mutates `observations` in-place (adds comparisons and updates flags).

    Args:
        observations: RouteObservations from run_route_weather().
        snapshot_forecasts: All WaypointForecast from the fetch stage.
        target_time: Flight target time.
        route: Flight route configuration.
        runway_data: Optional runway data for wind advisory comparison.
        route_analyses: Optional RoutePointAnalysis list (provides sounding ceiling).
        cloud_source: Profile cloud-grading source ("dd"/"nwp", None = declared
            default). The model flight category shown here must be derived the
            same way the advisories derive theirs, or the same briefing can show
            a VFR headline beside a "model says IFR, conflicting" comparison for
            the same airport and hour. Resolution runs all three engine axes —
            reusing ``_resolve_analyses`` keeps this in step with the advisories
            rather than duplicating the rule — but only the cloud axis reaches
            the output here: the sounding is used solely for
            ``reconcile_ceiling``.

    Returns:
        The same RouteObservations, enriched with comparisons.
    """
    from weatherbrief.analysis.airport_conditions import (
        reconcile_ceiling,
        classify_flight_category,
    )

    # Grade the ceiling on the same cloud source the advisories use. Callers
    # hand us the *unresolved* analyses (the live pipeline passes
    # ``analysis_result.route_analyses``; the realtime refresh reloads
    # ``route_analyses.json``), and ``_resolve_analyses`` copies rather than
    # mutating, so without this the comparison keeps grading on DD.
    if route_analyses:
        try:
            from weatherbrief.tasks.advise import _resolve_analyses

            route_analyses = _resolve_analyses(
                route_analyses, None, cloud_source, None,
            )
        except Exception:
            logger.warning(
                "Cloud-source resolution failed; comparison falls back to the "
                "stored ceiling", exc_info=True,
            )

    # Build lookup: waypoint_icao -> RoutePointAnalysis (for sounding ceiling)
    rpa_by_icao: dict = {}
    if route_analyses:
        for rpa in route_analyses:
            icao = rpa.waypoint_icao if hasattr(rpa, "waypoint_icao") else rpa.get("waypoint_icao")
            if icao:
                rpa_by_icao[icao] = rpa

    route_distances = _compute_route_distances(route)
    total_distance = route_distances[-1] if route_distances else 0.0
    duration_hours = route.flight_duration_hours

    comparisons: list[ObservationComparison] = []
    has_conflicts = False

    # Soundings analysed at a METAR's hour, keyed (waypoint, model, hour):
    # airports near the same waypoint share one, and most METARs fall in the
    # same hour (#1105).
    obs_hour_soundings: dict = {}

    for obs in observations.airports:
        if not obs.has_metar or obs.metar_flight_category is None:
            continue

        # Compute per-airport interpolated time
        airport_time = _interpolate_airport_time(
            target_time, duration_hours,
            obs.along_nm, total_distance,
        )

        # Find model forecast for the nearest waypoint
        wp_icao = obs.nearest_waypoint_icao
        wp_forecasts = [
            f for f in snapshot_forecasts if f.waypoint.icao == wp_icao
        ]
        if not wp_forecasts:
            continue

        # Use first model's forecast as reference (typically best_match or primary)
        wf = wp_forecasts[0]
        model_name = wf.model.value if hasattr(wf.model, "value") else str(wf.model)
        hourly_eta = wf.at_time(airport_time)
        if hourly_eta is None:
            continue
        field_elevation_ft = (airport_elevations or {}).get(obs.icao)

        # The pipeline's sounding is the waypoint's at the ETA (resolved to
        # the profile's cloud source above).
        rpa = rpa_by_icao.get(wp_icao)
        eta_sounding = None
        if rpa is not None and hasattr(rpa, "sounding"):
            eta_sounding = rpa.sounding.get(model_name)
        # AGL so the comparison against the AGL METAR category is on the
        # same datum (#441 finding #3). Elevation keyed on the observed
        # airport (obs.icao), which is what the METAR reports above.
        eta_fc = classify_flight_category(
            reconcile_ceiling(
                eta_sounding, hourly_eta,
                field_elevation_ft=field_elevation_ft, model=model_name,
            ) if rpa is not None else None,
            visibility_m=hourly_eta.visibility_m,
        )

        # Compare the METAR with the model at the METAR's own time (#1105):
        # a 05:50Z overcast weighed against the model's 08Z clearing reads
        # as "worse than the models at departure" when the models were right.
        # Without a METAR time (old packs), the ETA as before.
        hourly = hourly_eta
        model_fc = eta_fc
        no_model_at_obs = False
        ceiling_from_diagnostics = False
        if obs.metar_time is not None:
            hourly_obs = wf.at_time(obs.metar_time)
            no_model_at_obs = hourly_obs is None or (
                abs(as_utc(hourly_obs.time) - as_utc(obs.metar_time)) > METAR_MODEL_HOUR_MAX_GAP
            )
            if not no_model_at_obs and hourly_obs is not hourly_eta:
                hourly = hourly_obs
                key = (wp_icao, model_name, hourly_obs.time)
                if key not in obs_hour_soundings:
                    obs_hour_soundings[key] = _sounding_at_hour(
                        hourly_obs, model_name, cloud_source,
                    )
                ceiling_from_diagnostics = (
                    obs_hour_soundings[key] is None and eta_sounding is not None
                )
                model_fc = classify_flight_category(
                    reconcile_ceiling(
                        obs_hour_soundings[key], hourly_obs,
                        field_elevation_ft=field_elevation_ft, model=model_name,
                    ),
                    visibility_m=hourly_obs.visibility_m,
                )

        obs_cat = obs.metar_flight_category.upper()
        m_cat = model_fc.value.upper()
        eta_cat = eta_fc.value.upper()

        match = _classify_discrepancy(obs_cat, m_cat)

        # A METAR reports 9999 for "10 km or more", so against a model
        # with more the difference means nothing (#1105: "vis delta
        # -17353m" against a 27 km model). Kept when the model has less.
        vis_delta = None
        if obs.metar_visibility_m is not None and hourly.visibility_m is not None:
            capped = obs.metar_visibility_m >= METAR_VISIBILITY_CAP_M
            if not (capped and hourly.visibility_m >= obs.metar_visibility_m):
                vis_delta = float(obs.metar_visibility_m) - hourly.visibility_m

        wind_delta = None
        if obs.metar_wind_speed_kt is not None and hourly.wind_speed_10m_kt is not None:
            wind_delta = float(obs.metar_wind_speed_kt) - hourly.wind_speed_10m_kt

        # Model wind advisory
        model_wind_dir = hourly.wind_direction_10m_deg
        model_wind_speed = hourly.wind_speed_10m_kt
        model_wind_gust = getattr(hourly, "wind_gusts_10m_kt", None)
        model_adv = None
        model_rwy_id = None
        model_xw = None
        rwy_ends = (runway_data or {}).get(obs.icao, [])
        if rwy_ends:
            model_adv, model_rwy_id, model_xw, _ = compute_wind_advisory(
                model_wind_dir, model_wind_speed, model_wind_gust, rwy_ends,
            )

        # Wind advisory match (METAR vs model)
        wind_adv_match = None
        metar_adv = obs.metar_wind_advisory
        if metar_adv is not None and model_adv is not None:
            if metar_adv == model_adv:
                wind_adv_match = "CONFIRMING"
            else:
                _ADV_ORDER = {"green": 0, "amber": 1, "red": 2}
                diff = abs(_ADV_ORDER.get(metar_adv, 0) - _ADV_ORDER.get(model_adv, 0))
                wind_adv_match = "SIGNIFICANT" if diff == 1 else "CONFLICTING"

        compared_at = as_utc(hourly.time) if hourly is not hourly_eta else None
        detail_parts = []
        if obs_cat and m_cat and obs_cat != m_cat:
            at = ""
            if compared_at is not None:
                at = f" at {compared_at:%H}Z"
            elif no_model_at_obs:
                # No model hour near the METAR: say it is the ETA's.
                at = f" at ETA {as_utc(airport_time):%H%M}Z"
            detail_parts.append(f"METAR {obs_cat} vs model {m_cat}{at}")
            if ceiling_from_diagnostics:
                detail_parts.append("model ceiling from its cloud diagnostics only")
        if compared_at is not None and detail_parts:
            detail_parts.append(f"model {eta_cat} at ETA {as_utc(airport_time):%H%M}Z")
        if vis_delta is not None and abs(vis_delta) > 2000:
            detail_parts.append(f"vis delta {vis_delta:+.0f}m")
        if wind_delta is not None and abs(wind_delta) > 5:
            detail_parts.append(f"wind delta {wind_delta:+.0f}kt")

        comp = ObservationComparison(
            icao=obs.icao,
            obs_category=obs_cat,
            model_category=m_cat,
            category_match=match,
            visibility_delta_m=vis_delta,
            wind_speed_delta_kt=wind_delta,
            model_wind_dir=model_wind_dir,
            model_wind_speed_kt=model_wind_speed,
            model_wind_gust_kt=model_wind_gust,
            model_wind_advisory=model_adv,
            model_best_runway_id=model_rwy_id,
            model_crosswind_kt=model_xw,
            wind_advisory_match=wind_adv_match,
            detail="; ".join(detail_parts),
            obs_time=as_utc(obs.metar_time) if obs.metar_time is not None else None,
            model_time=as_utc(hourly.time),
            eta=as_utc(airport_time),
            hours_before_eta=(
                round((as_utc(airport_time) - as_utc(obs.metar_time)).total_seconds() / 3600, 1)
                if obs.metar_time is not None else None
            ),
            model_category_at_eta=eta_cat if compared_at is not None else None,
        )
        comparisons.append(comp)

        if match == "CONFLICTING":
            has_conflicts = True

    observations.comparisons = comparisons
    observations.has_conflicts = has_conflicts
    return observations


# --- Route SIGMETs (D-0 real-time area hazards) ---

# SIGMETs are filtered to a band from the surface up to cruise plus this
# buffer (ft), so hazards a GA flight could climb/descend through are kept
# while high-FL-only hazards irrelevant to the route are dropped.
_SIGMET_ALT_BUFFER_FT = 5000


def _sigmet_altitude_band(route: RouteConfig) -> tuple[int, int]:
    """Altitude band (low_ft, high_ft) for SIGMET relevance.

    Surface to the highest planned level (cruise, or a step of #1106) plus a
    climb/descent buffer.
    """
    top = max([int(route.cruise_altitude_ft)] + [c.level_ft for c in getattr(route, "level_changes", None) or []])
    return (0, top + _SIGMET_ALT_BUFFER_FT)


# How long past arrival the SIGMET window stays open. Covers the live layer's
# post-arrival hour (WB_LIVE_WINDOW_AFTER_H, default 1 h) with headroom: a
# window that closes while the tick still runs returns zero SIGMETs, which the
# classifier reads as every briefing SIGMET "no longer active".
_SIGMET_POST_ARRIVAL = timedelta(hours=3)

#: How far ahead to look for SIGMETs already issued but not yet valid (#683).
#: AWC's isigmet lists only SIGMETs valid at the query time, so without it a
#: SIGMET starting just after departure is seen only once it is in force. ICAO
#: allows issue up to 4 h ahead (12 h for volcanic ash / tropical cyclone).
#: Costs one small global request per 30 min step (8 here), in every path.
SIGMET_LOOKAHEAD = timedelta(hours=4)


def _departure_day_window(
    target_time: datetime,
    now: datetime | None = None,
    duration_h: float = 0.0,
) -> tuple[datetime, datetime]:
    """SIGMET validity window: from *now* through the end of the departure day
    (UTC), or arrival + :data:`_SIGMET_POST_ARRIVAL` if that is later.

    Wider than the flight window so SIGMETs issued or expiring around the
    flight are still surfaced. The arrival bound matters for a flight that
    crosses 00:00Z (a late-evening departure): the departure day alone would
    drop SIGMETs for the airborne part after midnight. Both bounds are aware UTC.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    dep = target_time.astimezone(timezone.utc) if target_time.tzinfo else target_time.replace(tzinfo=timezone.utc)
    end_of_day = datetime(
        dep.year, dep.month, dep.day, 23, 59, 59, tzinfo=timezone.utc,
    )
    end = max(end_of_day, dep + timedelta(hours=duration_h or 0) + _SIGMET_POST_ARRIVAL)
    # Guard against an inverted window (e.g. a late-evening fetch for a flight
    # that already landed earlier today): clamp the start to the window end.
    if now > end:
        logger.debug(
            "SIGMET window collapsed: now %s is past window end %s; "
            "expect zero SIGMETs", now.isoformat(), end.isoformat(),
        )
    start = min(now, end)
    return (start, end)


def run_route_sigmets(
    route: RouteConfig,
    target_time: datetime,
    corridor_nm: float,
    airports_db_path: str,
    *,
    now: datetime | None = None,
    source=None,
) -> RouteSigmets:
    """Fetch SIGMETs affecting a route via euro_aip RouteSigmetService.

    Mirrors :func:`run_route_weather` but for area hazards: resolves the route
    geometry, queries live international SIGMETs (valid now, plus those issued
    to start within :data:`SIGMET_LOOKAHEAD`), and keeps those whose polygon
    intersects the route corridor within the altitude band and departure-day
    time window.

    Args:
        route: Flight route configuration.
        target_time: Flight departure/target time (drives the time window).
        corridor_nm: Corridor half-width for the intersection test.
        airports_db_path: Path to euro_aip SQLite database.
        now: Override for "now" (testing).
        source: Optional euro_aip SIGMET source (``fetch_isigmet``); the live
            tick shares one fetch across flights.

    Returns:
        RouteSigmets listing route-relevant SIGMETs, sorted by enroute
        distance. ``fetch_ok`` False when the source's base query failed (the
        list is then empty, not "none"); ``queried_at`` says how far the
        lookahead got (#686).
    """
    from euro_aip.briefing.weather.route_sigmet import RouteSigmetService

    from weatherbrief.airports import _load_airport_model, route_navpoints

    model = _load_airport_model(airports_db_path)

    route_icaos = route_navpoints(route.waypoints)
    low_ft, high_ft = _sigmet_altitude_band(route)
    win_from, win_to = _departure_day_window(
        target_time, now=now, duration_h=route.flight_duration_hours,
    )

    service = RouteSigmetService(source=source)
    result = service.fetch_route_sigmets(
        route_icaos=route_icaos,
        corridor_nm=corridor_nm,
        model=model,
        altitude_band_ft=(low_ft, high_ft),
        from_datetime=win_from,
        to_datetime=win_to,
        lookahead=SIGMET_LOOKAHEAD,
    )

    sigmets: list[SigmetAlongRoute] = []
    for rs in result.sigmets:
        s = rs.sigmet
        sigmets.append(SigmetAlongRoute(
            fir_id=s.fir_id,
            fir_name=s.fir_name,
            hazard=s.hazard,
            qualifier=s.qualifier,
            base_ft=s.base_ft,
            top_ft=s.top_ft,
            valid_from=s.valid_from,
            valid_to=s.valid_to,
            direction=s.direction,
            speed_kt=s.speed_kt,
            raw_text=s.raw_text,
            matched_firs=list(rs.matched_firs),
            min_distance_nm=rs.min_distance_nm,
            enroute_distance_from_nm=rs.enroute_distance_from_nm,
            enroute_distance_to_nm=rs.enroute_distance_to_nm,
            coords=[tuple(c) for c in s.coords],
            coords_source=s.coords_source,
        ))

    # Order by corridor progression so web + PDF rows scan front-to-back.
    sigmets.sort(key=lambda s: s.enroute_distance_from_nm if s.enroute_distance_from_nm is not None else float("inf"))

    # count / hazards / has_severe are computed from `sigmets` on the model.
    return RouteSigmets(
        corridor_nm=corridor_nm,
        fetch_time=datetime.now(timezone.utc),
        altitude_low_ft=low_ft,
        altitude_high_ft=high_ft,
        time_window_from=win_from,
        time_window_to=win_to,
        route_firs=list(result.route_firs),
        sigmets=sigmets,
        fetch_ok=result.fetch_ok,
        queried_at=list(result.queried_at) if result.queried_at is not None else None,
    )


def _previous_observations(pack_dir: Path, stored_obs: dict | None) -> RouteObservations | None:
    """The METAR/TAF block before this refresh: the live layer's newest, else
    the briefing's, else None. Never raises."""
    try:
        from weatherbrief.tasks.live_layer import live_for_pack

        layer = live_for_pack(pack_dir)
        if layer is not None and layer.route_observations is not None:
            return layer.route_observations
    except Exception:
        logger.debug("No live layer to read the previous observations from", exc_info=True)
    try:
        return RouteObservations.model_validate(stored_obs) if stored_obs else None
    except Exception:
        return None


def _previous_proxies(previous: RouteObservations | None) -> dict:
    """The observation-proxy pick to keep (#767). Never raises."""
    from weatherbrief.analysis.obs_proxy import pins_from

    try:
        return pins_from(previous) if previous is not None else {}
    except Exception:
        return {}


def run_realtime_refresh(
    pack_dir: Path,
    db_path: str,
    *,
    default_corridor_nm: float = 30.0,
    default_sigmet_corridor_nm: float = 50.0,
    cloud_source: str | None = None,
    persist: bool = True,
    flight_id: str | None = None,
    pack_timestamp: str | None = None,
    report_source=None,
    sigmet_source=None,
    trace=None,
) -> RealtimeRefreshResult:
    """Re-fetch METAR/TAF + route SIGMETs, recompute the obs-vs-model
    comparison from a pack's *stored* forecasts, re-sample observed conditions,
    and fold the result into the flight's live layer (#637).

    This is the cheap real-time path: no model fetch, no GRIB, no LLM. Shared
    by the observations refresh button, the tiered refresh gate's ``realtime``
    mode, and the server live-window tick.

    The pack itself is **not** modified: ``briefing.json`` keeps the
    observations the assessment saw, which is the significance baseline. With
    ``persist`` (the caller asserts the pack is the flight's latest) the result
    is committed to the per-flight live store; otherwise changes are computed
    against the baseline and returned but nothing is written.

    An airport whose METAR (or TAF) request failed keeps its previous METAR (or
    TAF), at its own time; every other airport gets the new one.

    ``report_source`` / ``sigmet_source`` let the live tick serve every flight
    from one shared fetch instead of one network call per flight. ``trace``
    (a ``live_layer.CommitTrace``) is filled by the commit, for the tick's
    latency row (#751).

    Raises :class:`FileNotFoundError` if the pack has no briefing data on disk.
    """
    from weatherbrief.tasks.artifacts import (
        load_briefing,
        load_forecasts,
        load_route_analyses,
        parse_target_time,
    )

    started_at = datetime.now(timezone.utc)
    pack_dir = Path(pack_dir)
    briefing_data = load_briefing(pack_dir)
    if not briefing_data:
        raise FileNotFoundError(f"No briefing data found in {pack_dir}")

    route = RouteConfig.model_validate(briefing_data["route"])
    target_dt = parse_target_time(briefing_data)

    from weatherbrief.tasks.live_layer import flight_dir_for_pack, flight_progress, load_progress_events

    # The flight's manual take-off / landed entries (#760): TAF-at-ETA is read
    # at the ETAs they give. With none, the effective departure is the plan.
    events = load_progress_events(flight_dir_for_pack(pack_dir))
    progress_now = flight_progress(route, target_dt, started_at, events)
    eta_departure = (progress_now.departed_at if progress_now is not None else None) or target_dt

    corridor_nm = default_corridor_nm
    stored_obs = briefing_data.get("route_observations")
    if stored_obs:
        corridor_nm = stored_obs.get("corridor_nm", default_corridor_nm)

    sigmet_corridor_nm = default_sigmet_corridor_nm
    stored_sigmets = briefing_data.get("route_sigmets")
    if stored_sigmets:
        sigmet_corridor_nm = stored_sigmets.get("corridor_nm", default_sigmet_corridor_nm)

    # Fetch fresh METAR/TAF along the route corridor, keeping each terminal's
    # observation proxy where it still qualifies (#767): the live layer's last
    # pick, else the briefing's. ``target_time`` here only places the
    # airports' ETAs (TAF at ETA, the TAF wind sample): the effective
    # departure, so a late take-off moves them (#760).
    previous_obs = _previous_observations(pack_dir, stored_obs)
    new_obs = run_route_weather(
        route=route,
        target_time=eta_departure,
        corridor_nm=corridor_nm,
        airports_db_path=db_path,
        source=report_source,
        pinned_proxies=_previous_proxies(previous_obs),
        previous=previous_obs,
        # The ribbon's own ETAs (#812): a fix's delay or speed moves them,
        # not only the departure.
        eta=progress_now.eta if progress_now is not None and progress_now.timed else None,
    )

    # Compare observations against the pack's *stored* forecasts.
    forecasts_data = load_forecasts(pack_dir)
    forecasts = [
        WaypointForecast.model_validate(f)
        for f in (forecasts_data or {}).get("forecasts", [])
    ]

    route_analyses = None
    if (pack_dir / "route_analyses.json").exists():
        route_analyses = load_route_analyses(pack_dir).analyses

    obs_runway_data = None
    obs_elevations = None
    try:
        from weatherbrief.airports import get_airport_elevations, get_runway_ends

        obs_icaos = list({a.icao for a in new_obs.airports})
        obs_runway_data = get_runway_ends(obs_icaos, db_path)
        obs_elevations = get_airport_elevations(obs_icaos, db_path)
    except Exception:
        logger.warning("Failed to load runway data for observation comparison", exc_info=True)

    new_obs = run_observation_comparison(
        observations=new_obs,
        snapshot_forecasts=forecasts,
        target_time=target_dt,
        route=route,
        runway_data=obs_runway_data,
        route_analyses=route_analyses,
        airport_elevations=obs_elevations,
        cloud_source=cloud_source,
    )

    # Fetch fresh route SIGMETs (area hazards). Non-fatal: a SIGMET source
    # failure must not block the cheap METAR/TAF refresh.
    new_sigmets = None
    try:
        new_sigmets = run_route_sigmets(
            route=route,
            target_time=target_dt,
            corridor_nm=sigmet_corridor_nm,
            airports_db_path=db_path,
            source=sigmet_source,
        )
        if not new_sigmets.fetch_ok:
            # An empty list from a failed fetch is not "no SIGMETs": keep the
            # stored ones, as for a raised failure (#686).
            logger.warning("Route SIGMET refresh failed (source down): keeping stored SIGMETs")
            new_sigmets = None
    except SigmetSourceUnavailable:
        logger.debug("Route SIGMET refresh skipped: source already reported down")
    except Exception:
        logger.warning("Route SIGMET refresh failed", exc_info=True)

    # Re-sample observed conditions from the frames on disk.  This is why the
    # ↻ button updates the radar/lightning/tops panel: the collector has been
    # writing frames all along, and re-reading the newest one costs no network
    # I/O — the same reason the stage is safe inside a request path.
    new_observed = None
    try:
        from weatherbrief.observed.collect import observed_enabled

        if observed_enabled():
            from weatherbrief.observed.payload import build_observed_conditions

            from weatherbrief.observed.volumes import volumes_enabled

            new_observed = build_observed_conditions(route, radar_profile=volumes_enabled())
    except Exception:
        logger.warning("Observed conditions refresh failed", exc_info=True)

    from weatherbrief.tasks.live_layer import commit_live_update, live_for_pack

    layer = None
    if persist:
        from weatherbrief.observed.storms import load_cell_frames

        # The cells the node pushed (#688): local files, no network, so as
        # cheap per flight as the observed re-sample above.
        layer = commit_live_update(
            pack_dir,
            briefing_data=briefing_data,
            observations=new_obs,
            sigmets=new_sigmets,
            observed=new_observed,
            started_at=started_at,
            flight_id=flight_id,
            pack_timestamp=pack_timestamp,
            cells=load_cell_frames(datetime.now(timezone.utc)),
            trace=trace,
        )
        if layer is None:
            # Refused as stale (a newer pack or a newer write): report what is
            # stored rather than a result that was not kept.
            layer = live_for_pack(pack_dir)

    if layer is not None and layer.changes is not None:
        from weatherbrief.tasks.live_trail import trails_for_pack

        # With the trails (#669), so a ↻ shows what the next /live poll does.
        changes = trails_for_pack(pack_dir, layer.changes, briefing_data=briefing_data)
        delta = layer.last_refresh_delta
    else:
        # Not persisted (an older pack): classify against the baseline only.
        from weatherbrief.tasks.live_layer import _baseline_blocks, route_destination
        from weatherbrief.tasks.live_significance import (
            airport_roles,
            classify_changes,
            worsening_delta,
        )

        base_obs, base_sigmets, base_observed = _baseline_blocks(briefing_data)
        progress = flight_progress(route, target_dt, datetime.now(timezone.utc), events)
        changes, _ = classify_changes(
            baseline_obs=base_obs,
            latest_obs=new_obs,
            baseline_sigmets=base_sigmets,
            latest_sigmets=new_sigmets,
            baseline_observed=base_observed,
            latest_observed=new_observed,
            roles=airport_roles([wp.icao for wp in route.waypoints]),
            destination=route_destination(route),
            departure_at=progress.left_departure_at,
            arrival_at=progress.arrival,
            locator=_route_locator(route, new_obs),
        )
        delta = worsening_delta(changes)

    return RealtimeRefreshResult(
        observations=new_obs,
        sigmets=new_sigmets,
        delta=delta,
        observed=new_observed,
        live_updated_at=layer.live_updated_at if layer is not None else None,
        changes=changes,
    )
