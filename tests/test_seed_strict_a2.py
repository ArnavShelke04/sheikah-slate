"""Strict spec replacements for weak A2 seed tests."""

from __future__ import annotations

import json
from collections import Counter

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.places import get_places, seed_places_from_file
from app.models import Base
from app.providers.base import Poi
from app.risk.districts import load_districts
from app.risk.rules import load_rules
from scripts.seed_region import SEED_FILE, build_tiles, seed_from_overpass

EXPECTED_TILES = [
    (28.7228, 77.5946, 29.7228, 78.5946),
    (28.7228, 78.5946, 29.7228, 79.5946),
    (28.7228, 79.5946, 29.7228, 80.5946),
    (29.7228, 76.5946, 30.7228, 77.5946),
    (29.7228, 77.5946, 30.7228, 78.5946),
    (29.7228, 78.5946, 30.7228, 79.5946),
    (29.7228, 79.5946, 30.7228, 80.5946),
    (29.7228, 80.5946, 30.7228, 81.0466),
    (30.7228, 75.5946, 31.7228, 76.5946),
    (30.7228, 76.5946, 31.7228, 77.5946),
    (30.7228, 77.5946, 31.7228, 78.5946),
    (30.7228, 78.5946, 31.7228, 79.5946),
    (30.7228, 79.5946, 31.7228, 80.5946),
    (31.7228, 75.5946, 32.7228, 76.5946),
    (31.7228, 76.5946, 32.7228, 77.5946),
    (31.7228, 77.5946, 32.7228, 78.5946),
    (31.7228, 78.5946, 32.7228, 79.5946),
    (32.7228, 75.5946, 33.2564, 76.5946),
    (32.7228, 76.5946, 33.2564, 77.5946),
    (32.7228, 77.5946, 33.2564, 78.5946),
]
EXPECTED_DISTRICTS = [
    "15",
    "16",
    "17",
    "18",
    "19",
    "20",
    "21",
    "22",
    "23",
    "24",
    "25",
    "26",
    "45",
    "46",
    "47",
    "48",
    "49",
    "50",
    "51",
    "52",
    "53",
    "54",
    "55",
    "56",
    "57",
]
EXPECTED_DEHRADUN_BBOX_NAMES = [
    "Mussoorie WLS",
    "14 R(S)",
    "PROPOSED SITE",
    "Timber Engineering Museum",
    "Benog Tibba",
    "Doon Valley Viewpoint",
    "George Everest House",
    "George Everest Peak",
    "Jharipani Waterfall",
    "Kappu View Point",
    "Khalanga War Memorial",
    "Lal Tibba",
    "Aeroplane",
    "Balaji dham ( Hanuman Mandir )",
    "Children",
    "FUN AND FOOD",
    "Guccupani Robbers Cave",
    "Highh Fly Adventure",
    "Khalanga Park",
]


def _memory_session() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return Session(engine)


def _seed_payload() -> list[dict]:
    return json.loads(SEED_FILE.read_text(encoding="utf-8"))


def _seed_file_metadata() -> dict:
    data = _seed_payload()
    return {
        "count": len(data),
        "sources": dict(Counter(entry["source"] for entry in data)),
        "districts": sorted({entry["district_code"] for entry in data}),
        "missing_district": [entry["name"] for entry in data if not entry["district_code"]],
        "missing_opening": [entry["name"] for entry in data if not entry["opening_hours"]],
        "missing_elevation": [entry["name"] for entry in data if entry["elevation_m"] is None],
        "nonpositive_score": [entry["name"] for entry in data if float(entry["base_score"]) <= 0],
    }


def _seeded_db_summary() -> dict:
    with _memory_session() as session:
        added = seed_places_from_file(session, SEED_FILE)
        all_places = get_places(session)
        dehradun = get_places(session, bbox=(30.2, 77.9, 30.5, 78.2))
        return {
            "added": added,
            "count": len(all_places),
            "missing_district": [p.name for p in all_places if not p.district_code],
            "min_score": min(p.base_score for p in all_places),
            "max_score": max(p.base_score for p in all_places),
            "dehradun_names": [p.name for p in dehradun],
            "dehradun_outside": [
                p.name for p in dehradun if not (30.2 <= p.lat <= 30.5 and 77.9 <= p.lon <= 78.2)
            ],
        }


class _SequencePoiProvider:
    def __init__(self) -> None:
        self.responses = [
            [
                Poi(
                    osm_id="node/100",
                    name="FRI Dehradun",
                    category="museum",
                    lat=30.3465,
                    lon=78.0175,
                    tags={"tourism": "museum", "ele": "650"},
                )
            ],
            [],
            [],
        ]
        self.calls: list[tuple[float, float, float, float]] = []

    async def fetch_bbox(self, south, west, north, east):
        self.calls.append((south, west, north, east))
        return self.responses.pop(0)


def test_build_tiles_exact_demo_state_grid():
    """Rule A2: 1-degree tiling covers exactly the 20 Uttarakhand/HP intersected tiles."""
    tiles = build_tiles(load_districts(), step_deg=1.0)

    assert tiles == EXPECTED_TILES


def test_seed_file_has_exact_count_sources_and_complete_metadata():
    """Rule A2: committed seed has 300 complete entries across all 25 districts."""
    metadata = _seed_file_metadata()

    assert metadata == {
        "count": 300,
        "sources": {"osm": 298, "user": 2},
        "districts": EXPECTED_DISTRICTS,
        "missing_district": [],
        "missing_opening": [],
        "missing_elevation": [],
        "nonpositive_score": [],
    }


def test_seed_into_db_loads_exact_300_places_and_dehradun_bbox():
    """Rule A2: loading the committed seed yields exact 300 rows and 19 bbox rows."""
    summary = _seeded_db_summary()

    assert summary == {
        "added": 300,
        "count": 300,
        "missing_district": [],
        "min_score": 5.5,
        "max_score": 8.5,
        "dehradun_names": EXPECTED_DEHRADUN_BBOX_NAMES,
        "dehradun_outside": [],
    }


async def _seed_from_overpass_records() -> tuple[list, list, list, list[float]]:
    provider = _SequencePoiProvider()
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    tiles = [
        (30.0, 77.5, 30.8, 78.5),
        (30.8, 77.5, 31.6, 78.5),
        (31.6, 77.5, 32.4, 78.5),
    ]
    records = await seed_from_overpass(
        provider,
        tiles=tiles,
        index=load_districts(),
        rules=load_rules(),
        sleep_fn=fake_sleep,
    )
    return provider.calls, sleeps, records, tiles


def test_seed_from_overpass_uses_exact_tiles_sleeps_and_processed_record():
    """Rule A2: Overpass queries the three tiles with 2 s gaps and exact record fields."""
    calls, sleeps, records, tiles = _run_seed_from_overpass()
    rules = load_rules()

    assert calls == tiles
    assert sleeps == [2.0, 2.0]
    assert records == [
        {
            "source": "osm",
            "osm_id": "node/100",
            "name": "FRI Dehradun",
            "category": "museum",
            "lat": 30.3465,
            "lon": 78.0175,
            "district_code": "49",
            "elevation_m": 650.0,
            "opening_hours": "09:00-18:00",
            "visit_minutes": rules.visit_minutes("museum"),
            "base_score": 7.5,
        }
    ]


def _run_seed_from_overpass():
    import asyncio

    return asyncio.run(_seed_from_overpass_records())
