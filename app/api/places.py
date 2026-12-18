"""Places read helper (shared A->B interface)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import Place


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
