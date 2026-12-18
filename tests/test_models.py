from sqlalchemy import create_engine, inspect

from app.models import Base

EXPECTED_TABLES = {
    "district",
    "place",
    "user_list",
    "user_list_item",
    "alert_raw",
    "hazard_state",
    "place_status",
    "route_cache",
    "itinerary",
    "itinerary_stop",
    "itinerary_event",
    "http_cache",
}


def test_all_tables_created():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    assert set(inspect(engine).get_table_names()) == EXPECTED_TABLES
