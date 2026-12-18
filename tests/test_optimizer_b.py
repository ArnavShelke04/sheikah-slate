"""B3: OR-Tools planner, fallback, safety validation and day windows."""

from __future__ import annotations

from datetime import datetime

import pytest

from app.planner.candidates import Candidate
from app.planner.hours import load_time_rules
from app.planner.optimizer import (
    NotIncluded,
    PlannedStop,
    PlanRequest,
    SolveResult,
    _build_days,
    solve_optimizer,
    validate_plan_safety,
)
from app.risk.rules import load_rules
from app.risk.scoring import Hazard
from tests.b_support import (
    BASE,
    END,
    START,
    constant_matrix,
    make_place,
    request,
)

RULES = load_rules()
TIME_RULES = load_time_rules()


def _candidates(*places):
    return [Candidate(place=place, score=float(place.base_score)) for place in places]


def _solve(places, mat, *, req=None, hazards=(), force_fallback=False, **kwargs):
    return solve_optimizer(
        req or request(),
        _candidates(*places),
        mat,
        list(hazards),
        RULES,
        time_rules=TIME_RULES,
        time_limit_seconds=kwargs.pop("time_limit_seconds", 0.5),
        force_fallback=force_fallback,
        **kwargs,
    )


def test_build_days_default_request_has_nine_to_seven_window_and_lunch():
    """Spec B3: default day is 09:00-19:00 with a 60 minute lunch starting 12:00."""
    days = _build_days(request(), TIME_RULES)

    assert len(days) == 1
    assert days[0].day == datetime(2026, 12, 21).date()
    assert days[0].start == datetime(2026, 12, 21, 9, 0)
    assert days[0].end == datetime(2026, 12, 21, 19, 0)
    assert days[0].lunch_start == datetime(2026, 12, 21, 12, 0)
    assert days[0].lunch_end == datetime(2026, 12, 21, 13, 0)
    assert days[0].notice is None


def test_build_days_custom_daily_window_is_configurable():
    """Spec B3: request daily_start and daily_end override the default window."""
    req = request(daily_start="10:00", daily_end="15:00")
    days = _build_days(req, TIME_RULES)

    assert len(days) == 1
    assert days[0].start == datetime(2026, 12, 21, 10, 0)
    assert days[0].end == datetime(2026, 12, 21, 15, 0)
    assert days[0].lunch_start == datetime(2026, 12, 21, 12, 0)
    assert days[0].lunch_end == datetime(2026, 12, 21, 13, 0)


def test_build_days_multi_day_spans_each_calendar_date():
    """Spec B3: multi-day trips produce one vehicle-day per calendar date."""
    req = request(start=datetime(2026, 12, 21, 9, 0), end=datetime(2026, 12, 23, 19, 0))
    days = _build_days(req, TIME_RULES)

    assert [day.index for day in days] == [0, 1, 2]
    assert [day.day.isoformat() for day in days] == [
        "2026-12-21",
        "2026-12-22",
        "2026-12-23",
    ]
    assert all(day.lunch_start is not None for day in days)


def test_build_days_bad_window_raises():
    """Spec B3: reversed trip or daily windows are rejected."""
    with pytest.raises(ValueError):
        _build_days(request(start=END, end=START), TIME_RULES)
    with pytest.raises(ValueError):
        _build_days(request(daily_start="18:00", daily_end="09:00"), TIME_RULES)


@pytest.mark.parametrize("force_fallback", [False, True])
def test_solve_optimizer_respects_lunch_break_whole_visit(force_fallback):
    """Spec B3: lunch 12:00-13:00 is forbidden; a 11:45-13:30 place starts at 13:00."""
    place = make_place(
        1,
        category="museum",
        opening_hours="11:45-13:30",
        visit_minutes=30,
        district_code="49",
    )
    result = _solve(
        [place],
        constant_matrix(2, 600.0),
        force_fallback=force_fallback,
    )

    assert result.solver == ("greedy+2opt" if force_fallback else "ortools")
    assert len(result.stops) == 1
    stop = result.stops[0]
    assert stop.arrive_ts == datetime(2026, 12, 21, 13, 0)
    assert stop.depart_ts == datetime(2026, 12, 21, 13, 30)
    assert stop.status == "open"
    assert result.not_included == ()


@pytest.mark.parametrize("force_fallback", [False, True])
def test_solve_optimizer_respects_opening_hours_and_daily_window(force_fallback):
    """Spec B3/B4: arrival waits for opening time and stays inside custom daily window."""
    place = make_place(
        1,
        category="museum",
        opening_hours="10:00-18:00",
        visit_minutes=30,
    )
    req = request(daily_start="10:00", daily_end="15:00")
    result = _solve(
        [place],
        constant_matrix(2, 600.0),
        req=req,
        force_fallback=force_fallback,
    )

    stop = result.stops[0]
    assert stop.arrive_ts == datetime(2026, 12, 21, 10, 10)
    assert stop.depart_ts == datetime(2026, 12, 21, 10, 40)
    assert stop.day_index == 0


