"""T6: share links, token isolation, recipient write blocks, whitelist payload and stream."""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.api import stream
from app.auth_db import ItineraryShare
from app.models import Itinerary, ItineraryEvent, ItineraryMeal
from app.planner.replanner import Replanner
from app.risk.rules import load_rules
from tests.b_support import FakeRoutingProvider, RecordingHub, memory_factory
from tests.t_support_dec19 import (
    insert_share,
    make_app,
    memory_auth_factory,
    register,
    seed_meal_itinerary,
    set_admin,
)

FIXED_CLOCK = datetime(2026, 12, 21, 10, 0)
SHARED_KEYS = {
    "id",
    "version",
    "status",
    "start_ts",
    "end_ts",
    "transport_mode",
    "stops",
    "legs",
    "not_included",
    "meals",
    "read_only",
}
FORBIDDEN_SHARED_KEYS = {
    "email",
    "user_id",
    "owner_id",
    "created_by",
    "base_lat",
    "base_lon",
    "pace",
    "interests",
    "max_daily_drive_seconds",
    "daily_start",
    "daily_end",
    "routing_estimated",
    "routing_provider",
    "notices",
    "routing_metadata",
    "access_token",
}


def _setup(monkeypatch, *, clock=FIXED_CLOCK):
    core_sf = memory_factory()
    auth_sf = memory_auth_factory()
    app, engine = make_app(core_sf, auth_sf)
    monkeypatch.setattr("app.timeutil.utcnow", lambda: clock)
    owner_client = TestClient(app)
    owner, owner_headers = register(owner_client, "owner@example.com")
    info = seed_meal_itinerary(core_sf, auth_sf, owner_id=owner["id"])
    return (
        app,
        core_sf,
        auth_sf,
        engine,
        owner_client,
        owner,
        owner_headers,
        info,
    )


def _rows(core_sf, itinerary_id):
    with core_sf() as session:
        itinerary = session.get(Itinerary, itinerary_id)
        events = (
            session.query(ItineraryEvent)
            .filter_by(itinerary_id=itinerary_id)
            .order_by(ItineraryEvent.id)
            .all()
        )
        meals = (
            session.query(ItineraryMeal)
            .filter_by(itinerary_id=itinerary_id)
            .order_by(ItineraryMeal.day_index)
            .all()
        )
        return itinerary, events, meals


def _share_rows(auth_sf):
    with auth_sf() as session:
        return (
            session.query(ItineraryShare)
            .order_by(ItineraryShare.created_at, ItineraryShare.token)
            .all()
        )


_ATTEMPTS = (
    (
        "post",
        "/progress",
        {"lat": 30.32, "lon": 78.04, "ts": "2026-12-21T09:20:00"},
    ),
    ("post", "/replan", None),
    ("put", "/meals/0", {"eatery_id": 2}),
    ("post", "/share", None),
    ("get", "/share", None),
    ("delete", "/share", None),
)


def _attempt_statuses(
    client,
    itinerary_id,
    *,
    headers=None,
    cookies=None,
    params=None,
):
    statuses = []
    for method, suffix, body in _ATTEMPTS:
        kwargs = {}
        if headers is not None:
            kwargs["headers"] = headers
        if cookies is not None:
            kwargs["cookies"] = cookies
        if params is not None:
            kwargs["params"] = params
        if body is not None:
            kwargs["json"] = body
        response = client.request(
            method, f"/itineraries/{itinerary_id}{suffix}", **kwargs
        )
        statuses.append(response.status_code)
    return statuses


def _token_attempt_statuses(client, itinerary_id, token, style):
    if style == "header":
        return _attempt_statuses(
            client, itinerary_id, headers={"Authorization": f"Bearer {token}"}
        )
    if style == "cookie":
        return _attempt_statuses(
            client, itinerary_id, cookies={"sheikah_session": token}
        )
    return _attempt_statuses(client, itinerary_id, params={"token": token})


def _collect_keys(value):
    keys = set()
    if isinstance(value, dict):
        for key, item in value.items():
            keys.add(key)
            keys.update(_collect_keys(item))
    elif isinstance(value, list):
        for item in value:
            keys.update(_collect_keys(item))
    return keys


