"""Spec-based branch coverage tests for app/planner/replanner.py."""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from shapely import STRtree
from shapely.geometry import LineString, shape

from app.events import RiskChanged
from app.models import Itinerary, ItineraryStop, Place
from app.planner.hours import load_time_rules
from app.planner.optimizer import NotIncluded, PlannedStop, SolveResult, _build_days
from app.planner.replanner import (
    Replanner,
    _finite_travel,
    _fits_daily_schedule,
    _legs_for_detection,
    _level3_shapes,
    _not_included_reason,
    _ReplanOutcome,
    leg_intersects_level3,
)
from app.providers.base import NoSafeRouteError
from app.risk.rules import load_rules
from app.risk.scoring import Hazard, format_reason
from tests.b_support import (
    FakeRoutingProvider,
    RecordingHub,
    add_places,
    insert_itinerary,
    make_place,
    memory_factory,
    polygon_around,
    request,
)

RULES = load_rules()
TIME_RULES = load_time_rules()


class _SequenceRouting:
    def __init__(self, responses):
        self.responses = list(responses)

    async def matrix(self, points, avoid_polygons=None):
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class _RaisingRouting:
    def __init__(self, exc):
        self.exc = exc
        self.calls = 0

    async def matrix(self, points, avoid_polygons=None):
        self.calls += 1
        raise self.exc


class _BundleRecorder:
    def __init__(self, exceptions=(), results=()):
        self.exceptions = list(exceptions)
        self.results = list(results)
        self.segments = []

    async def __call__(self, session, segment, *args, **kwargs):
        self.segments.append(segment)
        if self.exceptions:
            raise self.exceptions.pop(0)
        return SimpleNamespace(result=self.results.pop(0))


def _planner(sf, *, clock=None, hub=None, routing=None):
    return Replanner(
        sf,
        clock=clock or (lambda: datetime(2026, 12, 21, 8, 0)),
        hub=hub or RecordingHub(),
        routing=routing or FakeRoutingProvider(seconds=300.0),
        rules=RULES,
        debounce_seconds=30,
        min_interval_seconds=300,
        freeze_minutes=45,
        solver_time_limit_seconds=0.5,
    )


def _square():
    return shape(json.loads(polygon_around(30.32, 78.04, delta=0.01)))


def _matrix4(to_new=300.0, from_new=300.0, old_out=300.0, old_in=300.0):
    return [
        [0.0, old_out, to_new, 0.0],
        [old_out, 0.0, 300.0, old_in],
        [to_new, 300.0, 0.0, from_new],
        [0.0, old_in, from_new, 0.0],
    ]


def _matrix(size: int, seconds: float = 300.0):
    return [[0.0 if i == j else float(seconds) for j in range(size)] for i in range(size)]


def _hazard(level=3, **overrides):
    values = {
        "hazard": "landslide",
        "level": level,
        "source": "sim",
        "valid_from": datetime(2026, 12, 21, 8, 0),
        "valid_to": datetime(2026, 12, 21, 20, 0),
    }
    values.update(overrides)
    return Hazard(**values)


def test_level3_shapes_skips_invalid_geojson_and_keeps_valid_polygon():
    sf = memory_factory()
    with sf() as session:
        shapes = _level3_shapes(
            session,
            [_hazard(polygon="not-json"), _hazard(polygon=polygon_around(30.3, 78.0))],
        )

    assert len(shapes) == 1
    assert shapes[0].geom_type == "Polygon"


def test_legs_for_detection_falls_back_to_stop_leg_geometry_and_skips_missing():
    itinerary = SimpleNamespace(routing_metadata="")
    stops = [
        SimpleNamespace(
            place_id=1, day_index=0, leg_geometry=json.dumps(_square().__geo_interface__)
        ),
        SimpleNamespace(place_id=2, day_index=0, leg_geometry=None),
    ]

    legs = _legs_for_detection(itinerary, stops)

    assert len(legs) == 1
    assert legs[0]["day_index"] == 0
    assert legs[0]["from_place_id"] is None
    assert legs[0]["to_place_id"] == 1


def test_leg_intersects_level3_returns_false_without_shapes_or_tree():
    stops = [SimpleNamespace(place_id=1, day_index=0, depart_ts=datetime(2026, 12, 21, 10, 0))]

    assert not leg_intersects_level3(
        SimpleNamespace(routing_metadata="{}"), stops, [], None, datetime(2026, 12, 21, 9, 0)
    )
    assert not leg_intersects_level3(
        SimpleNamespace(routing_metadata="{}"),
        stops,
        [_square()],
        None,
        datetime(2026, 12, 21, 9, 0),
    )


def test_leg_intersects_level3_returns_false_when_no_remaining_stops():
    shape_obj = _square()
    itinerary = SimpleNamespace(
        routing_metadata=json.dumps(
            {
                "legs": [
                    {
                        "day_index": 0,
                        "to_place_id": 1,
                        "geometry": LineString([(78.0, 30.0), (78.1, 30.1)]).__geo_interface__,
                    }
                ]
            }
        )
    )
    stops = [
        SimpleNamespace(
            place_id=1,
            day_index=0,
            arrive_ts=datetime(2026, 12, 21, 10, 0),
            depart_ts=datetime(2026, 12, 21, 11, 0),
        )
    ]

    assert not leg_intersects_level3(
        itinerary, stops, [shape_obj], STRtree([shape_obj]), datetime(2026, 12, 21, 11, 0)
    )


def test_leg_intersects_level3_skips_irrelevant_invalid_and_completed_legs():
    shape_obj = _square()
    itinerary = SimpleNamespace(
        routing_metadata=json.dumps(
            {
                "legs": [
                    {"day_index": 0, "to_place_id": 2, "geometry": "bad"},
                    {"day_index": 0, "to_place_id": 1, "geometry": ""},
                    {"day_index": 0, "to_place_id": None, "geometry": "bad"},
                    {"day_index": 0, "to_place_id": None, "geometry": "bad-too"},
                ]
            }
        )
    )
    stops = [
        SimpleNamespace(
            place_id=1,
            day_index=0,
            arrive_ts=datetime(2026, 12, 21, 10, 0),
            depart_ts=datetime(2026, 12, 21, 11, 0),
        ),
        SimpleNamespace(
            place_id=2,
            day_index=0,
            arrive_ts=datetime(2026, 12, 21, 8, 0),
            depart_ts=datetime(2026, 12, 21, 8, 30),
        ),
    ]

    assert not leg_intersects_level3(
        itinerary, stops, [shape_obj], STRtree([shape_obj]), datetime(2026, 12, 21, 9, 0)
    )


