"""Branch-coverage tests for app/planner/optimizer.py from the planner spec."""

from __future__ import annotations

import logging
import math
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.planner.candidates import Candidate
from app.planner.hours import load_time_rules
from app.planner.optimizer import (
    NotIncluded,
    PlannedStop,
    PlanRequest,
    SolveResult,
    _build_days,
    _clock_minutes,
    _Day,
    _day_start_windows,
    _drop_reason,
    _evaluate_day_order,
    _greedy_fallback,
    _hazard_blocks_place,
    _matrix_seconds,
    _subtract_intervals,
    _validate_request,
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
        time_limit_seconds=0.3,
        force_fallback=force_fallback,
        **kwargs,
    )


def test_clock_minutes_rejects_invalid_time_text():
    with pytest.raises(ValueError, match="invalid daily time"):
        _clock_minutes("9am")


def test_build_days_daily_window_miss_returns_empty_day_list():
    req = request(
        start=datetime(2026, 12, 21, 20, 0),
        end=datetime(2026, 12, 21, 21, 0),
    )

    assert _build_days(req, TIME_RULES) == []


def test_build_days_records_lunch_notice_when_lunch_cannot_fit():
    req = request(
        start=datetime(2026, 12, 21, 13, 0),
        end=datetime(2026, 12, 21, 13, 30),
    )

    days = _build_days(req, TIME_RULES)

    assert len(days) == 1
    assert days[0].lunch_start is None
    assert days[0].lunch_end is None
    assert days[0].notice == (
        "Lunch break could not fit on day 1: "
        "no free 60-minute window starting 12:00-14:00"
    )


def test_subtract_intervals_skips_inverted_and_trims_or_removes_ranges():
    assert _subtract_intervals([(10, 20)], [(30, 25)]) == [(10, 20)]
    assert _subtract_intervals([(10, 20)], [(0, 15)]) == [(16, 20)]
    assert _subtract_intervals([(10, 20)], [(15, 25)]) == [(10, 14)]
    assert _subtract_intervals([(10, 20)], [(0, 30)]) == []


def test_hazard_blocks_place_skips_invalid_window_and_terrain_gate():
    low = make_place(1, district_code="49", elevation_m=100.0)
    invalid = Hazard(
        hazard="flood",
        level=2,
        source="sim",
        valid_from=datetime(2026, 12, 21, 10, 0),
        valid_to=datetime(2026, 12, 21, 10, 0),
        district_code="49",
    )
    gated = Hazard(
        hazard="landslide",
        level=2,
        source="forecast",
        valid_from=datetime(2026, 12, 21, 10, 0),
        valid_to=datetime(2026, 12, 21, 12, 0),
        district_code="49",
    )
    active = Hazard(
        hazard="flood",
        level=2,
        source="sim",
        valid_from=datetime(2026, 12, 21, 10, 0),
        valid_to=datetime(2026, 12, 21, 12, 0),
        district_code="49",
    )

    assert not _hazard_blocks_place(low, invalid, RULES)
    assert not _hazard_blocks_place(low, gated, RULES)
    assert _hazard_blocks_place(low, active, RULES)


def test_day_start_windows_returns_empty_for_closed_day():
    day = _Day(
        index=0,
        day=START.date(),
        start=START,
        end=START,
        lunch_start=None,
        lunch_end=None,
    )
    place = make_place(1)

    assert _day_start_windows(place, day, request(), 1800, [], RULES, TIME_RULES) == []


