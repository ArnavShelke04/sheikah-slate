"""Valhalla routing provider with exclude_polygons, route_cache and fallbacks (A6)."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from contextvars import ContextVar
from datetime import timedelta

import httpx
from shapely.geometry import LineString, shape

from app.config import Settings, get_settings
from app.db import get_session_factory
from app.models import RouteCache
from app.providers.base import NoSafeRouteError, RouteLeg
from app.providers.http import HttpClient, ProviderError
from app.providers.routing_estimated import (
    EstimatedRoutingProvider,
    _parse_polygon,
    _validate_points,
)
from app.timeutil import utcnow

log = logging.getLogger(__name__)

DEFAULT_OSRM_URL = "https://router.project-osrm.org"
ROUTE_CACHE_TTL_SECONDS = 3600


def _encode_polyline6(coords: list[tuple[float, float]]) -> str:
    """Encode [(lat, lon), ...] as Valhalla polyline6."""
    output: list[str] = []
    prev_lat = 0
    prev_lon = 0
    for lat, lon in coords:
        ilat = round(lat * 1e6)
        ilon = round(lon * 1e6)
        for delta in (ilat - prev_lat, ilon - prev_lon):
            val = ~(delta << 1) if delta < 0 else (delta << 1)
            while val >= 0x20:
                output.append(chr((0x20 | (val & 0x1F)) + 63))
                val >>= 5
            output.append(chr(val + 63))
        prev_lat, prev_lon = ilat, ilon
    return "".join(output)


def _decode_polyline6(encoded: str) -> list[list[float]]:
    """Decode Valhalla polyline6 into GeoJSON [[lon, lat], ...] coordinates."""
    coords: list[list[float]] = []
    index = 0
    lat = 0
    lon = 0
    length = len(encoded)
    while index < length:
        for is_lon in (False, True):
            shift = 0
            result = 0
            while True:
                b = ord(encoded[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if (result & 1) else (result >> 1)
            if is_lon:
                lon += delta
            else:
                lat += delta
        coords.append([round(lon / 1e6, 6), round(lat / 1e6, 6)])
    return coords


def _valhalla_exclude_polygons(avoid_polygons: list[str] | None) -> list[list[list[float]]]:
    """Convert GeoJSON polygons to Valhalla exclude_polygons rings ([[[lon, lat], ...]])."""
    if not avoid_polygons:
        return []
    rings: list[list[list[float]]] = []
    for text in avoid_polygons:
        geom = _parse_polygon(text)
        if geom.geom_type == "Polygon":
            rings.append([[float(x), float(y)] for x, y in geom.exterior.coords])
        elif geom.geom_type == "MultiPolygon":
            for poly in geom.geoms:
                rings.append([[float(x), float(y)] for x, y in poly.exterior.coords])
        elif geom.geom_type == "GeometryCollection":
            for part in geom.geoms:
                if part.geom_type == "Polygon":
                    rings.append([[float(x), float(y)] for x, y in part.exterior.coords])
    return rings


def _leg_geometry_json(raw_shape: object, fallback_start, fallback_end) -> str:
    if isinstance(raw_shape, dict) and raw_shape.get("type") == "LineString":
        return json.dumps(raw_shape)
    if isinstance(raw_shape, str) and raw_shape:
        coords = _decode_polyline6(raw_shape)
        if len(coords) >= 2:
            return json.dumps({"type": "LineString", "coordinates": coords})
    return json.dumps(
        {
            "type": "LineString",
            "coordinates": [
                [fallback_start[1], fallback_start[0]],
                [fallback_end[1], fallback_end[0]],
            ],
        }
    )


def _is_infeasible_error(exc: ProviderError) -> bool:
    cause = exc.__cause__
    return isinstance(cause, httpx.HTTPStatusError) and 400 <= cause.response.status_code < 500


class ValhallaRoutingProvider:
    """Self-hosted Valhalla router with OSRM (dev) and estimated fallbacks."""

    def __init__(
        self,
        base_url: str = "http://valhalla:8002",
        *,
        http: HttpClient | None = None,
        session_factory=None,
        settings: Settings | None = None,
        osrm_url: str = DEFAULT_OSRM_URL,
        allow_osrm_fallback: bool = True,
        unhealthy_cooldown_seconds: float = 0.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.settings = settings or get_settings()
        self._session_factory = session_factory or get_session_factory()
        self._http = http
        self._owns_http = http is None
        self.osrm_url = osrm_url.rstrip("/")
        self.allow_osrm_fallback = allow_osrm_fallback
        self.unhealthy_cooldown_seconds = unhealthy_cooldown_seconds
        self._unhealthy_until = 0.0
        self._estimated_provider = EstimatedRoutingProvider()
        self._estimated_var: ContextVar[bool] = ContextVar(
            f"valhalla_estimated_{id(self)}", default=False
        )

    @property
    def estimated(self) -> bool:
        """Whether the current request/task fell back to estimated routing."""
        return self._estimated_var.get()

    @estimated.setter
    def estimated(self, value: bool) -> None:
        self._estimated_var.set(bool(value))

    async def aclose(self) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None

    def _in_cooldown(self) -> bool:
        return self.unhealthy_cooldown_seconds > 0 and time.monotonic() < self._unhealthy_until

    def _mark_unhealthy(self) -> None:
        if self.unhealthy_cooldown_seconds > 0:
            self._unhealthy_until = time.monotonic() + self.unhealthy_cooldown_seconds

    def _get_http(self) -> HttpClient:
        if self._http is None:
            self._http = HttpClient(self.settings, session_factory=self._session_factory)
        return self._http

    def _route_cache_key(
        self,
        points: list[tuple[float, float]],
        avoid_polygons: list[str] | None,
        mode: str | None = None,
    ) -> str:
        payload = json.dumps(
            {
                "profile": self._costing_for_mode(mode),
                "points": points,
                "avoid": sorted(avoid_polygons or []),
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode()).hexdigest()

    @staticmethod
    def _costing_for_mode(mode: str | None) -> str:
        m = (mode or "car").lower()
        if m in {"bike", "scooter"}:
            return "bicycle"
        return "auto"

    def _read_route_cache(self, key: str) -> list[RouteLeg] | None:
        session = self._session_factory()
        try:
            row = session.get(RouteCache, key)
            if row is None:
                return None
            if row.valid_until is not None and row.valid_until <= utcnow():
                return None
            items = json.loads(row.geometry)
            return [
                RouteLeg(
                    seconds=float(item["seconds"]),
                    meters=float(item["meters"]),
                    geometry=item.get("geometry"),
                    estimated=bool(item.get("estimated", False)),
                )
                for item in items
            ]
        finally:
            session.close()

    def _write_route_cache(self, key: str, legs: list[RouteLeg]) -> None:
        total_seconds = sum(leg.seconds for leg in legs)
        total_meters = sum(leg.meters for leg in legs)
        serialized = json.dumps(
            [
                {
                    "seconds": leg.seconds,
                    "meters": leg.meters,
                    "geometry": leg.geometry,
                    "estimated": leg.estimated,
                }
                for leg in legs
            ]
        )
        session = self._session_factory()
        try:
            now = utcnow()
            session.merge(
                RouteCache(
                    key=key,
                    geometry=serialized,
                    seconds=total_seconds,
                    meters=total_meters,
                    valid_until=now + timedelta(seconds=ROUTE_CACHE_TTL_SECONDS),
                )
            )
            session.commit()
        finally:
            session.close()

    async def matrix(
        self,
        points: list[tuple[float, float]],
        avoid_polygons: list[str] | None = None,
        mode: str | None = None,
    ) -> list[list[float]]:
        valid = _validate_points(points)
        if not valid:
            return []
        if self._in_cooldown():
            log.warning("Valhalla in cooldown; using estimated routing fallback")
            self.estimated = True
            return await self._estimated_provider.matrix(valid, avoid_polygons, mode=mode)
        exclude = _valhalla_exclude_polygons(avoid_polygons)
        locs = [{"lat": lat, "lon": lon} for lat, lon in valid]
        body: dict = {"sources": locs, "targets": locs, "costing": self._costing_for_mode(mode)}
        if exclude:
            body["exclude_polygons"] = exclude

        try:
            payload = await self._get_http().post_body(
                f"{self.base_url}/sources_to_targets", body
            )
            rows = payload.get("sources_to_targets") or []
            if len(rows) != len(valid):
                raise ProviderError("Valhalla matrix dimension mismatch")
            self.estimated = False
            self._unhealthy_until = 0.0
            matrix: list[list[float]] = []
            for i, row in enumerate(rows):
                out_row: list[float] = []
                for j, cell in enumerate(row):
                    if i == j:
                        out_row.append(0.0)
                    elif not isinstance(cell, dict) or cell.get("time") is None:
                        out_row.append(math.inf)
                    else:
                        out_row.append(float(cell["time"]))
                matrix.append(out_row)
            return matrix
        except ProviderError as exc:
            if _is_infeasible_error(exc):
                raise NoSafeRouteError("Valhalla matrix infeasible with avoid_polygons") from exc
            self._mark_unhealthy()
            log.warning("Valhalla matrix unavailable (%s); falling back to estimated", exc)
            self.estimated = True
            return await self._estimated_provider.matrix(valid, avoid_polygons, mode=mode)

    async def route(
        self,
        points: list[tuple[float, float]],
        avoid_polygons: list[str] | None = None,
        mode: str | None = None,
    ) -> list[RouteLeg]:
        valid = _validate_points(points)
        if len(valid) < 2:
            return []
        exclude = _valhalla_exclude_polygons(avoid_polygons)
        cache_key = self._route_cache_key(valid, avoid_polygons, mode)
        cached = self._read_route_cache(cache_key)
        if cached is not None:
            self.estimated = any(leg.estimated for leg in cached)
            return cached

        if self._in_cooldown():
            log.warning("Valhalla in cooldown; trying route fallback")
            return await self._route_fallback(valid, avoid_polygons, mode)

        body: dict = {
            "locations": [{"lat": lat, "lon": lon} for lat, lon in valid],
            "costing": self._costing_for_mode(mode),
        }
        if exclude:
            body["exclude_polygons"] = exclude

        try:
            payload = await self._get_http().post_body(f"{self.base_url}/route", body)
            trip_legs = (payload.get("trip") or {}).get("legs") or []
            if len(trip_legs) != len(valid) - 1:
                raise ProviderError("Valhalla route leg count mismatch")
            legs: list[RouteLeg] = []
            for idx, raw_leg in enumerate(trip_legs):
                summary = raw_leg.get("summary") or {}
                legs.append(
                    RouteLeg(
                        seconds=float(summary["time"]),
                        meters=float(summary["length"]) * 1000.0,
                        geometry=_leg_geometry_json(
                            raw_leg.get("shape"), valid[idx], valid[idx + 1]
                        ),
                        estimated=False,
                    )
                )
            self.estimated = False
            self._unhealthy_until = 0.0
            self._write_route_cache(cache_key, legs)
            return legs
        except ProviderError as exc:
            if _is_infeasible_error(exc):
                raise NoSafeRouteError("Valhalla route infeasible around avoid_polygons") from exc
            self._mark_unhealthy()
            log.warning("Valhalla route unavailable (%s); trying fallback", exc)
            return await self._route_fallback(valid, avoid_polygons)

    async def _route_fallback(
        self,
        valid: list[tuple[float, float]],
        avoid_polygons: list[str] | None,
        mode: str | None = None,
    ) -> list[RouteLeg]:
        self.estimated = True
        if self.allow_osrm_fallback and (mode or "car").lower() in {"car", "van", "bus"}:
            try:
                return await self._osrm_route(valid, avoid_polygons)
            except NoSafeRouteError:
                raise
            except Exception as exc:
                log.warning("OSRM fallback unavailable (%s); using estimated router", exc)
        return await self._estimated_provider.route(valid, avoid_polygons, mode=mode)

    async def _osrm_route(
        self,
        valid: list[tuple[float, float]],
        avoid_polygons: list[str] | None,
    ) -> list[RouteLeg]:
        coords_param = ";".join(f"{lon},{lat}" for lat, lon in valid)
        url = f"{self.osrm_url}/route/v1/driving/{coords_param}"
        payload = await self._get_http().get_json(
            url,
            params={"alternatives": "true", "overview": "full", "geometries": "geojson"},
            cache_ttl=300,
        )
        routes = payload.get("routes") or []
        if payload.get("code") != "Ok" or not routes:
            raise ProviderError("OSRM returned no routes")

        avoid_shapes = [_parse_polygon(p) for p in (avoid_polygons or [])]
        chosen = None
        for candidate in routes:
            geom = candidate.get("geometry")
            if avoid_shapes and geom:
                line = shape(geom)
                if any(line.intersects(poly) for poly in avoid_shapes):
                    continue
            chosen = candidate
            break
        if chosen is None:
            raise NoSafeRouteError("All OSRM route alternatives cross avoid_polygons")

        raw_legs = chosen.get("legs") or []
        full_geom = chosen.get("geometry")
        legs: list[RouteLeg] = []
        for idx, (first, second) in enumerate(zip(valid, valid[1:], strict=False)):
            leg_data = raw_legs[idx] if idx < len(raw_legs) else {}
            if len(valid) == 2 and full_geom:
                geom_json = json.dumps(full_geom)
            else:
                geom_json = json.dumps(
                    LineString([(first[1], first[0]), (second[1], second[0])]).__geo_interface__
                )
            legs.append(
                RouteLeg(
                    seconds=float(leg_data.get("duration", chosen["duration"])),
                    meters=float(leg_data.get("distance", chosen["distance"])),
                    geometry=geom_json,
                    estimated=True,
                )
            )
        return legs
