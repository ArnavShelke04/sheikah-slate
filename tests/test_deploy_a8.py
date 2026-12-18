"""A8: deployment config, Caddy proxy, CI frozen-tests guard and mock-mode E2E flow."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path

import yaml
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import admin, itineraries, places, risk, stream
from app.config import Settings
from app.events import EventBus
from app.main import create_app
from app.models import Base, Itinerary, Place
from app.planner.notifications import PlanEventHub
from app.planner.replanner import Replanner
from app.providers.routing_estimated import EstimatedRoutingProvider
from app.risk.districts import load_districts
from app.risk.rules import load_rules
from app.risk.store import RiskEngine

ROOT = Path(__file__).resolve().parents[1]


def test_user_data_has_repo_branch_ssm_chmod600_and_compose():
    """Rule A8: deploy/user_data.sh sets real REPO_URL, main branch, chmod 600 .env and up."""
    script = (ROOT / "deploy" / "user_data.sh").read_text(encoding="utf-8")
    assert "https://github.com/ArnavShelke04/sheikah-slate.git" in script
    assert 'BRANCH="${BRANCH:-main}"' in script
    assert "chmod 600" in script
    assert "docker compose up -d --build" in script


def test_compose_has_app_valhalla_proxy_restart_and_env_example_has_domain():
    """Rule A8: compose has app/valhalla/proxy with restart; .env.example has DOMAIN."""
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert set(services) == {"app", "valhalla", "proxy"}
    assert all(svc.get("restart") == "unless-stopped" for svc in services.values())
    assert "80:80" in services["proxy"]["ports"]
    assert "443:443" in services["proxy"]["ports"]

    caddyfile = (ROOT / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    assert "{$DOMAIN:" in caddyfile
    assert "reverse_proxy app:8000" in caddyfile
    assert "flush_interval -1" in caddyfile

    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "DOMAIN=example.com" in env_example


def test_ci_workflow_runs_on_main_and_checks_frozen_tests():
    """Rule A8 / Test policy: CI runs on main + pull_request with fetch-depth 0 and guard."""
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    on_cfg = ci.get("on", ci.get(True))
    assert "main" in on_cfg["push"]["branches"]
    assert "pull_request" in on_cfg
    steps = ci["jobs"]["test"]["steps"]
    checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout"))
    assert checkout["with"]["fetch-depth"] == 0
    assert any("check_tests_frozen.sh" in str(s.get("run", "")) for s in steps)


def test_end_to_end_mock_mode_plan_simulate_replan_with_reason(monkeypatch):
    """Rule E2E: plan in mock mode, POST /simulate on stop district, get version 2 with reason."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    def factory() -> Session:
        return Session(engine)

    with factory() as session:
        session.add_all(
            [
                Place(
                    id=1,
                    source="osm",
                    name="Dehradun Museum",
                    category="museum",
                    lat=30.325,
                    lon=78.040,
                    district_code="49",
                    elevation_m=640.0,
                    opening_hours="09:00-18:00",
                    visit_minutes=45,
                    base_score=9.0,
                ),
                Place(
                    id=2,
                    source="osm",
                    name="Haridwar Ghat",
                    category="temple",
                    lat=29.956,
                    lon=78.170,
                    district_code="50",
                    elevation_m=314.0,
                    opening_hours="06:00-20:00",
                    visit_minutes=45,
                    base_score=8.0,
                ),
                Place(
                    id=3,
                    source="osm",
                    name="Rishikesh View",
                    category="viewpoint",
                    lat=30.103,
                    lon=78.293,
                    district_code="55",
                    elevation_m=370.0,
                    opening_hours="08:00-18:00",
                    visit_minutes=45,
                    base_score=7.5,
                ),
            ]
        )
        session.commit()

    bus = EventBus()
    hub = PlanEventHub()
    rules = load_rules()
    index = load_districts()
    risk_engine = RiskEngine(index, rules, event_bus=bus)
    settings = Settings(
        db_path=Settings().db_path,
        mock_mode=True,
        admin_token="demo-secret",
        poll_on_startup=False,
    )
    replanner = Replanner(
        factory,
        clock=lambda: datetime(2026, 12, 21, 8, 0),
        bus=bus,
        hub=hub,
        routing=EstimatedRoutingProvider(),
        rules=rules,
        debounce_seconds=0.0,
        min_interval_seconds=0.0,
        solver_time_limit_seconds=1.0,
    )

    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    monkeypatch.setattr("app.api.health.get_settings", lambda: settings)
    app = create_app()

    def override_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    for mod in (itineraries, stream, places, risk, admin):
        if hasattr(mod, "get_db"):
            app.dependency_overrides[mod.get_db] = override_db
    app.dependency_overrides[itineraries.get_routing] = lambda: EstimatedRoutingProvider()
    app.dependency_overrides[admin.get_settings_dep] = lambda: settings
    app.dependency_overrides[admin.get_risk_engine] = lambda: risk_engine
    app.dependency_overrides[risk.get_event_bus] = lambda: bus

    start = datetime(2026, 12, 21, 9, 0)
    end = start + timedelta(hours=10)
    with TestClient(app) as client:
        plan_resp = client.post(
            "/itineraries",
            json={
                "base_lat": 30.3165,
                "base_lon": 78.0322,
                "start_ts": start.isoformat(),
                "end_ts": end.isoformat(),
                "interests": ["museum", "temple", "viewpoint"],
                "pace": "normal",
                "must_visit_ids": [],
                "max_daily_drive_seconds": 28800,
                "daily_start": "09:00",
                "daily_end": "19:00",
            },
        )
        assert plan_resp.status_code == 201
        plan = plan_resp.json()
        assert plan["version"] == 1
        assert len(plan["stops"]) >= 1

        q = bus.subscribe()
        sim_resp = client.post(
            "/simulate",
            headers={"X-Admin-Token": "demo-secret"},
            json={
                "district": "Dehradun",
                "hazard": "landslide",
                "level": 3,
                "valid_from": start.isoformat(),
                "valid_to": end.isoformat(),
                "reason": "Demo highway landslide",
            },
        )
        assert sim_resp.status_code == 201

        event = q.get_nowait()
        asyncio.run(replanner.handle_event(event))

        updated = client.get(f"/itineraries/{plan['id']}").json()
        events = client.get(f"/itineraries/{plan['id']}/events").json()

    assert updated["version"] == 2
    assert all(stop["place_id"] != 1 for stop in updated["stops"])
    assert any("landslide" in (e.get("reason") or "").lower() for e in events)
    with factory() as session:
        row = session.get(Itinerary, plan["id"])
        assert row is not None and row.version == 2