def _local_replanner(monkeypatch, core_sf):
    planner = Replanner(
        core_sf,
        clock=lambda: datetime(2026, 12, 21, 8, 0),
        hub=RecordingHub(),
        routing=FakeRoutingProvider(seconds=600.0),
        rules=load_rules(),
        debounce_seconds=0,
        min_interval_seconds=0,
        freeze_minutes=45,
        solver_time_limit_seconds=0.5,
    )
    monkeypatch.setattr(
        "app.planner.replanner.get_default_replanner", lambda: planner
    )
    return planner


def test_share_create_returns_token_and_creating_again_returns_same_token(monkeypatch):
    """Spec T6: POST /share returns a token and is idempotent for the active link."""
    (
        app,
        _core_sf,
        auth_sf,
        _engine,
        client,
        user,
        headers,
        info,
    ) = _setup(monkeypatch, clock=datetime(2026, 12, 21, 8, 0))
    itinerary_id = info["itinerary_id"]

    first = client.post(f"/itineraries/{itinerary_id}/share", headers=headers)
    second = client.post(f"/itineraries/{itinerary_id}/share", headers=headers)
    fetched = client.get(f"/itineraries/{itinerary_id}/share", headers=headers)

    token = first.json()["token"]
    expected = {
        "token": token,
        "path": f"/?share={token}",
        "created_at": "2026-12-21T08:00:00",
        "expires_at": None,
    }
    assert first.status_code == 200
    assert first.json() == expected
    assert second.status_code == 200
    assert second.json() == expected
    assert fetched.status_code == 200
    assert fetched.json() == expected
    rows = _share_rows(auth_sf)
    assert len(rows) == 1
    assert (rows[0].token, rows[0].itinerary_id, rows[0].created_by) == (
        token,
        itinerary_id,
        user["id"],
    )
    assert (rows[0].revoked, rows[0].expires_at) == (False, None)


def test_share_regenerate_revokes_old_token_and_issues_new_one(monkeypatch):
    """Spec T6: regenerate revokes the old link and returns a new active token."""
    app, _core_sf, auth_sf, _engine, client, _user, headers, info = _setup(
        monkeypatch, clock=datetime(2026, 12, 21, 8, 0)
    )
    itinerary_id = info["itinerary_id"]
    old = client.post(f"/itineraries/{itinerary_id}/share", headers=headers)
    regenerated = client.post(
        f"/itineraries/{itinerary_id}/share",
        json={"regenerate": True},
        headers=headers,
    )

    old_token = old.json()["token"]
    new_token = regenerated.json()["token"]
    anon = TestClient(app)
    old_shared = anon.get(f"/shared/{old_token}")
    new_shared = anon.get(f"/shared/{new_token}")
    current = client.get(f"/itineraries/{itinerary_id}/share", headers=headers)
    rows = _share_rows(auth_sf)
    revoked_by_token = {
        row.token: row.revoked for row in rows
    }

    assert regenerated.status_code == 200
    assert old_token != new_token
    assert regenerated.json()["path"] == f"/?share={new_token}"
    assert old_shared.status_code == 404
    assert old_shared.json() == {"detail": "shared itinerary not found"}
    assert new_shared.status_code == 200
    assert current.status_code == 200
    assert current.json()["token"] == new_token
    assert set(revoked_by_token) == {old_token, new_token}
    assert revoked_by_token == {old_token: True, new_token: False}


