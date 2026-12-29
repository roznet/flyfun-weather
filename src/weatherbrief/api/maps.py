"""Weather overview map endpoints.

All endpoints require authentication (current_user_id).

  GET /maps/forecast              — forecast overview for all watchlist airports
  GET /maps/historical            — METAR/TAF/model runs at a past instant (#629)
  GET /maps/historical/range      — what the historical pickers can offer
  GET /maps/now                   — latest METAR per airport now ("Now" tab, #656)
  GET /maps/now/airports/{icao}   — one airport's card on the Now tab (no flight)
  GET /maps/airport-weather       — forecast + observations for specific airports
  GET /maps/airport-days          — one airport over every forecast day (#1158)

The legacy ``GET /maps/verification`` (per-airport accuracy map) was
removed in #154. Use the optimistic-bias leaderboard endpoint instead
(driven by ``verification_stats.get_optimistic_bias_leaderboard``).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from flyfun_common.db import current_user_id, get_db

from weatherbrief.tasks.historical_map import MAX_LEAD_DAYS as _HIST_MAX_LEAD

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/maps", tags=["maps"])

from weatherbrief.tasks.forecast_grid import (
    MAX_FORECAST_DAY,
    forecast_days,
    forecast_hour_for,
    sample_hours_for_day,
)


from weatherbrief.api.deps import WEATHER_BASE_URL, airports_db as _airports_db


@router.get("/forecast")
def get_forecast_map(
    day: int = Query(default=0, ge=0, le=MAX_FORECAST_DAY),
    hour: int = Query(default=12),
    _user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
    airports_db: str = Depends(_airports_db),
):
    """Return forecast overview data for all watchlist airports.

    Returns per-model forecasts with worst-consensus pre-computed.
    Consensus mode switching (worst/majority) is handled client-side.

    Parameters:
        day: Days from today (0 = today, 1 = tomorrow, ...)
        hour: UTC sample hour. Which hours exist depends on the day — see
            ``/forecast/days``. Out-of-grid values snap to the nearest offered.
    """
    from weatherbrief.tasks.cache_builder import (
        forecast_map_cache_key,
        get_cached,
        is_stale,
    )
    from weatherbrief.tasks.map_queries import get_forecast_map_data

    offered = sample_hours_for_day(day)
    if hour not in offered:
        hour = min(offered, key=lambda h: abs(h - hour))

    cache_key = forecast_map_cache_key(day, hour)
    if not is_stale(db, cache_key, "snapshot"):
        cached = get_cached(db, cache_key)
        if cached is not None:
            return cached

    forecast_hour = forecast_hour_for(day, hour)
    return get_forecast_map_data(db, forecast_hour, airports_db)


def compute_day_availability(db: Session) -> list[dict[str, Any]]:
    """What actually exists, per relative day: which hours, and which models.

    The grid is deliberately not rectangular. ICON's cloud-diag GRIB stops at
    120 h, so the far days carry GFS and ECMWF only; and ECMWF delivers just
    6-hourly steps past 144 h, so the last day carries three sample hours
    rather than five. Rather than encode those rules a second time in the
    client, report what is in the table and let the UI draw that.

    Pure logic (no ``Depends`` defaults) so it can be unit-tested directly.
    A day beyond the current model horizon reports ``available: false`` — it
    stays empty until the next twice-daily cycle extends the horizon.
    """
    from sqlalchemy import func, select

    from weatherbrief.db.models import AirportForecastSnapshotRow

    # Capture `now` once so every day resolves against the same instant —
    # otherwise a UTC-midnight tick mid-loop could map two days to one date.
    now = datetime.now(timezone.utc)
    today = now.date()
    horizon_end = datetime(
        today.year, today.month, today.day, 0, 0, 0, tzinfo=timezone.utc,
    ) + timedelta(days=MAX_FORECAST_DAY + 1)

    # One pass over the horizon: which (date, hour, model) triples exist.
    rows = db.execute(
        select(
            func.date(AirportForecastSnapshotRow.forecast_hour),
            func.extract("hour", AirportForecastSnapshotRow.forecast_hour),
            AirportForecastSnapshotRow.model,
        )
        .where(AirportForecastSnapshotRow.forecast_hour >= datetime(
            today.year, today.month, today.day, 0, 0, 0, tzinfo=timezone.utc,
        ))
        .where(AirportForecastSnapshotRow.forecast_hour < horizon_end)
        .distinct()
    ).all()

    # SQLite returns date() as a string, MySQL as a date — normalise to date.
    present: dict[str, dict[int, set[str]]] = {}
    for raw_date, raw_hour, model in rows:
        key = raw_date if isinstance(raw_date, str) else raw_date.isoformat()
        present.setdefault(key, {}).setdefault(int(raw_hour), set()).add(model)

    days = []
    for day in forecast_days():
        forecast_date = (now + timedelta(days=day)).date()
        by_hour = present.get(forecast_date.isoformat(), {})
        offered = sample_hours_for_day(day)
        hours = sorted(h for h in by_hour if h in offered)
        models = sorted({m for h in hours for m in by_hour[h]})
        days.append({
            "day": day,
            "date": forecast_date.isoformat(),
            "available": bool(hours),
            "hours": hours,
            "models": models,
        })
    return days


@router.get("/forecast/days")
def get_available_days(
    _user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Return the forecast grid: per day, which hours and models have data.

    The client builds its day and hour pickers from this rather than from a
    hardcoded range, so a day with fewer sample hours or fewer models shows up
    as exactly that instead of as a map with silent gaps in it.
    """
    return {"days": compute_day_availability(db), "max_day": MAX_FORECAST_DAY}


