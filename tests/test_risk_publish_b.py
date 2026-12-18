"""Shared fix: RiskEngine publishes RiskChanged for hazard diffs with no place ids."""

from __future__ import annotations

from datetime import datetime

from app.events import RiskChanged
from app.risk.districts import load_districts
from app.risk.rules import load_rules
from app.risk.scoring import Hazard
from app.risk.store import RiskEngine, write_hazard_states
from tests.b_support import add_places, make_place, memory_factory

RULES = load_rules()


class _Collector:
    def __init__(self) -> None:
        self.events: list[RiskChanged] = []

    def publish(self, event: RiskChanged) -> None:
        self.events.append(event)


def _hazard(level: int, district_code: str | None = "49", hazard: str = "landslide") -> Hazard:
    return Hazard(
        hazard=hazard,
        level=level,
        source="sim",
        valid_from=datetime(2026, 12, 21, 10, 0),
        valid_to=datetime(2026, 12, 21, 12, 0),
        district_code=district_code,
    )


def test_risk_engine_apply_poll_publishes_hazard_diff_with_empty_place_ids():
    """Shared fix: hazard change with no evaluated places still publishes RiskChanged."""
    sf = memory_factory()
    collector = _Collector()
    engine = RiskEngine(load_districts(), rules=RULES, event_bus=collector)
    with sf() as session:
        event = engine.apply_poll(session, [_hazard(2)])

    assert event == RiskChanged(place_ids=[], reasons={})
    assert collector.events == [RiskChanged(place_ids=[], reasons={})]


def test_risk_engine_apply_poll_no_event_when_hazards_and_places_unchanged():
    """Shared fix: identical second poll publishes nothing."""
    sf = memory_factory()
    collector = _Collector()
    engine = RiskEngine(load_districts(), rules=RULES, event_bus=collector)
    place = make_place(1, district_code="55")
    with sf() as session:
        add_places(session, [place])
        first = engine.apply_poll(session, [_hazard(2, "49")])
        second = engine.apply_poll(
            session,
            [_hazard(2, "49")],
            places=[place],
            eval_times={1: [datetime(2026, 12, 21, 10, 30)]},
        )

    assert first is not None
    assert second is None
    assert len(collector.events) == 1


def test_risk_engine_apply_poll_removed_hazard_still_publishes_empty_place_ids():
    """Shared fix: removing a hazard is a diff and publishes even without changed places."""
    sf = memory_factory()
    collector = _Collector()
    engine = RiskEngine(load_districts(), rules=RULES, event_bus=collector)
    place = make_place(1, district_code="55")
    with sf() as session:
        write_hazard_states(session, [_hazard(3, "49")])
        add_places(session, [place])
        event = engine.apply_poll(
            session,
            [],
            places=[place],
            eval_times={1: [datetime(2026, 12, 21, 10, 30)]},
        )

    assert event == RiskChanged(place_ids=[], reasons={})
    assert collector.events == [RiskChanged(place_ids=[], reasons={})]


def test_risk_engine_apply_poll_changed_place_ids_include_reason_tokens():
    """Shared fix: a new hazard covering an eval time reports the changed place id."""
    sf = memory_factory()
    collector = _Collector()
    engine = RiskEngine(load_districts(), rules=RULES, event_bus=collector)
    place = make_place(1, district_code="49", elevation_m=700.0)
    with sf() as session:
        add_places(session, [place])
        event = engine.apply_poll(
            session,
            [_hazard(3, "49")],
            places=[place],
            eval_times={1: [datetime(2026, 12, 21, 10, 30)]},
        )

    assert event is not None
    assert event.place_ids == [1]
    assert any("landslide" in reason for reason in event.reasons[1])
    assert collector.events == [event]
