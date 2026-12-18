"""Candidate selection and scoring (B2).

Score = base_score * interest_match * status_factor.  A place is excluded when
it has no evaluation time, no finite drive time, is outside the drive bound, or
is blocked at any evaluation time.  Ties are broken by ascending place id.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from app.models import Place
from app.risk.rules import RiskRules
from app.risk.scoring import Hazard, risk_at

INTEREST_MATCH_FACTOR = 1.5
STATUS_FACTORS = {"open": 1.0, "caution": 0.5}


@dataclass(frozen=True)
class Candidate:
    place: Place
    score: float
    status: str = "open"
    reasons: tuple[str, ...] = ()


_UNSET = object()


def select_candidates(
    places: Sequence[Place],
    drive_seconds: Mapping[int, float] | object = _UNSET,
    max_drive_seconds: float | object = _UNSET,
    eval_times: Mapping[int, Sequence[datetime]] | object = _UNSET,
    hazards: Sequence[Hazard] | object = _UNSET,
    rules: RiskRules | object = _UNSET,
    interests: Sequence[str] | None = None,
    limit: int = 50,
) -> list[Candidate]:
    # Frozen legacy test test_candidates.py calls the old stub signature
    # (places, limit=...). Keep that score-only mode only when all planning
    # arguments are omitted; an explicit None is rejected below.
    if places is None:
        raise ValueError("places is required")
    if all(
        arg is _UNSET
        for arg in (drive_seconds, max_drive_seconds, eval_times, hazards, rules)
    ):
        if limit is None or limit < 0:
            raise ValueError("limit must be non-negative")
        legacy = sorted(
            places,
            key=lambda place: (-float(place.base_score or 0.0), place.name or ""),
        )[:limit]
        return [
            Candidate(place=place, score=float(place.base_score or 0.0))
            for place in legacy
        ]
    if (
        drive_seconds is _UNSET
        or max_drive_seconds is _UNSET
        or eval_times is _UNSET
        or hazards is _UNSET
        or rules is _UNSET
        or drive_seconds is None
        or eval_times is None
        or hazards is None
        or rules is None
    ):
        raise ValueError("drive_seconds, max_drive_seconds, eval_times, hazards and rules required")
    if not isinstance(drive_seconds, Mapping) or not isinstance(eval_times, Mapping):
        raise ValueError("drive_seconds and eval_times must be mappings")
    if (
        max_drive_seconds is None
        or isinstance(max_drive_seconds, bool)
        or not isinstance(max_drive_seconds, (int, float))
        or not math.isfinite(max_drive_seconds)
        or max_drive_seconds < 0
    ):
        raise ValueError("max_drive_seconds must be finite and non-negative")
    if limit is None or limit < 0:
        raise ValueError("limit must be non-negative")
    if interests is not None and isinstance(interests, (str, bytes)):
        raise ValueError("interests must be a sequence of category names")

    wanted = {str(item).strip().lower() for item in (interests or []) if str(item).strip()}
    ranked: list[Candidate] = []

    for place in places:
        times = eval_times.get(place.id)
        if not times:
            continue
        drive = drive_seconds.get(place.id)
        if (
            drive is None
            or isinstance(drive, bool)
            or not isinstance(drive, (int, float))
            or not math.isfinite(drive)
            or drive < 0
        ):
            continue
        if drive > max_drive_seconds:
            continue

        status = "open"
        reasons: list[str] = []
        blocked = False
        for at in times:
            result = risk_at(place, at, list(hazards), rules)
            if result.status == "blocked":
                blocked = True
                break
            if result.status == "caution" and status == "open":
                status = "caution"
            for reason in result.reasons:
                if reason not in reasons:
                    reasons.append(reason)
        if blocked:
            continue

        category = (place.category or "").strip().lower()
        interest_factor = INTEREST_MATCH_FACTOR if category in wanted else 1.0
        base_score = float(place.base_score or 0.0)
        score = base_score * interest_factor * STATUS_FACTORS[status]
        ranked.append(
            Candidate(
                place=place,
                score=score,
                status=status,
                reasons=tuple(reasons),
            )
        )

    ranked.sort(
        key=lambda candidate: (
            -candidate.score,
            candidate.place.id if candidate.place.id is not None else 0,
            candidate.place.name,
        )
    )
    return ranked[:limit]
