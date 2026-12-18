"""B4: automatic additive SQLite column migration."""

from __future__ import annotations

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import StaticPool

from app.db import _migrate_additive_columns


def _legacy_engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE itinerary (
                    id INTEGER PRIMARY KEY,
                    base_lat FLOAT,
                    base_lon FLOAT,
                    start_ts DATETIME,
                    end_ts DATETIME,
                    interests TEXT,
                    pace VARCHAR,
                    version INTEGER,
                    status VARCHAR
                )
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE TABLE itinerary_stop (
                    id INTEGER PRIMARY KEY,
                    itinerary_id INTEGER,
                    seq INTEGER,
                    place_id INTEGER,
                    arrive_ts DATETIME,
                    depart_ts DATETIME,
                    frozen BOOLEAN
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO itinerary
                (id, base_lat, base_lon, start_ts, end_ts, pace, version, status)
                VALUES (1, 30.3165, 78.0322, '2026-12-21 09:00:00',
                        '2026-12-21 19:00:00', 'normal', 1, 'active')
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO itinerary_stop
                (id, itinerary_id, seq, place_id, arrive_ts, depart_ts, frozen)
                VALUES (1, 1, 0, 1, '2026-12-21 09:10:00',
                        '2026-12-21 09:40:00', 0)
                """
            )
        )
    return engine


def test_migrate_additive_columns_adds_all_itinerary_and_stop_columns():
    """Spec B4: additive migration adds the exact new nullable columns."""
    engine = _legacy_engine()
    _migrate_additive_columns(engine)
    inspector = inspect(engine)
    itinerary_columns = {column["name"] for column in inspector.get_columns("itinerary")}
    stop_columns = {column["name"] for column in inspector.get_columns("itinerary_stop")}

    assert {
        "not_included",
        "routing_estimated",
        "routing_provider",
        "routing_metadata",
    } <= itinerary_columns
    assert {
        "day_index",
        "leg_geometry",
        "leg_seconds",
        "leg_meters",
        "leg_estimated",
    } <= stop_columns


def test_migrate_additive_columns_preserves_existing_rows_and_defaults():
    """Spec B4: existing itinerary rows survive with defaults for new columns."""
    engine = _legacy_engine()
    _migrate_additive_columns(engine)
    with engine.connect() as connection:
        itinerary = connection.execute(
            text(
                """
                SELECT id, routing_estimated, routing_provider, routing_metadata
                FROM itinerary WHERE id = 1
                """
            )
        ).one()
        stop = connection.execute(
            text("SELECT id, day_index, leg_estimated FROM itinerary_stop WHERE id = 1")
        ).one()

    assert itinerary.id == 1
    assert bool(itinerary.routing_estimated) is False
    assert itinerary.routing_provider == "estimated"
    assert itinerary.routing_metadata is None
    assert stop.id == 1
    assert stop.day_index == 0
    assert bool(stop.leg_estimated) is False


def test_migrate_additive_columns_second_call_is_idempotent():
    """Spec B4: running the migration twice leaves the schema unchanged."""
    engine = _legacy_engine()
    _migrate_additive_columns(engine)
    before = {
        table: [column["name"] for column in inspect(engine).get_columns(table)]
        for table in ("itinerary", "itinerary_stop")
    }
    _migrate_additive_columns(engine)
    after = {
        table: [column["name"] for column in inspect(engine).get_columns(table)]
        for table in ("itinerary", "itinerary_stop")
    }

    assert after == before
