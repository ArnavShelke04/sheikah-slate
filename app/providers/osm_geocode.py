"""Geocoding: Open-Meteo search, Nominatim reverse fallback behind the rate limiter."""

from app.config import Settings, get_settings
from app.providers.base import GeoResult
from app.providers.fixtures import load_fixture
from app.providers.http import HttpClient

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
NOMINATIM_REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"


class OpenMeteoGeocoder:
    def __init__(
        self,
        http: HttpClient | None = None,
        *,
        mock_mode: bool = False,
        settings: Settings | None = None,
    ) -> None:
        if not mock_mode and http is None:
            raise ValueError("live geocoder needs an HttpClient")
        self.http = http
        self.mock_mode = mock_mode
        self.settings = settings or get_settings()

    async def search(self, q: str, limit: int = 5) -> list[GeoResult]:
        if self.mock_mode:
            payload = load_fixture("geocoding_search.json")
        else:
            assert self.http is not None
            params = {"name": q, "count": limit, "language": "en", "format": "json"}
            payload = await self.http.get_json(GEOCODING_URL, params=params, cache_ttl=86400)

        results: list[GeoResult] = []
        for item in payload.get("results") or []:
            if item.get("latitude") is None or item.get("longitude") is None:
                continue
            results.append(
                GeoResult(
                    name=item.get("name") or q,
                    lat=float(item["latitude"]),
                    lon=float(item["longitude"]),
                    country=item.get("country"),
                    admin1=item.get("admin1"),
                    elevation_m=item.get("elevation"),
                    timezone=item.get("timezone"),
                )
            )
        return results

    async def reverse(self, lat: float, lon: float) -> GeoResult | None:
        if self.mock_mode:
            payload = load_fixture("nominatim_reverse.json")
        else:
            assert self.http is not None
            params = {"lat": lat, "lon": lon, "format": "jsonv2", "zoom": 10}
            payload = await self.http.get_json(
                NOMINATIM_REVERSE_URL, params=params, cache_ttl=86400
            )
        if not isinstance(payload, dict) or payload.get("error"):
            return None

        address = payload.get("address") or {}
        name = payload.get("name") or payload.get("display_name") or ""
        if not name:
            return None
        if "," in name and not payload.get("name"):
            name = name.split(",")[0].strip()
        return GeoResult(
            name=name,
            lat=float(payload.get("lat") or lat),
            lon=float(payload.get("lon") or lon),
            country=address.get("country"),
            admin1=address.get("state"),
        )
