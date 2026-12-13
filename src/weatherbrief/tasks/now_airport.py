"""One airport's card for the map's "Now" tab: the briefing's airport card
(#880) with no flight.

The Now tab (#656) shows each airport's latest METAR as a marker. Tapping it
opens this card: the same :class:`AirportObservation` the briefing's live view
draws (meters, sky and weather words, wind, runway dial, crosswind, trend,
TAF by hour), built here from the stored ingest rows rather than a route
fetch, so it costs no external call.

What differs from a briefing card, and why:

- **The METAR is the map's row.** Category, ceiling, visibility, wind,
  weather and report type come from the same ``verification_observations``
  row (and the same ``classify_flight_category``) the marker is coloured
  from, so the card can never disagree with the dot that was tapped. The raw
  text is parsed only for what the row lacks (the variable-wind range).
- **No ETA.** The at-ETA TAF fields stay empty (clients show the METAR box
  alone in the header), the runway dial carries the METAR wind only, and the
  TAF strip is the next ``TAF_HOURS_MAX`` hours from now with no hour marked.
- **No route.** ``distance_from_route_nm`` / ``nearest_waypoint_icao`` are the
  model's blank values; nothing reads them for this card.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from weatherbrief.analysis.airport_conditions import classify_flight_category
from weatherbrief.models.observations import AirportObservation

logger = logging.getLogger(__name__)

#: How far back the report before the latest is looked for — the route
#: fetch's window (aviationweather.gov's 3 h of METAR/SPECI), so the trend
#: arrow means the same thing on both cards.
PREVIOUS_METAR_WINDOW = timedelta(hours=3)


def build_now_airport_card(
    db: Session, icao: str, airports_db_path: str, *, now: datetime | None = None,
) -> AirportObservation | None:
    """The card for ``icao`` now, or None when it has no METAR the Now map
    would show (none within ``METAR_MAX_AGE``)."""
    from weatherbrief.db.models import VerificationObservationRow as t
    from weatherbrief.tasks.historical_map import (
        _OBSERVATION_COLUMNS,
        METAR_MAX_AGE,
        TAF_LOOKBACK,
        _as_utc,
        _parse_weather,
    )

    icao = icao.upper()
    now = _as_utc(now or datetime.now(timezone.utc))
    since = now - max(TAF_LOOKBACK, METAR_MAX_AGE + PREVIOUS_METAR_WINDOW)
    result = db.execute(
        select(*[getattr(t, c) for c in _OBSERVATION_COLUMNS])
        .where(t.icao == icao)
        .where(t.observation_time > since)
        .where(t.observation_time <= now)
        .order_by(t.observation_time.desc())
    )
    rows = [dict(r._mapping) for r in result]
    for r in rows:
        r["observation_time"] = _as_utc(r["observation_time"])

    metars = [r for r in rows if r.get("metar_raw")]
    if not metars or now - metars[0]["observation_time"] > METAR_MAX_AGE:
        return None
    latest = metars[0]

    obs = AirportObservation(icao=icao, distance_from_route_nm=0.0, nearest_waypoint_icao="")
    _apply_place(obs, airports_db_path)
    _apply_metar(obs, latest, _parse_weather)
    _apply_previous(obs, latest, metars[1:])

    taf_row = next((r for r in rows if r.get("taf_raw")), None)
    if taf_row is not None:
        _apply_taf(obs, taf_row, now)

    try:
        from weatherbrief.airports import get_runways
        from weatherbrief.tasks.route_weather import apply_runway_winds

        apply_runway_winds(obs, get_runways([icao], airports_db_path).get(icao, []), None)
    except Exception:
        logger.warning("Now card: runway winds failed for %s", icao, exc_info=True)
    return obs


def _category(row: dict[str, Any]) -> str:
    """The marker's category: the Now map's own classification of the row."""
    return classify_flight_category(row.get("ceiling_ft"), visibility_m=row.get("visibility_m")).value


def _apply_place(obs: AirportObservation, airports_db_path: str) -> None:
    """Name, town and position from nav.db. Never raises."""
    try:
        from weatherbrief.airports import _load_airport_model
        from weatherbrief.tasks.route_weather import _airport_position, _airport_town

        model = _load_airport_model(airports_db_path)
        airport = model.airports.where(ident=obs.icao).first()
        name = getattr(airport, "name", None)
        obs.name = name.strip() if isinstance(name, str) and name.strip() else None
        obs.municipality = _airport_town(model, obs.icao)
        obs.lat, obs.lon = _airport_position(model, obs.icao)
    except Exception:
        logger.debug("Now card: no nav.db entry for %s", obs.icao, exc_info=True)


def _apply_metar(obs: AirportObservation, row: dict[str, Any], parse_weather) -> None:
    obs.has_metar = True
    obs.metar_raw = row["metar_raw"]
    obs.metar_time = row["observation_time"]
    obs.metar_flight_category = _category(row)
    obs.metar_ceiling_ft = row.get("ceiling_ft")
    obs.metar_visibility_m = row.get("visibility_m")
    obs.metar_wind_dir = row.get("wind_dir")
    obs.metar_wind_speed_kt = row.get("wind_speed_kt")
    obs.metar_wind_gust_kt = row.get("wind_gust_kt")
    obs.metar_weather = parse_weather(row.get("weather"))
    obs.metar_temperature_c = row.get("temperature_c")
    obs.metar_dewpoint_c = row.get("dewpoint_c")
    obs.metar_qnh = row.get("qnh")
    obs.metar_report_type = (row.get("report_type") or "METAR").upper()
    try:
        from euro_aip.briefing.weather.models import WeatherReport

        parsed = WeatherReport.from_metar(row["metar_raw"])
    except Exception:
        parsed = None
    if parsed is not None:
        obs.metar_wind_variable_from = parsed.wind_variable_from
        obs.metar_wind_variable_to = parsed.wind_variable_to


def _apply_previous(obs: AirportObservation, latest: dict[str, Any], earlier: list[dict[str, Any]]) -> None:
    """The report before the latest, in time and within the route fetch's
    window, for the trend arrow (same rule as ``_apply_metar_history``)."""
    floor = latest["observation_time"] - PREVIOUS_METAR_WINDOW
    for r in earlier:  # newest first
        t = r["observation_time"]
        if floor <= t < latest["observation_time"]:
            obs.metar_previous_flight_category = _category(r)
            obs.metar_previous_time = t
            return


def _apply_taf(obs: AirportObservation, row: dict[str, Any], now: datetime) -> None:
    """The TAF's text, validity and the next hours; no at-ETA reading. A
    TAF that cannot be parsed keeps its text and costs only the strip."""
    from euro_aip.briefing.weather.models import WeatherReport

    from weatherbrief.analysis.taf_reading import read_taf_hours_ahead

    obs.has_taf = True
    obs.taf_raw = row["taf_raw"]
    issue = row.get("taf_issue_time")
    obs.taf_issue_time = issue.replace(tzinfo=timezone.utc) if issue and issue.tzinfo is None else (
        issue or row["observation_time"]
    )
    try:
        taf = WeatherReport.from_taf(row["taf_raw"], reference=obs.taf_issue_time)
    except Exception:
        taf = None
    if taf is None:
        return
    obs.taf_valid_from = taf.validity_start
    obs.taf_valid_to = taf.validity_end
    try:
        obs.taf_hours = read_taf_hours_ahead(taf, now)
    except Exception:
        logger.warning("Now card: TAF by hour failed for %s", obs.icao, exc_info=True)
