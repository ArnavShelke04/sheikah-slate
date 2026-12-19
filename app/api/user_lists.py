"""User-defined attraction lists, CSV/JSON import and priority scoring (A3)."""

from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.auth import (
    AuthDbSession,
    OptionalUserDep,
    authorize_user_list_access,
    filter_visible_list_ids,
    record_user_list_owner,
)
from app.api.schemas import UserListCreate, UserListItemCreate
from app.db import get_session_factory
from app.models import Place, UserList, UserListItem
from app.risk.districts import DistrictIndex, get_district_index
from app.risk.rules import RiskRules, load_rules

router = APIRouter(prefix="/user-lists", tags=["user-lists"])


def get_db():
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


DbSession = Annotated[Session, Depends(get_db)]


class UserListItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    list_id: int
    place_id: int
    priority: int
    visit_minutes: int | None = None


class UserListOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    created_at: datetime
    items: list[UserListItemOut] = Field(default_factory=list)


@router.post("", response_model=UserListOut, status_code=status.HTTP_201_CREATED)
def create_user_list(
    payload: UserListCreate,
    session: DbSession,
    auth_session: AuthDbSession,
    current_user: OptionalUserDep,
) -> UserListOut:
    row = UserList(name=payload.name.strip())
    session.add(row)
    session.commit()
    session.refresh(row)
    record_user_list_owner(auth_session, row.id, current_user)
    return UserListOut(id=row.id, name=row.name, created_at=row.created_at, items=[])


@router.get("", response_model=list[UserListOut])
def list_user_lists(
    session: DbSession,
    auth_session: AuthDbSession,
    current_user: OptionalUserDep,
) -> list[UserListOut]:
    lists = session.query(UserList).order_by(UserList.id).all()
    visible_ids = filter_visible_list_ids(
        auth_session, [ul.id for ul in lists], current_user
    )
    lists = [ul for ul in lists if ul.id in visible_ids]
    items = session.query(UserListItem).order_by(UserListItem.id).all()
    by_list: dict[int, list[UserListItemOut]] = {}
    for item in items:
        if item.list_id in visible_ids:
            by_list.setdefault(item.list_id, []).append(UserListItemOut.model_validate(item))
    return [
        UserListOut(
            id=ul.id,
            name=ul.name,
            created_at=ul.created_at,
            items=by_list.get(ul.id, []),
        )
        for ul in lists
    ]


@router.get("/{list_id}", response_model=UserListOut)
def get_user_list(
    list_id: int,
    session: DbSession,
    auth_session: AuthDbSession,
    current_user: OptionalUserDep,
) -> UserListOut:
    ul = session.get(UserList, list_id)
    if ul is None:
        raise HTTPException(status_code=404, detail="user list not found")
    authorize_user_list_access(auth_session, list_id, current_user)
    items = (
        session.query(UserListItem)
        .filter(UserListItem.list_id == list_id)
        .order_by(UserListItem.id)
        .all()
    )
    return UserListOut(
        id=ul.id,
        name=ul.name,
        created_at=ul.created_at,
        items=[UserListItemOut.model_validate(i) for i in items],
    )


@router.post(
    "/{list_id}/items",
    response_model=UserListItemOut,
    status_code=status.HTTP_201_CREATED,
)
def add_user_list_item(
    list_id: int,
    payload: UserListItemCreate,
    session: DbSession,
    auth_session: AuthDbSession,
    current_user: OptionalUserDep,
) -> UserListItemOut:
    if session.get(UserList, list_id) is None:
        raise HTTPException(status_code=404, detail="user list not found")
    authorize_user_list_access(auth_session, list_id, current_user)
    if session.get(Place, payload.place_id) is None:
        raise HTTPException(status_code=404, detail="place not found")
    existing = (
        session.query(UserListItem)
        .filter(
            UserListItem.list_id == list_id,
            UserListItem.place_id == payload.place_id,
        )
        .one_or_none()
    )
    if existing is None:
        existing = UserListItem(
            list_id=list_id,
            place_id=payload.place_id,
            priority=payload.priority,
            visit_minutes=payload.visit_minutes,
        )
        session.add(existing)
    else:
        existing.priority = payload.priority
        existing.visit_minutes = payload.visit_minutes
    session.commit()
    session.refresh(existing)
    return UserListItemOut.model_validate(existing)


