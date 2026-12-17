"""Candidate selection stub. Filled in at milestone M5."""

from dataclasses import dataclass

from app.models import Place


@dataclass(frozen=True)
class Candidate:
    place: Place
    score: float


def select_candidates(places: list[Place], limit: int = 50) -> list[Candidate]:
    ranked = sorted(places, key=lambda place: place.base_score, reverse=True)
    return [Candidate(place=place, score=place.base_score) for place in ranked[:limit]]