def test_share_revoked_expired_unknown_tokens_return_identical_404(monkeypatch):
    """Spec T6: revoked, expired and unknown links are indistinguishable 404s."""
    app, _core_sf, auth_sf, _engine, _client, user, _headers, info = _setup(
        monkeypatch, clock=datetime(2026, 12, 21, 8, 0)
    )
    itinerary_id = info["itinerary_id"]
    insert_share(
        auth_sf,
        token="revoked-token",
        itinerary_id=itinerary_id,
        created_by=user["id"],
        revoked=True,
    )
    insert_share(
        auth_sf,
        token="expired-token",
        itinerary_id=itinerary_id,
        created_by=user["id"],
        expires_at=datetime(2026, 12, 21, 7, 0),
    )
    anon = TestClient(app)
    revoked = anon.get("/shared/revoked-token")
    expired = anon.get("/shared/expired-token")
    unknown = anon.get("/shared/unknown-token")
    revoked_events = anon.get("/shared/revoked-token/events")

    assert (revoked.status_code, expired.status_code, unknown.status_code) == (
        404,
        404,
        404,
    )
    assert revoked.json() == expired.json() == unknown.json() == {
        "detail": "shared itinerary not found"
    }
    assert (
        revoked.headers["cache-control"],
        expired.headers["cache-control"],
        unknown.headers["cache-control"],
    ) == ("no-store", "no-store", "no-store")
    assert revoked_events.status_code == 404
    assert revoked_events.json() == {"detail": "shared itinerary not found"}


def test_share_ownerless_itinerary_returns_403_message(monkeypatch):
    """Spec T6: a trip with no owner row cannot be shared and returns the exact 403."""
    core_sf = memory_factory()
    auth_sf = memory_auth_factory()
    app, _engine = make_app(core_sf, auth_sf)
    monkeypatch.setattr("app.timeutil.utcnow", lambda: FIXED_CLOCK)
    client = TestClient(app)
    _user, headers = register(client, "signed-in@example.com")
    info = seed_meal_itinerary(core_sf, auth_sf, owner_id=None)
    itinerary_id = info["itinerary_id"]
    message = "trips created while signed out can’t be shared; sign in and plan again"

    created = client.post(f"/itineraries/{itinerary_id}/share", headers=headers)
    fetched = client.get(f"/itineraries/{itinerary_id}/share", headers=headers)
    revoked = client.delete(f"/itineraries/{itinerary_id}/share", headers=headers)

    assert created.status_code == 403
    assert created.json() == {"detail": message}
    assert fetched.status_code == 403
    assert fetched.json() == {"detail": message}
    assert revoked.status_code == 403
    assert revoked.json() == {"detail": message}
    assert _share_rows(auth_sf) == []


def test_share_signed_in_non_owner_returns_403_and_creates_no_link(monkeypatch):
    """Spec T6: a signed-in non-owner cannot create, read or revoke another's link."""
    app, _core_sf, auth_sf, _engine, _client, _user, _headers, info = _setup(
        monkeypatch
    )
    itinerary_id = info["itinerary_id"]
    other = TestClient(app)
    _other_user, other_headers = register(other, "other@example.com")

    created = other.post(
        f"/itineraries/{itinerary_id}/share", headers=other_headers
    )
    fetched = other.get(
        f"/itineraries/{itinerary_id}/share", headers=other_headers
    )
    revoked = other.delete(
        f"/itineraries/{itinerary_id}/share", headers=other_headers
    )

    assert created.status_code == 403
    assert created.json() == {"detail": "not authorized to share this itinerary"}
    assert fetched.status_code == 403
    assert fetched.json() == {"detail": "not authorized to share this itinerary"}
    assert revoked.status_code == 403
    assert revoked.json() == {"detail": "not authorized to share this itinerary"}
    assert _share_rows(auth_sf) == []


@pytest.mark.parametrize("style", ["header", "cookie", "query"])
def test_share_token_cannot_edit_any_route_via_header_cookie_or_query(
    monkeypatch, style
):
    """Spec T6: a share token in header, cookie or query is rejected on mutating routes."""
    app, core_sf, auth_sf, _engine, owner, _user, headers, info = _setup(
        monkeypatch
    )
    itinerary_id = info["itinerary_id"]
    created = owner.post(f"/itineraries/{itinerary_id}/share", headers=headers)
    token = created.json()["token"]
    anon = TestClient(app)

    statuses = _token_attempt_statuses(anon, itinerary_id, token, style)
    itinerary, events, meals = _rows(core_sf, itinerary_id)
    cards = _share_rows(auth_sf)
    token_still_serves = anon.get(f"/shared/{token}")

    assert statuses == [401, 401, 401, 401, 401, 401]
    assert itinerary.version == 1
    assert events == []
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 1, "auto")
    ]
    assert [(row.token, row.revoked) for row in cards] == [(token, False)]
    assert token_still_serves.status_code == 200


