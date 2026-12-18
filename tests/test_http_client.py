"""Shared HTTP client: User-Agent, retries, cache, rate limit. Network mocked by respx."""

import time

import httpx
import pytest
import respx

from app.config import get_settings
from app.providers.alerts_sachet import API_BASE, SachetAlertProvider
from app.providers.fixtures import load_fixture
from app.providers.http import HttpClient, ProviderError

ALERTS_URL = f"{API_BASE}/v1/alerts/active"


@pytest.mark.asyncio
async def test_sends_user_agent_and_parses_live_payload():
    fixture = load_fixture("alerts_active.json")
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get(ALERTS_URL).mock(return_value=httpx.Response(200, json=fixture))
        http = HttpClient(min_intervals={})
        try:
            provider = SachetAlertProvider(http, mock_mode=False)
            alerts = await provider.fetch_active()
        finally:
            await http.aclose()

    assert len(alerts) == 106
    assert route.call_count == 1
    request = route.calls[0].request
    assert request.headers["User-Agent"] == get_settings().app_user_agent


@pytest.mark.asyncio
async def test_retries_on_503_then_succeeds():
    fixture = load_fixture("geocoding_search.json")
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://geocoding-api.open-meteo.com/v1/search").mock(
            side_effect=[
                httpx.Response(503, text="busy"),
                httpx.Response(200, json=fixture),
            ]
        )
        http = HttpClient(min_intervals={})
        try:
            payload = await http.get_json(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": "Dehradun"},
            )
        finally:
            await http.aclose()

    assert payload["results"][0]["name"] == "Dehradun"
    assert route.call_count == 2


@pytest.mark.asyncio
async def test_gives_up_after_three_tries():
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://api.open-meteo.com/v1/elevation").mock(
            return_value=httpx.Response(502, text="bad gateway")
        )
        http = HttpClient(min_intervals={})
        try:
            with pytest.raises(ProviderError):
                await http.get_json(
                    "https://api.open-meteo.com/v1/elevation",
                    params={"latitude": 30.3},
                )
        finally:
            await http.aclose()

    assert route.call_count == 3


@pytest.mark.asyncio
async def test_caches_response_in_sqlite():
    fixture = load_fixture("openmeteo_elevation.json")
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://api.open-meteo.com/v1/elevation").mock(
            return_value=httpx.Response(200, json=fixture)
        )
        http = HttpClient(min_intervals={})
        try:
            first = await http.get_json(
                "https://api.open-meteo.com/v1/elevation",
                params={"latitude": 30.9, "longitude": 78.9},
            )
            second = await http.get_json(
                "https://api.open-meteo.com/v1/elevation",
                params={"latitude": 30.9, "longitude": 78.9},
            )
        finally:
            await http.aclose()

    assert first == second == fixture
    assert route.call_count == 1


@pytest.mark.asyncio
async def test_rate_limiter_spaces_requests_per_host():
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://example.test/a").mock(return_value=httpx.Response(200, json={"ok": 1}))
        http = HttpClient(min_intervals={"example.test": 0.15})
        try:
            started = time.monotonic()
            await http.get_json("https://example.test/a", cache_ttl=0)
            await http.get_json("https://example.test/a", cache_ttl=0)
            elapsed = time.monotonic() - started
        finally:
            await http.aclose()

    assert elapsed >= 0.14
