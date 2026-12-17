"""ChatGPT Custom GPT / OpenAPI front-door for the weather briefing tools.

This is the ChatGPT-native sibling of the Claude MCP server
(``weatherbrief.mcp.server``): the same seven capabilities, exposed as a small,
self-contained REST surface that a ChatGPT Custom GPT calls via an OpenAPI
*Action*. The two front-doors share their response *shaping* and meteorological
guardrails through ``weatherbrief.connectors.views`` so the Claude and ChatGPT
integrations cannot drift.

Reuse strategy (in-process, no localhost loopback):

* **Read** endpoints call the same helpers the main REST handlers use
  (``_get_pack_dir``, ``list_packs``, ``gated_data_status``)
  and read the pack JSON artifacts directly, then apply the shared shapers.
* **Write** endpoints (create / refresh) call the existing route handlers
  directly with every dependency passed explicitly — reusing all the
  throttling, gating and background-task machinery with zero duplication.

Mounted at ``/agent/v1``. Its OpenAPI schema (served at ``/agent/v1/openapi.json``
by ``app.py``) is the artifact pasted into the Custom GPT builder. Auth is the
same OAuth-bearer / api-token stack as the rest of the app, using the existing
``mcp`` scope.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi import Path as PathParam
from fastapi import Query, Request, Response
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from flyfun_common.db import current_user_id, get_db
from weatherbrief.models.flight_limits import AltitudeFt, DurationHours
from weatherbrief.api import flights as flights_api
from weatherbrief.api import maps as maps_api
from weatherbrief.api import packs as packs_api
from weatherbrief.api.deps import WEATHER_BASE_URL
from weatherbrief.connectors import views
from weatherbrief.db.models import FLIGHT_DESCRIPTION_MAX_LEN
from weatherbrief.tasks.forecast_grid import MAX_FORECAST_DAY, day_coverage_note

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agent/v1", tags=["agent"])


# ---------------------------------------------------------------------------
# Small in-process helpers (shared shaping lives in connectors.views)
# ---------------------------------------------------------------------------

def _flight_web_url(flight_id: str) -> str:
    return f"{WEATHER_BASE_URL}/briefing.html?flight={flight_id}"


def _read_json(pack_dir: Path, name: str) -> Any | None:
    """Read and parse a pack JSON artifact, or None if absent."""
    path = pack_dir / name
    if not path.exists():
        return None
    return json.loads(path.read_text())


def _read_text(pack_dir: Path, name: str) -> str | None:
    path = pack_dir / name
    if not path.exists():
        return None
    return path.read_text()


def _processing(flight_id: str) -> dict[str, Any]:
    return {
        "status": "processing",
        "flight_id": flight_id,
        "message": "Briefing is being generated. Check again in ~1-2 minutes.",
        "web_url": _flight_web_url(flight_id),
    }


def _none_status(flight_id: str) -> dict[str, Any]:
    return {
        "status": "none",
        "flight_id": flight_id,
        "message": "No briefing exists yet. Call refresh_briefing to generate one.",
        "web_url": _flight_web_url(flight_id),
    }


def _resolve_latest_pack(db: Session, user_id: str, flight_id: str):
    """Resolve the latest pack for a flight, or a status dict.

    Returns ``(pack_meta, timestamp, None)`` when a pack exists, or
    ``(None, None, status)`` when a refresh is running / no pack exists — the
    status dict mirrors the MCP early-return shapes so callers return it
    directly. Mirrors ``mcp.server._resolve_pack`` but in-process.
    """
    # Ownership gate first — match every packs.py read endpoint and avoid
    # leaking pack existence / refresh state for a flight the user can't see.
    flights_api._load_flight_or_404(db, flight_id, viewer_id=user_id)

    # ``db`` must be passed explicitly: get_refresh_status is a route handler,
    # so its Depends(get_db) default is only resolved by FastAPI.
    refresh = packs_api.get_refresh_status(
        flight_id=flight_id, user_id=user_id, db=db,
    )
    if refresh.get("active"):
        return None, None, _processing(flight_id)

    packs = packs_api.list_packs(db, flight_id)
    if not packs:
        return None, None, _none_status(flight_id)
    pack = packs[0]
    return pack, pack.fetch_timestamp.isoformat(), None


def _freshness_dict(db: Session, user_id: str, flight_id: str) -> dict[str, Any]:
    """Build the ``/packs/freshness`` payload in-process (DataStatus + gate).

    Degrades gracefully: if the status/gate computation throws unexpectedly the
    briefing should still render rather than 500, so we fall back to a
    ready/fresh payload (``briefing_freshness_status`` reads ``fresh`` → ready).
    This mirrors the MCP server, which wraps its ``/packs/freshness`` call in a
    ``try/except`` and falls back to ``{"status": "ready", "is_fresh": True}``.
    Ownership errors from ``_load_flight_or_404`` still propagate as 403/404.
    """
    flight = flights_api._load_flight_or_404(db, flight_id, viewer_id=user_id)
    packs = packs_api.list_packs(db, flight_id)
    if not packs:
        return {"fresh": False}
    try:
        # Same boundary as ``/packs/freshness`` (which this mirrors): a pack
        # built for parameters the flight no longer has is stale regardless of
        # model runs.
        return packs_api.gated_data_status(packs[0], flight).model_dump()
    except Exception:
        logger.exception("freshness computation failed for flight %s; assuming fresh", flight_id)
        return {"fresh": True}


# ---------------------------------------------------------------------------
# Request / lightweight response models (for a clean OpenAPI)
# ---------------------------------------------------------------------------

class CreateFlightInput(BaseModel):
    """A new flight to plan a briefing for."""

    # One route string, same contract as the MCP ``create_flight`` tool (#745,
    # #749). Length cap matches ``InterpretRouteRequest``, which it is fed to.
    route: str = Field(
        ...,
        min_length=1,
        max_length=2000,
        description=(
            "The route as one string. First token: departure airport ICAO; last "
            "token: destination airport ICAO. In between, the route as filed "
            "(ICAO Field-15: SIDs, airways, DCT, speed/level groups are fine) or "
            "a plain list of waypoints. A filed Field-15 route omits the "
            "airports, so add them at the start and end. E.g. 'EGTK DCT LFPB' or "
            "'EGTK SAPRE1D SAPRE/N0190F180 L615 DJL LSGS'."
        ),
    )
    departure_time: str = Field(
        ...,
        description="Departure time as ISO 8601 with timezone, e.g. '2026-04-10T14:00:00+02:00'.",
    )
    flight_duration_hours: DurationHours = Field(
        ..., description="Expected flight duration in hours, e.g. 1.5.",
    )
    cruise_altitude_ft: AltitudeFt | None = Field(
        None,
        description="Cruise altitude in feet (default: from user profile, typically 8000).",
    )
    description: str | None = Field(
        None,
        max_length=FLIGHT_DESCRIPTION_MAX_LEN,
        description="Optional free-text purpose of the flight, e.g. 'Family visit'.",
    )


# ---------------------------------------------------------------------------
# GET /agent/v1/flights  — list_flights
# ---------------------------------------------------------------------------

@router.get("/flights", operation_id="listFlights")
def list_flights(
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    """List the user's upcoming flights with briefing status.

    Returns each flight's route, departure time, and weather assessment
    (GREEN/AMBER/RED/UNAVAILABLE) from the latest briefing. Use this to see
    which flights need attention or have stale briefings.
    """
    # Every Query()-defaulted parameter must be passed explicitly: called
    # outside FastAPI's request handling, an omitted one binds to the
    # ``fastapi.params.Query`` sentinel itself rather than its default, and the
    # sentinel is truthy — so ``past_q`` would reach ``parse_query`` and blow up
    # on ``.split()``. Same footgun as ``Depends()`` defaults (see CLAUDE.md).
    flights = flights_api.list_all_flights(
        response=Response(), past_limit=None, past_offset=0, past_q=None,
        user_id=user_id, db=db,
    )
    result = []
    for f in flights:
        entry: dict[str, Any] = {
            "id": f.id,
            "route_name": f.route_name,
            "waypoints": f.waypoints,
            "departure_time": f.departure_time,
            "cruise_altitude_ft": f.cruise_altitude_ft,
            "web_url": _flight_web_url(f.id),
        }
        if f.level_changes:
            entry["level_changes"] = [c.model_dump() for c in f.level_changes]
        lb = f.latest_briefing
        if lb is not None:
            entry["assessment"] = lb.assessment
            entry["assessment_reason"] = lb.assessment_reason
            entry["has_digest"] = lb.has_digest
            entry["briefing_timestamp"] = lb.fetch_timestamp
            entry["days_out"] = lb.days_out
        else:
            entry["assessment"] = None
            entry["briefing_timestamp"] = None
        result.append(entry)
    return {"flights": result}


# ---------------------------------------------------------------------------
# POST /agent/v1/flights  — create_flight (+ auto-refresh)
# ---------------------------------------------------------------------------

def _accepted_dict(accepted: Any) -> dict[str, Any]:
    """A refresh handler's answer as a dict (RefreshAccepted or a raw response)."""
    if hasattr(accepted, "model_dump"):
        return accepted.model_dump()
    body = getattr(accepted, "body", None)
    if isinstance(body, (bytes, bytearray)):
        try:
            return json.loads(body)
        except ValueError:
            return {}
    return dict(accepted) if isinstance(accepted, dict) else {}


