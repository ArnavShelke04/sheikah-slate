"""Live provider code paths exercised against fixtures via respx."""

import httpx
import pytest
import pytest_asyncio
import respx

from app.config import get_settings
from app.providers.alerts_sachet import API_BASE, SachetAlertProvider
from app.providers.fixtures import load_fixture
from app.providers.http import HttpClient
from app.providers.osm_geocode import (
    GEOCODING_URL,
    NOMINATIM_REVERSE_URL,
    OpenMeteoGeocoder,
)
from app.providers.osm_overpass import OverpassPoiProvider, build_query
from app.providers.weather_openmeteo import FORECAST_URL, OpenMeteoWeatherProvider


@pytest_asyncio.fixture
async def http():
    client = HttpClient(min_intervals={})
    try:
        yield client
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_openmeteo_requests_batches_coordinates(http):
    forecast_fixture = load_fixture("openmeteo_forecast.json")
    elevation_fixture = load_fixture("openmeteo_elevation.json")
    with respx.mock(assert_all_called=True) as mock:
        forecast_route = mock.get(FORECAST_URL).mock(
            return_value=httpx.Response(
                200, json=[forecast_fixture, forecast_fixture]
            )
        )
        elevation_route = mock.get("https://api.open-meteo.com/v1/elevation").mock(
            return_value=httpx.Response(
                200, json={"elevation": [elevation_fixture["elevation"][0], 1800.0]}
            )
        )
        provider = OpenMeteoWeatherProvider(http, settings=get_settings())
        points = await provider.fetch_hourly([(30.31, 78.03), (30.32, 78.04), (31.10, 77.17)])
        elevations = await provider.fetch_elevation([(30.31, 78.03), (31.10, 77.17)])

    assert len(points) == 2
    assert len(points[0].hourly_ts) == 168
    assert elevations == [652.0, 1800.0]
    params = forecast_route.calls[0].request.url.params
    assert params["timezone"] == "GMT"
    assert params["forecast_days"] == "7"
    assert "," in params["latitude"]
    assert "precipitation" in params["hourly"]
    assert elevation_route.call_count == 1


@pytest.mark.asyncio
async def test_overpass_posts_query_with_bbox(http):
    fixture = load_fixture("overpass_pois.json")
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(get_settings().overpass_url).mock(
            return_value=httpx.Response(200, json=fixture)
        )
        provider = OverpassPoiProvider(http, settings=get_settings())
        pois = await provider.fetch_bbox(30.30, 77.98, 30.36, 78.06)

    assert len(pois) == 2
    assert [p.osm_id for p in pois] == ["node/3068361908", "node/5094461427"]
    body = route.calls[0].request.content.decode()
    assert "data=" in body
    assert "30.3" in body and "77.98" in body and "30.36" in body and "78.06" in body
    assert "[out:json][timeout:60]" in build_query(0, 0, 1, 1)


@pytest.mark.asyncio
async def test_geocoder_search_and_nominatim_reverse_paths(http):
    search_fixture = load_fixture("geocoding_search.json")
    reverse_fixture = load_fixture("nominatim_reverse.json")
    with respx.mock(assert_all_called=True) as mock:
        search_route = mock.get(GEOCODING_URL).mock(
            return_value=httpx.Response(200, json=search_fixture)
        )
        reverse_route = mock.get(NOMINATIM_REVERSE_URL).mock(
            return_value=httpx.Response(200, json=reverse_fixture)
        )
        geocoder = OpenMeteoGeocoder(http)
        results = await geocoder.search("Dehradun", limit=1)
        place = await geocoder.reverse(30.3165, 78.0322)

    assert results[0].name == "Dehradun"
    assert search_route.calls[0].request.url.params["count"] == "1"
    assert place is not None and place.admin1 == "Uttarakhand"
    request = reverse_route.calls[0].request
    assert request.headers["User-Agent"] == get_settings().app_user_agent
    assert request.url.params["format"] == "jsonv2"


@pytest.mark.asyncio
async def test_alert_area_fetch_live_path(http):
    fixture = load_fixture("alerts_area.json")
    alert = load_fixture("alerts_active.json")["data"][0]
    url = f"{API_BASE}/v1/alerts/{alert['id']}/area.geojson"
    with respx.mock(assert_all_called=True) as mock:
        mock.get(url).mock(return_value=httpx.Response(200, json=fixture))
        provider = SachetAlertProvider(http)
        geo = await provider.fetch_area_geojson(alert["id"])

    assert geo is not None and "FeatureCollection" in geo
