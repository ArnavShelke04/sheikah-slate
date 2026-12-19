"""T5: owner meal changes validate, version, audit, publish SSE and preserve invalid cases."""

from __future__ import annotations

import json
from datetime import datetime

from fastapi.testclient import TestClient

from app.api import itineraries
from app.models import Eatery, Itinerary, ItineraryEvent, ItineraryMeal
from app.planner.meals import haversine_km
from app.risk.scoring import Hazard, format_reason
from app.risk.store import write_hazard_states
from tests.b_support import RecordingHub, memory_factory
from tests.t_support_dec19 import (
    make_app,
    make_eatery,
    memory_auth_factory,
    register,
    seed_meal_itinerary,
)

BEFORE_LUNCH = datetime(2026, 12, 21, 10, 0)
AFTER_LUNCH = datetime(2026, 12, 21, 13, 0)


def _setup_app(monkeypatch, *, clock=BEFORE_LUNCH, far_eatery=False):
    core_sf = memory_factory()
    auth_sf = memory_auth_factory()
    app, _engine = make_app(core_sf, auth_sf)
    monkeypatch.setattr("app.timeutil.utcnow", lambda: clock)
    hub = RecordingHub()
    monkeypatch.setattr(itineraries, "hub", hub)
    client = TestClient(app)
    user, headers = register(client, "owner@example.com")
    info = seed_meal_itinerary(core_sf, auth_sf, owner_id=user["id"])
    if far_eatery:
        with core_sf() as session:
            session.add(make_eatery(3, "Far Veg", 30.5, 78.2))
            session.commit()
    return app, core_sf, auth_sf, client, headers, user, info, hub


def _rows(core_sf, itinerary_id):
    with core_sf() as session:
        itinerary = session.get(Itinerary, itinerary_id)
        events = (
            session.query(ItineraryEvent)
            .filter_by(itinerary_id=itinerary_id)
            .order_by(ItineraryEvent.id)
            .all()
        )
        meals = (
            session.query(ItineraryMeal)
            .filter_by(itinerary_id=itinerary_id)
            .order_by(ItineraryMeal.day_index)
            .all()
        )
        return itinerary, events, meals


def test_meals_put_owner_change_bumps_version_once_writes_event_and_sse(monkeypatch):
    """Spec T5: owner change increments version by 1, writes meal_change event and SSE."""
    app, core_sf, _auth_sf, client, headers, _user, info, hub = _setup_app(monkeypatch)
    itinerary_id = info["itinerary_id"]
    with TestClient(app) as _:
        response = client.put(
            f"/itineraries/{itinerary_id}/meals/0",
            json={"eatery_id": 2},
            headers=headers,
        )

    itinerary, events, meals = _rows(core_sf, itinerary_id)
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == 2
    assert body["meals"][0]["eatery"]["id"] == 2
    assert body["meals"][0]["eatery"]["name"] == "Second Veg"
    assert body["meals"][0]["source"] == "manual"
    assert body["meals"][0]["diet_match"] == "tagged"
    assert body["meals"][0]["diet"] == "veg"
    assert body["meals"][0]["snack_needed"] is False
    assert body["meals"][0]["lunch_start"] == "2026-12-21T12:00:00"
    assert body["meals"][0]["lunch_end"] == "2026-12-21T13:00:00"
    assert itinerary.version == 2
    assert len(events) == 1
    assert events[0].trigger == "meal_change"
    assert events[0].reason == "Lunch on day 1 changed to Second Veg"
    assert json.loads(events[0].before)["meals"] == [
        {
            "day_index": 0,
            "eatery_id": 1,
            "source": "auto",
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
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 2, "manual")
    ]
    assert hub.events == [
        (
            itinerary_id,
            "plan_updated",
            {
                "itinerary_id": itinerary_id,
                "version": 2,
                "reason": "Lunch on day 1 changed to Second Veg",
                "added_place_ids": [],
                "removed_place_ids": [],
            },
        )
    ]


def test_meals_put_too_far_restaurant_returns_422_and_changes_nothing(monkeypatch):
    """Spec T5: manual eatery beyond manual_max_distance_km is 422 without side effects."""
    app, core_sf, _auth_sf, client, headers, _user, info, hub = _setup_app(
        monkeypatch, far_eatery=True
    )
    itinerary_id = info["itinerary_id"]
    distance = haversine_km(30.32, 78.04, 30.5, 78.2)
    distance_text = f"{distance:.1f}"

    with TestClient(app) as _:
        response = client.put(
            f"/itineraries/{itinerary_id}/meals/0",
            json={"eatery_id": 3},
            headers=headers,
        )

    itinerary, events, meals = _rows(core_sf, itinerary_id)
    assert response.status_code == 422
    assert response.json() == {
        "detail": (
            f"Far Veg is {distance_text} km from Doon Museum, "
            "farther than the 15 km manual limit"
        )
    }
    assert itinerary.version == 1
    assert events == []
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 1, "auto")
    ]
    assert hub.events == []