# ---------------------------------------------------------------------------
# Historical map (#629) — METAR / TAF / model runs at a past instant
# ---------------------------------------------------------------------------

@router.get("/historical")
def get_historical_map(
    response: Response,
    at: datetime = Query(..., description="UTC instant; floored to the 30-min grid"),
    lead: int = Query(default=0, ge=0, le=_HIST_MAX_LEAD),
    _user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
    airports_db: str = Depends(_airports_db),
):
    """Per-airport METAR, TAF and model forecasts at a past instant.

    ``lead`` selects the model runs: 0 = the latest run fetched at or before
    ``at``; N = the latest run fetched at or before ``at - N days``. All
    selection happens server-side (see ``tasks/historical_map.py``); the
    response says, per source, what it is based on or why it is empty.
    A naive ``at`` is taken as UTC.
    """
    from weatherbrief.tasks.historical_map import (
        get_historical_map_cached,
        is_final,
        snap_time,
    )

    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    if at > now + timedelta(minutes=30):
        raise HTTPException(status_code=400, detail="`at` is in the future")
    data = get_historical_map_cached(db, at, lead, airports_db)
    # A final past instant never changes: let the browser keep it.
    if is_final(snap_time(min(at, now)), now):
        response.headers["Cache-Control"] = "private, max-age=86400, immutable"
    return data


@router.get("/now")
def get_now_map(
    response: Response,
    _user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
    airports_db: str = Depends(_airports_db),
):
    """Latest METAR per airport right now (the "Now" tab, #656).

    The historical METAR read at the current instant rather than the 30-min
    grid; no TAF, no models.
    """
    from weatherbrief.tasks.historical_map import get_now_map_data

    response.headers["Cache-Control"] = "private, max-age=60"
    return get_now_map_data(db, airports_db)


@router.get("/now/airports/{icao}")
def get_now_airport_card(
    icao: str,
    response: Response,
    _user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
    airports_db: str = Depends(_airports_db),
):
    """One airport's card on the "Now" tab: the briefing's airport card
    (``AirportObservation``, #880) with no flight — the map's own METAR row,
    the runway + wind picture, the trend, and the TAF for the next hours.
    404 when the airport has no METAR the Now map would show.
    """
    from weatherbrief.tasks.now_airport import build_now_airport_card

    if not re.fullmatch(r"[A-Za-z0-9]{3,4}", icao):
        raise HTTPException(status_code=400, detail="Invalid ICAO")
    card = build_now_airport_card(db, icao, airports_db)
    if card is None:
        raise HTTPException(status_code=404, detail=f"No current METAR for {icao.upper()}")
    response.headers["Cache-Control"] = "private, max-age=60"
    return card.model_dump(mode="json")


