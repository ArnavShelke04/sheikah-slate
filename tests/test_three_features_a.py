"""Comprehensive tests for Lunch Break/Snacks, Dynamic Replanner, and Shareable View-Only Links."""

from __future__ import annotations

import asyncio
from datetime import datetime

from fastapi.testclient import TestClient

import app.db as db_mod
import app.planner.replanner as replanner_mod
from app.api.itineraries import get_routing
from app.auth_db import init_auth_db, reset_auth_db
from app.config import get_settings
from app.db import get_session_factory, init_db
from app.main import app
from app.models import District, Place
from app.planner.notifications import hub
from app.planner.replanner import Replanner
from app.providers.base import RouteLeg
from app.risk.districts import get_district_index, store_districts
from app.risk.rules import load_rules


class _ConstantRouting:
    estimated = True

    def __init__(self, seconds: float = 600.0, meters: float = 5000.0) -> None:
        self.seconds = seconds
        self.meters = meters

    async def matrix(self, points, avoid_polygons=None):
        n = len(points)
        return [[0.0 if i == j else self.seconds for j in range(n)] for i in range(n)]

    async def route(self, points, avoid_polygons=None):
        legs = []
        for a, b in zip(points, points[1:], strict=False):
            legs.append(
                RouteLeg(
                    seconds=self.seconds,
                    meters=self.meters,
                    geometry=f'{{"type":"LineString","coordinates":[[{a[1]},{a[0]}],[{b[1]},{b[0]}]]}}',
                    estimated=True,
                )
            )
        return legs


def _setup_places_and_districts() -> None:
    init_db()
    with get_session_factory()() as s:
        store_districts(s, get_district_index())
        if s.query(Place).count() == 0:
            s.add_all(
                [
                    Place(
                        source="osm",
                        name="Robbers Cave",
                        category="viewpoint",
                        lat=30.3752,
                        lon=78.0637,
                        district_code="49",
                        elevation_m=700.0,
                        opening_hours="09:00-18:00",
                        visit_minutes=60,
                        base_score=8.5,
                    ),
                    Place(
                        source="osm",
                        name="Mindrolling Monastery",
                        category="temple",
                        lat=30.2612,
                        lon=78.0114,
                        district_code="49",
                        elevation_m=640.0,
                        opening_hours="09:00-18:00",
                        visit_minutes=60,
                        base_score=8.0,
                    ),
                    Place(
                        source="osm",
                        name="Rishikesh Ghat",
                        category="temple",
                        lat=30.1033,
                        lon=78.2948,
                        district_code="49",
                        elevation_m=370.0,
                        opening_hours="08:00-20:00",
                        visit_minutes=60,
                        base_score=7.5,
                    ),
                ]
            )
            s.commit()


def _enter_isolated_dbs(tmp_path, monkeypatch, **env_vars):
    prev_engine = db_mod._engine
    prev_factory = db_mod._session_factory
    prev_replanner = replanner_mod._default_replanner
    monkeypatch.setenv("DB_PATH", str(tmp_path / "tourism.db"))
    monkeypatch.setenv("AUTH_DB_PATH", str(tmp_path / "auth.db"))
    for key, val in env_vars.items():
        monkeypatch.setenv(key, val)
    get_settings.cache_clear()
    db_mod._engine = None
    db_mod._session_factory = None
    replanner_mod._default_replanner = None
    reset_auth_db()
    init_auth_db()
    _setup_places_and_districts()
    return prev_engine, prev_factory, prev_replanner


def _exit_isolated_dbs(monkeypatch, saved, **env_keys):
    prev_engine, prev_factory, prev_replanner = saved
    app.dependency_overrides.clear()
    if db_mod._engine is not None:
        db_mod._engine.dispose()
    db_mod._engine = prev_engine
    db_mod._session_factory = prev_factory
    replanner_mod._default_replanner = prev_replanner
    reset_auth_db()
    for key in ("DB_PATH", "AUTH_DB_PATH", *env_keys.keys()):
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()


