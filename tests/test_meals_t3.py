"""T3: meal picker diet filter, radius, hours, risk, determinism and snack advice."""

from __future__ import annotations

import math
from datetime import datetime

import pytest
from pydantic import ValidationError

from app.api.schemas import ItineraryCreate
from app.models import Eatery, ItineraryMeal
from app.planner.hours import load_time_rules
from app.planner.meals import (
    EARTH_METERS,
    allowed_by_diet,
    apply_meal_plan,
    eat_is_open_at,
    haversine_km,
    load_meal_rules,
    pick_day_meal,
)
from app.planner.optimizer import PlannedStop, PlanRequest, _build_days
from app.risk.rules import load_rules
from app.risk.scoring import Hazard
from tests.b_support import BASE, add_places, insert_itinerary, make_place, memory_factory

TIME_RULES = load_time_rules()
MEAL_RULES = load_meal_rules()
RISK_RULES = load_rules()
START = datetime(2026, 12, 21, 9, 0)
END = datetime(2026, 12, 21, 19, 0)


def _request(*, diet: str = "veg", daily_end: str = "19:00") -> PlanRequest:
    return PlanRequest(
        base_lat=BASE[0],
        base_lon=BASE[1],
        start_ts=START,
        end_ts=END,
        interests=(),
        pace="normal",
        daily_start="09:00",
        daily_end=daily_end,
        diet=diet,
    )


def _day(request: PlanRequest | None = None):
    return _build_days(request or _request(), TIME_RULES)[0]


def _eatery(
    eid: int,
    *,
    name: str | None = None,
    lat: float = BASE[0],
    lon: float = BASE[1],
    diet_veg: str = "only",
    opening_hours: str = "09:00-21:00",
    district_code: str | None = "49",
    base_score: float = 5.0,
) -> Eatery:
    return Eatery(
        id=eid,
        source="osm",
        osm_id=f"node/{eid}",
        name=name or f"Eatery {eid}",
        amenity="restaurant",
        cuisine="indian",
        diet_veg=diet_veg,
        lat=lat,
        lon=lon,
        district_code=district_code,
        opening_hours=opening_hours,
        base_score=base_score,
    )


def _pick(
    *,
    diet: str = "veg",
    eateries: list[Eatery],
    stops=None,
    places_by_id=None,
    hazards=None,
    request: PlanRequest | None = None,
    day=None,
):
    req = request or _request(diet=diet)
    chosen_day = day or _build_days(req, TIME_RULES)[0]
    return pick_day_meal(
        day=chosen_day,
        stops=stops or [],
        base_lat=req.base_lat,
        base_lon=req.base_lon,
        places_by_id=places_by_id or {},
        eateries=eateries,
        hazards=hazards or [],
        risk_rules=RISK_RULES,
        meal_rules=MEAL_RULES,
        diet=diet,
    )


def test_meals_diet_filter_veg_drops_no_and_ranks_tagged_before_unknown():
    """Spec T3: veg excludes diet=no and picks tagged only/yes before untagged."""
    near_unknown = _eatery(1, lat=BASE[0] + 0.001, diet_veg="unknown")
    near_no = _eatery(2, lat=BASE[0] + 0.002, diet_veg="no")
    farther_only = _eatery(3, lat=BASE[0] + 0.02, diet_veg="only")
    chosen = _pick(
        diet="veg",
        eateries=[near_unknown, near_no, farther_only],
    )

    assert chosen["eatery_id"] == 3
    assert chosen["diet_match"] == "tagged"
    assert allowed_by_diet(near_no, "veg") is False
    assert allowed_by_diet(near_unknown, "veg") is True