@router.get("/historical/range")
def get_historical_range(
    _user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """What the historical pickers can offer: date range, leads, time step."""
    from weatherbrief.tasks.historical_map import compute_historical_range

    return compute_historical_range(db)


# ---------------------------------------------------------------------------
# Airport weather — filtered forecast map for specific airports
# ---------------------------------------------------------------------------

from weatherbrief.tasks.airport_watchlist import DEFAULT_PREFIXES


def _resolve_airports(
    icao_codes: list[str],
    airports_db_path: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Resolve requested ICAOs to watchlist airports.

    For each requested ICAO:
    - If it's in the watchlist, use it directly.
    - If its prefix is in a supported region but not in the watchlist,
      find the nearest watchlist airport.
    - If it's outside Europe, add to the unsupported list.

    Returns (resolved_airports, unsupported_icaos).
    """
    from euro_aip.models.navpoint import NavPoint

    from weatherbrief.tasks.airport_watchlist import (
        get_configs_dir,
        load_watchlist_with_coords,
    )

    watchlist = load_watchlist_with_coords(get_configs_dir(), airports_db_path)
    watchlist_by_icao = {a.icao: a for a in watchlist}

    # Look up coordinates for non-watchlist airports from euro_aip
    from weatherbrief.airports import _load_airport_model
    model = _load_airport_model(airports_db_path)

    supported_prefixes = set(DEFAULT_PREFIXES)
    resolved = []
    unsupported = []

    for icao in icao_codes:
        icao = icao.upper()
        prefix = icao[:2]

        # Direct watchlist hit
        if icao in watchlist_by_icao:
            resolved.append({"icao": icao})
            continue

        # Check if supported region
        if prefix not in supported_prefixes:
            unsupported.append(icao)
            continue

        # Find coordinates from euro_aip DB
        apt = model.airports.get(icao)
        if apt is None:
            unsupported.append(icao)
            continue

        target = NavPoint(latitude=apt.latitude_deg, longitude=apt.longitude_deg)

        # Find nearest watchlist airport
        best_icao = None
        best_dist = 200.0  # max distance in nm
        for wl_apt in watchlist:
            if wl_apt.icao[:2] != prefix:
                continue  # only search same country first
            wl_point = NavPoint(latitude=wl_apt.lat, longitude=wl_apt.lon)
            _, dist_nm = target.haversine_distance(wl_point)
            if dist_nm < best_dist:
                best_dist = dist_nm
                best_icao = wl_apt.icao

        # Fallback: search all watchlist airports if same-country didn't match
        if best_icao is None:
            for wl_apt in watchlist:
                wl_point = NavPoint(latitude=wl_apt.lat, longitude=wl_apt.lon)
                _, dist_nm = target.haversine_distance(wl_point)
                if dist_nm < best_dist:
                    best_dist = dist_nm
                    best_icao = wl_apt.icao

        if best_icao:
            resolved.append({
                "icao": best_icao,
                "requested_icao": icao,
                "resolution_distance_nm": round(best_dist, 1),
            })
        else:
            unsupported.append(icao)

    return resolved, unsupported


@router.get("/airport-weather")
def get_airport_weather(
    icao: list[str] = Query(description="ICAO codes (1-20)"),
    day: int = Query(default=0, ge=0, le=MAX_FORECAST_DAY),
    hour: int = Query(default=12),
    _user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
    airports_db: str = Depends(_airports_db),
):
    """Return forecast + observation data for specific airports.

    Resolves non-watchlist airports to the nearest monitored airport.
    Returns model predictions with consensus for D-0 to D-6, and
    METAR/TAF observations for D-0 (from the pre-built cache).
    """
    if not icao:
        raise HTTPException(status_code=400, detail="At least one ICAO code required")
    if len(icao) > 20:
        raise HTTPException(status_code=400, detail="Maximum 20 ICAO codes per request")

    resolved, unsupported = _resolve_airports(icao, airports_db)
    if not resolved:
        return {
            "airports": [],
            "unsupported": unsupported,
            "note": "No supported European airports found. Coverage: Western, Central, and Eastern Europe.",
        }

    from weatherbrief.tasks.map_queries import load_forecast_slot

    offered = sample_hours_for_day(day)
    if hour not in offered:
        hour = min(offered, key=lambda h: abs(h - hour))

    data = load_forecast_slot(db, day, hour, airports_db, with_observations=True)
    if not data.get("airports"):
        raise HTTPException(
            status_code=503,
            detail=f"Forecast data for day={day} hour={hour} is not yet "
            "available — the day may be beyond the current model horizon. "
            "The next model run extends it; try again shortly.",
        )

    # Filter to requested airports
    resolution_map = {r["icao"]: r for r in resolved if "requested_icao" in r}

    airports_out = []
    all_airports = {a["icao"]: a for a in data.get("airports", [])}

    for res in resolved:
        airport_data = all_airports.get(res["icao"])
        if airport_data is None:
            continue
        entry = dict(airport_data)
        if res["icao"] in resolution_map:
            info = resolution_map[res["icao"]]
            entry["requested_icao"] = info["requested_icao"]
            entry["resolution_distance_nm"] = info["resolution_distance_nm"]
        airports_out.append(entry)

    return {
        "forecast_time": data.get("forecast_time"),
        "model_init_times": data.get("model_init_times", {}),
        "day": day,
        "hour_utc": hour,
        "airports": airports_out,
        "unsupported": unsupported,
    }


@router.get("/airport-days")
def get_airport_days(
    icao: str = Query(description="ICAO code", min_length=3, max_length=8),
    _user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
    airports_db: str = Depends(_airports_db),
):
    """One airport over every day of the forecast map, for the panel's Days view.

    Every slot of the grid (D+0..D+6), for every mode (worst, majority, each
    model), plus a per-day summary per mode, so the clients only draw. A
    non-monitored airport resolves to the nearest monitored one, as
    ``/maps/airport-weather`` does. See designs/forecast-page.md § Days view.
    """
    from weatherbrief.tasks.airport_days import AirportNotOnMapError, build_airport_days

    resolved, _ = _resolve_airports([icao], airports_db)
    if not resolved:
        raise HTTPException(status_code=400, detail=f"{icao.upper()} is not a supported European airport")
    target = resolved[0]
    try:
        out = build_airport_days(db, target["icao"], airports_db)
    except AirportNotOnMapError as e:
        raise HTTPException(
            status_code=404, detail=f"{target['icao']} is not on the forecast map",
        ) from e
    if out["lat"] is None:
        raise HTTPException(
            status_code=503,
            detail=f"No forecast data for {target['icao']} yet; the map cache is being rebuilt.",
        )
    if "requested_icao" in target:
        out["requested_icao"] = target["requested_icao"]
        out["resolution_distance_nm"] = target["resolution_distance_nm"]
    return out


@router.get("/area-outlook")
def get_area_outlook(
    days: list[int] = Query(description=f"Relative days 0..{MAX_FORECAST_DAY}, e.g. [3, 4]", max_length=MAX_FORECAST_DAY + 1),
    base: str | None = Query(default=None, description="Base airport ICAO (radius mode)"),
    radius_nm: float | None = Query(default=None, gt=0, le=200),
    destination: str | None = Query(default=None, description="Optional destination in radius mode"),
    route: str | None = Query(default=None, max_length=2000, description="Route string 'DEP ... DEST' (route mode)"),
    corridor_nm: float | None = Query(default=None, gt=0, le=60),
    hours: list[int] | None = Query(default=None, description="UTC sample hours; default all offered", max_length=24),
    rules: str = Query(default="vfr", pattern="^(vfr|ifr)$"),
    consensus: str = Query(default="worst", pattern="^(worst|majority)$"),
    min_ceiling_ft: float | None = Query(default=None, ge=0),
    min_visibility_m: float | None = Query(default=None, ge=0),
    max_crosswind_kt: float | None = Query(default=None, ge=0),
    max_gust_kt: float | None = Query(default=None, ge=0),
    tas_kt: float | None = Query(default=None, gt=30, le=400),
    _user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
    airports_db: str = Depends(_airports_db),
):
    """Indicative PROMISING/MARGINAL/UNLIKELY outlook around a base or along a route (#836).

    See ``tasks/area_outlook.py``. Not a briefing: point forecasts at
    monitored airports from the forecast-map snapshots.
    """
    return area_outlook_response(
        db, airports_db, days=days, base=base, radius_nm=radius_nm,
        destination=destination, route=route, corridor_nm=corridor_nm, hours=hours,
        rules=rules, consensus=consensus, min_ceiling_ft=min_ceiling_ft,
        min_visibility_m=min_visibility_m, max_crosswind_kt=max_crosswind_kt,
        max_gust_kt=max_gust_kt, tas_kt=tas_kt,
    )


def area_outlook_response(db: Session, airports_db: str, **kwargs: Any) -> dict[str, Any]:
    """Shared by ``/maps/area-outlook`` and ``/agent/v1/area-outlook``.

    Plain function (no ``Depends`` defaults) so both routes call it directly;
    maps bad input to 400.
    """
    from weatherbrief.tasks.area_outlook import OutlookInputError, build_area_outlook

    try:
        return build_area_outlook(db, airports_db, map_base_url=WEATHER_BASE_URL, **kwargs)
    except OutlookInputError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
