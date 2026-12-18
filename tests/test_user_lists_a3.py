"""A3: user lists API, CSV/JSON import and priority scoring boost."""

from __future__ import annotations

import json
from datetime import datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import user_lists
from app.models import Base, Place, UserList, UserListItem
from app.planner.candidates import select_candidates
from app.risk.rules import load_rules


def _memory_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    def factory() -> Session:
        return Session(engine)

    return factory


def _client(factory) -> TestClient:
    app = FastAPI()
    app.include_router(user_lists.router)

    def override_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[user_lists.get_db] = override_db
    return TestClient(app)


def _seed_two_equal_places(session: Session) -> tuple[Place, Place]:
    p1 = Place(
        id=1,
        source="osm",
        name="Unlisted Viewpoint",
        category="viewpoint",
        lat=30.3165,
        lon=78.0322,
        district_code="49",
        elevation_m=700.0,
        visit_minutes=30,
        base_score=6.0,
    )
    p2 = Place(
        id=2,
        source="osm",
        name="Listed Viewpoint",
        category="viewpoint",
        lat=30.3200,
        lon=78.0350,
        district_code="49",
        elevation_m=700.0,
        visit_minutes=30,
        base_score=6.0,
    )
    session.add_all([p1, p2])
    session.commit()
    return p1, p2


def test_user_lists_endpoints_create_add_item_and_boost_score():
    """Rule A3: listed place via POST /user-lists and /items gets higher score than unlisted."""
    factory = _memory_factory()
    with factory() as session:
        _seed_two_equal_places(session)

    with _client(factory) as client:
        create_resp = client.post("/user-lists", json={"name": "Must See"})
        assert create_resp.status_code == 201
        list_id = create_resp.json()["id"]

        item_resp = client.post(
            f"/user-lists/{list_id}/items",
            json={"place_id": 2, "priority": 2, "visit_minutes": 75},
        )
        assert item_resp.status_code == 201
        item_body = item_resp.json()
        assert item_body["list_id"] == list_id
        assert item_body["place_id"] == 2
        assert item_body["priority"] == 2
        assert item_body["visit_minutes"] == 75

        missing_resp = client.post(
            f"/user-lists/{list_id}/items",
            json={"place_id": 999, "priority": 1},
        )
        assert missing_resp.status_code == 404

    with factory() as session:
        raw_places = session.query(Place).order_by(Place.id).all()
        boosted = user_lists.apply_user_list_scores(session, raw_places)
        candidates = select_candidates(
            boosted,
            drive_seconds={1: 300.0, 2: 300.0},
            max_drive_seconds=3600.0,
            eval_times={1: [datetime(2026, 12, 21, 10, 0)], 2: [datetime(2026, 12, 21, 10, 0)]},
            hazards=[],
            rules=load_rules(),
        )

    assert [c.place.id for c in candidates] == [2, 1]
    assert candidates[0].score > candidates[1].score
    assert candidates[0].place.visit_minutes == 75


def test_import_user_list_supports_csv_and_json(tmp_path):
    """Rule A3: CSV and JSON import creates user_list, user_list_item and places."""
    factory = _memory_factory()
    csv_file = tmp_path / "trip.csv"
    csv_file.write_text(
        "name,category,lat,lon,priority,visit_minutes\n"
        "Robber's Cave,nature_reserve,30.3752,78.0637,3,90\n",
        encoding="utf-8",
    )
    json_file = tmp_path / "trip.json"
    json_file.write_text(
        json.dumps(
            [
                {
                    "name": "Sahastradhara",
                    "category": "waterfall",
                    "lat": 30.387,
                    "lon": 78.1325,
                    "priority": 1,
                    "visit_minutes": 50,
                }
            ]
        ),
        encoding="utf-8",
    )

    with factory() as session:
        ul_csv = user_lists.import_user_list(session, csv_file, list_name="CSV Picks")
        ul_json = user_lists.import_user_list(session, json_file, list_name="JSON Picks")
        assert session.query(UserList).count() == 2
        assert session.query(UserListItem).count() == 2
        csv_item = session.query(UserListItem).filter_by(list_id=ul_csv.id).one()
        json_item = session.query(UserListItem).filter_by(list_id=ul_json.id).one()
        assert csv_item.priority == 3
        assert csv_item.visit_minutes == 90
        assert json_item.priority == 1
        assert json_item.visit_minutes == 50
        p1 = session.get(Place, csv_item.place_id)
        assert p1 is not None and p1.district_code == "49"
