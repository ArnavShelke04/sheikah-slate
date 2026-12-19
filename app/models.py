"""SQLAlchemy models for the data model in the build plan.

Geometry is stored as GeoJSON text; the working copy of district and alert
polygons lives in memory.
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.timeutil import utcnow


class Base(DeclarativeBase):
    pass


class District(Base):
    __tablename__ = "district"

    lgd_code: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, index=True)
    state: Mapped[str] = mapped_column(String, index=True)
    geometry: Mapped[str] = mapped_column(Text)
    aliases: Mapped[str | None] = mapped_column(Text)  # JSON list of alternate names


class Place(Base):
    __tablename__ = "place"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String, default="osm")  # user | osm | otm
    osm_id: Mapped[str | None] = mapped_column(String, index=True)
    name: Mapped[str] = mapped_column(String, index=True)
    category: Mapped[str] = mapped_column(String, default="attraction")
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    district_code: Mapped[str | None] = mapped_column(String, index=True)
    elevation_m: Mapped[float | None] = mapped_column(Float)
    opening_hours: Mapped[str | None] = mapped_column(String)
    visit_minutes: Mapped[int] = mapped_column(Integer, default=60)
    base_score: Mapped[float] = mapped_column(Float, default=0.0)


class Eatery(Base):
    __tablename__ = "eatery"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String, default="osm")  # osm | user
    osm_id: Mapped[str | None] = mapped_column(String, index=True)
    name: Mapped[str] = mapped_column(String, index=True)
    amenity: Mapped[str] = mapped_column(String, default="restaurant")
    cuisine: Mapped[str | None] = mapped_column(String)
    diet_veg: Mapped[str] = mapped_column(String, default="unknown")  # only | yes | no | unknown
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    district_code: Mapped[str | None] = mapped_column(String, index=True)
    opening_hours: Mapped[str | None] = mapped_column(String)
    base_score: Mapped[float] = mapped_column(Float, default=0.0)

    @property
    def elevation_m(self) -> float | None:
        return None


class UserList(Base):
    __tablename__ = "user_list"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class UserListItem(Base):
    __tablename__ = "user_list_item"
    __table_args__ = (UniqueConstraint("list_id", "place_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    list_id: Mapped[int] = mapped_column(ForeignKey("user_list.id"), index=True)
    place_id: Mapped[int] = mapped_column(ForeignKey("place.id"))
    priority: Mapped[int] = mapped_column(Integer, default=0)
    visit_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)


class AlertRaw(Base):
    __tablename__ = "alert_raw"

    alert_id: Mapped[str] = mapped_column(String, primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)


class HazardState(Base):
    __tablename__ = "hazard_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    district_code: Mapped[str | None] = mapped_column(String, index=True)
    polygon: Mapped[str | None] = mapped_column(Text)
    hazard: Mapped[str] = mapped_column(String)
    level: Mapped[int] = mapped_column(Integer)  # 0 none, 1 watch, 2 warning, 3 severe
    source: Mapped[str] = mapped_column(String)  # alert | forecast | sim
    valid_from: Mapped[datetime] = mapped_column(DateTime, index=True)
    valid_to: Mapped[datetime] = mapped_column(DateTime, index=True)
    alert_id: Mapped[str | None] = mapped_column(String)


class PlaceStatus(Base):
    __tablename__ = "place_status"

    place_id: Mapped[int] = mapped_column(ForeignKey("place.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String, default="open")  # open | caution | blocked
    reasons: Mapped[str | None] = mapped_column(Text)  # JSON list
    as_of: Mapped[datetime] = mapped_column(DateTime)
    pending_status: Mapped[str | None] = mapped_column(String, nullable=True)
    pending_count: Mapped[int] = mapped_column(Integer, default=0)


class RouteCache(Base):
    __tablename__ = "route_cache"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    geometry: Mapped[str] = mapped_column(Text)
    seconds: Mapped[float] = mapped_column(Float)
    meters: Mapped[float] = mapped_column(Float)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime)


class Itinerary(Base):
    __tablename__ = "itinerary"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    base_lat: Mapped[float] = mapped_column(Float)
    base_lon: Mapped[float] = mapped_column(Float)
    start_ts: Mapped[datetime] = mapped_column(DateTime)
    end_ts: Mapped[datetime] = mapped_column(DateTime)
    interests: Mapped[str | None] = mapped_column(Text)  # JSON list
    pace: Mapped[str] = mapped_column(String, default="normal")
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String, default="active")
    not_included: Mapped[str | None] = mapped_column(Text)  # JSON list
    routing_estimated: Mapped[bool] = mapped_column(Boolean, default=False)
    routing_provider: Mapped[str] = mapped_column(String, default="estimated")
    routing_metadata: Mapped[str | None] = mapped_column(Text)  # JSON legs, notices, request config


class ItineraryStop(Base):
    __tablename__ = "itinerary_stop"
    __table_args__ = (UniqueConstraint("itinerary_id", "seq"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    itinerary_id: Mapped[int] = mapped_column(ForeignKey("itinerary.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    place_id: Mapped[int] = mapped_column(ForeignKey("place.id"))
    arrive_ts: Mapped[datetime] = mapped_column(DateTime)
    depart_ts: Mapped[datetime] = mapped_column(DateTime)
    frozen: Mapped[bool] = mapped_column(Boolean, default=False)
    day_index: Mapped[int] = mapped_column(Integer, default=0)
    leg_geometry: Mapped[str | None] = mapped_column(Text)
    leg_seconds: Mapped[float | None] = mapped_column(Float)
    leg_meters: Mapped[float | None] = mapped_column(Float)
    leg_estimated: Mapped[bool] = mapped_column(Boolean, default=False)


class HttpCache(Base):
    """Generic response cache for provider calls (geocoding, Overpass, forecast)."""

    __tablename__ = "http_cache"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    body: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)


class ItineraryMeal(Base):
    __tablename__ = "itinerary_meal"
    __table_args__ = (UniqueConstraint("itinerary_id", "day_index"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    itinerary_id: Mapped[int] = mapped_column(ForeignKey("itinerary.id"), index=True)
    day_index: Mapped[int] = mapped_column(Integer)
    eatery_id: Mapped[int | None] = mapped_column(ForeignKey("eatery.id"), nullable=True)
    source: Mapped[str] = mapped_column(String, default="auto")  # auto | manual
    diet_match: Mapped[str] = mapped_column(String, default="n/a")  # tagged | unverified | n/a
    alternatives: Mapped[str | None] = mapped_column(Text)  # JSON list of eatery ids
    snack_needed: Mapped[bool] = mapped_column(Boolean, default=False)
    snack_reason: Mapped[str | None] = mapped_column(Text)


class ItineraryEvent(Base):
    __tablename__ = "itinerary_event"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    itinerary_id: Mapped[int] = mapped_column(ForeignKey("itinerary.id"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    trigger: Mapped[str] = mapped_column(String)
    before: Mapped[str | None] = mapped_column(Text)
    after: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
