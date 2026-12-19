"""Dated offline helpers for the 2026-12-19 lunch/share/end-to-end tests."""

from __future__ import annotations

import json
from datetime import datetime

from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import admin, auth, eateries, itineraries, places, sharing, stream
from app.auth_db import (
    AuthBase,
    ItineraryOwner,
    ItineraryShare,
    UserAccount,
)
from app.config import Settings
from app.events import EventBus
from app.models import Eatery, ItineraryMeal
from app.planner.meals import load_meal_rules
from app.providers.routing_estimated import EstimatedRoutingProvider
from app.risk.districts import get_district_index
from app.risk.rules import load_rules
from app.risk.store import RiskEngine
from tests.b_support import insert_itinerary, make_place

FIXED_DAY = datetime(2026, 12, 21, 0, 0)


def memory_auth_factory() -> sessionmaker[Session]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    AuthBase.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def make_app(
    core_sf,
    auth_sf,
    *,
    settings: Settings | None = None,
    risk_engine: RiskEngine | None = None,
) -> tuple[FastAPI, RiskEngine]:
    settings = settings or Settings(
        mock_mode=True,
        admin_token="test-admin-token",
        poll_on_startup=False,
    )
    engine = risk_engine or RiskEngine(
        get_district_index(), load_rules(), event_bus=EventBus()
    )
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(places.router)
    app.include_router(eateries.router)
    app.include_router(admin.router)
    app.include_router(itineraries.router)
    app.include_router(stream.router)
    app.include_router(sharing.router)

    def core_db():
        session = core_sf()
        try:
            yield session
        finally:
            session.close()

    def auth_db():
        session = auth_sf()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[itineraries.get_db] = core_db
    app.dependency_overrides[sharing.get_db] = core_db
    app.dependency_overrides[stream.get_db] = core_db
    app.dependency_overrides[eateries.get_db] = core_db
    app.dependency_overrides[places.get_db] = core_db
    app.dependency_overrides[admin.get_db] = core_db
    app.dependency_overrides[auth.get_auth_db] = auth_db
    app.dependency_overrides[auth.get_settings_dep] = lambda: settings
    app.dependency_overrides[admin.get_settings_dep] = lambda: settings
    app.dependency_overrides[admin.get_risk_engine] = lambda: engine
    app.dependency_overrides[itineraries.get_routing] = (
        lambda: EstimatedRoutingProvider()
    )
    return app, engine


def register(
    client, email: str, *, name: str = "Traveler", password: str = "password123"
) -> tuple[dict, dict[str, str]]:
    response = client.post(
        "/auth/register",
        json={"email": email, "name": name, "password": password},
    )
    assert response.status_code == 201, response.text
    data = response.json()
    return data["user"], {"Authorization": f"Bearer {data['access_token']}"}


def set_admin(auth_sf, user_id: int) -> None:
    with auth_sf() as session:
        user = session.get(UserAccount, user_id)
        user.role = "admin"
        session.commit()


def make_eatery(
    eid: int,
    name: str,
    lat: float,
    lon: float,
    *,
    diet_veg: str = "only",
    district_code: str | None = "49",
    opening_hours: str = "09:00-21:00",
    base_score: float = 5.0,
    source: str = "osm",
) -> Eatery:
    return Eatery(
        id=eid,
        source=source,
        osm_id=None if source == "user" else f"node/{eid}",
        name=name,
        amenity="restaurant",
        cuisine="indian" if source == "osm" else None,
        diet_veg=diet_veg,
        lat=lat,
        lon=lon,
        district_code=district_code,
        opening_hours=opening_hours,
        base_score=base_score,
    )


def seed_meal_itinerary(
    core_sf,
    auth_sf,
    *,
    owner_id: int | None = None,
    diet: str = "veg",
) -> dict:
    """Create a 1-day 09:00-19:00 itinerary at 30.32/78.04 with two veg eateries."""
    place = make_place(
        1,
        name="Doon Museum",
        category="museum",
        lat=30.32,
        lon=78.04,
        district_code="49",
        opening_hours="09:00-18:00",
        visit_minutes=30,
    )
    auto_eatery = make_eatery(1, "Auto Veg", 30.32, 78.04)
    second_eatery = make_eatery(2, "Second Veg", 30.33, 78.05, base_score=4.0)
    with core_sf() as session:
        session.add_all([place, auto_eatery, second_eatery])
        session.commit()
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 10, 30))
            ],
        )
        itinerary_id = itinerary.id
        itinerary.end_ts = datetime(2026, 12, 21, 19, 0)
        metadata = json.loads(itinerary.routing_metadata)
        metadata["request"]["diet"] = diet
        itinerary.routing_metadata = json.dumps(metadata)
        session.add(
            ItineraryMeal(
                itinerary_id=itinerary_id,
                day_index=0,
                eatery_id=1,
                source="auto",
                diet_match="tagged" if diet == "veg" else "n/a",
                alternatives=json.dumps([2]),
                snack_needed=False,
                snack_reason=load_meal_rules()["water_message"],
            )
        )
        session.commit()
    if owner_id is not None:
        add_owner(auth_sf, itinerary_id, owner_id)
    return {
        "itinerary_id": itinerary_id,
        "place_id": 1,
        "eatery_ids": [1, 2],
        "water_message": load_meal_rules()["water_message"],
    }


def add_owner(auth_sf, itinerary_id: int, user_id: int) -> None:
    with auth_sf() as session:
        session.add(ItineraryOwner(itinerary_id=itinerary_id, owner_user_id=user_id))
        session.commit()


def insert_share(
    auth_sf,
    *,
    token: str,
    itinerary_id: int,
    created_by: int,
    created_at: datetime | None = None,
    expires_at: datetime | None = None,
    revoked: bool = False,
) -> None:
    with auth_sf() as session:
        session.add(
            ItineraryShare(
                token=token,
                itinerary_id=itinerary_id,
                created_by=created_by,
                created_at=created_at or datetime(2026, 12, 21, 8, 0),
                expires_at=expires_at,
                revoked=revoked,
            )
        )
        session.commit()