@pytest.mark.parametrize("force_fallback", [False, True])
def test_solve_optimizer_avoids_level_two_hazard_for_whole_visit(force_fallback):
    """Spec B3: level-2 hazard forbids overlap with any part of the visit."""
    place = make_place(
        1,
        category="museum",
        opening_hours="09:00-18:00",
        visit_minutes=60,
        district_code="49",
    )
    hazard = Hazard(
        hazard="landslide",
        level=2,
        source="sim",
        valid_from=datetime(2026, 12, 21, 9, 30),
        valid_to=datetime(2026, 12, 21, 10, 30),
        district_code="49",
    )
    result = _solve(
        [place],
        constant_matrix(2, 600.0),
        hazards=[hazard],
        force_fallback=force_fallback,
    )

    stop = result.stops[0]
    assert stop.arrive_ts == datetime(2026, 12, 21, 10, 30)
    assert stop.depart_ts == datetime(2026, 12, 21, 11, 30)
    assert stop.status == "open"


def test_solve_optimizer_all_day_level_three_hazard_lists_not_included_reason():
    """Spec B3: a blocked place is omitted with a hazard reason in not_included."""
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30, district_code="49")
    hazard = Hazard(
        hazard="landslide",
        level=3,
        source="sim",
        valid_from=datetime(2026, 12, 21, 8, 0),
        valid_to=datetime(2026, 12, 21, 20, 0),
        district_code="49",
    )
    result = _solve([place], constant_matrix(2, 600.0), hazards=[hazard])

    assert result.stops == ()
    assert len(result.not_included) == 1
    item = result.not_included[0]
    assert item.place_id == 1
    assert "landslide" in item.reason
    assert "level 3" in item.reason


def test_solve_optimizer_must_visit_blocked_reason_has_prefix():
    """Spec B3: must-visit exclusions keep the must-visit reason prefix."""
    place = make_place(1, opening_hours="20:00-22:00", visit_minutes=30)
    req = request(must_visit_ids=(1,))
    result = _solve([place], constant_matrix(2, 600.0), req=req)

    assert result.not_included == (
        NotIncluded(
            1,
            place.name,
            "must-visit not included: no visitable window (opening hours / sunset)",
        ),
    )


@pytest.mark.parametrize("force_fallback", [False, True])
def test_solve_optimizer_keeps_must_visit_over_higher_score_optional(force_fallback):
    """Spec B3: must-visit places get a very large drop penalty and stay in plan."""
    must_place = make_place(1, name="Must", score=1.0, visit_minutes=30)
    optional = make_place(2, name="Optional", score=100.0, visit_minutes=30)
    req = request(
        start=datetime(2026, 12, 21, 9, 0),
        end=datetime(2026, 12, 21, 10, 15),
        must_visit_ids=(1,),
    )
    result = _solve(
        [must_place, optional],
        constant_matrix(3, 600.0),
        req=req,
        force_fallback=force_fallback,
    )

    assert [stop.place_id for stop in result.stops] == [1]
    assert [item.place_id for item in result.not_included] == [2]
    assert "not selected" in result.not_included[0].reason


@pytest.mark.parametrize("force_fallback", [False, True])
def test_solve_optimizer_drops_lowest_score_first_when_over_budget(force_fallback):
    """Spec B3: only one stop fits; the highest score is kept and others explained."""
    low = make_place(1, name="Low", score=1.0, visit_minutes=30)
    mid = make_place(2, name="Mid", score=5.0, visit_minutes=30)
    high = make_place(3, name="High", score=10.0, visit_minutes=30)
    req = request(
        start=datetime(2026, 12, 21, 9, 0),
        end=datetime(2026, 12, 21, 10, 15),
    )
    result = _solve(
        [low, mid, high],
        constant_matrix(4, 600.0),
        req=req,
        force_fallback=force_fallback,
    )

    assert [stop.place_id for stop in result.stops] == [3]
    assert {item.place_id for item in result.not_included} == {1, 2}
    assert all("not selected" in item.reason for item in result.not_included)