def test_fits_daily_schedule_rejects_bad_clock_and_out_of_trip_times():
    req = request()
    assert not _fits_daily_schedule(
        datetime(2026, 12, 21, 10, 0),
        datetime(2026, 12, 21, 10, 30),
        request(daily_start="bad"),
        TIME_RULES,
    )
    assert not _fits_daily_schedule(
        datetime(2026, 12, 21, 8, 50),
        datetime(2026, 12, 21, 9, 20),
        req,
        TIME_RULES,
    )
    assert not _fits_daily_schedule(
        datetime(2026, 12, 21, 18, 50),
        datetime(2026, 12, 21, 19, 20),
        req,
        TIME_RULES,
    )


def test_fits_daily_schedule_enforces_daily_window_and_lunch():
    req = request(daily_start="10:00", daily_end="18:00")
    assert not _fits_daily_schedule(
        datetime(2026, 12, 21, 9, 30),
        datetime(2026, 12, 21, 10, 0),
        req,
        TIME_RULES,
    )
    assert not _fits_daily_schedule(
        datetime(2026, 12, 21, 17, 45),
        datetime(2026, 12, 21, 18, 15),
        req,
        TIME_RULES,
    )
    assert not _fits_daily_schedule(
        datetime(2026, 12, 21, 12, 30),
        datetime(2026, 12, 21, 13, 30),
        request(),
        TIME_RULES,
    )
    assert _fits_daily_schedule(
        datetime(2026, 12, 21, 10, 0),
        datetime(2026, 12, 21, 10, 30),
        req,
        TIME_RULES,
    )


def test_fits_daily_schedule_handles_disabled_lunch():
    rules = dict(TIME_RULES)
    rules["lunch"] = {"enabled": False}

    assert _fits_daily_schedule(
        datetime(2026, 12, 21, 12, 30),
        datetime(2026, 12, 21, 13, 30),
        request(),
        rules,
    )


def test_finite_travel_returns_none_for_unusable_matrix_cells_and_ceils_valid():
    assert _finite_travel(None, 0, 0) is None
    assert _finite_travel([[1]], 0, 5) is None
    assert _finite_travel([[True]], 0, 0) is None
    assert _finite_travel([["300"]], 0, 0) is None
    assert _finite_travel([[float("inf")]], 0, 0) is None
    assert _finite_travel([[1e8]], 0, 0) is None
    assert _finite_travel([[-1.0]], 0, 0) is None
    assert _finite_travel([[10.2]], 0, 0) == 11


def test_not_included_reason_ignores_low_level_hazards_and_reports_match():
    place = make_place(1, district_code="49", elevation_m=700.0)
    low = _hazard(level=1, district_code="49")
    inactive = _hazard(
        level=3,
        district_code="49",
        valid_from=datetime(2026, 12, 21, 11, 0),
        valid_to=datetime(2026, 12, 21, 12, 0),
    )
    assert _not_included_reason(place, datetime(2026, 12, 21, 9, 0), [low], RULES) == (
        "no safe plan: blocked or infeasible at planned time"
    )
    assert _not_included_reason(
        place, datetime(2026, 12, 21, 9, 0), [inactive], RULES
    ) == format_reason(inactive)


def test_not_included_reason_skips_gate_and_coverage_mismatch():
    low = make_place(1, district_code="49", elevation_m=100.0)
    place = make_place(2, district_code="49", elevation_m=700.0)
    gated = _hazard(
        level=3,
        source="forecast",
        district_code="49",
        valid_from=datetime(2026, 12, 21, 8, 0),
    )
    elsewhere = _hazard(level=3, district_code="98")

    assert (
        _not_included_reason(low, datetime(2026, 12, 21, 9, 0), [gated], RULES)
        == "no safe plan: blocked or infeasible at planned time"
    )
    assert (
        _not_included_reason(place, datetime(2026, 12, 21, 9, 0), [elsewhere], RULES)
        == "no safe plan: blocked or infeasible at planned time"
    )


def test_replanner_default_dependencies_and_timezone_clock(monkeypatch):
    sf = memory_factory()
    routing = FakeRoutingProvider()
    monkeypatch.setattr("app.db.get_session_factory", lambda: sf)
    monkeypatch.setattr("app.planner.replanner.build_routing_provider", lambda: routing)
    monkeypatch.setattr("app.planner.replanner.load_rules", lambda: RULES)
    planner = Replanner(
        clock=lambda: datetime(2026, 12, 21, 8, 0, tzinfo=datetime.now().astimezone().tzinfo)
    )

    assert planner.session_factory is sf
    assert planner.routing is routing
    assert planner.rules is RULES
    assert planner._now() == datetime(2026, 12, 21, 8, 0)


