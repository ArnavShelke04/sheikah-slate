"""A2: region tiling, Overpass POI processing, dedupe, scoring and offline seed loading."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.places import get_places
from app.models import Base, Place
from app.providers.base import Poi
from app.risk.districts import load_districts
from app.risk.rules import load_rules
from scripts.seed_region import (
    SEED_FILE,
    build_tiles,
    dedupe_pois,
    normalize_opening_hours,
    process_pois,
    score_poi,
    seed_from_overpass,
    seed_into_db,
)


def _memory_session() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return Session(engine)


def test_build_tiles_covers_demo_states_with_positive_area():
    """Rule A2: region tiling covers Uttarakhand & Himachal Pradesh."""
    index = load_districts()
    tiles = build_tiles(index, step_deg=1.0)
    assert len(tiles) >= 12
    assert all(south < north and west < east for south, west, north, east in tiles)


def test_dedupe_pois_merges_same_normalised_name_within_50m():
    """Rule A2: POIs with matching normalised name within 50 m are deduplicated."""
    first = Poi(
        osm_id="node/1",
        name="Kempty Falls!",
        category="waterfall",
        lat=30.4870,
        lon=78.0340,
        tags={"name": "Kempty Falls!", "natural": "waterfall"},
    )
    near_dup = Poi(
        osm_id="way/2",
        name="kempty falls",
        category="waterfall",
        lat=30.4872,  # ~22 m away
        lon=78.0340,
        tags={"name": "kempty falls", "natural": "waterfall", "wikidata": "Q123"},
    )
    far_same = Poi(
        osm_id="node/3",
        name="Kempty Falls",
        category="waterfall",
        lat=30.4950,  # ~890 m away
        lon=78.0340,
        tags={"name": "Kempty Falls", "natural": "waterfall"},
    )
    deduped = dedupe_pois([first, near_dup, far_same])
    assert len(deduped) == 2
    assert deduped[0].osm_id == "way/2"  # keeps higher-detail duplicate
    assert deduped[1].osm_id == "node/3"


def test_score_poi_and_normalize_opening_hours():
    """Rule A2: base_score rewards metadata; bad opening_hours falls back to 09:00-18:00."""
    plain = Poi(
        osm_id="node/1", name="Hill View", category="viewpoint", lat=30.3, lon=78.0, tags={}
    )
    rich = Poi(
        osm_id="node/2",
        name="State Museum",
        category="museum",
        lat=30.3,
        lon=78.0,
        tags={
            "wikidata": "Q1",
            "wikipedia": "en:Museum",
            "website": "https://example.org",
            "opening_hours": "09:30-17:30",
        },
    )
    assert score_poi(rich) > score_poi(plain)
    assert normalize_opening_hours("Mo-Su 08:00-19:00") == "08:00-19:00"
    assert normalize_opening_hours("24/7") == "00:00-24:00"
    assert normalize_opening_hours("by appointment") == "09:00-18:00"
    assert normalize_opening_hours(None) == "09:00-18:00"


def test_process_pois_assigns_district_elevation_and_visit_minutes():
    """Rule A2: processed POIs get district_code, elevation_m and default visit_minutes."""
    index = load_districts()
    rules = load_rules()
    inside = Poi(
        osm_id="node/10",
        name="Dehradun Museum",
        category="museum",
        lat=30.3403,
        lon=77.9954,
        tags={"ele": "650 m", "tourism": "museum"},
    )
    outside = Poi(
        osm_id="node/11",
        name="Ocean Point",
        category="viewpoint",
        lat=0.0,
        lon=0.0,
        tags={"tourism": "viewpoint"},
    )
    records = process_pois([inside, outside], index, rules)
    assert len(records) == 1
    rec = records[0]
    assert rec["district_code"] == "49"
    assert rec["elevation_m"] == 650.0
    assert rec["visit_minutes"] == rules.visit_minutes("museum")
    assert rec["opening_hours"] == "09:00-18:00"
    assert rec["base_score"] > 0


@pytest.mark.asyncio
async def test_seed_from_overpass_queries_one_tile_at_a_time_with_two_second_gap():
    """Rule A2: Overpass tiling sleeps 2 s between tiles and returns processed records."""
    sleeps: list[float] = []
    seen_tiles: list[tuple[float, float, float, float]] = []

    class _FakePoiProvider:
        async def fetch_bbox(self, south, west, north, east):
            seen_tiles.append((south, west, north, east))
            if len(seen_tiles) == 1:
                return [
                    Poi(
                        osm_id="node/100",
                        name="FRI Dehradun",
                        category="museum",
                        lat=30.3465,
                        lon=78.0175,
                        tags={"tourism": "museum", "ele": "650"},
                    )
                ]
            return []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    tiles = [(30.0, 77.5, 30.8, 78.5), (30.8, 77.5, 31.6, 78.5), (31.6, 77.5, 32.4, 78.5)]
    records = await seed_from_overpass(
        _FakePoiProvider(),
        tiles=tiles,
        index=load_districts(),
        rules=load_rules(),
        sleep_fn=fake_sleep,
    )
    assert seen_tiles == tiles
    assert sleeps == [2.0, 2.0]
    assert [r["name"] for r in records] == ["FRI Dehradun"]


def test_committed_seed_file_has_at_least_200_places_with_district_codes_and_loads_db():
    """Rule A2: committed seed file has >= 200 places, every one with district_code."""
    assert Path(SEED_FILE).exists()
    data = json.loads(Path(SEED_FILE).read_text(encoding="utf-8"))
    assert len(data) >= 200
    assert all(entry.get("district_code") for entry in data)
    assert all(entry.get("opening_hours") for entry in data)
    assert all(float(entry.get("base_score", 0)) > 0 for entry in data)

    with _memory_session() as session:
        count = seed_into_db(session, SEED_FILE)
        assert count >= 200
        all_places = get_places(session)
        assert len(all_places) >= 200
        assert all(isinstance(p, Place) and p.district_code for p in all_places)
        dehradun_box = get_places(session, bbox=(30.2, 77.9, 30.5, 78.2))
        assert len(dehradun_box) >= 1
        assert all(30.2 <= p.lat <= 30.5 and 77.9 <= p.lon <= 78.2 for p in dehradun_box)
