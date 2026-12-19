"""Lunch restaurant picker, diet filters and snack advice (post-solve annotations)."""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

import yaml
from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.models import Eatery, Itinerary, ItineraryMeal
from app.planner.hours import load_time_rules, parse_opening_hours
from app.risk.rules import load_rules
from app.risk.scoring import Hazard, risk_at
from app.risk.store import load_hazard_states

MEAL_RULES_PATH = DATA_DIR / "meal_rules.yaml"
DIETS = ("any", "veg", "non_veg")
EARTH_METERS = 6_371_008.8


@lru_cache
def load_meal_rules(path: Path = MEAL_RULES_PATH) -> dict:
    try:
        payload = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:  # pragma: no cover - packaged data always exists
        payload = {}
    return payload or {}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return (2 * EARTH_METERS * math.asin(min(1.0, math.sqrt(a)))) / 1000.0


def allowed_by_diet(eatery: Eatery, diet: str) -> bool:
    tag = (eatery.diet_veg or "unknown").strip().lower()
    if diet == "veg":
        return tag != "no"
    if diet == "non_veg":
        return tag != "only"
    return True


def diet_match_for(eatery: Eatery, diet: str) -> str:
    tag = (eatery.diet_veg or "unknown").strip().lower()
    if diet == "any":
        return "n/a"
    if diet == "veg":
        return "tagged" if tag in {"only", "yes"} else "unverified"
    if diet == "non_veg":
        return "tagged" if tag == "no" else "unverified"
    return "n/a"


def _diet_rank(match: str) -> int:
    if match == "tagged":
        return 0
    if match == "unverified":
        return 1
    return 0


def eat_is_open_at(eatery: Eatery, at, meal_rules: dict | None = None) -> bool:
    rules = meal_rules or load_meal_rules()
    default_hours = str(rules.get("default_opening_hours") or "09:00-21:00")
    ranges = parse_opening_hours(eatery.opening_hours, fallback=default_hours)
    minute = at.hour * 60 + at.minute + at.second / 60.0
    return any(start <= minute < end for start, end in ranges)


def _blocked_at(
    eatery: Eatery, at, hazards: list[Hazard], risk_rules
) -> bool:
    return risk_at(eatery, at, hazards, risk_rules).status == "blocked"


def _blocked_reason(
    eatery: Eatery, at, hazards: list[Hazard], risk_rules
) -> str:
    result = risk_at(eatery, at, hazards, risk_rules)
    for reason in result.reasons:
        lowered = reason.lower()
        for word in ("landslide", "flood", "snow_blockage", "blizzard", "avalanche"):
            if word in lowered:
                return word.replace("_", " ")
    return "a hazard warning"


def _format_number(value: float) -> str:
    text = f"{float(value):.2f}".rstrip("0").rstrip(".")
    return text or "0"


def _snack_message(reason: str, meal_rules: dict) -> str:
    template = str(
        meal_rules.get("snack_message")
        or "Carry water and dry snacks. {reason}."
    )
    return template.replace("{reason}", reason)


def _water_message(meal_rules: dict) -> str:
    return str(
        meal_rules.get("water_message")
        or "The lunch stop is a suggestion, not a booking - carry water and snacks."
    )


def _day_stops(stops, day_index: int) -> list:
    return [stop for stop in stops if stop.day_index == day_index]


def lunch_anchor(day, day_stops, base_lat: float, base_lon: float, places_by_id):
    """Stop ending last before lunch ends, or the base when there is no such stop."""
    if day.lunch_end is None:
        return base_lat, base_lon, "your base", None
    eligible = [stop for stop in day_stops if stop.depart_ts <= day.lunch_end]
    if not eligible:
        return base_lat, base_lon, "your base", None
    anchor = max(eligible, key=lambda stop: (stop.depart_ts, stop.seq))
    place = places_by_id.get(anchor.place_id)
    if place is None:
        return base_lat, base_lon, "your base", anchor
    return place.lat, place.lon, place.name, anchor


def _empty_snack(day_index: int, day, reason: str, meal_rules: dict, diet: str) -> dict:
    return {
        "day_index": day_index,
        "eatery_id": None,
        "source": "auto",
        "diet_match": "n/a",
        "alternatives": [],
        "snack_needed": True,
        "snack_reason": _snack_message(reason, meal_rules),
        "diet": diet,
        "lunch_start": day.lunch_start,
        "lunch_end": day.lunch_end,
        "anchor_lat": None,
        "anchor_lon": None,
        "anchor_name": None,
    }


