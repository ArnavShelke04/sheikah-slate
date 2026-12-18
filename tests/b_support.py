"""Shared offline helpers for Person B's new tests (no production behaviour)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta

from shapely.geometry import LineString
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Base, Itinerary, ItineraryStop, Place
from app.planner.optimizer import PlanRequest
from app.providers.base import RouteLeg

BASE = (30.3165, 78.0322)
START = datetime(2026, 12, 21, 9, 0)
END = datetime(2026, 12, 21, 19, 0)


def memory_factory() -> sessionmaker[Session]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


@dataclass
class FakeRoutingProvider:
    """Deterministic finite routing provider that ignores avoid polygons."""

    seconds: float = 300.0
    meters: float = 2500.0
    estimated: bool = True
    route_error: Exception | None = None
    matrix_calls: int = 0
    route_calls: int = 0

    async def matrix(self, points, avoid_polygons=None):
        self.matrix_calls += 1
        return [
            [0.0 if i == j else float(self.seconds) for j in range(len(points))]
            for i in range(len(points))
        ]

    async def route(self, points, avoid_polygons=None):
        self.route_calls += 1
        if self.route_error is not None:
            raise self.route_error
        legs: list[RouteLeg] = []
        for first, second in zip(points, points[1:], strict=False):
            geometry = LineString(
                [(first[1], first[0]), (second[1], second[0])]
            )
            legs.append(
                RouteLeg(
                    seconds=float(self.seconds),
                    meters=float(self.meters),
                    geometry=json.dumps(geometry.__geo_interface__),
                    estimated=True,
                )
            )
        return legs


class RecordingHub:
    def __init__(self) -> None:
        from app.planner.notifications import PlanEventHub

        self.events: list[tuple[int, str, dict]] = []
        self._queues: dict[int, list] = {}
        self._hub = PlanEventHub()

    def subscribe(self, itinerary_id: int):
        return self._hub.subscribe(itinerary_id)

    def unsubscribe(self, itinerary_id: int, queue) -> None:
        self._hub.unsubscribe(itinerary_id, queue)

    def publish(self, itinerary_id: int, event: str, payload: dict) -> None:
        self.events.append((itinerary_id, event, payload))
        self._hub.publish(itinerary_id, event, payload)

    def subscriber_count(self, itinerary_id=None) -> int:
        return self._hub.subscriber_count(itinerary_id)


def make_place(
    pid: int,
    name: str | None = None,
    *,
    category: str = "museum",
    lat: float = 30.32,
    lon: float = 78.04,
    score: float = 8.0,
    opening_hours: str = "09:00-18:00",
    visit_minutes: int = 30,
    district_code: str = "49",
    elevation_m: float | None = 700.0,
) -> Place:
    return Place(
        id=pid,
        name=name or f"Place {pid}",
        category=category,
        lat=lat,
        lon=lon,
        base_score=score,
        opening_hours=opening_hours,
        visit_minutes=visit_minutes,
        district_code=district_code,
        elevation_m=elevation_m,
        source="user",
    )


def make_places(count: int, *, category: str = "museum") -> list[Place]:
    return [
        make_place(
            i + 1,
            f"Place {i + 1:02d}",
            category=category,
            lat=30.30 + i * 0.001,
            lon=78.03 + i * 0.001,
            score=float(i + 1),
        )
        for i in range(count)
    ]


def add_places(session: Session, places: list[Place]) -> list[Place]:
    session.add_all(places)
    session.commit()
    return places


def request(
    *,
    start: datetime = START,
    end: datetime = END,
    interests: tuple[str, ...] = (),
    pace: str = "normal",
    must_visit_ids: tuple[int, ...] = (),
    max_daily_drive_seconds: int = 8 * 3600,
    daily_start: str = "09:00",
    daily_end: str = "19:00",
) -> PlanRequest:
    return PlanRequest(
        base_lat=BASE[0],
        base_lon=BASE[1],
        start_ts=start,
        end_ts=end,
        interests=interests,
        pace=pace,
        must_visit_ids=must_visit_ids,
        max_daily_drive_seconds=max_daily_drive_seconds,
        daily_start=daily_start,
        daily_end=daily_end,
    )


def constant_matrix(size: int, seconds: float = 600.0) -> list[list[float]]:
    return [
        [0.0 if i == j else float(seconds) for j in range(size)]
        for i in range(size)
    ]


def polygon_text(lon_min: float, lat_min: float, lon_max: float, lat_max: float) -> str:
    return json.dumps(
        {
            "type": "Polygon",
            "coordinates": [
                [
                    [lon_min, lat_min],
                    [lon_max, lat_min],
                    [lon_max, lat_max],
                    [lon_min, lat_max],
                    [lon_min, lat_min],
                ]
            ],
        }
    )


def polygon_around(lat: float, lon: float, delta: float = 0.01) -> str:
    return polygon_text(lon - delta, lat - delta, lon + delta, lat + delta)


def insert_itinerary(
    session: Session,
    places: list[Place],
    *,
    stop_specs: list[tuple[int, datetime, datetime]],
    now_hazards: list | None = None,
) -> Itinerary:
    """Create an active itinerary with explicit stop rows and route metadata."""
    start = min(s[1] for s in stop_specs)
    end = max(s[2] for s in stop_specs) + timedelta(hours=2)
    legs = []
    previous_place = None
    previous_day = None
    for _seq, (place_id, arrive, _depart) in enumerate(stop_specs):
        place = next(p for p in places if p.id == place_id)
        day_index = arrive.date().toordinal() - stop_specs[0][1].date().toordinal()
        if previous_day != day_index:
            previous_place = None
            previous_day = day_index
        first = (
            (BASE[0], BASE[1])
            if previous_place is None
            else (previous_place.lat, previous_place.lon)
        )
        geometry = LineString(
            [(first[1], first[0]), (place.lon, place.lat)]
        ).__geo_interface__
        legs.append(
            {
                "day_index": day_index,
                "from_place_id": None if previous_place is None else previous_place.id,
                "to_place_id": place_id,
                "seconds": 300.0,
                "meters": 2500.0,
                "geometry": geometry,
                "estimated": True,
                "reasons": [],
            }
        )
        previous_place = place
    itinerary = Itinerary(
        base_lat=BASE[0],
        base_lon=BASE[1],
        start_ts=start.replace(hour=9, minute=0, second=0, microsecond=0),
        end_ts=end.replace(hour=19, minute=0, second=0, microsecond=0)
        if end.hour <= 19
        else end,
        interests=json.dumps([]),
        pace="normal",
        version=1,
        status="active",
        not_included=json.dumps([]),
        routing_estimated=True,
        routing_provider="fake",
        routing_metadata=json.dumps(
            {
                "legs": legs,
                "request": {
                    "interests": [],
                    "pace": "normal",
                    "must_visit_ids": [],
                    "max_daily_drive_seconds": 8 * 3600,
                    "daily_start": "09:00",
                    "daily_end": "19:00",
                },
                "notices": [],
            }
        ),
    )
    session.add(itinerary)
    session.flush()
    for seq, (place_id, arrive, depart) in enumerate(stop_specs):
        incoming = next(
            (
                leg
                for leg in legs
                if leg["to_place_id"] == place_id
                and leg["day_index"]
                == arrive.date().toordinal() - stop_specs[0][1].date().toordinal()
            ),
            None,
        )
        session.add(
            ItineraryStop(
                itinerary_id=itinerary.id,
                seq=seq,
                place_id=place_id,
                arrive_ts=arrive,
                depart_ts=depart,
                frozen=False,
                day_index=incoming["day_index"] if incoming else 0,
                leg_geometry=json.dumps(incoming["geometry"]) if incoming else None,
                leg_seconds=300.0,
                leg_meters=2500.0,
                leg_estimated=True,
            )
        )
    session.commit()
    return itinerary
