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
    owned_itinerary_ids,
    record_itinerary_owner,
)
from app.api.schemas import (
    ItineraryCreate,
    ItineraryEventOut,
    ItineraryOut,
    MealChangeIn,
    PlanUpdatedEvent,
    ProgressIn,
)
from app.db import get_session_factory
from app.models import (
    Eatery,
    Itinerary,
    ItineraryEvent,
    ItineraryMeal,
    ItineraryStop,
    Place,
)
from app.planner.hours import load_time_rules
from app.planner.notifications import hub
from app.planner.optimizer import PlanRequest, _build_days
from app.planner.service import (
    create_plan_bundle,
    itinerary_response,
    plan_snapshot,
    save_new_itinerary,
)
from app.providers.base import NoSafeRouteError, RoutingProvider
from app.providers.routing_estimated import build_routing_provider
from app.timeutil import utcnow

_ORIGINAL_UTC_NOW = utcnow


def _current_time():
    if utcnow is not _ORIGINAL_UTC_NOW:
        return utcnow()
    from app import timeutil

    return timeutil.utcnow()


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


DbSession = Annotated[Session, Depends(get_db)]
RoutingDep = Annotated[RoutingProvider, Depends(get_routing)]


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
        diet=payload.diet,
    )
    try:
        bundle = await create_plan_bundle(session, request, routing)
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