def pick_day_meal(
    *,
    day,
    stops,
    base_lat: float,
    base_lon: float,
    places_by_id: dict,
    eateries: list[Eatery],
    hazards: list[Hazard],
    risk_rules,
    meal_rules: dict,
    diet: str = "any",
) -> dict:
    day_stops = _day_stops(stops, day.index)
    if day.lunch_start is None or day.lunch_end is None:
        reason = day.notice or f"Lunch break could not fit on day {day.index + 1}"
        planned = _empty_snack(day.index, day, reason, meal_rules, diet)
        anchor_lat, anchor_lon, anchor_name, _ = lunch_anchor(
            day, day_stops, base_lat, base_lon, places_by_id
        )
        planned["anchor_lat"] = anchor_lat
        planned["anchor_lon"] = anchor_lon
        planned["anchor_name"] = anchor_name
        return planned

    anchor_lat, anchor_lon, anchor_name, _ = lunch_anchor(
        day, day_stops, base_lat, base_lon, places_by_id
    )
    radius = float(meal_rules.get("search_radius_km", 5))
    diet_ok = [e for e in eateries if allowed_by_diet(e, diet)]
    within = [
        (e, haversine_km(anchor_lat, anchor_lon, e.lat, e.lon))
        for e in diet_ok
    ]
    within = [(e, dist) for e, dist in within if dist <= radius]
    if not within:
        if diet == "veg":
            subject = "veg restaurant"
        elif diet == "non_veg":
            subject = "non-veg restaurant"
        else:
            subject = "restaurant"
        reason = (
            f"no {subject} found within {_format_number(radius)} km of {anchor_name}"
        )
        planned = _empty_snack(day.index, day, reason, meal_rules, diet)
        planned["anchor_lat"] = anchor_lat
        planned["anchor_lon"] = anchor_lon
        planned["anchor_name"] = anchor_name
        return planned

    open_now = [
        (e, dist)
        for e, dist in within
        if eat_is_open_at(e, day.lunch_start, meal_rules)
    ]
    if not open_now:
        reason = (
            f"all nearby restaurants are closed or blocked at lunch time "
            f"near {anchor_name}"
        )
        planned = _empty_snack(day.index, day, reason, meal_rules, diet)
        planned["anchor_lat"] = anchor_lat
        planned["anchor_lon"] = anchor_lon
        planned["anchor_name"] = anchor_name
        return planned

    safe = [
        (e, dist)
        for e, dist in open_now
        if not _blocked_at(e, day.lunch_start, hazards, risk_rules)
    ]
    if not safe:
        reason = (
            f"all nearby restaurants are closed or blocked at lunch time "
            f"near {anchor_name}"
        )
        planned = _empty_snack(day.index, day, reason, meal_rules, diet)
        planned["anchor_lat"] = anchor_lat
        planned["anchor_lon"] = anchor_lon
        planned["anchor_name"] = anchor_name
        return planned

    ranked = sorted(
        safe,
        key=lambda item: (
            _diet_rank(diet_match_for(item[0], diet)),
            item[1],
            -float(item[0].base_score or 0.0),
            int(item[0].id),
        ),
    )
    chosen, _ = ranked[0]
    alternative_limit = int(meal_rules.get("alternatives", 2))
    alternatives = [int(e.id) for e, _ in ranked[1 : 1 + alternative_limit]]
    return {
        "day_index": day.index,
        "eatery_id": int(chosen.id),
        "source": "auto",
        "diet_match": diet_match_for(chosen, diet),
        "alternatives": alternatives,
        "snack_needed": False,
        "snack_reason": _water_message(meal_rules),
        "diet": diet,
        "lunch_start": day.lunch_start,
        "lunch_end": day.lunch_end,
        "anchor_lat": anchor_lat,
        "anchor_lon": anchor_lon,
        "anchor_name": anchor_name,
    }


def _existing_alternatives(value) -> list[int]:
    if value is None:
        return []
    if isinstance(value, list):
        return [int(item) for item in value]
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [int(item) for item in parsed if isinstance(item, (int, float, str))]