def test_day_stops_safe_rejects_overlap_missing_place_unsafe_and_zero_length():
    planner = _planner(memory_factory())
    req = request()
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    first = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    overlap = PlannedStop(
        1, 0, 1, datetime(2026, 12, 21, 9, 30), datetime(2026, 12, 21, 10, 0), "open"
    )
    zero = PlannedStop(
        1, 0, 1, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 0), "open"
    )
    missing = PlannedStop(
        9, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    unsafe_place = make_place(2, opening_hours="12:00-14:00", visit_minutes=30)
    unsafe = PlannedStop(
        2, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )

    assert not planner._day_stops_safe(
        [first, overlap], req, {1: place}, set(), [], {1: 1800}, TIME_RULES
    )
    assert not planner._day_stops_safe([missing], req, {}, set(), [], {}, TIME_RULES)
    assert not planner._day_stops_safe([unsafe], req, {2: unsafe_place}, set(), [], {}, TIME_RULES)
    assert not planner._day_stops_safe(
        [first, zero], req, {1: place}, set(), [], {1: 1800}, TIME_RULES
    )
    assert planner._day_stops_safe([first], req, {1: place}, set(), [], {}, TIME_RULES)
    assert planner._day_stops_safe([unsafe], req, {2: unsafe_place}, {2}, [], {}, TIME_RULES)


def test_existing_day_valid_rejects_missing_place_bad_travel_and_drive_limit():
    sf = memory_factory()
    planner = _planner(sf)
    req = request()
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    stop = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    matrix = _matrix(2)
    start = datetime(2026, 12, 21, 9, 0)
    end = datetime(2026, 12, 21, 19, 0)

    assert not planner._existing_day_valid(
        [stop], matrix, start, end, req, {}, set(), [], {}, TIME_RULES
    )
    assert not planner._existing_day_valid(
        [stop],
        [[0.0, float("inf")], [0.0, 0.0]],
        start,
        end,
        req,
        {1: place},
        set(),
        [],
        {},
        TIME_RULES,
    )
    assert not planner._existing_day_valid(
        [stop],
        matrix,
        start,
        end,
        request(max_daily_drive_seconds=100),
        {1: place},
        set(),
        [],
        {},
        TIME_RULES,
    )


def test_existing_day_valid_rejects_timing_safety_and_return_failures():
    sf = memory_factory()
    planner = _planner(sf)
    req = request()
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    early_place = make_place(2, opening_hours="12:00-14:00", visit_minutes=30)
    stop = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    too_early = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 2), datetime(2026, 12, 21, 9, 32), "open"
    )
    zero = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 10), "open"
    )
    unsafe = PlannedStop(
        2, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    start = datetime(2026, 12, 21, 9, 0)
    end = datetime(2026, 12, 21, 19, 0)

    assert not planner._existing_day_valid(
        [too_early], _matrix(2), start, end, req, {1: place}, set(), [], {}, TIME_RULES
    )
    assert not planner._existing_day_valid(
        [zero], _matrix(2), start, end, req, {1: place}, set(), [], {}, TIME_RULES
    )
    assert not planner._existing_day_valid(
        [unsafe], _matrix(2), start, end, req, {2: early_place}, set(), [], {}, TIME_RULES
    )
    assert not planner._existing_day_valid(
        [stop],
        [[0.0, 300.0], [float("inf"), 0.0]],
        start,
        end,
        req,
        {1: place},
        set(),
        [],
        {},
        TIME_RULES,
    )
    assert not planner._existing_day_valid(
        [stop],
        _matrix(2),
        start,
        end,
        request(max_daily_drive_seconds=500),
        {1: place},
        set(),
        [],
        {},
        TIME_RULES,
    )
    assert not planner._existing_day_valid(
        [stop],
        _matrix(2),
        start,
        datetime(2026, 12, 21, 9, 50),
        req,
        {1: place},
        set(),
        [],
        {},
        TIME_RULES,
    )
    assert planner._existing_day_valid(
        [stop], _matrix(2), start, end, req, {1: place}, set(), [], {}, TIME_RULES
    )


def test_evaluate_resequence_order_returns_none_on_missing_data_and_limits():
    req = request()
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    day = _build_days(req, TIME_RULES)[0]
    start = datetime(2026, 12, 21, 9, 0)
    end = datetime(2026, 12, 21, 19, 0)
    stop = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    other = PlannedStop(
        2, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    original = {1: stop}
    planner = _planner(memory_factory())

    assert (
        planner._evaluate_resequence_order(
            [stop], _matrix(2), day, start, end, req, {}, set(), [], {}, TIME_RULES, original
        )
        is None
    )
    assert (
        planner._evaluate_resequence_order(
            [stop],
            _matrix(2),
            day,
            start,
            end,
            req,
            {1: place},
            set(),
            [],
            {},
            TIME_RULES,
            {2: other},
        )
        is None
    )
    assert (
        planner._evaluate_resequence_order(
            [stop],
            [[0.0, float("inf")], [0.0, 0.0]],
            day,
            start,
            end,
            req,
            {1: place},
            set(),
            [],
            {},
            TIME_RULES,
            original,
        )
        is None
    )
    assert (
        planner._evaluate_resequence_order(
            [stop],
            _matrix(2),
            day,
            start,
            end,
            request(max_daily_drive_seconds=100),
            {1: place},
            set(),
            [],
            {},
            TIME_RULES,
            original,
        )
        is None
    )


def test_evaluate_resequence_order_frozen_branches():
    req = request()
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    day = _build_days(req, TIME_RULES)[0]
    start = datetime(2026, 12, 21, 9, 0)
    end = datetime(2026, 12, 21, 19, 0)
    early = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 2), datetime(2026, 12, 21, 9, 32), "open"
    )
    zero = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 10), "open"
    )
    outside = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 5), datetime(2026, 12, 21, 9, 35), "open"
    )
    okay = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    planner = _planner(memory_factory())

    assert (
        planner._evaluate_resequence_order(
            [early],
            _matrix(2),
            day,
            start,
            end,
            req,
            {1: place},
            {1},
            [],
            {},
            TIME_RULES,
            {1: early},
        )
        is None
    )
    assert (
        planner._evaluate_resequence_order(
            [zero], _matrix(2), day, start, end, req, {1: place}, {1}, [], {}, TIME_RULES, {1: zero}
        )
        is None
    )
    assert (
        planner._evaluate_resequence_order(
            [outside],
            _matrix(2),
            day,
            start,
            datetime(2026, 12, 21, 9, 10),
            req,
            {1: place},
            {1},
            [],
            {},
            TIME_RULES,
            {1: outside},
        )
        is None
    )
    result = planner._evaluate_resequence_order(
        [okay], _matrix(2), day, start, end, req, {1: place}, {1}, [], {}, TIME_RULES, {1: okay}
    )
    assert result is not None
    assert result[0][0].arrive_ts == datetime(2026, 12, 21, 9, 10)


