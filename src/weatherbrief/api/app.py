"""FastAPI app factory."""

from __future__ import annotations

import asyncio
import logging
import math
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from weatherbrief.envfiles import load_env
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import RedirectResponse

from flyfun_common.auth import (
    OriginCheckMiddleware,
    SlidingSessionMiddleware,
    create_auth_router,
    get_jwt_secret,
    is_dev_mode,
    session_middleware_secret,
)
from flyfun_common.autorouter import create_autorouter_router
from flyfun_common.oauth import create_oauth_router
from flyfun_common.db import (
    SessionLocal,
    ensure_dev_user,
    get_engine,
    init_shared_db,
    register_passive_paths,
    register_scope_paths,
)
from flyfun_common.db.models import UserPreferencesRow

from weatherbrief.api.agent import router as agent_router
from weatherbrief.api.aircraft import router as aircraft_router
from weatherbrief.api.help import router as help_router
from weatherbrief.api.debriefs import router as debriefs_router
from weatherbrief.api.pireps import router as pireps_router
from weatherbrief.api.flights import router as flights_router
from weatherbrief.api.trips import router as trips_router
from weatherbrief.api.notifications import router as notifications_router
from weatherbrief.api.devices import router as devices_router
from weatherbrief.api.packs import live_router, refresh_router, router as packs_router
from weatherbrief.api.preferences import SYNOPTIC_FORECAST_MAP_DEFAULT, router as preferences_router
from weatherbrief.api.profiles import admin_router as profiles_admin_router, router as profiles_router
from weatherbrief.api.admin import router as admin_router, require_admin
from weatherbrief.api.credits import (
    admin_router as cost_config_router,
    report_router as cost_report_router,
    router as credits_router,
    transparency_router,
)
from weatherbrief.api.donations import router as donations_router
from weatherbrief.api.feedback import router as feedback_router
from weatherbrief.analytics.api import router as analytics_router
from weatherbrief.analytics.admin_api import router as analytics_admin_router
from weatherbrief.api.messages import admin_router as messages_admin_router, router as messages_router
from weatherbrief.api.maps import router as maps_router
from weatherbrief.api.climatology import router as climatology_router
from weatherbrief.api.airport_profile import router as airport_profile_router
from weatherbrief.api.hewson_map import router as hewson_map_router
from weatherbrief.api.atmos3d import router as atmos3d_router
from weatherbrief.api.observed import router as observed_router
from weatherbrief.api.synoptic_charts import router as synoptic_charts_router
from weatherbrief.api.data_sources import router as data_sources_router
from weatherbrief.api.nav import router as nav_router
from weatherbrief.api.models import router as models_router
from weatherbrief.api.tokens import router as tokens_router
from weatherbrief.api.account_export import router as account_export_router
from weatherbrief.privacy import mask_email
from weatherbrief.api.usage import mcp_router, router as usage_router
from weatherbrief.api.usage_ingest import router as usage_ingest_router
from flyfun_common.admin_hub import create_hub_router

logger = logging.getLogger(__name__)


# Known connector redirect hosts (subdomains included): the consent page labels other clients as unverified.
OAUTH_TRUSTED_REDIRECT_HOSTS = (
    "claude.ai",
    "chatgpt.com",
    "chat.openai.com",
    "oauth-redirect.googleusercontent.com",
    "oauth-redirect-sandbox.googleusercontent.com",
    "oauth-redirect-test.googleusercontent.com",
)


