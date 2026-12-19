"""Tests for auth database, password hashing, authentication, and RBAC/ownership authorisation."""

from __future__ import annotations

from datetime import datetime

from fastapi.testclient import TestClient

from app.auth_db import (
    UserAccount,
    UserSession,
    get_auth_session_factory,
    hash_password,
    hash_token,
    init_auth_db,
    reset_auth_db,
    verify_password,
)
from app.config import get_settings
from app.main import app


def _isolated_client(
    tmp_path,
    monkeypatch,
    *,
    require_auth: bool = False,
    admin_token: str | None = None,
):
    auth_db = tmp_path / "auth.db"
    monkeypatch.setenv("AUTH_DB_PATH", str(auth_db))
    monkeypatch.setenv("REQUIRE_AUTH", "true" if require_auth else "false")
    if admin_token is not None:
        monkeypatch.setenv("ADMIN_TOKEN", admin_token)
    get_settings.cache_clear()
    reset_auth_db()
    init_auth_db()
    return TestClient(app)


def test_password_hashing_salted_and_verified():
    h1 = hash_password("secret-pass")
    h2 = hash_password("secret-pass")
    assert h1 != h2
    assert "secret-pass" not in h1
    assert h1.startswith("pbkdf2_sha256$")
    assert verify_password("secret-pass", h1) is True
    assert verify_password("wrong-pass", h1) is False
    assert verify_password("secret-pass", "corrupt") is False


def test_register_login_me_and_logout_lifecycle(tmp_path, monkeypatch):
    client = _isolated_client(tmp_path, monkeypatch)
    try:
        # Weak password & invalid email rejected
        bad = client.post(
            "/auth/register",
            json={"email": "not-an-email", "name": "A", "password": "123"},
        )
        assert bad.status_code == 422

        # Register creates traveler account and returns bearer token + cookie
        reg = client.post(
            "/auth/register",
            json={"email": "Alice@Example.com", "name": "Alice", "password": "password123"},
        )
        assert reg.status_code == 201, reg.text
        data = reg.json()
        assert data["user"]["email"] == "alice@example.com"
        assert data["user"]["role"] == "traveler"
        token = data["access_token"]
        assert token

        # Duplicate email rejected
        dup = client.post(
            "/auth/register",
            json={"email": "alice@example.com", "name": "Alice2", "password": "password123"},
        )
        assert dup.status_code == 409

        # Token saved hashed in auth.db, not plaintext
        with get_auth_session_factory()() as s:
            assert s.query(UserAccount).count() == 1
            sess_row = s.get(UserSession, hash_token(token))
            assert sess_row is not None
            assert sess_row.revoked is False

        # /auth/me works with bearer header (separate client with no cookies)
        anon_client = TestClient(app)
        assert anon_client.get("/auth/me").status_code == 401
        me = anon_client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me.status_code == 200
        assert me.json()["email"] == "alice@example.com"

        # Wrong password rejected
        bad_login = anon_client.post(
            "/auth/login",
            json={"email": "alice@example.com", "password": "wrong"},
        )
        assert bad_login.status_code == 401

        # Logout revokes session in auth.db
        out = anon_client.post("/auth/logout", headers={"Authorization": f"Bearer {token}"})
        assert out.status_code == 200
        me_after = anon_client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me_after.status_code == 401
    finally:
        reset_auth_db()
        get_settings.cache_clear()


def test_role_based_authorisation_admin_vs_traveler(tmp_path, monkeypatch):
    client = _isolated_client(tmp_path, monkeypatch, admin_token="secret-admin")
    try:
        reg = client.post(
            "/auth/register",
            json={"email": "bob@example.com", "name": "Bob", "password": "password123"},
        )
        assert reg.status_code == 201
        bob_token = reg.json()["access_token"]

        # Create admin directly in auth.db
        with get_auth_session_factory()() as s:
            admin_user = UserAccount(
                email="admin@example.com",
                name="Admin",
                password_hash=hash_password("adminpass123"),
                role="admin",
                is_active=True,
            )
            s.add(admin_user)
            s.commit()

        admin_login = client.post(
            "/auth/login",
            json={"email": "admin@example.com", "password": "adminpass123"},
        )
        assert admin_login.status_code == 200
        admin_token = admin_login.json()["access_token"]

        c = TestClient(app)
        # Unauthenticated gets 401
        assert c.get("/auth/users").status_code == 401
        assert c.post("/admin/poll").status_code == 401

        # Traveler gets 403 Forbidden on admin routes
        bob_hdr = {"Authorization": f"Bearer {bob_token}"}
        assert c.get("/auth/users", headers=bob_hdr).status_code == 403
        assert c.post("/admin/poll", headers=bob_hdr).status_code == 403

        # Admin gets 200 on admin routes and can deactivate Bob
        adm_hdr = {"Authorization": f"Bearer {admin_token}"}
        users_resp = c.get("/auth/users", headers=adm_hdr)
        assert users_resp.status_code == 200
        bob_id = next(u["id"] for u in users_resp.json() if u["email"] == "bob@example.com")

        patch = c.patch(f"/auth/users/{bob_id}", json={"is_active": False}, headers=adm_hdr)
        assert patch.status_code == 200
        assert patch.json()["is_active"] is False

        # Deactivated user's existing token is rejected and login is blocked
        assert c.get("/auth/me", headers=bob_hdr).status_code == 401
        login_disabled = c.post(
            "/auth/login",
            json={"email": "bob@example.com", "password": "password123"},
        )
        assert login_disabled.status_code == 403
    finally:
        reset_auth_db()
        get_settings.cache_clear()


