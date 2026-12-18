"""Strict spec replacements for weak A8 deploy and E2E tests."""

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


def _compose_services() -> dict:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    return compose["services"]


def _ci_config() -> dict:
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    return ci


def _ci_on() -> dict:
    ci = _ci_config()
    return ci.get("on", ci.get(True))


def _ci_steps() -> list[dict]:
    return _ci_config()["jobs"]["test"]["steps"]


def _ci_checkout_step() -> dict:
    return next(
        step for step in _ci_steps() if str(step.get("uses", "")).startswith("actions/checkout")
    )


def _ci_frozen_guard_step() -> dict:
    return next(step for step in _ci_steps() if "check_tests_frozen.sh" in str(step.get("run", "")))


def _env_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key, value = stripped.split("=", 1)
            values[key] = value
    return values


def test_compose_services_restart_policies_are_exact():
    """Rule A8: compose defines app, valhalla and proxy, all with unless-stopped restart."""
    services = _compose_services()

    assert set(services) == {"app", "valhalla", "proxy"}
    assert {name: service["restart"] for name, service in services.items()} == {
        "app": "unless-stopped",
        "valhalla": "unless-stopped",
        "proxy": "unless-stopped",
    }


def test_compose_proxy_publishes_exact_ports():
    """Rule A8: Caddy proxy publishes exactly HTTP 80 and HTTPS 443."""
    services = _compose_services()

    assert services["proxy"]["ports"] == ["80:80", "443:443"]


def test_caddyfile_uses_exact_domain_default_reverse_proxy_and_sse_flush():
    """Rule A8: Caddyfile uses parameterized domain, app:8000 and flush_interval -1."""
    lines = (ROOT / "deploy" / "Caddyfile").read_text(encoding="utf-8").splitlines()

    assert lines == [
        "{$DOMAIN:example.com} {",
        "\tencode zstd gzip",
        "\treverse_proxy app:8000 {",
        "\t\tflush_interval -1",
        "\t}",
        "}",
    ]


def test_env_example_has_exact_domain_value():
    """Rule A8: .env.example sets DOMAIN to example.com."""
    values = _env_values(ROOT / ".env.example")

    assert values["DOMAIN"] == "example.com"


def test_ci_push_trigger_is_exactly_main_and_pull_request():
    """Rule A8: CI triggers on pushes to main and on pull requests."""
    on_cfg = _ci_on()

    assert set(on_cfg) == {"push", "pull_request"}
    assert on_cfg["push"] == {"branches": ["main"]}


def test_ci_checkout_fetches_full_history():
    """Rule A8: CI checkout uses actions/checkout@v4 with fetch-depth 0."""
    assert _ci_checkout_step() == {
        "uses": "actions/checkout@v4",
        "with": {"fetch-depth": 0},
    }


def test_ci_frozen_guard_step_uses_exact_script_and_pr_base_ref():
    """Rule A8: CI runs check_tests_frozen.sh against origin/${{ github.base_ref }}."""
    assert _ci_frozen_guard_step() == {
        "name": "Enforce frozen tests on pull requests",
        "if": "github.event_name == 'pull_request'",
        "run": 'bash scripts/check_tests_frozen.sh "origin/${{ github.base_ref }}"',
    }


def _override_dependencies(app, factory, settings, risk_engine, bus) -> None:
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


def _run_mock_e2e(monkeypatch) -> dict:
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
    _override_dependencies(app, factory, settings, risk_engine, bus)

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
        plan = plan_resp.json()
        queue = bus.subscribe()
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
        event = queue.get_nowait()
        asyncio.run(replanner.handle_event(event))
        updated = client.get(f"/itineraries/{plan['id']}").json()
        events = client.get(f"/itineraries/{plan['id']}/events").json()
    with factory() as session:
        row = session.get(Itinerary, plan["id"])
        row_state = (row.version, row.routing_provider, row.routing_estimated)
    return {
        "plan_status": plan_resp.status_code,
        "plan_version": plan["version"],
        "plan_stops": plan["stops"],
        "plan_not_included": plan["not_included"],
        "sim_status": sim_resp.status_code,
        "sim_body": sim_resp.json(),
        "updated_version": updated["version"],
        "updated_stops": updated["stops"],
        "updated_not_included": updated["not_included"],
        "events": events,
        "row_state": row_state,
    }


def test_e2e_mock_mode_plan_simulate_replan_is_exact(monkeypatch):
    """Rule E2E: plan, simulate Dehradun landslide, replan version 2 without place 1."""
    result = _run_mock_e2e(monkeypatch)

    assert result["plan_status"] == 201
    assert result["plan_version"] == 1
    assert [stop["place_id"] for stop in result["plan_stops"]] == [2, 3, 1]
    assert result["plan_not_included"] == []
    assert result["sim_status"] == 201
    assert result["sim_body"] == {
        "status": "ok",
        "district_code": "49",
        "district": "Dehradun",
        "hazard": "landslide",
        "level": 3,
        "published": True,
        "changed_place_ids": [1],
    }
    assert result["updated_version"] == 2
    assert [stop["place_id"] for stop in result["updated_stops"]] == [2, 3]
    assert result["updated_not_included"][0]["place_id"] == 1
    assert "landslide" in result["updated_not_included"][0]["reason"]
    assert result["updated_not_included"][0]["reason"].startswith("landslide severe level 3")
    assert len(result["events"]) == 2
    assert result["events"][1]["trigger"] == "risk"
    assert result["events"][1]["before"]["version"] == 1
    assert result["events"][1]["after"]["version"] == 2
    assert "landslide" in result["events"][1]["reason"]
    assert "Dehradun Museum" in result["events"][1]["reason"]
    assert result["row_state"] == (2, "estimated", True)