def test_meals_put_blocked_restaurant_returns_422_and_changes_nothing(monkeypatch):
    """Spec T5: an eatery blocked at lunchtime is rejected with the hazard reason."""
    app, core_sf, _auth_sf, client, headers, _user, info, hub = _setup_app(monkeypatch)
    itinerary_id = info["itinerary_id"]
    hazard = Hazard(
        hazard="landslide",
        level=3,
        source="sim",
        valid_from=datetime(2026, 12, 21, 11, 0),
        valid_to=datetime(2026, 12, 21, 14, 0),
        district_code="49",
    )
    with core_sf() as session:
        write_hazard_states(session, [hazard])
        session.commit()

    with TestClient(app) as _:
        response = client.put(
            f"/itineraries/{itinerary_id}/meals/0",
            json={"eatery_id": 2},
            headers=headers,
        )

    itinerary, events, meals = _rows(core_sf, itinerary_id)
    assert response.status_code == 422
    assert response.json() == {
        "detail": (
            "Second Veg is blocked at lunch time: "
            f"{format_reason(hazard)}"
        )
    }
    assert itinerary.version == 1
    assert events == []
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 1, "auto")
    ]
    assert hub.events == []


def test_meals_put_after_lunch_end_returns_409_and_changes_nothing(monkeypatch):
    """Spec T5: a meal change after the day's lunch slot ends is rejected with 409."""
    app, core_sf, _auth_sf, client, headers, _user, info, hub = _setup_app(
        monkeypatch, clock=AFTER_LUNCH
    )
    itinerary_id = info["itinerary_id"]

    with TestClient(app) as _:
        response = client.put(
            f"/itineraries/{itinerary_id}/meals/0",
            json={"eatery_id": 2},
            headers=headers,
        )

    itinerary, events, meals = _rows(core_sf, itinerary_id)
    assert response.status_code == 409
    assert response.json() == {"detail": "Lunch on day 1 has already ended"}
    assert itinerary.version == 1
    assert events == []
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 1, "auto")
    ]
    assert hub.events == []


def test_meals_put_null_reverts_manual_meal_to_auto_pick(monkeypatch):
    """Spec T5: eatery_id null reruns the picker, bumps version and records meal_change."""
    app, core_sf, _auth_sf, client, headers, _user, info, hub = _setup_app(monkeypatch)
    itinerary_id = info["itinerary_id"]
    with core_sf() as session:
        meal = (
            session.query(ItineraryMeal)
            .filter_by(itinerary_id=itinerary_id, day_index=0)
            .one()
        )
        meal.eatery_id = 2
        meal.source = "manual"
        meal.alternatives = json.dumps([1])
        session.commit()

    with TestClient(app) as _:
        response = client.put(
            f"/itineraries/{itinerary_id}/meals/0",
            json={"eatery_id": None},
            headers=headers,
        )

    itinerary, events, meals = _rows(core_sf, itinerary_id)
    assert response.status_code == 200
    assert response.json()["version"] == 2
    assert response.json()["meals"][0]["eatery"]["id"] == 1
    assert response.json()["meals"][0]["source"] == "auto"
    assert itinerary.version == 2
    assert len(events) == 1
    assert events[0].trigger == "meal_change"
    assert events[0].reason == "Lunch on day 1 reset to automatic pick: Auto Veg"
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 1, "auto")
    ]
    assert hub.events[-1][1] == "plan_updated"
    assert hub.events[-1][2]["version"] == 2
    assert hub.events[-1][2]["reason"] == (
        "Lunch on day 1 reset to automatic pick: Auto Veg"
    )


