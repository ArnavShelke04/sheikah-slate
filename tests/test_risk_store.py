import json
import logging
from datetime import datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import Base, HazardState, Place, PlaceStatus
from app.providers.alerts_sachet import parse_active
from app.providers.fixtures import load_fixture
from app.risk.districts import load_districts
from app.risk.rules import load_rules
from app.risk.scoring import Hazard, alert_to_hazards, merge_hazards, risk_at
from app.risk.store import (
    Hysteresis,
    RiskEngine,
    diff_hazard_states,
    load_hazard_states,
    recompute_place_status,
    write_hazard_states,
)

START = datetime(2026, 12, 16, 12, 0)


def memory_session() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return Session(engine)


def make_place(pid=1, district="49", elevation=2500.0) -> Place:
    return Place(
        id=pid,
        name=f"Place {pid}",
        category="viewpoint",
        lat=30.31,
        lon=78.03,
        district_code=district,
        elevation_m=elevation,
        base_score=1.0,
    )


def test_alert_fixture_yields_expected_hazard_state(caplog):
    rules = load_rules()
    index = load_districts()
    alerts = parse_active(load_fixture("alerts_active.json"))

    with caplog.at_level(logging.WARNING, logger="app.risk.districts"):
        hazards = merge_hazards(alert_to_hazards(alerts, index, rules))

    # Demo-state alerts in the fixture are Avalanche (Minor) notices for six districts
    # across two consecutive validity windows. Everything else is outside loaded states.
    assert len(alerts) == 106
    assert len(hazards) == 12
    assert {h.district_code for h in hazards} == {"16", "19", "20", "47", "53", "54"}
    assert all(h.hazard == "blizzard" for h in hazards)
    assert all(h.level == 1 for h in hazards)
    assert all(h.source == "alert" for h in hazards)
    assert {h.valid_from for h in hazards} == {START, START + timedelta(days=1)}
    assert {h.valid_to for h in hazards} == {
        START + timedelta(days=1),
        START + timedelta(days=2),
    }
    for district_code in {"16", "19", "20", "47", "53", "54"}:
        assert sum(1 for h in hazards if h.district_code == district_code) == 2

    assert index.unmatched_total == 88
    assert index.unmatched_counts["Baramulla"] >= 1
    assert all(alert.headline.isascii() for alert in alerts)
    assert "Unmatched alert district" in caplog.text

    with memory_session() as session:
        write_hazard_states(session, hazards)
        rows = session.query(HazardState).order_by(HazardState.id).all()
        assert len(rows) == 12
        assert {row.hazard for row in rows} == {"blizzard"}
        assert {row.level for row in rows} == {1}

        reloaded = load_hazard_states(session)
        assert len(reloaded) == 12
        assert reloaded[0].hazard == "blizzard"

    # Chamoli (47) at 2500 m: level 1 is still 'open' under the rules.
    rules2 = load_rules()
    chamoli = make_place(district="47")
    result = risk_at(chamoli, START + timedelta(hours=6), hazards, rules2)
    assert result.level == 1
    assert result.status == "open"
    dehradun = make_place(district="49")
    assert risk_at(dehradun, START + timedelta(hours=6), hazards, rules2).level == 0


def test_hysteresis_escalates_immediately_and_deescalates_after_two_polls():
    hysteresis = Hysteresis()

    assert hysteresis.update(1, "open") == "open"
    assert hysteresis.update(1, "blocked") == "blocked"  # escalation immediate

    assert hysteresis.update(1, "caution") == "blocked"  # first lower poll held
    assert hysteresis.update(1, "caution") == "caution"  # second agreeing poll

    assert hysteresis.update(1, "open") == "caution"
    assert hysteresis.update(1, "open") == "open"

    # A different lower proposal resets the count.
    hysteresis.update(1, "blocked")
    assert hysteresis.update(1, "caution") == "blocked"
    assert hysteresis.update(1, "open") == "blocked"
    assert hysteresis.update(1, "caution") == "blocked"
    assert hysteresis.update(1, "caution") == "caution"


