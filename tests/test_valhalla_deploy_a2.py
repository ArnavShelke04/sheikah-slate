"""A2 fix pass: Valhalla deployment config, tile script and per-request estimated flag."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import pytest
import yaml

from app.config import Settings
from app.providers.routing_estimated import EstimatedRoutingProvider, build_routing_provider
from app.providers.routing_valhalla import ValhallaRoutingProvider

ROOT = Path(__file__).resolve().parents[1]


def _env_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key, value = stripped.split("=", 1)
            values[key] = value
    return values


def test_env_example_defaults_to_valhalla_and_documents_estimated_dev_fallback():
    env_text = (ROOT / ".env.example").read_text(encoding="utf-8")
    values = _env_values(ROOT / ".env.example")

    assert values["ROUTING_PROVIDER"] == "valhalla"
    assert "ROUTING_PROVIDER=estimated" in env_text
    assert "development" in env_text
    assert "estimated" in env_text


def test_docker_compose_agrees_on_valhalla_default():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))

    assert compose["services"]["app"]["environment"]["ROUTING_PROVIDER"] == (
        "${ROUTING_PROVIDER:-valhalla}"
    )


def test_user_data_agrees_with_deployed_valhalla_default():
    script = (ROOT / "deploy" / "user_data.sh").read_text(encoding="utf-8")

    assert "ROUTING_PROVIDER=valhalla" in script
    assert "ROUTING_PROVIDER=estimated" in script
    assert ".env.example" in script


def test_build_valhalla_tiles_script_is_runnable_and_covers_both_states():
    script_path = ROOT / "scripts" / "build_valhalla_tiles.sh"
    script = script_path.read_text(encoding="utf-8")

    assert os.access(script_path, os.X_OK)
    assert "northern-zone-latest.osm.pbf" in script
    assert "central-zone-latest.osm.pbf" in script
    assert "build_tar=True" in script
    assert "/custom_files" in script


def test_no_single_geofabrik_zone_covers_uttarakhand_and_himachal():
    script = (ROOT / "scripts" / "build_valhalla_tiles.sh").read_text(encoding="utf-8")

    assert "northern-zone contains Himachal Pradesh but NOT Uttarakhand" in script
    assert "central-zone contains Uttarakhand but NOT Himachal Pradesh" in script
    assert "does not publish state-level extracts" in script


def test_build_routing_provider_logs_estimated_fallback_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="app.providers.routing_estimated"):
        provider = build_routing_provider(Settings(routing_provider="estimated"))

    assert isinstance(provider, EstimatedRoutingProvider)
    assert "ROUTING_PROVIDER=estimated" in caplog.text
    assert "not Valhalla" in caplog.text


@pytest.mark.asyncio
async def test_valhalla_estimated_flag_is_isolated_between_concurrent_tasks():
    provider = ValhallaRoutingProvider(
        "http://valhalla.test:8002",
        settings=Settings(routing_provider="valhalla"),
        allow_osrm_fallback=False,
    )

    async def fallback_task() -> bool:
        provider.estimated = True
        ready.set()
        await release.wait()
        return provider.estimated

    async def healthy_task() -> bool:
        await ready.wait()
        seen = provider.estimated
        release.set()
        return seen

    ready = asyncio.Event()
    release = asyncio.Event()
    fallback_result, healthy_result = await asyncio.gather(
        asyncio.create_task(fallback_task()),
        asyncio.create_task(healthy_task()),
    )

    assert fallback_result is True
    assert healthy_result is False
    assert provider.estimated is False
