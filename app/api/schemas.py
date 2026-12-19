"""Shared Pydantic request/response schemas (B owns; keep additive)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Pace = Literal["relaxed", "normal", "packed"]


class GeoResultOut(BaseModel):
    name: str
    lat: float
    lon: float
    country: str | None = None
    admin1: str | None = None
    elevation_m: float | None = None
    timezone: str | None = None


class PlaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source: str
    osm_id: str | None = None
    name: str
    category: str
    lat: float
    lon: float
    district_code: str | None = None
    elevation_m: float | None = None
    opening_hours: str | None = None
    visit_minutes: int
    base_score: float
    status: str | None = None
    reasons: list[str] = Field(default_factory=list)


class UserListCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class UserListItemCreate(BaseModel):
    place_id: int
    priority: int = 0
    visit_minutes: int | None = Field(default=None, gt=0)


class OverrideCreate(BaseModel):
    place_id: int | None = None
    district_code: str | None = None
    polygon: dict[str, Any] | None = None
    hazard: str = "other"
    level: int = Field(ge=0, le=3)
    valid_from: datetime
    valid_to: datetime
    reason: str | None = None

    @model_validator(mode="after")
    def _window(self):
        if self.valid_to <= self.valid_from:
            raise ValueError("valid_to must be after valid_from")
        if self.place_id is None and self.district_code is None and self.polygon is None:
            raise ValueError("one of place_id, district_code or polygon is required")
        return self


class SimulateCreate(BaseModel):
    district: str
    hazard: str = "other"
    level: int = Field(ge=0, le=3)
    valid_from: datetime
    valid_to: datetime
    reason: str | None = None

    @model_validator(mode="after")
    def _window(self):
        if self.valid_to <= self.valid_from:
            raise ValueError("valid_to must be after valid_from")
        return self


class DistrictRiskProperties(BaseModel):
    lgd_code: str
    name: str
    state: str
    level: int
    status: str
    hazards: list[dict[str, Any]] = Field(default_factory=list)


class DistrictRiskFeature(BaseModel):
    type: Literal["Feature"] = "Feature"
    geometry: dict[str, Any]
    properties: DistrictRiskProperties


class DistrictRiskCollection(BaseModel):
    type: Literal["FeatureCollection"] = "FeatureCollection"
    features: list[DistrictRiskFeature]


class RiskPlaceOut(BaseModel):
    place_id: int
    name: str
    district_code: str | None
    at: datetime
    level: int
    status: str
    reasons: list[str]


class NotIncludedOut(BaseModel):
    place_id: int | None = None
    name: str
    reason: str


class LegOut(BaseModel):
    day_index: int
    from_place_id: int | None = None
    to_place_id: int | None = None
    seconds: float
    meters: float
    geometry: dict[str, Any] | None = None
    estimated: bool = False
    reasons: list[str] = Field(default_factory=list)


class StopOut(BaseModel):
    place_id: int
    name: str
    category: str
    lat: float
    lon: float
    seq: int
    day_index: int
    arrive_ts: datetime
    depart_ts: datetime
    frozen: bool = False
    status: str = "open"
    reasons: list[str] = Field(default_factory=list)


TransportMode = Literal["car", "van", "bus", "bike", "scooter"]


class ItineraryCreate(BaseModel):
    base_lat: float
    base_lon: float
    start_ts: datetime
    end_ts: datetime
    interests: list[str] = Field(default_factory=list)
    pace: Pace = "normal"
    must_visit_ids: list[int] = Field(default_factory=list)
    max_daily_drive_seconds: int = Field(default=8 * 3600, gt=0)
    daily_start: str = "09:00"
    daily_end: str = "19:00"
    transport_mode: TransportMode = "car"

    @field_validator("start_ts", "end_ts")
    @classmethod
    def _naive(cls, value: datetime) -> datetime:
        if value.tzinfo is not None:
            raise ValueError("timestamps must be naive local times")
        return value

    @field_validator("base_lat")
    @classmethod
    def _lat(cls, value: float) -> float:
        if not -90.0 <= value <= 90.0:
            raise ValueError("base_lat out of range")
        return value

    @field_validator("base_lon")
    @classmethod
    def _lon(cls, value: float) -> float:
        if not -180.0 <= value <= 180.0:
            raise ValueError("base_lon out of range")
        return value

    @model_validator(mode="after")
    def _window(self):
        if self.end_ts <= self.start_ts:
            raise ValueError("end_ts must be after start_ts")
        return self


class LunchRestaurantOut(BaseModel):
    osm_id: str | None = None
    name: str
    category: str
    lat: float
    lon: float
    distance_m: float
    day_index: int
    lunch_id: str
    status: str = "open"


class LunchBreakOut(BaseModel):
    day_index: int
    day_date: str
    lunch_id: str = ""
    start_ts: datetime | None = None
    end_ts: datetime | None = None
    allocated: bool
    anchor_lat: float | None = None
    anchor_lon: float | None = None
    anchor_label: str | None = None
    restaurants: list[LunchRestaurantOut] = Field(default_factory=list)
    warning: str | None = None


class ShareLinkOut(BaseModel):
    itinerary_id: int
    share_token: str
    share_url: str


class ItineraryOut(BaseModel):
    id: int
    version: int
    status: str
    base_lat: float
    base_lon: float
    start_ts: datetime
    end_ts: datetime
    interests: list[str] = Field(default_factory=list)
    pace: str
    must_visit_ids: list[int] = Field(default_factory=list)
    max_daily_drive_seconds: int
    daily_start: str
    daily_end: str
    transport_mode: str = "car"
    routing_estimated: bool
    routing_provider: str
    stops: list[StopOut] = Field(default_factory=list)
    legs: list[LegOut] = Field(default_factory=list)
    lunch_breaks: list[LunchBreakOut] = Field(default_factory=list)
    not_included: list[NotIncludedOut] = Field(default_factory=list)
    notices: list[str] = Field(default_factory=list)


class ProgressIn(BaseModel):
    lat: float
    lon: float
    ts: datetime

    @field_validator("ts")
    @classmethod
    def _naive(cls, value: datetime) -> datetime:
        if value.tzinfo is not None:
            raise ValueError("ts must be naive local time")
        return value

    @field_validator("lat")
    @classmethod
    def _lat(cls, value: float) -> float:
        if not -90.0 <= value <= 90.0:
            raise ValueError("lat out of range")
        return value

    @field_validator("lon")
    @classmethod
    def _lon(cls, value: float) -> float:
        if not -180.0 <= value <= 180.0:
            raise ValueError("lon out of range")
        return value


class ItineraryEventOut(BaseModel):
    id: int
    ts: datetime
    trigger: str
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    reason: str | None = None


class PlanUpdatedEvent(BaseModel):
    itinerary_id: int
    version: int
    reason: str
    added_place_ids: list[int] = Field(default_factory=list)
    removed_place_ids: list[int] = Field(default_factory=list)


class RiskChangedEvent(BaseModel):
    itinerary_id: int
    place_ids: list[int]
    reasons: dict[str, list[str]] = Field(default_factory=dict)


class NoSafePlanEvent(BaseModel):
    itinerary_id: int
    version: int
    reason: str