def test_diff_hazard_states_reports_added_removed_and_level_changes():
    base = Hazard(
        hazard="flood",
        level=1,
        source="alert",
        valid_from=START,
        valid_to=START + timedelta(hours=2),
        district_code="49",
    )
    raised = Hazard(
        hazard="flood",
        level=3,
        source="alert",
        valid_from=START,
        valid_to=START + timedelta(hours=2),
        district_code="49",
    )
    added = Hazard(
        hazard="hail",
        level=2,
        source="forecast",
        valid_from=START,
        valid_to=START + timedelta(hours=1),
        district_code="49",
    )

    changes = diff_hazard_states([base], [raised, added])
    kinds = {(c.hazard, c.kind, c.level, c.old_level) for c in changes}
    assert ("flood", "level_changed", 3, 1) in kinds
    assert ("hail", "added", 2, None) in kinds

    removed = diff_hazard_states([base, added], [])
    assert {c.kind for c in removed} == {"removed"}


class RecordingBus:
    def __init__(self):
        self.events = []

    def publish(self, event):
        self.events.append(event)


def test_apply_poll_publishes_risk_changed_for_affected_places():
    rules = load_rules()
    index = load_districts()
    alerts = parse_active(load_fixture("alerts_active.json"))
    hazards = merge_hazards(alert_to_hazards(alerts, index, rules))
    bus = RecordingBus()
    engine = RiskEngine(index, rules=rules, event_bus=bus)

    chamoli = make_place(pid=1, district="47", elevation=2500)
    dehradun = make_place(pid=2, district="49", elevation=700)
    arrival = START + timedelta(hours=6)

    with memory_session() as session:
        event = engine.apply_poll(
            session,
            hazards,
            places=[chamoli, dehradun],
            eval_times={1: [arrival], 2: [arrival]},
        )
        assert event is not None
        assert event.place_ids == [1]
        assert event.reasons[1]
        assert "blizzard" in event.reasons[1][0]
        assert bus.events == [event]

        # Same hazards again: no diff, no new event.
        second = engine.apply_poll(
            session,
            hazards,
            places=[chamoli, dehradun],
            eval_times={1: [arrival], 2: [arrival]},
        )
        assert second is None
        assert len(bus.events) == 1


def test_apply_poll_publishes_when_level_escalates():
    rules = load_rules()
    index = load_districts()
    bus = RecordingBus()
    engine = RiskEngine(index, rules=rules, event_bus=bus)
    place = make_place(pid=7, district="49", elevation=800)
    arrival = START + timedelta(hours=1)

    first = Hazard(
        hazard="landslide",
        level=1,
        source="forecast",
        valid_from=START,
        valid_to=START + timedelta(hours=4),
        district_code="49",
    )
    second = Hazard(
        hazard="landslide",
        level=2,
        source="forecast",
        valid_from=START,
        valid_to=START + timedelta(hours=4),
        district_code="49",
    )

    with memory_session() as session:
        baseline = engine.apply_poll(session, [first], [place], {7: [arrival]})
        assert baseline is not None
        bus.events.clear()
        event = engine.apply_poll(session, [second], [place], {7: [arrival]})
        assert event is not None
        assert event.place_ids == [7]
        assert any("landslide" in reason for reason in event.reasons[7])
        assert any("level 2" in reason for reason in event.reasons[7])


def test_recompute_place_status_persists_and_uses_hysteresis():
    rules = load_rules()
    hazards = [
        Hazard(
            hazard="flood",
            level=3,
            source="alert",
            valid_from=START,
            valid_to=START + timedelta(hours=4),
            district_code="49",
            sources=("alert",),
            reasons=("alert A1: Flood",),
        )
    ]
    place = make_place(pid=3, district="49", elevation=700)
    at = {3: START + timedelta(hours=1)}
    hysteresis = Hysteresis()

    with memory_session() as session:
        session.add(place)
        session.commit()

        results = recompute_place_status(
            session, [place], hazards, at, rules, hysteresis
        )
        assert results[3].status == "blocked"
        row = session.get(PlaceStatus, 3)
        assert row is not None and row.status == "blocked"
        assert "flood" in json.loads(row.reasons)[0]

        # Clear hazard: first poll keeps blocked, second moves to open.
        first_clear = recompute_place_status(
            session, [place], [], at, rules, hysteresis
        )
        assert first_clear[3].status == "blocked"
        second_clear = recompute_place_status(
            session, [place], [], at, rules, hysteresis
        )
        assert second_clear[3].status == "open"
        assert session.get(PlaceStatus, 3).status == "open"
