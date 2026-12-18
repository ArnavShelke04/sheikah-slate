"""A4: data, risk, override, simulate and admin poll endpoints."""

from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import admin, places, risk
from app.config import Settings
from app.events import EventBus
from app.models import Base, HazardState, Itinerary, ItineraryStop, Place
from app.providers.osm_geocode import OpenMeteoGeocoder
from app.risk.districts import load_districts
from app.risk.rules import load_rules
from app.risk.store import RiskEngine

START = datetime(2026, 12, 21, 9, 0)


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


def _seed_places(session: Session) -> None:
    session.add_all(
        [
            Place(
                id=1,
                source="osm",
                name="Dehradun Museum",
                category="museum",
                lat=30.3403,
                lon=77.9954,
                district_code="49",
                elevation_m=650.0,
                visit_minutes=90,
                base_score=8.0,
            ),
            Place(
                id=2,
                source="osm",
                name="Shimla Ridge",
                category="viewpoint",
                lat=31.1048,
                lon=77.1734,
                district_code="23",
                elevation_m=2200.0,
                visit_minutes=30,
                base_score=7.0,
            ),
        ]
    )
    session.commit()


def _make_client(
    factory,
    *,
    mock_mode: bool = True,
    admin_token: str | None = "secret-token",
    bus: EventBus | None = None,
) -> tuple[TestClient, EventBus]:
    event_bus = bus or EventBus()
    index = load_districts()
    rules = load_rules()
    engine = RiskEngine(index, rules, event_bus=event_bus)
    settings = Settings(
        db_path=Settings().db_path,
        mock_mode=mock_mode,
        admin_token=admin_token,
    )

    app = FastAPI()
    app.include_router(places.router)
    app.include_router(risk.router)
    app.include_router(admin.router)

    def override_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[places.get_db] = override_db
    app.dependency_overrides[places.get_geocoder] = lambda: OpenMeteoGeocoder(mock_mode=True)
    app.dependency_overrides[risk.get_db] = override_db
    app.dependency_overrides[admin.get_db] = override_db
    app.dependency_overrides[risk.get_event_bus] = lambda: event_bus
    app.dependency_overrides[admin.get_settings_dep] = lambda: settings
    app.dependency_overrides[admin.get_risk_engine] = lambda: engine
    return TestClient(app), event_bus


def test_places_and_geocode_endpoints():
    """Rule A4: GET /places filters by bbox/category/min_score and GET /geocode returns results."""
    factory = _memory_factory()
    with factory() as session:
        _seed_places(session)

    client, _ = _make_client(factory)
    with client:
        all_resp = client.get("/places")
        assert all_resp.status_code == 200
        assert [p["id"] for p in all_resp.json()] == [1, 2]

        filtered = client.get("/places?bbox=30.0,77.5,30.6,78.5&category=museum&min_score=7.5")
        assert filtered.status_code == 200
        assert [p["name"] for p in filtered.json()] == ["Dehradun Museum"]
        assert filtered.json()[0]["status"] == "open"

        bad_bbox = client.get("/places?bbox=bad")
        assert bad_bbox.status_code == 422

        geo = client.get("/geocode?q=Dehradun")
        assert geo.status_code == 200
        assert geo.json()[0]["name"] == "Dehradun"
        assert geo.json()[0]["admin1"] == "Uttarakhand"


