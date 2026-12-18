"""B6: replanner re-solve preserves frozen stops and resets the daily base on later days."""

from __future__ import annotations

import math
from datetime import datetime, timedelta

import pytest

from app.models import ItineraryStop
from app.planner.optimizer import PlannedStop
from app.planner.replanner import Replanner, _request_from_itinerary
from app.providers.routing_estimated import EstimatedRoutingProvider
from app.risk.rules import load_rules
from tests.b_support import (
    RecordingHub,
    add_places,
    insert_itinerary,
    make_place,
    memory_factory,
)

RULES = load_rules()
MINUTE = 60


def _estimated_arrival(origin, destination, day_start: datetime) -> datetime:
    lat1, lon1 = map(math.radians, origin)
    lat2, lon2 = map(math.radians, destination)
    a = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    km = 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(a)))
    seconds = km * 1.4 * 1000.0 / (30.0 * 1000.0 / 3600.0)
    return day_start + timedelta(seconds=math.ceil(seconds))


def _planner(sf):
    return Replanner(
        sf,
        clock=lambda: datetime(2026, 12, 21, 16, 0),
        hub=RecordingHub(),
        routing=EstimatedRoutingProvider(),
        rules=RULES,
        solver_time_limit_seconds=0.5,
    )


@pytest.mark.asyncio
async def test_rung_resolve_multiday_uses_original_base_for_later_day():
    """Spec B6: after a frozen day-1 stop, the next day starts from the trip base."""
    sf = memory_factory()
    base = (30.3165, 78.0322)
    day0_place = make_place(
        1,
        name="Frozen Museum",
        lat=30.40,
        lon=78.0322,
        opening_hours="09:00-18:00",
        visit_minutes=30,
    )
    day1_place = make_place(
        2,
        name="Later Temple",
        category="temple",
        lat=30.60,
        lon=78.0322,
        score=100.0,
        opening_hours="09:00-18:00",
        visit_minutes=30,
    )
    frozen_stop = PlannedStop(
        1,
        0,
        0,
        datetime(2026, 12, 21, 17, 25),
        datetime(2026, 12, 21, 17, 55),
        "open",
    )
    later_stop = PlannedStop(
        2,
        1,
        1,
        datetime(2026, 12, 22, 10, 30),
        datetime(2026, 12, 22, 11, 0),
        "open",
    )
    with sf() as session:
        add_places(session, [day0_place, day1_place])
        itinerary = insert_itinerary(
            session,
            [day0_place, day1_place],
            stop_specs=[
                (1, frozen_stop.arrive_ts, frozen_stop.depart_ts),
                (2, later_stop.arrive_ts, later_stop.depart_ts),
            ],
        )
        request = _request_from_itinerary(itinerary)
        places = {1: day0_place, 2: day1_place}
        rows = list(session.query(ItineraryStop).all())
        outcome = await _planner(sf)._rung_resolve(
            session,
            request,
            [frozen_stop, later_stop],
            {1},
            set(),
            places,
            [],
            rows,
        )

    expected = _estimated_arrival(
        base, (day1_place.lat, day1_place.lon), datetime(2026, 12, 22, 9, 0)
    )
    assert outcome is not None
    assert outcome.rung == "resolve"
    assert len(outcome.stops) == 2
    assert outcome.stops[0] == frozen_stop
    new_day1 = outcome.stops[1]
    assert new_day1.place_id == 2
    assert new_day1.day_index == 1
    assert new_day1.arrive_ts == expected
    assert new_day1.depart_ts == expected + timedelta(minutes=30)
    assert outcome.not_included == []