def test_solve_optimizer_drop_multiplier_prefers_previous_stop():
    """Spec B3/B6: a 1.2 drop penalty multiplier can keep the lower-score stop."""
    previous = make_place(1, name="Previous", score=10.0, visit_minutes=30)
    higher = make_place(2, name="Higher", score=11.0, visit_minutes=30)
    req = request(
        start=datetime(2026, 12, 21, 9, 0),
        end=datetime(2026, 12, 21, 10, 15),
    )
    baseline = _solve([previous, higher], constant_matrix(3, 600.0), req=req)
    biased = _solve(
        [previous, higher],
        constant_matrix(3, 600.0),
        req=req,
        drop_multipliers={1: 1.2},
    )

    assert [stop.place_id for stop in baseline.stops] == [2]
    assert [stop.place_id for stop in biased.stops] == [1]


@pytest.mark.parametrize("force_fallback", [False, True])
def test_solve_optimizer_multi_day_assigns_separate_vehicles(force_fallback):
    """Spec B3: a two-day request uses one vehicle per day with each day's window."""
    first = make_place(1, opening_hours="09:00-09:45", visit_minutes=30)
    second = make_place(2, opening_hours="09:00-09:45", visit_minutes=30)
    req = request(
        start=datetime(2026, 12, 21, 9, 0),
        end=datetime(2026, 12, 22, 19, 0),
    )
    result = _solve(
        [first, second],
        constant_matrix(3, 300.0),
        req=req,
        force_fallback=force_fallback,
    )

    assert len(result.stops) == 2
    assert {stop.day_index for stop in result.stops} == {0, 1}
    arrivals = sorted(stop.arrive_ts for stop in result.stops)
    assert arrivals == [
        datetime(2026, 12, 21, 9, 5),
        datetime(2026, 12, 22, 9, 5),
    ]


def test_solve_optimizer_identical_input_is_deterministic():
    """Spec B3: two solves with identical inputs return identical stops and drops."""
    places = [
        make_place(1, opening_hours="09:00-18:00", visit_minutes=30, score=3.0),
        make_place(2, opening_hours="09:00-18:00", visit_minutes=45, score=5.0),
        make_place(3, opening_hours="10:00-17:00", visit_minutes=30, score=4.0),
    ]
    first = _solve(places, constant_matrix(4, 600.0), time_limit_seconds=0.3)
    second = _solve(places, constant_matrix(4, 600.0), time_limit_seconds=0.3)

    assert first == second
    assert first.solver == "ortools"


def test_solve_optimizer_fallback_returns_safe_valid_plan():
    """Spec B3: forced greedy+2-opt fallback keeps safe stops and explains drops."""
    safe = make_place(
        1, opening_hours="09:00-18:00", visit_minutes=30, district_code="55"
    )
    blocked = make_place(2, opening_hours="09:00-18:00", visit_minutes=30, district_code="49")
    hazard = Hazard(
        hazard="flood",
        level=3,
        source="sim",
        valid_from=datetime(2026, 12, 21, 8, 0),
        valid_to=datetime(2026, 12, 21, 20, 0),
        district_code="49",
    )
    result = _solve(
        [safe, blocked],
        constant_matrix(3, 600.0),
        hazards=[hazard],
        force_fallback=True,
    )

    assert result.solver == "greedy+2opt"
    assert [stop.place_id for stop in result.stops] == [1]
    assert [item.place_id for item in result.not_included] == [2]
    assert "flood" in result.not_included[0].reason
    assert validate_plan_safety(
        result,
        request(),
        [hazard],
        RULES,
        places={1: safe, 2: blocked},
        time_rules=TIME_RULES,
    )


def test_solve_optimizer_rejects_missing_arguments():
    """Spec B3: missing solver inputs are rejected instead of defaulting."""
    place = make_place(1)
    candidates = _candidates(place)
    mat = constant_matrix(2, 600.0)
    with pytest.raises(ValueError):
        solve_optimizer(None, candidates, mat, [], RULES, time_rules=TIME_RULES)
    with pytest.raises(ValueError):
        solve_optimizer(request(), None, mat, [], RULES, time_rules=TIME_RULES)
    with pytest.raises(ValueError):
        solve_optimizer(request(), candidates, None, [], RULES, time_rules=TIME_RULES)
    with pytest.raises(ValueError):
        solve_optimizer(request(), candidates, mat, None, RULES, time_rules=TIME_RULES)
    with pytest.raises(ValueError):
        solve_optimizer(request(), candidates, mat, [], None, time_rules=TIME_RULES)


@pytest.mark.parametrize(
    "bad_request",
    [
        request(start=END, end=START),
        request(max_daily_drive_seconds=0),
        PlanRequest(
            base_lat=BASE[0],
            base_lon=BASE[1],
            start_ts=datetime(2026, 12, 21, 9, 0, tzinfo=__import__("datetime").timezone.utc),
            end_ts=END,
        ),
        PlanRequest(base_lat=95.0, base_lon=BASE[1], start_ts=START, end_ts=END),
        request(daily_start="09:00", daily_end="08:00"),
    ],
)
def test_solve_optimizer_rejects_invalid_request(bad_request):
    """Spec B3: reversed windows, bad bounds and timezone-aware timestamps fail."""
    place = make_place(1)
    with pytest.raises(ValueError):
        _solve([place], constant_matrix(2, 600.0), req=bad_request)


