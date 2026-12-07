"""Open-Meteo API client for multi-model weather forecasts."""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timezone

import os
import re
from urllib.parse import urlencode

import requests

from weatherbrief.fetch.omega import w_to_omega_pa_s
from weatherbrief.fetch.variables import (
    MODEL_ENDPOINTS,
    PRESSURE_LEVEL_VARIABLES,
    build_hourly_params,
)
from weatherbrief.models import (
    HourlyForecast,
    ModelSource,
    PressureLevelData,
    RoutePoint,
    Waypoint,
    WaypointForecast,
)

logger = logging.getLogger(__name__)


class EmptyForecastError(RuntimeError):
    """Raised when an Open-Meteo response contains no usable values.

    Open-Meteo answers requests past a run's actual ``data_end_time`` with
    a structurally-valid response (correct number of timestamps, all
    pressure-level slots present) where every weather value is null.
    Storing that produces empty Skew-Ts and empty cross-section layers.
    Callers should treat this like any other fetch failure for the model.
    """


def _all_hourly_empty(forecasts: list[WaypointForecast]) -> bool:
    """Return True if every hourly slot across all points is all-null.

    Probes a small representative set of fields rather than scanning every
    column — if temperature, surface pressure, wind, and the 500 hPa
    pressure-level temperature are all null across every hour of every
    point, the response carries no usable signal.
    """
    for fc in forecasts:
        for hr in fc.hourly:
            if (
                hr.temperature_2m_c is not None
                or hr.surface_pressure_hpa is not None
                or hr.wind_speed_10m_kt is not None
            ):
                return False
            for lvl in hr.pressure_levels:
                if lvl.temperature_c is not None or lvl.wind_speed_kt is not None:
                    return False
    return True

# Magnus formula constants
MAGNUS_B = 17.67
MAGNUS_C = 243.5  # °C


def magnus_dewpoint(temp_c: float, rh_pct: float) -> float:
    """Derive dewpoint from temperature and relative humidity using the Magnus formula.

    γ = ln(RH/100) + (b × T) / (c + T)
    Td = (c × γ) / (b - γ)
    """
    if rh_pct <= 0:
        return temp_c - 30.0  # very dry fallback
    gamma = math.log(rh_pct / 100.0) + (MAGNUS_B * temp_c) / (MAGNUS_C + temp_c)
    return (MAGNUS_C * gamma) / (MAGNUS_B - gamma)


# Open-Meteo serves ``vertical_velocity_{level}hPa`` as geometric w in m/s
# (positive up) — NOT omega — for every model that has it (ECMWF, GFS, UKMO;
# declared in ``hourly_units``, verified against same-run GRIB in #833).
# ``PressureLevelData.vertical_velocity_pa_s`` and every consumer (convective
# ω₇₀₀ gates, SFIP, the sounding w_fpm display) are omega in Pa/s, negative =
# ascent, so it is converted once at parse time (``fetch.omega``).
_VV_UNIT_W = "m/s"
_VV_UNIT_OMEGA = "Pa/s"
# Units Open-Meteo reports for a variable a model doesn't have; the values
# are then all null, so there is nothing to convert or reject.
_VV_UNITS_NO_DATA = {"undefined", ""}
# Unit problems already logged this process. A persistent format change would
# otherwise log once per fetch chunk; once per distinct problem is enough.
_VV_UNIT_PROBLEMS_LOGGED: set[tuple[str, ...]] = set()


def _log_vv_unit_problem_once(key: tuple[str, ...], level: int, msg: str, *args) -> None:
    if key in _VV_UNIT_PROBLEMS_LOGGED:
        return
    _VV_UNIT_PROBLEMS_LOGGED.add(key)
    logger.log(level, msg, *args)