def test_drop_reason_reports_sunset_sunrise_and_drive_limit_reasons():
    days = _build_days(request(), TIME_RULES)
    sunset = make_place(1, name="Sunset Point", opening_hours="20:00-22:00")
    sunrise = make_place(2, name="Sunrise Point", opening_hours="20:00-22:00")
    drive = make_place(3, name="Far Museum", opening_hours="09:00-18:00")
    matrix = [[0.0, 1000.0], [1000.0, 0.0]]

    assert _drop_reason(
        sunset, request(), days, 1800, matrix, 1, [], RULES, TIME_RULES, False
    ) == "no safe start window: sunset"
    assert _drop_reason(
        sunrise, request(), days, 1800, matrix, 1, [], RULES, TIME_RULES, False
    ) == "no safe start window: sunrise"
    assert _drop_reason(
        drive,
        request(max_daily_drive_seconds=100),
        days,
        1800,
        matrix,
        1,
        [],
        RULES,
        TIME_RULES,
        True,
    ) == "must-visit not included: drive time exceeds daily driving limit"


def test_solve_optimizer_without_overlapping_days_reports_outside_daily_window():
    place = make_place(1)
    req = request(
        start=datetime(2026, 12, 21, 20, 0),
        end=datetime(2026, 12, 21, 21, 0),
    )

    result = _solve([place], constant_matrix(2, 300.0), req=req)

    assert result.solver == "ortools"
    assert result.stops == ()
    assert result.notices == ("daily window does not intersect the trip",)
    assert result.not_included == (
        NotIncluded(1, "Place 1", "no visitable window: outside daily window"),
    )


def test_evaluate_day_order_rejects_unusable_matrix_and_long_visit():
    place = make_place(1)
    days = _build_days(request(), TIME_RULES)
    day = days[0]
    candidates = _candidates(place)
    windows = {1: [(0, 36000)]}
    visits = {1: 1800}
    request_value = request()

    inf_outbound = [[0.0, math.inf], [math.inf, 0.0]]
    over_budget = [[0.0, 100.0], [100.0, 0.0]]
    inf_return = [[0.0, 0.0], [math.inf, 0.0]]
    return_over_budget = [[0.0, 300.0], [300.0, 0.0]]
    long_visit = {1: 11 * 3600}

    assert _evaluate_day_order(
        [0], day, request_value, candidates, {}, windows,
        inf_outbound, visits, 600,
    ) is None
    assert _evaluate_day_order(
        [0], day, request(max_daily_drive_seconds=50), candidates, {}, windows,
        over_budget, visits, 600,
    ) is None
    assert _evaluate_day_order(
        [0], day, request_value, candidates, {}, windows,
        [[0.0, 0.0], [0.0, 0.0]], long_visit, 600,
    ) is None
    assert _evaluate_day_order(
        [0], day, request_value, candidates, {}, windows,
        inf_return, visits, 600,
    ) is None
    assert _evaluate_day_order(
        [0], day, request(max_daily_drive_seconds=400), candidates, {}, windows,
        return_over_budget, visits, 600,
    ) is None
    assert _evaluate_day_order(
        [0], day, request_value, candidates, {}, windows,
        [[0.0, 0.0], [0.0, 0.0]], visits, 11 * 3600,
    ) is None


def test_greedy_fallback_skips_day_when_return_matrix_is_unusable():
    place = make_place(1)
    days = _build_days(request(), TIME_RULES)
    matrix = [[math.inf]]

    result = _greedy_fallback(
        request(),
        _candidates(place),
        days,
        matrix,
        [],
        RULES,
        TIME_RULES,
        {1: 1800},
        600,
        {1: "blocked by hazard"},
    )

    assert result.stops == ()
    assert result.not_included == (NotIncluded(1, "Place 1", "blocked by hazard"),)


def test_greedy_fallback_2opt_improves_initial_order():
    places = [
        make_place(1, name="First", opening_hours="09:00-18:00"),
        make_place(2, name="Second", opening_hours="09:00-18:00"),
        make_place(3, name="Third", opening_hours="09:00-18:00"),
    ]
    # Asymmetric matrix: greedy insertion starts 1,2,3; reversing gives shorter finish.
    matrix = [
        [0.0, 10.0, 10.0, 10.0],
        [10.0, 0.0, 100.0, 10.0],
        [10.0, 10.0, 0.0, 100.0],
        [10.0, 100.0, 10.0, 0.0],
    ]
    result = _greedy_fallback(
        request(),
        _candidates(*places),
        _build_days(request(), TIME_RULES),
        matrix,
        [],
        RULES,
        TIME_RULES,
        {1: 1800, 2: 1800, 3: 1800},
        600,
        {},
    )

    assert result.solver == "greedy+2opt"
    assert [stop.place_id for stop in result.stops] == [3, 2, 1]