@router.post("/flights", operation_id="createFlight")
async def create_flight(
    body: CreateFlightInput,
    request: Request,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    """Create a flight from one route string and start its briefing (~2 min).

    The route is interpreted like the web form: airways, SIDs and speed/level
    groups are dropped, far off-route points rejected. If the response has a
    `warning`, tell the pilot which points were dropped.
    """
    # Interpret in-process, as the MCP tool does over HTTP (and the web Save
    # flow): only resolved waypoints reach create, the original string is kept
    # as raw_route. Every Depends()-defaulted param is passed explicitly — see
    # the out-of-band route-handler note in designs/chatgpt-connector.md.
    # Both handlers are sync (airport DB lookups, route resolution), so they
    # run off the event loop.
    interpretation = await asyncio.to_thread(
        flights_api.interpret_route,
        req=flights_api.InterpretRouteRequest(raw_route=body.route),
        request=request,
        user_id=user_id,
    )
    route_summary = {
        "interpreted": list(interpretation.interpreted),
        "skipped": list(interpretation.skipped),
        "off_route": list(interpretation.off_route),
    }
    waypoints = route_summary["interpreted"]
    if len(waypoints) < 2:
        # Nothing is created: the agent gets the summary to fix the codes.
        raise HTTPException(
            status_code=422,
            detail={
                "error": (
                    "The route did not resolve to at least a departure and a "
                    "destination. Include both ICAO codes in the route string and "
                    "check the codes listed under 'skipped' and 'off_route'."
                ),
                "route": route_summary,
            },
        )

    try:
        req = flights_api.CreateFlightRequest(
            waypoints=waypoints,
            raw_route=body.route,
            departure_time=body.departure_time,
            flight_duration_hours=body.flight_duration_hours,
            cruise_altitude_ft=body.cruise_altitude_ft,
            description=body.description,
            reuse_existing=True,  # #1103: same rule as the MCP tool
        )
    except ValidationError as e:
        # Built in-process, so a bad departure_time or an over-long resolved
        # route would otherwise escape as a 500 rather than the 422 the REST
        # endpoint gives.
        raise HTTPException(
            status_code=422,
            detail={
                "error": "Invalid flight",
                "errors": e.errors(include_url=False, include_context=False),
                "route": route_summary,
            },
        ) from e
    flight = await asyncio.to_thread(
        flights_api.create_flight, req=req, request=request, user_id=user_id, db=db,
    )
    flight_id = flight.id

    # Auto-trigger the briefing refresh, mirroring the MCP tool's status mapping.
    refresh_status: dict[str, Any]
    coverage = flight.coverage
    if coverage is not None:
        # Saved beyond the forecast horizon: no model reaches the date yet, so a
        # refresh would be a no-op. Same pending_coverage block as the MCP tool.
        available = coverage.available_date
        refresh_status = {
            "status": "pending_coverage",
            "available_date": available,
            "full_briefing_date": coverage.full_briefing_date,
            "message": (
                f"Flight saved. No weather model reaches the departure date yet — "
                f"forecast coverage begins {available}. The briefing generates "
                f"automatically once the flight is within range; call get_briefing "
                f"on or after {available}."
            ),
        }
    else:
        try:
            accepted = await packs_api.refresh_briefing(
                flight_id=flight_id, request=request, force=False, as_of_date=None,
                user_id=user_id, db=db,
            )
            refresh_status = views.auto_refresh_status(_accepted_dict(accepted))
        except HTTPException as e:
            if e.status_code == 409:
                refresh_status = {"status": "already_in_progress"}
            elif e.status_code == 429:
                refresh_status = {"status": "rate_limited", "message": str(e.detail)}
            else:
                refresh_status = {"status": "failed", "message": str(e.detail)}

    result: dict[str, Any] = {
        "flight": {
            "id": flight_id,
            "route_name": flight.route_name,
            "waypoints": flight.waypoints,
            "departure_time": flight.departure_time,
            "cruise_altitude_ft": flight.cruise_altitude_ft,
            "level_changes": [c.model_dump() for c in flight.level_changes],
            "flight_duration_hours": flight.flight_duration_hours,
            "web_url": _flight_web_url(flight_id),
        },
        "route": route_summary,
        "briefing": refresh_status,
        "reused": flight.reused,
    }
    if flight.reused:
        result["note"] = views.REUSED_FLIGHT_NOTE
    # Top-level so the GPT relays it rather than leaving it buried in `route`;
    # same wording as the MCP tool.
    dropped = route_summary["skipped"] + route_summary["off_route"]
    if dropped:
        result["warning"] = (
            f"Flight created without these route points: {', '.join(dropped)}. "
            "Tell the pilot, and check 'route.skipped' (not recognised) and "
            "'route.off_route' (too far off the direct leg)."
        )
    return result


# ---------------------------------------------------------------------------
# GET /agent/v1/flights/{flight_id}/briefing  — get_briefing
# ---------------------------------------------------------------------------

@router.get("/flights/{flight_id}/briefing", operation_id="getBriefing")
def get_briefing(
    flight_id: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    """Latest briefing: assessment (GREEN/AMBER/RED/UNAVAILABLE), advisories,
    AI digest, web link. Status: ready, stale, processing, none (call
    refreshBriefing). On flight day `live` holds the newest METAR/SIGMETs and
    alerts since the briefing; the digest predates them. Lead with live alerts.
    """
    pack, timestamp, status = _resolve_latest_pack(db, user_id, flight_id)
    if status is not None:
        return status

    fresh = views.briefing_freshness_status(_freshness_dict(db, user_id, flight_id))

    result: dict[str, Any] = {
        "status": fresh["status"],
        "flight_id": flight_id,
        "assessment": pack.assessment,
        "assessment_reason": pack.assessment_reason,
        "days_out": pack.days_out,
        "briefing_timestamp": timestamp,
        "web_url": _flight_web_url(flight_id),
    }
    # #392: tell the agent what UNAVAILABLE means before it improvises.
    _assess_note = views.assessment_note(pack.assessment)
    if _assess_note:
        result["assessment_note"] = _assess_note
    if not fresh["is_fresh"]:
        result["stale_models"] = fresh.get("stale_models", [])
        result["stale_note"] = fresh["stale_note"]

    pack_dir = packs_api._get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)

    advisories = _read_json(pack_dir, "route_advisories.json")
    if advisories:
        result["advisories"] = views.summarize_advisories(advisories)
        plan = views.level_plan(advisories)  # #1106: stepped cruise levels
        if plan:
            result["level_plan"] = plan

    digest_json = _read_json(pack_dir, "digest.json")
    if digest_json:
        result["digest"] = digest_json

    digest_text = _read_text(pack_dir, "digest.md")
    if digest_text:
        result["digest_text"] = digest_text

    # Cheap cached altitude table (the GET path); omitted for packs predating it.
    alt_table = _read_json(pack_dir, "altitude_table.json")
    if alt_table:
        result["altitude_table"] = views.summarize_altitude_table(alt_table)

    # Weather-based divert alternates: a compact hook only (required-flag +
    # candidate count). Full detail via getAlternates — keep the briefing lean.
    snapshot = _read_json(pack_dir, "briefing.json") or _read_json(pack_dir, "snapshot.json")
    alternates = (snapshot or {}).get("alternates")
    if alternates:
        result["alternates"] = views.alternates_hook(alternates)

    # Flight-day live layer (#641): newest observations + significant changes
    # since the briefing. Null when the pack has none — never invented.
    from weatherbrief.tasks.live_layer import live_summary, sharing_for_viewer

    flight = flights_api._load_flight_or_404(db, flight_id, viewer_id=user_id)
    # A shared flight's viewer sees its progress per the owner's setting (#760).
    result["live"] = live_summary(pack_dir, position_sharing=sharing_for_viewer(
        flight.user_id, user_id, flight.position_sharing,
    ))
    if result["live"] is not None:
        from weatherbrief.tasks.live_timing import record_delivery_for_pack

        # ChatGPT reads the live block in-process: an agent delivery (#751).
        record_delivery_for_pack(db, flight_id=flight_id, user_id=user_id, platform="agent",
                                 pack_dir=pack_dir)

    # After departure (#711): what was observed along the route at the time the
    # aircraft was there. Null before departure or when nothing was recorded.
    from weatherbrief.tasks.live_recap import recap_summary

    result["recap"] = (
        None if sharing_for_viewer(flight.user_id, user_id, flight.position_sharing) == "none"
        else recap_summary(db, flight_id)
    )

    # After the live window (#1023): the debrief headline and the questions
    # still open. Owner only; null before window close.
    result["debrief"] = None
    if flight.user_id == user_id:
        from weatherbrief.tasks.debrief_close import debrief_summary

        result["debrief"] = debrief_summary(db, flight_id)

    return result


# ---------------------------------------------------------------------------
# POST /agent/v1/flights/{flight_id}/briefing/refresh  — refresh_briefing
# ---------------------------------------------------------------------------

@router.post("/flights/{flight_id}/briefing/refresh", operation_id="refreshBriefing")
async def refresh_briefing(
    flight_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    """Trigger a weather briefing refresh for a flight.

    Checks model freshness first — if all data is current, returns without
    re-running the pipeline. Safe to call repeatedly. The refresh takes ~2
    minutes; call get_briefing to check results.
    """
    try:
        accepted = await packs_api.refresh_briefing(
            flight_id=flight_id, request=request, force=False, as_of_date=None,
            user_id=user_id, db=db,
        )
    except HTTPException as e:
        code = e.status_code
        if code == 409:
            return {
                "status": "already_in_progress", "flight_id": flight_id,
                "message": "A refresh is already running for this flight.",
            }
        if code == 429:
            return {"status": "rate_limited", "flight_id": flight_id, "message": str(e.detail)}
        if code == 503:
            return {
                "status": "server_busy", "flight_id": flight_id,
                "message": "Server is busy with other refreshes. Try again shortly.",
            }
        raise

    # RefreshAccepted: status is "queued" | "already_fresh" | "realtime".
    data = _accepted_dict(accepted)
    status = data.get("status", "queued")
    resp: dict[str, Any] = {
        "status": status,
        "flight_id": flight_id,
        "message": views.refresh_result_message(status, data.get("message")),
        "web_url": _flight_web_url(flight_id),
    }
    if status == "queued":
        resp["estimated_seconds"] = views.refresh_estimate_seconds(data)
    return resp


# ---------------------------------------------------------------------------
# GET /agent/v1/flights/{flight_id}/advisories/{advisory_id}  — get_advisory_detail
# ---------------------------------------------------------------------------

@router.get("/flights/{flight_id}/advisories/{advisory_id}", operation_id="getAdvisoryDetail")
def get_advisory_detail(
    flight_id: str,
    advisory_id: Annotated[
        str,
        PathParam(description="Advisory id to drill into, e.g. 'convective', 'aircraft_icing', 'cloud_top'."),
    ],
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    """Drill into ONE advisory to explain WHY it is red/amber: the per-model
    and cross-check breakdown. Use when the user questions a grade or a result
    that looks inconsistent (e.g. red convective but clear skies). The
    cross-check EXPLAINS the grade, never a downgrade signal.
    """
    pack, timestamp, status = _resolve_latest_pack(db, user_id, flight_id)
    if status is not None:
        return status

    pack_dir = packs_api._get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)
    advisories = _read_json(pack_dir, "route_advisories.json")
    if not advisories:
        raise HTTPException(status_code=404, detail="No advisories available for this briefing.")

    adv = next(
        (a for a in advisories.get("advisories", []) if a.get("advisory_id") == advisory_id),
        None,
    )
    if adv is None:
        available = [a.get("advisory_id") for a in advisories.get("advisories", [])]
        listed = ", ".join(x for x in available if x)
        raise HTTPException(
            status_code=404,
            detail=f"Advisory '{advisory_id}' not found. Available: {listed}",
        )

    catalog = {c.get("id"): c for c in advisories.get("catalog", [])}
    result = views.advisory_detail(adv, catalog.get(advisory_id))

    # Per-briefing staleness caveat — a forensic per-model answer on stale data
    # is confidently-wrong territory. Uses the raw min-rule (matches MCP).
    freshness = _freshness_dict(db, user_id, flight_id)
    if not freshness.get("fresh", True):
        result["stale"] = True
        result["stale_models"] = freshness.get("stale_models", [])
        result["model_init_times"] = freshness.get("model_init_times", {})
        result["stale_note"] = (
            "Models have updated since this briefing was generated. This "
            "drill-down reflects the run used at briefing time, not the latest — "
            "caveat any forensic reasoning and suggest refresh_briefing for "
            "current data."
        )

    if advisory_id == "convective":
        route_analyses = _read_json(pack_dir, "route_analyses.json")
        if route_analyses:
            models = [m.get("model") for m in adv.get("per_model", [])]
            result["convective"] = views.convective_detail(route_analyses, models)
            result["convective_note"] = views.CONVECTIVE_NOTE

    result["flight_id"] = flight_id
    result["web_url"] = _flight_web_url(flight_id)
    return result


# ---------------------------------------------------------------------------
# GET /agent/v1/flights/{flight_id}/digest-context  — get_digest_context
# ---------------------------------------------------------------------------

@router.get("/flights/{flight_id}/digest-context", operation_id="getDigestContext")
def get_digest_context(
    flight_id: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    """The exact text the AI weather digest saw for this flight. Use for the
    deepest context behind a briefing — e.g. to reconcile a red/amber advisory
    with the digest narrative. Can be large (KB to tens of KB); prefer
    getAdvisoryDetail for a targeted drill-down.
    """
    pack, timestamp, status = _resolve_latest_pack(db, user_id, flight_id)
    if status is not None:
        return status

    pack_dir = packs_api._get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)
    context = _read_text(pack_dir, "digest_context.txt")
    if not context:
        return {
            "status": "none",
            "flight_id": flight_id,
            "message": "No digest context available for this briefing.",
            "web_url": _flight_web_url(flight_id),
        }

    return {
        "status": "ready",
        "flight_id": flight_id,
        "briefing_timestamp": timestamp,
        "digest_context": context,
        "web_url": _flight_web_url(flight_id),
    }


# ---------------------------------------------------------------------------
# GET /agent/v1/flights/{flight_id}/alternates  — get_alternates
# ---------------------------------------------------------------------------

@router.get("/flights/{flight_id}/alternates", operation_id="getAlternates")
def get_alternates(
    flight_id: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
) -> dict[str, Any]:
    """Weather-based divert alternates for a destination. Use for diversion
    questions or 'is a filed alternate required'. Returns the FAA/EASA trigger,
    the nearest improving airport per axis, and ranked candidates.
    WEATHER-improvement only, NOT operational — verify with airport/AIP data.
    """
    pack, timestamp, status = _resolve_latest_pack(db, user_id, flight_id)
    if status is not None:
        return status

    pack_dir = packs_api._get_pack_dir(db, flight_id, timestamp, viewer_id=user_id)
    snapshot = _read_json(pack_dir, "briefing.json") or _read_json(pack_dir, "snapshot.json")
    alternates = (snapshot or {}).get("alternates")
    if not alternates:
        return {
            "status": "none",
            "flight_id": flight_id,
            "message": (
                "No weather alternates were computed for this briefing. Either "
                "compute_alternates is disabled in the user's profile, or the "
                "destination forecast was not marginal enough to surface diverts."
            ),
            "web_url": _flight_web_url(flight_id),
        }

    result = views.summarize_alternates(alternates)
    result["status"] = "ready"
    result["flight_id"] = flight_id
    result["briefing_timestamp"] = timestamp
    result["web_url"] = _flight_web_url(flight_id)
    return result


_DAY_DESCRIPTION = day_coverage_note()


# ---------------------------------------------------------------------------
# GET /agent/v1/airport-weather  — get_airport_weather
# ---------------------------------------------------------------------------

@router.get("/airport-weather", operation_id="getAirportWeather")
def get_airport_weather(
    icao: Annotated[
        list[str],
        Query(description="Airport ICAO codes, e.g. ['LFBO', 'LFML']. Max 20. European airports only."),
    ],
    day: Annotated[
        int, Query(description=_DAY_DESCRIPTION, ge=0, le=MAX_FORECAST_DAY),
    ] = 0,
    hour: Annotated[
        int, Query(description="Forecast hour in UTC: 6, 9, 12, 15, or 18", ge=0, le=23),
    ] = 12,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
    airports_db: str = Depends(maps_api._airports_db),
) -> dict[str, Any]:
    """Weather forecasts and observations for specific airports: multi-model
    predictions (GFS, ICON, ECMWF) with consensus flight category and
    agreement. day=0 also includes the latest METAR/TAF (up to ~3h old).
    Unknown airports snap to the nearest monitored one; non-European return
    'unsupported'.
    """
    return maps_api.get_airport_weather(
        icao=icao, day=day, hour=hour, _user_id=user_id, db=db, airports_db=airports_db,
    )


# ---------------------------------------------------------------------------
# GET /agent/v1/area-outlook  — area_outlook
# ---------------------------------------------------------------------------

@router.get("/area-outlook", operation_id="getAreaOutlook")
def get_area_outlook(
    days: Annotated[
        list[int],
        Query(description=f"Relative days to scan, 0..{MAX_FORECAST_DAY}, e.g. [3, 4] for a weekend",
              max_length=MAX_FORECAST_DAY + 1),
    ],
    base: Annotated[str | None, Query(description="Base airport ICAO (radius mode). Give base OR route.")] = None,
    radius_nm: Annotated[float | None, Query(description="Radius around base, default 60", gt=0, le=200)] = None,
    destination: Annotated[str | None, Query(description="Optional destination ICAO in radius mode (enables out-and-back pairs)")] = None,
    route: Annotated[str | None, Query(description="Route 'DEP [waypoints] DEST' (route mode)", max_length=2000)] = None,
    corridor_nm: Annotated[float | None, Query(description="Corridor half-width, default 20", gt=0, le=60)] = None,
    hours: Annotated[list[int] | None, Query(description="UTC sample hours; default every offered hour", max_length=24)] = None,
    rules: Annotated[str, Query(description="vfr or ifr", pattern="^(vfr|ifr)$")] = "vfr",
    consensus: Annotated[str, Query(description="worst (default) or majority", pattern="^(worst|majority)$")] = "worst",
    min_ceiling_ft: Annotated[float | None, Query(ge=0)] = None,
    min_visibility_m: Annotated[float | None, Query(ge=0)] = None,
    max_crosswind_kt: Annotated[float | None, Query(ge=0)] = None,
    max_gust_kt: Annotated[float | None, Query(ge=0)] = None,
    tas_kt: Annotated[float | None, Query(description="For out-and-back leg time, default 110", gt=30, le=400)] = None,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
    airports_db: str = Depends(maps_api._airports_db),
) -> dict[str, Any]:
    """Indicative PROMISING/MARGINAL/UNLIKELY outlook (NIGHT: VFR after dark)
    by base or route, for "when/where is it worth flying": best slots, trend,
    sectors, pairs. Say "looks promising/marginal/unlikely", never go/no-go;
    not a briefing or a decision. End by offering createFlight for the slot.
    """
    return maps_api.area_outlook_response(
        db, airports_db, days=days, base=base, radius_nm=radius_nm,
        destination=destination, route=route, corridor_nm=corridor_nm, hours=hours,
        rules=rules, consensus=consensus, min_ceiling_ft=min_ceiling_ft,
        min_visibility_m=min_visibility_m, max_crosswind_kt=max_crosswind_kt,
        max_gust_kt=max_gust_kt, tas_kt=tas_kt,
    )