def vertical_velocity_unit(response: dict) -> str | None:
    """The unit Open-Meteo declares for ``vertical_velocity_*`` in a response.

    *response* is one location's response object (``hourly`` + ``hourly_units``).
    Returns ``"m/s"`` or ``"Pa/s"`` (the two we know how to read), or ``None``
    when the response carries no usable vertical velocity — not requested, the
    model doesn't have it (``undefined``), or no recognised unit. Values with
    an unrecognised unit, or with no unit at all, are dropped rather than
    guessed and the problem is logged (once per process): a misread omega flips
    ascent and subsidence in the convective gates (#833), which is worse than
    the gates seeing no omega at all.
    """
    hourly_units = response.get("hourly_units") or {}
    units = {
        u for k, u in hourly_units.items()
        if k.startswith("vertical_velocity_")
    } - _VV_UNITS_NO_DATA
    if not units:
        hourly = response.get("hourly") or {}
        if not any(k in hourly_units for k in hourly if k.startswith("vertical_velocity_")) \
                and any(
                    any(v is not None for v in vals)
                    for k, vals in hourly.items()
                    if k.startswith("vertical_velocity_") and vals
                ):
            _log_vv_unit_problem_once(
                ("<missing>",), logging.WARNING,
                "Open-Meteo returned vertical_velocity values with no unit in "
                "hourly_units — dropping vertical velocity",
            )
        return None
    if len(units) == 1 and next(iter(units)) in (_VV_UNIT_W, _VV_UNIT_OMEGA):
        return next(iter(units))
    _log_vv_unit_problem_once(
        tuple(sorted(units)), logging.ERROR,
        "Open-Meteo vertical_velocity unit(s) %s not recognised — "
        "dropping vertical velocity", sorted(units),
    )
    return None


_MAX_RETRIES = 4
_RETRY_BACKOFF = [10, 30, 60, 90]  # seconds — generous for expanded pressure levels
# Timeouts / connection errors get their own, shorter schedule: a briefing is
# waiting on the call, and a stalled request already cost `timeout` seconds.
# The budget is per `_get_with_retry` call, shared with the 429/5xx loop, so a
# flaky host costs at most two extra timeouts per model, not two per attempt.
_NETWORK_RETRY_BACKOFF = [5, 15]  # seconds — len() is the number of retries

# Open-Meteo answers 414 Request-URI Too Large past an ~8 KB request line: on
# 2026-12-07 a 137-point US route with the full pressure-level list built an
# 8,418-character URL and lost its GFS slot. Budget below that, leaving room
# for "GET " and " HTTP/1.1" around the URL.
_MAX_URL_CHARS = 7_600

_APIKEY_RE = re.compile(r"(apikey=)[^&\s'\"]+")


def _redact_apikey(text: str) -> str:
    """Replace the value of every ``apikey=`` query parameter in *text*."""
    return _APIKEY_RE.sub(r"\1REDACTED", text)


_FREE_HOST = "api.open-meteo.com"
_CUSTOMER_HOST = "customer-api.open-meteo.com"
_HISTORICAL_HOST = "historical-forecast-api.open-meteo.com"
_CUSTOMER_HISTORICAL_HOST = "customer-historical-forecast-api.open-meteo.com"

# Mapping from model-specific API paths to the models= param value
# used by the historical forecast API (which only supports /v1/forecast).
_HISTORICAL_MODEL_MAP: dict[str, str] = {
    "/v1/ecmwf": "ecmwf_ifs025",
    "/v1/gfs": "gfs_seamless",
    "/v1/dwd-icon": "icon_seamless",
    "/v1/meteofrance": "meteofrance_seamless",
    "/v1/gem": "gem_seamless",
}


