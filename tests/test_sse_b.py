"""B7: in-process SSE hub, event stream keepalive and cleanup."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.planner.notifications import PlanEventHub, _default_waiter, event_stream


@pytest.mark.asyncio
async def test_plan_event_hub_publishes_to_every_itinerary_subscriber_only():
    """Spec B7: each subscriber for an itinerary gets the payload; other ids do not."""
    hub = PlanEventHub()
    first = hub.subscribe(1)
    second = hub.subscribe(1)
    other = hub.subscribe(2)
    hub.publish(1, "plan_updated", {"version": 2})

    assert first.get_nowait() == {
        "event": "plan_updated",
        "data": {"version": 2},
    }
    assert second.get_nowait() == {
        "event": "plan_updated",
        "data": {"version": 2},
    }
    assert other.empty()
    assert hub.subscriber_count(1) == 2
    assert hub.subscriber_count(2) == 1
    assert hub.subscriber_count() == 3


@pytest.mark.asyncio
async def test_plan_event_hub_unsubscribe_removes_queue_and_counts():
    """Spec B7: unsubscribing a queue stops delivery and cleans subscriber count."""
    hub = PlanEventHub()
    queue = hub.subscribe(1)
    hub.unsubscribe(1, queue)
    hub.publish(1, "risk_changed", {"place_ids": [1]})

    assert queue.empty()
    assert hub.subscriber_count(1) == 0
    assert hub.subscriber_count() == 0
    hub.unsubscribe(999, queue)


@pytest.mark.asyncio
async def test_plan_event_hub_full_queue_drops_event_without_raising():
    """Spec B7: a full subscriber queue drops newer events but keeps the first."""
    hub = PlanEventHub(max_queue=1)
    queue = hub.subscribe(1)
    hub.publish(1, "plan_updated", {"version": 2})
    hub.publish(1, "plan_updated", {"version": 3})

    assert queue.qsize() == 1
    assert queue.get_nowait()["data"] == {"version": 2}
    assert hub.subscriber_count(1) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event_name", "payload"),
    [
        ("plan_updated", {"itinerary_id": 4, "version": 2}),
        ("risk_changed", {"itinerary_id": 4, "place_ids": [7]}),
        ("no_safe_plan", {"itinerary_id": 4, "version": 3}),
    ],
)
async def test_event_stream_yields_sse_json_for_named_events(event_name, payload):
    """Spec B7: hub events become event/data SSE frames and close unsubscribes."""
    hub = PlanEventHub()
    queue = hub.subscribe(4)
    queue.put_nowait({"event": event_name, "data": payload})
    now = [0.0]

    async def waiter(inner, timeout):
        try:
            return inner.get_nowait()
        except asyncio.QueueEmpty:
            now[0] += timeout
            return None

    stream = event_stream(
        hub,
        4,
        queue=queue,
        ping_seconds=15.0,
        clock=lambda: now[0],
        waiter=waiter,
    )
    item = await anext(stream)
    await stream.aclose()

    assert item == {"event": event_name, "data": json.dumps(payload)}
    assert hub.subscriber_count(4) == 0


@pytest.mark.asyncio
async def test_event_stream_yields_keepalive_after_ping_interval():
    """Spec B7: an idle stream emits a keep-alive comment after 15 seconds."""
    hub = PlanEventHub()
    queue = hub.subscribe(9)
    now = [0.0]

    async def waiter(inner, timeout):
        now[0] += timeout
        return None

    stream = event_stream(
        hub,
        9,
        queue=queue,
        ping_seconds=15.0,
        clock=lambda: now[0],
        waiter=waiter,
    )
    first = await anext(stream)
    second = await anext(stream)
    await stream.aclose()

    assert first == {"comment": "keep-alive"}
    assert second == {"comment": "keep-alive"}
    assert now[0] == 30.0
    assert hub.subscriber_count(9) == 0


@pytest.mark.asyncio
async def test_event_stream_resets_ping_clock_after_event():
    """Spec B7: sending an event restarts the keepalive countdown."""
    hub = PlanEventHub()
    queue = hub.subscribe(3)
    queue.put_nowait({"event": "plan_updated", "data": {"version": 2}})
    now = [0.0]

    async def waiter(inner, timeout):
        try:
            return inner.get_nowait()
        except asyncio.QueueEmpty:
            now[0] += timeout
            return None

    stream = event_stream(
        hub,
        3,
        queue=queue,
        ping_seconds=15.0,
        clock=lambda: now[0],
        waiter=waiter,
    )
    event = await anext(stream)
    keepalive = await anext(stream)
    await stream.aclose()

    assert event["event"] == "plan_updated"
    assert keepalive == {"comment": "keep-alive"}
    assert now[0] == 15.0


@pytest.mark.asyncio
async def test_event_stream_second_call_uses_fresh_queue_and_cleanup():
    """Spec B7: two streams for one itinerary have independent queue cleanup."""
    hub = PlanEventHub()
    first_queue = hub.subscribe(5)
    second_queue = hub.subscribe(5)

    async def waiter(inner, timeout):
        return inner.get_nowait()

    first_stream = event_stream(
        hub,
        5,
        queue=first_queue,
        ping_seconds=15.0,
        clock=lambda: 0.0,
        waiter=waiter,
    )
    second_stream = event_stream(
        hub,
        5,
        queue=second_queue,
        ping_seconds=15.0,
        clock=lambda: 0.0,
        waiter=waiter,
    )
    hub.publish(5, "plan_updated", {"version": 2})
    first = await anext(first_stream)
    second = await anext(second_stream)
    await first_stream.aclose()

    assert first == second
    assert hub.subscriber_count(5) == 1
    await second_stream.aclose()
    assert hub.subscriber_count(5) == 0


@pytest.mark.asyncio
async def test_default_waiter_returns_none_on_timeout_and_item_when_ready():
    """Spec B7: default queue waiter returns None after timeout and items immediately."""
    queue: asyncio.Queue = asyncio.Queue()
    timeout_result = await _default_waiter(queue, 0.0)
    queue.put_nowait({"event": "plan_updated", "data": {"version": 2}})
    ready_result = await _default_waiter(queue, 1.0)

    assert timeout_result is None
    assert ready_result == {"event": "plan_updated", "data": {"version": 2}}
