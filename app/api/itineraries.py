"""Itinerary planning, persistence, progress and audit API (B4)."""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.api.auth import (
    AuthDbSession,
    CurrentUserDep,
    OptionalUserDep,
    authorize_itinerary_access,
    get_or_create_itinerary_share,
    owned_itinerary_ids,
    record_itinerary_owner,
    resolve_share_token,
)
from app.api.schemas import (
    ItineraryCreate,
    ItineraryEventOut,
    ItineraryOut,
    ProgressIn,
    ShareLinkOut,
)
from app.db import get_session_factory
from app.models import Itinerary, ItineraryEvent, ItineraryStop, Place
from app.planner.optimizer import PlanRequest
from app.planner.service import (
    create_plan_bundle,
    itinerary_response,
    plan_snapshot,
    save_new_itinerary,
)
from app.providers.base import NoSafeRouteError, RoutingProvider
from app.providers.routing_estimated import build_routing_provider
from app.timeutil import utcnow

router = APIRouter(prefix="/itineraries", tags=["itineraries"])



def get_db():
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def get_routing(request: Request) -> RoutingProvider:
    shared = getattr(request.app.state, "routing", None)
    if shared is not None:
        return shared
    return build_routing_provider()


def get_dining(request: Request):
    return getattr(request.app.state, "dining", None)


DbSession = Annotated[Session, Depends(get_db)]
RoutingDep = Annotated[RoutingProvider, Depends(get_routing)]
DiningDep = Annotated[object, Depends(get_dining)]


@router.get("", response_model=list[ItineraryOut])
def list_itineraries(
    session: DbSession,
    auth_session: AuthDbSession,
    current_user: CurrentUserDep,
):
    allowed_ids = owned_itinerary_ids(auth_session, current_user)
    query = session.query(Itinerary).order_by(Itinerary.id.desc())
    if allowed_ids is not None:
        if not allowed_ids:
            return []
        query = query.filter(Itinerary.id.in_(allowed_ids))
    return [itinerary_response(session, row) for row in query.all()]


@router.post("", response_model=ItineraryOut, status_code=status.HTTP_201_CREATED)
async def create_itinerary(
    payload: ItineraryCreate,
    session: DbSession,
    routing: RoutingDep,
    auth_session: AuthDbSession,
    current_user: OptionalUserDep,
    dining: DiningDep,
):
    if payload.must_visit_ids:
        found = {
            row.id
            for row in session.query(Place)
            .filter(Place.id.in_(payload.must_visit_ids))
            .all()
        }
        if set(payload.must_visit_ids) - found:
            raise HTTPException(status_code=422, detail="unknown must-visit place id")
    request = PlanRequest(
        base_lat=payload.base_lat,
        base_lon=payload.base_lon,
        start_ts=payload.start_ts,
        end_ts=payload.end_ts,
        interests=tuple(payload.interests),
        pace=payload.pace,
        must_visit_ids=tuple(payload.must_visit_ids),
        max_daily_drive_seconds=payload.max_daily_drive_seconds,
        daily_start=payload.daily_start,
        daily_end=payload.daily_end,
        transport_mode=payload.transport_mode,
    )
    try:
        bundle = await create_plan_bundle(
            session, request, routing, dining_provider=dining
        )
        itinerary = save_new_itinerary(session, bundle)
        record_itinerary_owner(auth_session, itinerary.id, current_user)
        return itinerary_response(session, itinerary)
    except HTTPException:
        session.rollback()
        raise
    except NoSafeRouteError as exc:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        session.rollback()
        raise


@router.get("/shared/{share_token}", response_model=ItineraryOut)
def get_shared_itinerary(
    share_token: str,
    session: DbSession,
    auth_session: AuthDbSession,
):
    share = resolve_share_token(auth_session, share_token)
    if share is None:
        raise HTTPException(status_code=404, detail="shared itinerary not found")
    itinerary = session.get(Itinerary, share.itinerary_id)
    if itinerary is None:
        raise HTTPException(status_code=404, detail="shared itinerary not found")
    return itinerary_response(session, itinerary)