def test_lunch_break_allocation_and_snack_warning_cases(tmp_path, monkeypatch):
    saved = _enter_isolated_dbs(tmp_path, monkeypatch, REQUIRE_AUTH="false")
    app.dependency_overrides[get_routing] = lambda: _ConstantRouting(seconds=600.0)
    try:
        c = TestClient(app)

        # 1. Standard 2-day 09:00-19:00 itinerary: lunch scheduled each day without overlap.
        std = c.post(
            "/itineraries",
            json={
                "base_lat": 30.3165,
                "base_lon": 78.0322,
                "start_ts": "2026-12-21T09:00:00",
                "end_ts": "2026-12-22T19:00:00",
                "interests": ["viewpoint", "temple"],
                "pace": "normal",
                "must_visit_ids": [],
                "max_daily_drive_seconds": 28800,
                "daily_start": "09:00",
                "daily_end": "19:00",
            },
        )
        assert std.status_code == 201, std.text
        std_body = std.json()
        assert std_body["notices"] == []
        assert len(std_body["lunch_breaks"]) == 2
        for lb in std_body["lunch_breaks"]:
            assert lb["allocated"] is True
            assert lb["warning"] is None
            l_start = datetime.fromisoformat(lb["start_ts"])
            l_end = datetime.fromisoformat(lb["end_ts"])
            assert l_end - l_start == (datetime(2026, 1, 1, 13, 0) - datetime(2026, 1, 1, 12, 0))
            day_stops = [s for s in std_body["stops"] if s["day_index"] == lb["day_index"]]
            for stop in day_stops:
                s_arr = datetime.fromisoformat(stop["arrive_ts"])
                s_dep = datetime.fromisoformat(stop["depart_ts"])
                assert s_dep <= l_start or s_arr >= l_end

        # 2. Tight midday itinerary where lunch cannot fit -> carry snacks warning emitted.
        tight = c.post(
            "/itineraries",
            json={
                "base_lat": 30.3165,
                "base_lon": 78.0322,
                "start_ts": "2026-12-21T12:30:00",
                "end_ts": "2026-12-21T13:15:00",
                "interests": ["viewpoint"],
                "pace": "packed",
                "must_visit_ids": [],
                "max_daily_drive_seconds": 28800,
                "daily_start": "12:00",
                "daily_end": "19:00",
            },
        )
        assert tight.status_code == 201
        tight_body = tight.json()
        assert tight_body["lunch_breaks"][0]["allocated"] is False
        assert "carry snacks" in (tight_body["lunch_breaks"][0]["warning"] or "").lower()
        assert any("carry snacks" in n.lower() for n in tight_body["notices"])

        # 3. Multi-day partial: Day 1 starts 13:30 with daily_end 14:15 (no 60m lunch fits),
        #    while Day 2 starts 09:00 -> Day 1 warns carry snacks, Day 2 fits 12:00-13:00.
        mixed = c.post(
            "/itineraries",
            json={
                "base_lat": 30.3165,
                "base_lon": 78.0322,
                "start_ts": "2026-12-21T13:30:00",
                "end_ts": "2026-12-22T14:15:00",
                "interests": ["viewpoint"],
                "pace": "normal",
                "must_visit_ids": [],
                "max_daily_drive_seconds": 28800,
                "daily_start": "09:00",
                "daily_end": "14:15",
            },
        )
        assert mixed.status_code == 201
        mixed_body = mixed.json()
        assert len(mixed_body["lunch_breaks"]) == 2
        assert mixed_body["lunch_breaks"][0]["allocated"] is False
        assert "carry snacks" in mixed_body["lunch_breaks"][0]["warning"].lower()
        assert mixed_body["lunch_breaks"][1]["allocated"] is True
        assert mixed_body["lunch_breaks"][1]["warning"] is None
        assert len(mixed_body["notices"]) == 1

        # 4. Trip completely outside lunch hours (15:00-18:30): no false snack warning.
        late = c.post(
            "/itineraries",
            json={
                "base_lat": 30.3165,
                "base_lon": 78.0322,
                "start_ts": "2026-12-21T15:00:00",
                "end_ts": "2026-12-21T18:30:00",
                "interests": ["viewpoint"],
                "pace": "normal",
                "must_visit_ids": [],
                "max_daily_drive_seconds": 28800,
                "daily_start": "15:00",
                "daily_end": "18:30",
            },
        )
        assert late.status_code == 201
        late_body = late.json()
        assert late_body["lunch_breaks"][0]["allocated"] is False
        assert late_body["lunch_breaks"][0]["warning"] is None
        assert late_body["notices"] == []

        # 5. Long midday travel leg spanning 10:30-14:15 inside 09:00-19:00 -> carry snacks.
        from app.planner.hours import load_time_rules
        from app.planner.optimizer import PlanRequest
        from app.planner.service import _compute_lunch_breaks

        long_drive_req = PlanRequest(
            base_lat=30.3165,
            base_lon=78.0322,
            start_ts=datetime(2026, 12, 21, 9, 0),
            end_ts=datetime(2026, 12, 21, 19, 0),
            interests=("viewpoint",),
            pace="normal",
            daily_start="09:00",
            daily_end="19:00",
        )
        stops_busy = [
            {
                "day_index": 0,
                "seq": 0,
                "arrive_ts": datetime(2026, 12, 21, 9, 30),
                "depart_ts": datetime(2026, 12, 21, 10, 30),
            },
            {
                "day_index": 0,
                "seq": 1,
                "arrive_ts": datetime(2026, 12, 21, 14, 15),
                "depart_ts": datetime(2026, 12, 21, 15, 0),
            },
        ]
        legs_busy = [
            {"day_index": 0, "seconds": 1800.0},
            {"day_index": 0, "seconds": 12600.0},  # 3.5h leg through midday 10:30-14:15
            {"day_index": 0, "seconds": 1800.0},
        ]
        breaks, warns = _compute_lunch_breaks(
            long_drive_req, stops_busy, legs_busy, load_time_rules()
        )
        assert breaks[0]["allocated"] is False
        assert "carry snacks" in (breaks[0]["warning"] or "").lower()
        assert len(warns) == 1
    finally:
        _exit_isolated_dbs(monkeypatch, saved, REQUIRE_AUTH="false")


