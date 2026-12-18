"""B4: itinerary API validation, persistence, progress and audit events."""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import itineraries, stream
from app.models import Itinerary, ItineraryEvent, ItineraryStop
from app.planner.replanner import Replanner
from app.providers.base import NoSafeRouteError
from app.risk.rules import load_rules
from app.risk.scoring import Hazard
from app.risk.store import write_hazard_states
from tests.b_support import (
    BASE,
    FakeRoutingProvider,
    RecordingHub,
    add_places,
    insert_itinerary,
    make_places,
    memory_factory,
)

RULES = load_rules()


def _make_client(session_factory, routing=None):
    app = FastAPI()
    app.include_router(itineraries.router)
    app.include_router(stream.router)

    def override_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[itineraries.get_db] = override_db
    app.dependency_overrides[itineraries.get_routing] = lambda: (
        routing or FakeRoutingProvider()
    )
    return TestClient(app)


def _payload(**overrides):
    body = {
        "base_lat": BASE[0],
        "base_lon": BASE[1],
        "start_ts": "2026-12-21T09:00:00",
        "end_ts": "2026-12-21T19:00:00",
        "interests": [],
        "pace": "normal",
        "must_visit_ids": [],
        "max_daily_drive_seconds": 28800,
        "daily_start": "09:00",
        "daily_end": "19:00",
    }
    body.update(overrides)
    return body


def test_create_itinerary_returns_201_with_plan_and_estimated_legs():
    """Spec B4/B1: planning persists and returns stops, legs and version 1."""
    sf = memory_factory()
    with sf() as session:
        add_places(
            session,
            [
                make_places(1)[0],
            ],
        )
    routing = FakeRoutingProvider(seconds=120.0, meters=2500.0)
    with _make_client(sf, routing) as client:
        response = client.post("/itineraries", json=_payload())

    assert response.status_code == 201
    body = response.json()
    assert body["id"] == 1
    assert body["version"] == 1
    assert body["status"] == "active"
    assert body["base_lat"] == BASE[0]
    assert body["base_lon"] == BASE[1]
    assert body["start_ts"] == "2026-12-21T09:00:00"
    assert body["end_ts"] == "2026-12-21T19:00:00"
    assert body["interests"] == []
    assert body["pace"] == "normal"
    assert body["must_visit_ids"] == []
    assert body["max_daily_drive_seconds"] == 28800
    assert body["daily_start"] == "09:00"
    assert body["daily_end"] == "19:00"
    assert body["routing_estimated"] is True
    assert body["routing_provider"] == "estimated"
    assert body["not_included"] == []
    assert body["notices"] == []
    assert body["stops"] == [
        {
            "place_id": 1,
            "name": "Place 01",
            "category": "museum",
            "lat": 30.3,
            "lon": 78.03,
            "seq": 0,
            "day_index": 0,
            "arrive_ts": "2026-12-21T09:02:00",
            "depart_ts": "2026-12-21T09:32:00",
            "frozen": False,
            "status": "open",
            "reasons": [],
        }
    ]
    assert len(body["legs"]) == 2
    assert [leg["from_place_id"] for leg in body["legs"]] == [None, 1]
    assert [leg["to_place_id"] for leg in body["legs"]] == [1, None]
    assert all(leg["estimated"] is True for leg in body["legs"])
    assert all(leg["seconds"] == 120.0 for leg in body["legs"])
    assert all(leg["meters"] == 2500.0 for leg in body["legs"])
    assert all(leg["reasons"] == [] for leg in body["legs"])
    assert all(leg["geometry"]["type"] == "LineString" for leg in body["legs"])
    assert routing.matrix_calls >= 1
    assert routing.route_calls == 1


def test_create_itinerary_persists_additive_columns_and_event():
    """Spec B4: itinerary, stop and created event columns are stored."""
    sf = memory_factory()
    with sf() as session:
        add_places(session, [make_places(1)[0]])
    with _make_client(sf, FakeRoutingProvider(seconds=120.0, meters=2500.0)) as client:
        response = client.post("/itineraries", json=_payload())

    assert response.status_code == 201
    with sf() as session:
        itinerary = session.get(Itinerary, 1)
        stop = session.query(ItineraryStop).filter_by(itinerary_id=1).one()
        event = session.query(ItineraryEvent).filter_by(itinerary_id=1).one()
        assert itinerary.version == 1
        assert itinerary.not_included == "[]"
        assert itinerary.routing_estimated is True
        assert itinerary.routing_provider == "estimated"
        metadata = json.loads(itinerary.routing_metadata)
        assert len(metadata["legs"]) == 2
        assert metadata["request"]["daily_start"] == "09:00"
        assert metadata["request"]["max_daily_drive_seconds"] == 28800
        assert metadata["notices"] == []
        assert stop.day_index == 0
        assert stop.leg_seconds == 120.0
        assert stop.leg_meters == 2500.0
        assert stop.leg_estimated is True
        assert json.loads(stop.leg_geometry)["type"] == "LineString"
        assert event.trigger == "created"
        assert event.reason == "Plan created"
        assert event.before is None
        assert json.loads(event.after)["version"] == 1


