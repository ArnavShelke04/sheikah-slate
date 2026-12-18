"""Provider interfaces. Every external source sits behind one of these."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class Alert:
    alert_id: str
    event: str
    headline: str
    severity: str  # CAP: Extreme | Severe | Moderate | Minor
    district: str | None
    state: str | None
    lgd_code: str | None
    effective: datetime
    expires: datetime
    polygon: str | None = None  # GeoJSON text
    raw: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ForecastPoint:
    lat: float
    lon: float
    hourly_ts: list[datetime]
    precipitation_mm: list[float]
    snowfall_cm: list[float]
    wind_gusts_kmh: list[float]
    temperature_c: list[float]
    weather_code: list[int]


@dataclass(frozen=True)
class Poi:
    osm_id: str
    name: str
    category: str
    lat: float
    lon: float
    tags: dict = field(default_factory=dict)


@dataclass(frozen=True)
class RouteLeg:
    seconds: float
    meters: float
    geometry: str | None = None  # GeoJSON text
    estimated: bool = False


@dataclass(frozen=True)
class GeoResult:
    name: str
    lat: float
    lon: float
    country: str | None = None
    admin1: str | None = None
    elevation_m: float | None = None
    timezone: str | None = None


class Geocoder(Protocol):
    async def search(self, q: str, limit: int = 5) -> list[GeoResult]: ...

    async def reverse(self, lat: float, lon: float) -> GeoResult | None: ...


class AlertProvider(Protocol):
    async def fetch_active(self) -> list[Alert]: ...


class WeatherProvider(Protocol):
    async def fetch_hourly(self, points: list[tuple[float, float]]) -> list[ForecastPoint]: ...


class PoiProvider(Protocol):
    async def fetch_bbox(
        self, south: float, west: float, north: float, east: float
    ) -> list[Poi]: ...


class NoSafeRouteError(RuntimeError):
    """Raised when a route cannot be found without crossing an avoid polygon."""


class RoutingProvider(Protocol):
    estimated: bool

    async def matrix(
        self,
        points: list[tuple[float, float]],
        avoid_polygons: list[str] | None = None,
        mode: str | None = None,
    ) -> list[list[float]]:
        """Travel seconds; cells crossing avoid_polygons are math.inf."""
        ...

    async def route(
        self,
        points: list[tuple[float, float]],
        avoid_polygons: list[str] | None = None,
        mode: str | None = None,
    ) -> list[RouteLeg]:
        """Route legs; raise NoSafeRouteError if a leg crosses avoid_polygons."""
        ...