def test_solve_optimizer_rejects_matrix_dimension_mismatch():
    """Spec B3: matrix must be square with one base plus one row per candidate."""
    place = make_place(1)
    with pytest.raises(ValueError):
        _solve([place], constant_matrix(1, 600.0))
    with pytest.raises(ValueError):
        _solve([place], [[0.0, 1.0], [1.0]])


def test_validate_plan_safety_accepts_safe_stop_inside_window():
    """Spec B3: a stop inside opening hours with no hazard is safe."""
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    result = SolveResult(
        stops=(
            PlannedStop(
                place_id=1,
                day_index=0,
                seq=0,
                arrive_ts=datetime(2026, 12, 21, 10, 0),
                depart_ts=datetime(2026, 12, 21, 10, 30),
                status="open",
            ),
        )
    )

    assert validate_plan_safety(
        result,
        request(),
        [],
        RULES,
        places={1: place},
        time_rules=TIME_RULES,
    )


def test_validate_plan_safety_rejects_lunch_overlap():
    """Spec B3/B6: a visit overlapping 12:00-13:00 is not safe."""
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    result = SolveResult(
        stops=(
            PlannedStop(
                place_id=1,
                day_index=0,
                seq=0,
                arrive_ts=datetime(2026, 12, 21, 12, 0),
                depart_ts=datetime(2026, 12, 21, 12, 30),
                status="open",
            ),
        )
    )

    assert not validate_plan_safety(
        result,
        request(),
        [],
        RULES,
        places={1: place},
        time_rules=TIME_RULES,
    )


def test_validate_plan_safety_rejects_hazard_overlapping_visit_end():
    """Spec B3/B6: a level-2 hazard intersecting the visit makes the stop unsafe."""
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30, district_code="49")
    hazard = Hazard(
        hazard="landslide",
        level=2,
        source="sim",
        valid_from=datetime(2026, 12, 21, 10, 15),
        valid_to=datetime(2026, 12, 21, 10, 45),
        district_code="49",
    )
    result = SolveResult(
        stops=(
            PlannedStop(
                place_id=1,
                day_index=0,
                seq=0,
                arrive_ts=datetime(2026, 12, 21, 10, 0),
                depart_ts=datetime(2026, 12, 21, 10, 30),
                status="open",
            ),
        )
    )

    assert not validate_plan_safety(
        result,
        request(),
        [hazard],
        RULES,
        places={1: place},
        time_rules=TIME_RULES,
    )


def test_validate_plan_safety_rejects_outside_opening_and_bad_day():
    """Spec B3: arrival outside opening window or unknown day index is rejected."""
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    late = SolveResult(
        stops=(
            PlannedStop(
                place_id=1,
                day_index=0,
                seq=0,
                arrive_ts=datetime(2026, 12, 21, 18, 0),
                depart_ts=datetime(2026, 12, 21, 18, 30),
                status="open",
            ),
        )
    )
    wrong_day = SolveResult(
        stops=(
            PlannedStop(
                place_id=1,
                day_index=1,
                seq=0,
                arrive_ts=datetime(2026, 12, 21, 10, 0),
                depart_ts=datetime(2026, 12, 21, 10, 30),
                status="open",
            ),
        )
    )

    assert not validate_plan_safety(
        late, request(), [], RULES, places={1: place}, time_rules=TIME_RULES
    )
    assert not validate_plan_safety(
        wrong_day, request(), [], RULES, places={1: place}, time_rules=TIME_RULES
    )


def test_validate_plan_safety_rejects_overlapping_stops_and_missing_input():
    """Spec B3: overlapping stops fail and None result/request are rejected."""
    place_a = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    place_b = make_place(2, opening_hours="09:00-18:00", visit_minutes=30)
    overlapping = SolveResult(
        stops=(
            PlannedStop(
                1,
                0,
                0,
                datetime(2026, 12, 21, 10, 0),
                datetime(2026, 12, 21, 10, 30),
                "open",
            ),
            PlannedStop(
                2,
                0,
                1,
                datetime(2026, 12, 21, 10, 15),
                datetime(2026, 12, 21, 10, 45),
                "open",
            ),
        )
    )

    assert not validate_plan_safety(
        overlapping,
        request(),
        [],
        RULES,
        places={1: place_a, 2: place_b},
        time_rules=TIME_RULES,
    )
    with pytest.raises(ValueError):
        validate_plan_safety(None, request(), [], RULES, places={}, time_rules=TIME_RULES)