def test_evaluate_resequence_order_nonfrozen_failure_branches(monkeypatch):
    req = request()
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    closed = make_place(2, opening_hours="20:00-22:00", visit_minutes=30)
    day = _build_days(req, TIME_RULES)[0]
    start = datetime(2026, 12, 21, 9, 0)
    end = datetime(2026, 12, 21, 19, 0)
    stop = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    closed_stop = PlannedStop(
        2, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    planner = _planner(memory_factory())

    assert (
        planner._evaluate_resequence_order(
            [closed_stop],
            _matrix(2),
            day,
            start,
            end,
            req,
            {2: closed},
            set(),
            [],
            {},
            TIME_RULES,
            {2: closed_stop},
        )
        is None
    )
    assert (
        planner._evaluate_resequence_order(
            [stop],
            _matrix(2),
            day,
            start,
            datetime(2026, 12, 21, 9, 20),
            req,
            {1: place},
            set(),
            [],
            {},
            TIME_RULES,
            {1: stop},
        )
        is None
    )
    assert (
        planner._evaluate_resequence_order(
            [stop],
            [[0.0, 300.0], [float("inf"), 0.0]],
            day,
            start,
            end,
            req,
            {1: place},
            set(),
            [],
            {},
            TIME_RULES,
            {1: stop},
        )
        is None
    )
    assert (
        planner._evaluate_resequence_order(
            [stop],
            _matrix(2),
            day,
            start,
            end,
            request(max_daily_drive_seconds=500),
            {1: place},
            set(),
            [],
            {},
            TIME_RULES,
            {1: stop},
        )
        is None
    )
    assert (
        planner._evaluate_resequence_order(
            [stop],
            _matrix(2),
            day,
            start,
            datetime(2026, 12, 21, 9, 44),
            req,
            {1: place},
            set(),
            [],
            {},
            TIME_RULES,
            {1: stop},
        )
        is None
    )
    monkeypatch.setattr("app.planner.replanner.stop_is_safe", lambda *args, **kwargs: False)
    assert (
        planner._evaluate_resequence_order(
            [stop],
            _matrix(2),
            day,
            start,
            end,
            req,
            {1: place},
            set(),
            [],
            {},
            TIME_RULES,
            {1: stop},
        )
        is None
    )


def test_evaluate_resequence_order_success_recomputes_times():
    req = request()
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    day = _build_days(req, TIME_RULES)[0]
    start = datetime(2026, 12, 21, 9, 0)
    end = datetime(2026, 12, 21, 19, 0)
    stop = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30), "open"
    )
    planner = _planner(memory_factory())

    result = planner._evaluate_resequence_order(
        [stop], _matrix(2), day, start, end, req, {1: place}, set(), [], {}, TIME_RULES, {1: stop}
    )

    assert result is not None
    scheduled, key = result
    assert scheduled[0].arrive_ts == datetime(2026, 12, 21, 9, 5)
    assert scheduled[0].depart_ts == datetime(2026, 12, 21, 9, 35)
    assert key == (600, 3000, (1,))


def test_newly_blocked_false_without_changed_places_or_relevant_hazards():
    sf = memory_factory()
    place = make_place(1, district_code="49", elevation_m=700.0)
    hazard = _hazard(level=2, district_code="49")
    with sf() as session:
        add_places(session, [place])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[(1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40))],
        )
        planner = _planner(sf)
        now = datetime(2026, 12, 21, 8, 0)
        empty = planner._newly_blocked(session, itinerary, RiskChanged([], {}), [hazard], now)
        completed = planner._newly_blocked(
            session, itinerary, RiskChanged([1], {}), [hazard], datetime(2026, 12, 21, 10, 0)
        )
        low = planner._newly_blocked(session, itinerary, RiskChanged([1], {}), [hazard], now)
        session.query(Place).delete()
        session.commit()
        missing = planner._newly_blocked(session, itinerary, RiskChanged([1], {}), [hazard], now)
        other = planner._newly_blocked(
            session, itinerary, RiskChanged([1], {}), [_hazard(level=3, district_code="98")], now
        )

    assert empty is False
    assert completed is False
    assert low is False
    assert missing is False
    assert other is False


def test_newly_blocked_true_for_blocking_risk_and_full_visit_hazard():
    sf = memory_factory()
    place = make_place(1, district_code="49", elevation_m=100.0)
    with sf() as session:
        add_places(session, [place])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[(1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 10, 10))],
        )
        planner = _planner(sf)
        now = datetime(2026, 12, 21, 8, 0)
        blocked = planner._newly_blocked(
            session, itinerary, RiskChanged([1], {}), [_hazard(level=3, district_code="49")], now
        )
        during = planner._newly_blocked(
            session,
            itinerary,
            RiskChanged([1], {}),
            [
                _hazard(
                    level=3,
                    district_code="49",
                    valid_from=datetime(2026, 12, 21, 9, 30),
                    valid_to=datetime(2026, 12, 21, 9, 45),
                )
            ],
            now,
        )
        gated = planner._newly_blocked(
            session,
            itinerary,
            RiskChanged([1], {}),
            [
                _hazard(
                    level=3,
                    source="forecast",
                    district_code="49",
                    valid_from=datetime(2026, 12, 21, 9, 30),
                    valid_to=datetime(2026, 12, 21, 9, 45),
                )
            ],
            now,
        )

    assert blocked is True
    assert during is True
    assert gated is False


def test_persist_frozen_marks_rows_only_when_needed():
    sf = memory_factory()
    place = make_place(1)
    with sf() as session:
        add_places(session, [place])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[(1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40))],
        )
        planner = _planner(sf)
        planner._persist_frozen(session, itinerary.id, {99})
        unchanged = session.query(ItineraryStop).first().frozen
        planner._persist_frozen(session, itinerary.id, {1})
        frozen = session.query(ItineraryStop).first().frozen

    assert unchanged is False
    assert frozen is True


@pytest.mark.asyncio
async def test_handle_event_reports_replan_exception_and_keeps_risk_changed():
    sf = memory_factory()
    place = make_place(1)
    with sf() as session:
        add_places(session, [place])
        insert_itinerary(
            session,
            [place],
            stop_specs=[(1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40))],
        )
    hub = RecordingHub()
    planner = _planner(sf, hub=hub)

    async def boom(*args, **kwargs):
        raise RuntimeError("replan exploded")

    planner._replan = boom
    result = await planner.handle_event(RiskChanged([1], {}))

    assert result == []
    assert [name for _, name, _ in hub.events] == ["risk_changed"]
    assert planner._state[1]["last_event"] == datetime(2026, 12, 21, 8, 0)