def test_validate_plan_safety_rejects_bad_times_dates_and_day_window():
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    base = PlannedStop(
        1,
        0,
        0,
        datetime(2026, 12, 21, 10, 0),
        datetime(2026, 12, 21, 10, 30),
        "open",
    )
    zero_length = SolveResult(
        stops=(PlannedStop(1, 0, 0, base.arrive_ts, base.arrive_ts, "open"),)
    )
    wrong_date = SolveResult(
        stops=(
            PlannedStop(
                1,
                0,
                0,
                datetime(2026, 12, 22, 10, 0),
                datetime(2026, 12, 22, 10, 30),
                "open",
            ),
        )
    )
    before_start = SolveResult(
        stops=(
            PlannedStop(
                1,
                0,
                0,
                datetime(2026, 12, 21, 8, 30),
                datetime(2026, 12, 21, 9, 0),
                "open",
            ),
        )
    )
    after_end = SolveResult(
        stops=(
            PlannedStop(
                1,
                0,
                0,
                datetime(2026, 12, 21, 18, 45),
                datetime(2026, 12, 21, 19, 15),
                "open",
            ),
        )
    )
    early_request = request(start=datetime(2026, 12, 21, 10, 0))
    early_stop = SolveResult(
        stops=(
            PlannedStop(
                1,
                0,
                0,
                datetime(2026, 12, 21, 9, 0),
                datetime(2026, 12, 21, 9, 30),
                "open",
            ),
        )
    )

    assert not validate_plan_safety(
        zero_length, request(), [], RULES, places={1: place}, time_rules=TIME_RULES
    )
    assert not validate_plan_safety(
        wrong_date, request(), [], RULES, places={1: place}, time_rules=TIME_RULES
    )
    assert not validate_plan_safety(
        before_start, request(), [], RULES, places={1: place}, time_rules=TIME_RULES
    )
    assert not validate_plan_safety(
        after_end, request(), [], RULES, places={1: place}, time_rules=TIME_RULES
    )
    assert not validate_plan_safety(
        early_stop, early_request, [], RULES, places={1: place}, time_rules=TIME_RULES
    )


def test_validate_plan_safety_accepts_without_places_and_rejects_bad_matrix_paths():
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    stop = PlannedStop(
        1,
        0,
        0,
        datetime(2026, 12, 21, 9, 10),
        datetime(2026, 12, 21, 9, 40),
        "open",
    )
    result = SolveResult(stops=(stop,))
    good_matrix = [[0.0, 600.0], [600.0, 0.0]]

    assert validate_plan_safety(result, request(), [], RULES, time_rules=TIME_RULES)
    assert not validate_plan_safety(
        result,
        request(),
        [],
        RULES,
        places={1: place},
        time_rules=TIME_RULES,
        matrix=good_matrix,
        matrix_index={},
    )
    assert not validate_plan_safety(
        result,
        request(max_daily_drive_seconds=500),
        [],
        RULES,
        places={1: place},
        time_rules=TIME_RULES,
        matrix=good_matrix,
        matrix_index={1: 1},
    )
    assert not validate_plan_safety(
        result,
        request(),
        [],
        RULES,
        places={1: place},
        time_rules=TIME_RULES,
        matrix=[[0.0, 600.0], [math.inf, 0.0]],
        matrix_index={1: 1},
    )