def _on_delete_user(user_id: str, db):
    """Callback for account deletion: clean up all weatherbrief-specific data."""
    from pathlib import Path
    from weatherbrief.db.models import (
        BriefingRefreshJobRow, BriefingUsageRow, DeviceTokenRow, FeedbackRow,
        FlightBriefingSeenRow, FlightProfileRow, FlightRow, McpToolCallRow, PirepRow,
        UserAircraftRow, UserPlatformDayRow,
    )
    from weatherbrief.storage.flights import _data_dir, _rmtree, safe_path_component

    # Delete artifact files for all user's flights
    for flight in db.query(FlightRow).filter(FlightRow.user_id == user_id).all():
        for pack in flight.packs:
            if pack.artifact_path:
                _rmtree(Path(pack.artifact_path))

    # Remove the entire user packs directory (catches any orphaned files)
    user_pack_dir = _data_dir() / "packs" / safe_path_component(user_id)
    _rmtree(user_pack_dir)

    # Observed-latency rows (#751) carry no FK: the user's deliveries, and
    # the tick rows of their flights, before the flights go.
    from weatherbrief.tasks.live_timing import delete_for_user as delete_live_latency

    delete_live_latency(db, user_id, [
        fid for (fid,) in db.query(FlightRow.id).filter(FlightRow.user_id == user_id).all()
    ])

    # Delete DB rows — FlightRow cascade-deletes BriefingPackRow
    db.query(FlightRow).filter(FlightRow.user_id == user_id).delete(
        synchronize_session=False
    )
    db.query(FlightProfileRow).filter(
        FlightProfileRow.user_id == user_id
    ).delete(synchronize_session=False)
    db.query(BriefingUsageRow).filter(
        BriefingUsageRow.user_id == user_id
    ).delete(synchronize_session=False)
    db.query(McpToolCallRow).filter(
        McpToolCallRow.user_id == user_id
    ).delete(synchronize_session=False)
    db.query(UserPlatformDayRow).filter(
        UserPlatformDayRow.user_id == user_id
    ).delete(synchronize_session=False)
    db.query(FeedbackRow).filter(
        FeedbackRow.user_id == user_id
    ).delete(synchronize_session=False)
    db.query(UserAircraftRow).filter(
        UserAircraftRow.user_id == user_id
    ).delete(synchronize_session=False)
    # Anonymize PIREPs — preserve observation data, remove identity
    db.query(PirepRow).filter(PirepRow.user_id == user_id).update(
        {"user_id": None, "aircraft_id": None}, synchronize_session=False
    )
    # Delete device tokens entirely
    db.query(DeviceTokenRow).filter(
        DeviceTokenRow.user_id == user_id
    ).delete(synchronize_session=False)
    # Delete cross-surface badge/seen state (explicit — the FlightRow bulk
    # delete above doesn't emit per-row ORM cascades).
    db.query(FlightBriefingSeenRow).filter(
        FlightBriefingSeenRow.user_id == user_id
    ).delete(synchronize_session=False)
    # Refresh job history — deliberately not FK'd to flights (the row outlives
    # the flight so a resume can tell "deleted" from "no record"), so the
    # FlightRow bulk delete above doesn't take it with it.
    db.query(BriefingRefreshJobRow).filter(
        BriefingRefreshJobRow.user_id == user_id
    ).delete(synchronize_session=False)
    db.flush()

    logger.info("Deleted weatherbrief data for user %s", user_id)


def _on_new_user(user, request, db):
    """Callback for new user registration: create prefs row + send emails."""
    db.add(UserPreferencesRow(user_id=user.id))
    db.flush()

    try:
        from weatherbrief.notify.admin_email import send_welcome_email

        base_url = str(request.base_url).rstrip("/")
        if not is_dev_mode():
            base_url = base_url.replace("http://", "https://")
        send_welcome_email(user.email, user.display_name, base_url)
    except Exception:
        logger.warning("Failed to send welcome email for new user %s", mask_email(user.email), exc_info=True)


