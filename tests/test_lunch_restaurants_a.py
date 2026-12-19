"""Tests for nearby lunch restaurant lookup, hazard filtering, replanning, and sharing."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

import httpx
from fastapi.testclient import TestClient

import app.db as db_mod
import app.planner.replanner as replanner_mod
from app.api.itineraries import get_dining, get_routing
from app.auth_db import init_auth_db, reset_auth_db
from app.config import get_settings
from app.db import get_session_factory, init_db
from app.main import app
from app.models import District, Place
from app.planner.notifications import hub
from app.planner.replanner import Replanner
from app.providers.base import Poi, RouteLeg
from app.providers.dining_overpass import OverpassDiningProvider
from app.providers.http import HttpClient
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
                    geometry=(
                        f'{{"type":"LineString",'
                        f'"coordinates":[[{a[1]},{a[0]}],[{b[1]},{b[0]}]]}}'
                    ),
                    estimated=True,
                )
            )
        return legs


class _StubDining:
    def __init__(self, pois: list[Poi]) -> None:
        self.pois = list(pois)
        self.calls: list[tuple[float, float, float | None]] = []

    async def fetch_nearby(self, lat: float, lon: float, radius_m: float | None = None):
        self.calls.append((lat, lon, radius_m))
        return list(self.pois)


def _setup_places_and_districts() -> None:
    init_db()
    with get_session_factory()() as s:
        store_districts(s, get_district_index())
        if s.query(Place).count() == 0:
            s.add_all(
                [
                    Place(
                        source="osm",
                        name="Clock Tower Spot",
                        category="landmark",
                        lat=30.3244,
                        lon=78.0419,
                        district_code="49",
                        elevation_m=640.0,
                        opening_hours="09:00-19:00",
                        visit_minutes=60,
                        base_score=8.5,
                    ),
                    Place(
                        source="osm",
                        name="Paltan Heritage Walk",
                        category="museum",
                        lat=30.3210,
                        lon=78.0390,
                        district_code="49",
                        elevation_m=640.0,
                        opening_hours="09:00-19:00",
                        visit_minutes=60,
                        base_score=8.2,
                    ),
                    Place(
                        source="osm",
                        name="Mussoorie Ridge View",
                        category="viewpoint",
                        lat=30.4598,
                        lon=78.0644,
                        district_code="49",
                        elevation_m=2000.0,
                        opening_hours="09:00-19:00",
                        visit_minutes=60,
                        base_score=8.0,
                    ),
                    Place(
                        source="osm",
                        name="Remote Alpine Pass",
                        category="viewpoint",
                        lat=31.1000,
                        lon=79.5000,
                        district_code="49",
                        elevation_m=3200.0,
                        opening_hours="09:00-19:00",
                        visit_minutes=60,
                        base_score=7.5,
                    ),
                ]
            )
            s.commit()


def _enter_env(tmp_path, monkeypatch, **env_vars):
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


def _exit_env(monkeypatch, saved, *env_keys):
    prev_engine, prev_factory, prev_replanner = saved
    app.dependency_overrides.clear()
    if db_mod._engine is not None:
        db_mod._engine.dispose()
    db_mod._engine = prev_engine
    db_mod._session_factory = prev_factory
    replanner_mod._default_replanner = prev_replanner
    reset_auth_db()
    for key in env_keys:
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()


def _register_headers(client: TestClient, email: str = "diner@example.com") -> dict:
    resp = client.post(
        "/auth/register",
        json={"email": email, "password": "StrongPassword123!", "name": "Diner"},
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_lunch_restaurants_radius_sort_cap_and_dedupe(tmp_path, monkeypatch):
    saved = _enter_env(
        tmp_path,
        monkeypatch,
        MOCK_MODE="true",
        LUNCH_RESTAURANT_RADIUS_M="2000",
        LUNCH_RESTAURANT_LIMIT="5",
    )
    try:
        stub = _StubDining(
            [
                Poi("node/1", "Far Away Diner", "restaurant", 30.3600, 78.0800),  # > 2 km
                Poi("node/2", "Doon Cafe", "cafe", 30.3248, 78.0422),
                Poi("node/3", "Doon Cafe", "cafe", 30.32481, 78.04221),  # duplicate
                Poi("node/4", "Rajpur Thali", "restaurant", 30.3280, 78.0445),
                Poi("node/5", "Mountain Momos", "fast_food", 30.3260, 78.0430),
                Poi("node/6", "Valley Creamery", "ice_cream", 30.3295, 78.0460),
                Poi("node/7", "Pine Food Court", "food_court", 30.3310, 78.0475),
                Poi("node/8", "Outer Bistro", "restaurant", 30.3335, 78.0490),
            ]
        )
        app.dependency_overrides[get_routing] = lambda: _ConstantRouting(600.0, 4000.0)
        app.dependency_overrides[get_dining] = lambda: stub

        with TestClient(app) as client:
            headers = _register_headers(client)
            resp = client.post(
                "/itineraries",
                headers=headers,
                json={
                    "base_lat": 30.3240,
                    "base_lon": 78.0415,
                    "start_ts": "2026-12-20T09:00:00",
                    "end_ts": "2026-12-20T19:00:00",
                    "max_drive_minutes": 180,
                },
            )
            assert resp.status_code == 201, resp.text
            body = resp.json()
            assert body["lunch_breaks"], "Expected an allocated lunch break"
            lb = body["lunch_breaks"][0]
            assert lb["allocated"] is True
            assert lb["lunch_id"] == "lunch-day-1"
            assert lb["anchor_lat"] is not None and lb["anchor_lon"] is not None
            assert lb["warning"] is None

            restaurants = lb["restaurants"]
            assert len(restaurants) == 5
            names = [r["name"] for r in restaurants]
            assert "Far Away Diner" not in names
            assert names.count("Doon Cafe") == 1

            dists = [r["distance_m"] for r in restaurants]
            assert dists == sorted(dists)
            assert all(0.0 <= d <= 2000.0 for d in dists)
            for rest in restaurants:
                assert -90.0 <= rest["lat"] <= 90.0
                assert -180.0 <= rest["lon"] <= 180.0
                assert rest["day_index"] == 0
                assert rest["lunch_id"] == "lunch-day-1"
                assert rest["status"] == "open"
                assert rest["category"] in {
                    "restaurant",
                    "cafe",
                    "fast_food",
                    "food_court",
                    "ice_cream",
                }
    finally:
        _exit_env(
            monkeypatch,
            saved,
            "MOCK_MODE",
            "LUNCH_RESTAURANT_RADIUS_M",
            "LUNCH_RESTAURANT_LIMIT",
        )


def test_lunch_no_restaurants_warning_distinct_from_tight_schedule(tmp_path, monkeypatch):
    saved = _enter_env(
        tmp_path,
        monkeypatch,
        MOCK_MODE="true",
        LUNCH_RESTAURANT_RADIUS_M="2000",
    )
    try:
        app.dependency_overrides[get_routing] = lambda: _ConstantRouting(600.0, 4000.0)
        app.dependency_overrides[get_dining] = lambda: _StubDining([])

        with TestClient(app) as client:
            headers = _register_headers(client, "remote@example.com")
            # Case A: Allocated lunch window, zero nearby restaurants
            resp_no_food = client.post(
                "/itineraries",
                headers=headers,
                json={
                    "base_lat": 31.1000,
                    "base_lon": 79.5000,
                    "start_ts": "2026-12-20T09:00:00",
                    "end_ts": "2026-12-20T19:00:00",
                    "max_drive_minutes": 180,
                },
            )
            assert resp_no_food.status_code == 201, resp_no_food.text
            body_no_food = resp_no_food.json()
            lb = body_no_food["lunch_breaks"][0]
            assert lb["allocated"] is True
            assert lb["restaurants"] == []
            assert lb["warning"] is not None
            assert "No nearby restaurants found" in lb["warning"]
            assert "pack food, snacks, and water" in lb["warning"]
            assert "no free 60-minute window" not in lb["warning"]
            assert any("No nearby restaurants found" in n for n in body_no_food["notices"])

            # Case B: Tight window spanning midday where 60-min lunch cannot fit
            resp_tight = client.post(
                "/itineraries",
                headers=headers,
                json={
                    "base_lat": 30.3240,
                    "base_lon": 78.0415,
                    "start_ts": "2026-12-20T12:15:00",
                    "end_ts": "2026-12-20T13:00:00",
                    "max_drive_minutes": 120,
                },
            )
            assert resp_tight.status_code == 201, resp_tight.text
            body_tight = resp_tight.json()
            lb_tight = body_tight["lunch_breaks"][0]
            assert lb_tight["allocated"] is False
            assert lb_tight["restaurants"] == []
            assert "no free 60-minute window" in (lb_tight["warning"] or "")
            assert "carry snacks" in (lb_tight["warning"] or "").lower()
            assert "No nearby restaurants found" not in (lb_tight["warning"] or "")
    finally:
        _exit_env(monkeypatch, saved, "MOCK_MODE", "LUNCH_RESTAURANT_RADIUS_M")


def test_overpass_dining_cache_empty_200_and_seed_fallback(tmp_path, monkeypatch):
    saved = _enter_env(
        tmp_path,
        monkeypatch,
        MOCK_MODE="false",
        LUNCH_RESTAURANT_TIMEOUT_SECONDS="2.0",
    )
    try:
        settings = get_settings()
        http = HttpClient(settings=settings, session_factory=get_session_factory())

        async def _run():
            # 1) HTTP 200 valid payload caches in SQLite http_cache
            calls = {"count": 0}

            def ok_handler(request: httpx.Request) -> httpx.Response:
                calls["count"] += 1
                return httpx.Response(
                    200,
                    json={
                        "elements": [
                            {
                                "type": "node",
                                "id": 1001,
                                "lat": 30.3245,
                                "lon": 78.0420,
                                "tags": {"name": "Live Dehradun Kitchen", "amenity": "restaurant"},
                            },
                            {
                                "type": "way",
                                "id": 1002,
                                "center": {"lat": 30.3250, "lon": 78.0425},
                                "tags": {"name": "Live Ridge Cafe", "amenity": "cafe"},
                            },
                        ]
                    },
                )

            p_ok = OverpassDiningProvider(
                http=http,
                mock_mode=False,
                settings=settings,
                transport=httpx.MockTransport(ok_handler),
            )
            first = await p_ok.fetch_nearby(30.3244, 78.0419, 2000.0)
            second = await p_ok.fetch_nearby(30.3244, 78.0419, 2000.0)
            assert [p.name for p in first] == ["Live Dehradun Kitchen", "Live Ridge Cafe"]
            assert [p.name for p in second] == ["Live Dehradun Kitchen", "Live Ridge Cafe"]
            assert calls["count"] == 1

            # 2) HTTP 200 with elements: [] returns authentic [] (not seed fallback)
            def empty_handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(200, json={"elements": []})

            p_empty = OverpassDiningProvider(
                http=None,
                mock_mode=False,
                settings=settings,
                transport=httpx.MockTransport(empty_handler),
            )
            empty_res = await p_empty.fetch_nearby(30.3165, 78.0322, 2000.0)
            assert empty_res == []

            # 3) ReadTimeout falls back cleanly to offline restaurants_seed.json
            def timeout_handler(request: httpx.Request) -> httpx.Response:
                raise httpx.ReadTimeout("overpass timed out", request=request)

            p_timeout = OverpassDiningProvider(
                http=None,
                mock_mode=False,
                settings=settings,
                transport=httpx.MockTransport(timeout_handler),
            )
            seed_res = await p_timeout.fetch_nearby(30.3165, 78.0322, 2000.0)
            assert len(seed_res) > 0

            # 4) HTTP 503 also falls back cleanly to offline restaurants_seed.json
            def fail_handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(503, text="Service Unavailable")

            p_fail = OverpassDiningProvider(
                http=None,
                mock_mode=False,
                settings=settings,
                transport=httpx.MockTransport(fail_handler),
            )
            seed_res_503 = await p_fail.fetch_nearby(30.3165, 78.0322, 2000.0)
            assert len(seed_res_503) > 0

            await http.aclose()

        asyncio.run(_run())
    finally:
        _exit_env(monkeypatch, saved, "MOCK_MODE", "LUNCH_RESTAURANT_TIMEOUT_SECONDS")


def test_replan_excludes_blocked_restaurants_and_share_link_exposes_dining(
    tmp_path, monkeypatch
):
    saved = _enter_env(
        tmp_path,
        monkeypatch,
        MOCK_MODE="true",
        ADMIN_TOKEN="secret-admin-token-xyz",
        LUNCH_RESTAURANT_RADIUS_M="2000",
    )
    try:
        # One restaurant right inside the blocked box, one far outside (safe) or empty after block
        inside_poi = Poi("node/901", "Hazard Zone Eatery", "restaurant", 30.3245, 78.0420)
        safe_poi = Poi("node/902", "Safe Foothill Cafe", "cafe", 30.4599, 78.0645)
        stub = _StubDining([inside_poi, safe_poi])

        app.dependency_overrides[get_routing] = lambda: _ConstantRouting(600.0, 4000.0)
        app.dependency_overrides[get_dining] = lambda: stub

        with TestClient(app) as client:
            headers = _register_headers(client, "share@example.com")
            create = client.post(
                "/itineraries",
                headers=headers,
                json={
                    "base_lat": 30.3240,
                    "base_lon": 78.0415,
                    "start_ts": "2026-12-20T09:00:00",
                    "end_ts": "2026-12-20T19:00:00",
                    "max_drive_minutes": 180,
                },
            )
            assert create.status_code == 201, create.text
            trip = create.json()
            trip_id = trip["id"]
            assert trip["version"] == 1
            assert any(
                r["name"] == "Hazard Zone Eatery"
                for r in trip["lunch_breaks"][0]["restaurants"]
            )

            # Create share link before replan
            share_resp = client.post(f"/itineraries/{trip_id}/share", headers=headers)
            assert share_resp.status_code == 200, share_resp.text
            share_token = share_resp.json()["share_token"]

            # Add level-3 blocked polygon covering Dehradun center (not Mussoorie)
            blocked_poly = {
                "type": "Polygon",
                "coordinates": [
                    [
                        [78.030, 30.315],
                        [78.055, 30.315],
                        [78.055, 30.335],
                        [78.030, 30.335],
                        [78.030, 30.315],
                    ]
                ],
            }
            with get_session_factory()() as s:
                from app.models import HazardState

                # Ensure district exists
                if not s.query(District).filter_by(lgd_code="49").first():
                    s.add(District(lgd_code="49", name="Dehradun", state="Uttarakhand"))
                    s.flush()
                s.add(
                    HazardState(
                        district_code=None,
                        polygon=json.dumps(blocked_poly),
                        hazard="landslide",
                        level=3,
                        source="sim",
                        valid_from=datetime(2026, 12, 20, 0, 0, 0),
                        valid_to=datetime(2026, 12, 21, 0, 0, 0),
                        alert_id="dining-block-test",
                    )
                )
                s.commit()

            # Replan with the same dining stub
            replanner = Replanner(
                get_session_factory(),
                hub=hub,
                routing=_ConstantRouting(600.0, 4000.0),
                rules=load_rules(),
                dining_provider=stub,
            )
            with get_session_factory()() as s:
                asyncio.run(
                    replanner.replan_now(
                        s,
                        trip_id,
                        now=datetime(2026, 12, 20, 8, 0, 0),
                        trigger="hazard_escalation",
                    )
                )

            # Verify anonymous share link reflects replanned restaurants and leaks no secrets
            anon_resp = client.get(f"/itineraries/shared/{share_token}")
            assert anon_resp.status_code == 200, anon_resp.text
            shared_text = anon_resp.text
            assert "secret-admin-token-xyz" not in shared_text
            assert "share@example.com" not in shared_text
            assert share_token not in shared_text

            shared = anon_resp.json()
            assert shared["version"] >= 2
            lb_after = shared["lunch_breaks"][0]
            names_after = [r["name"] for r in lb_after["restaurants"]]
            assert "Hazard Zone Eatery" not in names_after
            if not names_after:
                assert "No nearby restaurants found" in (lb_after["warning"] or "")
    finally:
        _exit_env(monkeypatch, saved, "MOCK_MODE", "ADMIN_TOKEN", "LUNCH_RESTAURANT_RADIUS_M")
