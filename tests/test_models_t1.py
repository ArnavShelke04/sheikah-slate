"""T1: new meal/share tables exist without removing existing tables."""

from __future__ import annotations

from sqlalchemy import create_engine, inspect

from app.auth_db import AuthBase
from app.models import Base


def test_new_core_tables_created_with_existing_tables():
    """Spec T1: eatery and itinerary_meal are added beside the existing core tables."""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    assert set(inspect(engine).get_table_names()) == {
        "district",
        "place",
        "eatery",
        "user_list",
        "user_list_item",
        "alert_raw",
        "hazard_state",
        "place_status",
        "route_cache",
        "itinerary",
        "itinerary_stop",
        "itinerary_meal",
        "itinerary_event",
        "http_cache",
    }


def test_itinerary_share_table_created_in_auth_db():
    """Spec T1/T6: itinerary_share lives in the separate auth database."""
    engine = create_engine("sqlite://")
    AuthBase.metadata.create_all(engine)
    assert set(inspect(engine).get_table_names()) == {
        "user_account",
        "user_session",
        "itinerary_owner",
        "itinerary_share",
        "user_list_owner",
    }
