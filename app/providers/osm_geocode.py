"""Geocoding: Photon search, Nominatim reverse fallback behind the rate limiter."""

from app.config import Settings, get_settings
from app.providers.base import GeoResult
from app.providers.fixtures import load_fixture
from app.providers.http import HttpClient

GEOCODING_URL = "https://photon.komoot.io/api"
NOMINATIM_REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"


class PhotonGeocoder:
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
            params = {"q": q, "limit": limit, "lang": "en"}
            payload = await self.http.get_json(GEOCODING_URL, params=params, cache_ttl=86400)

        results: list[GeoResult] = []
        for feature in payload.get("features") or []:
            props = feature.get("properties") or {}
            geom = feature.get("geometry") or {}
            coords = geom.get("coordinates") or []
            if len(coords) < 2:
                continue
            lon, lat = coords[0], coords[1]
            results.append(
                GeoResult(
                    name=props.get("name") or q,
                    lat=float(lat),
                    lon=float(lon),
                    country=props.get("country"),
                    admin1=props.get("state"),
                    elevation_m=None,
                    timezone=None,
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


# Backward compatibility alias for existing tests
OpenMeteoGeocoder = PhotonGeocoder
