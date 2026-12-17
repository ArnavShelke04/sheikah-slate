"""Fixture loader for MOCK_MODE and offline tests."""

import json
from typing import Any

from app.config import DATA_DIR

FIXTURES_DIR = DATA_DIR / "fixtures"


def fixture_path(name: str):
    return FIXTURES_DIR / name


def load_fixture(name: str) -> Any:
    return json.loads(fixture_path(name).read_text())


def fixture_text(name: str) -> str:
    return fixture_path(name).read_text()