@pytest.mark.asyncio
async def test_replan_returns_false_for_missing_itinerary_and_empty_stops_outcome():
    sf = memory_factory()
    planner = _planner(sf)
    with sf() as session:
        missing = await planner._replan(
            session,
            999,
            RiskChanged([], {}),
            [],
            datetime(2026, 12, 21, 8, 0),
            False,
        )
    assert missing is False

    place = make_place(1)
    with sf() as session:
        add_places(session, [place])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[(1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40))],
        )
        planner._replan = Replanner._replan.__get__(planner)

        async def none_swap(*args, **kwargs):
            return _ReplanOutcome(None, [], "swap", "nothing")

        planner._rung_swap = none_swap
        result = await planner._replan(
            session,
            itinerary.id,
            RiskChanged([1], {}),
            [],
            datetime(2026, 12, 21, 8, 0),
            False,
        )
    assert result is False


@pytest.mark.asyncio
async def test_replan_rejects_missing_frozen_stop_and_unknown_or_unsafe_stop(monkeypatch):
    sf = memory_factory()
    place1 = make_place(1)
    place2 = make_place(2)
    unsafe_place = make_place(3, opening_hours="20:00-22:00")
    with sf() as session:
        add_places(session, [place1, place2, unsafe_place])
        itinerary = insert_itinerary(
            session,
            [place1],
            stop_specs=[(1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40))],
        )
        row = session.query(ItineraryStop).first()
        row.frozen = True
        itinerary.routing_metadata = json.dumps({"request": {}})
        session.commit()
        planner = _planner(sf)
        now = datetime(2026, 12, 21, 8, 0)

        async def outcome_swap(*args, **kwargs):
            return _ReplanOutcome(
                [
                    PlannedStop(
                        2,
                        0,
                        0,
                        datetime(2026, 12, 21, 9, 10),
                        datetime(2026, 12, 21, 9, 40),
                        "open",
                    )
                ],
                [],
                "swap",
                "changed",
            )

        planner._rung_swap = outcome_swap
        missing_frozen = await planner._replan(
            session, itinerary.id, RiskChanged([1], {}), [], now, False
        )

        row.frozen = False
        session.commit()

        async def outcome_unknown(*args, **kwargs):
            return _ReplanOutcome(
                [
                    PlannedStop(
                        99,
                        0,
                        0,
                        datetime(2026, 12, 21, 9, 10),
                        datetime(2026, 12, 21, 9, 40),
                        "open",
                    )
                ],
                [],
                "swap",
                "unknown",
            )

        planner._rung_swap = outcome_unknown
        unknown = await planner._replan(session, itinerary.id, RiskChanged([1], {}), [], now, False)

        async def outcome_unsafe(*args, **kwargs):
            return _ReplanOutcome(
                [
                    PlannedStop(
                        3,
                        0,
                        0,
                        datetime(2026, 12, 21, 9, 10),
                        datetime(2026, 12, 21, 9, 40),
                        "open",
                    )
                ],
                [],
                "swap",
                "unsafe",
            )

        planner._rung_swap = outcome_unsafe
        unsafe = await planner._replan(session, itinerary.id, RiskChanged([1], {}), [], now, False)

        async def outcome_bad_day(*args, **kwargs):
            return _ReplanOutcome(
                [
                    PlannedStop(
                        2,
                        -1,
                        0,
                        datetime(2026, 12, 21, 9, 10),
                        datetime(2026, 12, 21, 9, 40),
                        "open",
                    )
                ],
                [],
                "swap",
                "bad day",
            )

        planner._rung_swap = outcome_bad_day
        bad_day = await planner._replan(session, itinerary.id, RiskChanged([1], {}), [], now, False)

        async def outcome_overlap(*args, **kwargs):
            return _ReplanOutcome(
                [
                    PlannedStop(
                        1,
                        0,
                        0,
                        datetime(2026, 12, 21, 9, 10),
                        datetime(2026, 12, 21, 9, 50),
                        "open",
                    ),
                    PlannedStop(
                        2,
                        0,
                        1,
                        datetime(2026, 12, 21, 9, 30),
                        datetime(2026, 12, 21, 10, 0),
                        "open",
                    ),
                ],
                [],
                "swap",
                "overlap",
            )

        planner._rung_swap = outcome_overlap
        overlap = await planner._replan(session, itinerary.id, RiskChanged([1], {}), [], now, False)

    assert missing_frozen is False
    assert unknown is False
    assert unsafe is False
    assert bad_day is False
    assert overlap is False


@pytest.mark.asyncio
async def test_replan_persists_new_frozen_marker_without_material_event():
    sf = memory_factory()
    place = make_place(1)
    with sf() as session:
        add_places(session, [place])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[(1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40))],
        )
        itinerary_id = itinerary.id
    hub = RecordingHub()
    planner = _planner(sf, hub=hub, clock=lambda: datetime(2026, 12, 21, 8, 50))
    affected = await planner.handle_event(RiskChanged([1], {}))

    with sf() as session:
        itinerary = session.get(Itinerary, itinerary_id)
        stops = session.query(ItineraryStop).all()
    assert affected == []
    assert [row.frozen for row in stops] == [True]
    assert itinerary.version == 1
    assert [name for _, name, _ in hub.events] == ["risk_changed"]


@pytest.mark.asyncio
async def test_replan_handles_no_safe_route_and_invalid_route_input(monkeypatch):
    sf = memory_factory()
    place = make_place(1)
    with sf() as session:
        add_places(session, [place])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[(1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40))],
        )
        planner = _planner(sf)

        async def swap_outcome(*args, **kwargs):
            return _ReplanOutcome(
                [
                    PlannedStop(
                        1,
                        0,
                        0,
                        datetime(2026, 12, 21, 9, 10),
                        datetime(2026, 12, 21, 9, 40),
                        "open",
                    ),
                    PlannedStop(
                        2,
                        0,
                        1,
                        datetime(2026, 12, 21, 10, 0),
                        datetime(2026, 12, 21, 10, 30),
                        "open",
                    ),
                ],
                [],
                "swap",
                "swap changed",
            )

        place2 = make_place(2)
        add_places(session, [place2])
        planner._rung_swap = swap_outcome

        async def no_route(*args, **kwargs):
            raise NoSafeRouteError("blocked")

        monkeypatch.setattr(planner, "_refresh_legs", no_route)
        no_safe = await planner._replan(
            session,
            itinerary.id,
            RiskChanged([1], {}),
            [],
            datetime(2026, 12, 21, 8, 0),
            False,
        )

        async def bad_input(*args, **kwargs):
            raise ValueError("bad route input")

        monkeypatch.setattr(planner, "_refresh_legs", bad_input)
        invalid = await planner._replan(
            session,
            itinerary.id,
            RiskChanged([1], {}),
            [],
            datetime(2026, 12, 21, 8, 0),
            False,
        )

    assert no_safe is False
    assert invalid is False