def test_ownership_authorisation_on_itineraries_and_user_lists(tmp_path, monkeypatch):
    _isolated_client(tmp_path, monkeypatch, require_auth=False)
    try:
        c = TestClient(app)
        r1 = c.post(
            "/auth/register",
            json={"email": "owner@example.com", "name": "Owner", "password": "password123"},
        )
        r2 = c.post(
            "/auth/register",
            json={"email": "other@example.com", "name": "Other", "password": "password123"},
        )
        owner_hdr = {"Authorization": f"Bearer {r1.json()['access_token']}"}
        other_hdr = {"Authorization": f"Bearer {r2.json()['access_token']}"}

        # Owner creates itinerary
        trip_payload = {
            "base_lat": 30.3165,
            "base_lon": 78.0322,
            "start_ts": "2026-12-21T09:00:00",
            "end_ts": "2026-12-21T18:00:00",
            "interests": ["viewpoint"],
            "pace": "normal",
            "must_visit_ids": [],
            "max_daily_drive_seconds": 28800,
            "daily_start": "09:00",
            "daily_end": "19:00",
        }
        created = c.post("/itineraries", json=trip_payload, headers=owner_hdr)
        assert created.status_code == 201
        itin_id = created.json()["id"]

        # Owner can list & read their itinerary
        assert any(row["id"] == itin_id for row in c.get("/itineraries", headers=owner_hdr).json())
        assert c.get(f"/itineraries/{itin_id}", headers=owner_hdr).status_code == 200

        # Anonymous caller blocked (401) and other traveler blocked (403)
        assert TestClient(app).get(f"/itineraries/{itin_id}").status_code == 401
        assert c.get(f"/itineraries/{itin_id}", headers=other_hdr).status_code == 403
        assert (
            c.post(
                f"/itineraries/{itin_id}/progress",
                json={
                    "lat": 30.3165,
                    "lon": 78.0322,
                    "ts": datetime(2026, 12, 21, 10, 0).isoformat(),
                },
                headers=other_hdr,
            ).status_code
            == 403
        )
        assert c.get(f"/itineraries/{itin_id}/events", headers=other_hdr).status_code == 403

        # Ownership on user lists
        ul = c.post("/user-lists", json={"name": "Private list"}, headers=owner_hdr)
        assert ul.status_code == 201
        ul_id = ul.json()["id"]
        assert c.get(f"/user-lists/{ul_id}", headers=other_hdr).status_code == 403
        assert all(item["id"] != ul_id for item in c.get("/user-lists", headers=other_hdr).json())
        assert any(item["id"] == ul_id for item in c.get("/user-lists", headers=owner_hdr).json())
    finally:
        reset_auth_db()
        get_settings.cache_clear()


def test_require_auth_enforced_when_enabled(tmp_path, monkeypatch):
    _isolated_client(tmp_path, monkeypatch, require_auth=True)
    try:
        c = TestClient(app)
        custom_body = {"name": "Test", "lat": 30.3, "lon": 78.0}
        assert c.post("/places/custom", json=custom_body).status_code == 401
        assert c.post("/user-lists", json={"name": "L"}).status_code == 401
        assert c.get("/itineraries").status_code == 401

        reg = c.post(
            "/auth/register",
            json={"email": "strict@example.com", "name": "Strict", "password": "password123"},
        )
        hdr = {"Authorization": f"Bearer {reg.json()['access_token']}"}
        assert c.post("/places/custom", json=custom_body, headers=hdr).status_code == 201
    finally:
        reset_auth_db()
        get_settings.cache_clear()
