"""Shared test fixtures."""

from __future__ import annotations

import os
from datetime import datetime, timezone

import dotenv
import pytest

# create_app() and several CLIs call load_dotenv(), which copies the developer's
# whole .env (DATA_DIR, EVAL_CORPUS_DIR, API keys) into os.environ for the rest
# of the process. What a test then sees depended on whether an earlier test in
# the same process had built the app — order-dependent locally, random under
# xdist, and never what CI (no .env) sees. Neutralised before anything imports
# weatherbrief, so every `from dotenv import load_dotenv` binds the no-op.
dotenv.load_dotenv = lambda *args, **kwargs: False
# flyfun-common >= 0.6.20 refuses to guess it; tests of production set their own.
os.environ.setdefault("ENVIRONMENT", "development")
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool


@pytest.fixture(autouse=True)
def _clean_env_leaks(monkeypatch):
    """Prevent load_dotenv() side-effects from leaking between test modules."""
    monkeypatch.delenv("OPENMETEO_API_KEY", raising=False)
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    # #697: the live tick generates its Observed highlight whenever a key is
    # present, so without this a developer with ANTHROPIC_API_KEY exported
    # would have the suite call Anthropic — and be billed for it. Tests that
    # want the path set the key themselves.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    # #705: ICON-EU blobs convert to zarr on write in the decode pool. Prefetch
    # tests cache placeholder bytes, which would otherwise spawn a real pool
    # just to refuse them. tests/test_icon_zarr.py turns it back on.
    monkeypatch.setenv("WB_ICON_ZARR", "0")
    # #922: a developer's usage-push config would start a push loop in every
    # create_app() and post the suite's rows to prod.
    monkeypatch.delenv("WB_USAGE_PUSH_URL", raising=False)
    monkeypatch.delenv("WB_USAGE_PUSH_TOKEN", raising=False)