@router.get("/{itinerary_id}", response_model=ItineraryOut)
def get_itinerary(
    itinerary_id: int,
    session: DbSession,
    auth_session: AuthDbSession,
    current_user: OptionalUserDep,
):
    itinerary = session.get(Itinerary, itinerary_id)
    if itinerary is None:
        raise HTTPException(status_code=404, detail="itinerary not found")
    authorize_itinerary_access(auth_session, itinerary_id, current_user)
    return itinerary_response(session, itinerary)


@router.post("/{itinerary_id}/share", response_model=ShareLinkOut)
def create_share_link(
    itinerary_id: int,
    session: DbSession,
    auth_session: AuthDbSession,
    current_user: OptionalUserDep,
):
    itinerary = session.get(Itinerary, itinerary_id)
    if itinerary is None:
        raise HTTPException(status_code=404, detail="itinerary not found")
    authorize_itinerary_access(auth_session, itinerary_id, current_user)
    share = get_or_create_itinerary_share(auth_session, itinerary_id, current_user)
    return ShareLinkOut(
        itinerary_id=itinerary_id,
        share_token=share.share_token,
        share_url=f"/?share={share.share_token}",
    )


@router.post("/{itinerary_id}/progress", response_model=ItineraryOut)
def update_progress(
    itinerary_id: int,
    payload: ProgressIn,
    session: DbSession,
    auth_session: AuthDbSession,
    current_user: OptionalUserDep,
):
    itinerary = session.get(Itinerary, itinerary_id)
    if itinerary is None:
        raise HTTPException(status_code=404, detail="itinerary not found")
    authorize_itinerary_access(auth_session, itinerary_id, current_user)
    stops = (
        session.query(ItineraryStop)
        .filter(ItineraryStop.itinerary_id == itinerary_id)
        .order_by(ItineraryStop.seq)
        .all()
    )
    before = plan_snapshot(session, itinerary)
    changed = False
    for stop in stops:
        if stop.arrive_ts <= payload.ts and not stop.frozen:
            stop.frozen = True
            changed = True
    if changed:
        itinerary.version += 1
        session.flush()
        after = plan_snapshot(session, itinerary)
        session.add(
            ItineraryEvent(
                itinerary_id=itinerary.id,
                ts=utcnow(),
                trigger="progress",
                before=json.dumps(before),
                after=json.dumps(after),
                reason=f"Progress reported at {payload.ts.isoformat()}",
            )
        )
        session.commit()
    else:
        session.rollback()
    return itinerary_response(session, itinerary)


@router.post("/{itinerary_id}/replan", response_model=ItineraryOut)
async def replan_itinerary(
    itinerary_id: int,
    session: DbSession,
    auth_session: AuthDbSession,
    current_user: OptionalUserDep,
):
    itinerary = session.get(Itinerary, itinerary_id)
    if itinerary is None:
        raise HTTPException(status_code=404, detail="itinerary not found")
    authorize_itinerary_access(auth_session, itinerary_id, current_user)
    from app.planner.replanner import get_default_replanner

    replanner = get_default_replanner()
    try:
        await replanner.replan_now(session, itinerary_id, trigger="replan")
    except NoSafeRouteError as exc:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    refreshed = session.get(Itinerary, itinerary_id)
    if refreshed is None:
        raise HTTPException(status_code=404, detail="itinerary not found")
    return itinerary_response(session, refreshed)


@router.get("/{itinerary_id}/events", response_model=list[ItineraryEventOut])
def list_events(
    itinerary_id: int,
    session: DbSession,
    auth_session: AuthDbSession,
    current_user: OptionalUserDep,
):
    itinerary = session.get(Itinerary, itinerary_id)
    if itinerary is None:
        raise HTTPException(status_code=404, detail="itinerary not found")
    authorize_itinerary_access(auth_session, itinerary_id, current_user)
    events = (
        session.query(ItineraryEvent)
        .filter(ItineraryEvent.itinerary_id == itinerary_id)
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
