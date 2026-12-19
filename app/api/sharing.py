"""Shareable read-only itinerary links and owner share management."""

from __future__ import annotations

import json
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.api.auth import (
    AuthDbSession,
    CurrentUserDep,
)
from app.api.itineraries import get_db
from app.api.schemas import (
    ItineraryEventOut,
    ShareCreateIn,
    SharedItineraryOut,
    ShareOut,
)
from app.api.stream import itinerary_stream_response
from app.auth_db import ItineraryOwner, ItineraryShare
from app.models import Itinerary, ItineraryEvent
from app.planner.service import itinerary_response
from app.timeutil import utcnow

_ORIGINAL_UTC_NOW = utcnow


def _current_time():
    if utcnow is not _ORIGINAL_UTC_NOW:
        return utcnow()
    from app import timeutil

    return timeutil.utcnow()


router = APIRouter(tags=["sharing"])

DbSession = Annotated[Session, Depends(get_db)]

SHARED_NOT_FOUND = "shared itinerary not found"
OWNERLESS_MESSAGE = (
    "trips created while signed out can’t be shared; sign in and plan again"
)


def _share_out(row: ItineraryShare) -> ShareOut:
    return ShareOut(
        token=row.token,
        path=f"/?share={row.token}",
        created_at=row.created_at,
        expires_at=row.expires_at,
    )


def _is_active(row: ItineraryShare, now) -> bool:
    if row.revoked:
        return False
    return row.expires_at is None or row.expires_at > now


def _require_owner_for_share(
    auth_session: Session,
    itinerary_id: int,
    user,
    *,
    ownerless_message: bool = True,
) -> None:
    owner = auth_session.get(ItineraryOwner, itinerary_id)
    if owner is None:
        if ownerless_message:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=OWNERLESS_MESSAGE,
            )
        return
    if user.role != "admin" and owner.owner_user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="not authorized to share this itinerary",
        )


def _require_owner_mutation(
    auth_session: Session, itinerary_id: int, user
) -> None:
    _require_owner_for_share(auth_session, itinerary_id, user)


def resolve_share_token(auth_session: Session, token: str) -> int:
    now = _current_time()
    row = auth_session.get(ItineraryShare, token)
    if row is None or not _is_active(row, now):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=SHARED_NOT_FOUND,
            headers={"Cache-Control": "no-store"},
        )
    return int(row.itinerary_id)


@router.post("/itineraries/{itinerary_id}/share", response_model=ShareOut)
def create_share(
    itinerary_id: int,
    auth_session: AuthDbSession,
    current_user: CurrentUserDep,
    session: DbSession,
    payload: ShareCreateIn | None = None,
) -> ShareOut:
    itinerary = session.get(Itinerary, itinerary_id)
    if itinerary is None:
        raise HTTPException(status_code=404, detail="itinerary not found")
    _require_owner_for_share(
        auth_session, itinerary_id, current_user, ownerless_message=True
    )
    now = _current_time()
    active_rows = (
        auth_session.query(ItineraryShare)
        .filter(ItineraryShare.itinerary_id == itinerary_id)
        .order_by(ItineraryShare.created_at)
        .all()
    )
    regenerate = bool(payload.regenerate) if payload is not None else False
    active = [row for row in active_rows if _is_active(row, now)]
    if regenerate:
        for row in active:
            row.revoked = True
    elif active:
        return _share_out(active[0])
    for row in active_rows:
        if row not in active:
            row.revoked = True
    row = ItineraryShare(
        token=secrets.token_urlsafe(24),
        itinerary_id=itinerary_id,
        created_by=current_user.id,
        created_at=now,
        expires_at=None,
        revoked=False,
    )
    auth_session.add(row)
    auth_session.commit()
    auth_session.refresh(row)
    return _share_out(row)


@router.get("/itineraries/{itinerary_id}/share", response_model=ShareOut)
def get_share(
    itinerary_id: int,
    auth_session: AuthDbSession,
    current_user: CurrentUserDep,
    session: DbSession,
) -> ShareOut:
    itinerary = session.get(Itinerary, itinerary_id)
    if itinerary is None:
        raise HTTPException(status_code=404, detail="itinerary not found")
    _require_owner_for_share(auth_session, itinerary_id, current_user)
    now = _current_time()
    rows = (
        auth_session.query(ItineraryShare)
        .filter(ItineraryShare.itinerary_id == itinerary_id)
        .order_by(ItineraryShare.created_at)
        .all()
    )
    for row in reversed(rows):
        if _is_active(row, now):
            return _share_out(row)
    raise HTTPException(status_code=404, detail="no active share link")


@router.delete("/itineraries/{itinerary_id}/share")
def revoke_share(
    itinerary_id: int,
    auth_session: AuthDbSession,
    current_user: CurrentUserDep,
    session: DbSession,
) -> dict:
    itinerary = session.get(Itinerary, itinerary_id)
    if itinerary is None:
        raise HTTPException(status_code=404, detail="itinerary not found")
    _require_owner_for_share(auth_session, itinerary_id, current_user)
    rows = (
        auth_session.query(ItineraryShare)
        .filter(ItineraryShare.itinerary_id == itinerary_id)
        .all()
    )
    for row in rows:
        row.revoked = True
    auth_session.commit()
    return {"status": "revoked"}


def _resolve_shared(
    session: Session,
    auth_session: Session,
    token: str,
) -> Itinerary:
    itinerary_id = resolve_share_token(auth_session, token)
    itinerary = session.get(Itinerary, itinerary_id)
    if itinerary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=SHARED_NOT_FOUND,
            headers={"Cache-Control": "no-store"},
        )
    return itinerary


@router.get("/shared/{token}", response_model=SharedItineraryOut)
def get_shared_itinerary(
    token: str,
    response: Response,
    session: DbSession,
    auth_session: AuthDbSession,
) -> SharedItineraryOut:
    response.headers["Cache-Control"] = "no-store"
    itinerary = _resolve_shared(session, auth_session, token)
    data = itinerary_response(session, itinerary)
    payload = {
        "id": data["id"],
        "version": data["version"],
        "status": data["status"],
        "start_ts": data["start_ts"],
        "end_ts": data["end_ts"],
        "transport_mode": data["transport_mode"],
        "stops": data["stops"],
        "legs": data["legs"],
        "not_included": data["not_included"],
        "meals": data["meals"],
        "read_only": True,
    }
    return SharedItineraryOut.model_validate(payload)


@router.get("/shared/{token}/events", response_model=list[ItineraryEventOut])
def get_shared_events(
    token: str,
    response: Response,
    session: DbSession,
    auth_session: AuthDbSession,
) -> list[ItineraryEventOut]:
    response.headers["Cache-Control"] = "no-store"
    itinerary = _resolve_shared(session, auth_session, token)
    events = (
        session.query(ItineraryEvent)
        .filter(ItineraryEvent.itinerary_id == itinerary.id)
        .order_by(ItineraryEvent.id)
        .all()
    )
    return [
        ItineraryEventOut(
            id=row.id,
            ts=row.ts,
            trigger=row.trigger,
            before=json.loads(row.before) if row.before else None,
            after=json.loads(row.after) if row.after else None,
            reason=row.reason,
        )
        for row in events
    ]


@router.get("/shared/{token}/stream")
async def stream_shared_itinerary(
    token: str,
    session: DbSession,
    auth_session: AuthDbSession,
):
    itinerary = _resolve_shared(session, auth_session, token)
    return itinerary_stream_response(itinerary.id)


__all__ = ["_require_owner_mutation", "router", "resolve_share_token"]
