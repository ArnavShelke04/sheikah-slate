"""A5: DB-persisted hysteresis pending counters across restarts."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db import _migrate_additive_columns
from app.models import Base, Place, PlaceStatus
from app.risk.rules import load_rules
from app.risk.scoring import Hazard
from app.risk.store import Hysteresis, recompute_place_status

START = datetime(2026, 12, 21, 9, 0)


def _memory_engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return engine


def _place(pid: int = 1) -> Place:
    return Place(
        id=pid,
        name=f"Place {pid}",
        category="viewpoint",
        lat=30.31,
        lon=78.03,
        district_code="49",
        elevation_m=700.0,
        base_score=5.0,
    )


def test_hysteresis_persists_pending_deescalation_across_restart():
    """Rule A5: pending de-escalation count survives reload via PlaceStatus."""
    engine = _memory_engine()
    rules = load_rules()
    blocked = [
        Hazard(
            hazard="flood",
            level=3,
            source="alert",
            valid_from=START,
            valid_to=START + timedelta(hours=3),
            district_code="49",
            sources=("alert",),
            reasons=("alert: flood",),
        )
    ]
    at = {1: START + timedelta(hours=1)}

    with Session(engine) as session:
        session.add(_place(1))
        session.commit()

        h1 = Hysteresis.load_from_session(session)
        r1 = recompute_place_status(session, [_place(1)], blocked, at, rules, h1)
        assert r1[1].status == "blocked"

        # 1st clear poll holds blocked and persists pending_status='open', pending_count=1.
        r2 = recompute_place_status(session, [_place(1)], [], at, rules, h1)
        assert r2[1].status == "blocked"
        row = session.get(PlaceStatus, 1)
        assert row is not None
        assert row.status == "blocked"
        assert row.pending_status == "open"
        assert row.pending_count == 1

    # New session + brand new Hysteresis instance simulating process restart.
    with Session(engine) as session:
        h2 = Hysteresis.load_from_session(session)
        r3 = recompute_place_status(session, [_place(1)], [], at, rules, h2)
        assert r3[1].status == "open"
        row = session.get(PlaceStatus, 1)
        assert row is not None
        assert row.status == "open"
        assert row.pending_status is None
        assert row.pending_count == 0


def test_hysteresis_resets_pending_on_divergent_status_after_restart():
    """Rule A5: changing lower proposal after restart resets pending_count to 1."""
    engine = _memory_engine()
    rules = load_rules()
    at = {1: START + timedelta(hours=1)}
    blocked = [
        Hazard(
            hazard="flood",
            level=3,
            source="alert",
            valid_from=START,
            valid_to=START + timedelta(hours=3),
            district_code="49",
            sources=("alert",),
        )
    ]
    caution = [
        Hazard(
            hazard="flood",
            level=2,
            source="alert",
            valid_from=START,
            valid_to=START + timedelta(hours=3),
            district_code="49",
            sources=("alert",),
        )
    ]

    with Session(engine) as session:
        session.add(_place(1))
        session.commit()
        h1 = Hysteresis.load_from_session(session)
        recompute_place_status(session, [_place(1)], blocked, at, rules, h1)
        recompute_place_status(session, [_place(1)], caution, at, rules, h1)

    with Session(engine) as session:
        h2 = Hysteresis.load_from_session(session)
        res = recompute_place_status(session, [_place(1)], [], at, rules, h2)
        assert res[1].status == "blocked"
        row = session.get(PlaceStatus, 1)
        assert row is not None
        assert row.pending_status == "open"
        assert row.pending_count == 1


def test_migrate_additive_columns_adds_place_status_pending_columns():
    """Rule A5: legacy place_status table gets pending_status and pending_count."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE itinerary (id INTEGER PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE itinerary_stop (id INTEGER PRIMARY KEY)"))
        conn.execute(
            text(
                "CREATE TABLE place_status (place_id INTEGER PRIMARY KEY, "
                "status VARCHAR, reasons TEXT, as_of DATETIME)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO place_status (place_id, status, reasons, as_of) "
                "VALUES (1, 'blocked', '[]', '2026-12-21 09:00:00')"
            )
        )
    _migrate_additive_columns(engine)
    cols = {col["name"] for col in inspect(engine).get_columns("place_status")}
    assert {"pending_status", "pending_count"} <= cols
