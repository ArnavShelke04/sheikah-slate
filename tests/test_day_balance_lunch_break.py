"""Spec: lunch is a real break, earlier days fill first, candidates stay near the base.

Rules come from data/time_rules.yaml (lunch and planning blocks).
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

from b_support import FakeRoutingProvider, memory_factory
from shapely.geometry import LineString

from app.models import Place
from app.planner.hours import load_time_rules
from app.planner.optimizer import PlanRequest, _day_cost_factor
from app.planner.service import _candidate_drive_bound, _compute_lunch_breaks, create_plan_bundle
from app.providers.base import RouteLeg

BASE = (31.1048, 77.1734)
START = datetime(2026, 12, 20, 9, 0)
END = datetime(2026, 12, 22, 19, 0)


def _place(idx: int, lat_offset: float) -> Place:
    return Place(
        id=idx,
        source="osm",
        name=f"Place {idx}",
        category="museum",
        lat=BASE[0] + lat_offset,
        lon=BASE[1],
        district_code="1",
        elevation_m=300.0,
        opening_hours="09:00-18:00",
        visit_minutes=60,
        base_score=8.0,
    )


def _plan(seconds: float, count: int):
    factory = memory_factory()
    with factory() as session:
        session.add_all([_place(i + 1, 0.001 * (i + 1)) for i in range(count)])
        session.commit()
        request = PlanRequest(BASE[0], BASE[1], START, END)
        return asyncio.run(
            create_plan_bundle(
                session,
                request,
                FakeRoutingProvider(seconds=seconds),
                time_limit_seconds=2.0,
            )
        )


def _stops_by_day(bundle) -> list[int]:
    counts = [0, 0, 0]
    for stop in bundle.result.stops:
        counts[stop.day_index] += 1
    return counts


def test_plan_long_drives_every_day_has_an_allocated_lunch_break():
    """Rule lunch: 45-minute legs never leave a day without a 60-minute lunch."""
    bundle = _plan(seconds=2700.0, count=12)
    assert [lb["allocated"] for lb in bundle.lunch_breaks] == [True, True, True]


def test_plan_long_drives_has_no_lunch_could_not_fit_notice():
    """Rule lunch: the solver reserves the slot, so no 'could not fit' notice appears."""
    bundle = _plan(seconds=2700.0, count=12)
    assert [n for n in bundle.result.notices if n.startswith("Lunch break could not fit")] == []


def test_plan_no_stop_overlaps_the_lunch_slot():
    """Rule lunch: no visit overlaps 12:00-13:00 on any day."""
    bundle = _plan(seconds=2700.0, count=12)
    overlapping = [
        s.place_id
        for s in bundle.result.stops
        if s.arrive_ts.time() < datetime(2000, 1, 1, 13, 0).time()
        and s.depart_ts.time() > datetime(2000, 1, 1, 12, 0).time()
    ]
    assert overlapping == []


def test_plan_identical_places_fill_earlier_days_first():
    """Rule planning.day_cost_step: equal places go to the earliest days first."""
    counts = _stops_by_day(_plan(seconds=600.0, count=6))
    assert counts == sorted(counts, reverse=True)


def test_plan_identical_places_day_one_is_not_empty():
    """Rule planning.day_cost_step: day 1 holds stops when places are identical."""
    counts = _stops_by_day(_plan(seconds=600.0, count=6))
    assert counts[0] > 0


def test_plan_lunch_breaks_second_call_returns_same_allocation():
    """Rule lunch: recomputing lunch from the plan is stable (nothing stale)."""
    bundle = _plan(seconds=2700.0, count=12)
    stops = [
        {
            "place_id": s.place_id,
            "day_index": s.day_index,
            "seq": s.seq,
            "arrive_ts": s.arrive_ts,
            "depart_ts": s.depart_ts,
        }
        for s in bundle.result.stops
    ]
    rules = load_time_rules()
    first, _ = _compute_lunch_breaks(bundle.request, stops, bundle.legs, rules)
    second, _ = _compute_lunch_breaks(bundle.request, stops, bundle.legs, rules)
    assert first == second


def test_candidate_drive_bound_reads_yaml_cap_in_seconds():
    """Rule planning.candidate_max_one_way_minutes: cap converts minutes to seconds."""
    rules = {"planning": {"candidate_max_one_way_minutes": 120}}
    request = PlanRequest(0.0, 0.0, START, END, max_daily_drive_seconds=8 * 3600)
    assert _candidate_drive_bound(request, rules) == 7200.0


def test_candidate_drive_bound_below_cap_uses_half_daily_drive():
    """Rule: a place further than half the daily drive can never return to base."""
    rules = {"planning": {"candidate_max_one_way_minutes": 120}}
    request = PlanRequest(0.0, 0.0, START, END, max_daily_drive_seconds=3600)
    assert _candidate_drive_bound(request, rules) == 1800.0


def test_candidate_drive_bound_without_yaml_block_uses_half_daily_drive():
    """Rule: with no planning block the bound is half the daily drive budget."""
    request = PlanRequest(0.0, 0.0, START, END, max_daily_drive_seconds=8 * 3600)
    assert _candidate_drive_bound(request, {}) == 14400.0


def test_candidate_drive_bound_cap_value_is_read_not_hardcoded():
    """Rule: changing the YAML cap changes the bound."""
    rules = {"planning": {"candidate_max_one_way_minutes": 30}}
    request = PlanRequest(0.0, 0.0, START, END, max_daily_drive_seconds=8 * 3600)
    assert _candidate_drive_bound(request, rules) == 1800.0


def test_day_cost_factor_day_zero_is_one():
    """Rule planning.day_cost_step: the first day costs exactly the base drive time."""
    assert _day_cost_factor(0.15, 0) == 1.0


def test_day_cost_factor_grows_by_step_each_day():
    """Rule planning.day_cost_step: day N costs 1 + step * N."""
    assert [_day_cost_factor(0.5, d) for d in range(3)] == [1.0, 1.5, 2.0]


def test_day_cost_factor_zero_step_is_flat():
    """Rule planning.day_cost_step: a zero step weights every day equally."""
    assert [_day_cost_factor(0.0, d) for d in range(3)] == [1.0, 1.0, 1.0]


def test_day_cost_factor_negative_step_is_ignored():
    """Rule: a negative step must never make later days cheaper."""
    assert _day_cost_factor(-0.4, 2) == 1.0


def test_yaml_day_cost_step_is_positive():
    """Rule planning.day_cost_step: the shipped YAML front-loads earlier days."""
    assert load_time_rules()["planning"]["day_cost_step"] > 0


class _LegMatrixRouting:
    """Base<->A and base<->B are 20 min; A<->B is 87 min (a drive that spans lunch)."""

    estimated = True

    async def matrix(self, points, avoid_polygons=None):
        n = len(points)
        grid = [[0.0] * n for _ in range(n)]
        for i in range(n):
            for j in range(n):
                if i == j:
                    continue
                grid[i][j] = 5220.0 if i != 0 and j != 0 else 1200.0
        return grid

    async def route(self, points, avoid_polygons=None):
        legs = []
        for first, second in zip(points, points[1:], strict=False):
            from_base = first == points[0] or second == points[0]
            line = LineString([(first[1], first[0]), (second[1], second[0])])
            legs.append(
                RouteLeg(
                    seconds=1200.0 if from_base else 5220.0,
                    meters=1000.0,
                    geometry=json.dumps(line.__geo_interface__),
                    estimated=True,
                )
            )
        return legs


def test_plan_drive_that_would_span_lunch_still_gets_a_lunch_break():
    """Rule lunch: A ends 12:00, an 87-minute drive follows; lunch must still fit."""
    factory = memory_factory()
    with factory() as session:
        for idx, hours in ((1, "11:00-12:00"), (2, "13:00-18:00")):
            place = _place(idx, 0.001 * idx)
            place.opening_hours = hours
            session.add(place)
        session.commit()
        request = PlanRequest(
            BASE[0], BASE[1], START, datetime(2026, 12, 20, 19, 0), pace="packed"
        )
        bundle = asyncio.run(
            create_plan_bundle(
                session, request, _LegMatrixRouting(), time_limit_seconds=2.0
            )
        )
    assert [s.place_id for s in bundle.result.stops] == [1, 2]
    assert [lb["allocated"] for lb in bundle.lunch_breaks] == [True]
