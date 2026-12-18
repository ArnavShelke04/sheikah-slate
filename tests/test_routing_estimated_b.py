"""B1: estimated routing provider contracts."""

from __future__ import annotations

import json
import math

import pytest

from app.config import Settings
from app.providers.base import NoSafeRouteError
from app.providers.routing_estimated import (
    ESTIMATED_DETOUR_FACTOR,
    ESTIMATED_SPEED_KMH,
    EstimatedRoutingProvider,
    build_routing_provider,
    estimated_leg,
    haversine_km,
)
from tests.b_support import polygon_around, polygon_text


@pytest.mark.asyncio
async def test_estimated_matrix_diagonal_is_zero_and_legs_are_symmetric():
    """Spec B1: same-point travel is zero and straight-line estimates are symmetric."""
    provider = EstimatedRoutingProvider()
    points = [(30.3165, 78.0322), (30.4569, 78.0774), (30.4865, 78.1957)]
    matrix = await provider.matrix(points)

    assert [matrix[i][i] for i in range(3)] == [0.0, 0.0, 0.0]
    assert matrix[0][1] == matrix[1][0]
    assert matrix[1][2] == matrix[2][1]
    assert matrix[0][2] == matrix[2][0]


def test_estimated_leg_uses_haversine_detour_and_speed():
    """Spec B1: distance is haversine x1.4 at 30 km/h."""
    first, second = (0.0, 0.0), (1.0, 0.0)
    expected_km = 6371.0088 * math.radians(1.0)
    meters, seconds = estimated_leg(first, second)
    expected_meters = expected_km * ESTIMATED_DETOUR_FACTOR * 1000.0
    expected_seconds = expected_km * ESTIMATED_DETOUR_FACTOR / ESTIMATED_SPEED_KMH * 3600.0

    assert math.isclose(haversine_km(first, second), expected_km, rel_tol=1e-9)
    assert math.isclose(meters, expected_meters, rel_tol=1e-9)
    assert math.isclose(seconds, expected_seconds, rel_tol=1e-9)


@pytest.mark.asyncio
async def test_estimated_route_returns_estimated_legs_with_geojson_geometry():
    """Spec B1: every route leg is flagged estimated and carries LineString GeoJSON."""
    provider = EstimatedRoutingProvider()
    points = [(30.3165, 78.0322), (30.32, 78.04), (30.35, 78.07)]
    legs = await provider.route(points)

    assert len(legs) == 2
    assert all(leg.estimated is True for leg in legs)
    assert [json.loads(leg.geometry) for leg in legs] == [
        {
            "type": "LineString",
            "coordinates": [[78.0322, 30.3165], [78.04, 30.32]],
        },
        {
            "type": "LineString",
            "coordinates": [[78.04, 30.32], [78.07, 30.35]],
        },
    ]
    _, expected_seconds = estimated_leg(points[0], points[1])
    assert legs[0].seconds == expected_seconds
    assert legs[1].seconds == estimated_leg(points[1], points[2])[1]


@pytest.mark.asyncio
async def test_estimated_matrix_marks_avoid_polygon_crossing_cells_infinite():
    """Spec B1: a matrix cell crossing an avoid polygon is unusable (infinity)."""
    provider = EstimatedRoutingProvider()
    points = [(30.30, 78.05), (30.32, 78.03), (30.34, 78.03)]
    polygon = polygon_around(30.33, 78.03, delta=0.002)
    matrix = await provider.matrix(points, [polygon])

    assert math.isfinite(matrix[0][1])
    assert math.isinf(matrix[1][2])
    assert math.isfinite(matrix[0][2])
    assert matrix[0][0] == 0.0


@pytest.mark.asyncio
async def test_estimated_matrix_ignores_unrelated_avoid_polygon():
    """Spec B1: an avoid polygon that misses a leg leaves its travel time finite."""
    provider = EstimatedRoutingProvider()
    points = [(30.30, 78.03), (30.32, 78.03)]
    polygon = polygon_text(78.20, 30.50, 78.21, 30.51)
    matrix = await provider.matrix(points, [polygon])

    assert math.isfinite(matrix[0][1])
    assert matrix[0][1] == matrix[1][0]
    assert matrix[0][1] > 0.0


@pytest.mark.asyncio
async def test_estimated_route_raises_no_safe_route_crossing_avoid_polygon():
    """Spec B1: route raises NoSafeRouteError when any leg crosses an avoid polygon."""
    provider = EstimatedRoutingProvider()
    points = [(30.30, 78.03), (30.32, 78.03)]
    polygon = polygon_around(30.31, 78.03, delta=0.003)

    with pytest.raises(NoSafeRouteError):
        await provider.route(points, [polygon])


@pytest.mark.asyncio
async def test_estimated_route_empty_and_single_points_return_no_legs():
    """Spec B1: fewer than two points produce an empty leg list."""
    provider = EstimatedRoutingProvider()

    assert await provider.route([]) == []
    assert await provider.route([(30.30, 78.03)]) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "points",
    [
        [(float("nan"), 78.0)],
        [(30.0, float("inf"))],
        [(91.0, 78.0)],
        [(30.0, 181.0)],
    ],
)
async def test_estimated_matrix_rejects_invalid_coordinates(points):
    """Spec B1: non-finite or out-of-range coordinates are rejected."""
    provider = EstimatedRoutingProvider()

    with pytest.raises(ValueError):
        await provider.matrix(points)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "polygon",
    ["not json", json.dumps({"type": "Point", "coordinates": [78.0, 30.0]}), "null"],
)
async def test_estimated_matrix_rejects_malformed_avoid_polygon(polygon):
    """Spec B1: malformed or non-polygon avoid geometry is rejected."""
    provider = EstimatedRoutingProvider()

    with pytest.raises(ValueError):
        await provider.matrix([(30.3, 78.0), (30.4, 78.1)], [polygon])


def test_build_routing_provider_defaults_to_estimated():
    """Spec B1: ROUTING_PROVIDER=estimated selects the offline provider."""
    provider = build_routing_provider(Settings(routing_provider="estimated"))

    assert isinstance(provider, EstimatedRoutingProvider)
    assert provider.estimated is True
    assert Settings().routing_provider == "estimated"


def test_build_routing_provider_rejects_unknown_name():
    """Spec B1: unknown provider names fail loudly."""
    with pytest.raises(ValueError):
        build_routing_provider(Settings(routing_provider="bogus"))


@pytest.mark.asyncio
async def test_estimated_provider_second_call_returns_identical_matrix():
    """Spec B1: repeated matrix calls leave no stale cache or mutation."""
    provider = EstimatedRoutingProvider()
    points = [(30.30, 78.03), (30.32, 78.04)]
    polygon = polygon_around(30.31, 78.085, delta=0.002)
    first = await provider.matrix(points, [polygon])
    second = await provider.matrix(points, [polygon])

    assert first == second