def test_meals_diet_filter_non_veg_drops_only_and_prefers_tagged_no():
    """Spec T3: non_veg excludes only restaurants and ranks tagged non-veg first."""
    near_only = _eatery(1, lat=BASE[0] + 0.001, diet_veg="only")
    near_yes = _eatery(2, lat=BASE[0] + 0.002, diet_veg="yes")
    farther_no = _eatery(3, lat=BASE[0] + 0.02, diet_veg="no")
    chosen = _pick(
        diet="non_veg",
        eateries=[near_only, near_yes, farther_no],
    )

    assert chosen["eatery_id"] == 3
    assert chosen["diet_match"] == "tagged"
    assert allowed_by_diet(near_only, "non_veg") is False


def test_meals_diet_filter_any_keeps_unknown_and_picks_nearest():
    """Spec T3: any keeps every diet tag and ranks by distance."""
    near_unknown = _eatery(1, lat=BASE[0] + 0.001, diet_veg="unknown")
    near_no = _eatery(2, lat=BASE[0] + 0.002, diet_veg="no")
    near_only = _eatery(3, lat=BASE[0] + 0.003, diet_veg="only")
    chosen = _pick(eateries=[near_unknown, near_no, near_only], diet="any")

    assert chosen["eatery_id"] == 1
    assert chosen["diet_match"] == "n/a"
    assert allowed_by_diet(near_unknown, "any") is True


def test_meals_radius_boundary_exactly_at_limit_is_chosen():
    """Spec T3: an eatery exactly at search_radius_km (<=) is eligible."""
    radius = float(MEAL_RULES["search_radius_km"])
    delta = math.degrees(radius * 1000.0 / EARTH_METERS)
    eatery = _eatery(1, lat=BASE[0] + delta)
    chosen = _pick(eateries=[eatery])

    assert haversine_km(BASE[0], BASE[1], eatery.lat, eatery.lon) == pytest.approx(radius, abs=1e-9)
    assert chosen["eatery_id"] == 1
    assert chosen["snack_needed"] is False


def test_meals_radius_boundary_just_beyond_limit_is_not_chosen():
    """Spec T3: an eatery just past search_radius_km produces snack advice."""
    radius = float(MEAL_RULES["search_radius_km"])
    delta = math.degrees((radius + 0.000001) * 1000.0 / EARTH_METERS)
    eatery = _eatery(1, lat=BASE[0] + delta)
    chosen = _pick(eateries=[eatery])

    assert chosen["eatery_id"] is None
    assert chosen["snack_needed"] is True


def test_meals_opening_hours_eatery_opening_after_lunch_start_is_skipped():
    """Spec T3: an eatery that opens after the lunch start minute is not chosen."""
    lunch_start = _day().lunch_start
    closed_at_start = _eatery(1, lat=BASE[0] + 0.001, opening_hours="12:30-22:00")
    open_at_start = _eatery(2, lat=BASE[0] + 0.002, opening_hours="12:00-22:00")
    chosen = _pick(eateries=[closed_at_start, open_at_start])

    assert lunch_start == datetime(2026, 12, 21, 12, 0)
    assert eat_is_open_at(closed_at_start, lunch_start, MEAL_RULES) is False
    assert eat_is_open_at(open_at_start, lunch_start, MEAL_RULES) is True
    assert chosen["eatery_id"] == 2


def test_meals_risk_gate_blocked_district_eatery_is_never_chosen():
    """Spec T3: a blocked district at lunch time removes its eatery from candidates."""
    lunch_start = _day().lunch_start
    blocked = _eatery(1, lat=BASE[0] + 0.001, district_code="49")
    safe = _eatery(2, lat=BASE[0] + 0.002, district_code="50")
    hazard = Hazard(
        hazard="landslide",
        level=3,
        source="sim",
        valid_from=datetime(2026, 12, 21, 11, 0),
        valid_to=datetime(2026, 12, 21, 14, 0),
        district_code="49",
    )
    chosen = _pick(eateries=[blocked, safe], hazards=[hazard])

    assert lunch_start == datetime(2026, 12, 21, 12, 0)
    assert chosen["eatery_id"] == 2


