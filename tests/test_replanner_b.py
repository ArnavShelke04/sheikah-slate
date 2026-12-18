"""B6: replanner affected detection, freeze, ladder, gates and events."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.events import RiskChanged
from app.models import Itinerary, ItineraryEvent, ItineraryStop
from app.planner.optimizer import PlannedStop
from app.planner.replanner import (
    Replanner,
    _ReplanOutcome,
    affected_itineraries,
    freeze_ids,
    stop_is_safe,
)
from app.risk.rules import load_rules
from app.risk.scoring import Hazard
from app.risk.store import load_hazard_states, write_hazard_states
from tests.b_support import (
    FakeRoutingProvider,
    RecordingHub,
    add_places,
    insert_itinerary,
    make_place,
    make_places,
    memory_factory,
    polygon_around,
)

RULES = load_rules()


def _planner(sf, *, clock=None, hub=None, routing=None):
    return Replanner(
        sf,
        clock=clock or (lambda: datetime(2026, 12, 21, 8, 0)),
        hub=hub or RecordingHub(),
        routing=routing or FakeRoutingProvider(seconds=600.0),
        rules=RULES,
        debounce_seconds=30,
        min_interval_seconds=300,
        freeze_minutes=45,
        solver_time_limit_seconds=0.5,
    )


def _rows(sf, itinerary_id):
    with sf() as session:
        itinerary = session.get(Itinerary, itinerary_id)
        stops = (
            session.query(ItineraryStop)
            .filter_by(itinerary_id=itinerary_id)
            .order_by(ItineraryStop.seq)
            .all()
        )
        events = (
            session.query(ItineraryEvent)
            .filter_by(itinerary_id=itinerary_id)
            .order_by(ItineraryEvent.id)
            .all()
        )
        return itinerary, stops, events


def test_freeze_ids_freezes_completed_current_and_next_within_boundary():
    """Spec B6: completed/current stops plus next stop starting at <= 45 minutes freeze."""
    now = datetime(2026, 12, 21, 10, 0)
    stops = [
        PlannedStop(1, 0, 0, datetime(2026, 12, 21, 8, 50), datetime(2026, 12, 21, 9, 20), "open"),
        PlannedStop(2, 0, 1, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 20), "open"),
        PlannedStop(
            3, 0, 2, datetime(2026, 12, 21, 10, 45), datetime(2026, 12, 21, 11, 15), "open"
        ),
        PlannedStop(4, 0, 3, datetime(2026, 12, 21, 12, 0), datetime(2026, 12, 21, 12, 30), "open"),
    ]
    assert freeze_ids(stops, now) == {1, 2, 3}


def test_freeze_ids_above_horizon_and_departure_boundary_second_call():
    """Spec B6: +1s past 45m is not frozen; depart == now counts completed; markers stick."""
    now = datetime(2026, 12, 21, 10, 0)
    stops = [
        SimpleNamespace(
            place_id=1,
            day_index=0,
            seq=0,
            arrive_ts=datetime(2026, 12, 21, 9, 30),
            depart_ts=datetime(2026, 12, 21, 10, 0),
            frozen=False,
        ),
        SimpleNamespace(
            place_id=2,
            day_index=0,
            seq=1,
            arrive_ts=datetime(2026, 12, 21, 10, 45, 1),
            depart_ts=datetime(2026, 12, 21, 11, 15, 1),
            frozen=False,
        ),
        SimpleNamespace(
            place_id=3,
            day_index=0,
            seq=2,
            arrive_ts=datetime(2026, 12, 21, 11, 0),
            depart_ts=datetime(2026, 12, 21, 11, 30),
            frozen=False,
        ),
        SimpleNamespace(
            place_id=4,
            day_index=0,
            seq=3,
            arrive_ts=datetime(2026, 12, 21, 15, 0),
            depart_ts=datetime(2026, 12, 21, 15, 30),
            frozen=True,
        ),
    ]
    first = freeze_ids(stops, now)
    second = freeze_ids(stops, now)

    assert first == {1, 4}
    assert second == {1, 4}


def test_affected_itineraries_remaining_changed_stop_is_detected():
    """Spec B6: a changed place with a remaining stop makes the itinerary affected."""
    sf = memory_factory()
    places = make_places(2)
    with sf() as session:
        add_places(session, places)
        itinerary = insert_itinerary(
            session,
            places,
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
                (2, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30)),
            ],
        )
        now = datetime(2026, 12, 21, 10, 0)
        affected = affected_itineraries(
            session,
            RiskChanged(place_ids=[2], reasons={}),
            [],
            now,
        )
        second = affected_itineraries(
            session,
            RiskChanged(place_ids=[2], reasons={}),
            [],
            now,
        )

    assert [row.id for row in affected] == [itinerary.id]
    assert [row.id for row in second] == [itinerary.id]


def test_affected_itineraries_completed_changed_stop_is_ignored():
    """Spec B6: only remaining stops (depart > now) trigger a changed-place match."""
    sf = memory_factory()
    places = make_places(2)
    with sf() as session:
        add_places(session, places)
        insert_itinerary(
            session,
            places,
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
                (2, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30)),
            ],
        )
        affected = affected_itineraries(
            session,
            RiskChanged(place_ids=[1], reasons={}),
            [],
            datetime(2026, 12, 21, 9, 50),
        )
        at_departure = affected_itineraries(
            session,
            RiskChanged(place_ids=[2], reasons={}),
            [],
            datetime(2026, 12, 21, 10, 30),
        )

    assert affected == []
    assert at_departure == []


def test_affected_itineraries_paused_itinerary_is_ignored():
    """Spec B6: only active itineraries are affected."""
    sf = memory_factory()
    places = make_places(1)
    with sf() as session:
        add_places(session, places)
        itinerary = insert_itinerary(
            session,
            places,
            stop_specs=[
                (1, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30)),
            ],
        )
        itinerary.status = "paused"
        session.commit()
        affected = affected_itineraries(
            session,
            RiskChanged(place_ids=[1], reasons={}),
            [],
            datetime(2026, 12, 21, 9, 0),
        )

    assert affected == []


def test_affected_itineraries_level_three_polygon_crossing_remaining_leg():
    """Spec B6: a level-3 polygon intersecting a remaining leg affects the itinerary."""
    sf = memory_factory()
    place = make_place(
        1,
        lat=30.36,
        lon=78.07,
        category="museum",
    )
    hazard = Hazard(
        hazard="landslide",
        level=3,
        source="sim",
        valid_from=datetime(2026, 12, 21, 8, 0),
        valid_to=datetime(2026, 12, 21, 20, 0),
        polygon=polygon_around(30.33825, 78.0511, delta=0.004),
    )
    with sf() as session:
        add_places(session, [place])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[
                (1, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30)),
            ],
        )
        write_hazard_states(session, [hazard])
        hazards = load_hazard_states(session)
        affected = affected_itineraries(
            session,
            RiskChanged(place_ids=[], reasons={}),
            hazards,
            datetime(2026, 12, 21, 9, 50),
        )
        completed = affected_itineraries(
            session,
            RiskChanged(place_ids=[], reasons={}),
            hazards,
            datetime(2026, 12, 21, 10, 30),
        )

    assert [row.id for row in affected] == [itinerary.id]
    assert completed == []


def test_affected_itineraries_level_two_polygon_does_not_trigger_leg_check():
    """Spec B6: only level-3 polygons affect legs before stop-level risk evaluation."""
    sf = memory_factory()
    place = make_place(1, lat=30.36, lon=78.07, category="museum")
    hazard = Hazard(
        hazard="landslide",
        level=2,
        source="sim",
        valid_from=datetime(2026, 12, 21, 8, 0),
        valid_to=datetime(2026, 12, 21, 20, 0),
        polygon=polygon_around(30.33825, 78.0511, delta=0.004),
    )
    with sf() as session:
        add_places(session, [place])
        insert_itinerary(
            session,
            [place],
            stop_specs=[
                (1, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30)),
            ],
        )
        write_hazard_states(session, [hazard])
        hazards = load_hazard_states(session)
        affected = affected_itineraries(
            session,
            RiskChanged(place_ids=[], reasons={}),
            hazards,
            datetime(2026, 12, 21, 9, 50),
        )

    assert affected == []


def test_stop_is_safe_checks_visit_window_hazard_lunch_and_terrain_gate():
    """Spec B6: whole visit must avoid hazards/opening/lunch; forecast gate respects elevation."""
    hazard_threshold = float(RULES.thresholds["landslide_min_elevation_m"])
    low = make_place(
        1,
        district_code="49",
        elevation_m=hazard_threshold - 1.0,
        opening_hours="09:00-18:00",
        visit_minutes=30,
    )
    high = make_place(
        1,
        district_code="49",
        elevation_m=hazard_threshold + 1.0,
        opening_hours="09:00-18:00",
        visit_minutes=30,
    )
    forecast = Hazard(
        hazard="landslide",
        level=2,
        source="forecast",
        valid_from=datetime(2026, 12, 21, 10, 15),
        valid_to=datetime(2026, 12, 21, 10, 45),
        district_code="49",
    )
    req = __import__("tests.b_support", fromlist=["request"]).request()

    assert stop_is_safe(
        low,
        datetime(2026, 12, 21, 10, 0),
        1800,
        [forecast],
        RULES,
        request=req,
    )
    assert not stop_is_safe(
        high,
        datetime(2026, 12, 21, 10, 0),
        1800,
        [forecast],
        RULES,
        request=req,
    )
    assert not stop_is_safe(
        high,
        datetime(2026, 12, 21, 12, 0),
        1800,
        [],
        RULES,
        request=req,
    )
    assert not stop_is_safe(
        high,
        datetime(2026, 12, 21, 18, 0),
        1800,
        [],
        RULES,
        request=req,
    )


@pytest.mark.asyncio
async def test_replanner_swap_rung_replaces_affected_stop_and_audits():
    """Spec B6: swap picks best same-category open place, bumps version, emits events."""
    sf = memory_factory()
    a = make_place(1, name="A Museum", category="museum", lat=30.32, lon=78.04, score=5.0)
    b = make_place(2, name="B Temple", category="temple", lat=30.33, lon=78.05, score=6.0)
    c = make_place(3, name="C Museum", category="museum", lat=30.34, lon=78.06, score=8.0)
    d = make_place(4, name="D Museum", category="museum", lat=30.35, lon=78.07, score=6.0)
    hazard = Hazard(
        hazard="landslide",
        level=3,
        source="sim",
        valid_from=datetime(2026, 12, 21, 8, 0),
        valid_to=datetime(2026, 12, 21, 12, 0),
        polygon=polygon_around(a.lat, a.lon, delta=0.0005),
    )
    with sf() as session:
        add_places(session, [a, b, c, d])
        itinerary = insert_itinerary(
            session,
            [a, b, c, d],
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
                (2, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30)),
            ],
        )
        itinerary_id = itinerary.id
        write_hazard_states(session, [hazard])
    hub = RecordingHub()
    planner = _planner(sf, hub=hub)
    affected = await planner.handle_event(RiskChanged(place_ids=[1], reasons={}))

    assert affected == [itinerary_id]
    itinerary, stops, events = _rows(sf, itinerary_id)
    assert itinerary.version == 2
    assert [(row.place_id, row.seq, row.arrive_ts, row.depart_ts) for row in stops] == [
        (3, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
        (2, 1, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30)),
    ]
    assert [row.trigger for row in events] == ["risk"]
    assert "Swapped A Museum for C Museum" in events[0].reason
    assert "risk changed" in events[0].reason
    assert json.loads(events[0].before)["version"] == 1
    assert json.loads(events[0].after)["version"] == 2
    assert [row["place_id"] for row in json.loads(itinerary.not_included)] == [1]
    assert [(event, payload.get("version")) for _, event, payload in hub.events] == [
        ("risk_changed", None),
        ("plan_updated", 2),
    ]
    assert hub.events[0][2]["place_ids"] == [1]
    updated = hub.events[1][2]
    assert updated["added_place_ids"] == [3]
    assert updated["removed_place_ids"] == [1]
    assert "Swapped A Museum for C Museum" in updated["reason"]


@pytest.mark.asyncio
async def test_replanner_resequence_rung_reorders_remaining_stops():
    """Spec B6: with no replacement, resequence moves the threatened stop before hazard."""
    sf = memory_factory()
    a = make_place(1, name="A Museum", category="museum", lat=30.32, lon=78.04)
    b = make_place(2, name="B Temple", category="temple", lat=30.33, lon=78.05)
    hazard = Hazard(
        hazard="landslide",
        level=3,
        source="sim",
        valid_from=datetime(2026, 12, 21, 10, 0),
        valid_to=datetime(2026, 12, 21, 11, 0),
        polygon=polygon_around(b.lat, b.lon, delta=0.0005),
    )
    with sf() as session:
        add_places(session, [a, b])
        itinerary = insert_itinerary(
            session,
            [a, b],
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
                (2, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30)),
            ],
        )
        itinerary_id = itinerary.id
        write_hazard_states(session, [hazard])
    hub = RecordingHub()
    planner = _planner(sf, hub=hub)
    affected = await planner.handle_event(RiskChanged(place_ids=[2], reasons={}))

    assert affected == [itinerary_id]
    itinerary, stops, events = _rows(sf, itinerary_id)
    assert itinerary.version == 2
    assert [(row.place_id, row.seq, row.arrive_ts, row.depart_ts) for row in stops] == [
        (2, 0, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
        (1, 1, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30)),
    ]
    assert [row.trigger for row in events] == ["risk"]
    assert events[0].reason == "resequenced remaining stops around risk windows"
    assert hub.events[-1][1] == "plan_updated"
    assert hub.events[-1][2]["reason"] == "resequenced remaining stops around risk windows"


@pytest.mark.asyncio
async def test_replanner_resolve_rung_resolves_remaining_trip_with_new_place():
    """Spec B6: when swap/resequence fail, full resolve drops blocked stop and adds another."""
    sf = memory_factory()
    a = make_place(1, name="A Museum", category="museum", lat=30.32, lon=78.04, score=5.0)
    b = make_place(2, name="B Temple", category="temple", lat=30.33, lon=78.05, score=10.0)
    c = make_place(3, name="C Park", category="park", lat=30.34, lon=78.06, score=6.0)
    hazard = Hazard(
        hazard="landslide",
        level=3,
        source="sim",
        valid_from=datetime(2026, 12, 21, 0, 0),
        valid_to=datetime(2026, 12, 22, 0, 0),
        polygon=polygon_around(b.lat, b.lon, delta=0.0005),
    )
    with sf() as session:
        add_places(session, [a, b, c])
        itinerary = insert_itinerary(
            session,
            [a, b, c],
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
                (2, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30)),
            ],
        )
        itinerary_id = itinerary.id
        write_hazard_states(session, [hazard])
    hub = RecordingHub()
    planner = _planner(sf, hub=hub)
    affected = await planner.handle_event(RiskChanged(place_ids=[2], reasons={}))

    assert affected == [itinerary_id]
    itinerary, stops, events = _rows(sf, itinerary_id)
    assert itinerary.version == 2
    assert {row.place_id for row in stops} == {1, 3}
    assert 2 not in {row.place_id for row in stops}
    assert [row.trigger for row in events] == ["risk"]
    assert events[0].reason == "re-solved remaining trip after risk change"
    dropped = json.loads(itinerary.not_included)
    assert len(dropped) == 1
    assert dropped[0]["place_id"] == 2
    assert "landslide" in dropped[0]["reason"]
    updated = hub.events[-1]
    assert updated[1] == "plan_updated"
    assert updated[2]["version"] == 2
    assert updated[2]["removed_place_ids"] == [2]
    assert updated[2]["added_place_ids"] == [3]


@pytest.mark.asyncio
async def test_replanner_no_safe_plan_rung_drops_all_and_emits_hold_message():
    """Spec B6: last resort returns best partial plan with hold/shelter reason."""
    sf = memory_factory()
    a = make_place(1, name="A Museum", category="museum", district_code="49")
    b = make_place(2, name="B Temple", category="temple", district_code="49")
    hazard = Hazard(
        hazard="landslide",
        level=3,
        source="sim",
        valid_from=datetime(2026, 12, 21, 8, 0),
        valid_to=datetime(2026, 12, 21, 20, 0),
        district_code="49",
    )
    with sf() as session:
        add_places(session, [a, b])
        itinerary = insert_itinerary(
            session,
            [a, b],
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
                (2, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30)),
            ],
        )
        itinerary_id = itinerary.id
        write_hazard_states(session, [hazard])
    hub = RecordingHub()
    planner = _planner(sf, hub=hub)
    affected = await planner.handle_event(RiskChanged(place_ids=[1, 2], reasons={}))

    assert affected == [itinerary_id]
    itinerary, stops, events = _rows(sf, itinerary_id)
    assert itinerary.version == 2
    assert stops == []
    assert [row.trigger for row in events] == ["risk"]
    assert events[0].reason.startswith(
        "no safe plan: hold position or shelter until conditions improve"
    )
    assert "landslide" in events[0].reason
    assert {item["place_id"] for item in json.loads(itinerary.not_included)} == {1, 2}
    assert hub.events[-1][1] == "no_safe_plan"
    assert hub.events[-1][2]["version"] == 2
    assert "hold position or shelter" in hub.events[-1][2]["reason"]


@pytest.mark.asyncio
async def test_replanner_gates_debounce_and_min_interval_with_injected_clock():
    """Spec B6: 30s debounce and 300s min interval suppress replans; risk_changed still goes out."""
    sf = memory_factory()
    place = make_place(1)
    with sf() as session:
        add_places(session, [place])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
            ],
        )
        itinerary_id = itinerary.id
    now = {"value": datetime(2026, 12, 21, 8, 0)}
    hub = RecordingHub()
    planner = _planner(sf, clock=lambda: now["value"], hub=hub)
    calls = []

    async def fake_replan(
        session, target_id, event, hazards, current, newly_blocked, *, trigger="risk"
    ):
        calls.append((target_id, current, trigger))
        return True

    planner._replan = fake_replan
    event = RiskChanged(place_ids=[1], reasons={1: ["landslide severe"]})
    first_ids = await planner.handle_event(event)
    now["value"] += timedelta(seconds=10)
    debounced_ids = await planner.handle_event(event)
    now["value"] += timedelta(seconds=21)
    between_ids = await planner.handle_event(event)
    now["value"] += timedelta(seconds=270)
    after_ids = await planner.handle_event(event)

    assert first_ids == [itinerary_id]
    assert debounced_ids == []
    assert between_ids == []
    assert after_ids == [itinerary_id]
    assert len(calls) == 2
    assert all(call[0] == itinerary_id for call in calls)
    risk_events = [payload for _, name, payload in hub.events if name == "risk_changed"]
    assert len(risk_events) == 4
    assert risk_events[0]["place_ids"] == [1]
    assert risk_events[0]["reasons"] == {"1": ["landslide severe"]}


@pytest.mark.asyncio
async def test_replanner_newly_blocked_bypasses_debounce_and_min_interval():
    """Spec B6: a stop that has just become blocked re-plans immediately."""
    sf = memory_factory()
    place = make_place(1, district_code="49")
    hazard = Hazard(
        hazard="landslide",
        level=3,
        source="sim",
        valid_from=datetime(2026, 12, 21, 8, 0),
        valid_to=datetime(2026, 12, 21, 10, 0),
        district_code="49",
    )
    with sf() as session:
        add_places(session, [place])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
            ],
        )
        itinerary_id = itinerary.id
        write_hazard_states(session, [hazard])
    now = {"value": datetime(2026, 12, 21, 8, 0)}
    planner = _planner(sf, clock=lambda: now["value"])
    calls = []

    async def fake_replan(
        session, target_id, event, hazards, current, newly_blocked, *, trigger="risk"
    ):
        calls.append(newly_blocked)
        return True

    planner._replan = fake_replan
    event = RiskChanged(place_ids=[1], reasons={})
    first_ids = await planner.handle_event(event)
    now["value"] += timedelta(seconds=5)
    second_ids = await planner.handle_event(event)

    assert first_ids == [itinerary_id]
    assert second_ids == [itinerary_id]
    assert calls == [True, True]


@pytest.mark.asyncio
async def test_replanner_runs_ladder_in_swap_resequence_resolve_partial_order(monkeypatch):
    """Spec B6: repair ladder order is swap, resequence, resolve, then partial."""
    sf = memory_factory()
    place = make_place(1)
    with sf() as session:
        add_places(session, [place])
        insert_itinerary(
            session,
            [place],
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
            ],
        )
    calls = []
    planner = _planner(sf)

    async def fail_swap(session, request, stops, frozen, changed, places, hazards, duration_map):
        calls.append("swap")
        return None

    async def fail_resequence(session, request, stops, frozen, places, hazards, duration_map):
        calls.append("resequence")
        return None

    async def fail_resolve(session, request, stops, frozen, changed, places, hazards, rows):
        calls.append("resolve")
        return None

    def partial(request, stops, frozen, places, hazards, duration_map):
        calls.append("partial")
        return _ReplanOutcome(list(stops), [], "partial", "unchanged test plan")

    monkeypatch.setattr(planner, "_rung_swap", fail_swap)
    monkeypatch.setattr(planner, "_rung_resequence", fail_resequence)
    monkeypatch.setattr(planner, "_rung_resolve", fail_resolve)
    monkeypatch.setattr(planner, "_rung_partial", partial)
    await planner.handle_event(RiskChanged(place_ids=[1], reasons={}))

    assert calls == ["swap", "resequence", "resolve", "partial"]


@pytest.mark.asyncio
async def test_replanner_replan_now_bypasses_gates_and_uses_replan_trigger():
    """Spec B6: forced re-plan runs twice at one instant but only material changes bump version."""
    sf = memory_factory()
    place = make_place(1, district_code="49")
    hazard = Hazard(
        hazard="landslide",
        level=3,
        source="sim",
        valid_from=datetime(2026, 12, 21, 8, 0),
        valid_to=datetime(2026, 12, 21, 20, 0),
        district_code="49",
    )
    with sf() as session:
        add_places(session, [place])
        itinerary = insert_itinerary(
            session,
            [place],
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
            ],
        )
        itinerary_id = itinerary.id
        write_hazard_states(session, [hazard])
        hub = RecordingHub()
        planner = _planner(sf, hub=hub)
        first = await planner.replan_now(
            session,
            itinerary_id,
            now=datetime(2026, 12, 21, 8, 0),
            trigger="replan",
        )
        second = await planner.replan_now(
            session,
            itinerary_id,
            now=datetime(2026, 12, 21, 8, 0),
            trigger="replan",
        )
        unknown = await planner.replan_now(session, 999)

    assert first is True
    assert second is False
    assert unknown is False
    itinerary, stops, events = _rows(sf, itinerary_id)
    assert itinerary.version == 2
    assert stops == []
    assert [row.trigger for row in events] == ["replan"]
    assert events[0].reason.startswith("no safe plan: hold position")
    assert [name for _, name, _ in hub.events] == ["no_safe_plan"]
