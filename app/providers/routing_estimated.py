"""Offline estimated routing provider (B1).

Straight-line haversine distance is inflated by 1.4 and driven at 30 km/h.
Every resulting leg is flagged estimated. Avoid polygons are honoured as hard
obstacles: a matrix cell whose straight segment touches one is ``math.inf`` and
``route`` raises ``NoSafeRouteError``.
"""

from __future__ import annotations

import json
import logging
import math
from functools import lru_cache

from shapely.geometry import LineString, shape

from app.config import Settings, get_settings
from app.providers.base import NoSafeRouteError, RouteLeg

log = logging.getLogger(__name__)

EARTH_RADIUS_KM = 6371.0088
ESTIMATED_DETOUR_FACTOR = 1.4
ESTIMATED_SPEED_KMH = 30.0
MODE_SPEED_KMH = {
    "car": 30.0,
    "van": 28.0,
    "bus": 24.0,
    "bike": 22.0,
    "scooter": 20.0,
}


def _validate_points(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    validated: list[tuple[float, float]] = []
    for lat, lon in points:
        if not (math.isfinite(lat) and math.isfinite(lon)):
            raise ValueError("coordinates must be finite")
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise ValueError("coordinates out of range")
        validated.append((float(lat), float(lon)))
    return validated


@lru_cache(maxsize=128)
def _parse_polygon(text: str):
    try:
        geometry = shape(json.loads(text))
    except Exception as exc:  # malformed JSON or geometry
        raise ValueError("invalid avoid polygon") from exc
    if geometry.is_empty or geometry.geom_type not in {
        "Polygon",
        "MultiPolygon",
        "GeometryCollection",
    }:
        raise ValueError("invalid avoid polygon")
    return geometry


def _segments_intersect(
    first: tuple[float, float],
    second: tuple[float, float],
    avoid_polygons: list[str] | None,
) -> bool:
    if not avoid_polygons:
        return False
    line = LineString([(first[1], first[0]), (second[1], second[0])])
    return any(line.intersects(_parse_polygon(poly)) for poly in avoid_polygons)


def haversine_km(first: tuple[float, float], second: tuple[float, float]) -> float:
    lat1, lon1 = map(math.radians, first)
    lat2, lon2 = map(math.radians, second)
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def _speed_kmh(mode: str | None) -> float:
    return MODE_SPEED_KMH.get((mode or "car").lower(), ESTIMATED_SPEED_KMH)


def estimated_leg(
    first: tuple[float, float],
    second: tuple[float, float],
    mode: str | None = None,
) -> tuple[float, float]:
    """Return (meters, seconds) for one estimated straight leg."""
    inflated_meters = haversine_km(first, second) * ESTIMATED_DETOUR_FACTOR * 1000.0
    seconds = inflated_meters / (_speed_kmh(mode) * 1000.0 / 3600.0)
    return inflated_meters, seconds


class EstimatedRoutingProvider:
    estimated = True

    async def matrix(
        self,
        points: list[tuple[float, float]],
        avoid_polygons: list[str] | None = None,
        mode: str | None = None,
    ) -> list[list[float]]:
        valid = _validate_points(points)
        if avoid_polygons:
            for polygon in avoid_polygons:
                _parse_polygon(polygon)
        result: list[list[float]] = []
        for i, origin in enumerate(valid):
            row: list[float] = []
            for j, destination in enumerate(valid):
                if i == j:
                    row.append(0.0)
                elif _segments_intersect(origin, destination, avoid_polygons):
                    row.append(math.inf)
                else:
                    _, seconds = estimated_leg(origin, destination, mode)
                    row.append(seconds)
            result.append(row)
        return result

    async def route(
        self,
        points: list[tuple[float, float]],
        avoid_polygons: list[str] | None = None,
        mode: str | None = None,
    ) -> list[RouteLeg]:
        valid = _validate_points(points)
        if avoid_polygons:
            for polygon in avoid_polygons:
                _parse_polygon(polygon)
        legs: list[RouteLeg] = []
        for first, second in zip(valid, valid[1:], strict=False):
            if _segments_intersect(first, second, avoid_polygons):
                raise NoSafeRouteError("leg crosses an avoid polygon")
            meters, seconds = estimated_leg(first, second, mode)
            geometry = json.dumps(
                {
                    "type": "LineString",
                    "coordinates": [[first[1], first[0]], [second[1], second[0]]],
                }
            )
            legs.append(
                RouteLeg(
                    seconds=seconds,
                    meters=meters,
                    geometry=geometry,
                    estimated=True,
                )
            )
        return legs


def build_routing_provider(settings: Settings | None = None):
    """Select the routing provider named by ROUTING_PROVIDER."""
    settings = settings or get_settings()
    name = (settings.routing_provider or "estimated").lower()
    if name == "estimated":
        log.warning(
            "ROUTING_PROVIDER=estimated: running offline estimated routing fallback "
            "(not Valhalla); route legs are flagged estimated"
        )
        return EstimatedRoutingProvider()
    if name == "valhalla":
        try:
            from app.providers.routing_valhalla import ValhallaRoutingProvider
        except ImportError as exc:  # A's provider is not merged yet
            raise RuntimeError("Valhalla routing provider is not available") from exc
        log.info("Using Valhalla routing provider at %s", settings.valhalla_url)
        return ValhallaRoutingProvider(
            settings.valhalla_url,
            settings=settings,
            unhealthy_cooldown_seconds=30.0,
        )
    raise ValueError(f"unknown ROUTING_PROVIDER: {name}")


def get_routing_provider():
    return build_routing_provider()
