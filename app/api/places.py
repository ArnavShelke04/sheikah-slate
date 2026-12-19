"""Places read helper and /places, /geocode endpoints (A2 / A4)."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.auth import OptionalUserDep
from app.api.schemas import GeoResultOut, PlaceOut
from app.config import get_settings
from app.db import get_session_factory
from app.models import Place
from app.providers import build_providers
from app.risk.districts import get_district_index, norm_name, store_districts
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


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    earth_m = 6_371_008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * earth_m * math.asin(min(1.0, math.sqrt(a)))


def seed_places_from_file(session: Session, path: Path, *, dedupe_radius_m: float = 50.0) -> int:
    """Load district polygons and seed places from a JSON file idempotently."""
    store_districts(session, get_district_index())
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, list) or not payload:
        raise ValueError("seed file must contain a non-empty list")

    existing = session.query(Place).all()
    added = 0
    for entry in payload:
        lat, lon = float(entry["lat"]), float(entry["lon"])
        matched = next(
            (
                p
                for p in existing
                if (entry.get("osm_id") and p.osm_id == entry.get("osm_id"))
                or (
                    norm_name(p.name) == norm_name(entry["name"])
                    and _haversine_meters(p.lat, p.lon, lat, lon) <= dedupe_radius_m
                )
            ),
            None,
        )
        if matched is not None:
            continue
        place = Place(
            source=str(entry.get("source", "osm")),
            osm_id=entry.get("osm_id"),
            name=str(entry["name"]),
            category=str(entry.get("category", "attraction")),
            lat=lat,
            lon=lon,
            district_code=str(entry["district_code"]),
            elevation_m=entry.get("elevation_m"),
            opening_hours=entry.get("opening_hours") or "09:00-18:00",
            visit_minutes=int(entry.get("visit_minutes", 60)),
            base_score=float(entry.get("base_score", 5.0)),
        )
        session.add(place)
        existing.append(place)
        added += 1
    session.commit()
    return added


def seed_eateries_from_file(session, path, *, dedupe_radius_m: float = 50.0) -> int:
    """Compatibility wrapper; eatery seeding lives in app.api.eateries."""
    from app.api.eateries import seed_eateries_from_file as _seed

    return _seed(session, path, dedupe_radius_m=dedupe_radius_m)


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


class CustomPlaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    lat: float
    lon: float
    category: str = "attraction"
    visit_minutes: int = Field(default=60, gt=0, le=1440)


@router.post("/places/custom", response_model=PlaceOut, status_code=201)
def create_custom_place(
    payload: CustomPlaceCreate,
    session: DbSession,
    _current_user: OptionalUserDep,
) -> PlaceOut:
    if not -90.0 <= payload.lat <= 90.0 or not -180.0 <= payload.lon <= 180.0:
        raise HTTPException(status_code=422, detail="coordinates out of range")
    district = get_district_index().district_at(payload.lat, payload.lon)
    row = Place(
        source="user",
        name=payload.name.strip(),
        category=(payload.category or "attraction").strip().lower(),
        lat=payload.lat,
        lon=payload.lon,
        district_code=district.lgd_code if district else None,
        elevation_m=None,
        opening_hours="09:00-18:00",
        visit_minutes=payload.visit_minutes,
        base_score=7.0,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return PlaceOut(
        id=row.id,
        source=row.source,
        osm_id=row.osm_id,
        name=row.name,
        category=row.category,
        lat=row.lat,
        lon=row.lon,
        district_code=row.district_code,
        elevation_m=row.elevation_m,
        opening_hours=row.opening_hours,
        visit_minutes=row.visit_minutes,
        base_score=row.base_score,
        status="open",
        reasons=[],
    )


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
