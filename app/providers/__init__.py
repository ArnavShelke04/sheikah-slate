"""Provider package and factory. Concrete clients sit behind base.py protocols."""

from dataclasses import dataclass

from app.config import Settings, get_settings
from app.providers.alerts_sachet import SachetAlertProvider
from app.providers.http import HttpClient
from app.providers.osm_geocode import OpenMeteoGeocoder
from app.providers.osm_overpass import OverpassPoiProvider
from app.providers.weather_openmeteo import OpenMeteoWeatherProvider


@dataclass
class Providers:
    alerts: SachetAlertProvider
    weather: OpenMeteoWeatherProvider
    pois: OverpassPoiProvider
    geocoder: OpenMeteoGeocoder
    http: HttpClient

    async def aclose(self) -> None:
        await self.http.aclose()


def build_providers(settings: Settings | None = None) -> Providers:
    settings = settings or get_settings()
    mock = settings.mock_mode
    http = HttpClient(settings)
    return Providers(
        alerts=SachetAlertProvider(http, mock_mode=mock),
        weather=OpenMeteoWeatherProvider(http, mock_mode=mock, settings=settings),
        pois=OverpassPoiProvider(http, mock_mode=mock, settings=settings),
        geocoder=OpenMeteoGeocoder(http, mock_mode=mock, settings=settings),
        http=http,
    )