def test_meals_determinism_equal_distance_tie_breaks_by_id():
    """Spec T3: identical input gives identical pick; equal distance resolves by id."""
    first = _eatery(5, lat=BASE[0] + 0.001, diet_veg="only")
    second = _eatery(2, lat=BASE[0] - 0.001, diet_veg="only")
    first_call = _pick(eateries=[first, second])
    second_call = _pick(eateries=[first, second])

    assert first_call == second_call
    assert first_call["eatery_id"] == 2


def test_meals_apply_twice_leaves_one_row_per_day():
    """Spec T3: re-applying a meal plan replaces rows without duplicates."""
    sf = memory_factory()
    with sf() as session:
        places = [make_place(1)]
        add_places(session, places)
        itinerary = insert_itinerary(
            session,
            places,
            stop_specs=[
                (1, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30))
            ],
        )
        planned = [
            _pick(eateries=[_eatery(1)]),
        ]
        apply_meal_plan(session, itinerary.id, planned)
        apply_meal_plan(session, itinerary.id, planned)
        session.commit()
        rows = session.query(ItineraryMeal).filter_by(itinerary_id=itinerary.id).all()

    assert len(rows) == 1
    assert rows[0].day_index == 0
    assert rows[0].eatery_id == 1


def test_meals_snack_trigger_no_candidate_within_radius_names_place():
    """Spec T3: no diet-compatible eatery in radius gives snack advice naming the anchor."""
    anchor = make_place(1, name="Chopta", lat=BASE[0], lon=BASE[1])
    stop = PlannedStop(
        place_id=1,
        day_index=0,
        seq=0,
        arrive_ts=datetime(2026, 12, 21, 10, 0),
        depart_ts=datetime(2026, 12, 21, 11, 30),
        status="open",
        reasons=(),
    )
    chosen = _pick(
        eateries=[],
        stops=[stop],
        places_by_id={1: anchor},
    )

    assert chosen["snack_needed"] is True
    assert chosen["snack_reason"] == (
        "Carry water and dry snacks. no veg restaurant found within 5 km of Chopta."
    )


def test_meals_snack_trigger_lunch_cannot_fit_sets_reason():
    """Spec T3: a day with no lunch slot gets snack advice with the lunch-fit reason."""
    request = _request(daily_end="12:30")
    day = _day(request)
    chosen = _pick(eateries=[], request=request, day=day)

    assert day.lunch_start is None
    assert chosen["snack_needed"] is True
    assert chosen["snack_reason"].startswith("Carry water and dry snacks.")
    assert "Lunch break could not fit on day 1" in chosen["snack_reason"]


def test_meals_snack_trigger_all_candidates_closed_or_blocked():
    """Spec T3: when every nearby eatery is closed at lunch, snack advice is set."""
    closed = _eatery(1, opening_hours="15:00-18:00")
    chosen = _pick(eateries=[closed])

    assert chosen["eatery_id"] is None
    assert chosen["snack_needed"] is True
    assert "closed or blocked at lunch time" in chosen["snack_reason"]


def test_meals_normal_day_sets_snack_needed_false_and_water_reminder():
    """Spec T3: a matched restaurant sets snack_needed false with the YAML reminder."""
    chosen = _pick(eateries=[_eatery(1)])

    assert chosen["snack_needed"] is False
    assert chosen["snack_reason"] == MEAL_RULES["water_message"]


def test_meals_bad_diet_schema_rejects_unknown_value():
    """Spec T3: unknown diet values fail validation with 422-level error."""
    with pytest.raises(ValidationError):
        ItineraryCreate(
            base_lat=BASE[0],
            base_lon=BASE[1],
            start_ts=START,
            end_ts=END,
            diet="jain",
        )


def test_meals_missing_district_code_eatery_is_handled():
    """Spec T3: an eatery without district_code does not crash the picker."""
    eatery = _eatery(1, district_code=None)
    chosen = _pick(eateries=[eatery], hazards=[])

    assert chosen["eatery_id"] == 1
    assert chosen["snack_needed"] is False
