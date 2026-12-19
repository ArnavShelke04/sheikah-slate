"""T3b: exact search-radius boundary distinguishes <= from <."""

from __future__ import annotations

from datetime import datetime

from app.models import Eatery
from app.planner import meals
from app.planner.hours import load_time_rules
from app.planner.meals import load_meal_rules, pick_day_meal
from app.planner.optimizer import PlanRequest, _build_days
from app.risk.rules import load_rules
from tests.b_support import BASE

TIME_RULES = load_time_rules()
MEAL_RULES = load_meal_rules()
RISK_RULES = load_rules()
RADIUS = float(MEAL_RULES["search_radius_km"])


def _day():
    request = PlanRequest(
        base_lat=BASE[0],
        base_lon=BASE[1],
        start_ts=datetime(2026, 12, 21, 9, 0),
        end_ts=datetime(2026, 12, 21, 19, 0),
        interests=(),
        pace="normal",
        daily_start="09:00",
        daily_end="19:00",
        diet="veg",
    )
    return _build_days(request, TIME_RULES)[0]


def _eatery() -> Eatery:
    return Eatery(
        id=7,
        source="osm",
        osm_id="node/9070",
        name="Boundary Veg",
        amenity="restaurant",
        cuisine="indian",
        diet_veg="only",
        lat=BASE[0],
        lon=BASE[1],
        district_code="49",
        opening_hours="09:00-21:00",
        base_score=5.0,
    )


def test_meals_radius_boundary_exact_value_is_chosen(monkeypatch):
    """Spec T3: an eatery at exactly search_radius_km is eligible (<= not <)."""
    monkeypatch.setattr(meals, "haversine_km", lambda *_args: RADIUS)
    request = PlanRequest(
        base_lat=BASE[0],
        base_lon=BASE[1],
        start_ts=datetime(2026, 12, 21, 9, 0),
        end_ts=datetime(2026, 12, 21, 19, 0),
        interests=(),
        pace="normal",
        daily_start="09:00",
        daily_end="19:00",
        diet="veg",
    )

    chosen = pick_day_meal(
        day=_day(),
        stops=[],
        base_lat=request.base_lat,
        base_lon=request.base_lon,
        places_by_id={},
        eateries=[_eatery()],
        hazards=[],
        risk_rules=RISK_RULES,
        meal_rules=MEAL_RULES,
        diet="veg",
    )

    assert chosen["eatery_id"] == 7
    assert chosen["snack_needed"] is False
    assert chosen["anchor_name"] == "your base"


def test_meals_radius_boundary_just_above_exact_value_is_rejected(monkeypatch):
    """Spec T3: one meter-class step beyond the radius yields snack advice."""
    monkeypatch.setattr(meals, "haversine_km", lambda *_args: RADIUS + 0.000001)
    request = PlanRequest(
        base_lat=BASE[0],
        base_lon=BASE[1],
        start_ts=datetime(2026, 12, 21, 9, 0),
        end_ts=datetime(2026, 12, 21, 19, 0),
        interests=(),
        pace="normal",
        daily_start="09:00",
        daily_end="19:00",
        diet="veg",
    )

    chosen = pick_day_meal(
        day=_day(),
        stops=[],
        base_lat=request.base_lat,
        base_lon=request.base_lon,
        places_by_id={},
        eateries=[_eatery()],
        hazards=[],
        risk_rules=RISK_RULES,
        meal_rules=MEAL_RULES,
        diet="veg",
    )

    assert chosen["eatery_id"] is None
    assert chosen["snack_needed"] is True
    assert chosen["snack_reason"] == (
        "Carry water and dry snacks. "
        "no veg restaurant found within 5 km of your base."
    )
