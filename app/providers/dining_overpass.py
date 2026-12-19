"""Free OpenStreetMap Overpass dining lookup with SQLite cache and offline seed fallback."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx

from app.config import DATA_DIR, Settings, get_settings
from app.providers.base import Poi
from app.providers.fixtures import load_fixture
from app.providers.http import HttpClient, ProviderError
from app.providers.osm_overpass import FALLBACK_OVERPASS_URLS
from app.providers.routing_estimated import haversine_km

log = logging.getLogger(__name__)

DEFAULT_DINING_SEED_PATH = DATA_DIR / "seed" / "restaurants_seed.json"
DINING_AMENITIES = ("restaurant", "cafe", "fast_food", "food_court", "ice_cream")
DINING_CACHE_TTL_SECONDS = 86400


def build_dining_query(lat: float, lon: float, radius_m: float) -> str:
    radius = max(100, int(round(radius_m)))
    amenities = "|".join(DINING_AMENITIES)
    return (
        "[out:json][timeout:15];\n"
        f'(\n  nwr["amenity"~"^({amenities})$"]["name"](around:{radius},{lat:.5f},{lon:.5f});\n);\n'
        "out center tags;"
    )


def parse_dining_overpass(payload: dict) -> list[Poi]:
    if not isinstance(payload, dict):
        raise ProviderError("unexpected Overpass dining payload")
    if "elements" not in payload:
        raise ProviderError("Overpass dining payload has no elements")

    pois: list[Poi] = []
    for element in payload.get("elements") or []:
        tags = element.get("tags") or {}
        name = (tags.get("name") or "").strip()
        lat = element.get("lat")
        lon = element.get("lon")
        if lat is None or lon is None:
            center = element.get("center") or {}
            lat = center.get("lat")
            lon = center.get("lon")
        if not name or lat is None or lon is None:
            continue
        amenity = str(tags.get("amenity") or "restaurant").strip().lower()
        pois.append(
            Poi(
                osm_id=f"{element.get('type')}/{element.get('id')}",
                name=name,
                category=amenity,
                lat=float(lat),
                lon=float(lon),
                tags=tags,
            )
        )
    return pois


def load_seed_restaurants(path: Path | None = None) -> list[Poi]:
    target = path or DEFAULT_DINING_SEED_PATH
    if not target.exists():
        return []
    try:
        items = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        log.warning("Could not parse dining seed file %s", target)
        return []
    if not isinstance(items, list):
        return []
    out: list[Poi] = []
    for idx, entry in enumerate(items):
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        lat = entry.get("lat")
        lon = entry.get("lon")
        if not name or lat is None or lon is None:
            continue
        out.append(
            Poi(
                osm_id=str(entry.get("osm_id") or f"seed/{idx}"),
                name=name,
                category=str(entry.get("category") or "restaurant").strip().lower(),
                lat=float(lat),
                lon=float(lon),
                tags=entry.get("tags") if isinstance(entry.get("tags"), dict) else {},
            )
        )
    return out


def _filter_radius(
    pois: list[Poi], lat: float, lon: float, radius_m: float
) -> list[Poi]:
    origin = (lat, lon)
    return [
        poi
        for poi in pois
        if haversine_km(origin, (poi.lat, poi.lon)) * 1000.0 <= radius_m
    ]


class OverpassDiningProvider:
    """Lookup nearby OSM dining spots with http_cache and offline seed fallback."""

    def __init__(
        self,
        http: HttpClient | None = None,
        *,
        mock_mode: bool | None = None,
        settings: Settings | None = None,
        seed_path: Path | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.mock_mode = self.settings.mock_mode if mock_mode is None else mock_mode
        self.http = http
        self.seed_path = seed_path or DEFAULT_DINING_SEED_PATH
        self._transport = transport

    def _seed_nearby(self, lat: float, lon: float, radius_m: float) -> list[Poi]:
        return _filter_radius(load_seed_restaurants(self.seed_path), lat, lon, radius_m)

    async def _query_overpass_fast(self, lat: float, lon: float, radius_m: float) -> list[Poi]:
        query = build_dining_query(lat, lon, radius_m)
        # Round coordinates (~100 m) to maximize SQLite cache reuse across stops.
        cache_lat, cache_lon, cache_r = round(lat, 3), round(lon, 3), int(round(radius_m))
        urls = list(dict.fromkeys([self.settings.overpass_url, *FALLBACK_OVERPASS_URLS]))

        if self.http is not None:
            cache_key = self.http._cache_key(
                "DINING_OVERPASS",
                urls[0],
                None,
                {"lat": cache_lat, "lon": cache_lon, "r": cache_r},
            )
            cached = self.http._cache_read(cache_key)
            if cached is not None:
                return parse_dining_overpass(cached)
        else:
            cache_key = None

        timeout_s = max(1.0, float(self.settings.lunch_restaurant_timeout_seconds))
        timeout = httpx.Timeout(timeout_s, connect=min(2.5, timeout_s))
        headers = {
            "User-Agent": self.settings.app_user_agent,
            "Accept": "application/json",
        }

        last_exc: Exception | None = None
        async with httpx.AsyncClient(
            timeout=timeout,
            headers=headers,
            follow_redirects=True,
            transport=self._transport,
        ) as cli:
            for url in urls[:2]:
                try:
                    resp = await cli.post(url, data={"data": query})
                    resp.raise_for_status()
                    payload = resp.json()
                    pois = parse_dining_overpass(payload)
                    if self.http is not None and cache_key is not None:
                        self.http._cache_write(cache_key, payload, DINING_CACHE_TTL_SECONDS)
                    return pois
                except (httpx.HTTPError, ValueError, ProviderError) as exc:
                    last_exc = exc
        raise ProviderError(f"Overpass dining lookup failed: {last_exc}") from last_exc

    async def fetch_nearby(
        self, lat: float, lon: float, radius_m: float | None = None
    ) -> list[Poi]:
        radius = (
            float(self.settings.lunch_restaurant_radius_m)
            if radius_m is None
            else float(radius_m)
        )
        if self.mock_mode:
            fixture_pois = parse_dining_overpass(load_fixture("overpass_dining.json"))
            seed_pois = load_seed_restaurants(self.seed_path)
            merged: list[Poi] = []
            seen: set[str] = set()
            for poi in (*fixture_pois, *seed_pois):
                if poi.osm_id in seen:
                    continue
                seen.add(poi.osm_id)
                merged.append(poi)
            return _filter_radius(merged, lat, lon, radius)

        try:
            pois = await self._query_overpass_fast(lat, lon, radius)
            return _filter_radius(pois, lat, lon, radius)
        except Exception as exc:
            log.info(
                "Falling back to offline restaurant seed for (%.4f, %.4f): %s",
                lat,
                lon,
                exc,
            )
            return self._seed_nearby(lat, lon, radius)
