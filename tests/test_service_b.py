"""B1/B4: planning service orchestration, risk inflation and exclusion reasons."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.planner.service import create_plan_bundle
from app.risk.rules import load_rules
from app.risk.scoring import Hazard
from tests.b_support import (
    START,
    FakeRoutingProvider,
    add_places,
    make_place,
    memory_factory,
    polygon_around,
    request,
)

RULES = load_rules()


def _hazard(level: int, **overrides) -> Hazard:
    values = {
        "hazard": "flood",
        "level": level,
        "source": "sim",
        "valid_from": datetime(2026, 12, 21, 8, 0),
        "valid_to": datetime(2026, 12, 21, 20, 0),
    }
    values.update(overrides)
    return Hazard(**values)


@pytest.mark.asyncio
async def test_create_plan_bundle_inflates_level_two_hazard_leg_by_fifty_percent():
    """Spec B3/B1: a leg crossing a level-2 area gets 1.5x travel time in matrix and legs."""
    sf = memory_factory()
    place = make_place(
        1,
        lat=30.32,
        lon=78.04,
        district_code="55",
        opening_hours="09:00-18:00",
        visit_minutes=30,
    )
    midpoint = ((30.3165 + place.lat) / 2.0, (78.0322 + place.lon) / 2.0)
    hazard = _hazard(2, polygon=polygon_around(midpoint[0], midpoint[1], delta=0.001))
    routing = FakeRoutingProvider(seconds=300.0, meters=2500.0)
    with sf() as session:
        add_places(session, [place])
        bundle = await create_plan_bundle(session, request(), routing, [hazard], RULES)

    assert [stop.place_id for stop in bundle.result.stops] == [1]
    stop = bundle.result.stops[0]
    assert stop.arrive_ts == START + timedelta(seconds=450)
    assert stop.depart_ts == START + timedelta(seconds=450 + 1800)
    assert [leg["seconds"] for leg in bundle.legs] == [450.0, 450.0]
    assert all("flood" in reason for leg in bundle.legs for reason in leg["reasons"])


@pytest.mark.asyncio
async def test_create_plan_bundle_reports_blocked_candidate_with_hazard_reason():
    """Spec B2/B4: blocked places never reach the solver and appear in not_included."""
    sf = memory_factory()
    safe = make_place(1, district_code="55", name="Safe Museum")
    blocked = make_place(2, district_code="49", name="Blocked Museum")
    hazard = _hazard(3, district_code="49")
    with sf() as session:
        add_places(session, [safe, blocked])
        bundle = await create_plan_bundle(
            session,
            request(),
            FakeRoutingProvider(seconds=300.0),
            [hazard],
            RULES,
        )

    assert [stop.place_id for stop in bundle.result.stops] == [1]
    assert len(bundle.result.not_included) == 1
    excluded = bundle.result.not_included[0]
    assert excluded.place_id == 2
    assert "flood" in excluded.reason
    assert "level 3" in excluded.reason


@pytest.mark.asyncio
async def test_create_plan_bundle_samples_short_hazard_start_boundary_for_candidates():
    """Spec B2: a hazard covering only a short gap at its start boundary still excludes."""
    sf = memory_factory()
    place = make_place(1, district_code="55", opening_hours="09:00-18:00")
    hazard = _hazard(
        3,
        polygon=polygon_around(place.lat, place.lon, delta=0.005),
        valid_from=datetime(2026, 12, 21, 9, 7),
        valid_to=datetime(2026, 12, 21, 9, 8),
    )
    with sf() as session:
        add_places(session, [place])
        bundle = await create_plan_bundle(
            session,
            request(),
            FakeRoutingProvider(seconds=300.0),
            [hazard],
            RULES,
        )

    assert bundle.result.stops == ()
    assert [item.place_id for item in bundle.result.not_included] == [1]
    assert "flood" in bundle.result.not_included[0].reason


@pytest.mark.asyncio
async def test_create_plan_bundle_marks_must_visit_blocked_candidate_reason():
    """Spec B3/B4: a must-visit blocked place is reported with the must-visit prefix."""
    sf = memory_factory()
    place = make_place(1, district_code="49", opening_hours="09:00-18:00")
    hazard = _hazard(3, district_code="49")
    with sf() as session:
        add_places(session, [place])
        bundle = await create_plan_bundle(
            session,
            request(must_visit_ids=(1,)),
            FakeRoutingProvider(seconds=300.0),
            [hazard],
            RULES,
        )

    assert bundle.result.stops == ()
    assert [item.place_id for item in bundle.result.not_included] == [1]
    assert "must-visit" in bundle.result.not_included[0].reason
    assert "flood" in bundle.result.not_included[0].reason