@pytest.mark.asyncio
async def test_replan_no_safe_plan_rung_retries_without_avoid_polygons_and_skips_null_drop():
    sf = memory_factory()
    place = make_place(1)
    place2 = make_place(2)
    with sf() as session:
        add_places(session, [place, place2])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[(1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40))],
        )
        itinerary_id = itinerary.id
        planner = _planner(sf)

        async def partial_outcome(*args, **kwargs):
            return _ReplanOutcome(
                [
                    PlannedStop(
                        1,
                        0,
                        0,
                        datetime(2026, 12, 21, 9, 10),
                        datetime(2026, 12, 21, 9, 40),
                        "open",
                    ),
                    PlannedStop(
                        2,
                        0,
                        1,
                        datetime(2026, 12, 21, 10, 0),
                        datetime(2026, 12, 21, 10, 30),
                        "open",
                    ),
                ],
                [NotIncluded(None, "No id", "dropped"), NotIncluded(2, "Place 2", "dropped too")],
                "no_safe_plan",
                "hold position",
            )

        async def partial(*args, **kwargs):
            return await partial_outcome()

        planner._rung_swap = partial
        calls = []

        async def refresh(*args, **kwargs):
            calls.append(kwargs.get("avoid_polygons", "sentinel"))
            if len(calls) == 1:
                raise NoSafeRouteError("level 3")
            return []

        planner._refresh_legs = refresh
        changed = await planner._replan(
            session,
            itinerary_id,
            RiskChanged([1], {}),
            [],
            datetime(2026, 12, 21, 8, 0),
            False,
        )
        itinerary_after = session.get(Itinerary, itinerary_id)
        saved = json.loads(itinerary_after.not_included)

    assert changed is True
    assert len(calls) == 2
    assert calls[1] == []
    assert saved == [{"place_id": 2, "name": "Place 2", "reason": "dropped too"}]


@pytest.mark.asyncio
async def test_replan_removed_place_missing_from_places_is_skipped(monkeypatch):
    sf = memory_factory()
    place1 = make_place(1)
    place2 = make_place(2)
    with sf() as session:
        add_places(session, [place1, place2])
        itinerary = insert_itinerary(
            session,
            [place1],
            stop_specs=[(1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40))],
        )
        planner = _planner(sf)
        monkeypatch.setattr("app.planner.replanner.load_places", lambda _session: [place2])

        async def swap_outcome(*args, **kwargs):
            return _ReplanOutcome(
                [
                    PlannedStop(
                        2,
                        0,
                        0,
                        datetime(2026, 12, 21, 9, 10),
                        datetime(2026, 12, 21, 9, 40),
                        "open",
                    )
                ],
                [NotIncluded(None, "No id", "null id")],
                "swap",
                "swapped",
            )

        planner._rung_swap = swap_outcome
        changed = await planner._replan(
            session,
            itinerary.id,
            RiskChanged([1], {}),
            [],
            datetime(2026, 12, 21, 8, 0),
            False,
        )
        stops = session.query(ItineraryStop).all()
        saved = json.loads(session.get(Itinerary, itinerary.id).not_included)

    assert changed is True
    assert [row.place_id for row in stops] == [2]
    assert saved == []


@pytest.mark.asyncio
async def test_refresh_legs_with_no_stops_returns_empty_list():
    sf = memory_factory()
    planner = _planner(sf)
    with sf() as session:
        legs = await planner._refresh_legs(request(), [], {}, session, [], [])
    assert legs == []


@pytest.mark.asyncio
async def test_rung_swap_returns_none_without_target_or_old_place():
    sf = memory_factory()
    planner = _planner(sf)
    stop = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    with sf() as session:
        no_target = await planner._rung_swap(session, request(), [stop], set(), set(), {}, [], {})
        missing_old = await planner._rung_swap(session, request(), [stop], set(), {1}, {}, [], {})
    assert no_target is None
    assert missing_old is None


@pytest.mark.asyncio
async def test_rung_swap_skips_bad_candidate_routes_and_matrices():
    sf = memory_factory()
    old = make_place(1, name="Old", category="museum", score=5.0)
    cand2 = make_place(2, name="Raise", category="museum", score=10.0)
    cand3 = make_place(3, name="Short", category="museum", score=10.0)
    cand4 = make_place(4, name="Inf", category="museum", score=10.0)
    cand5 = make_place(5, name="Closed", category="museum", score=10.0, opening_hours="10:00-10:05")
    cand6 = make_place(6, name="DayRaise", category="museum", score=10.0)
    cand7 = make_place(7, name="DayLen", category="museum", score=10.0)
    cand8 = make_place(8, name="DayEdge", category="museum", score=10.0)
    cand9 = make_place(9, name="DayDrive", category="museum", score=10.0)
    bad_old = _matrix4()
    bad_old[0][2] = float("inf")
    bad_day = _matrix(3)
    bad_day[1][2] = float("inf")
    routing = _SequenceRouting(
        [
            RuntimeError("matrix failed"),
            [[0.0]],
            bad_old,
            _matrix4(),
            _matrix4(),
            [[0.0]],
            _matrix4(),
            _matrix(3),
            _matrix4(),
            bad_day,
            _matrix4(),
            _matrix(3),
        ]
    )
    places = {
        1: old,
        2: cand2,
        3: cand3,
        4: cand4,
        5: cand5,
        6: cand6,
        7: cand7,
        8: cand8,
        9: cand9,
    }
    stop = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    planner = _planner(sf, routing=routing)
    with sf() as session:
        outcome = await planner._rung_swap(
            session,
            request(max_daily_drive_seconds=400),
            [stop],
            set(),
            {1},
            places,
            [],
            {1: 1800},
        )

    assert outcome is None


