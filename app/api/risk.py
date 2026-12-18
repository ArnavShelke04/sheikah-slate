"""Risk GeoJSON, place risk evaluation and manual overrides endpoints (A4)."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.places import get_places, parse_bbox
from app.api.schemas import (
    DistrictRiskCollection,
    DistrictRiskFeature,
    DistrictRiskProperties,
    OverrideCreate,
    RiskPlaceOut,
)
from app.db import get_session_factory
from app.events import EventBus, bus
from app.models import Place
from app.planner.active import active_eval_times
from app.risk.districts import get_district_index, norm_name
from app.risk.rules import load_rules
from app.risk.scoring import Hazard, risk_at
from app.risk.store import RiskEngine, load_hazard_states, recompute_place_status
from app.timeutil import utcnow

router = APIRouter(tags=["risk"])


def get_db():
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def get_event_bus() -> EventBus:
    return bus


DbSession = Annotated[Session, Depends(get_db)]
BusDep = Annotated[EventBus, Depends(get_event_bus)]


def _strip_tz(value: datetime | None) -> datetime:
    if value is None:
        return utcnow()
    return value.replace(tzinfo=None)


def _point_box_polygon(lat: float, lon: float, delta: float = 0.0001) -> str:
    return json.dumps(
        {
            "type": "Polygon",
            "coordinates": [
                [
                    [lon - delta, lat - delta],
                    [lon + delta, lat - delta],
                    [lon + delta, lat + delta],
                    [lon - delta, lat + delta],
                    [lon - delta, lat - delta],
                ]
            ],
        }
    )


@router.get("/risk/districts", response_model=DistrictRiskCollection)
def get_risk_districts(
    session: DbSession,
    state: str | None = None,
    at: datetime | None = None,
) -> DistrictRiskCollection:
    target_ts = _strip_tz(at)
    index = get_district_index()
    rules = load_rules()
    hazards = load_hazard_states(session)
    state_filter = norm_name(state) if state else ""

    features: list[DistrictRiskFeature] = []
    for district in index.districts:
        if state_filter and norm_name(district.state) != state_filter:
            continue
        active = [
            h
            for h in hazards
            if h.district_code == district.lgd_code
            and h.valid_from <= target_ts < h.valid_to
            and (h.level > 0 or h.source == "override")
        ]
        overrides = [h for h in active if h.source == "override"]
        if overrides:
            level = max(overrides, key=lambda h: (h.level, h.valid_from)).level
        elif active:
            level = max(h.level for h in active)
        else:
            level = 0
        hazard_items = [
            {
                "hazard": h.hazard,
                "level": h.level,
                "source": h.source,
                "valid_from": h.valid_from.isoformat(),
                "valid_to": h.valid_to.isoformat(),
                "reasons": list(h.reasons),
            }
            for h in active
        ]
        features.append(
            DistrictRiskFeature(
                geometry=district.geometry,
                properties=DistrictRiskProperties(
                    lgd_code=district.lgd_code,
                    name=district.name,
                    state=district.state,
                    level=level,
                    status=rules.status_for_level(level),
                    hazards=hazard_items,
                ),
            )
        )
    return DistrictRiskCollection(features=features)


@router.get("/risk/places", response_model=list[RiskPlaceOut])
def get_risk_places(
    session: DbSession,
    bbox: str | None = None,
    at: datetime | None = None,
) -> list[RiskPlaceOut]:
    target_ts = _strip_tz(at)
    parsed_bbox = parse_bbox(bbox)
    places = get_places(session, parsed_bbox)
    hazards = load_hazard_states(session)
    rules = load_rules()
    out: list[RiskPlaceOut] = []
    for place in places:
        risk = risk_at(place, target_ts, hazards, rules)
        out.append(
            RiskPlaceOut(
                place_id=place.id,
                name=place.name,
                district_code=place.district_code,
                at=target_ts,
                level=risk.level,
                status=risk.status,
                reasons=risk.reasons,
            )
        )
    return out


@router.post("/overrides", status_code=status.HTTP_201_CREATED)
def create_override(
    payload: OverrideCreate,
    session: DbSession,
    event_bus: BusDep,
) -> dict:
    index = get_district_index()
    rules = load_rules()
    district_code = payload.district_code
    polygon_text = json.dumps(payload.polygon) if payload.polygon is not None else None

    if payload.place_id is not None:
        place = session.get(Place, payload.place_id)
        if place is None:
            raise HTTPException(status_code=404, detail="place not found")
        polygon_text = _point_box_polygon(place.lat, place.lon)
        district_code = None
    elif district_code is not None:
        if district_code not in {d.lgd_code for d in index.districts}:
            raise HTTPException(status_code=404, detail=f"unknown district_code {district_code}")

    valid_from = _strip_tz(payload.valid_from)
    valid_to = _strip_tz(payload.valid_to)
    reason_text = payload.reason or f"manual override {payload.hazard} level {payload.level}"
    override_hazard = Hazard(
        hazard=payload.hazard,
        level=payload.level,
        source="override",
        valid_from=valid_from,
        valid_to=valid_to,
        district_code=district_code,
        polygon=polygon_text,
        alert_id=f"override:{uuid.uuid4().hex[:10]}",
        sources=("override",),
        reasons=(reason_text,),
    )
    existing = load_hazard_states(session)
    new_hazards = list(existing) + [override_hazard]

    places = session.query(Place).order_by(Place.id).all()
    eval_times = active_eval_times(session, now=valid_from)
    if not eval_times:
        eval_times = {p.id: [valid_from] for p in places}

    engine = RiskEngine(index, rules, event_bus=event_bus)
    event = engine.apply_poll(session, new_hazards, places=places, eval_times=eval_times)
    if places:
        at_by_place = {
            p.id: (eval_times[p.id][0] if p.id in eval_times else valid_from)
            for p in places
        }
        recompute_place_status(
            session,
            places,
            new_hazards,
            at_by_place,
            rules,
            engine.hysteresis,
            persist=True,
        )
    return {
        "status": "ok",
        "alert_id": override_hazard.alert_id,
        "level": override_hazard.level,
        "published": event is not None,
        "changed_place_ids": event.place_ids if event else [],
    }