def test_dynamic_replanner_on_hazard_escalation_and_no_safe_plan(tmp_path, monkeypatch):
    saved = _enter_isolated_dbs(
        tmp_path,
        monkeypatch,
        REQUIRE_AUTH="false",
        MOCK_MODE="true",
        ADMIN_TOKEN="test-admin-token",
    )

    routing = _ConstantRouting(seconds=600.0)
    app.dependency_overrides[get_routing] = lambda: routing
    try:
        with TestClient(app) as c:
            # Create itinerary across Dehradun places
            created = c.post(
                "/itineraries",
                json={
                    "base_lat": 30.3165,
                    "base_lon": 78.0322,
                    "start_ts": "2026-12-21T09:00:00",
                    "end_ts": "2026-12-21T19:00:00",
                    "interests": ["viewpoint", "temple"],
                    "pace": "normal",
                    "must_visit_ids": [],
                    "max_daily_drive_seconds": 28800,
                    "daily_start": "09:00",
                    "daily_end": "19:00",
                },
            )
            assert created.status_code == 201
            plan = created.json()
            itin_id = plan["id"]
            assert plan["version"] == 1
            assert len(plan["stops"]) >= 1

            # Create share link before replan to confirm Test 3 live reload after Test 2
            share = c.post(f"/itineraries/{itin_id}/share")
            assert share.status_code == 200
            share_token = share.json()["share_token"]

            # Subscribe to SSE hub to capture emitted events cleanly
            queue = hub.subscribe(itin_id)
            try:
                # Escalate hazard on first stop via polygon override -> triggers replacement/update
                first_stop = plan["stops"][0]
                ov = c.post(
                    "/overrides",
                    json={
                        "place_id": first_stop["place_id"],
                        "hazard": "landslide",
                        "level": 3,
                        "valid_from": "2026-12-21T08:00:00",
                        "valid_to": "2026-12-21T20:00:00",
                        "reason": "local landslide near stop",
                    },
                )
                assert ov.status_code == 201, ov.text

                # Background replanner reacts to RiskChanged; fall back to replan_now if needed.
                deadline = datetime.now().timestamp() + 3.0
                while datetime.now().timestamp() < deadline:
                    if c.get(f"/itineraries/{itin_id}").json()["version"] >= 2:
                        break
                    asyncio.run(asyncio.sleep(0.05))
                mid_plan = c.get(f"/itineraries/{itin_id}").json()
                if mid_plan["version"] == 1:
                    replanner = Replanner(
                        get_session_factory(),
                        hub=hub,
                        routing=routing,
                        rules=load_rules(),
                        clock=lambda: datetime(2026, 12, 21, 8, 30),
                    )
                    with get_session_factory()() as s:
                        asyncio.run(
                            replanner.replan_now(
                                s,
                                itin_id,
                                now=datetime(2026, 12, 21, 8, 30),
                                trigger="risk",
                            )
                        )
                    mid_plan = c.get(f"/itineraries/{itin_id}").json()
                assert mid_plan["version"] >= 2
                assert first_stop["place_id"] not in [s["place_id"] for s in mid_plan["stops"]]
                prev_ver = mid_plan["version"]

                # Now escalate entire Dehradun district to level 3 hazard -> no_safe_plan
                with get_session_factory()() as s:
                    dist_name = s.query(District).filter_by(lgd_code="49").one().name
                sim = c.post(
                    "/simulate",
                    headers={"X-Admin-Token": "test-admin-token"},
                    json={
                        "district": dist_name,
                        "hazard": "landslide",
                        "level": 3,
                        "valid_from": "2026-12-21T08:00:00",
                        "valid_to": "2026-12-21T20:00:00",
                    },
                )
                assert sim.status_code == 201, sim.text

                deadline = datetime.now().timestamp() + 3.0
                while datetime.now().timestamp() < deadline:
                    if c.get(f"/itineraries/{itin_id}").json()["version"] > prev_ver:
                        break
                    asyncio.run(asyncio.sleep(0.05))
                if c.get(f"/itineraries/{itin_id}").json()["version"] == prev_ver:
                    replanner = Replanner(
                        get_session_factory(),
                        hub=hub,
                        routing=routing,
                        rules=load_rules(),
                        clock=lambda: datetime(2026, 12, 21, 8, 31),
                    )
                    with get_session_factory()() as s:
                        asyncio.run(
                            replanner.replan_now(
                                s,
                                itin_id,
                                now=datetime(2026, 12, 21, 8, 31),
                                trigger="risk",
                            )
                        )

                events = c.get(f"/itineraries/{itin_id}/events").json()
                assert len(events) >= 3
                assert events[-1]["trigger"] in {"risk", "no_safe_plan"}

                updated = c.get(f"/itineraries/{itin_id}").json()
                assert updated["version"] > prev_ver
                assert updated["stops"] == []

                # Share link also reflects updated version immediately
                shared_after = c.get(f"/itineraries/shared/{share_token}").json()
                assert shared_after["version"] == updated["version"]
                assert shared_after["stops"] == []

                emitted = []
                while not queue.empty():
                    emitted.append(queue.get_nowait())
                event_names = {item["event"] for item in emitted}
                assert "plan_updated" in event_names or "risk_changed" in event_names
                assert "no_safe_plan" in event_names
            finally:
                hub.unsubscribe(itin_id, queue)
    finally:
        _exit_isolated_dbs(
            monkeypatch,
            saved,
            REQUIRE_AUTH="false",
            MOCK_MODE="true",
            ADMIN_TOKEN="test-admin-token",
        )