@pytest.mark.asyncio
async def test_rung_swap_success_handles_infinite_old_path_and_reason():
    sf = memory_factory()
    old = make_place(1, name="Old Museum", category="museum", score=5.0)
    new = make_place(2, name="New Museum", category="museum", score=9.0)
    matrix = _matrix4()
    matrix[0][1] = float("inf")
    routing = _SequenceRouting([matrix, _matrix(3)])
    stop = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    planner = _planner(sf, routing=routing)
    with sf() as session:
        outcome = await planner._rung_swap(
            session,
            request(),
            [stop],
            set(),
            {1},
            {1: old, 2: new},
            [],
            {1: 1800},
        )

    assert outcome is not None
    assert outcome.rung == "swap"
    assert [stop.place_id for stop in outcome.stops] == [2]
    assert outcome.reason.startswith("Swapped Old Museum for New Museum: ")
    assert outcome.reason.endswith(" (risk changed)")


@pytest.mark.asyncio
async def test_rung_swap_skips_when_day_rows_contain_unknown_place():
    sf = memory_factory()
    old = make_place(1, name="Old", category="museum")
    new = make_place(2, name="New", category="museum")
    stop1 = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    stop9 = PlannedStop(
        9, 0, 1, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30), "open"
    )
    routing = _SequenceRouting([_matrix4()])
    planner = _planner(sf, routing=routing)
    with sf() as session:
        outcome = await planner._rung_swap(
            session,
            request(),
            [stop1, stop9],
            set(),
            {1},
            {1: old, 2: new},
            [],
            {1: 1800},
        )

    assert outcome is None


@pytest.mark.asyncio
async def test_rung_resequence_returns_none_when_day_outside_trip_or_unknown_place():
    sf = memory_factory()
    planner = _planner(sf)
    place = make_place(1)
    outside = PlannedStop(
        1, 1, 0, datetime(2026, 12, 22, 10, 0), datetime(2026, 12, 22, 10, 30), "open"
    )
    inside = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    with sf() as session:
        outside_movable = await planner._rung_resequence(
            session, request(), [outside], set(), {1: place}, [], {1: 1800}
        )
        outside_frozen = await planner._rung_resequence(
            session, request(), [outside], {1}, {1: place}, [], {1: 1800}
        )
        missing_movable = await planner._rung_resequence(
            session, request(), [inside], set(), {}, [], {1: 1800}
        )
        missing_frozen = await planner._rung_resequence(
            session, request(), [inside], {1}, {}, [], {1: 1800}
        )

    assert outside_movable is None
    assert outside_frozen is None
    assert missing_movable is None
    assert missing_frozen is None


@pytest.mark.asyncio
async def test_rung_resequence_handles_matrix_exception_and_unchanged_day():
    sf = memory_factory()
    place = make_place(1)
    stop = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    planner_raise = _planner(sf, routing=_RaisingRouting(NoSafeRouteError("blocked")))
    planner_ok = _planner(sf, routing=FakeRoutingProvider(seconds=300.0))
    with sf() as session:
        movable = await planner_raise._rung_resequence(
            session, request(), [stop], set(), {1: place}, [], {1: 1800}
        )
        frozen = await planner_raise._rung_resequence(
            session, request(), [stop], {1}, {1: place}, [], {1: 1800}
        )
        valid = await planner_ok._rung_resequence(
            session, request(), [stop], set(), {1: place}, [], {1: 1800}
        )

    assert movable is None
    assert frozen is None
    assert valid is None


@pytest.mark.asyncio
async def test_rung_resequence_rejects_all_frozen_invalid_day():
    sf = memory_factory()
    place = make_place(1)
    stop = PlannedStop(1, 0, 0, datetime(2026, 12, 21, 9, 0), datetime(2026, 12, 21, 9, 30), "open")
    planner = _planner(sf)
    with sf() as session:
        outcome = await planner._rung_resequence(
            session, request(), [stop], {1}, {1: place}, [], {1: 1800}
        )

    assert outcome is None


@pytest.mark.asyncio
async def test_rung_resequence_skips_unchanged_best_and_handles_large_day():
    sf = memory_factory()
    place = make_place(1)
    stop = PlannedStop(1, 0, 0, datetime(2026, 12, 21, 9, 0), datetime(2026, 12, 21, 9, 30), "open")
    planner = _planner(sf)
    planner._evaluate_resequence_order = lambda *args, **kwargs: (
        [stop],
        (600, 1800, (1,)),
    )
    with sf() as session:
        unchanged = await planner._rung_resequence(
            session, request(), [stop], set(), {1: place}, [], {1: 1800}
        )

    assert unchanged is None

    places = {
        i: make_place(i, name=f"Place {i}", lat=30.32 + i * 0.001, lon=78.04 + i * 0.001)
        for i in range(1, 9)
    }
    stops = [
        PlannedStop(
            i, 0, i - 1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
        )
        for i in range(1, 9)
    ]
    planner_large = _planner(sf)
    with sf() as session:
        large = await planner_large._rung_resequence(
            session, request(), stops, set(), places, [], {i: 1800 for i in range(1, 9)}
        )

    assert large is not None
    assert large.rung == "resequence"
    assert len(large.stops) == 8


@pytest.mark.asyncio
async def test_rung_resequence_preserves_frozen_stop_identity_and_recomputes_next():
    sf = memory_factory()
    place1 = make_place(1)
    place2 = make_place(2)
    frozen = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    movable = PlannedStop(
        2, 0, 1, datetime(2026, 12, 21, 9, 30), datetime(2026, 12, 21, 10, 0), "open"
    )
    planner = _planner(sf)
    with sf() as session:
        outcome = await planner._rung_resequence(
            session,
            request(),
            [frozen, movable],
            {1},
            {1: place1, 2: place2},
            [],
            {1: 1800, 2: 1800},
        )

    assert outcome is not None
    assert outcome.stops[0] == frozen
    assert outcome.stops[1].arrive_ts == datetime(2026, 12, 21, 9, 55)