def test_create_itinerary_unknown_must_visit_returns_422():
    """Spec B4: must-visit ids must exist before planning."""
    sf = memory_factory()
    with sf() as session:
        add_places(session, [make_places(1)[0]])
    with _make_client(sf) as client:
        response = client.post("/itineraries", json=_payload(must_visit_ids=[999]))

    assert response.status_code == 422
    assert response.json()["detail"] == "unknown must-visit place id"


@pytest.mark.parametrize(
    "overrides",
    [
        {"end_ts": "2026-12-21T08:00:00"},
        {"start_ts": "2026-12-21T09:00:00Z"},
        {"base_lat": 95.0},
        {"base_lon": 181.0},
        {"max_daily_drive_seconds": 0},
        {"pace": "warp"},
    ],
)
def test_create_itinerary_invalid_payload_returns_422(overrides):
    """Spec B4: malformed dates, coordinates, limits and pace are rejected with 422."""
    sf = memory_factory()
    with _make_client(sf) as client:
        response = client.post("/itineraries", json=_payload(**overrides))

    assert response.status_code == 422


def test_create_itinerary_routing_no_safe_route_returns_422():
    """Spec B1/B4: an unroutable leg surfaces as 422 with the detail."""
    sf = memory_factory()
    with sf() as session:
        add_places(session, [make_places(1)[0]])
    routing = FakeRoutingProvider(route_error=NoSafeRouteError("leg crosses an avoid polygon"))
    with _make_client(sf, routing) as client:
        response = client.post("/itineraries", json=_payload())

    assert response.status_code == 422
    assert response.json()["detail"] == "leg crosses an avoid polygon"
    with sf() as session:
        assert session.query(Itinerary).count() == 0


def test_get_itinerary_unknown_id_returns_404():
    """Spec B4: unknown itinerary ids return 404 on plan, progress and events."""
    sf = memory_factory()
    with _make_client(sf) as client:
        assert client.get("/itineraries/999").status_code == 404
        assert client.post(
            "/itineraries/999/progress",
            json={"lat": 30.3, "lon": 78.0, "ts": "2026-12-21T10:00:00"},
        ).status_code == 404
        assert client.get("/itineraries/999/events").status_code == 404
        assert client.get("/itineraries/999/stream").status_code == 404
        assert client.post("/itineraries/999/replan").status_code == 404


def test_get_itinerary_returns_persisted_plan_and_current_risk_status():
    """Spec B4: GET recomputes current risk status; hazard changes are visible."""
    sf = memory_factory()
    place = make_places(1)[0]
    with sf() as session:
        add_places(session, [place])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[
                (
                    1,
                    datetime(2026, 12, 21, 10, 0),
                    datetime(2026, 12, 21, 10, 30),
                )
            ],
        )
        itinerary_id = itinerary.id
    hazard = Hazard(
        hazard="landslide",
        level=2,
        source="sim",
        valid_from=datetime(2026, 12, 21, 9, 30),
        valid_to=datetime(2026, 12, 21, 10, 45),
        district_code="49",
    )
    with sf() as session:
        write_hazard_states(session, [hazard])
    with _make_client(sf) as client:
        response = client.get(f"/itineraries/{itinerary_id}")
        second = client.get(f"/itineraries/{itinerary_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["version"] == 1
    assert body["stops"][0]["status"] == "caution"
    assert any("landslide" in reason for reason in body["stops"][0]["reasons"])
    assert second.json() == body


def test_progress_freezes_visited_stops_and_increments_version_once():
    """Spec B4/B6: reporting progress at 09:50 freezes only the 09:10 stop, version 2."""
    sf = memory_factory()
    places = make_places(2)
    with sf() as session:
        add_places(session, places)
        itinerary = insert_itinerary(
            session,
            places,
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
                (2, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30)),
            ],
        )
        itinerary_id = itinerary.id
    with _make_client(sf) as client:
        response = client.post(
            f"/itineraries/{itinerary_id}/progress",
            json={"lat": 30.31, "lon": 78.04, "ts": "2026-12-21T09:50:00"},
        )
        events = client.get(f"/itineraries/{itinerary_id}/events")

    assert response.status_code == 200
    body = response.json()
    assert body["version"] == 2
    assert [stop["frozen"] for stop in body["stops"]] == [True, False]
    rows = events.json()
    assert len(rows) == 1
    assert rows[0]["trigger"] == "progress"
    assert rows[0]["reason"] == "Progress reported at 2026-12-21T09:50:00"
    assert rows[0]["before"]["version"] == 1
    assert [stop["frozen"] for stop in rows[0]["before"]["stops"]] == [False, False]
    assert rows[0]["after"]["version"] == 2
    assert [stop["frozen"] for stop in rows[0]["after"]["stops"]] == [True, False]