@router.put("/{itinerary_id}/meals/{day_index}", response_model=ItineraryOut)
def change_meal(
    itinerary_id: int,
    day_index: int,
    payload: MealChangeIn,
    session: DbSession,
    auth_session: AuthDbSession,
    current_user: CurrentUserDep,
):
    from app.planner.meals import (
        diet_match_for,
        haversine_km,
        load_meal_rules,
        meal_rows_for_itinerary,
        pick_day_meal,
    )
    from app.risk.districts import get_district_index
    from app.risk.rules import load_rules
    from app.risk.scoring import risk_at
    from app.risk.store import load_hazard_states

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
    metadata = json.loads(itinerary.routing_metadata) if itinerary.routing_metadata else {}
    request_meta = metadata.get("request", {})
    plan_request = PlanRequest(
        base_lat=itinerary.base_lat,
        base_lon=itinerary.base_lon,
        start_ts=itinerary.start_ts,
        end_ts=itinerary.end_ts,
        interests=tuple(json.loads(itinerary.interests) if itinerary.interests else []),
        pace=itinerary.pace,
        must_visit_ids=tuple(request_meta.get("must_visit_ids", [])),
        max_daily_drive_seconds=int(
            request_meta.get("max_daily_drive_seconds", 8 * 3600)
        ),
        daily_start=request_meta.get("daily_start", "09:00"),
        daily_end=request_meta.get("daily_end", "19:00"),
        transport_mode=request_meta.get("transport_mode", "car"),
        diet=request_meta.get("diet", "any"),
    )
    time_rules = load_time_rules()
    days = _build_days(plan_request, time_rules)
    day = next((item for item in days if item.index == day_index), None)
    if day is None:
        raise HTTPException(status_code=404, detail="day not found")
    now = _current_time()
    if day.lunch_end is None or day.lunch_start is None:
        raise HTTPException(
            status_code=422,
            detail=f"Lunch break could not fit on day {day_index + 1}",
        )
    if now >= day.lunch_end:
        raise HTTPException(
            status_code=409,
            detail=f"Lunch on day {day_index + 1} has already ended",
        )
    place_ids = {stop.place_id for stop in stops}
    places_by_id = {
        int(place.id): place
        for place in session.query(Place).filter(Place.id.in_(place_ids)).all()
    } if place_ids else {}
    from app.planner.meals import day_anchor_for_itinerary

    anchor_lat, anchor_lon, anchor_name, _ = day_anchor_for_itinerary(
        session,
        itinerary,
        request=plan_request,
        day=day,
        stops=stops,
        places_by_id=places_by_id,
    )
    meal_rules = load_meal_rules()
    hazards = load_hazard_states(session)
    risk_rules = load_rules()
    diet = plan_request.diet if plan_request.diet in ("any", "veg", "non_veg") else "any"
    rows = meal_rows_for_itinerary(session, itinerary_id)
    existing = rows.get(day_index)
    before = plan_snapshot(session, itinerary)
    revert = payload.eatery_id is None and payload.custom_eatery is None
    planned = None
    if revert:
        planned = pick_day_meal(
            day=day,
            stops=stops,
            base_lat=plan_request.base_lat,
            base_lon=plan_request.base_lon,
            places_by_id=places_by_id,
            eateries=session.query(Eatery).order_by(Eatery.id).all(),
            hazards=hazards,
            risk_rules=risk_rules,
            meal_rules=meal_rules,
            diet=diet,
        )
        chosen_id = planned.get("eatery_id")
        chosen = session.get(Eatery, chosen_id) if chosen_id is not None else None
        if chosen is not None:
            reason = (
                f"Lunch on day {day_index + 1} reset to automatic pick: {chosen.name}"
            )
        else:
            reason = (
                f"Lunch on day {day_index + 1} reset to automatic snack advice"
            )
    else:
        manual_max = float(meal_rules.get("manual_max_distance_km", 15))
        if payload.custom_eatery is not None:
            custom = payload.custom_eatery
            if not -90.0 <= custom.lat <= 90.0 or not -180.0 <= custom.lon <= 180.0:
                raise HTTPException(status_code=422, detail="coordinates out of range")
            district = get_district_index().district_at(custom.lat, custom.lon)
            eatery = Eatery(
                source="user",
                osm_id=None,
                name=custom.name,
                amenity="restaurant",
                cuisine=None,
                diet_veg="unknown",
                lat=float(custom.lat),
                lon=float(custom.lon),
                district_code=district.lgd_code if district else None,
                opening_hours=str(
                    meal_rules.get("default_opening_hours") or "09:00-21:00"
                ),
                base_score=0.0,
            )
        else:
            eatery = session.get(Eatery, payload.eatery_id)
            if eatery is None:
                raise HTTPException(status_code=404, detail="eatery not found")
        distance = haversine_km(anchor_lat, anchor_lon, eatery.lat, eatery.lon)
        if distance > manual_max:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"{eatery.name} is {distance:.1f} km from {anchor_name}, "
                    f"farther than the {manual_max:g} km manual limit"
                ),
            )
        risk = risk_at(eatery, day.lunch_start, hazards, risk_rules)
        if risk.status == "blocked":
            detail = risk.reasons[0] if risk.reasons else "hazard warning"
            raise HTTPException(
                status_code=422,
                detail=f"{eatery.name} is blocked at lunch time: {detail}",
            )
        if payload.custom_eatery is not None:
            session.add(eatery)
            session.flush()
        auto = pick_day_meal(
            day=day,
            stops=stops,
            base_lat=plan_request.base_lat,
            base_lon=plan_request.base_lon,
            places_by_id=places_by_id,
            eateries=session.query(Eatery).order_by(Eatery.id).all(),
            hazards=hazards,
            risk_rules=risk_rules,
            meal_rules=meal_rules,
            diet=diet,
        )
        alt_ids = [
            int(item)
            for item in auto.get("alternatives", [])
            if int(item) != int(eatery.id)
        ]
        planned = {
            "day_index": day_index,
            "eatery_id": int(eatery.id),
            "source": "manual",
            "diet_match": diet_match_for(eatery, diet),
            "alternatives": alt_ids,
            "snack_needed": False,
            "snack_reason": str(
                meal_rules.get("water_message")
                or "The lunch stop is a suggestion, not a booking - carry water and snacks."
            ),
        }
        reason = f"Lunch on day {day_index + 1} changed to {eatery.name}"
    if existing is None:
        existing = ItineraryMeal(itinerary_id=itinerary_id, day_index=day_index)
        session.add(existing)
    existing.eatery_id = planned.get("eatery_id")
    existing.source = str(planned.get("source", "auto"))
    existing.diet_match = str(planned.get("diet_match", "n/a"))
    existing.alternatives = json.dumps(list(planned.get("alternatives", [])))
    existing.snack_needed = bool(planned.get("snack_needed", False))
    existing.snack_reason = planned.get("snack_reason")
    itinerary.version += 1
    session.flush()
    after = plan_snapshot(session, itinerary)
    session.add(
        ItineraryEvent(
            itinerary_id=itinerary_id,
            ts=_current_time(),
            trigger="meal_change",
            before=json.dumps(before),
            after=json.dumps(after),
            reason=reason,
        )
    )
    session.commit()
    hub.publish(
        itinerary_id,
        "plan_updated",
        PlanUpdatedEvent(
            itinerary_id=itinerary_id,
            version=itinerary.version,
            reason=reason,
            added_place_ids=[],
            removed_place_ids=[],
        ).model_dump(),
    )
    return itinerary_response(session, itinerary)
