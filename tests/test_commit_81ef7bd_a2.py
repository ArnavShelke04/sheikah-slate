"""Tests for behaviour added in commit 81ef7bd (A2 fix pass)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.itineraries import get_routing
from app.api.places import seed_places_from_file
from app.config import Settings
from app.main import create_app
from app.models import Base, Place
from app.providers.base import Poi
from app.providers.http import HttpClient, ProviderError
from app.providers.osm_overpass import FALLBACK_OVERPASS_URLS, OverpassPoiProvider
from app.providers.routing_estimated import build_routing_provider
from app.providers.routing_valhalla import ValhallaRoutingProvider, _encode_polyline6
from app.providers.weather_openmeteo import BATCH_SIZE, FORECAST_URL, OpenMeteoWeatherProvider
from app.risk.districts import District, DistrictIndex
from scripts.seed_region import _fetch_tile_resilient, build_tiles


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
            "osm_id": "node/7001",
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
            "osm_id": "node/7002",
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



def _place_names(session) -> list[str]:
    return [p.name for p in session.query(Place).order_by(Place.id).all()]


def _place_opening_hours(session) -> list[str]:
    return [p.opening_hours for p in session.query(Place).order_by(Place.id).all()]


def _poi_ids(pois) -> list[str]:
    return [p.osm_id for p in pois]


def _poi_names(pois) -> list[str]:
    return [p.name for p in pois]


def _mock_all_503(mock, urls: list[str], fail_overpass) -> None:
    for url in urls:
        mock.post(url).mock(side_effect=fail_overpass)


def _grid_points_100() -> list[tuple[float, float]]:
    return [(10.0 + i * 0.5, 78.0) for i in range(100)]


def _polygon(lon0: float, lat0: float, lon1: float, lat1: float) -> dict:
    return {
        "type": "Polygon",
        "coordinates": [
            [[lon0, lat0], [lon1, lat0], [lon1, lat1], [lon0, lat1], [lon0, lat0]]
        ],
    }


def _prepare_app_startup(monkeypatch, tmp_path: Path, routing):
    from scripts.seed_region import SEED_FILE

    data_dir = tmp_path / "data"
    seed_dir = data_dir / "seed"
    seed_dir.mkdir(parents=True)
    (seed_dir / SEED_FILE.name).write_text(json.dumps(_seed_payload()), encoding="utf-8")
    factory = _memory_factory()
    settings = Settings(db_path=tmp_path / "test.db", mock_mode=True, poll_on_startup=False)
    providers = _FakeProviders()
    monkeypatch.setattr("app.main.DATA_DIR", data_dir)
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    monkeypatch.setattr("app.main.init_db", lambda: None)
    monkeypatch.setattr("app.main.get_session_factory", lambda: factory)
    monkeypatch.setattr("app.main.build_providers", lambda _settings: providers)
    monkeypatch.setattr("app.main.build_routing_provider", lambda _settings: routing)
    monkeypatch.setattr(
        "app.planner.replanner.start_default_replanner", _async_noop
    )
    monkeypatch.setattr(
        "app.planner.replanner.stop_default_replanner", _async_noop
    )
    return factory


def test_seed_places_from_file_is_idempotent_and_dedupes(tmp_path):
    """Seed loading skips duplicate osm_id, same-name within 50 m, and reloads add nothing."""
    path = tmp_path / "places.json"
    path.write_text(
        json.dumps(
            [
                {
                    "source": "osm",
                    "osm_id": "node/100",
                    "name": "Alpha",
                    "category": "museum",
                    "lat": 30.32,
                    "lon": 78.04,
                    "district_code": "49",
                    "elevation_m": 650.0,
                    "base_score": 8.0,
                },
                {
                    "source": "osm",
                    "osm_id": "node/100",
                    "name": "Alpha Clone",
                    "category": "museum",
                    "lat": 30.32,
                    "lon": 78.04,
                    "district_code": "49",
                    "elevation_m": 650.0,
                    "base_score": 8.0,
                },
                {
                    "source": "osm",
                    "osm_id": "node/101",
                    "name": "alpha!",
                    "category": "museum",
                    "lat": 30.3201,
                    "lon": 78.04,
                    "district_code": "49",
                    "elevation_m": 650.0,
                    "base_score": 8.0,
                },
                {
                    "source": "osm",
                    "osm_id": "node/102",
                    "name": "Alpha",
                    "category": "viewpoint",
                    "lat": 30.33,
                    "lon": 78.04,
                    "district_code": "49",
                    "elevation_m": 660.0,
                    "base_score": 7.0,
                },
                {
                    "source": "osm",
                    "osm_id": "node/103",
                    "name": "Beta",
                    "category": "temple",
                    "lat": 30.32,
                    "lon": 78.04,
                    "district_code": "49",
                    "elevation_m": 650.0,
                    "base_score": 7.0,
                },
            ]
        ),
        encoding="utf-8",
    )
    session = _memory_factory()()
    try:
        first_added = seed_places_from_file(session, path)
        second_added = seed_places_from_file(session, path)
        names = _place_names(session)
        opening_hours = _place_opening_hours(session)
    finally:
        session.close()

    assert first_added == 3
    assert second_added == 0
    assert names == ["Alpha", "Alpha", "Beta"]
    assert opening_hours == ["09:00-18:00", "09:00-18:00", "09:00-18:00"]


def test_startup_auto_seed_runs_on_empty_db(monkeypatch, tmp_path):
    """Application startup seeds the committed place file when the DB is empty."""
    routing = object()
    factory = _prepare_app_startup(monkeypatch, tmp_path, routing)
    app = create_app()
    with TestClient(app) as client:
        response = client.get("/does-not-exist")
    with factory() as session:
        names = _place_names(session)

    assert response.status_code == 404
    assert names == ["Seed One", "Seed Two"]


def test_startup_auto_seed_skips_non_empty_db(monkeypatch, tmp_path):
    """Application startup does not seed when the place table already has a row."""
    routing = object()
    factory = _prepare_app_startup(monkeypatch, tmp_path, routing)
    with factory() as session:
        session.add(
            Place(
                source="user",
                name="Existing",
                category="museum",
                lat=30.32,
                lon=78.04,
                district_code="49",
                opening_hours="09:00-18:00",
                visit_minutes=30,
                base_score=5.0,
            )
        )
        session.commit()
    app = create_app()
    with TestClient(app):
        pass
    with factory() as session:
        names = _place_names(session)

    assert names == ["Existing"]


def test_lifespan_publishes_routing_provider_on_app_state(monkeypatch, tmp_path):
    """Lifespan stores the shared routing provider in app.state.routing."""
    routing = object()
    _prepare_app_startup(monkeypatch, tmp_path, routing)
    app = create_app()
    with TestClient(app):
        pass

    assert app.state.routing is routing


def test_get_routing_reuses_app_state_routing():
    """get_routing returns the app.state.routing instance instead of building a new one."""
    shared = object()
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(routing=shared))
    )

    assert get_routing(request) is shared


@pytest.mark.asyncio
async def test_overpass_uses_fallback_mirror_after_primary_failure(monkeypatch):
    """OverpassPoiProvider falls back through FALLBACK_OVERPASS_URLS on ProviderError."""
    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", fast_sleep)
    settings = Settings(
        overpass_url="https://custom-overpass.test/api/interpreter",
        mock_mode=False,
    )
    fixture = json.loads(Path("data/fixtures/overpass_pois.json").read_text(encoding="utf-8"))
    with respx.mock(assert_all_called=True) as mock:
        primary = mock.post(settings.overpass_url).mock(
            return_value=httpx.Response(503, text="busy")
        )
        fallback = mock.post(FALLBACK_OVERPASS_URLS[0]).mock(
            return_value=httpx.Response(200, json=fixture)
        )
        http = HttpClient(settings=settings, session_factory=_memory_factory(), min_intervals={})
        try:
            provider = OverpassPoiProvider(http, settings=settings)
            pois = await provider.fetch_bbox(30.30, 77.98, 30.36, 78.06)
        finally:
            await http.aclose()

    assert _poi_ids(pois) == ["node/3068361908", "node/5094461427"]
    assert primary.call_count == 3
    assert fallback.call_count == 1


@pytest.mark.asyncio
async def test_overpass_tries_every_fallback_mirror(monkeypatch):
    """All configured fallback mirrors are attempted in order before raising ProviderError."""
    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", fast_sleep)
    settings = Settings(
        overpass_url="https://custom-overpass.test/api/interpreter",
        mock_mode=False,
    )
    seen: list[str] = []

    def fail_overpass(request):
        seen.append(str(request.url))
        return httpx.Response(503, text="busy")

    fallback_urls = [settings.overpass_url, *FALLBACK_OVERPASS_URLS]
    with respx.mock(assert_all_called=True) as mock:
        _mock_all_503(mock, fallback_urls, fail_overpass)
        http = HttpClient(settings=settings, session_factory=_memory_factory(), min_intervals={})
        try:
            provider = OverpassPoiProvider(http, settings=settings)
            with pytest.raises(ProviderError):
                await provider.fetch_bbox(30.30, 77.98, 30.36, 78.06)
        finally:
            await http.aclose()

    assert len(set(seen)) == len(set(fallback_urls))
    assert set(seen) == set(fallback_urls)


def test_build_tiles_skips_tiles_that_miss_every_district():
    """Tiles in the bounding box gap between districts are not emitted."""
    index = DistrictIndex(
        [
            District("d1", "First", "State", _polygon(0.0, 0.0, 0.5, 0.5)),
            District("d2", "Second", "State", _polygon(2.1, 0.0, 2.5, 0.5)),
        ]
    )

    tiles = build_tiles(index, step_deg=1.0)

    assert tiles == [(0.0, 0.0, 0.5, 1.0), (0.0, 2.0, 0.5, 2.5)]


class _SplitTileProvider:
    def __init__(self, fail_threshold: float) -> None:
        self.fail_threshold = fail_threshold
        self.calls: list[tuple[float, float, float, float]] = []

    async def fetch_bbox(self, south, west, north, east):
        self.calls.append((south, west, north, east))
        if (north - south) > self.fail_threshold:
            raise ProviderError("response too large")
        return [
            Poi(
                osm_id=f"node/{int(south * 100)}{int(west * 100)}",
                name=f"POI {south},{west}",
                category="viewpoint",
                lat=south + 0.01,
                lon=west + 0.01,
                tags={},
            )
        ]


@pytest.mark.asyncio
async def test_fetch_tile_resilient_splits_failed_large_tile_into_four():
    """A failing tile larger than 0.35 degrees is retried as four sub-tiles with gaps."""
    provider = _SplitTileProvider(fail_threshold=0.75)
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    pois = await _fetch_tile_resilient(
        provider, 30.0, 78.0, 31.0, 79.0, fake_sleep
    )

    assert provider.calls == [
        (30.0, 78.0, 31.0, 79.0),
        (30.0, 78.0, 30.5, 78.5),
        (30.0, 78.5, 30.5, 79.0),
        (30.5, 78.0, 31.0, 78.5),
        (30.5, 78.5, 31.0, 79.0),
    ]
    assert _poi_names(pois) == [
        "POI 30.0,78.0",
        "POI 30.0,78.5",
        "POI 30.5,78.0",
        "POI 30.5,78.5",
    ]
    assert sleeps == [2.0, 2.0, 2.0, 2.0]


@pytest.mark.asyncio
async def test_fetch_tile_resilient_skips_small_failed_tile_without_splitting(capsys):
    """A failed tile at or below the 0.35 degree split floor is skipped, not subdivided."""
    provider = _SplitTileProvider(fail_threshold=0.0)
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    pois = await _fetch_tile_resilient(
        provider, 30.0, 78.0, 30.35, 78.35, fake_sleep
    )

    assert provider.calls == [(30.0, 78.0, 30.35, 78.35)]
    assert pois == []
    assert sleeps == []
    assert "Skipping Overpass tile" in capsys.readouterr().err


def _lat_csv(start: int, count: int) -> str:
    return ",".join(f"{10.0 + i * 0.5}" for i in range(start, start + count))


@pytest.mark.asyncio
async def test_open_meteo_forecast_batches_requests_at_fifty_cells(monkeypatch):
    """Open-Meteo forecast requests split 100 grid cells into two batches of 50."""
    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", fast_sleep)
    block = json.loads(Path("data/fixtures/openmeteo_forecast.json").read_text(encoding="utf-8"))
    points = _grid_points_100()
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get(FORECAST_URL).mock(
            return_value=httpx.Response(200, json=[block] * 50)
        )
        http = HttpClient(session_factory=_memory_factory(), min_intervals={})
        try:
            provider = OpenMeteoWeatherProvider(http, mock_mode=False)
            result = await provider.fetch_hourly(points)
        finally:
            await http.aclose()

    assert BATCH_SIZE == 50
    assert route.call_count == 2
    assert route.calls[0].request.url.params["latitude"] == _lat_csv(0, 50)
    assert route.calls[1].request.url.params["latitude"] == _lat_csv(50, 50)
    assert len(result) == 100
    assert result[0].lat == 10.0
    assert result[-1].lat == 59.5


@pytest.mark.asyncio
async def test_open_meteo_elevation_batches_requests_at_fifty_points(monkeypatch):
    """Open-Meteo elevation requests split 100 points into two batches of 50."""
    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", fast_sleep)
    points = _grid_points_100()
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://api.open-meteo.com/v1/elevation").mock(
            return_value=httpx.Response(200, json={"elevation": [100.0] * 50})
        )
        http = HttpClient(session_factory=_memory_factory(), min_intervals={})
        try:
            provider = OpenMeteoWeatherProvider(http, mock_mode=False)
            result = await provider.fetch_elevation(points)
        finally:
            await http.aclose()

    assert route.call_count == 2
    assert route.calls[0].request.url.params["latitude"] == _lat_csv(0, 50)
    assert route.calls[1].request.url.params["latitude"] == _lat_csv(50, 50)
    assert result == [100.0] * 100


@pytest.mark.asyncio
async def test_http_client_turns_invalid_json_body_into_provider_error():
    """A 200 response whose body is not JSON raises ProviderError, not ValueError."""
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://bad-json.test/data").mock(
            return_value=httpx.Response(
                200, text="not json", headers={"content-type": "text/plain"}
            )
        )
        http = HttpClient(session_factory=_memory_factory(), min_intervals={})
        try:
            with pytest.raises(ProviderError, match=r"GET https://bad-json.test/data failed"):
                await http.get_json("https://bad-json.test/data", cache_ttl=0)
        finally:
            await http.aclose()

    assert route.call_count == 1


@pytest.mark.asyncio
async def test_valhalla_cooldown_skips_valhalla_for_thirty_seconds_then_retries(monkeypatch):
    """A failed Valhalla call triggers a 30 s cooldown fallback, then retries Valhalla."""
    async def fast_sleep(_delay: float) -> None:
        return None

    now = [1000.0]
    monkeypatch.setattr("asyncio.sleep", fast_sleep)
    monkeypatch.setattr("app.providers.routing_valhalla.time.monotonic", lambda: now[0])
    shape = _encode_polyline6([(30.3, 78.0), (30.31, 78.01)])
    ok_body = {
        "trip": {
            "legs": [
                {"summary": {"time": 120.0, "length": 1.5}, "shape": shape}
            ]
        }
    }
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post("http://valhalla.test:8002/route").mock(
            side_effect=[
                httpx.Response(503, text="down"),
                httpx.Response(503, text="down"),
                httpx.Response(503, text="down"),
                httpx.Response(200, json=ok_body),
            ]
        )
        http = HttpClient(session_factory=_memory_factory(), min_intervals={})
        try:
            provider = ValhallaRoutingProvider(
                "http://valhalla.test:8002",
                http=http,
                session_factory=_memory_factory(),
                allow_osrm_fallback=False,
                unhealthy_cooldown_seconds=30.0,
            )
            first = await provider.route([(30.3, 78.0), (30.31, 78.01)])
            first_estimated = provider.estimated
            now[0] = 1029.9
            second = await provider.route([(30.3, 78.0), (30.32, 78.02)])
            second_estimated = provider.estimated
            calls_during_cooldown = route.call_count
            now[0] = 1030.0
            third = await provider.route([(30.3, 78.0), (30.33, 78.03)])
            third_estimated = provider.estimated
        finally:
            await http.aclose()

    assert first[0].estimated is True
    assert first_estimated is True
    assert second[0].estimated is True
    assert second_estimated is True
    assert calls_during_cooldown == 3
    assert third[0].estimated is False
    assert third[0].seconds == 120.0
    assert third[0].meters == 1500.0
    assert third_estimated is False
    assert route.call_count == 4


def test_build_routing_provider_sets_valhalla_thirty_second_cooldown():
    """ROUTING_PROVIDER=valhalla configures the 30 second unhealthy cooldown."""
    provider = build_routing_provider(
        Settings(routing_provider="valhalla", valhalla_url="http://valhalla:8002")
    )

    assert isinstance(provider, ValhallaRoutingProvider)
    assert provider.unhealthy_cooldown_seconds == 30.0