def test_progress_repeat_does_not_increment_version_or_add_event():
    """Spec B4: repeated progress at the same or earlier time leaves no stale change."""
    sf = memory_factory()
    places = make_places(2)
    with sf() as session:
        add_places(session, places)
        itinerary = insert_itinerary(
            session,
            places,
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
                (2, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30)),
            ],
        )
        itinerary_id = itinerary.id
    with _make_client(sf) as client:
        client.post(
            f"/itineraries/{itinerary_id}/progress",
            json={"lat": 30.31, "lon": 78.04, "ts": "2026-12-21T09:50:00"},
        )
        repeat = client.post(
            f"/itineraries/{itinerary_id}/progress",
            json={"lat": 30.31, "lon": 78.04, "ts": "2026-12-21T09:50:00"},
        )
        earlier = client.post(
            f"/itineraries/{itinerary_id}/progress",
            json={"lat": 30.31, "lon": 78.04, "ts": "2026-12-21T09:00:00"},
        )
        events = client.get(f"/itineraries/{itinerary_id}/events")

    assert repeat.json()["version"] == 2
    assert earlier.json()["version"] == 2
    assert len(events.json()) == 1


def test_progress_invalid_timestamp_returns_422():
    """Spec B4: progress timestamps must be naive local datetime values."""
    sf = memory_factory()
    places = make_places(1)
    with sf() as session:
        add_places(session, places)
        itinerary = insert_itinerary(
            session,
            places,
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
            ],
        )
        itinerary_id = itinerary.id
    with _make_client(sf) as client:
        response = client.post(
            f"/itineraries/{itinerary_id}/progress",
            json={"lat": 30.31, "lon": 78.04, "ts": "2026-12-21T09:50:00Z"},
        )

    assert response.status_code == 422


def test_replan_endpoint_forces_replan_and_returns_updated_plan(monkeypatch):
    """Spec B4/B6: POST /replan runs a forced replan, persists version 2 and events."""
    sf = memory_factory()
    place = make_places(1)[0]
    with sf() as session:
        add_places(session, [place])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
            ],
        )
        itinerary_id = itinerary.id
        write_hazard_states(
            session,
            [
                Hazard(
                    hazard="landslide",
                    level=3,
                    source="sim",
                    valid_from=datetime(2026, 12, 21, 8, 0),
                    valid_to=datetime(2026, 12, 21, 20, 0),
                    district_code="49",
                )
            ],
        )
    hub = RecordingHub()
    planner = Replanner(
        sf,
        clock=lambda: datetime(2026, 12, 21, 8, 0),
        hub=hub,
        routing=FakeRoutingProvider(seconds=300.0),
        rules=RULES,
        solver_time_limit_seconds=0.3,
    )
    monkeypatch.setattr(
        "app.planner.replanner.get_default_replanner", lambda: planner
    )
    with _make_client(sf) as client:
        response = client.post(f"/itineraries/{itinerary_id}/replan")
        events = client.get(f"/itineraries/{itinerary_id}/events")

    assert response.status_code == 200
    body = response.json()
    assert body["version"] == 2
    assert body["stops"] == []
    assert [item["place_id"] for item in body["not_included"]] == [1]
    assert "landslide" in body["not_included"][0]["reason"]
    rows = events.json()
    assert len(rows) == 1
    assert rows[0]["trigger"] == "replan"
    assert rows[0]["before"]["version"] == 1
    assert rows[0]["after"]["version"] == 2
    assert [name for _, name, _ in hub.events] == ["no_safe_plan"]
