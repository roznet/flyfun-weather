"""Open-Meteo multi-point requests stay under the URL limit and never leak the key.

2026-12-07: a 137-point KSFO→KROG route built an 8,418-character GFS URL
(full pressure-level list), Open-Meteo answered 414, the briefing went out on
ECMWF alone, and the logged HTTPError carried the customer API key.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
import requests
import responses

from weatherbrief.fetch import open_meteo
from weatherbrief.fetch.open_meteo import MODEL_ENDPOINTS, OpenMeteoClient, _redact_apikey
from weatherbrief.models import ModelSource, RoutePoint

_KEY = "testkey0123456789"
_CUSTOMER_GFS = "https://customer-api.open-meteo.com/v1/gfs"
_HOURLY = {"time": ["2026-12-07T09:00"], "temperature_2m": [5.0]}


def _us_route(n: int = 137) -> list[RoutePoint]:
    """Points shaped like the failing route: 6-8 decimals, negative longitudes."""
    return [
        RoutePoint(
            lat=round(37.619806 - i * 0.00918231, 8),
            lon=round(-122.374821 + i * 0.20951357, 8),
            distance_from_origin_nm=i * 10.0,
        )
        for i in range(n)
    ]


def _prepared_url(client: OpenMeteoClient, points: list[RoutePoint]) -> str:
    endpoint = MODEL_ENDPOINTS[ModelSource.GFS.value]
    params = client._multi_point_params(
        points, endpoint, start_date="2026-12-07", end_date="2026-12-07",
    )
    url, params = client._prepare_request(endpoint.base_url, params)
    return requests.Request("GET", url, params=params).prepare().url or ""


def _plan(client: OpenMeteoClient, points: list[RoutePoint]) -> list[list[RoutePoint]]:
    return client._plan_chunks(
        points, MODEL_ENDPOINTS[ModelSource.GFS.value],
        start_date="2026-12-07", end_date="2026-12-07",
        max_points=OpenMeteoClient._MAX_POINTS_PER_REQUEST,
    )


@pytest.fixture
def keyed_client(monkeypatch) -> OpenMeteoClient:
    monkeypatch.setenv("OPENMETEO_API_KEY", _KEY)
    return OpenMeteoClient()


def test_failing_route_was_over_the_limit_in_one_request(keyed_client):
    # The regression's premise: under the old point-count rule (150) this
    # route went out whole, and that URL is over the budget.
    assert len(_prepared_url(keyed_client, _us_route())) > open_meteo._MAX_URL_CHARS


def test_chunks_cover_every_point_in_order_and_fit_the_budget(keyed_client):
    points = _us_route()
    chunks = _plan(keyed_client, points)

    assert len(chunks) > 1
    assert [p for c in chunks for p in c] == points
    for chunk in chunks:
        assert len(_prepared_url(keyed_client, chunk)) <= open_meteo._MAX_URL_CHARS


def test_chunks_are_filled_greedily_to_the_budget(keyed_client):
    # The length is summed exactly, not padded: one more point would not fit.
    points = _us_route()
    first = _plan(keyed_client, points)[0]
    grown = points[: len(first) + 1]
    assert len(_prepared_url(keyed_client, grown)) > open_meteo._MAX_URL_CHARS


def test_short_route_is_one_request(keyed_client):
    assert len(_plan(keyed_client, _us_route(7))) == 1


def test_point_cap_still_applies_when_urls_are_short(monkeypatch):
    monkeypatch.delenv("OPENMETEO_API_KEY", raising=False)
    client = OpenMeteoClient()
    points = [RoutePoint(lat=1.0, lon=2.0, distance_from_origin_nm=float(i)) for i in range(25)]
    chunks = client._plan_chunks(
        points, MODEL_ENDPOINTS[ModelSource.GFS.value],
        start_date="2026-12-07", end_date="2026-12-07", max_points=10,
    )
    assert [len(c) for c in chunks] == [10, 10, 5]


@responses.activate
def test_fetch_multi_point_sends_every_chunk_under_the_budget(keyed_client):
    def reply(request):
        n = request.url.split("latitude=")[1].split("&")[0].count("%2C") + 1
        return 200, {}, json.dumps([{"hourly": _HOURLY}] * n)

    responses.add_callback(responses.GET, _CUSTOMER_GFS, callback=reply)

    points = _us_route()
    results = keyed_client.fetch_multi_point(
        points, ModelSource.GFS, start_date="2026-12-07", end_date="2026-12-07",
    )

    assert len(results) == len(points)
    assert len(responses.calls) > 1
    assert all(len(c.request.url) <= open_meteo._MAX_URL_CHARS for c in responses.calls)


@responses.activate
def test_http_error_message_has_the_key_redacted(keyed_client):
    responses.add(responses.GET, _CUSTOMER_GFS, status=414)

    with pytest.raises(requests.HTTPError) as info:
        keyed_client.fetch_multi_point(_us_route(3), ModelSource.GFS)

    assert _KEY not in str(info.value)
    assert "apikey=REDACTED" in str(info.value)
    assert info.value.response.status_code == 414


@responses.activate
def test_exhausted_connection_error_has_the_key_redacted(keyed_client):
    leak = requests.ConnectionError(f"Max retries exceeded with url: /v1/gfs?apikey={_KEY}&x=1")
    responses.add(responses.GET, _CUSTOMER_GFS, body=leak)

    with patch("weatherbrief.fetch.open_meteo.time.sleep"):
        with pytest.raises(requests.ConnectionError) as info:
            keyed_client.fetch_multi_point(_us_route(3), ModelSource.GFS)

    assert _KEY not in str(info.value)


def test_redact_apikey_keeps_the_rest_of_the_url():
    url = f"https://customer-api.open-meteo.com/v1/gfs?latitude=1&apikey={_KEY}&end_date=2026-12-07"
    assert _redact_apikey(url) == (
        "https://customer-api.open-meteo.com/v1/gfs?latitude=1&apikey=REDACTED&end_date=2026-12-07"
    )