def _on_signup_refused(refusal, db):
    """Callback when flyfun-common's signup limits refuse a new account (#1065).

    flyfun-common calls this inside the sign-in request, just before the
    429/400. The SMTP send runs on a daemon thread so a slow or failing mail
    server never delays or breaks that response; ``refusal`` is plain data,
    safe to hand to another thread. One thread per call is bounded only
    because flyfun-common calls this at most once per IP / domain per 24 h
    (``signup_guard._first_refusal_today``); revisit if that throttle moves.
    """
    import threading

    from weatherbrief.notify.admin_email import send_signup_refused_alert

    def _send():
        try:
            send_signup_refused_alert(refusal)
        except Exception:
            logger.warning("Signup-refused alert failed", exc_info=True)

    threading.Thread(target=_send, name="signup-refused-alert", daemon=True).start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup/shutdown lifecycle."""
    # Before any background task or request thread: euro_aip's first imports
    # deadlock when two threads race them on a cold process (#680).
    from weatherbrief.euro_aip_imports import warm_euro_aip_imports

    warm_euro_aip_imports()

    env = os.environ.get("ENVIRONMENT")
    engine = get_engine()

    if env == "development":
        # Import app models to register them on Base before create_all
        import weatherbrief.db.models  # noqa: F401
        init_shared_db(engine)
        logger.info("Dev mode: tables created")

    if is_dev_mode():
        with SessionLocal() as session:
            ensure_dev_user(session)
            # Ensure a default cost config exists
            from weatherbrief.api.credits import get_active_cost_config
            from weatherbrief.costs import DEFAULT_CONFIG
            from weatherbrief.db.models import CostConfigRow

            if not get_active_cost_config(session):
                session.add(CostConfigRow(config_json=DEFAULT_CONFIG.to_json()))
                session.commit()
                logger.info("Seeded default cost config")
        logger.info("Dev user ensured")

    scheduler_task = None
    if os.environ.get("DISABLE_SCHEDULER") != "1":
        from weatherbrief.scheduler import run_scheduler_loop

        scheduler_task = asyncio.create_task(run_scheduler_loop(app.state))

    # Reconcile refreshes that were in flight when the previous process died
    # (issue #499). One-shot, not a loop: any non-terminal job row at boot is
    # by definition an orphan (single uvicorn worker), and rows created after
    # boot belong to this process.
    refresh_resume_task = None
    if os.environ.get("DISABLE_REFRESH_RESUME") != "1":
        from weatherbrief.tasks.refresh_resume import run_refresh_resume

        refresh_resume_task = asyncio.create_task(run_refresh_resume(app.state))

    # Sibling pass for trip refreshes (#602). The leg-level resume above knows
    # nothing about trips, so a chain killed mid-flight would leave its
    # remaining legs unrun and its coalesced notification stranded. Same gate:
    # any trip with an open run at boot is by definition an orphan.
    trip_resume_task = None
    if os.environ.get("DISABLE_REFRESH_RESUME") != "1":
        from weatherbrief.api.trip_refresh import run_trip_refresh_resume

        trip_resume_task = asyncio.create_task(run_trip_refresh_resume(app.state))

    retention_task = None
    if os.environ.get("DISABLE_RETENTION") != "1":
        from weatherbrief.scheduler import run_retention_loop

        retention_task = asyncio.create_task(run_retention_loop(app.state))

    verification_task = None
    if os.environ.get("DISABLE_VERIFICATION") != "1":
        from weatherbrief.scheduler import run_verification_loop

        verification_task = asyncio.create_task(run_verification_loop(app.state))

    digest_task = None
    if os.environ.get("DISABLE_DIGEST") != "1":
        from weatherbrief.scheduler import run_digest_loop

        digest_task = asyncio.create_task(run_digest_loop(app.state))

    # Production only: a dev machine has no Caddy, so no alert file.
    edge_alert_task = None
    if os.environ.get("DISABLE_EDGE_ALERTS") != "1" and not is_dev_mode():
        from weatherbrief.scheduler import run_edge_alert_loop

        edge_alert_task = asyncio.create_task(run_edge_alert_loop(app.state))

    metar_ingest_task = None
    if os.environ.get("DISABLE_METAR_INGEST", "").strip() not in ("1", "true"):
        from weatherbrief.scheduler import run_metar_ingest_loop

        metar_ingest_task = asyncio.create_task(
            run_metar_ingest_loop(app.state)
        )

    forecast_fetch_task = None
    if os.environ.get("DISABLE_FORECAST_FETCH") not in ("1", "true"):
        from weatherbrief.scheduler import run_forecast_fetch_loop

        forecast_fetch_task = asyncio.create_task(
            run_forecast_fetch_loop(app.state)
        )

    standalone_task = None
    if os.environ.get("DISABLE_STANDALONE_VERIFICATION") not in ("1", "true"):
        from weatherbrief.scheduler import run_standalone_verification_loop

        standalone_task = asyncio.create_task(
            run_standalone_verification_loop(app.state)
        )

    ecmwf_watcher_task = None
    if os.environ.get("DISABLE_ECMWF_WATCHER") != "1":
        from weatherbrief.fetch.grib.ecmwf_fetch import ecmwf_grib_dir

        ecmwf_dir = ecmwf_grib_dir()
        if ecmwf_dir.exists():
            from weatherbrief.scheduler import run_ecmwf_watcher_loop

            ecmwf_watcher_task = asyncio.create_task(
                run_ecmwf_watcher_loop(app.state)
            )
        else:
            logger.info("ECMWF watcher skipped — %s does not exist", ecmwf_dir)

    hewson_precompute_task = None
    if os.environ.get("DISABLE_HEWSON_PRECOMPUTE", "").strip() not in ("1", "true"):
        from weatherbrief.scheduler import run_hewson_precompute_loop

        hewson_precompute_task = asyncio.create_task(
            run_hewson_precompute_loop(app.state)
        )

    atmos3d_ingest_task = None
    if os.environ.get("DISABLE_ATMOS3D_INGEST", "").strip() not in ("1", "true"):
        from weatherbrief.scheduler import run_atmos3d_ingest_loop

        atmos3d_ingest_task = asyncio.create_task(run_atmos3d_ingest_loop(app.state))

    chart_collect_task = None
    # On by default in prod, off in dev (#1116): WB_CHART_COLLECT.
    from weatherbrief.tasks.chart_collect import collect_enabled as chart_collect_enabled

    if chart_collect_enabled():
        from weatherbrief.scheduler import run_chart_collect_loop

        chart_collect_task = asyncio.create_task(run_chart_collect_loop(app.state))

    observed_collect_task = None
    # Opt-in: the observed-frame collector needs EUMETSAT credentials and a
    # few hundred MB of frame storage, so a deployment turns it on explicitly
    # rather than inheriting it (#574).
    from weatherbrief.observed.collect import observed_enabled

    if observed_enabled():
        from weatherbrief.scheduler import run_observed_collect_loop

        observed_collect_task = asyncio.create_task(
            run_observed_collect_loop(app.state)
        )

    cells_ingest_task = None
    # Opt-in like the collector: the cell overlay is pushed by a home compute
    # node, so only a deployment that has one ingests (#656).
    from weatherbrief.observed.cells_display import cells_ingest_enabled

    if cells_ingest_enabled():
        from weatherbrief.scheduler import run_cells_ingest_loop

        cells_ingest_task = asyncio.create_task(run_cells_ingest_loop(app.state))

    freshness_task = None
    if os.environ.get("DISABLE_FRESHNESS_LOOP", "").strip() not in ("1", "true"):
        from weatherbrief.scheduler import run_freshness_loop

        freshness_task = asyncio.create_task(run_freshness_loop(app.state))

    analytics_rollup_task = None
    analytics_digest_task = None
    if os.environ.get("DISABLE_ANALYTICS_ROLLUP", "").strip() not in ("1", "true"):
        from weatherbrief.scheduler import (
            run_analytics_digest_loop,
            run_analytics_rollup_loop,
        )

        analytics_rollup_task = asyncio.create_task(
            run_analytics_rollup_loop(app.state)
        )
        analytics_digest_task = asyncio.create_task(
            run_analytics_digest_loop(app.state)
        )

    usage_push_task = None
    # Opt-in: a dev server reports its own usage to prod (#922) only when
    # WB_USAGE_PUSH_URL / WB_USAGE_PUSH_TOKEN are set; never on prod itself.
    from weatherbrief.node_usage import push_config

    if push_config() is not None:
        from weatherbrief.scheduler import run_usage_push_loop

        usage_push_task = asyncio.create_task(run_usage_push_loop(app.state))

    grib_precache_task = None
    # Default off in dev so local devs don't pull ~38 GB on startup; on in prod.
    _precache_default = "false" if is_dev_mode() else "true"
    _precache_enabled = os.environ.get(
        "WB_GRIB_PRECACHE_ENABLED", _precache_default,
    ).strip().lower() in ("1", "true", "yes")
    if _precache_enabled:
        from weatherbrief.scheduler import run_grib_precache_loop

        grib_precache_task = asyncio.create_task(
            run_grib_precache_loop(app.state)
        )

    yield

    for task in (scheduler_task, refresh_resume_task, trip_resume_task,
                 retention_task,
                 verification_task,
                 digest_task, edge_alert_task, metar_ingest_task, forecast_fetch_task,
                 standalone_task, ecmwf_watcher_task,
                 hewson_precompute_task, atmos3d_ingest_task,
                 chart_collect_task,
                 observed_collect_task,
                 cells_ingest_task,
                 freshness_task,
                 analytics_rollup_task, analytics_digest_task,
                 usage_push_task, grib_precache_task):
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    # Tear down the GRIB decode worker pool (if it was started). Worker
    # processes hold ECCODES file handles and ~270 MB RSS each — leaking
    # them on uvicorn reload would accumulate fast. Run via to_thread so
    # the synchronous pool.shutdown(wait=True) doesn't block the event loop.
    # drain_dispatcher=True also releases any caller blocked on a pending /
    # in-flight decode so they fail fast rather than hang on a vanishing pool.
    from weatherbrief.fetch.grib import shutdown_decode_pool
    await asyncio.to_thread(lambda: shutdown_decode_pool(drain_dispatcher=True))


class _RevalidatingStaticFiles(StaticFiles):
    """Static mount that makes browsers revalidate every file on use.

    Bundles are served at stable names (``/dist/maps.js``), so without a
    ``Cache-Control`` header browsers fall back to heuristic freshness (a
    fraction of the file's age) and keep running the previous deploy's JS for
    hours — e.g. a ``?tab=historical`` link landing on the forecast tab because
    the cached bundle predates that tab. ``no-cache`` still caches; it just
    forces an ETag check, which Starlette answers with a cheap 304.
    """

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers.setdefault("Cache-Control", "no-cache")
        return response


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    load_env()

    # Ensure app-level loggers (scheduler, pipeline, etc.) are visible
    logging.basicConfig(level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s")

    # Disable interactive API docs in production to reduce attack surface
    docs_kwargs = {}
    if not is_dev_mode():
        docs_kwargs = {"docs_url": None, "redoc_url": None, "openapi_url": None}

    app = FastAPI(
        title="WeatherBrief API",
        description="Aviation weather briefing API",
        version="0.1.0",
        lifespan=lifespan,
        **docs_kwargs,
    )

    app.state.db_path = os.environ.get("AIRPORTS_DB", "")

    # SessionMiddleware required by authlib for OAuth CSRF state
    # Apple OAuth uses response_mode=form_post (cross-origin POST),
    # so SameSite must be "none" + https_only for the cookie to survive.
    app.add_middleware(
        SessionMiddleware,
        secret_key=session_middleware_secret(),  # its own key, never JWT_SECRET itself
        same_site="none",
        https_only=not is_dev_mode(),
    )

    # Rolling JWT cookie — refreshes flyfun_auth when it drops below the
    # refresh threshold so active users stay logged in up to the hard cap.
    app.add_middleware(SlidingSessionMiddleware)
    # Outside SlidingSession so it sees the scope's "session authenticated"
    # mark after the response: per-user ios/android/web days (#879).
    from weatherbrief.api.platform_usage import PlatformUsageMiddleware

    app.add_middleware(PlatformUsageMiddleware)

    # Cookie-authenticated POST/PUT/PATCH/DELETE from another origin: 403. A
    # sibling site that must post with the cookie goes in ALLOWED_ORIGINS.
    # It reads the raw Cookie header, so its position among the session
    # middlewares doesn't change what it sees; it sits inside CORS so preflights and CORS headers are unaffected.
    # Bearer clients (iOS, Android, MCP) send no cookie and are never checked.
    # The OAuth provider callbacks (Apple's form_post comes from
    # appleid.apple.com) are exempt.
    app.add_middleware(
        OriginCheckMiddleware,
        exempt_paths=("/auth/callback",),
    )

    if is_dev_mode():
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    else:
        # Production: permit browser-based MCP/OAuth flows from Claude clients
        # only (claude.ai / claude.com and their subdomains). Scoped — never a
        # wildcard in prod — so untrusted origins can't make credentialed
        # cross-origin reads. Auth (OAuth bearer token) remains the real guard;
        # this just unblocks the browser side of the connector handshake.
        app.add_middleware(
            CORSMiddleware,
            allow_origin_regex=r"https://([a-z0-9-]+\.)*(claude\.ai|claude\.com)",
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    # Log Pydantic request-validation failures so 422s are diagnosable.
    # FastAPI's default returns the detail to the client but logs nothing;
    # that left iOS create-flight failures (and other 422s) opaque server-side.
    from fastapi.encoders import jsonable_encoder
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse
    from starlette.exceptions import HTTPException as StarletteHTTPException

    _validation_logger = logging.getLogger("weatherbrief.api.validation")

    # Request bodies carry both credentials (autorouter_password on
    # PUT /api/user/preferences) AND ordinary PII (route/waypoints/departure/tail
    # on flight create). Rather than guess which keys are sensitive, log only the
    # *shape* of the failure — field locations + error types + the body's
    # top-level key names — and never any field value or the raw body.
    def _safe_errors(errors):
        out = []
        for err in errors:
            out.append(
                {
                    "loc": "/".join(str(p) for p in err.get("loc", ())),
                    "type": err.get("type"),
                    "msg": err.get("msg"),
                }
            )
        return out

    def _body_key_summary(body):
        # Key names are not sensitive; values are. Surface only the keys so a
        # malformed request is still debuggable without logging its contents.
        if isinstance(body, dict):
            return sorted(str(k) for k in body.keys())
        if body is None:
            return None
        return "<non-json body>"

    @app.exception_handler(RequestValidationError)
    async def _log_validation_error(request: Request, exc: RequestValidationError):
        try:
            logged_errors = _safe_errors(exc.errors())
        except Exception:
            logged_errors = None
        try:
            body_keys = _body_key_summary(exc.body)
        except Exception:
            body_keys = None
        _validation_logger.warning(
            "422 validation error path=%s method=%s errors=%s body_keys=%s",
            request.url.path,
            request.method,
            logged_errors,
            body_keys,
        )
        # Use jsonable_encoder — pydantic v2 puts the raw exception object
        # in ctx.error for custom validators (``raise ValueError(...)``),
        # which the default json encoder can't serialise. Without this
        # the response serialisation throws and Starlette turns it into
        # a 500, which is exactly what this handler exists to prevent.
        # Same for a NaN / Infinity echoed back as ``input`` (a field with
        # ``allow_inf_nan=False``): not valid JSON, so sent as a string.
        errors = [
            {**e, "input": str(e["input"])}
            if isinstance(e.get("input"), float) and not math.isfinite(e["input"]) else e
            for e in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={"detail": jsonable_encoder(errors)},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _log_http_exception(request: Request, exc: StarletteHTTPException):
        # Surface 422s raised inside endpoint bodies (e.g. waypoint resolver
        # rejections in flights.create_flight) so they show up alongside the
        # Pydantic validation log line above. Other status codes pass through
        # silently to keep the noise floor down.
        if exc.status_code == 422:
            _validation_logger.warning(
                "422 endpoint error path=%s method=%s detail=%r",
                request.url.path,
                request.method,
                exc.detail,
            )
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=getattr(exc, "headers", None),
        )

    # Weather-specific /auth/me (adds is_admin, setup_completed) — must be
    # registered BEFORE common's auth router so it takes priority.
    from fastapi import Depends
    from flyfun_common.db import current_user_id, get_db as _get_db
    from flyfun_common.db.models import UserRow as _UserRow
    from fastapi import HTTPException as _HTTPException

    @app.get("/auth/me", tags=["auth"])
    def get_me(
        user_id: str = Depends(current_user_id),
        db=Depends(_get_db, scope="function"),
    ):
        from weatherbrief.notify.admin_email import is_admin_email
        from weatherbrief.eval_workbench.config import eval_workbench_enabled

        import json as _json

        user = db.get(_UserRow, user_id)
        if not user:
            raise _HTTPException(status_code=401, detail="User not found")
        prefs = db.get(UserPreferencesRow, user_id)
        # Surface a few display prefs so pages can configure themselves without
        # a second round-trip to /user/preferences: the synoptic-map opt-in
        # (maps tab visibility) and the display-units region (visibility m vs SM).
        prefs_data: dict = {}
        if prefs and prefs.app_prefs_json:
            try:
                prefs_data = _json.loads(prefs.app_prefs_json)
            except _json.JSONDecodeError:
                prefs_data = {}
        synoptic_enabled = bool(prefs_data.get("synoptic_forecast_map_enabled", SYNOPTIC_FORECAST_MAP_DEFAULT))
        _ur = prefs_data.get("units_region")
        units_region = _ur if _ur in ("auto", "europe", "us") else "auto"
        return {
            "id": user.id,
            "email": user.email,
            "name": user.display_name,
            "approved": user.approved,
            "is_admin": is_dev_mode() or is_admin_email(user.email),
            "setup_completed": prefs.setup_completed if prefs else False,
            "synoptic_forecast_map_enabled": synoptic_enabled,
            "units_region": units_region,
            # Dev-only golden-labelling workbench: never set in prod, so the
            # Settings link stays hidden there even for admins.
            "eval_workbench_enabled": eval_workbench_enabled(),
        }

    # Auth router from flyfun-common (with weather-specific on_new_user callback)
    from weatherbrief.notify.magic_link_email import send_magic_link_email
    auth_router = create_auth_router(
        on_new_user=_on_new_user,
        on_delete_user=_on_delete_user,
        send_magic_link_email=send_magic_link_email,
        on_signup_refused=_on_signup_refused,
    )
    app.include_router(create_autorouter_router())
    # The consent screen shows exactly the permissions of the requested scope
    # (scope-derived in flyfun-common). "mcp" is full account access used by the
    # MCP connector (mcp.flyfun.aero) and is intentionally NOT advertised in the
    # weather.flyfun.aero discovery doc — third-party apps use "flights:read".
    # No default_scope: an omitted scope is rejected, never silently granted.
    app.include_router(
        create_oauth_router(
            # Unauthenticated MCP/OAuth users land on the standard login chooser
            # (Google + Apple + email magic-link) instead of jumping straight into
            # Google. The authorize endpoint stashes the resume URL in the
            # ``oauth_next`` session key, so any provider the user picks resumes
            # the flow — no ``?next=`` propagation needed here.
            login_path="/login.html",
            trusted_redirect_hosts=OAUTH_TRUSTED_REDIRECT_HOSTS,
            scopes={
                "flights:read": [
                    "View your flight list",
                    "Export individual flight details",
                ],
                "mcp": [
                    "View your flights and briefings",
                    "Create, modify and delete flights and request briefings",
                    "View airport weather forecasts",
                    "Change your account settings",
                ],
            },
        )
    )
    app.include_router(auth_router)

    # Dev-only endpoint: issue a JWT for the dev user without OAuth
    if is_dev_mode():
        from flyfun_common.auth import create_token
        from flyfun_common.db import DEV_USER_ID

        @app.get("/auth/dev-token")
        def dev_token():
            token = create_token(DEV_USER_ID, "dev@localhost", "Dev User", get_jwt_secret())
            return {"token": token}

    app.include_router(aircraft_router, prefix="/api")
    app.include_router(debriefs_router, prefix="/api")
    app.include_router(pireps_router, prefix="/api")
    # Registered before flights_router so the literal /flights/badge route wins
    # over the /flights/{flight_id} catch-all.
    app.include_router(notifications_router, prefix="/api")
    app.include_router(flights_router, prefix="/api")
    app.include_router(trips_router, prefix="/api")
    app.include_router(devices_router, prefix="/api")
    app.include_router(packs_router, prefix="/api")
    app.include_router(preferences_router, prefix="/api")
    app.include_router(account_export_router, prefix="/api")
    app.include_router(profiles_router, prefix="/api")
    app.include_router(profiles_admin_router, prefix="/api")
    app.include_router(usage_router, prefix="/api")
    app.include_router(mcp_router, prefix="/api")
    app.include_router(usage_ingest_router, prefix="/api")
    app.include_router(credits_router, prefix="/api")
    app.include_router(admin_router, prefix="/api")
    app.include_router(cost_config_router, prefix="/api")
    app.include_router(cost_report_router, prefix="/api")
    app.include_router(feedback_router, prefix="/api")
    app.include_router(analytics_router, prefix="/api")
    app.include_router(analytics_admin_router, prefix="/api")
    app.include_router(messages_router, prefix="/api")
    app.include_router(messages_admin_router, prefix="/api")
    app.include_router(maps_router, prefix="/api")
    app.include_router(climatology_router, prefix="/api")
    app.include_router(airport_profile_router, prefix="/api")
    app.include_router(hewson_map_router, prefix="/api")
    app.include_router(atmos3d_router, prefix="/api")
    app.include_router(synoptic_charts_router, prefix="/api")
    app.include_router(observed_router, prefix="/api")
    app.include_router(tokens_router, prefix="/api")
    app.include_router(models_router, prefix="/api")
    app.include_router(help_router, prefix="/api")
    app.include_router(data_sources_router, prefix="/api")
    app.include_router(nav_router, prefix="/api")
    app.include_router(refresh_router, prefix="/api")
    app.include_router(live_router, prefix="/api")
    app.include_router(transparency_router, prefix="/api")
    app.include_router(donations_router, prefix="/api")

    # ChatGPT Custom GPT / OpenAPI front-door. Mounted at its OWN /agent/v1
    # prefix (not /api) and served with an isolated OpenAPI schema below, so the
    # tiny 7-operation contract pasted into the Custom GPT builder is decoupled
    # from the app's large internal API surface. Auth reuses the existing OAuth
    # "mcp" scope (broad-scope/unscoped tokens are unaffected by scope gating).
    app.include_router(agent_router)

    @app.get("/agent/v1/openapi.json", include_in_schema=False)
    def agent_openapi():
        """Isolated OpenAPI schema for the Custom GPT Action.

        Only the ``/agent/v1`` operations, plus the OAuth2 authorization-code
        security scheme pointing at weather.flyfun.aero. This is the document a
        Custom GPT imports; the GPT then needs a pre-provisioned OAuth client
        (client_id + secret) whose redirect_uri allowlists the GPT's
        ``/aip/g-<id>/oauth/callback``.
        """
        from fastapi.openapi.utils import get_openapi

        schema = get_openapi(
            title="FlyFun Weather — Pilot Briefing Tools",
            version="1.0.0",
            description=(
                "Aviation weather briefing tools for GA flight planning in Europe: "
                "multi-model forecasts, route advisories, AI weather digests, and "
                "METAR/TAF observations for ~620 European airports. Briefing "
                "generation takes ~2 minutes; if a briefing is 'processing', tell "
                "the user and check again shortly. When the user questions or "
                "doubts an advisory, call getAdvisoryDetail (and getDigestContext "
                "for the deepest context) before answering — the cross-check is "
                "context for discussion, never a downgrade signal. For diversion "
                "questions call getAlternates: these are weather-improvement "
                "candidates, NOT operational alternates — verify with airport/AIP "
                "data before recommending one. On flight day getBriefing's 'live' "
                "block holds the newest METAR/SIGMETs and significant changes "
                "since the briefing: lead with its alert-tier changes and say the "
                "digest was written before them (live annotates, never re-grades)."
            ),
            routes=agent_router.routes,
        )
        weather_base = os.getenv("WEATHER_BASE_URL", "https://weather.flyfun.aero")
        schema["servers"] = [{"url": weather_base}]
        schema.setdefault("components", {})["securitySchemes"] = {
            "oauth2": {
                "type": "oauth2",
                "flows": {
                    "authorizationCode": {
                        "authorizationUrl": f"{weather_base}/oauth/authorize",
                        "tokenUrl": f"{weather_base}/oauth/token",
                        "scopes": {
                            "mcp": "Full access to your flights, briefings, and account settings",
                        },
                    },
                },
            },
        }
        schema["security"] = [{"oauth2": ["mcp"]}]
        return schema

    # OAuth least-privilege: a token granted only the "flights:read" scope may
    # reach ONLY these two read endpoints; anything else is 403 insufficient_scope.
    # Unscoped tokens (cookie/manual/legacy) and broad scopes (mcp) are unaffected.
    register_scope_paths(
        "flights:read",
        [
            ("GET", r"/api/flights"),
            ("GET", r"/api/flights/[^/]+/export"),
        ],
    )

    # Not a visit: the app syncs its badge from a silent push in the background
    # (flyfun-common's users.last_seen_at would otherwise count it, #873).
    register_passive_paths([("GET", r"/api/flights/badge")])

    hub_router = create_hub_router(
        require_admin=require_admin,
        app_registry={
            "flyfun-weather": "/user-costs.html?user={user_id}",
            "flyfun-maps": None,
            "flyfun-forms": None,
        },
    )
    app.include_router(hub_router, prefix="/api/admin")

    # Dev-only golden-labeling workbench (#254). Mounted ONLY when
    # WEATHERBRIEF_EVAL_WORKBENCH is set — never in production. The router is
    # lazily imported so its module isn't even loaded when the flag is off.
    from weatherbrief.eval_workbench.config import eval_workbench_enabled

    if eval_workbench_enabled():
        from weatherbrief.api.eval_workbench import router as eval_workbench_router

        app.include_router(eval_workbench_router, prefix="/api")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    # Short share-link redirect: /s/{code} → /briefing.html?flight=<id>.
    # Always lands on the briefing page (that's the artifact pilots
    # actually want to see); the briefing page auto-loads the latest
    # pack when no ``pack`` query is supplied. Registered before the
    # static-file mount below so it takes precedence over the catch-all.
    # Unauthenticated — auth is enforced on the destination page (the
    # redirect itself only resolves the code to an ID, which is no more
    # sensitive than the long ID URL).
    from urllib.parse import urlencode

    from weatherbrief.storage.flights import (
        SHARE_CODE_RE,
        lookup_flight_id_by_share_code,
    )
    from flyfun_common.db import get_db as _get_db_for_share

    @app.get("/s/{code}")
    def share_redirect(
        code: str, request: Request, db=Depends(_get_db_for_share, scope="function"),
    ):
        # Reject obviously-bogus codes before hitting the DB so log spam
        # from random scanners doesn't blow up the index.
        if not SHARE_CODE_RE.match(code):
            raise _HTTPException(status_code=404, detail="Unknown share link")
        flight_id = lookup_flight_id_by_share_code(db, code)
        if flight_id is None:
            raise _HTTPException(status_code=404, detail="Unknown share link")
        # Forward the ``pack`` query param (and only that one) so a
        # share link to a specific briefing pack still lands on the
        # right pack after the redirect. Other params are dropped to
        # keep the redirect surface tight.
        params: dict[str, str] = {"flight": flight_id}
        pack = request.query_params.get("pack")
        if pack:
            params["pack"] = pack
        return RedirectResponse(
            f"/briefing.html?{urlencode(params)}", status_code=302,
        )

    # Short trip share-link redirect: /t/{code} → /trip.html?id=<trip_id>.
    # The sibling of /s/{code} above and unauthenticated for the same reason:
    # it only resolves a code to an id. Whether the trip may actually be *read*
    # is decided on the destination — a trip is readable by a non-owner exactly
    # when every one of its legs is (storage/trips.py::is_shareable), so this
    # route introduces no access of its own.
    from weatherbrief.storage.trips import lookup_trip_id_by_share_code

    @app.get("/t/{code}")
    def trip_share_redirect(
        code: str, db=Depends(_get_db_for_share, scope="function"),
    ):
        if not SHARE_CODE_RE.match(code):
            raise _HTTPException(status_code=404, detail="Unknown share link")
        trip_id = lookup_trip_id_by_share_code(db, code)
        if trip_id is None:
            raise _HTTPException(status_code=404, detail="Unknown share link")
        return RedirectResponse(
            f"/trip.html?{urlencode({'id': trip_id})}", status_code=302,
        )

    # Clean, shareable deep link to the "What's New" tab of the help page.
    # The help page is a single client-rendered document with tabs selected
    # via ``?tab=``; copying the address bar from the tab yields a bare
    # ``/help.html``. This redirect gives a stable URL to hand out instead.
    @app.get("/whats-new")
    def whats_new_redirect():
        return RedirectResponse("/help.html?tab=whats-new", status_code=302)

    # Mount static files for web UI (if directory exists)
    web_dir = Path(__file__).resolve().parent.parent.parent.parent / "web"
    if web_dir.exists():
        # Extensionless shortcut URLs: ``/maps`` → 302 → ``/maps.html`` for
        # every page in web/. The StaticFiles mount below only maps directories
        # to index.html (``html=True``); a bare ``/maps`` would otherwise 404.
        # ``.html`` stays canonical (internal nav links and the Apple AASA
        # paths still use it) — these are additive convenience aliases.
        #
        # Registered as explicit per-stem routes rather than a ``/{page}``
        # catch-all on purpose: a path param would also swallow ``/favicon.ico``,
        # ``/login.html`` etc. and shadow the static mount. Single-segment app
        # routes (``/health``, ``/whats-new``) are declared above and so take
        # precedence over these. Query strings are forwarded verbatim so
        # ``/maps?...`` keeps its params through the redirect.
        def _make_page_redirect(stem: str):
            target = f"/{stem}.html"

            def _redirect(request: Request):
                query = request.url.query
                return RedirectResponse(
                    f"{target}?{query}" if query else target,
                    status_code=302,
                )

            return _redirect

        for _html_path in sorted(web_dir.glob("*.html")):
            _stem = _html_path.stem
            if _stem == "index":
                continue  # already served at "/" by the html=True mount
            app.add_api_route(
                f"/{_stem}",
                _make_page_redirect(_stem),
                methods=["GET"],
                include_in_schema=False,
            )

        app.mount("/", _RevalidatingStaticFiles(directory=str(web_dir), html=True), name="web")

    return app


app = create_app()