def test_matrix_seconds_and_finite_values_reject_bad_cells():
    assert _matrix_seconds([[True]], 0, 0) is None
    assert _matrix_seconds([["600"]], 0, 0) is None
    assert _matrix_seconds([[math.nan]], 0, 0) is None
    assert _matrix_seconds([[10.2]], 0, 0) == 11
    assert _matrix_seconds([[100000000.0]], 0, 0) is None


def test_validate_request_rejects_non_datetime_and_out_of_range_longitude():
    bad_time = SimpleNamespace(
        start_ts="not-a-time",
        end_ts=END,
        base_lat=BASE[0],
        base_lon=BASE[1],
        max_daily_drive_seconds=3600,
    )
    bad_lon = PlanRequest(
        base_lat=BASE[0],
        base_lon=181.0,
        start_ts=START,
        end_ts=END,
    )

    with pytest.raises(ValueError, match="must be datetimes"):
        _validate_request(bad_time)
    with pytest.raises(ValueError, match="base_lon out of range"):
        _validate_request(bad_lon)


def test_solve_optimizer_rejects_invalid_pace_buffer(monkeypatch):
    place = make_place(1)
    monkeypatch.setattr(
        "app.planner.optimizer.pace_settings", lambda _pace, _rules: (1.0, "bad")
    )

    with pytest.raises(ValueError, match="invalid pace buffer"):
        _solve([place], constant_matrix(2, 300.0))


def test_solve_optimizer_falls_back_when_ortools_returns_none(monkeypatch, caplog):
    place = make_place(1)
    monkeypatch.setattr("app.planner.optimizer._solve_with_ortools", lambda **_: None)
    caplog.set_level(logging.WARNING, logger="app.planner.optimizer")

    result = _solve([place], constant_matrix(2, 300.0))

    assert result.solver == "greedy+2opt"
    assert [stop.place_id for stop in result.stops] == [1]
    assert "OR-Tools returned no solution; using greedy fallback" in caplog.messages


def test_solve_optimizer_falls_back_when_ortools_solution_fails_validation(
    monkeypatch, caplog
):
    place = make_place(1)
    unsafe = SolveResult(
        stops=(
            PlannedStop(
                1,
                0,
                0,
                datetime(2026, 12, 21, 12, 0),
                datetime(2026, 12, 21, 12, 30),
                "open",
            ),
        )
    )
    monkeypatch.setattr(
        "app.planner.optimizer._solve_with_ortools", lambda **_: unsafe
    )
    caplog.set_level(logging.WARNING, logger="app.planner.optimizer")

    result = _solve([place], constant_matrix(2, 300.0))

    assert result.solver == "greedy+2opt"
    assert "OR-Tools solution failed safety validation; using greedy fallback" in (
        caplog.messages
    )


def test_solve_optimizer_merges_adjacent_windows_and_removes_gap_between_openings():
    place = make_place(
        1,
        opening_hours="09:00-11:00,11:00-13:00,14:00-16:00",
        visit_minutes=30,
        district_code="55",
    )

    result = _solve([place], constant_matrix(2, 300.0))

    assert result.solver == "ortools"
    assert [(s.arrive_ts, s.depart_ts) for s in result.stops] == [
        (datetime(2026, 12, 21, 9, 5), datetime(2026, 12, 21, 9, 35))
    ]


def test_solve_optimizer_reports_pre_dropped_place_with_ortools_active_place():
    safe = make_place(1, district_code="55", opening_hours="09:00-18:00")
    blocked = make_place(2, district_code="49", opening_hours="09:00-18:00")
    hazard = Hazard(
        hazard="flood",
        level=3,
        source="sim",
        valid_from=datetime(2026, 12, 21, 8, 0),
        valid_to=datetime(2026, 12, 21, 20, 0),
        district_code="49",
    )

    result = _solve([safe, blocked], constant_matrix(3, 300.0), hazards=[hazard])

    assert result.solver == "ortools"
    assert [stop.place_id for stop in result.stops] == [1]
    assert result.not_included[0].place_id == 2
    assert "flood" in result.not_included[0].reason
