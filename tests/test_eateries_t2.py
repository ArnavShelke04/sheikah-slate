"""T2: eatery seed loader idempotency and /eateries search."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import eateries
from app.config import DATA_DIR
from app.models import Eatery
from tests.b_support import memory_factory

DEMO = DATA_DIR / "demo_eateries.json"


def _client(sf):
    app = FastAPI()
    app.include_router(eateries.router)

    def override_db():
        session = sf()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[eateries.get_db] = override_db
    return TestClient(app)


def test_eateries_seed_demo_twice_without_duplicates_and_with_district_codes():
    """Spec T2: demo seed loads 20 rows, skips duplicates and fills district codes."""
    sf = memory_factory()
    with sf() as session:
        first = eateries.seed_eateries_from_file(session, DEMO)
        second = eateries.seed_eateries_from_file(session, DEMO)
        total = session.query(Eatery).count()
        missing_district = (
            session.query(Eatery).filter(Eatery.district_code.is_(None)).count()
        )
        sample = session.query(Eatery).filter_by(osm_id="node/9001").one()

    assert first == 20
    assert second == 0
    assert total == 20
    assert missing_district == 0
    assert sample.name == "Dehradun Doon Veg Kitchen"
    assert sample.district_code == "49"
    assert sample.opening_hours == "09:00-22:00"


def test_eateries_endpoint_filters_diet_and_sorts_by_distance():
    """Spec T2: /eateries?lat&lon&radius&diet returns exact Dehradun veg set sorted."""
    sf = memory_factory()
    with sf() as session:
        eateries.seed_eateries_from_file(session, DEMO)
    with _client(sf) as client:
        response = client.get(
            "/eateries",
            params={
                "lat": 30.3165,
                "lon": 78.0322,
                "radius_km": 5,
                "diet": "veg",
            },
        )

    assert response.status_code == 200
    rows = response.json()
    assert [row["name"] for row in rows] == [
        "Paltan Bazaar Thali House",
        "Dehradun Doon Veg Kitchen",
        "Doon Valley Cafe",
    ]
    assert [row["diet_veg"] for row in rows] == ["yes", "only", "unknown"]
    assert rows[0]["distance_km"] <= rows[1]["distance_km"] <= rows[2]["distance_km"]


def test_eateries_endpoint_searches_names_and_rejects_bad_diet():
    """Spec T2: q filters local names and unknown diet gives 422."""
    sf = memory_factory()
    with sf() as session:
        eateries.seed_eateries_from_file(session, DEMO)
    with _client(sf) as client:
        search = client.get("/eateries", params={"q": "veg kitchen"})
        bad = client.get("/eateries", params={"diet": "jain"})

    assert search.status_code == 200
    assert [row["name"] for row in search.json()] == ["Dehradun Doon Veg Kitchen"]
    assert bad.status_code == 422