# Open-Meteo bills "fractional" calls, not HTTP requests. Ported from the
# server's ``ForecastapiResult.calculateQueryWeight`` (open-meteo/open-meteo,
# Sources/App/Helper/Writer/ForecastApiResult.swift): per location,
# ``max(1, v/10 * max(1, days/14))`` where ``v`` is the variable count across
# the current/minutely_15/hourly/daily sections times the number of models;
# the request weight is the sum over locations. A 600-variable sounding request
# for 50 route points over 2 days therefore bills 3,000 calls, not one.
_REFERENCE_VARIABLES = 10
_REFERENCE_DAYS = 14
_DEFAULT_FORECAST_DAYS = 7  # Open-Meteo's default when no window is given
_VARIABLE_SECTIONS = ("current", "minutely_15", "hourly", "daily")


def _param_items(value: object) -> list[str]:
    """Split a comma-joined string or a list param into its non-empty items."""
    if value is None:
        return []
    if isinstance(value, str):
        return [v for v in value.split(",") if v]
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return [str(value)]


def _request_days(params: dict) -> int:
    """Days the request covers. An explicit date range wins and
    ``forecast_days`` / ``past_days`` are then ignored, as on the server.

    Runs at the HTTP choke point before every request, so a window it can't
    parse falls back to the default instead of raising: accounting must never
    break a fetch.
    """
    try:
        if params.get("start_date") and params.get("end_date"):
            return (
                date.fromisoformat(str(params["end_date"]))
                - date.fromisoformat(str(params["start_date"]))
            ).days + 1
        days = int(params.get("forecast_days") or _DEFAULT_FORECAST_DAYS)
        return days + int(params.get("past_days") or 0)
    except (TypeError, ValueError):
        logger.warning(
            "Open-Meteo weight: unparseable time window in %s, assuming %d days",
            {k: params.get(k) for k in ("start_date", "end_date", "forecast_days", "past_days")},
            _DEFAULT_FORECAST_DAYS,
        )
        return _DEFAULT_FORECAST_DAYS


def request_weight(params: dict) -> float:
    """Billed Open-Meteo calls for one request with these query params."""
    locations = max(1, len(_param_items(params.get("latitude"))))
    n_vars = sum(len(_param_items(params.get(s))) for s in _VARIABLE_SECTIONS)
    n_models = max(1, len(_param_items(params.get("models"))))

    days = _request_days(params)
    variables_fraction = n_vars * n_models / _REFERENCE_VARIABLES
    time_fraction = days / _REFERENCE_DAYS
    per_location = max(1.0, variables_fraction * max(1.0, time_fraction))
    return locations * per_location


@dataclass(frozen=True)
class OpenMeteoUsage:
    """HTTP requests issued and the fractional calls Open-Meteo bills for them."""

    calls: int = 0
    weight: float = 0.0

    def __add__(self, other: OpenMeteoUsage) -> OpenMeteoUsage:
        return OpenMeteoUsage(self.calls + other.calls, self.weight + other.weight)


