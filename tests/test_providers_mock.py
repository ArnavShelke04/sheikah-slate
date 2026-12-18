"""MOCK_MODE replay: each provider normalises fixtures with no network."""

from datetime import datetime

import pytest

from app.providers.alerts_sachet import SachetAlertProvider
from app.providers.osm_geocode import OpenMeteoGeocoder
from app.providers.osm_overpass import OverpassPoiProvider
from app.providers.weather_openmeteo import OpenMeteoWeatherProvider


@pytest.mark.asyncio
async def test_alert_provider_normalises_fixture():
    provider = SachetAlertProvider(mock_mode=True)
    alerts = await provider.fetch_active()

    assert len(alerts) > 0
    first = alerts[0]
    assert first.event
    assert first.severity in {"Extreme", "Severe", "Moderate", "Minor"}
    assert first.district is not None
    assert first.state is not None
    assert isinstance(first.effective, datetime)
    assert isinstance(first.expires, datetime)
    assert first.expires >= first.effective
    assert first.raw

    geo = await provider.fetch_area_geojson(first.alert_id)
    assert geo is not None and "FeatureCollection" in geo


@pytest.mark.asyncio
async def test_weather_provider_batches_grid_cells_and_reads_fixture():
    provider = OpenMeteoWeatherProvider(mock_mode=True)
    points = [(30.31, 78.03), (30.32, 78.04), (31.10, 77.17)]
    forecasts = await provider.fetch_hourly(points)

    # Two nearby points share one 0.25 degree cell; the far point gets its own.
    assert len(forecasts) == 2
    assert forecasts[0].lat == providers_grid(30.31, 78.03)[0]
    assert all(len(f.hourly_ts) == 168 for f in forecasts)
    assert all(len(f.precipitation_mm) == len(f.hourly_ts) for f in forecasts)
    assert all(len(f.weather_code) == len(f.hourly_ts) for f in forecasts)

    elevations = await provider.fetch_elevation([(30.3165, 78.0322), (30.3165, 78.0322)])
    assert len(elevations) == 2
    assert elevations[0] > 0


def providers_grid(lat, lon):
    from app.providers.weather_openmeteo import grid_point

    return grid_point(lat, lon)


@pytest.mark.asyncio
async def test_overpass_provider_normalises_fixture():
    provider = OverpassPoiProvider(mock_mode=True)
    pois = await provider.fetch_bbox(30.30, 77.98, 30.36, 78.06)

    assert len(pois) >= 2
    by_name = {poi.name: poi for poi in pois}
    museum = by_name["Timber Engineering Museum"]
    assert museum.category == "museum"
    assert museum.osm_id.startswith("node/")
    assert museum.lat > 30 and museum.lon > 77
    assert "tourism" in museum.tags


@pytest.mark.asyncio
async def test_geocoder_search_and_reverse_from_fixtures():
    geocoder = OpenMeteoGeocoder(mock_mode=True)

    results = await geocoder.search("Dehradun")
    assert results
    assert results[0].name == "Dehradun"
    assert results[0].admin1 == "Uttarakhand"
    assert 30 < results[0].lat < 31

    place = await geocoder.reverse(30.3165, 78.0322)
    assert place is not None
    assert place.name.startswith("Dehradun")
    assert place.admin1 == "Uttarakhand"
