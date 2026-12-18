"""SQLite engine and session factory behind a single module-level boundary."""

from collections.abc import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings

_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def _enable_wal(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        settings = get_settings()
        settings.db_path.parent.mkdir(parents=True, exist_ok=True)
        _engine = create_engine(
            f"sqlite:///{settings.db_path}",
            connect_args={"check_same_thread": False},
        )
        event.listen(_engine, "connect", _enable_wal)
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
    return _session_factory


def init_db() -> None:
    from app import models  # noqa: F401  (register tables)

    engine = get_engine()
    models.Base.metadata.create_all(engine)
    _migrate_additive_columns(engine)


def _migrate_additive_columns(engine: Engine) -> None:
    """Add B's nullable itinerary columns to existing SQLite databases."""
    from sqlalchemy import inspect, text

    additions = {
        "itinerary": {
            "not_included": "TEXT",
            "routing_estimated": "BOOLEAN DEFAULT 0",
            "routing_provider": "VARCHAR DEFAULT 'estimated'",
            "routing_metadata": "TEXT",
        },
        "itinerary_stop": {
            "day_index": "INTEGER DEFAULT 0",
            "leg_geometry": "TEXT",
            "leg_seconds": "FLOAT",
            "leg_meters": "FLOAT",
            "leg_estimated": "BOOLEAN DEFAULT 0",
        },
        "place_status": {
            "pending_status": "VARCHAR",
            "pending_count": "INTEGER DEFAULT 0",
        },
        "user_list_item": {
            "visit_minutes": "INTEGER",
        },
    }
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    with engine.begin() as connection:
        for table, columns in additions.items():
            if table not in existing_tables:
                continue
            existing = {col["name"] for col in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def session_scope() -> Iterator[Session]:
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
