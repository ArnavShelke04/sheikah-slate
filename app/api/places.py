"""Places read helper and /places, /geocode endpoints (A2 / A4)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.api.schemas import GeoResultOut, PlaceOut
from app.config import get_settings
from app.db import get_session_factory
from app.models import Place
from app.providers import build_providers
from app.risk.rules import load_rules
from app.risk.scoring import risk_at
from app.risk.store import load_hazard_states
from app.timeutil import utcnow

router = APIRouter(tags=["places"])


def get_db():
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def get_geocoder(request: Request):
    providers = getattr(request.app.state, "providers", None)
    if providers is not None:
        return providers.geocoder
    return build_providers(get_settings()).geocoder


DbSession = Annotated[Session, Depends(get_db)]
GeocoderDep = Annotated[object, Depends(get_geocoder)]


def parse_bbox(raw: str | None) -> tuple[float, float, float, float] | None:
    if raw is None or not raw.strip():
        return None
    parts = [part.strip() for part in raw.split(",")]
    if len(parts) != 4:
        raise HTTPException(status_code=422, detail="bbox must be south,west,north,east")
    try:
        south, west, north, east = (float(x) for x in parts)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="bbox values must be numeric") from exc
    if south > north or west > east:
        raise HTTPException(status_code=422, detail="bbox south<=north and west<=east required")
    return south, west, north, east


def get_places(
    session: Session,
    bbox: tuple[float, float, float, float] | None = None,
    *,
    category: str | None = None,
    min_score: float | None = None,
) -> list[Place]:
    """Read places with optional bbox (south, west, north, east), category and min_score."""
    query = session.query(Place).order_by(Place.id)
    if bbox is not None:
        south, west, north, east = bbox
        query = query.filter(
            Place.lat >= south,
            Place.lat <= north,
            Place.lon >= west,
            Place.lon <= east,
        )
    if category is not None and category.strip():
        query = query.filter(Place.category == category.strip().lower())
    if min_score is not None:
        query = query.filter(Place.base_score >= float(min_score))
    return query.all()


@router.get("/places", response_model=list[PlaceOut])
def list_places(
    session: DbSession,
    bbox: str | None = None,
    category: str | None = None,
    min_score: float | None = None,
) -> list[PlaceOut]:
    parsed_bbox = parse_bbox(bbox)
    rows = get_places(session, parsed_bbox, category=category, min_score=min_score)
    hazards = load_hazard_states(session)
    rules = load_rules()
    now = utcnow()
    out: list[PlaceOut] = []
    for place in rows:
        risk = risk_at(place, now, hazards, rules)
        out.append(
            PlaceOut(
                id=place.id,
                source=place.source,
                osm_id=place.osm_id,
                name=place.name,
                category=place.category,
                lat=place.lat,
                lon=place.lon,
                district_code=place.district_code,
                elevation_m=place.elevation_m,
                opening_hours=place.opening_hours,
                visit_minutes=place.visit_minutes,
                base_score=place.base_score,
                status=risk.status,
                reasons=risk.reasons,
            )
        )
    return out


@router.get("/geocode", response_model=list[GeoResultOut])
async def geocode_search(
    geocoder: GeocoderDep,
    q: str = Query(..., min_length=1),
    limit: int = Query(5, ge=1, le=20),
) -> list[GeoResultOut]:
    results = await geocoder.search(q.strip(), limit=limit)
    return [
        GeoResultOut(
            name=item.name,
            lat=item.lat,
            lon=item.lon,
            country=item.country,
            admin1=item.admin1,
            elevation_m=item.elevation_m,
            timezone=item.timezone,
        )
        for item in results
    ]
