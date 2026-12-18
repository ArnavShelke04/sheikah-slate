"""B6: replanner background worker lifecycle and event handling."""

from __future__ import annotations

import asyncio
from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import api_router
from app.events import RiskChanged
from app.planner.replanner import Replanner
from app.risk.rules import load_rules
from tests.b_support import FakeRoutingProvider, RecordingHub, memory_factory

RULES = load_rules()


class _StubBus:
    def __init__(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue()
        self.subscribed = 0
        self.unsubscribed: list[asyncio.Queue] = []

    def subscribe(self) -> asyncio.Queue:
        self.subscribed += 1
        return self.queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self.unsubscribed.append(queue)


def _planner(bus):
    return Replanner(
        memory_factory(),
        clock=lambda: datetime(2026, 12, 21, 8, 0),
        bus=bus,
        hub=RecordingHub(),
        routing=FakeRoutingProvider(seconds=600.0),
        rules=RULES,
        solver_time_limit_seconds=0.2,
    )


@pytest.mark.asyncio
async def test_replanner_worker_start_subscribes_and_stop_unsubscribes():
    """Spec B6: worker subscribes on start, handles queued events and cleans up on stop."""
    bus = _StubBus()
    planner = _planner(bus)
    handled: list[RiskChanged] = []
    received = asyncio.Event()

    async def fake_handle(event):
        handled.append(event)
        received.set()
        return []

    planner.handle_event = fake_handle
    task = planner.start()
    same_task = planner.start()
    event = RiskChanged(place_ids=[1], reasons={})
    bus.queue.put_nowait(event)
    await asyncio.wait_for(received.wait(), timeout=1.0)
    await planner.stop()
    await planner.stop()

    assert task is same_task
    assert handled == [event]
    assert bus.subscribed == 1
    assert bus.unsubscribed == [bus.queue]
    assert planner._task is None


@pytest.mark.asyncio
async def test_replanner_worker_continues_after_an_event_handler_failure():
    """Spec B6: a handler exception is logged and the next queued event still runs."""
    bus = _StubBus()
    planner = _planner(bus)
    handled: list[int] = []
    second_done = asyncio.Event()

    async def fake_handle(event):
        handled.append(event.place_ids[0])
        if len(handled) == 1:
            raise RuntimeError("transient handler failure")
        second_done.set()
        return []

    planner.handle_event = fake_handle
    planner.start()
    bus.queue.put_nowait(RiskChanged(place_ids=[1], reasons={}))
    bus.queue.put_nowait(RiskChanged(place_ids=[2], reasons={}))
    await asyncio.wait_for(second_done.wait(), timeout=1.0)
    await planner.stop()

    assert handled == [1, 2]
    assert planner._task is None


@pytest.mark.asyncio
async def test_replanner_worker_stop_when_idle_is_safe_and_unsubscribes():
    """Spec B6: stopping an idle worker cancels cleanly and unsubscribes exactly once."""
    bus = _StubBus()
    planner = _planner(bus)
    planner.start()
    await asyncio.sleep(0)
    await planner.stop()
    await planner.stop()

    assert bus.subscribed == 1
    assert bus.unsubscribed == [bus.queue]
    assert planner._task is None


def test_api_router_startup_starts_and_shutdown_stops_default_replanner(monkeypatch):
    """Spec B6/B7: including the API router starts the worker and stops it on shutdown."""
    calls: list[str] = []

    async def fake_start() -> None:
        calls.append("start")

    async def fake_stop() -> None:
        calls.append("stop")

    monkeypatch.setattr("app.planner.replanner.start_default_replanner", fake_start)
    monkeypatch.setattr("app.planner.replanner.stop_default_replanner", fake_stop)
    app = FastAPI()
    app.include_router(api_router)
    with TestClient(app) as client:
        running_calls = list(calls)
        response = client.get("/does-not-exist")

    assert set(running_calls) == {"start"}
    assert response.status_code == 404
    assert set(calls) == {"start", "stop"}