def plan_meals(
    *,
    request,
    days,
    stops,
    places_by_id: dict,
    eateries: list[Eatery],
    hazards: list[Hazard],
    risk_rules,
    time_rules: dict | None = None,
    meal_rules: dict | None = None,
    existing: dict[int, ItineraryMeal] | None = None,
    preserve_manual: bool = False,
) -> tuple[list[dict], list[str]]:
    """Build meal annotations for every day, optionally preserving valid manual picks."""
    _ = time_rules
    meal_rules = meal_rules or load_meal_rules()
    existing = existing or {}
    diet = getattr(request, "diet", "any") or "any"
    by_id = {int(e.id): e for e in eateries}
    manual_max = float(meal_rules.get("manual_max_distance_km", 15))
    planned: list[dict] = []
    reasons: list[str] = []
    for day in days:
        auto = pick_day_meal(
            day=day,
            stops=stops,
            base_lat=request.base_lat,
            base_lon=request.base_lon,
            places_by_id=places_by_id,
            eateries=eateries,
            hazards=hazards,
            risk_rules=risk_rules,
            meal_rules=meal_rules,
            diet=diet,
        )
        row = existing.get(day.index)
        kept = None
        if preserve_manual and row is not None and row.source == "manual" and row.eatery_id:
            eatery = by_id.get(int(row.eatery_id))
            if eatery is None:
                kept = auto
                reasons.append(
                    f"Your chosen restaurant #{row.eatery_id} is no longer available; "
                    f"{_switch_target(auto, by_id)}"
                )
            elif day.lunch_start is None or day.lunch_end is None:
                reasons.append(
                    f"Your chosen restaurant {eatery.name} could not be kept because "
                    f"lunch could not fit; {_switch_target(auto, by_id)}"
                )
            else:
                day_stops = _day_stops(stops, day.index)
                anchor_lat, anchor_lon, anchor_name, _ = lunch_anchor(
                    day,
                    day_stops,
                    request.base_lat,
                    request.base_lon,
                    places_by_id,
                )
                dist = haversine_km(anchor_lat, anchor_lon, eatery.lat, eatery.lon)
                if dist > manual_max:
                    reasons.append(
                        f"Your chosen restaurant {eatery.name} is "
                        f"{_format_number(dist)} km from {anchor_name}, more than "
                        f"{_format_number(manual_max)} km; {_switch_target(auto, by_id)}"
                    )
                elif _blocked_at(eatery, day.lunch_start, hazards, risk_rules):
                    hazard = _blocked_reason(
                        eatery, day.lunch_start, hazards, risk_rules
                    )
                    reasons.append(
                        f"Your chosen restaurant {eatery.name} is blocked by a "
                        f"{hazard} warning; {_switch_target(auto, by_id)}"
                    )
                else:
                    kept = {
                        "day_index": day.index,
                        "eatery_id": int(eatery.id),
                        "source": "manual",
                        "diet_match": row.diet_match,
                        "alternatives": _existing_alternatives(row.alternatives),
                        "snack_needed": False,
                        "snack_reason": _water_message(meal_rules),
                        "diet": diet,
                        "lunch_start": day.lunch_start,
                        "lunch_end": day.lunch_end,
                        "anchor_lat": anchor_lat,
                        "anchor_lon": anchor_lon,
                        "anchor_name": anchor_name,
                    }
        chosen = kept if kept is not None else auto
        planned.append(chosen)
    return planned, reasons


def _switch_target(auto: dict, by_id: dict[int, Eatery]) -> str:
    if auto.get("eatery_id") is None:
        return "switched to snack advice"
    eatery = by_id.get(int(auto["eatery_id"]))
    if eatery is None:
        return f"switched to restaurant #{auto['eatery_id']}"
    return f"switched to {eatery.name}"


def apply_meal_plan(session: Session, itinerary_id: int, planned: list[dict]) -> None:
    session.query(ItineraryMeal).filter(
        ItineraryMeal.itinerary_id == itinerary_id
    ).delete()
    for item in planned:
        session.add(
            ItineraryMeal(
                itinerary_id=itinerary_id,
                day_index=int(item["day_index"]),
                eatery_id=item.get("eatery_id"),
                source=str(item.get("source", "auto")),
                diet_match=str(item.get("diet_match", "n/a")),
                alternatives=json.dumps(list(item.get("alternatives", []))),
                snack_needed=bool(item.get("snack_needed", False)),
                snack_reason=item.get("snack_reason"),
            )
        )
    session.flush()


def meal_rows_for_itinerary(
    session: Session, itinerary_id: int
) -> dict[int, ItineraryMeal]:
    rows = (
        session.query(ItineraryMeal)
        .filter(ItineraryMeal.itinerary_id == itinerary_id)
        .order_by(ItineraryMeal.day_index)
        .all()
    )
    return {int(row.day_index): row for row in rows}


def meal_plan_for_itinerary(
    session: Session,
    itinerary: Itinerary,
    *,
    request,
    days,
    stops,
    places_by_id: dict | None = None,
    preserve_manual: bool = False,
    hazards: list[Hazard] | None = None,
    risk_rules=None,
    meal_rules: dict | None = None,
) -> tuple[list[dict], list[str]]:
    if places_by_id is None:
        from app.models import Place

        place_ids = {int(stop.place_id) for stop in stops}
        places_by_id = {
            int(p.id): p
            for p in session.query(Place).filter(Place.id.in_(place_ids)).all()
        } if place_ids else {}
    eateries = session.query(Eatery).order_by(Eatery.id).all()
    hazards = list(hazards if hazards is not None else load_hazard_states(session))
    risk_rules = risk_rules or load_rules()
    existing = meal_rows_for_itinerary(session, itinerary.id)
    planned, reasons = plan_meals(
        request=request,
        days=days,
        stops=stops,
        places_by_id=places_by_id,
        eateries=eateries,
        hazards=hazards,
        risk_rules=risk_rules,
        time_rules=load_time_rules(),
        meal_rules=meal_rules,
        existing=existing,
        preserve_manual=preserve_manual,
    )
    return planned, reasons


