"""B3: route-aware plan safety validation (travel time and daily drive budget)."""

from __future__ import annotations

import math
from datetime import datetime

import pytest

from app.planner.hours import load_time_rules
from app.planner.optimizer import (
    PlannedStop,
    SolveResult,
    validate_plan_safety,
)
from app.risk.rules import load_rules
from tests.b_support import make_place, request

RULES = load_rules()
TIME_RULES = load_time_rules()


def _one_stop_result(arrive=datetime(2026, 12, 21, 9, 10), depart=datetime(2026, 12, 21, 9, 40)):
    return SolveResult(
        stops=(
            PlannedStop(
                place_id=1,
                day_index=0,
                seq=0,
                arrive_ts=arrive,
                depart_ts=depart,
                status="open",
            ),
        )
    )


def test_validate_plan_safety_accepts_route_within_travel_and_drive_bounds():
    """Spec B3: arrival after travel and return within day and drive budget is safe."""
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    matrix = [[0.0, 600.0], [600.0, 0.0]]

    assert validate_plan_safety(
        _one_stop_result(),
        request(),
        [],
        RULES,
        places={1: place},
        time_rules=TIME_RULES,
        matrix=matrix,
        matrix_index={1: 1},
    )


def test_validate_plan_safety_rejects_arrival_before_travel_time():
    """Spec B3: arriving before base travel completes violates the time dimension."""
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    matrix = [[0.0, 600.0], [600.0, 0.0]]

    assert not validate_plan_safety(
        _one_stop_result(
            arrive=datetime(2026, 12, 21, 9, 9, 59),
            depart=datetime(2026, 12, 21, 9, 39, 59),
        ),
        request(),
        [],
        RULES,
        places={1: place},
        time_rules=TIME_RULES,
        matrix=matrix,
        matrix_index={1: 1},
    )
    assert validate_plan_safety(
        _one_stop_result(
            arrive=datetime(2026, 12, 21, 9, 10, 0),
            depart=datetime(2026, 12, 21, 9, 40, 0),
        ),
        request(),
        [],
        RULES,
        places={1: place},
        time_rules=TIME_RULES,
        matrix=matrix,
        matrix_index={1: 1},
    )


def test_validate_plan_safety_drive_budget_boundary_includes_return_leg():
    """Spec B3: total daily drive includes the return leg and is inclusive at the limit."""
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    matrix = [[0.0, 600.0], [600.0, 0.0]]

    assert not validate_plan_safety(
        _one_stop_result(),
        request(max_daily_drive_seconds=1199),
        [],
        RULES,
        places={1: place},
        time_rules=TIME_RULES,
        matrix=matrix,
        matrix_index={1: 1},
    )
    assert validate_plan_safety(
        _one_stop_result(),
        request(max_daily_drive_seconds=1200),
        [],
        RULES,
        places={1: place},
        time_rules=TIME_RULES,
        matrix=matrix,
        matrix_index={1: 1},
    )


def test_validate_plan_safety_rejects_return_after_day_end():
    """Spec B3: the vehicle must return to base by the day window end."""
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    matrix = [[0.0, 600.0], [600.0, 0.0]]
    req = request(daily_start="09:00", daily_end="09:59")

    assert not validate_plan_safety(
        _one_stop_result(),
        req,
        [],
        RULES,
        places={1: place},
        time_rules=TIME_RULES,
        matrix=matrix,
        matrix_index={1: 1},
    )


def test_validate_plan_safety_rejects_missing_index_and_bad_matrix_cells():
    """Spec B3: missing matrix_index or non-finite matrix cells fail safely."""
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    matrix = [[0.0, 600.0], [600.0, 0.0]]
    with pytest.raises(ValueError):
        validate_plan_safety(
            _one_stop_result(),
            request(),
            [],
            RULES,
            places={1: place},
            time_rules=TIME_RULES,
            matrix=matrix,
        )
    assert not validate_plan_safety(
        _one_stop_result(),
        request(),
        [],
        RULES,
        places={1: place},
        time_rules=TIME_RULES,
        matrix=[[0.0, math.inf], [600.0, 0.0]],
        matrix_index={1: 1},
    )
    assert not validate_plan_safety(
        _one_stop_result(),
        request(),
        [],
        RULES,
        places={1: place},
        time_rules=TIME_RULES,
        matrix=matrix,
        matrix_index={1: 99},
    )


def test_validate_plan_safety_second_call_is_deterministic():
    """Spec B3: repeated validation with identical inputs returns the same result."""
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    matrix = [[0.0, 600.0], [600.0, 0.0]]
    result = _one_stop_result()
    first = validate_plan_safety(
        result, request(), [], RULES, places={1: place}, time_rules=TIME_RULES,
        matrix=matrix, matrix_index={1: 1},
    )
    second = validate_plan_safety(
        result, request(), [], RULES, places={1: place}, time_rules=TIME_RULES,
        matrix=matrix, matrix_index={1: 1},
    )

    assert first is True
    assert second is True
