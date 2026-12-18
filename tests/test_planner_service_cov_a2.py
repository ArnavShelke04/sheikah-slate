"""Spec-based branch coverage for app/planner/service.py."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta

import pytest

from app.models import District, Itinerary, ItineraryStop
from app.planner.candidates import Candidate
from app.planner.hours import load_time_rules
from app.planner.optimizer import PlannedStop, SolveResult, _build_days
from app.planner.service import (
    PlanBundle,
    _build_route_legs,
    _candidate_exclusion_reason,
    _district_geometries,
    _evaluation_times,
    _hazard_polygon_text,
    _stop_rows,
    create_plan_bundle,
    itinerary_response,
    load_places,
    provider_name,
)
from app.providers.base import RouteLeg
from app.risk.rules import load_rules
from app.risk.scoring import Hazard, format_reason
from tests.b_support import (
    START,
    FakeRoutingProvider,
    add_places,
    make_place,
    memory_factory,
    polygon_around,
    request,
)

RULES = load_rules()
TIME_RULES = load_time_rules()


def _hazard(level: int, **overrides) -> Hazard:
    values = {
        "hazard": "flood",
        "level": level,
        "source": "sim",
        "valid_from": datetime(2026, 12, 21, 8, 0),
        "valid_to": datetime(2026, 12, 21, 20, 0),
    }
    values.update(overrides)
    return Hazard(**values)


def test_load_places_uses_model_query_when_api_helper_missing(monkeypatch):
    sf = memory_factory()
    inside = make_place(1, lat=30.32, lon=78.04)
    outside = make_place(2, lat=31.0, lon=79.0)
    monkeypatch.setattr("app.api.places.get_places", None)
    with sf() as session:
        add_places(session, [inside, outside])
        all_ids = [place.id for place in load_places(session)]
        bbox_ids = [place.id for place in load_places(session, (30.0, 77.0, 30.5, 79.0))]

    assert all_ids == [1, 2]
    assert bbox_ids == [1]


def test_district_geometries_returns_stored_district_rows():
    sf = memory_factory()
    with sf() as session:
        session.add(
            District(lgd_code="99", name="Stored", state="State", geometry='{"stored": true}')
        )
        session.commit()
        result = _district_geometries(session)

    assert result == {"99": '{"stored": true}'}


def test_hazard_polygon_text_returns_none_without_polygon_or_district():
    sf = memory_factory()
    with sf() as session:
        assert _hazard_polygon_text(_hazard(3), session) is None


def test_evaluation_times_skips_invalid_hazard_and_samples_valid_boundary():
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30, lat=30.32, lon=78.04)
    days = _build_days(request(), TIME_RULES)
    invalid = _hazard(
        2,
        valid_from=datetime(2026, 12, 21, 9, 7),
        valid_to=datetime(2026, 12, 21, 9, 7),
    )
    boundary = _hazard(
        2,
        valid_from=datetime(2026, 12, 21, 9, 9),
        valid_to=datetime(2026, 12, 21, 9, 20),
    )
    late = _hazard(
        2,
        valid_from=datetime(2026, 12, 21, 20, 0),
        valid_to=datetime(2026, 12, 21, 21, 0),
    )

    samples = _evaluation_times(request(), place, days, TIME_RULES, [invalid, boundary, late])

    assert datetime(2026, 12, 21, 9, 9) in samples
    assert datetime(2026, 12, 21, 9, 7) not in samples
    assert datetime(2026, 12, 21, 20, 0) not in samples


def test_evaluation_times_returns_empty_when_visit_does_not_fit_window():
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=60 * 24)
    days = _build_days(request(), TIME_RULES)

    samples = _evaluation_times(request(), place, days, TIME_RULES)

    assert samples == []


def test_candidate_exclusion_reason_distinguishes_outside_window_and_no_opening():
    place = make_place(1, opening_hours="09:00-18:00", visit_minutes=30)
    outside = _candidate_exclusion_reason(
        place, request(), [], 300.0, [], RULES, is_must_visit=False, time_rules=TIME_RULES
    )
    long_visit = make_place(2, opening_hours="09:00-18:00", visit_minutes=100000)
    no_opening = _candidate_exclusion_reason(
        long_visit, request(), [], 300.0, [], RULES, is_must_visit=False, time_rules=TIME_RULES
    )

    assert outside == "no visitable window: outside daily window"
    assert no_opening == "no visitable window (opening hours / sunset)"


def test_candidate_exclusion_reason_handles_bad_drive_and_limit():
    place = make_place(1)
    times = [START]
    missing = _candidate_exclusion_reason(
        place, request(), times, None, [], RULES, is_must_visit=False, time_rules=TIME_RULES
    )
    negative = _candidate_exclusion_reason(
        place, request(), times, -1.0, [], RULES, is_must_visit=False, time_rules=TIME_RULES
    )
    over = _candidate_exclusion_reason(
        place, request(), times, 999999.0, [], RULES, is_must_visit=False, time_rules=TIME_RULES
    )

    assert missing == "drive time unavailable"
    assert negative == "drive time unavailable"
    assert over == "drive time exceeds daily driving limit"


def test_candidate_exclusion_reason_uses_blocking_hazard_reason_and_prefix():
    place = make_place(1, district_code="49")
    hazard = _hazard(3, district_code="49")
    reason = _candidate_exclusion_reason(
        place,
        request(),
        [START],
        300.0,
        [hazard],
        RULES,
        is_must_visit=True,
        time_rules=TIME_RULES,
    )

    assert reason.startswith("must-visit not included: ")
    assert "flood" in reason


def test_candidate_exclusion_reason_defaults_to_candidate_limit_when_safe():
    place = make_place(1, district_code="49")
    reason = _candidate_exclusion_reason(
        place, request(), [START], 300.0, [], RULES, is_must_visit=False, time_rules=TIME_RULES
    )

    assert reason == "not selected: outside candidate limit"


@pytest.mark.asyncio
async def test_create_plan_bundle_rejects_missing_session_or_provider():
    sf = memory_factory()
    with sf() as session:
        with pytest.raises(ValueError, match="required"):
            await create_plan_bundle(None, request(), FakeRoutingProvider())
        with pytest.raises(ValueError, match="required"):
            await create_plan_bundle(session, request(), None)


class _InfMatrixProvider:
    estimated = False

    async def matrix(self, points, avoid_polygons=None):
        size = len(points)
        rows = [[300.0 for _ in range(size)] for _ in range(size)]
        rows[0][0] = 0.0
        if size >= 3:
            rows[1][2] = math.inf
            rows[2][1] = math.inf
        return rows

    async def route(self, points, avoid_polygons=None):
        leg = RouteLeg(
            seconds=300.0,
            meters=1000.0,
            geometry=json.dumps(
                {"type": "LineString", "coordinates": [[78.03, 30.31], [78.05, 30.33]]}
            ),
            estimated=False,
        )
        return [leg for _ in points[1:]]


@pytest.mark.asyncio
async def test_create_plan_bundle_skips_infinite_level2_matrix_cells():
    sf = memory_factory()
    places = [
        make_place(1, lat=30.32, lon=78.04),
        make_place(2, lat=30.34, lon=78.06),
    ]
    far = _hazard(2, polygon=polygon_around(31.5, 79.5, delta=0.01))
    with sf() as session:
        add_places(session, places)
        bundle = await create_plan_bundle(
            session, request(), _InfMatrixProvider(), [far], RULES
        )

    assert [stop.place_id for stop in bundle.result.stops] == [1]
    assert [item.place_id for item in bundle.result.not_included] == [2]
    assert all(leg["seconds"] == 300.0 for leg in bundle.legs)


def test_provider_name_maps_plain_and_empty_class_names():
    fake = FakeRoutingProvider(estimated=False)

    class RoutingProvider:
        estimated = False

    assert provider_name(fake) == "fake"
    assert provider_name(RoutingProvider()) == "valhalla"


@pytest.mark.asyncio
async def test_build_route_legs_skips_unusable_hazards_and_dedupes_reasons():
    sf = memory_factory()
    place = make_place(1, lat=30.32, lon=78.04)
    midpoint = ((30.3165 + place.lat) / 2.0, (78.0322 + place.lon) / 2.0)
    duplicate = _hazard(2, polygon=polygon_around(midpoint[0], midpoint[1], delta=0.002))
    valid = _hazard(2, polygon=polygon_around(midpoint[0], midpoint[1], delta=0.002))
    low = _hazard(1)
    missing = _hazard(3)
    broken = _hazard(3, polygon="{not-json")
    result = SolveResult(
        stops=(
            PlannedStop(
                place_id=1,
                day_index=0,
                seq=0,
                arrive_ts=START + timedelta(seconds=300),
                depart_ts=START + timedelta(seconds=2100),
                status="open",
            ),
        )
    )
    candidates = [Candidate(place=place, score=8.0)]
    with sf() as session:
        legs = await _build_route_legs(
            request(),
            result,
            candidates,
            FakeRoutingProvider(seconds=300.0),
            [],
            hazards=[low, missing, broken, valid, duplicate],
            session=session,
        )

    assert legs[0]["seconds"] == 450.0
    assert legs[0]["reasons"] == [format_reason(valid)]


@pytest.mark.asyncio
async def test_build_route_legs_falls_back_when_geometry_is_invalid():
    places = [make_place(1, lat=30.32, lon=78.04)]
    result = SolveResult(
        stops=(
            PlannedStop(
                place_id=1,
                day_index=0,
                seq=0,
                arrive_ts=START + timedelta(seconds=300),
                depart_ts=START + timedelta(seconds=2100),
                status="open",
            ),
        )
    )
    candidates = [Candidate(place=places[0], score=8.0)]
    provider = FakeRoutingProvider(seconds=300.0)
    provider.route = _invalid_geometry_route
    sf = memory_factory()
    point_hazard = _hazard(2, polygon=polygon_around(30.318, 78.036, delta=0.01))
    with sf() as session:
        legs = await _build_route_legs(
            request(),
            result,
            candidates,
            provider,
            [],
            hazards=[point_hazard],
            session=session,
        )

    assert legs[0]["geometry"] == {"type": "Bogus"}
    assert legs[0]["seconds"] == 450.0
    assert legs[0]["reasons"] == [format_reason(point_hazard)]


async def _invalid_geometry_route(points, avoid_polygons=None):
    return [
        RouteLeg(
            seconds=300.0,
            meters=1000.0,
            geometry='{"type": "Bogus"}',
            estimated=False,
        )
        for _ in points[1:]
    ]


def test_stop_rows_and_leg_lookup_handle_missing_leg():
    result = SolveResult(
        stops=(
            PlannedStop(
                place_id=1,
                day_index=0,
                seq=0,
                arrive_ts=START,
                depart_ts=START + timedelta(minutes=30),
                status="open",
            ),
        )
    )
    bundle = PlanBundle(
        request=request(),
        result=result,
        legs=[],
        estimated=False,
        provider="fake",
    )

    rows = _stop_rows(bundle, itinerary_id=7)

    assert rows[0].place_id == 1
    assert rows[0].leg_geometry is None
    assert rows[0].leg_seconds is None
    assert rows[0].leg_meters is None
    assert rows[0].leg_estimated is False


def test_itinerary_response_skips_stop_with_missing_place_and_defaults_metadata():
    sf = memory_factory()
    with sf() as session:
        itinerary = Itinerary(
            base_lat=30.3,
            base_lon=78.0,
            start_ts=START,
            end_ts=START + timedelta(hours=2),
            interests=None,
            pace="normal",
            version=1,
            status="active",
            not_included=None,
            routing_metadata=None,
            routing_estimated=0,
            routing_provider=None,
        )
        session.add(itinerary)
        session.flush()
        session.add(
            ItineraryStop(
                itinerary_id=itinerary.id,
                seq=0,
                place_id=999,
                arrive_ts=START,
                depart_ts=START + timedelta(minutes=30),
                day_index=0,
            )
        )
        session.commit()

        response = itinerary_response(session, itinerary)

    assert response["stops"] == []
    assert response["interests"] == []
    assert response["not_included"] == []
    assert response["must_visit_ids"] == []
    assert response["max_daily_drive_seconds"] == 8 * 3600
    assert response["daily_start"] == "09:00"
    assert response["daily_end"] == "19:00"
    assert response["routing_provider"] == "estimated"
