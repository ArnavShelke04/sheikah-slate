"""In-process per-itinerary SSE notification hub."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import defaultdict

log = logging.getLogger(__name__)

STREAM_PING_SECONDS = 15.0


class PlanEventHub:
    def __init__(self, max_queue: int = 100) -> None:
        self._subscribers: dict[int, list[asyncio.Queue]] = defaultdict(list)
        self._max_queue = max_queue

    def subscribe(self, itinerary_id: int) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=self._max_queue)
        self._subscribers[itinerary_id].append(queue)
        return queue

    def unsubscribe(self, itinerary_id: int, queue: asyncio.Queue) -> None:
        queues = self._subscribers.get(itinerary_id)
        if not queues:
            return
        if queue in queues:
            queues.remove(queue)
        if not queues:
            self._subscribers.pop(itinerary_id, None)

    def publish(self, itinerary_id: int, event: str, payload: dict) -> None:
        for queue in list(self._subscribers.get(itinerary_id, [])):
            try:
                queue.put_nowait({"event": event, "data": payload})
            except asyncio.QueueFull:
                log.warning("Dropping SSE event for slow subscriber %s", itinerary_id)

    def subscriber_count(self, itinerary_id: int | None = None) -> int:
        if itinerary_id is None:
            return sum(len(queues) for queues in self._subscribers.values())
        return len(self._subscribers.get(itinerary_id, []))


async def _default_waiter(queue: asyncio.Queue, timeout: float):
    try:
        return await asyncio.wait_for(queue.get(), timeout=max(0.0, timeout))
    except TimeoutError:
        return None


async def event_stream(
    hub: PlanEventHub,
    itinerary_id: int,
    *,
    queue: asyncio.Queue | None = None,
    ping_seconds: float = STREAM_PING_SECONDS,
    clock=None,
    waiter=None,
):
    """Yield keepalive comments every ping_seconds and JSON SSE events."""
    clock = clock or time.monotonic
    waiter = waiter or _default_waiter
    queue = queue or hub.subscribe(itinerary_id)
    last = clock()
    try:
        while True:
            elapsed = clock() - last
            remaining = ping_seconds - elapsed
            if remaining <= 0:
                yield {"comment": "keep-alive"}
                last = clock()
                continue
            item = await waiter(queue, remaining)
            if item is None:
                yield {"comment": "keep-alive"}
                last = clock()
                continue

            yield {
                "event": item["event"],
                "data": json.dumps(item["data"]),
            }
    finally:
        hub.unsubscribe(itinerary_id, queue)


hub = PlanEventHub()
