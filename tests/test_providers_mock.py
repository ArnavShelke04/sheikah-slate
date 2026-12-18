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

    assert len(alerts) == 106
    first = alerts[0]
    assert first.alert_id == "IN-1797502712706040_102"
    assert first.event == "Avalanche"
    assert first.severity == "Minor"
    assert first.district == "Leh Ladakh"
    assert first.state == "Ladakh"
    assert first.lgd_code == "9"
    assert first.effective == datetime(2026, 12, 17, 12, 0)
    assert first.expires == datetime(2026, 12, 18, 12, 0)
    assert first.raw["id"] == "IN-1797502712706040_102"

    geo = await provider.fetch_area_geojson(first.alert_id)
    assert geo is not None
    assert '"identifier":"IN-1797502712706040_102"' in geo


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
    assert elevations == [652.0, 652.0]


def providers_grid(lat, lon):
    from app.providers.weather_openmeteo import grid_point

    return grid_point(lat, lon)


@pytest.mark.asyncio
async def test_overpass_provider_normalises_fixture():
    provider = OverpassPoiProvider(mock_mode=True)
    pois = await provider.fetch_bbox(30.30, 77.98, 30.36, 78.06)

    assert len(pois) == 2
    by_name = {poi.name: poi for poi in pois}
    museum = by_name["Timber Engineering Museum"]
    assert museum.category == "museum"
    assert museum.osm_id == "node/3068361908"
    assert museum.lat == 30.3403317
    assert museum.lon == 77.9953898
    assert museum.tags == {"name": "Timber Engineering Museum", "tourism": "museum"}
    attraction = by_name["Sehetrdhara"]
    assert attraction.category == "attraction"
    assert attraction.osm_id == "node/5094461427"


@pytest.mark.asyncio
async def test_geocoder_search_and_reverse_from_fixtures():
    geocoder = OpenMeteoGeocoder(mock_mode=True)

    results = await geocoder.search("Dehradun")
    assert len(results) == 1
    assert results[0].name == "Dehradun"
    assert results[0].admin1 == "Uttarakhand"
    assert results[0].country == "India"
    assert results[0].lat == 30.32443
    assert results[0].lon == 78.03392
    assert results[0].elevation_m == 664.0
    assert results[0].timezone == "Asia/Kolkata"

    place = await geocoder.reverse(30.3165, 78.0322)
    assert place is not None
    assert place.name == "Dehradun"
    assert place.admin1 == "Uttarakhand"
    assert place.country == "India"
    assert place.lat == 30.3255646
    assert place.lon == 78.0436813