class OpenMeteoMeter:
    """Thread-safe tally of every request made by clients built under it.

    For callers that don't hold the client: alternates, the time scan and the
    standalone cycle create theirs several layers down (alternates in worker
    threads). See :func:`open_meteo_meter`.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._calls = 0
        self._weight = 0.0

    def add(self, weight: float) -> None:
        with self._lock:
            self._calls += 1
            self._weight += weight

    @property
    def usage(self) -> OpenMeteoUsage:
        with self._lock:
            return OpenMeteoUsage(self._calls, self._weight)


_active_meter: ContextVar[OpenMeteoMeter | None] = ContextVar(
    "open_meteo_meter", default=None,
)


@contextmanager
def open_meteo_meter() -> Iterator[OpenMeteoMeter]:
    """Meter every Open-Meteo request of a unit of work.

    A client binds to the meter active when it is *constructed*, so requests
    from pool threads still count as long as the client was built inside the
    block, or the thread runs under ``copy_context()`` (as alternates does).
    """
    meter = OpenMeteoMeter()
    token = _active_meter.set(meter)
    try:
        yield meter
    finally:
        _active_meter.reset(token)


class OpenMeteoClient:
    """Client for fetching forecasts from the Open-Meteo API."""

    def __init__(self, timeout: int = 30, historical: bool = False):
        self._historical = historical
        self.timeout = 60 if historical else timeout  # historical API is slower
        self.session = requests.Session()
        # `call_count` is read by single-threaded callers (CLI, single-point
        # fetch_forecast); for concurrent paths the per-thread counter below
        # is the source of truth and the caller aggregates after join.
        self.call_count = 0
        # Billed weight (see `request_weight`). Unlike `call_count` it is
        # updated under a lock, so it stays exact under the concurrent paths
        # and callers read it directly after their pool joins.
        self.call_weight = 0.0
        self._weight_lock = threading.Lock()
        self._meter = _active_meter.get()
        self._tls = threading.local()
        self._api_key = os.environ.get("OPENMETEO_API_KEY")
        self.has_api_key = bool(self._api_key)
        if self._api_key:
            logger.info("Using Open-Meteo customer API (paid plan)")
        if historical:
            logger.info("Using Open-Meteo historical forecast API (free tier)")

    @property
    def usage(self) -> OpenMeteoUsage:
        """Requests and billed weight issued through this client so far."""
        return OpenMeteoUsage(self.call_count, self.call_weight)

    def _record_call(self, weight: float = 1.0) -> None:
        """Bump both the global aggregate and the thread-local counter."""
        with self._weight_lock:
            self.call_weight += weight
        if self._meter is not None:
            self._meter.add(weight)
        # `self.call_count` is a plain int and the increment is racy under
        # threading. That's fine because concurrent callers (tasks/fetch.py)
        # ignore the value during the run and overwrite it with the summed
        # per-thread total after the pool joins. Single-threaded callers
        # see no race and read it directly.
        self.call_count += 1
        self._tls.count = getattr(self._tls, "count", 0) + 1

    def _reset_thread_call_count(self) -> None:
        """Zero this thread's call counter — call before a unit of work whose
        cost the caller wants to attribute back to itself.

        Internal hook for the concurrent orchestrator in tasks/fetch.py;
        not part of the public client API.
        """
        self._tls.count = 0

    def _thread_call_count(self) -> int:
        """Return the number of HTTP calls this thread has issued since its
        last `_reset_thread_call_count()`. Internal — see above."""
        return getattr(self._tls, "count", 0)

    def _prepare_request(self, url: str, params: dict) -> tuple[str, dict]:
        """Swap to historical or customer API host as needed.

        Historical mode uses the free historical forecast host (the customer
        historical endpoint requires a Professional/Enterprise plan).
        Model-specific paths (e.g. ``/v1/gfs``) are rewritten to
        ``/v1/forecast`` with a ``models=`` parameter because the historical
        API only supports the generic forecast endpoint.
        """
        if self._historical:
            url = url.replace(_FREE_HOST, _HISTORICAL_HOST)
            # Rewrite model-specific paths to /v1/forecast + models= param
            for path, model_name in _HISTORICAL_MODEL_MAP.items():
                if path in url:
                    url = url.replace(path, "/v1/forecast")
                    params = {**params, "models": model_name}
                    break
        elif self._api_key:
            url = url.replace(_FREE_HOST, _CUSTOMER_HOST)
            params = {**params, "apikey": self._api_key}
        return url, params

    _RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}

    @staticmethod
    def _raise_for_status(resp: requests.Response) -> None:
        """``raise_for_status`` without the API key in the message.

        The HTTPError text embeds the full request URL, and the per-model
        handler logs it with its traceback, so an unredacted 4xx/5xx wrote the
        customer key to the container log.
        """
        try:
            resp.raise_for_status()
        except requests.HTTPError as exc:
            raise requests.HTTPError(
                _redact_apikey(str(exc)), response=exc.response, request=exc.request,
            ) from None

    def _get_with_retry(self, url: str, params: dict) -> requests.Response:
        """GET with retry on 429 rate-limit and 5xx server error responses.

        A read timeout or connection error is also retried
        (`_send_with_network_retry`), so a stalled request doesn't drop a
        model on its first attempt. Those retries draw on one budget for the
        whole call, across the 429/5xx attempts.
        """
        url, params = self._prepare_request(url, params)
        network_attempts = iter(range(len(_NETWORK_RETRY_BACKOFF)))
        for attempt in range(_MAX_RETRIES):
            resp = self._send_with_network_retry(url, params, network_attempts)
            if resp.status_code not in self._RETRYABLE_STATUS_CODES:
                self._raise_for_status(resp)
                return resp
            # Use Retry-After header if present, otherwise use backoff schedule
            retry_after = resp.headers.get("Retry-After")
            wait = int(retry_after) if retry_after and retry_after.isdigit() else _RETRY_BACKOFF[attempt]
            label = "Rate limited" if resp.status_code == 429 else f"Server error ({resp.status_code})"
            logger.warning(
                "%s on attempt %d/%d, retrying in %ds: %s",
                label, attempt + 1, _MAX_RETRIES, wait, url.split("/")[-1],
            )
            time.sleep(wait)
        # Final attempt — let it raise on any error
        resp = self._send_with_network_retry(url, params, network_attempts)
        self._raise_for_status(resp)
        return resp

    def _send_with_network_retry(
        self, url: str, params: dict, network_attempts: Iterator[int],
    ) -> requests.Response:
        """One GET, retried on `requests.Timeout` / `requests.ConnectionError`.

        Each retry takes the next index of `_NETWORK_RETRY_BACKOFF` from
        *network_attempts*, the caller's budget; once it is spent the failure
        propagates so the caller's per-model handler records it.
        """
        # Every attempt is billed, retries included — same as `call_count`.
        weight = request_weight(params)
        while True:
            self._record_call(weight)
            try:
                return self.session.get(url, params=params, timeout=self.timeout)
            except (requests.Timeout, requests.ConnectionError) as exc:
                attempt = next(network_attempts, None)
                if attempt is None:
                    # urllib3's "Max retries exceeded with url: /v1/...?..."
                    # carries the query string, key included.
                    raise type(exc)(
                        _redact_apikey(str(exc)),
                        request=exc.request, response=exc.response,
                    ) from None
                wait = _NETWORK_RETRY_BACKOFF[attempt]
                logger.warning(
                    "%s, network retry %d/%d in %ds: %s",
                    type(exc).__name__, attempt + 1, len(_NETWORK_RETRY_BACKOFF),
                    wait, url.split("/")[-1],
                )
                time.sleep(wait)

    def get_json(self, url: str, params: dict) -> dict:
        """Public GET-with-retry returning parsed JSON.

        Applies API key injection and retry logic. Used by frontal
        grid fetch and other callers that build their own URLs.
        """
        return self._get_with_retry(url, params).json()

    def fetch_forecast(
        self, waypoint: Waypoint, model: ModelSource
    ) -> WaypointForecast:
        """Fetch forecast for a single waypoint from a single model."""
        model_key = model.value
        endpoint = MODEL_ENDPOINTS[model_key]
        hourly_params = build_hourly_params(endpoint)

        params = {
            "latitude": waypoint.lat,
            "longitude": waypoint.lon,
            "hourly": hourly_params,
            "wind_speed_unit": "kn",
            "forecast_days": min(endpoint.max_days, 16),
            "timezone": "UTC",
        }
        if endpoint.model_param:
            params["models"] = endpoint.model_param

        logger.info("Fetching %s for %s (%s)", endpoint.name, waypoint.icao, waypoint.name)

        resp = self._get_with_retry(endpoint.base_url, params)
        data = resp.json()

        hourly_data = data.get("hourly", {})
        timestamps = hourly_data.get("time", [])
        vv_unit = vertical_velocity_unit(data)
        forecasts = []

        for i, ts in enumerate(timestamps):
            forecast = self._parse_hourly(
                hourly_data, i, ts, endpoint.unavailable_pressure,
                endpoint.pressure_levels, vv_unit,
            )
            forecasts.append(forecast)

        return WaypointForecast(
            waypoint=waypoint,
            model=model,
            fetched_at=datetime.now(timezone.utc),
            hourly=forecasts,
        )

    def fetch_all_models(
        self,
        waypoint: Waypoint,
        models: list[ModelSource],
        days_out: int | None = None,
    ) -> list[WaypointForecast]:
        """Fetch forecasts from multiple models, continuing on individual failures.

        If days_out is provided, models whose max forecast range is shorter
        than days_out are skipped.
        """
        results = []
        for model in models:
            endpoint = MODEL_ENDPOINTS[model.value]
            if days_out is not None and days_out >= endpoint.max_days:
                logger.info(
                    "Skipping %s for %s: %d days out exceeds %d-day range",
                    model.value, waypoint.icao, days_out, endpoint.max_days,
                )
                continue
            try:
                result = self.fetch_forecast(waypoint, model)
                results.append(result)
            except Exception:
                logger.warning(
                    "Failed to fetch %s for %s", model.value, waypoint.icao,
                    exc_info=True,
                )
        return results

    # Maximum points per request. Open-Meteo supports up to ~400 locations
    # per call; URL length (``_MAX_URL_CHARS``) is the limit that actually
    # binds for the full pressure-level parameter list, and this is the cap
    # for parameter lists short enough that it doesn't.
    _MAX_POINTS_PER_REQUEST = 150

    def fetch_multi_point(
        self,
        points: list[RoutePoint],
        model: ModelSource,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        chunk_size: int | None = None,
        hour_filter: set[int] | None = None,
    ) -> list[WaypointForecast]:
        """Fetch forecast for multiple points, chunking to avoid URL limits.

        Open-Meteo accepts comma-separated latitude/longitude values and returns
        a list of per-location results.  When ``start_date`` / ``end_date`` are
        provided, only that time window is requested (reduces payload).

        ``chunk_size`` overrides the default max points per request.  Callers
        with short parameter lists (e.g. a single pressure level) can safely
        use larger chunks since URL length is the real constraint.

        ``hour_filter`` keeps only hourly slots whose UTC hour is in the set,
        applied *before* parsing — skipped hours never materialise as
        ``HourlyForecast``/``PressureLevelData`` objects. The standalone
        verification cycle samples 5 of every 24 hours, and parsing the full
        response into Pydantic models was the dominant transient memory cost
        of its fetch phase (issue #236). The wire payload still contains every
        hour; this bounds parse memory, not bandwidth.

        Returns one ``WaypointForecast`` per input point, in the same order.
        """
        model_key = model.value
        endpoint = MODEL_ENDPOINTS[model_key]

        logger.info(
            "Fetching %s for %d route points (%s–%s)",
            endpoint.name,
            len(points),
            start_date or "full",
            end_date or "range",
        )

        results: list[WaypointForecast] = []
        chunks = self._plan_chunks(
            points, endpoint,
            start_date=start_date, end_date=end_date,
            max_points=chunk_size or self._MAX_POINTS_PER_REQUEST,
        )
        chunk_start = 0
        for chunk in chunks:
            if len(chunks) > 1:
                logger.info(
                    "  chunk %d–%d of %d points",
                    chunk_start, chunk_start + len(chunk), len(points),
                )
            chunk_start += len(chunk)
            chunk_results = self._fetch_multi_point_chunk(
                chunk, model, endpoint,
                start_date=start_date, end_date=end_date,
                hour_filter=hour_filter,
            )
            results.extend(chunk_results)

        if results and _all_hourly_empty(results):
            raise EmptyForecastError(
                f"{model.value}: response contained no values across "
                f"{len(results)} points × "
                f"{len(results[0].hourly) if results[0].hourly else 0} hourly slots"
            )
        return results

    def _plan_chunks(
        self,
        points: list[RoutePoint],
        endpoint,
        *,
        start_date: str | None,
        end_date: str | None,
        max_points: int,
    ) -> list[list[RoutePoint]]:
        """Split *points* so every request URL stays under ``_MAX_URL_CHARS``.

        The URL is the fixed part (host, path, hourly list, dates, key) plus
        each point's ``lat`` and ``lon`` text and the encoded commas between
        them, so the length is summed exactly rather than guessed from a
        point count. Each chunk also holds at most *max_points*.
        """
        url, fixed = self._prepare_request(
            endpoint.base_url,
            self._multi_point_params([], endpoint, start_date=start_date, end_date=end_date),
        )
        base_len = len(url) + 1 + len(urlencode(fixed, doseq=True))
        sep = len(urlencode({"x": ","})) - len("x=")  # "%2C"

        chunks: list[list[RoutePoint]] = []
        current: list[RoutePoint] = []
        length = base_len
        for p in points:
            # str() of a route coordinate is digits, "." and "-", all URL-safe,
            # so it encodes as itself. An exponent form like 1e+16 would encode
            # "+" as %2B; route coordinates never reach one, and the budget
            # sits ~600 characters under the 414 limit regardless.
            add = len(str(p.lat)) + len(str(p.lon))
            if current:
                add += 2 * sep
            if current and (len(current) >= max_points or length + add > _MAX_URL_CHARS):
                chunks.append(current)
                current, length = [], base_len
                add = len(str(p.lat)) + len(str(p.lon))
            current.append(p)
            length += add
        if current:
            chunks.append(current)
        return chunks

    @staticmethod
    def _multi_point_params(
        points: list[RoutePoint],
        endpoint,
        *,
        start_date: str | None,
        end_date: str | None,
    ) -> dict[str, object]:
        params: dict[str, object] = {
            "latitude": ",".join(str(p.lat) for p in points),
            "longitude": ",".join(str(p.lon) for p in points),
            "hourly": build_hourly_params(endpoint),
            "wind_speed_unit": "kn",
            "timezone": "UTC",
        }
        if start_date and end_date:
            params["start_date"] = start_date
            params["end_date"] = end_date
        else:
            params["forecast_days"] = min(endpoint.max_days, 16)
        if endpoint.model_param:
            params["models"] = endpoint.model_param
        return params

    def _fetch_multi_point_chunk(
        self,
        points: list[RoutePoint],
        model: ModelSource,
        endpoint,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        hour_filter: set[int] | None = None,
    ) -> list[WaypointForecast]:
        """Fetch forecast for a single chunk of points."""
        params = self._multi_point_params(
            points, endpoint, start_date=start_date, end_date=end_date,
        )
        resp = self._get_with_retry(endpoint.base_url, params)
        response_json = resp.json()

        # Single-point returns a dict; multi-point returns a list of dicts.
        if isinstance(response_json, dict):
            response_json = [response_json]

        fetched_at = datetime.now(timezone.utc)
        results: list[WaypointForecast] = []

        for point, point_data in zip(points, response_json):
            hourly_data = point_data.get("hourly", {})
            timestamps = hourly_data.get("time", [])
            vv_unit = vertical_velocity_unit(point_data)

            hourly_list = [
                self._parse_hourly(
                    hourly_data, i, ts, endpoint.unavailable_pressure,
                    endpoint.pressure_levels, vv_unit,
                )
                for i, ts in enumerate(timestamps)
                # Slice instead of fromisoformat: timestamps are always ISO
                # "YYYY-MM-DDTHH:MM" (timezone=UTC is hardcoded above), and
                # this runs per timestamp per point — no need to allocate a
                # datetime just to read the hour.
                if hour_filter is None or int(ts[11:13]) in hour_filter
            ]

            # Build a synthetic Waypoint for this route point
            if point.waypoint_icao:
                wp = Waypoint(
                    icao=point.waypoint_icao,
                    name=point.waypoint_name or point.waypoint_icao,
                    lat=point.lat,
                    lon=point.lon,
                )
            else:
                label = f"RP{int(point.distance_from_origin_nm):03d}"
                wp = Waypoint(icao=label, name=label, lat=point.lat, lon=point.lon)

            results.append(
                WaypointForecast(
                    waypoint=wp,
                    model=model,
                    fetched_at=fetched_at,
                    hourly=hourly_list,
                )
            )

        return results

    def _parse_hourly(
        self,
        data: dict,
        idx: int,
        timestamp: str,
        unavailable_pressure: list[str],
        pressure_levels_list: list[int],
        vv_unit: str | None = None,
    ) -> HourlyForecast:
        """Parse one hourly time step from the flat API response.

        *vv_unit* is the response's ``vertical_velocity_unit`` — computed once
        per response by the caller; ``None`` drops vertical velocity.
        """

        def get(key: str) -> float | None:
            arr = data.get(key)
            if arr is None or idx >= len(arr):
                return None
            return arr[idx]

        # Parse pressure level data
        pressure_levels = []
        for level in pressure_levels_list:
            temp = get(f"temperature_{level}hPa")
            rh = get(f"relative_humidity_{level}hPa")
            dp = get(f"dewpoint_{level}hPa")

            # Derive dewpoint from temp + RH if not directly available
            if dp is None and temp is not None and rh is not None:
                dp = magnus_dewpoint(temp, rh)

            omega = None
            vv = get(f"vertical_velocity_{level}hPa") if vv_unit else None
            if vv is not None:
                if vv_unit == _VV_UNIT_OMEGA:
                    omega = vv
                elif temp is not None:
                    omega = w_to_omega_pa_s(vv, level, temp + 273.15)

            pressure_levels.append(
                PressureLevelData(
                    pressure_hpa=level,
                    temperature_c=temp,
                    relative_humidity_pct=rh,
                    dewpoint_c=dp,
                    wind_speed_kt=get(f"wind_speed_{level}hPa"),
                    wind_direction_deg=get(f"wind_direction_{level}hPa"),
                    geopotential_height_m=get(f"geopotential_height_{level}hPa"),
                    vertical_velocity_pa_s=omega,
                )
            )

        return HourlyForecast(
            time=datetime.fromisoformat(timestamp).replace(tzinfo=timezone.utc),
            temperature_2m_c=get("temperature_2m"),
            relative_humidity_2m_pct=get("relative_humidity_2m"),
            dewpoint_2m_c=get("dewpoint_2m"),
            surface_pressure_hpa=get("surface_pressure"),
            pressure_msl_hpa=get("pressure_msl"),
            wind_speed_10m_kt=get("wind_speed_10m"),
            wind_direction_10m_deg=get("wind_direction_10m"),
            wind_gusts_10m_kt=get("wind_gusts_10m"),
            precipitation_mm=get("precipitation"),
            rain_mm=get("rain"),
            showers_mm=get("showers"),
            snowfall_cm=get("snowfall"),
            precipitation_probability_pct=get("precipitation_probability"),
            cloud_cover_pct=get("cloud_cover"),
            cloud_cover_low_pct=get("cloud_cover_low"),
            cloud_cover_mid_pct=get("cloud_cover_mid"),
            cloud_cover_high_pct=get("cloud_cover_high"),
            freezing_level_m=get("freezing_level_height"),
            cape_jkg=get("cape"),
            convective_inhibition_jkg=get("convective_inhibition"),
            lifted_index_raw=get("lifted_index"),
            visibility_m=get("visibility"),
            pressure_levels=pressure_levels,
        )