def test_share_recipient_anonymous_gets_401_on_every_mutating_route(monkeypatch):
    """Spec T6: an anonymous recipient is rejected with 401 on all mutating routes."""
    app, core_sf, auth_sf, _engine, owner, _user, headers, info = _setup(
        monkeypatch
    )
    itinerary_id = info["itinerary_id"]
    token = owner.post(
        f"/itineraries/{itinerary_id}/share", headers=headers
    ).json()["token"]
    anon = TestClient(app)

    statuses = _attempt_statuses(anon, itinerary_id)
    itinerary, events, meals = _rows(core_sf, itinerary_id)
    cards = _share_rows(auth_sf)

    assert statuses == [401, 401, 401, 401, 401, 401]
    assert itinerary.version == 1
    assert events == []
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 1, "auto")
    ]
    assert [(row.token, row.revoked) for row in cards] == [(token, False)]


def test_share_recipient_non_owner_gets_403_on_every_mutating_route(monkeypatch):
    """Spec T6: a different signed-in user is rejected with 403 on all mutating routes."""
    app, core_sf, auth_sf, _engine, owner, _user, headers, info = _setup(
        monkeypatch
    )
    itinerary_id = info["itinerary_id"]
    token = owner.post(
        f"/itineraries/{itinerary_id}/share", headers=headers
    ).json()["token"]
    other = TestClient(app)
    _other_user, other_headers = register(other, "other@example.com")

    statuses = _attempt_statuses(
        other, itinerary_id, headers=other_headers
    )
    itinerary, events, meals = _rows(core_sf, itinerary_id)
    cards = _share_rows(auth_sf)

    assert statuses == [403, 403, 403, 403, 403, 403]
    assert itinerary.version == 1
    assert events == []
    assert [(row.day_index, row.eatery_id, row.source) for row in meals] == [
        (0, 1, "auto")
    ]
    assert [(row.token, row.revoked) for row in cards] == [(token, False)]


def test_share_owner_can_use_every_mutating_route(monkeypatch):
    """Spec T6: the owner succeeds on progress, replan, meals and share routes."""
    app, core_sf, auth_sf, _engine, owner, _user, headers, info = _setup(
        monkeypatch
    )
    _local_replanner(monkeypatch, core_sf)
    itinerary_id = info["itinerary_id"]

    statuses = _attempt_statuses(owner, itinerary_id, headers=headers)
    cards = _share_rows(auth_sf)

    assert statuses == [200, 200, 200, 200, 200, 200]
    assert [(row.itinerary_id, row.revoked) for row in cards] == [
        (itinerary_id, True)
    ]


def test_share_admin_can_use_every_mutating_route(monkeypatch):
    """Spec T6: an admin succeeds on progress, replan, meals and share routes."""
    app, core_sf, auth_sf, _engine, _owner, _user, _headers, info = _setup(
        monkeypatch
    )
    _local_replanner(monkeypatch, core_sf)
    admin_client = TestClient(app)
    admin_user, admin_headers = register(admin_client, "admin@example.com")
    set_admin(auth_sf, admin_user["id"])
    itinerary_id = info["itinerary_id"]

    statuses = _attempt_statuses(
        admin_client, itinerary_id, headers=admin_headers
    )
    cards = _share_rows(auth_sf)

    assert statuses == [200, 200, 200, 200, 200, 200]
    assert [(row.itinerary_id, row.revoked) for row in cards] == [
        (itinerary_id, True)
    ]


