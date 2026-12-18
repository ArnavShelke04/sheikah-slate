"""A0: required exact tests for existing M0-M2 modules (write-once)."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta

import httpx
import pytest
import respx
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.events import EventBus, RiskChanged
from app.models import Base, HazardState, HttpCache, Place
from app.providers.alerts_sachet import parse_active
from app.providers.base import ForecastPoint
from app.providers.fixtures import load_fixture
from app.providers.http import DEFAULT_MIN_INTERVALS, HttpClient, ProviderError
from app.providers.osm_overpass import parse_overpass
from app.providers.weather_openmeteo import (
    FORECAST_URL,
    OpenMeteoWeatherProvider,
    parse_forecast_block,
)
from app.risk.districts import District, DistrictIndex, load_districts
from app.risk.rules import load_rules
from app.risk.scoring import (
    Hazard,
    build_hazards,
    forecast_to_hazards,
    risk_at,
)
from app.risk.store import (
    diff_hazard_states,
    load_hazard_states,
    write_hazard_states,
)

START = datetime(2026, 12, 21, 0, 0)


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


def _make_point(
    hours: int = 25,
    *,
    precipitation: list[float] | None = None,
    snowfall: list[float] | None = None,
    gusts: list[float] | None = None,
    codes: list[int] | None = None,
) -> ForecastPoint:
    return ForecastPoint(
        lat=30.3165,
        lon=78.0322,
        hourly_ts=[START + timedelta(hours=i) for i in range(hours)],
        precipitation_mm=precipitation if precipitation is not None else [0.0] * hours,
        snowfall_cm=snowfall if snowfall is not None else [0.0] * hours,
        wind_gusts_kmh=gusts if gusts is not None else [0.0] * hours,
        temperature_c=[5.0] * hours,
        weather_code=codes if codes is not None else [0] * hours,
    )


def _make_place(
    pid: int = 1,
    *,
    district_code: str = "49",
    elevation_m: float | None = 600.0,
) -> Place:
    return Place(
        id=pid,
        name=f"Place {pid}",
        category="viewpoint",
        lat=30.3165,
        lon=78.0322,
        district_code=district_code,
        elevation_m=elevation_m,
        base_score=1.0,
    )


def _make_hazard(
    hazard: str = "flood",
    level: int = 2,
    source: str = "alert",
    valid_from: datetime = START,
    valid_to: datetime | None = None,
    district_code: str = "49",
) -> Hazard:
    return Hazard(
        hazard=hazard,
        level=level,
        source=source,
        valid_from=valid_from,
        valid_to=valid_to or (valid_from + timedelta(hours=2)),
        district_code=district_code,
        sources=(source,),
        reasons=(f"{source}: {hazard}",),
    )


def test_load_rules_alert_keywords_cover_known_hazards():
    """Rule: every alert keyword group in risk_rules.yaml names a known hazard."""
    rules = load_rules()
    assert set(rules.data["alert_keywords"]) <= set(rules.hazards)
    assert rules.status_for_level(0) == "open"
    assert rules.status_for_level(1) == "open"
    assert rules.status_for_level(2) == "caution"
    assert rules.status_for_level(3) == "blocked"


def test_write_hazard_states_twice_replaces_previous_rows():
    """Rule: writing 3 hazards then 1 leaves exactly 1 row in hazard_state."""
    factory = _memory_factory()
    first = [
        _make_hazard(hazard="flood", level=2, district_code="49"),
        _make_hazard(hazard="hail", level=2, district_code="54"),
        _make_hazard(hazard="fog", level=1, district_code="47"),
    ]
    second = [_make_hazard(hazard="landslide", level=3, district_code="49")]
    with factory() as session:
        write_hazard_states(session, first)
        assert session.query(HazardState).count() == 3
        write_hazard_states(session, second)
        rows = session.query(HazardState).all()
        assert len(rows) == 1
        assert rows[0].hazard == "landslide"
        assert rows[0].level == 3
        assert len(load_hazard_states(session)) == 1


def test_diff_hazard_states_reports_added_removed_raised_lowered_and_unchanged():
    """Rule: diff_hazard_states reports added, removed, raised, lowered and skips unchanged."""
    unchanged = _make_hazard(hazard="fog", level=1, district_code="47")
    raised = _make_hazard(hazard="flood", level=1, district_code="49")
    lowered = _make_hazard(hazard="hail", level=3, district_code="54")
    removed = _make_hazard(hazard="landslide", level=2, district_code="16")

    raised_after = _make_hazard(hazard="flood", level=3, district_code="49")
    lowered_after = _make_hazard(hazard="hail", level=1, district_code="54")
    added = _make_hazard(hazard="blizzard", level=3, district_code="20")

    changes = diff_hazard_states(
        [unchanged, raised, lowered, removed],
        [unchanged, raised_after, lowered_after, added],
    )
    summary = {(c.hazard, c.kind, c.old_level, c.level) for c in changes}
    assert summary == {
        ("flood", "level_changed", 1, 3),
        ("hail", "level_changed", 3, 1),
        ("landslide", "removed", 2, 2),
        ("blizzard", "added", None, 3),
    }
    assert diff_hazard_states([unchanged], [unchanged]) == []


def test_event_bus_delivers_unsubscribes_and_drops_on_full_queue(caplog):
    """Rule: EventBus delivers in order, respects unsubscribe and drops full queue with warning."""
    bus = EventBus()
    q1 = bus.subscribe()
    q2 = bus.subscribe()
    e1 = RiskChanged(place_ids=[1], reasons={1: ["flood"]})
    e2 = RiskChanged(place_ids=[2], reasons={2: ["hail"]})
    bus.publish(e1)
    bus.publish(e2)

    assert [q1.get_nowait(), q1.get_nowait()] == [e1, e2]
    assert [q2.get_nowait(), q2.get_nowait()] == [e1, e2]

    bus.unsubscribe(q2)
    e3 = RiskChanged(place_ids=[3], reasons={3: ["fog"]})
    bus.publish(e3)
    assert q1.get_nowait() == e3
    assert q2.empty()

    small: asyncio.Queue = asyncio.Queue(maxsize=1)
    bus._subscribers.append(small)
    with caplog.at_level(logging.WARNING, logger="app.events"):
        bus.publish(e1)
        bus.publish(e2)
    assert small.get_nowait() == e1
    assert "Dropping event" in caplog.text


@pytest.mark.asyncio
async def test_default_min_intervals_and_rate_limiter_spacing(monkeypatch):
    """Rule: DEFAULT_MIN_INTERVALS meets OSM policy and HttpClient enforces spacing."""
    assert DEFAULT_MIN_INTERVALS["nominatim.openstreetmap.org"] >= 1.0
    assert DEFAULT_MIN_INTERVALS["router.project-osrm.org"] >= 1.0
    assert DEFAULT_MIN_INTERVALS["overpass-api.de"] >= 2.0
    assert DEFAULT_MIN_INTERVALS["maps.mail.ru"] >= 2.0

    now = [100.0]
    sleeps: list[float] = []

    def fake_monotonic() -> float:
        return now[0]

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        now[0] += delay

    monkeypatch.setattr("app.providers.http.time.monotonic", fake_monotonic)
    monkeypatch.setattr("app.providers.http.asyncio.sleep", fake_sleep)

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://nominatim.openstreetmap.org/reverse").mock(
            return_value=httpx.Response(200, json={"ok": 1})
        )
        client = HttpClient(session_factory=_memory_factory())
        try:
            await client.get_json("https://nominatim.openstreetmap.org/reverse", cache_ttl=0)
            await client.get_json("https://nominatim.openstreetmap.org/reverse", cache_ttl=0)
        finally:
            await client.aclose()

    assert sleeps == [1.0]


def test_build_hazards_inside_and_outside_points_with_alert_fixture():
    """Rule: build_hazards applies alerts and skips forecast points outside loaded districts."""
    rules = load_rules()
    index = load_districts()
    alerts = parse_active(load_fixture("alerts_active.json"))
    inside_rain = _make_point(precipitation=[3.0] * 24 + [0.0])  # Dehradun 30.3165, 78.0322
    outside_rain = ForecastPoint(
        lat=0.0,
        lon=0.0,
        hourly_ts=inside_rain.hourly_ts,
        precipitation_mm=[5.0] * 24 + [0.0],
        snowfall_cm=[0.0] * 25,
        wind_gusts_kmh=[0.0] * 25,
        temperature_c=[5.0] * 25,
        weather_code=[0] * 25,
    )

    hazards = build_hazards(alerts, [inside_rain, outside_rain], index, rules)
    dehradun_hazards = [h for h in hazards if h.district_code == "49"]
    assert {(h.hazard, h.level) for h in dehradun_hazards} == {
        ("heavy_rain", 1),
        ("landslide", 1),
    }
    assert all(h.district_code in {d.lgd_code for d in index.districts} for h in hazards)


def test_heavy_rain_threshold_boundary_at_below_above():
    """Rule: heavy_rain triggers at heavy_rain_24h_mm, not just below it."""
    rules = load_rules()
    threshold = float(rules.thresholds["heavy_rain_24h_mm"])
    eps = 0.05

    below = forecast_to_hazards(
        _make_point(hours=24, precipitation=[(threshold - eps) / 24] * 24), "49", rules
    )
    at_val = forecast_to_hazards(
        _make_point(hours=24, precipitation=[threshold / 24] * 24), "49", rules
    )
    above = forecast_to_hazards(
        _make_point(hours=24, precipitation=[(threshold + eps) / 24] * 24), "49", rules
    )

    assert below == []
    assert {(h.hazard, h.level) for h in at_val} == {("heavy_rain", 1), ("landslide", 1)}
    assert {(h.hazard, h.level) for h in above} == {("heavy_rain", 1), ("landslide", 1)}


def test_very_heavy_rain_threshold_boundary_at_below_above():
    """Rule: landslide level 2 triggers at very_heavy_rain_24h_mm, not just below it."""
    rules = load_rules()
    threshold = float(rules.thresholds["very_heavy_rain_24h_mm"])
    eps = 0.1

    below = forecast_to_hazards(
        _make_point(hours=24, precipitation=[(threshold - eps) / 24] * 24), "49", rules
    )
    at_val = forecast_to_hazards(
        _make_point(hours=24, precipitation=[threshold / 24] * 24), "49", rules
    )
    above = forecast_to_hazards(
        _make_point(hours=24, precipitation=[(threshold + eps) / 24] * 24), "49", rules
    )

    assert [h.level for h in below if h.hazard == "landslide"] == [1]
    assert [h.level for h in at_val if h.hazard == "landslide"] == [2]
    assert [h.level for h in above if h.hazard == "landslide"] == [2]


def test_snow_24h_threshold_boundary_at_below_above():
    """Rule: snow_blockage triggers at snow_blockage_24h_cm, not just below it."""
    rules = load_rules()
    threshold = float(rules.thresholds["snow_blockage_24h_cm"])
    eps = 0.1

    below = forecast_to_hazards(
        _make_point(hours=24, snowfall=[(threshold - eps) / 24] * 24), "49", rules
    )
    at_val = forecast_to_hazards(
        _make_point(hours=24, snowfall=[threshold / 24] * 24), "49", rules
    )
    above = forecast_to_hazards(
        _make_point(hours=24, snowfall=[(threshold + eps) / 24] * 24), "49", rules
    )

    assert below == []
    assert {(h.hazard, h.level) for h in at_val} == {("snow_blockage", 2)}
    assert {(h.hazard, h.level) for h in above} == {("snow_blockage", 2)}


def test_blizzard_hourly_snow_and_gust_boundaries():
    """Rule: blizzard triggers at blizzard_snow_hourly_cm or blizzard_gust_kmh with snow."""
    rules = load_rules()
    snow_thresh = float(rules.thresholds["blizzard_snow_hourly_cm"])
    gust_thresh = float(rules.thresholds["blizzard_gust_kmh"])

    snow_below = forecast_to_hazards(
        _make_point(snowfall=[snow_thresh - 0.1] + [0.0] * 24), "49", rules
    )
    snow_at = forecast_to_hazards(
        _make_point(snowfall=[snow_thresh] + [0.0] * 24), "49", rules
    )
    gust_below = forecast_to_hazards(
        _make_point(snowfall=[0.5] + [0.0] * 24, gusts=[gust_thresh - 0.1] + [0.0] * 24),
        "49",
        rules,
    )
    gust_at = forecast_to_hazards(
        _make_point(snowfall=[0.5] + [0.0] * 24, gusts=[gust_thresh] + [0.0] * 24),
        "49",
        rules,
    )
    gust_no_snow = forecast_to_hazards(
        _make_point(snowfall=[0.0] * 25, gusts=[gust_thresh + 5.0] + [0.0] * 24),
        "49",
        rules,
    )

    assert snow_below == []
    assert [(h.hazard, h.level) for h in snow_at] == [("blizzard", 3)]
    assert gust_below == []
    assert [(h.hazard, h.level) for h in gust_at] == [("blizzard", 3)]
    assert gust_no_snow == []


def test_risk_at_half_open_validity_window_boundaries():
    """Rule: hazard window is half-open [valid_from, valid_to)."""
    rules = load_rules()
    valid_from = START + timedelta(hours=2)
    valid_to = START + timedelta(hours=4)
    hazard = _make_hazard(hazard="flood", level=3, valid_from=valid_from, valid_to=valid_to)
    place = _make_place()

    assert risk_at(place, valid_from - timedelta(minutes=1), [hazard], rules).level == 0
    assert risk_at(place, valid_from, [hazard], rules).level == 3
    assert risk_at(place, valid_to - timedelta(minutes=1), [hazard], rules).level == 3
    assert risk_at(place, valid_to, [hazard], rules).level == 0


def test_elevation_gate_blocks_none_and_below_for_forecast_only():
    """Rule: forecast landslide/snow/blizzard gate on elevation; None fails; alerts never gated."""
    rules = load_rules()
    at = START + timedelta(minutes=30)
    forecast_hazards = [
        _make_hazard(hazard="landslide", level=2, source="forecast"),
        _make_hazard(hazard="snow_blockage", level=2, source="forecast"),
        _make_hazard(hazard="blizzard", level=3, source="forecast"),
    ]
    alert_hazard = [_make_hazard(hazard="blizzard", level=3, source="alert")]

    unknown = _make_place(elevation_m=None)
    low = _make_place(elevation_m=499.0)
    mid = _make_place(elevation_m=1999.0)
    high = _make_place(elevation_m=2000.0)

    assert risk_at(unknown, at, forecast_hazards, rules).level == 0
    assert risk_at(low, at, forecast_hazards, rules).level == 0
    assert risk_at(mid, at, forecast_hazards, rules).level == 2
    assert risk_at(high, at, forecast_hazards, rules).level == 3
    assert risk_at(unknown, at, alert_hazard, rules).level == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [429, 502, 503, 504])
async def test_http_client_retries_transient_statuses_up_to_three_times(monkeypatch, status_code):
    """Rule: 429, 502, 503 and 504 retry up to 3 tries and raise ProviderError on failure."""
    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("tenacity.nap.time.sleep", lambda _s: None)
    monkeypatch.setattr("asyncio.sleep", fast_sleep)

    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://example.test/retry").mock(
            return_value=httpx.Response(status_code, text="error")
        )
        client = HttpClient(session_factory=_memory_factory(), min_intervals={})
        try:
            with pytest.raises(ProviderError):
                await client.get_json("https://example.test/retry", cache_ttl=0)
        finally:
            await client.aclose()

    assert route.call_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [400, 404])
async def test_http_client_does_not_retry_client_errors(status_code):
    """Rule: 400 and 404 do not retry and raise ProviderError immediately."""
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://example.test/fail").mock(
            return_value=httpx.Response(status_code, text="client error")
        )
        client = HttpClient(session_factory=_memory_factory(), min_intervals={})
        try:
            with pytest.raises(ProviderError):
                await client.get_json("https://example.test/fail", cache_ttl=0)
        finally:
            await client.aclose()

    assert route.call_count == 1


@pytest.mark.asyncio
async def test_http_client_cache_fresh_expired_and_param_keys(monkeypatch):
    """Rule: cache serves fresh entries, refetches expired ones, and separates params."""
    now = [START]
    monkeypatch.setattr("app.providers.http.utcnow", lambda: now[0])
    factory = _memory_factory()

    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://example.test/cache").mock(
            side_effect=[
                httpx.Response(200, json={"v": 1}),
                httpx.Response(200, json={"v": 2}),
                httpx.Response(200, json={"v": 3}),
            ]
        )
        client = HttpClient(session_factory=factory, min_intervals={})
        try:
            first = await client.get_json(
                "https://example.test/cache", params={"q": "a"}, cache_ttl=60
            )
            cached = await client.get_json(
                "https://example.test/cache", params={"q": "a"}, cache_ttl=60
            )
            now[0] = START + timedelta(seconds=61)
            refetched = await client.get_json(
                "https://example.test/cache", params={"q": "a"}, cache_ttl=60
            )
            other = await client.get_json(
                "https://example.test/cache", params={"q": "b"}, cache_ttl=60
            )
        finally:
            await client.aclose()

    assert first == {"v": 1}
    assert cached == {"v": 1}
    assert refetched == {"v": 2}
    assert other == {"v": 3}
    assert route.call_count == 3
    with factory() as session:
        assert session.query(HttpCache).count() == 2


def test_parse_forecast_block_null_values_become_zero_and_length_mismatch_raises():
    """Rule: null hourly values become 0.0; mismatched hourly series raises ProviderError."""
    block = {
        "hourly": {
            "time": ["2026-12-21T00:00", "2026-12-21T01:00"],
            "precipitation": [None, 2.5],
            "snowfall": [None, None],
            "wind_gusts_10m": [10.0, None],
            "temperature_2m": [None, 12.0],
            "weather_code": [None, 96],
        }
    }
    parsed = parse_forecast_block(block, 30.3, 78.0)
    assert parsed.precipitation_mm == [0.0, 2.5]
    assert parsed.snowfall_cm == [0.0, 0.0]
    assert parsed.wind_gusts_kmh == [10.0, 0.0]
    assert parsed.temperature_c == [0.0, 12.0]
    assert parsed.weather_code == [0, 96]

    bad_block = {
        "hourly": {
            "time": ["2026-12-21T00:00", "2026-12-21T01:00"],
            "precipitation": [1.0],
            "snowfall": [0.0, 0.0],
            "wind_gusts_10m": [0.0, 0.0],
            "temperature_2m": [0.0, 0.0],
            "weather_code": [0, 0],
        }
    }
    with pytest.raises(ProviderError):
        parse_forecast_block(bad_block, 30.3, 78.0)


@pytest.mark.asyncio
async def test_openmeteo_wrong_grid_block_count_raises():
    """Rule: Open-Meteo response with wrong grid block count raises ProviderError."""
    fixture = load_fixture("openmeteo_forecast.json")
    with respx.mock(assert_all_called=True) as mock:
        mock.get(FORECAST_URL).mock(return_value=httpx.Response(200, json=[fixture]))
        client = HttpClient(session_factory=_memory_factory(), min_intervals={})
        try:
            provider = OpenMeteoWeatherProvider(client)
            with pytest.raises(ProviderError):
                await provider.fetch_hourly([(30.31, 78.03), (31.10, 77.17)])
        finally:
            await client.aclose()


def test_parse_active_missing_success_raises_and_multi_district_gets_suffix():
    """Rule: alert payload without success raises; multi-district alert gets unique ids."""
    with pytest.raises(ProviderError):
        parse_active({"data": []})

    payload = {
        "success": True,
        "data": [
            {
                "id": "ALERT-9",
                "sent": "2026-12-21T09:00:00+00:00",
                "info": [
                    {
                        "language": "en-IN",
                        "event": "Landslide",
                        "headline": "Landslide warning",
                        "severity": "Severe",
                        "effective": "2026-12-21T09:00:00+00:00",
                        "expires": "2026-12-21T15:00:00+00:00",
                        "areas": [
                            {
                                "lgd": {
                                    "state": "Uttarakhand",
                                    "districts": [
                                        {"code": "49", "name": "Dehradun"},
                                        {"code": "54", "name": "Rudraprayag"},
                                    ],
                                }
                            }
                        ],
                    }
                ],
            }
        ],
    }
    parsed = parse_active(payload)
    assert [a.alert_id for a in parsed] == ["ALERT-9:0", "ALERT-9:1"]
    assert [a.district for a in parsed] == ["Dehradun", "Rudraprayag"]


def test_parse_overpass_edge_cases():
    """Rule: missing elements raises, way center parsed, worship->temple, nameless skipped."""
    with pytest.raises(ProviderError):
        parse_overpass({"version": 0.6})

    payload = {
        "elements": [
            {"type": "node", "id": 1, "lat": 30.3, "lon": 78.0, "tags": {"tourism": "museum"}},
            {
                "type": "way",
                "id": 2,
                "center": {"lat": 30.35, "lon": 78.05},
                "tags": {"name": "Ancient Shrine", "amenity": "place_of_worship"},
            },
        ]
    }
    pois = parse_overpass(payload)
    assert len(pois) == 1
    assert pois[0].osm_id == "way/2"
    assert pois[0].name == "Ancient Shrine"
    assert pois[0].category == "temple"
    assert (pois[0].lat, pois[0].lon) == (30.35, 78.05)


def test_district_matching_resolves_duplicate_name_by_state_and_counts_ambiguous():
    """Rule: same district name in two states resolves by state; without state is unmatched."""
    geom = {
        "type": "Polygon",
        "coordinates": [[[76.0, 31.0], [77.0, 31.0], [77.0, 32.0], [76.0, 32.0], [76.0, 31.0]]],
    }
    hp = District(lgd_code="15", name="Bilaspur", state="Himachal Pradesh", geometry=geom)
    cg = District(lgd_code="375", name="Bilaspur", state="Chhattisgarh", geometry=geom)
    index = DistrictIndex([hp, cg])

    assert index.match(None, "Bilaspur", "Himachal Pradesh") == hp
    assert index.match(None, "Bilaspur", "Chhattisgarh") == cg
    assert index.match(None, "Bilaspur", None) is None
    assert index.unmatched_total == 1
    assert index.unmatched_counts["Bilaspur"] == 1


def test_visit_minutes_defaults_and_fallback_from_rules():
    """Rule: RiskRules.visit_minutes returns each configured category default and fallback."""
    rules = load_rules()
    configured = rules.data["visit_minutes"]
    assert rules.visit_minutes("viewpoint") == int(configured["viewpoint"])
    assert rules.visit_minutes("fort") == int(configured["fort"])
    assert rules.visit_minutes("museum") == int(configured["museum"])
    assert rules.visit_minutes("temple") == int(configured["temple"])
    assert rules.visit_minutes("trek_start") == int(configured["trek_start"])
    assert rules.visit_minutes("attraction") == int(configured["attraction"])
    assert rules.visit_minutes("park") == int(configured["park"])
    assert rules.visit_minutes("waterfall") == int(configured["waterfall"])
    assert rules.visit_minutes("unknown_category") == int(configured["default"])
    assert json.dumps(rules.visit_minutes("unknown_category")) == str(int(configured["default"]))
