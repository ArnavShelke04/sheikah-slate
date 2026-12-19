"""SSE itinerary stream endpoint (B7)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sse_starlette.sse import EventSourceResponse

from app.api.auth import AuthDbSession, OptionalUserDep, authorize_itinerary_access
from app.api.itineraries import get_db
from app.models import Itinerary
from app.planner.notifications import STREAM_PING_SECONDS, event_stream, hub

router = APIRouter(prefix="/itineraries", tags=["stream"])

DbSession = Annotated[Session, Depends(get_db)]


def itinerary_stream_response(itinerary_id: int) -> EventSourceResponse:
    async def generator():
        queue = hub.subscribe(itinerary_id)
        async for item in event_stream(
            hub,
            itinerary_id,
            queue=queue,
            ping_seconds=STREAM_PING_SECONDS,
        ):
            yield item

    return EventSourceResponse(
        generator(),
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{itinerary_id}/stream")
async def stream_itinerary(
    itinerary_id: int,
    session: DbSession,
    auth_session: AuthDbSession,
    current_user: OptionalUserDep,
):
    itinerary = session.get(Itinerary, itinerary_id)
    if itinerary is None:
        raise HTTPException(status_code=404, detail="itinerary not found")
    authorize_itinerary_access(auth_session, itinerary_id, current_user)
    return itinerary_stream_response(itinerary.id)
