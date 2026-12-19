"""T4: replanner keeps valid manual meals and reverts invalid choices with reasons."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from app.events import RiskChanged
from app.models import Itinerary, ItineraryEvent, ItineraryMeal, ItineraryStop
from app.planner.meals import haversine_km
from app.planner.replanner import Replanner
from app.providers.routing_estimated import EstimatedRoutingProvider
from app.risk.rules import load_rules
from app.risk.scoring import Hazard
from app.risk.store import write_hazard_states
from tests.b_support import (
    FakeRoutingProvider,
    RecordingHub,
    add_places,
    insert_itinerary,
    make_place,
    memory_factory,
    polygon_around,
)
from tests.t_support_dec19 import make_eatery

RULES = load_rules()


def _planner(sf, *, hub=None, routing=None):
    return Replanner(
        sf,
        clock=lambda: datetime(2026, 12, 21, 8, 0),
        hub=hub or RecordingHub(),
        routing=routing or FakeRoutingProvider(seconds=600.0),
        rules=RULES,
        debounce_seconds=0,
        min_interval_seconds=0,
        freeze_minutes=45,
        solver_time_limit_seconds=0.5,
    )


def _rows(sf, itinerary_id):
    with sf() as session:
        itinerary = session.get(Itinerary, itinerary_id)
        stops = (
            session.query(ItineraryStop)
            .filter_by(itinerary_id=itinerary_id)
            .order_by(ItineraryStop.seq)
            .all()
        )
        meals = (
            session.query(ItineraryMeal)
            .filter_by(itinerary_id=itinerary_id)
            .order_by(ItineraryMeal.day_index)
            .all()
        )
        events = (
            session.query(ItineraryEvent)
            .filter_by(itinerary_id=itinerary_id)
            .order_by(ItineraryEvent.id)
            .all()
        )
        return itinerary, stops, meals, events


def _metadata_with_diet(raw: str, diet: str) -> str:
    metadata = json.loads(raw)
    metadata["request"]["diet"] = diet
    return json.dumps(metadata)


@pytest.mark.asyncio
async def test_replanner_meals_valid_manual_choice_survives_replan():
    """Spec T4: a manual choice still within range and unblocked is kept on replan."""
    sf = memory_factory()
    a = make_place(1, name="A Museum", category="museum", lat=30.32, lon=78.04, score=5.0)
    c = make_place(2, name="C Museum", category="museum", lat=30.325, lon=78.045, score=8.0)
    auto = make_eatery(1, "Auto Veg", 30.32, 78.04, district_code="49")
    manual = make_eatery(2, "Manual Veg", 30.33, 78.05, district_code="49")
    hazard = Hazard(
        hazard="landslide",
        level=3,
        source="sim",
        valid_from=datetime(2026, 12, 21, 8, 0),
        valid_to=datetime(2026, 12, 21, 12, 0),
        polygon=polygon_around(a.lat, a.lon, delta=0.0005),
    )
    with sf() as session:
        add_places(session, [a, c])
        session.add_all([auto, manual])
        session.flush()
        itinerary = insert_itinerary(
            session,
            [a, c],
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 10, 30))
            ],
        )
        itinerary_id = itinerary.id
        itinerary.end_ts = datetime(2026, 12, 21, 19, 0)
        itinerary.routing_metadata = _metadata_with_diet(
            itinerary.routing_metadata, "veg"
        )
        session.add(
            ItineraryMeal(
                itinerary_id=itinerary_id,
                day_index=0,
                eatery_id=2,
                source="manual",
                diet_match="tagged",
                alternatives=json.dumps([1]),
                snack_needed=False,
                snack_reason=(
                    "The lunch stop is a suggestion, not a booking - "
                    "carry water and snacks."
                ),
            )
        )
        write_hazard_states(session, [hazard])
        session.commit()
    planner = _planner(sf)
    affected = await planner.handle_event(RiskChanged(place_ids=[1], reasons={}))

    itinerary, stops, meals, events = _rows(sf, itinerary_id)
    assert affected == [itinerary_id]
    assert itinerary.version == 2
    assert [row.place_id for row in stops] == [2]
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 2, "manual")
    ]
    assert [row.trigger for row in events] == ["risk"]
    assert events[0].reason == (
        "Swapped A Museum for C Museum: landslide severe level 3 (sim), "
        "2026-12-21 08:00 to 2026-12-21 12:00 (risk changed)"
    )
    assert json.loads(events[0].before)["meals"] == [
        {
            "day_index": 0,
            "eatery_id": 2,
            "source": "manual",
            "diet_match": "tagged",
            "snack_needed": False,
        }
    ]
    assert json.loads(events[0].after)["meals"] == [
        {
            "day_index": 0,
            "eatery_id": 2,
            "source": "manual",
            "diet_match": "tagged",
            "snack_needed": False,
        }
    ]


@pytest.mark.asyncio
async def test_replanner_meals_blocked_manual_choice_reverts_to_auto_with_reason():
    """Spec T4: a manual choice blocked at lunch reverts to auto, reason in audit, version +1."""
    sf = memory_factory()
    place = make_place(
        1,
        name="Doon Museum",
        category="museum",
        lat=30.32,
        lon=78.04,
        district_code="50",
        opening_hours="09:00-18:00",
        visit_minutes=30,
    )
    safe = make_eatery(
        1, "Safe Veg", 30.3205, 78.0405, diet_veg="only", district_code="50"
    )
    blocked = make_eatery(
        2, "Blocked Veg", 30.32, 78.04, diet_veg="only", district_code="49"
    )
    hazard = Hazard(
        hazard="landslide",
        level=3,
        source="sim",
        valid_from=datetime(2026, 12, 21, 11, 0),
        valid_to=datetime(2026, 12, 21, 14, 0),
        district_code="49",
        reasons=("landslide warning",),
    )
    with sf() as session:
        add_places(session, [place])
        session.add_all([safe, blocked])
        session.flush()
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 10, 30))
            ],
        )
        itinerary_id = itinerary.id
        itinerary.end_ts = datetime(2026, 12, 21, 19, 0)
        itinerary.routing_metadata = _metadata_with_diet(
            itinerary.routing_metadata, "veg"
        )
        session.add(
            ItineraryMeal(
                itinerary_id=itinerary_id,
                day_index=0,
                eatery_id=2,
                source="manual",
                diet_match="tagged",
                alternatives=json.dumps([]),
                snack_needed=False,
                snack_reason=(
                    "The lunch stop is a suggestion, not a booking - "
                    "carry water and snacks."
                ),
            )
        )
        write_hazard_states(session, [hazard])
        session.commit()
    planner = _planner(
        sf, routing=EstimatedRoutingProvider()
    )
    affected = await planner.handle_event(
        RiskChanged(place_ids=[], reasons={})
    )

    itinerary, stops, meals, events = _rows(sf, itinerary_id)
    assert affected == [itinerary_id]
    assert itinerary.version == 2
    assert [row.place_id for row in stops] == [1]
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 1, "auto")
    ]
    assert [row.trigger for row in events] == ["risk"]
    assert events[0].reason == (
        "no safe plan: hold position or shelter until conditions improve; "
        "Your chosen restaurant Blocked Veg is blocked by a landslide warning; "
        "switched to Safe Veg"
    )
    assert json.loads(events[0].before)["version"] == 1
    assert json.loads(events[0].after)["version"] == 2
    assert json.loads(events[0].after)["meals"] == [
        {
            "day_index": 0,
            "eatery_id": 1,
            "source": "auto",
            "diet_match": "tagged",
            "snack_needed": False,
        }
    ]


@pytest.mark.asyncio
async def test_replanner_meals_manual_choice_too_far_reverts_to_auto_with_reason():
    """Spec T4: a manual choice more than manual_max_distance_km from the anchor reverts."""
    sf = memory_factory()
    place = make_place(
        1,
        name="Doon Museum",
        category="museum",
        lat=30.32,
        lon=78.04,
        district_code="49",
        opening_hours="09:00-18:00",
        visit_minutes=30,
    )
    safe = make_eatery(
        1, "Safe Veg", 30.3205, 78.0405, diet_veg="only", district_code="49"
    )
    far_manual = make_eatery(
        2, "Far Veg", 30.55, 78.25, diet_veg="only", district_code="49"
    )
    with sf() as session:
        add_places(session, [place])
        session.add_all([safe, far_manual])
        session.flush()
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 10, 30))
            ],
        )
        itinerary_id = itinerary.id
        itinerary.end_ts = datetime(2026, 12, 21, 19, 0)
        itinerary.routing_metadata = _metadata_with_diet(
            itinerary.routing_metadata, "veg"
        )
        session.add(
            ItineraryMeal(
                itinerary_id=itinerary_id,
                day_index=0,
                eatery_id=2,
                source="manual",
                diet_match="tagged",
                alternatives=json.dumps([]),
                snack_needed=False,
                snack_reason=(
                    "The lunch stop is a suggestion, not a booking - "
                    "carry water and snacks."
                ),
            )
        )
        session.commit()
    planner = _planner(sf, routing=EstimatedRoutingProvider())
    with sf() as session:
        changed = await planner.replan_now(session, itinerary_id)
    distance = haversine_km(30.32, 78.04, 30.55, 78.25)
    distance_text = f"{distance:.2f}".rstrip("0").rstrip(".")
    expected_tail = (
        f"Your chosen restaurant Far Veg is {distance_text} km from Doon Museum, "
        f"more than 15 km; switched to Safe Veg"
    )

    itinerary, stops, meals, events = _rows(sf, itinerary_id)
    assert changed is True
    assert itinerary.version == 2
    assert [row.place_id for row in stops] == [1]
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 1, "auto")
    ]
    assert [row.trigger for row in events] == ["replan"]
    assert events[0].reason.endswith(expected_tail)
