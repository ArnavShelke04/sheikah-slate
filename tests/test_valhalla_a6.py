"""A6: Valhalla routing provider, exclude_polygons, route_cache, OSRM and estimated fallbacks."""

from __future__ import annotations

import json
import math

import httpx
import pytest
import respx
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.models import Base, RouteCache
from app.providers.base import NoSafeRouteError
from app.providers.http import HttpClient
from app.providers.routing_estimated import build_routing_provider
from app.providers.routing_valhalla import ValhallaRoutingProvider, _encode_polyline6

AVOID_POLY = json.dumps(
    {
        "type": "Polygon",
        "coordinates": [
            [[78.02, 30.32], [78.05, 30.32], [78.05, 30.35], [78.02, 30.35], [78.02, 30.32]]
        ],
    }
)


def _memory_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    def factory() -> Session:
        return Session(engine)

    return factory


@pytest.mark.asyncio
async def test_valhalla_matrix_and_route_use_exclude_polygons_and_cache():
    """Rule A6: Valhalla calls /sources_to_targets and /route with exclude_polygons and caches."""
    factory = _memory_factory()
    encoded = _encode_polyline6([(30.3165, 78.0322), (30.3500, 78.0800)])
    with respx.mock(assert_all_called=True) as mock:
        matrix_route = mock.post("http://valhalla.test:8002/sources_to_targets").mock(
            return_value=httpx.Response(
                200,
                json={
                    "sources_to_targets": [
                        [{"time": 0, "distance": 0.0}, {"time": None, "distance": None}],
                        [{"time": 420, "distance": 4.2}, {"time": 0, "distance": 0.0}],
                    ]
                },
            )
        )
        route_ep = mock.post("http://valhalla.test:8002/route").mock(
            return_value=httpx.Response(
                200,
                json={
                    "trip": {
                        "legs": [
                            {
                                "summary": {"time": 420.0, "length": 4.2},
                                "shape": encoded,
                            }
                        ]
                    }
                },
            )
        )
        client = HttpClient(session_factory=factory, min_intervals={})
        try:
            provider = ValhallaRoutingProvider(
                "http://valhalla.test:8002",
                http=client,
                session_factory=factory,
            )
            mat = await provider.matrix(
                [(30.3165, 78.0322), (30.3500, 78.0800)],
                avoid_polygons=[AVOID_POLY],
            )
            legs = await provider.route(
                [(30.3165, 78.0322), (30.3500, 78.0800)],
                avoid_polygons=[AVOID_POLY],
            )
            # Second identical route call is served from route_cache without network.
            cached_legs = await provider.route(
                [(30.3165, 78.0322), (30.3500, 78.0800)],
                avoid_polygons=[AVOID_POLY],
            )
        finally:
            await client.aclose()

    assert mat[0][0] == 0.0
    assert mat[0][1] == math.inf
    assert mat[1][0] == 420.0
    assert len(legs) == 1
    assert legs[0].seconds == 420.0
    assert legs[0].meters == 4200.0
    assert legs[0].estimated is False
    assert provider.estimated is False
    assert cached_legs == legs
    assert matrix_route.call_count == 1
    assert route_ep.call_count == 1

    matrix_body = json.loads(matrix_route.calls[0].request.content.decode())
    assert "exclude_polygons" in matrix_body
    with factory() as session:
        assert session.query(RouteCache).count() == 1


@pytest.mark.asyncio
async def test_valhalla_no_path_raises_no_safe_route():
    """Rule A6: Valhalla infeasible route due to avoid polygon raises NoSafeRouteError."""
    factory = _memory_factory()
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://valhalla.test:8002/route").mock(
            return_value=httpx.Response(
                400,
                json={"error_code": 442, "error": "No path could be found for input"},
            )
        )
        client = HttpClient(session_factory=factory, min_intervals={})
        try:
            provider = ValhallaRoutingProvider(
                "http://valhalla.test:8002",
                http=client,
                session_factory=factory,
            )
            with pytest.raises(NoSafeRouteError):
                await provider.route(
                    [(30.3165, 78.0322), (30.3500, 78.0800)],
                    avoid_polygons=[AVOID_POLY],
                )
        finally:
            await client.aclose()


@pytest.mark.asyncio
async def test_valhalla_falls_back_to_osrm_detour_and_marks_estimated(monkeypatch):
    """Rule A6: when Valhalla is down, OSRM selects safe alternative and marks estimated=True."""
    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", fast_sleep)
    factory = _memory_factory()
    blocked_line = {
        "type": "LineString",
        "coordinates": [[78.01, 30.335], [78.06, 30.335]],  # crosses AVOID_POLY
    }
    detour_line = {
        "type": "LineString",
        "coordinates": [[78.01, 30.31], [78.06, 30.31]],  # south of AVOID_POLY
    }
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://valhalla.test:8002/route").mock(
            return_value=httpx.Response(503, text="valhalla down")
        )
        osrm = mock.get(
            "https://router.project-osrm.org/route/v1/driving/78.01,30.31;78.06,30.31"
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "code": "Ok",
                    "routes": [
                        {
                            "duration": 300.0,
                            "distance": 4000.0,
                            "geometry": blocked_line,
                            "legs": [{"duration": 300.0, "distance": 4000.0}],
                        },
                        {
                            "duration": 520.0,
                            "distance": 6200.0,
                            "geometry": detour_line,
                            "legs": [{"duration": 520.0, "distance": 6200.0}],
                        },
                    ],
                },
            )
        )
        client = HttpClient(session_factory=factory, min_intervals={})
        try:
            provider = ValhallaRoutingProvider(
                "http://valhalla.test:8002",
                http=client,
                session_factory=factory,
            )
            legs = await provider.route([(30.31, 78.01), (30.31, 78.06)], [AVOID_POLY])
        finally:
            await client.aclose()

    assert osrm.call_count == 1
    assert len(legs) == 1
    assert legs[0].seconds == 520.0
    assert legs[0].meters == 6200.0
    assert legs[0].estimated is True
    assert provider.estimated is True


@pytest.mark.asyncio
async def test_valhalla_falls_back_to_estimated_when_valhalla_and_osrm_fail(monkeypatch):
    """Rule A6: when both Valhalla and OSRM fail, estimated fallback flags estimated=True."""
    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", fast_sleep)
    factory = _memory_factory()
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://valhalla.test:8002/sources_to_targets").mock(
            return_value=httpx.Response(503, text="down")
        )
        mock.post("http://valhalla.test:8002/route").mock(
            return_value=httpx.Response(503, text="down")
        )
        mock.get(
            "https://router.project-osrm.org/route/v1/driving/78.0,30.3;78.01,30.31"
        ).mock(return_value=httpx.Response(503, text="osrm down"))
        client = HttpClient(session_factory=factory, min_intervals={})
        try:
            provider = ValhallaRoutingProvider(
                "http://valhalla.test:8002",
                http=client,
                session_factory=factory,
            )
            mat = await provider.matrix([(30.3, 78.0), (30.31, 78.01)])
            legs = await provider.route([(30.3, 78.0), (30.31, 78.01)])
        finally:
            await client.aclose()

    assert mat[0][1] > 0
    assert legs[0].estimated is True
    assert provider.estimated is True


def test_build_routing_provider_selects_valhalla():
    """Rule A6: ROUTING_PROVIDER=valhalla constructs ValhallaRoutingProvider."""
    provider = build_routing_provider(
        Settings(routing_provider="valhalla", valhalla_url="http://valhalla:8002")
    )
    assert isinstance(provider, ValhallaRoutingProvider)