def meal_rows_match(planned: list[dict], existing: dict[int, ItineraryMeal]) -> bool:
    if len(existing) != len(planned):
        return False
    for item in planned:
        row = existing.get(int(item["day_index"]))
        if row is None:
            return False
        if row.eatery_id != item.get("eatery_id"):
            return False
        if row.source != str(item.get("source", "auto")):
            return False
        if row.diet_match != str(item.get("diet_match", "n/a")):
            return False
        if _existing_alternatives(row.alternatives) != [
            int(x) for x in item.get("alternatives", [])
        ]:
            return False
        if bool(row.snack_needed) != bool(item.get("snack_needed", False)):
            return False
        if row.snack_reason != item.get("snack_reason"):
            return False
    return True


def eatery_out_dict(eatery: Eatery | None, distance_km: float | None = None) -> dict | None:
    if eatery is None:
        return None
    return {
        "id": int(eatery.id),
        "source": eatery.source,
        "osm_id": eatery.osm_id,
        "name": eatery.name,
        "amenity": eatery.amenity,
        "cuisine": eatery.cuisine,
        "diet_veg": eatery.diet_veg,
        "lat": eatery.lat,
        "lon": eatery.lon,
        "district_code": eatery.district_code,
        "opening_hours": eatery.opening_hours,
        "base_score": eatery.base_score,
        "distance_km": round(float(distance_km), 3) if distance_km is not None else None,
    }


def build_meal_outs(
    session: Session,
    itinerary: Itinerary,
    *,
    request,
    days,
    stops,
    places_by_id: dict,
) -> list[dict]:
    rows = meal_rows_for_itinerary(session, itinerary.id)
    if not rows:
        return []
    all_ids: set[int] = set()
    for row in rows.values():
        if row.eatery_id is not None:
            all_ids.add(int(row.eatery_id))
        for alt_id in _existing_alternatives(row.alternatives):
            all_ids.add(alt_id)
    eateries = {
        int(e.id): e
        for e in session.query(Eatery).filter(Eatery.id.in_(all_ids)).all()
    } if all_ids else {}
    diet = getattr(request, "diet", "any") or "any"
    day_by_index = {day.index: day for day in days}
    out: list[dict] = []
    for day_index in sorted(rows):
        row = rows[day_index]
        day = day_by_index.get(day_index)
        if day is None:
            continue
        day_stops = _day_stops(stops, day_index)
        anchor_lat, anchor_lon, _, _ = lunch_anchor(
            day,
            day_stops,
            request.base_lat,
            request.base_lon,
            places_by_id,
        )
        eatery = eateries.get(int(row.eatery_id)) if row.eatery_id is not None else None
        alt_out = []
        for alt_id in _existing_alternatives(row.alternatives):
            alt = eateries.get(alt_id)
            if alt is None:
                continue
            alt_dist = haversine_km(anchor_lat, anchor_lon, alt.lat, alt.lon)
            alt_out.append(eatery_out_dict(alt, alt_dist))
        dist = (
            haversine_km(anchor_lat, anchor_lon, eatery.lat, eatery.lon)
            if eatery is not None
            else None
        )
        out.append(
            {
                "day_index": day_index,
                "lunch_start": day.lunch_start,
                "lunch_end": day.lunch_end,
                "eatery": eatery_out_dict(eatery, dist),
                "alternatives": alt_out,
                "diet": diet,
                "diet_match": row.diet_match,
                "source": row.source,
                "snack_needed": bool(row.snack_needed),
                "snack_reason": row.snack_reason,
            }
        )
    return out


def day_anchor_for_itinerary(
    session: Session,
    itinerary: Itinerary,
    *,
    request,
    day,
    stops,
    places_by_id: dict | None = None,
):
    if places_by_id is None:
        from app.models import Place

        place_ids = {int(stop.place_id) for stop in stops}
        places_by_id = {
            int(p.id): p
            for p in session.query(Place).filter(Place.id.in_(place_ids)).all()
        } if place_ids else {}
    day_stops = _day_stops(stops, day.index)
    return lunch_anchor(
        day, day_stops, request.base_lat, request.base_lon, places_by_id
    )


__all__ = [
    "DIETS",
    "allowed_by_diet",
    "apply_meal_plan",
    "build_meal_outs",
    "day_anchor_for_itinerary",
    "diet_match_for",
    "eat_is_open_at",
    "eatery_out_dict",
    "haversine_km",
    "lunch_anchor",
    "meal_plan_for_itinerary",
    "meal_rows_for_itinerary",
    "meal_rows_match",
    "pick_day_meal",
    "plan_meals",
]
