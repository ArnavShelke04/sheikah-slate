"""B7: itinerary SSE endpoint headers, keep-alives and subscriber cleanup."""

from __future__ import annotations

from datetime import datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import itineraries, stream
from app.planner.notifications import hub
from tests.b_support import add_places, insert_itinerary, make_places, memory_factory


def _client(session_factory) -> TestClient:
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
    return TestClient(app)


def _itinerary_id(session_factory) -> int:
    places = make_places(1)
    with session_factory() as session:
        add_places(session, places)
        itinerary = insert_itinerary(
            session,
            places,
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
            ],
        )
        return itinerary.id


def test_stream_endpoint_returns_event_stream_keepalive_and_cleans_up(monkeypatch):
    """Spec B7: /stream is text/event-stream, yields keep-alive and unsubscribes on close."""
    monkeypatch.setattr(stream, "STREAM_PING_SECONDS", 0.001)
    sf = memory_factory()
    itinerary_id = _itinerary_id(sf)
    with _client(sf) as client:
        with client.stream("GET", f"/itineraries/{itinerary_id}/stream") as response:
            assert response.status_code == 200
            lines = response.iter_lines()
            first_line = next(lines)
            assert first_line == ": keep-alive"
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers["cache-control"] == "no-cache"

    assert hub.subscriber_count(itinerary_id) == 0


def test_stream_endpoint_second_connection_also_cleans_up(monkeypatch):
    """Spec B7: a second stream call gets its own subscriber and leaves no queue behind."""
    monkeypatch.setattr(stream, "STREAM_PING_SECONDS", 0.001)
    sf = memory_factory()
    itinerary_id = _itinerary_id(sf)
    with _client(sf) as client:
        with client.stream("GET", f"/itineraries/{itinerary_id}/stream") as first:
            assert first.status_code == 200
            assert next(first.iter_lines()) == ": keep-alive"
        first_count = hub.subscriber_count(itinerary_id)
        with client.stream("GET", f"/itineraries/{itinerary_id}/stream") as second:
            assert second.status_code == 200
            assert next(second.iter_lines()) == ": keep-alive"
        second_count = hub.subscriber_count(itinerary_id)

    assert first_count == 0
    assert second_count == 0
    assert hub.subscriber_count(itinerary_id) == 0


def test_stream_endpoint_unknown_itinerary_returns_404(monkeypatch):
    """Spec B4/B7: streaming an unknown itinerary id fails with 404 and no subscriber."""
    monkeypatch.setattr(stream, "STREAM_PING_SECONDS", 0.001)
    sf = memory_factory()
    with _client(sf) as client:
        response = client.get("/itineraries/999/stream")

    assert response.status_code == 404
    assert hub.subscriber_count(999) == 0