def test_shared_payload_has_exact_whitelist_keys_and_no_owner_identity(monkeypatch):
    """Spec T6: GET /shared/{token} returns only whitelisted fields, no email or owner id."""
    core_sf = memory_factory()
    auth_sf = memory_auth_factory()
    app, _engine = make_app(core_sf, auth_sf)
    monkeypatch.setattr("app.timeutil.utcnow", lambda: FIXED_CLOCK)
    first = TestClient(app)
    register(first, "first@example.com")
    owner_client = TestClient(app)
    owner, owner_headers = register(owner_client, "owner@example.com")
    info = seed_meal_itinerary(core_sf, auth_sf, owner_id=owner["id"])
    itinerary_id = info["itinerary_id"]
    token = owner_client.post(
        f"/itineraries/{itinerary_id}/share", headers=owner_headers
    ).json()["token"]
    anon = TestClient(app)

    response = anon.get(f"/shared/{token}")
    payload = response.json()

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert set(payload) == SHARED_KEYS
    assert _collect_keys(payload) & FORBIDDEN_SHARED_KEYS == set()
    assert "owner@example.com" not in response.text
    assert payload["id"] == itinerary_id
    assert payload["version"] == 1
    assert payload["status"] == "active"
    assert payload["transport_mode"] == "car"
    assert payload["read_only"] is True
    assert payload["start_ts"] == "2026-12-21T09:00:00"
    assert payload["end_ts"] == "2026-12-21T19:00:00"
    assert [stop["place_id"] for stop in payload["stops"]] == [1]
    assert [
        (
            meal["day_index"],
            meal["eatery"]["id"],
            meal["source"],
            meal["diet"],
            meal["diet_match"],
            meal["snack_needed"],
        )
        for meal in payload["meals"]
    ] == [(0, 1, "auto", "veg", "tagged", False)]
    assert payload["meals"][0]["lunch_start"] == "2026-12-21T12:00:00"
    assert payload["meals"][0]["lunch_end"] == "2026-12-21T13:00:00"


def test_shared_events_returns_audit_trail_without_auth(monkeypatch):
    """Spec T6: GET /shared/{token}/events exposes the audit trail read-only."""
    app, _core_sf, _auth_sf, _engine, owner, _user, headers, info = _setup(
        monkeypatch
    )
    itinerary_id = info["itinerary_id"]
    token = owner.post(
        f"/itineraries/{itinerary_id}/share", headers=headers
    ).json()["token"]
    owner.put(
        f"/itineraries/{itinerary_id}/meals/0",
        json={"eatery_id": 2},
        headers=headers,
    )
    anon = TestClient(app)

    response = anon.get(f"/shared/{token}/events")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    events = response.json()
    assert len(events) == 1
    assert events[0]["trigger"] == "meal_change"
    assert events[0]["reason"] == "Lunch on day 1 changed to Second Veg"


def test_shared_stream_emits_plan_updated_keepalives_and_rejects_revoked(monkeypatch):
    """Spec T6: a shared stream yields plan_updated and keep-alives; revoked token is 404."""
    app, _core_sf, auth_sf, _engine, owner, user, headers, info = _setup(
        monkeypatch
    )
    itinerary_id = info["itinerary_id"]
    token = owner.post(
        f"/itineraries/{itinerary_id}/share", headers=headers
    ).json()["token"]
    monkeypatch.setattr(stream, "STREAM_PING_SECONDS", 0.01)
    anon = TestClient(app)
    with anon.stream("GET", f"/shared/{token}/stream") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = response.iter_lines()
        assert next(lines) == ": keep-alive"
        changed = owner.put(
            f"/itineraries/{itinerary_id}/meals/0",
            json={"eatery_id": 2},
            headers=headers,
        )
        event_name, event_data = _read_sse_event(lines)

    insert_share(
        auth_sf,
        token="revoked-stream-token",
        itinerary_id=itinerary_id,
        created_by=user["id"],
        revoked=True,
    )
    revoked = anon.get("/shared/revoked-stream-token/stream")

    assert changed.status_code == 200
    assert event_name == "plan_updated"
    assert event_data == {
        "itinerary_id": itinerary_id,
        "version": 2,
        "reason": "Lunch on day 1 changed to Second Veg",
        "added_place_ids": [],
        "removed_place_ids": [],
    }
    assert revoked.status_code == 404
    assert revoked.json() == {"detail": "shared itinerary not found"}
    assert stream.hub.subscriber_count(itinerary_id) == 0


def _read_sse_event(lines):
    event_name = None
    for _ in range(200):
        line = next(lines)
        if line.startswith("event: "):
            event_name = line[len("event: ") :]
        elif line.startswith("data: "):
            return event_name, json.loads(line[len("data: ") :])
    raise AssertionError("no SSE event received")