def test_meals_put_custom_eatery_saved_with_source_user(monkeypatch):
    """Spec T5: a custom restaurant is created as source=user, selected manually and versioned."""
    app, core_sf, _auth_sf, client, headers, _user, info, hub = _setup_app(monkeypatch)
    itinerary_id = info["itinerary_id"]

    with TestClient(app) as _:
        response = client.put(
            f"/itineraries/{itinerary_id}/meals/0",
            json={
                "custom_eatery": {
                    "name": "My Kitchen",
                    "lat": 30.325,
                    "lon": 78.045,
                }
            },
            headers=headers,
        )

    itinerary, events, meals = _rows(core_sf, itinerary_id)
    with core_sf() as session:
        custom = session.query(Eatery).filter_by(name="My Kitchen").one()
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == 2
    assert body["meals"][0]["eatery"]["id"] == 3
    assert body["meals"][0]["eatery"]["source"] == "user"
    assert body["meals"][0]["eatery"]["name"] == "My Kitchen"
    assert body["meals"][0]["eatery"]["diet_veg"] == "unknown"
    assert body["meals"][0]["eatery"]["opening_hours"] == "09:00-21:00"
    assert body["meals"][0]["eatery"]["district_code"] == "49"
    assert body["meals"][0]["source"] == "manual"
    assert (custom.id, custom.source, custom.osm_id) == (3, "user", None)
    assert (custom.lat, custom.lon) == (30.325, 78.045)
    assert itinerary.version == 2
    assert [row.trigger for row in events] == ["meal_change"]
    assert events[0].reason == "Lunch on day 1 changed to My Kitchen"
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 3, "manual")
    ]
    assert hub.events[-1][1] == "plan_updated"
    assert hub.events[-1][2]["version"] == 2


def test_meals_put_custom_too_far_returns_422_and_creates_no_eatery(monkeypatch):
    """Spec T5: invalid custom eatery is rejected before persisting any user row."""
    app, core_sf, _auth_sf, client, headers, _user, info, hub = _setup_app(monkeypatch)
    itinerary_id = info["itinerary_id"]

    with TestClient(app) as _:
        response = client.put(
            f"/itineraries/{itinerary_id}/meals/0",
            json={
                "custom_eatery": {
                    "name": "Too Far Kitchen",
                    "lat": 30.5,
                    "lon": 78.2,
                }
            },
            headers=headers,
        )

    itinerary, events, meals = _rows(core_sf, itinerary_id)
    with core_sf() as session:
        eateries = session.query(Eatery).order_by(Eatery.id).all()
    assert response.status_code == 422
    assert "Too Far Kitchen" in response.json()["detail"]
    assert "farther than the 15 km manual limit" in response.json()["detail"]
    assert [row.name for row in eateries] == ["Auto Veg", "Second Veg"]
    assert itinerary.version == 1
    assert events == []
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 1, "auto")
    ]
    assert hub.events == []


def test_meals_put_unknown_itinerary_eatery_and_day_return_404(monkeypatch):
    """Spec T5: unknown itinerary, unknown eatery and unknown day all return 404."""
    app, core_sf, _auth_sf, client, headers, _user, info, hub = _setup_app(monkeypatch)
    itinerary_id = info["itinerary_id"]

    with TestClient(app) as _:
        unknown_itinerary = client.put(
            "/itineraries/999/meals/0",
            json={"eatery_id": 2},
            headers=headers,
        )
        unknown_eatery = client.put(
            f"/itineraries/{itinerary_id}/meals/0",
            json={"eatery_id": 999},
            headers=headers,
        )
        unknown_day = client.put(
            f"/itineraries/{itinerary_id}/meals/5",
            json={"eatery_id": 2},
            headers=headers,
        )

    itinerary, events, meals = _rows(core_sf, itinerary_id)
    assert unknown_itinerary.status_code == 404
    assert unknown_itinerary.json() == {"detail": "itinerary not found"}
    assert unknown_eatery.status_code == 404
    assert unknown_eatery.json() == {"detail": "eatery not found"}
    assert unknown_day.status_code == 404
    assert unknown_day.json() == {"detail": "day not found"}
    assert itinerary.version == 1
    assert events == []
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 1, "auto")
    ]
    assert hub.events == []


def test_meals_put_non_owner_returns_403_and_changes_nothing(monkeypatch):
    """Spec T5/T6: a signed-in non-owner cannot change another traveler's meal."""
    app, core_sf, _auth_sf, client, headers, _user, info, hub = _setup_app(monkeypatch)
    itinerary_id = info["itinerary_id"]
    other = TestClient(app)
    _other_user, other_headers = register(other, "other@example.com")

    with TestClient(app) as _:
        response = other.put(
            f"/itineraries/{itinerary_id}/meals/0",
            json={"eatery_id": 2},
            headers=other_headers,
        )

    itinerary, events, meals = _rows(core_sf, itinerary_id)
    assert response.status_code == 403
    assert response.json() == {"detail": "not authorized to access this itinerary"}
    assert itinerary.version == 1
    assert events == []
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 1, "auto")
    ]
    assert hub.events == []
