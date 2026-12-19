"""A2: maps.mail.ru fallback mirror for Overpass."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.models import Base
from app.providers.http import HttpClient
from app.providers.osm_overpass import FALLBACK_OVERPASS_URLS, OverpassPoiProvider

MAIL_RU = "https://maps.mail.ru/osm/tools/overpass/api/interpreter"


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


def test_fallback_urls_keep_mail_ru_between_primary_and_private_coffee():
    assert FALLBACK_OVERPASS_URLS == (
        "https://overpass-api.de/api/interpreter",
        MAIL_RU,
        "https://overpass.private.coffee/api/interpreter",
    )


@pytest.mark.asyncio
async def test_overpass_uses_mail_ru_after_primary_fallback_fails(monkeypatch):
    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", fast_sleep)
    settings = Settings(
        overpass_url="https://custom-overpass.test/api/interpreter",
        mock_mode=False,
    )
    fixture = json.loads(Path("data/fixtures/overpass_pois.json").read_text(encoding="utf-8"))
    private_url = "https://overpass.private.coffee/api/interpreter"
    with respx.mock(assert_all_called=False) as mock:
        primary = mock.post(settings.overpass_url).mock(
            return_value=httpx.Response(503, text="busy")
        )
        overpass_de = mock.post(FALLBACK_OVERPASS_URLS[0]).mock(
            return_value=httpx.Response(503, text="busy")
        )
        mail_ru = mock.post(MAIL_RU).mock(
            return_value=httpx.Response(200, json=fixture)
        )
        private = mock.post(private_url).mock(
            return_value=httpx.Response(200, json=fixture)
        )
        http = HttpClient(settings=settings, session_factory=_memory_factory(), min_intervals={})
        try:
            provider = OverpassPoiProvider(http, settings=settings)
            pois = await provider.fetch_bbox(30.30, 77.98, 30.36, 78.06)
        finally:
            await http.aclose()

    assert [poi.osm_id for poi in pois] == ["node/3068361908", "node/5094461427"]
    assert primary.call_count == 3
    assert overpass_de.call_count == 3
    assert mail_ru.call_count == 1
    assert private.call_count == 0
