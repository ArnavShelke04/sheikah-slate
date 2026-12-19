"""A2: dated real OSM seed file and startup logging."""

from __future__ import annotations

import json
import logging
from collections import Counter

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.config import DATA_DIR, Settings
from app.main import create_app
from app.models import Base, Place
from scripts.seed_region import SEED_FILE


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


def _seed_payload() -> list[dict]:
    return [
        {
            "source": "osm",
            "osm_id": "node/7101",
            "name": "Seed One",
            "category": "museum",
            "lat": 30.32,
            "lon": 78.04,
            "district_code": "49",
            "elevation_m": 650.0,
            "opening_hours": "09:00-18:00",
            "visit_minutes": 60,
            "base_score": 7.0,
        },
        {
            "source": "osm",
            "osm_id": "node/7102",
            "name": "Seed Two",
            "category": "viewpoint",
            "lat": 30.35,
            "lon": 78.07,
            "district_code": "49",
            "elevation_m": 700.0,
            "opening_hours": "09:00-18:00",
            "visit_minutes": 30,
            "base_score": 7.0,
        },
    ]


class _FakeProviders:
    async def aclose(self) -> None:
        return None


async def _async_noop() -> None:
    return None


def _places(session) -> list[Place]:
    return session.query(Place).order_by(Place.id).all()


def test_seed_file_is_dated_committed_path():
    assert SEED_FILE == DATA_DIR / "seed" / "places_2026-12-18.json"
    assert SEED_FILE.exists()


def test_committed_seed_provenance_uses_real_osm_ids_and_marks_user_places():
    data = json.loads(SEED_FILE.read_text(encoding="utf-8"))
    sources = Counter(entry["source"] for entry in data)
    osm_ids = [entry["osm_id"] for entry in data if entry["source"] == "osm"]
    user_ids = [entry["osm_id"] for entry in data if entry["source"] == "user"]

    assert len(data) == 300
    assert sources == {"osm": 298, "user": 2}
    assert all(osm_id and osm_id.split("/")[0] in {"node", "way", "relation"} for osm_id in osm_ids)
    assert all(not osm_id.startswith("seed/") for osm_id in osm_ids)
    assert user_ids == [None, None]


def test_committed_seed_has_required_metadata_for_all_25_districts():
    data = json.loads(SEED_FILE.read_text(encoding="utf-8"))
    districts = {entry["district_code"] for entry in data}

    assert len(districts) == 25
    expected = [
        str(code)
        for code in [15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26]
        + [45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57]
    ]
    assert sorted(districts) == expected
    assert all(entry["district_code"] for entry in data)
    assert all(entry["elevation_m"] is not None for entry in data)
    assert all(entry["base_score"] > 0 for entry in data)
    assert all(entry["opening_hours"] for entry in data)


def test_startup_auto_seed_logs_loaded_file_and_place_count(monkeypatch, tmp_path, caplog):
    data_dir = tmp_path / "data"
    seed_dir = data_dir / "seed"
    seed_dir.mkdir(parents=True)
    seed_path = seed_dir / SEED_FILE.name
    seed_path.write_text(json.dumps(_seed_payload()), encoding="utf-8")
    factory = _memory_factory()
    settings = Settings(db_path=tmp_path / "test.db", mock_mode=True, poll_on_startup=False)
    providers = _FakeProviders()
    routing = object()
    monkeypatch.setattr("app.main.DATA_DIR", data_dir)
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    monkeypatch.setattr("app.main.init_db", lambda: None)
    monkeypatch.setattr("app.main.get_session_factory", lambda: factory)
    monkeypatch.setattr("app.main.build_providers", lambda _settings: providers)
    monkeypatch.setattr("app.main.build_routing_provider", lambda _settings: routing)
    monkeypatch.setattr("app.planner.replanner.start_default_replanner", _async_noop)
    monkeypatch.setattr("app.planner.replanner.stop_default_replanner", _async_noop)
    caplog.set_level(logging.INFO, logger="app.main")

    app = create_app()
    with TestClient(app):
        pass
    messages = [record.getMessage() for record in caplog.records if record.name == "app.main"]
    with factory() as session:
        names = [place.name for place in _places(session)]

    assert f"Loaded 2 seed places from {seed_path}" in messages
    assert names == ["Seed One", "Seed Two"]