_LOOPBACK = {"127.0.0.1", "::1", "localhost", "testserver"}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch, request):
    """Refuse every non-loopback TCP connect and DNS lookup.

    Pipeline/refresh paths fetch best-effort extras (model-status probes,
    DWD / Met Office / Météo-France charts, FX rates) and swallow the failure,
    so a test that forgets to stub one still passes — after a real download,
    making the suite slow, network-dependent and timing-flaky. Failing fast
    here surfaces the leak as a clear error instead. Unix sockets (process
    pools, multiprocessing) are untouched. A test that genuinely needs the
    network opts out with ``@pytest.mark.network``.
    """
    if request.node.get_closest_marker("network"):
        return
    import socket

    real_connect = socket.socket.connect
    real_getaddrinfo = socket.getaddrinfo

    def _guarded_connect(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in _LOOPBACK:
            raise ConnectionRefusedError(f"test tried to reach {address!r}: network is blocked in tests")
        return real_connect(sock, address)

    def _guarded_getaddrinfo(host, *args, **kwargs):
        if host is not None and host not in _LOOPBACK:
            raise socket.gaierror(f"test tried to resolve {host!r}: network is blocked in tests")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.setattr(socket, "getaddrinfo", _guarded_getaddrinfo)
    # The refresh path's model-status probe retries a failed fetch after 5 s
    # then 10 s; against the blocked network that is 15 s of sleep per model.
    monkeypatch.setattr("weatherbrief.fetch.model_status._META_RETRY_BACKOFF", [0, 0])
    # GRIB downloads retry a failed GET after 1 s then 2 s (http_retry).
    monkeypatch.setattr("weatherbrief.fetch.grib.http_retry.BACKOFF_S", (0.0, 0.0))


@pytest.fixture(autouse=True)
def _reset_procedure_coverage_cache():
    """Clear the per-process procedure-coverage memo between tests.

    It is keyed on ``db_path`` and virtually every test passes the same
    ``"nav.db"`` string while patching a DIFFERENT fake model behind it, so a
    stale entry would silently decide another test's coverage question and make
    outcomes depend on file ordering.
    """
    from weatherbrief.airports import _procedure_coverage_countries

    _procedure_coverage_countries.cache_clear()
    yield
    _procedure_coverage_countries.cache_clear()


@pytest.fixture(autouse=True)
def _reset_usage_limits():
    """Fresh in-memory limiters and LLM-budget state for every test.

    The limiters are module-level and keyed by user, and nearly every test is
    the same dev user, so counts would otherwise carry across tests in a
    worker and trip limits in unrelated tests depending on ordering.
    """
    from weatherbrief.api.limits import _reset_llm_budget_state
    from weatherbrief.api.throttle import reset_all_limiters

    reset_all_limiters()
    _reset_llm_budget_state()
    yield
    reset_all_limiters()
    _reset_llm_budget_state()


# Env vars create_app() only copies into app.state, re-applied per hand-out, plus
# pytest's own per-test marker — everything else is part of the cache key.
_PER_TEST_ENV = {"DATA_DIR", "AIRPORTS_DB", "PYTEST_CURRENT_TEST"}
_APP_CACHE: dict = {}


@pytest.fixture(autouse=True)
def _reuse_built_app(request, monkeypatch):
    """Hand test modules a cached app instead of rebuilding it per test.

    ``create_app()`` costs 0.1-0.3 s (FastAPI building ~1500 route dependants)
    and ~950 tests call it, nearly all in the same configuration. The cache key
    is the whole environment minus ``_PER_TEST_ENV``, so a test that sets
    anything create_app might read gets its own build — a new construction-time
    env read can cost an extra build, never a stale app. On hand-out the app is
    reset to how create_app left it: overrides cleared, ``app.state`` restored
    and AIRPORTS_DB applied as create_app does (DATA_DIR needs nothing: every
    reader resolves it per call through ``weatherbrief.paths.data_dir``). A test that asks for
    two apps (owner + friend) gets two distinct instances.

    Patches the test module's own ``create_app`` binding, so it covers modules
    that ``from weatherbrief.api.app import create_app``; opt out with
    ``@pytest.mark.fresh_app`` (e.g. to monkeypatch something create_app
    captures at construction).
    """
    import sys

    app_module = sys.modules.get("weatherbrief.api.app")
    if (
        app_module is None
        or getattr(request.module, "create_app", None) is not app_module.create_app
        or request.node.get_closest_marker("fresh_app")
    ):
        return
    real_create_app = app_module.create_app
    handed_out: dict = {}

    def _cached_create_app():
        env_key = frozenset((k, v) for k, v in os.environ.items() if k not in _PER_TEST_ENV)
        slot = handed_out.get(env_key, 0)
        handed_out[env_key] = slot + 1
        entry = _APP_CACHE.get((env_key, slot))
        if entry is None:
            app = real_create_app()
            entry = _APP_CACHE[(env_key, slot)] = (app, dict(app.state._state))
        app, built_state = entry
        app.dependency_overrides.clear()
        app.state._state.clear()
        app.state._state.update(built_state)
        app.state.db_path = os.environ.get("AIRPORTS_DB", "")
        return app

    monkeypatch.setattr(request.module, "create_app", _cached_create_app)


@pytest.fixture(scope="session", autouse=True)
def _drain_module_executors_at_session_end():
    """Drain module-level executors at session end so background threads
    don't dump tracebacks after pytest's summary line.

    Why: ``api.packs._refresh_executor`` (a ThreadPoolExecutor) and the
    GRIB ``_DECODE_POOL`` (a ProcessPoolExecutor) are module-level and
    outlive any individual test that submitted work. When pytest's
    per-test SQLite engine is torn down before those threads finish,
    they hit ``UnboundExecutionError`` and spam stderr — burying the
    pytest summary under stack traces and making it look like the run
    failed or hung. Draining at session end keeps stdout clean.
    """
    yield
    import sys

    # Only drain what the session actually imported: importing api.packs here
    # just to shut down an executor nobody started cost ~1.3 s per small run.
    packs = sys.modules.get("weatherbrief.api.packs")
    if packs is not None:
        try:
            packs._refresh_executor.shutdown(wait=True, cancel_futures=True)
        except Exception:
            pass
    grib = sys.modules.get("weatherbrief.fetch.grib")
    if grib is not None:
        try:
            grib.shutdown_decode_pool()
        except Exception:
            pass

from flyfun_common.db import DEV_USER_ID
from flyfun_common.db.models import Base, UserPreferencesRow, UserRow
from weatherbrief.models import (
    HourlyForecast,
    ModelSource,
    PressureLevelData,
    RouteConfig,
    Waypoint,
    WaypointForecast,
)


@pytest.fixture(scope="session")
def db_engine():
    """Session-scoped in-memory SQLite engine (schema created once)."""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_conn, _connection_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    # Import app models to register them on Base before create_all
    import weatherbrief.db.models  # noqa: F401
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def db_session(db_engine):
    """Yield a SQLAlchemy session per test, rolled back after."""
    session = sessionmaker(bind=db_engine)()
    yield session
    session.rollback()
    session.close()


def make_app_engine():
    """Create an in-memory SQLite engine for FastAPI integration tests.

    Shared helper to avoid duplicating engine setup across test modules.
    """
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_conn, _connection_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    import weatherbrief.db.models  # noqa: F401
    Base.metadata.create_all(engine)
    return engine


@pytest.fixture
def dev_user(db_session):
    """Insert a dev user and return the user_id."""
    user = UserRow(
        id=DEV_USER_ID,
        provider="local",
        provider_sub="dev",
        email="dev@localhost",
        display_name="Dev User",
        approved=True,
    )
    db_session.add(user)
    db_session.flush()
    db_session.add(UserPreferencesRow(user_id=DEV_USER_ID))
    db_session.flush()
    return DEV_USER_ID


@pytest.fixture
def sample_waypoint():
    return Waypoint(icao="EGTK", name="Oxford Kidlington", lat=51.8361, lon=-1.32)


@pytest.fixture
def sample_route():
    return RouteConfig(
        name="Oxford to Sion",
        waypoints=[
            Waypoint(icao="EGTK", name="Oxford Kidlington", lat=51.8361, lon=-1.32),
            Waypoint(icao="LFPB", name="Paris Le Bourget", lat=48.9694, lon=2.4414),
            Waypoint(icao="LSGS", name="Sion", lat=46.2192, lon=7.3267),
        ],
        cruise_altitude_ft=8000,
        flight_duration_hours=4.5,
    )


@pytest.fixture
def sample_pressure_levels():
    """Realistic pressure level data for testing."""
    return [
        PressureLevelData(pressure_hpa=1000, temperature_c=10, relative_humidity_pct=75,
                          dewpoint_c=5.5, wind_speed_kt=8, wind_direction_deg=270,
                          geopotential_height_m=110),
        PressureLevelData(pressure_hpa=925, temperature_c=5, relative_humidity_pct=85,
                          dewpoint_c=2.7, wind_speed_kt=15, wind_direction_deg=280,
                          geopotential_height_m=770),
        PressureLevelData(pressure_hpa=850, temperature_c=0, relative_humidity_pct=90,
                          dewpoint_c=-1.5, wind_speed_kt=25, wind_direction_deg=290,
                          geopotential_height_m=1450),
        PressureLevelData(pressure_hpa=700, temperature_c=-8, relative_humidity_pct=60,
                          dewpoint_c=-15, wind_speed_kt=35, wind_direction_deg=300,
                          geopotential_height_m=3010),
        PressureLevelData(pressure_hpa=600, temperature_c=-18, relative_humidity_pct=40,
                          dewpoint_c=-29, wind_speed_kt=40, wind_direction_deg=290,
                          geopotential_height_m=4200),
        PressureLevelData(pressure_hpa=500, temperature_c=-28, relative_humidity_pct=30,
                          dewpoint_c=-40, wind_speed_kt=50, wind_direction_deg=280,
                          geopotential_height_m=5550),
        PressureLevelData(pressure_hpa=400, temperature_c=-40, relative_humidity_pct=25,
                          dewpoint_c=-52, wind_speed_kt=55, wind_direction_deg=275,
                          geopotential_height_m=7150),
        PressureLevelData(pressure_hpa=300, temperature_c=-52, relative_humidity_pct=20,
                          dewpoint_c=-65, wind_speed_kt=60, wind_direction_deg=270,
                          geopotential_height_m=9100),
    ]


@pytest.fixture
def sample_pressure_levels_with_omega():
    """Pressure levels with vertical velocity data (GFS/ECMWF-like)."""
    return [
        PressureLevelData(pressure_hpa=1000, temperature_c=10, relative_humidity_pct=75,
                          dewpoint_c=5.5, wind_speed_kt=8, wind_direction_deg=270,
                          geopotential_height_m=110, vertical_velocity_pa_s=-0.2),
        PressureLevelData(pressure_hpa=925, temperature_c=5, relative_humidity_pct=85,
                          dewpoint_c=2.7, wind_speed_kt=15, wind_direction_deg=280,
                          geopotential_height_m=770, vertical_velocity_pa_s=-0.5),
        PressureLevelData(pressure_hpa=850, temperature_c=0, relative_humidity_pct=90,
                          dewpoint_c=-1.5, wind_speed_kt=25, wind_direction_deg=290,
                          geopotential_height_m=1450, vertical_velocity_pa_s=-1.0),
        PressureLevelData(pressure_hpa=700, temperature_c=-8, relative_humidity_pct=60,
                          dewpoint_c=-15, wind_speed_kt=35, wind_direction_deg=300,
                          geopotential_height_m=3010, vertical_velocity_pa_s=-2.0),
        PressureLevelData(pressure_hpa=600, temperature_c=-18, relative_humidity_pct=40,
                          dewpoint_c=-29, wind_speed_kt=40, wind_direction_deg=290,
                          geopotential_height_m=4200, vertical_velocity_pa_s=-1.5),
        PressureLevelData(pressure_hpa=500, temperature_c=-28, relative_humidity_pct=30,
                          dewpoint_c=-40, wind_speed_kt=50, wind_direction_deg=280,
                          geopotential_height_m=5550, vertical_velocity_pa_s=-1.0),
        PressureLevelData(pressure_hpa=400, temperature_c=-40, relative_humidity_pct=25,
                          dewpoint_c=-52, wind_speed_kt=55, wind_direction_deg=275,
                          geopotential_height_m=7150, vertical_velocity_pa_s=-0.3),
        PressureLevelData(pressure_hpa=300, temperature_c=-52, relative_humidity_pct=20,
                          dewpoint_c=-65, wind_speed_kt=60, wind_direction_deg=270,
                          geopotential_height_m=9100, vertical_velocity_pa_s=-0.1),
    ]