@pytest.mark.asyncio
async def test_rung_resolve_returns_none_when_no_segments_remain():
    sf = memory_factory()
    place = make_place(1)
    stop = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 18, 50), datetime(2026, 12, 21, 19, 0), "open"
    )
    planner = _planner(sf)
    with sf() as session:
        outcome = await planner._rung_resolve(
            session, request(), [stop], {1}, set(), {1: place}, [], []
        )

    assert outcome is None


@pytest.mark.asyncio
async def test_rung_resolve_continues_on_segment_errors(monkeypatch):
    sf = memory_factory()
    place = make_place(1)
    stop = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30), "open"
    )
    req = request(start=datetime(2026, 12, 21, 9, 0), end=datetime(2026, 12, 22, 19, 0))
    recorder = _BundleRecorder(exceptions=[NoSafeRouteError("x"), ValueError("y")])
    monkeypatch.setattr("app.planner.replanner.create_plan_bundle", recorder)
    planner = _planner(sf)
    with sf() as session:
        outcome = await planner._rung_resolve(session, req, [stop], {1}, set(), {1: place}, [], [])

    assert outcome is None
    assert len(recorder.segments) == 2


@pytest.mark.asyncio
async def test_rung_resolve_returns_none_for_unmapped_day_and_uses_base_for_missing_frozen(
    monkeypatch,
):
    sf = memory_factory()
    place = make_place(1)
    stop = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30), "open"
    )
    req = request()
    recorder = _BundleRecorder(
        results=[
            SolveResult(
                stops=(
                    PlannedStop(
                        1,
                        0,
                        0,
                        datetime(2027, 1, 1, 10, 0),
                        datetime(2027, 1, 1, 10, 30),
                        "open",
                    ),
                )
            )
        ]
    )
    monkeypatch.setattr("app.planner.replanner.create_plan_bundle", recorder)
    planner = _planner(sf)
    with sf() as session:
        unmapped = await planner._rung_resolve(session, req, [stop], {1}, set(), {1: place}, [], [])

    assert unmapped is None

    frozen = PlannedStop(
        99, 0, 0, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30), "open"
    )
    recorder2 = _BundleRecorder(results=[SolveResult()])
    monkeypatch.setattr("app.planner.replanner.create_plan_bundle", recorder2)
    with sf() as session:
        missing_place = await planner._rung_resolve(session, req, [frozen], {99}, set(), {}, [], [])

    assert missing_place is None
    assert recorder2.segments[0].base_lat == req.base_lat
    assert recorder2.segments[0].base_lon == req.base_lon


@pytest.mark.asyncio
async def test_rung_resolve_filters_duplicate_stops_and_dropped_items(monkeypatch):
    sf = memory_factory()
    req = request()
    stop1 = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 5), datetime(2026, 12, 21, 9, 35), "open"
    )
    stop2 = PlannedStop(
        2, 0, 1, datetime(2026, 12, 21, 9, 50), datetime(2026, 12, 21, 10, 20), "open"
    )
    result = SolveResult(
        stops=(stop1, stop1, stop2),
        not_included=(
            NotIncluded(1, "Place 1", "kept"),
            NotIncluded(3, "Place 3", "dropped"),
            NotIncluded(3, "Place 3", "duplicate"),
            NotIncluded(4, "Place 4", "dropped"),
        ),
    )
    monkeypatch.setattr(
        "app.planner.replanner.create_plan_bundle",
        _BundleRecorder(results=[result]),
    )
    planner = _planner(sf)
    with sf() as session:
        outcome = await planner._rung_resolve(session, req, [], set(), set(), {}, [], [])

    assert outcome is not None
    assert [stop.place_id for stop in outcome.stops] == [1, 2]
    assert [item.place_id for item in outcome.not_included] == [3, 4]


def test_rung_partial_skips_missing_place_and_reports_dropped():
    sf = memory_factory()
    place2 = make_place(2, opening_hours="09:00-18:00", visit_minutes=30)
    place3 = make_place(3, opening_hours="20:00-22:00", visit_minutes=30)
    stop_missing = PlannedStop(
        1, 0, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40), "open"
    )
    stop_safe = PlannedStop(
        2, 0, 1, datetime(2026, 12, 21, 9, 50), datetime(2026, 12, 21, 10, 20), "open"
    )
    stop_unsafe = PlannedStop(
        3, 0, 2, datetime(2026, 12, 21, 10, 30), datetime(2026, 12, 21, 11, 0), "open"
    )
    planner = _planner(sf)

    outcome = planner._rung_partial(
        request(),
        [stop_missing, stop_safe, stop_unsafe],
        set(),
        {2: place2, 3: place3},
        [],
        {2: 1800, 3: 1800},
    )

    assert outcome.rung == "no_safe_plan"
    assert [stop.place_id for stop in outcome.stops] == [2]
    assert [item.place_id for item in outcome.not_included] == [3]
    assert outcome.reason.startswith(
        "no safe plan: hold position or shelter until conditions improve; removed Place 3"
    )


@pytest.mark.asyncio
async def test_replan_now_requires_session_and_normalizes_timezone(monkeypatch):
    sf = memory_factory()
    place = make_place(1)
    with sf() as session:
        add_places(session, [place])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[(1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40))],
        )
        planner = _planner(sf)

        with pytest.raises(ValueError, match="session is required"):
            await planner.replan_now(None, itinerary.id)

        async def no_change(*args, **kwargs):
            return False

        planner._replan = no_change
        changed = await planner.replan_now(
            session,
            itinerary.id,
            now=datetime(2026, 12, 21, 8, 0).replace(tzinfo=datetime.now().astimezone().tzinfo),
        )
        recorded = planner._state[itinerary.id]["last_event"]

    assert changed is False
    assert recorded.tzinfo is None


def test_plan_signature_records_stop_order():
    sf = memory_factory()
    place = make_place(1)
    with sf() as session:
        add_places(session, [place])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[(1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40))],
        )
        planner = _planner(sf)
        signature = planner._plan_signature(session, itinerary.id)

    assert signature == ((1, 0, "2026-12-21T09:10:00", "2026-12-21T09:40:00"),)