def test_simulate_requires_token_and_mock_mode_and_updates_risk_places_and_bus():
    """Rule A4: /simulate refuses missing/bad token, requires mock mode, changes /risk/places."""
    factory = _memory_factory()
    with factory() as session:
        _seed_places(session)
        itinerary = Itinerary(
            base_lat=30.3165,
            base_lon=78.0322,
            start_ts=START,
            end_ts=START + timedelta(days=1),
            pace="normal",
            version=1,
            status="active",
        )
        session.add(itinerary)
        session.flush()
        session.add(
            ItineraryStop(
                itinerary_id=itinerary.id,
                seq=0,
                place_id=1,
                arrive_ts=START + timedelta(hours=1),
                depart_ts=START + timedelta(hours=2),
            )
        )
        session.commit()

    sim_payload = {
        "district": "Dehradun",
        "hazard": "landslide",
        "level": 3,
        "valid_from": START.isoformat(),
        "valid_to": (START + timedelta(hours=6)).isoformat(),
        "reason": "Demo landslide alert",
    }

    live_client, _ = _make_client(factory, mock_mode=False, admin_token="secret-token")
    with live_client:
        assert live_client.post("/simulate", json=sim_payload).status_code == 401
        assert (
            live_client.post(
                "/simulate", json=sim_payload, headers={"X-Admin-Token": "secret-token"}
            ).status_code
            == 403
        )

    client, bus = _make_client(factory, mock_mode=True, admin_token="secret-token")
    queue = bus.subscribe()
    with client:
        assert client.post("/simulate", json=sim_payload).status_code == 401
        resp = client.post(
            "/simulate",
            json=sim_payload,
            headers={"X-Admin-Token": "secret-token"},
        )
        assert resp.status_code == 201
        event = queue.get_nowait()
        assert event.place_ids == [1]
        assert any("landslide" in r for r in event.reasons[1])

        at = (START + timedelta(hours=1)).isoformat()
        rp = client.get(f"/risk/places?at={at}")
        assert rp.status_code == 200
        by_id = {item["place_id"]: item for item in rp.json()}
        assert by_id[1]["status"] == "blocked"
        assert by_id[1]["level"] == 3
        assert by_id[2]["status"] == "open"

        districts_geo = client.get(f"/risk/districts?state=Uttarakhand&at={at}")
        assert districts_geo.status_code == 200
        features = districts_geo.json()["features"]
        assert len(features) == 13
        dehradun = next(f for f in features if f["properties"]["lgd_code"] == "49")
        assert dehradun["properties"]["level"] == 3
        assert dehradun["properties"]["status"] == "blocked"
        assert dehradun["properties"]["hazards"][0]["hazard"] == "landslide"


def test_overrides_force_blocked_and_force_open_and_publish_risk_changed():
    """Rule A4: POST /overrides changes risk_at (blocked and open) and publishes RiskChanged."""
    factory = _memory_factory()
    with factory() as session:
        _seed_places(session)
        session.add(
            HazardState(
                district_code="49",
                hazard="flood",
                level=3,
                source="alert",
                valid_from=START,
                valid_to=START + timedelta(hours=6),
                alert_id="A-1",
            )
        )
        session.commit()

    client, bus = _make_client(factory)
    queue = bus.subscribe()
    at = (START + timedelta(hours=2)).isoformat()
    with client:
        # Place 1 starts blocked due to district 49 level 3 alert.
        before = client.get(f"/risk/places?at={at}").json()
        assert {p["place_id"]: p["status"] for p in before} == {1: "blocked", 2: "open"}

        # Force place 1 open with level=0 override.
        open_override = client.post(
            "/overrides",
            json={
                "place_id": 1,
                "hazard": "other",
                "level": 0,
                "valid_from": START.isoformat(),
                "valid_to": (START + timedelta(hours=4)).isoformat(),
                "reason": "Road cleared locally",
            },
        )
        assert open_override.status_code == 201
        assert not queue.empty()
        after_open = client.get(f"/risk/places?at={at}").json()
        assert {p["place_id"]: p["status"] for p in after_open} == {1: "open", 2: "open"}

        # Force district 23 blocked with level=3 override.
        block_override = client.post(
            "/overrides",
            json={
                "district_code": "23",
                "hazard": "snow_blockage",
                "level": 3,
                "valid_from": START.isoformat(),
                "valid_to": (START + timedelta(hours=4)).isoformat(),
                "reason": "Snow closure",
            },
        )
        assert block_override.status_code == 201
        after_block = client.get(f"/risk/places?at={at}").json()
        assert {p["place_id"]: p["status"] for p in after_block} == {1: "open", 2: "blocked"}


def test_admin_poll_requires_token_and_runs_poller():
    """Rule A4: POST /admin/poll refuses without ADMIN_TOKEN and triggers poll when authorized."""
    factory = _memory_factory()
    with factory() as session:
        _seed_places(session)

    client, _ = _make_client(factory, mock_mode=True, admin_token="secret-token")
    called: list[str] = []

    class _FakePoller:
        async def poll_all(self):
            called.append("polled")
            return None

    client.app.dependency_overrides[admin.get_poller] = lambda: _FakePoller()
    with client:
        assert client.post("/admin/poll").status_code == 401
        resp = client.post("/admin/poll", headers={"X-Admin-Token": "secret-token"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
        assert called == ["polled"]
