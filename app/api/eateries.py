"""Eateries table loader and read-only /eateries search endpoint."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.schemas import Diet, EateryOut
from app.db import get_session_factory
from app.models import Eatery
from app.planner.hours import parse_opening_hours
from app.planner.meals import allowed_by_diet, load_meal_rules
from app.risk.districts import get_district_index, norm_name, store_districts

router = APIRouter(tags=["eateries"])


def get_db():
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


DbSession = Annotated[Session, Depends(get_db)]
EARTH_METERS = 6_371_008.8


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_METERS * math.asin(min(1.0, math.sqrt(a)))


def _normalise_hours(value, default: str) -> str:
    if value is None or not str(value).strip():
        return default
    text = str(value).strip()
    sentinel = "00:01-00:02"
    parsed = parse_opening_hours(text, fallback=sentinel)
    if parsed == [(1, 2)]:
        return default
    return text


def _normalise_diet(value) -> str:
    tag = str(value or "unknown").strip().lower()
    return tag if tag in {"only", "yes", "no", "unknown"} else "unknown"


def seed_eateries_from_file(
    session: Session, path: Path, *, dedupe_radius_m: float = 50.0
) -> int:
    """Load eateries from JSON idempotently, filling district code and hours."""
    index = get_district_index()
    store_districts(session, index)
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, list) or not payload:
        raise ValueError("eatery seed file must contain a non-empty list")
    default_hours = str(load_meal_rules().get("default_opening_hours") or "09:00-21:00")
    existing = session.query(Eatery).all()
    added = 0
    for entry in payload:
        lat, lon = float(entry["lat"]), float(entry["lon"])
        matched = next(
            (
                row
                for row in existing
                if (entry.get("osm_id") and row.osm_id == entry.get("osm_id"))
                or (
                    norm_name(row.name) == norm_name(entry["name"])
                    and _haversine_meters(row.lat, row.lon, lat, lon) <= dedupe_radius_m
                )
            ),
            None,
        )
        if matched is not None:
            continue
        district_code = entry.get("district_code")
        if not district_code:
            district = index.district_at(lat, lon)
            district_code = district.lgd_code if district else None
        eatery = Eatery(
            source=str(entry.get("source", "osm")),
            osm_id=entry.get("osm_id"),
            name=str(entry["name"]),
            amenity=str(entry.get("amenity", "restaurant")),
            cuisine=entry.get("cuisine"),
            diet_veg=_normalise_diet(entry.get("diet_veg")),
            lat=lat,
            lon=lon,
            district_code=district_code,
            opening_hours=_normalise_hours(entry.get("opening_hours"), default_hours),
            base_score=float(entry.get("base_score", 0.0)),
        )
        session.add(eatery)
        existing.append(eatery)
        added += 1
    session.commit()
    return added


def get_eateries(
    session: Session,
    *,
    lat: float | None = None,
    lon: float | None = None,
    radius_km: float | None = None,
    diet: str = "any",
    q: str | None = None,
) -> list[tuple[Eatery, float | None]]:
    rows = session.query(Eatery).order_by(Eatery.id).all()
    rows = [row for row in rows if allowed_by_diet(row, diet)]
    if q and q.strip():
        needle = q.strip().lower()
        rows = [row for row in rows if needle in row.name.lower()]
    if lat is None or lon is None:
        return [(row, None) for row in rows]
    limit = (
        float(radius_km)
        if radius_km is not None
        else float(load_meal_rules().get("search_radius_km", 5))
    )
    scored = [
        (row, _haversine_meters(lat, lon, row.lat, row.lon) / 1000.0)
        for row in rows
    ]
    scored = [(row, dist) for row, dist in scored if dist <= limit]
    scored.sort(key=lambda item: (item[1], int(item[0].id)))
    return scored


@router.get("/eateries", response_model=list[EateryOut])
def list_eateries(
    session: DbSession,
    lat: Annotated[float | None, Query(ge=-90.0, le=90.0)] = None,
    lon: Annotated[float | None, Query(ge=-180.0, le=180.0)] = None,
    radius_km: Annotated[float | None, Query(gt=0)] = None,
    diet: Diet = "any",
    q: str | None = None,
) -> list[EateryOut]:
    if (lat is None) != (lon is None):
        raise HTTPException(status_code=422, detail="lat and lon must be provided together")
    rows = get_eateries(
        session,
        lat=lat,
        lon=lon,
        radius_km=radius_km,
        diet=diet,
        q=q,
    )
    return [
        EateryOut(
            id=row.id,
            source=row.source,
            osm_id=row.osm_id,
            name=row.name,
            amenity=row.amenity,
            cuisine=row.cuisine,
            diet_veg=row.diet_veg,
            lat=row.lat,
            lon=row.lon,
            district_code=row.district_code,
            opening_hours=row.opening_hours,
            base_score=row.base_score,
            distance_km=round(dist, 3) if dist is not None else None,
        )
        for row, dist in rows
    ]
