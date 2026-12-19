"""T9: mock-mode veg plan, share, owner meal change, simulate and shared refresh."""

from __future__ import annotations

import asyncio
from datetime import datetime

from fastapi.testclient import TestClient

from app.config import Settings
from app.events import EventBus
from app.planner.replanner import Replanner
from app.providers.routing_estimated import EstimatedRoutingProvider
from app.risk.districts import get_district_index
from app.risk.rules import load_rules
from app.risk.store import RiskEngine
from tests.b_support import RecordingHub, make_place, memory_factory
from tests.t_support_dec19 import (
    make_app,
    make_eatery,
    memory_auth_factory,
    register,
)

PLAN_REQUEST = {
    "base_lat": 30.3165,
    "base_lon": 78.0322,
    "start_ts": "2026-12-21T09:00:00",
    "end_ts": "2026-12-21T19:00:00",
    "interests": ["museum"],
    "pace": "normal",
    "must_visit_ids": [],
    "max_daily_drive_seconds": 28800,
    "daily_start": "09:00",
    "daily_end": "19:00",
    "diet": "veg",
}


def _seed_core(core_sf):
    place = make_place(
        1,
        name="Doon Museum",
        category="museum",
        lat=30.32,
        lon=78.04,
        district_code="49",
        opening_hours="09:00-18:00",
        visit_minutes=45,
    )
    eateries = [
        make_eatery(
            1, "Doon Veg A", 30.3201, 78.0401, diet_veg="only", district_code="49"
        ),
        make_eatery(
            2, "Doon Veg B", 30.3202, 78.0402, diet_veg="only", district_code="49"
        ),
        make_eatery(
            3,
            "Haridwar Safe Veg",
            30.3165,
            78.0322,
            diet_veg="only",
            district_code="50",
        ),
    ]
    with core_sf() as session:
        session.add_all([place, *eateries])
        session.commit()


def test_e2e_veg_plan_share_change_meal_simulate_refreshes_owner_and_shared(monkeypatch):
    """Spec T9: mock mode veg plan, share, owner change, simulate updates both views."""
    core_sf = memory_factory()
    auth_sf = memory_auth_factory()
    bus = EventBus()
    risk_engine = RiskEngine(
        get_district_index(), load_rules(), event_bus=bus
    )
    settings = Settings(
        mock_mode=True,
        admin_token="test-admin-token",
        poll_on_startup=False,
    )
    app, _engine = make_app(
        core_sf,
        auth_sf,
        settings=settings,
        risk_engine=risk_engine,
    )
    monkeypatch.setattr(
        "app.timeutil.utcnow", lambda: datetime(2026, 12, 21, 10, 0)
    )
    _seed_core(core_sf)
    owner = TestClient(app)
    _user, owner_headers = register(owner, "owner@example.com")

    plan_response = owner.post(
        "/itineraries", json=PLAN_REQUEST, headers=owner_headers
    )
    plan = plan_response.json()
    itinerary_id = plan["id"]
    assert plan_response.status_code == 201
    assert plan["version"] == 1
    assert [stop["place_id"] for stop in plan["stops"]] == [1]
    assert [
        (
            meal["day_index"],
            meal["eatery"]["id"],
            meal["eatery"]["name"],
            meal["source"],
            meal["diet"],
            meal["diet_match"],
            meal["snack_needed"],
        )
        for meal in plan["meals"]
    ] == [(0, 1, "Doon Veg A", "auto", "veg", "tagged", False)]

    share_response = owner.post(
        f"/itineraries/{itinerary_id}/share", headers=owner_headers
    )
    token = share_response.json()["token"]
    anon = TestClient(app)
    shared_before = anon.get(f"/shared/{token}")
    assert share_response.status_code == 200
    assert shared_before.status_code == 200
    assert shared_before.json()["version"] == 1
    assert shared_before.json()["read_only"] is True
    assert shared_before.json()["meals"][0]["eatery"]["id"] == 1

    change_response = owner.put(
        f"/itineraries/{itinerary_id}/meals/0",
        json={"eatery_id": 2},
        headers=owner_headers,
    )
    assert change_response.status_code == 200
    assert change_response.json()["version"] == 2
    assert change_response.json()["meals"][0]["eatery"]["id"] == 2
    assert change_response.json()["meals"][0]["source"] == "manual"

    queue = bus.subscribe()
    simulate_response = owner.post(
        "/simulate",
        headers={"X-Admin-Token": "test-admin-token"},
        json={
            "district": "Dehradun",
            "hazard": "landslide",
            "level": 3,
            "valid_from": "2026-12-21T08:00:00",
            "valid_to": "2026-12-21T18:00:00",
            "reason": "Demo landslide",
        },
    )
    event = queue.get_nowait()
    bus.unsubscribe(queue)
    planner = Replanner(
        core_sf,
        clock=lambda: datetime(2026, 12, 21, 8, 0),
        hub=RecordingHub(),
        routing=EstimatedRoutingProvider(),
        rules=load_rules(),
        debounce_seconds=0,
        min_interval_seconds=0,
        solver_time_limit_seconds=1.0,
    )
    affected = asyncio.run(planner.handle_event(event))
    owner_view = owner.get(
        f"/itineraries/{itinerary_id}", headers=owner_headers
    )
    shared_view = anon.get(f"/shared/{token}")
    owner_events = owner.get(
        f"/itineraries/{itinerary_id}/events", headers=owner_headers
    )
    shared_events = anon.get(f"/shared/{token}/events")

    assert simulate_response.status_code == 201
    assert simulate_response.json()["district_code"] == "49"
    assert simulate_response.json()["published"] is True
    assert affected == [itinerary_id]
    expected_reason = (
        "Your chosen restaurant Doon Veg B is blocked by a landslide warning; "
        "switched to Haridwar Safe Veg"
    )
    assert owner_view.status_code == 200
    assert owner_view.json()["version"] == 3
    real_meal = owner_view.json()["meals"][0]
    assert (
        real_meal["eatery"]["id"],
        real_meal["eatery"]["name"],
        real_meal["source"],
    ) == (3, "Haridwar Safe Veg", "auto")
    assert shared_view.status_code == 200
    assert shared_view.json()["version"] == 3
    assert shared_view.json()["meals"] == owner_view.json()["meals"]
    assert owner_events.json()[-1]["reason"].endswith(expected_reason)
    assert shared_events.json() == owner_events.json()
