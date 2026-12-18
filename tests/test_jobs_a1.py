"""A1: APScheduler wiring, fixture polling, coarse grid batching and /health poll times."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.events import EventBus
from app.jobs import RiskPoller
from app.main import create_app
from app.models import Base, HazardState, Itinerary, ItineraryStop, Place, PlaceStatus
from app.providers.alerts_sachet import SachetAlertProvider
from app.providers.base import ForecastPoint
from app.providers.weather_openmeteo import OpenMeteoWeatherProvider
from app.risk.districts import load_districts
from app.risk.rules import load_rules
from app.risk.store import RiskEngine
from app.state import RuntimeState

START = datetime(2026, 12, 17, 12, 0)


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


class _FakeProviders:
    def __init__(self, alerts=None, weather=None) -> None:
        self.alerts = alerts or SachetAlertProvider(mock_mode=True)
        self.weather = weather or OpenMeteoWeatherProvider(mock_mode=True)

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_poller_drives_fixture_poll_updates_state_and_publishes_risk_changed():
    """Rule A1: one poll writes hazards, updates poll times and emits RiskChanged for stops."""
    factory = _memory_factory()
    chamoli_stop = Place(
        id=1,
        source="osm",
        name="Auli",
        category="viewpoint",
        lat=30.53,
        lon=79.56,
        district_code="47",
        elevation_m=2800.0,
        visit_minutes=60,
        base_score=8.0,
    )
    with factory() as session:
        session.add(chamoli_stop)
        itinerary = Itinerary(
            base_lat=30.3165,
            base_lon=78.0322,
            start_ts=START,
            end_ts=START + timedelta(days=1),
            pace="normal",
            version=1,
            status="active",
        )
        session.add(itinerary)
        session.flush()
        session.add(
            ItineraryStop(
                itinerary_id=itinerary.id,
                seq=0,
                place_id=1,
                arrive_ts=START + timedelta(hours=6),
                depart_ts=START + timedelta(hours=7),
            )
        )
        session.commit()

    bus = EventBus()
    queue = bus.subscribe()
    runtime = RuntimeState()
    engine = RiskEngine(load_districts(), load_rules(), event_bus=bus)
    poller = RiskPoller(
        factory,
        _FakeProviders(),
        engine,
        runtime_state=runtime,
        clock=lambda: START + timedelta(minutes=5),
    )

    event = await poller.poll_all()

    assert runtime.last_alert_poll == START + timedelta(minutes=5)
    assert runtime.last_weather_poll == START + timedelta(minutes=5)
    assert event is not None
    assert event.place_ids == [1]
    assert any("blizzard" in reason for reason in event.reasons[1])
    assert queue.get_nowait() == event

    with factory() as session:
        assert session.query(HazardState).count() == 12
        status_row = session.get(PlaceStatus, 1)
        assert status_row is not None
        assert status_row.status == "open"

    # Second identical poll writes no duplicate event.
    second = await poller.poll_all()
    assert second is None
    assert queue.empty()


@pytest.mark.asyncio
async def test_poller_weather_batches_places_and_handles_empty_db():
    """Rule A1: weather poll batches place coords in one call and handles empty place table."""
    factory = _memory_factory()
    calls: list[list[tuple[float, float]]] = []

    class _RecordingWeather:
        async def fetch_hourly(self, points: list[tuple[float, float]]) -> list[ForecastPoint]:
            calls.append(list(points))
            return []

    runtime = RuntimeState()
    engine = RiskEngine(load_districts(), load_rules(), event_bus=EventBus())
    poller = RiskPoller(
        factory,
        _FakeProviders(weather=_RecordingWeather()),
        engine,
        runtime_state=runtime,
        clock=lambda: START,
    )

    # Empty DB falls back to a single default coordinate.
    await poller.poll_weather()
    assert calls == [[(30.3165, 78.0322)]]

    # Multiple places in DB are sent in a single batched fetch_hourly call.
    with factory() as session:
        session.add_all(
            [
                Place(id=10, name="P1", lat=30.31, lon=78.03, district_code="49", base_score=1.0),
                Place(id=11, name="P2", lat=30.32, lon=78.04, district_code="49", base_score=1.0),
            ]
        )
        session.commit()

    await poller.poll_weather()
    assert calls[1] == [(30.31, 78.03), (30.32, 78.04)]
    assert runtime.last_weather_poll == START


def test_lifespan_starts_scheduler_and_poll_on_startup_updates_health(monkeypatch):
    """Rule A1: lifespan starts APScheduler jobs and populates /health when poll_on_startup=True."""
    from app.state import state as global_state

    prev_alert = global_state.last_alert_poll
    prev_weather = global_state.last_weather_poll
    prev_providers = dict(global_state.provider_status)
    settings = Settings(
        db_path=Settings().db_path,
        mock_mode=True,
        poll_on_startup=True,
        alert_poll_seconds=300,
        weather_poll_seconds=3600,
    )
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    monkeypatch.setattr("app.api.health.get_settings", lambda: settings)
    app = create_app()
    try:
        with TestClient(app) as client:
            response = client.get("/health")
            scheduler = app.state.scheduler
            job_ids = {job.id for job in scheduler.get_jobs()}

        assert response.status_code == 200
        body = response.json()
        assert body["mock_mode"] is True
        assert body["last_alert_poll"] is not None
        assert body["last_weather_poll"] is not None
        assert job_ids == {"poll_alerts", "poll_weather"}
    finally:
        global_state.last_alert_poll = prev_alert
        global_state.last_weather_poll = prev_weather
        global_state.provider_status = prev_providers