def test_shareable_view_only_links_auth_and_security(tmp_path, monkeypatch):
    saved = _enter_isolated_dbs(
        tmp_path,
        monkeypatch,
        REQUIRE_AUTH="true",
        ADMIN_TOKEN="top-secret-admin",
    )
    app.dependency_overrides[get_routing] = lambda: _ConstantRouting(seconds=600.0)
    try:
        owner_client = TestClient(app)
        reg = owner_client.post(
            "/auth/register",
            json={"email": "owner@share.com", "name": "Owner", "password": "password123"},
        )
        assert reg.status_code == 201
        owner_hdr = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        created = owner_client.post(
            "/itineraries",
            headers=owner_hdr,
            json={
                "base_lat": 30.3165,
                "base_lon": 78.0322,
                "start_ts": "2026-12-21T09:00:00",
                "end_ts": "2026-12-21T19:00:00",
                "interests": ["viewpoint"],
                "pace": "normal",
                "must_visit_ids": [],
                "max_daily_drive_seconds": 28800,
                "daily_start": "09:00",
                "daily_end": "19:00",
            },
        )
        assert created.status_code == 201
        itin_id = created.json()["id"]

        # Unauthenticated cannot generate share link; other user gets 403
        anon = TestClient(app)
        assert anon.post(f"/itineraries/{itin_id}/share").status_code == 401

        other = TestClient(app)
        other_reg = other.post(
            "/auth/register",
            json={"email": "other@share.com", "name": "Other", "password": "password123"},
        )
        other_hdr = {"Authorization": f"Bearer {other_reg.json()['access_token']}"}
        assert other.post(f"/itineraries/{itin_id}/share", headers=other_hdr).status_code == 403

        # Owner generates share link idempotently
        s1 = owner_client.post(f"/itineraries/{itin_id}/share", headers=owner_hdr)
        s2 = owner_client.post(f"/itineraries/{itin_id}/share", headers=owner_hdr)
        assert s1.status_code == 200
        assert s1.json()["share_token"] == s2.json()["share_token"]
        token = s1.json()["share_token"]
        assert "top-secret-admin" not in s1.json()["share_url"]

        # Fresh unauthenticated client can read shared itinerary even with REQUIRE_AUTH=true
        shared_resp = anon.get(f"/itineraries/shared/{token}")
        assert shared_resp.status_code == 200
        shared_body = shared_resp.json()
        assert shared_body["id"] == itin_id
        assert len(shared_body["lunch_breaks"]) == 1
        assert "top-secret-admin" not in shared_resp.text
        assert "owner@share.com" not in shared_resp.text

        # Viewers cannot mutate owner's itinerary or use mutating methods on share URL
        assert anon.post(f"/itineraries/{itin_id}/replan").status_code == 401
        assert (
            anon.post(
                f"/itineraries/{itin_id}/progress",
                json={"lat": 30.3, "lon": 78.0, "ts": "2026-12-21T10:00:00"},
            ).status_code
            == 401
        )
        assert anon.delete(f"/itineraries/shared/{token}").status_code == 405
        assert anon.post(f"/itineraries/shared/{token}").status_code == 405

        # Invalid share token cleanly returns 404 without leaking
        assert anon.get("/itineraries/shared/nonexistent-token-xyz").status_code == 404
    finally:
        _exit_isolated_dbs(
            monkeypatch,
            saved,
            REQUIRE_AUTH="true",
            ADMIN_TOKEN="top-secret-admin",
        )
