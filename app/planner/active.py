"""Active evaluation times for risk polling (B5)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from app.models import Itinerary, ItineraryStop
from app.timeutil import utcnow


def _validate_naive(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is not None:
        raise ValueError(f"{name} must be a naive datetime")
    return value


def active_eval_times(
    session: Session, now: datetime | None = None
) -> dict[int, list[datetime]]:
    """Planned arrival times of remaining stops of active itineraries."""
    if session is None:
        raise ValueError("session is required")
    reference = _validate_naive(now, "now") if now is not None else utcnow()
    itineraries = (
        session.query(Itinerary).filter(Itinerary.status == "active").all()
    )
    active_ids = [it.id for it in itineraries]
    if not active_ids:
        return {}
    stops = (
        session.query(ItineraryStop)
        .filter(
            ItineraryStop.itinerary_id.in_(active_ids),
            ItineraryStop.depart_ts > reference,
        )
        .order_by(ItineraryStop.arrive_ts, ItineraryStop.place_id)
        .all()
    )
    result: dict[int, list[datetime]] = {}
    for stop in stops:
        result.setdefault(stop.place_id, [])
        if stop.arrive_ts not in result[stop.place_id]:
            result[stop.place_id].append(stop.arrive_ts)
    for place_id in result:
        result[place_id].sort()
    return dict(sorted(result.items()))