def _read_import_rows(path: Path) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "items" in data:
            data = data["items"]
        if not isinstance(data, list):
            raise ValueError("JSON user list must contain a list of items")
        return list(data)
    if suffix == ".csv":
        with path.open("r", encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))
    raise ValueError(f"unsupported user list file type: {path.suffix}")


def import_user_list(
    session: Session,
    source: Path | str,
    *,
    list_name: str | None = None,
    index: DistrictIndex | None = None,
    rules: RiskRules | None = None,
) -> UserList:
    """Import a CSV or JSON file of attractions into user_list and user_list_item."""
    path = Path(source)
    rows = _read_import_rows(path)
    index = index or get_district_index()
    rules = rules or load_rules()

    ul = UserList(name=(list_name or path.stem).strip())
    session.add(ul)
    session.flush()

    for row in rows:
        place: Place | None = None
        if row.get("place_id") not in (None, ""):
            place = session.get(Place, int(row["place_id"]))
        if place is None:
            name = str(row.get("name") or "").strip()
            if not name:
                raise ValueError("each imported attraction needs place_id or name")
            lat = float(row["lat"])
            lon = float(row["lon"])
            place = (
                session.query(Place)
                .filter(Place.name == name)
                .first()
            )
            if place is None:
                category = str(row.get("category") or "attraction").strip().lower()
                district = index.district_at(lat, lon)
                visit = (
                    int(row["visit_minutes"])
                    if row.get("visit_minutes") not in (None, "")
                    else rules.visit_minutes(category)
                )
                place = Place(
                    source="user",
                    name=name,
                    category=category,
                    lat=lat,
                    lon=lon,
                    district_code=district.lgd_code if district else None,
                    elevation_m=(
                        float(row["elevation_m"])
                        if row.get("elevation_m") not in (None, "")
                        else None
                    ),
                    opening_hours=str(row.get("opening_hours") or "09:00-18:00"),
                    visit_minutes=visit,
                    base_score=float(row.get("base_score") or 7.0),
                )
                session.add(place)
                session.flush()

        priority = int(row.get("priority") or 0)
        visit_override = (
            int(row["visit_minutes"])
            if row.get("visit_minutes") not in (None, "")
            else None
        )
        session.add(
            UserListItem(
                list_id=ul.id,
                place_id=place.id,
                priority=priority,
                visit_minutes=visit_override,
            )
        )
    session.commit()
    session.refresh(ul)
    return ul


def user_list_preferences(session: Session) -> dict[int, tuple[int, int | None]]:
    """Return {place_id: (max_priority, visit_minutes_override)} for listed places."""
    rows = session.query(UserListItem).order_by(UserListItem.id).all()
    prefs: dict[int, tuple[int, int | None]] = {}
    for row in rows:
        prev = prefs.get(row.place_id)
        if prev is None:
            prefs[row.place_id] = (int(row.priority or 0), row.visit_minutes)
        else:
            best_prio = max(prev[0], int(row.priority or 0))
            visit = row.visit_minutes if row.visit_minutes is not None else prev[1]
            prefs[row.place_id] = (best_prio, visit)
    return prefs


def boosted_base_score(base_score: float, priority: int) -> float:
    return round(float(base_score or 0.0) * (1.5 + 0.25 * max(0, priority)) + 2.0, 4)


def apply_user_list_scores(session: Session, places: list[Place]) -> list[Place]:
    """Return places with transient score and visit_minutes overrides from user lists."""
    prefs = user_list_preferences(session)
    if not prefs:
        return list(places)
    adjusted: list[Place] = []
    for place in places:
        pref = prefs.get(place.id)
        if pref is None:
            adjusted.append(place)
            continue
        priority, visit_override = pref
        adjusted.append(
            Place(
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
                visit_minutes=(
                    visit_override if visit_override is not None else place.visit_minutes
                ),
                base_score=boosted_base_score(place.base_score, priority),
            )
        )
    return adjusted
