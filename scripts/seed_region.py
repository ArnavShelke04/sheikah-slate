"""Seed places for Uttarakhand and Himachal Pradesh (M3 / A2).

Usage:
    uv run python scripts/seed_region.py          # load committed offline seed into DB
    uv run python scripts/seed_region.py --live   # query Overpass tile-by-tile (2 s gap)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from shapely.geometry import box, shape

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.places import seed_places_from_file  # noqa: E402
from app.config import DATA_DIR, get_settings  # noqa: E402
from app.db import get_session_factory, init_db  # noqa: E402
from app.models import Place  # noqa: E402
from app.planner.hours import parse_opening_hours  # noqa: E402
from app.providers import build_providers  # noqa: E402
from app.providers.base import Poi  # noqa: E402
from app.providers.http import ProviderError  # noqa: E402
from app.risk.districts import DistrictIndex, load_districts, norm_name  # noqa: E402
from app.risk.rules import RiskRules, load_rules  # noqa: E402

SEED_DIR = DATA_DIR / "seed"
SEED_FILE = SEED_DIR / "places_2026-12-18.json"
DEFAULT_HOURS = "09:00-18:00"
OVERPASS_TILE_GAP_SECONDS = 2.0
DEDUPE_RADIUS_METERS = 50.0

CATEGORY_BASE_SCORES: dict[str, float] = {
    "fort": 8.0,
    "castle": 8.0,
    "museum": 7.5,
    "archaeological_site": 7.5,
    "waterfall": 7.5,
    "peak": 7.5,
    "nature_reserve": 7.5,
    "temple": 7.0,
    "viewpoint": 7.0,
    "attraction": 6.5,
    "monument": 6.5,
    "ruins": 6.5,
    "hot_spring": 7.0,
    "cave_entrance": 6.5,
    "gallery": 6.5,
    "park": 6.0,
    "zoo": 6.5,
    "theme_park": 6.5,
    "memorial": 6.0,
    "beach": 6.0,
}

_HHMM_RANGE_RE = re.compile(r"(\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2})")


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    earth_m = 6_371_008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * earth_m * math.asin(min(1.0, math.sqrt(a)))


def build_tiles(
    index: DistrictIndex, step_deg: float = 0.75
) -> list[tuple[float, float, float, float]]:
    """Build bounding-box tiles covering the loaded districts."""
    if step_deg <= 0:
        raise ValueError("step_deg must be positive")
    shapes = [shape(d.geometry) for d in index.districts]
    bounds = [s.bounds for s in shapes]
    min_lon = min(b[0] for b in bounds)
    min_lat = min(b[1] for b in bounds)
    max_lon = max(b[2] for b in bounds)
    max_lat = max(b[3] for b in bounds)

    tiles: list[tuple[float, float, float, float]] = []
    lat = min_lat
    while lat < max_lat:
        next_lat = min(lat + step_deg, max_lat)
        lon = min_lon
        while lon < max_lon:
            next_lon = min(lon + step_deg, max_lon)
            tile_box = box(lon, lat, next_lon, next_lat)
            if any(tile_box.intersects(poly) for poly in shapes):
                tiles.append(
                    (round(lat, 4), round(lon, 4), round(next_lat, 4), round(next_lon, 4))
                )
            lon = next_lon
        lat = next_lat
    return tiles


def _tag_bonus(poi: Poi) -> float:
    tags = poi.tags or {}
    bonus = 0.0
    for key in ("wikidata", "wikipedia", "website", "opening_hours"):
        if tags.get(key):
            bonus += 0.5
    return bonus


def score_poi(poi: Poi) -> float:
    base = CATEGORY_BASE_SCORES.get((poi.category or "").lower(), 5.5)
    return round(base + _tag_bonus(poi), 2)


def dedupe_pois(pois: list[Poi], radius_m: float = DEDUPE_RADIUS_METERS) -> list[Poi]:
    """Deduplicate POIs with the same normalised name within ``radius_m``."""
    kept: list[Poi] = []
    for poi in pois:
        key = norm_name(poi.name)
        if not key:
            continue
        duplicate_idx = None
        for idx, existing in enumerate(kept):
            if norm_name(existing.name) != key:
                continue
            if _haversine_meters(existing.lat, existing.lon, poi.lat, poi.lon) <= radius_m:
                duplicate_idx = idx
                break
        if duplicate_idx is None:
            kept.append(poi)
        elif score_poi(poi) > score_poi(kept[duplicate_idx]):
            kept[duplicate_idx] = poi
    return kept


def normalize_opening_hours(raw: str | None) -> str:
    """Convert OSM opening_hours to HH:MM-HH:MM ranges, falling back to 09:00-18:00."""
    if not raw or not str(raw).strip():
        return DEFAULT_HOURS
    text = str(raw).strip()
    if text == "24/7":
        return "00:00-24:00"
    matches = _HHMM_RANGE_RE.findall(text)
    if matches:
        normalized: list[str] = []
        for match in matches:
            start, end = [part.strip() for part in match.split("-", 1)]
            sh, sm = [int(x) for x in start.split(":")]
            eh, em = [int(x) for x in end.split(":")]
            normalized.append(f"{sh:02d}:{sm:02d}-{eh:02d}:{em:02d}")
        candidate = ",".join(normalized)
        parsed = parse_opening_hours(candidate)
        if parsed != [(9 * 60, 18 * 60)] or candidate == DEFAULT_HOURS:
            return candidate
    return DEFAULT_HOURS


def parse_elevation(raw: object) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    if not match:
        return None
    return float(match.group(0))


def process_pois(
    pois: list[Poi],
    index: DistrictIndex,
    rules: RiskRules,
) -> list[dict]:
    """Filter to loaded districts, dedupe, score, and fill metadata."""
    deduped = dedupe_pois(pois)
    records: list[dict] = []
    for poi in deduped:
        district = index.district_at(poi.lat, poi.lon)
        if district is None:
            continue
        tags = poi.tags or {}
        records.append(
            {
                "source": "osm",
                "osm_id": poi.osm_id,
                "name": poi.name,
                "category": poi.category,
                "lat": round(float(poi.lat), 6),
                "lon": round(float(poi.lon), 6),
                "district_code": district.lgd_code,
                "elevation_m": parse_elevation(tags.get("ele")),
                "opening_hours": normalize_opening_hours(tags.get("opening_hours")),
                "visit_minutes": rules.visit_minutes(poi.category),
                "base_score": score_poi(poi),
            }
        )
    records.sort(key=lambda item: (-float(item["base_score"]), item["name"]))
    return records


async def _fetch_tile_resilient(
    poi_provider,
    south: float,
    west: float,
    north: float,
    east: float,
    sleep_fn: Callable[[float], Awaitable[None]],
    depth: int = 0,
) -> list[Poi]:
    try:
        return await poi_provider.fetch_bbox(south, west, north, east)
    except ProviderError as exc:
        if depth < 1 and (north - south) > 0.35 and (east - west) > 0.35:
            mid_lat = round((south + north) / 2.0, 4)
            mid_lon = round((west + east) / 2.0, 4)
            sub_tiles = [
                (south, west, mid_lat, mid_lon),
                (south, mid_lon, mid_lat, east),
                (mid_lat, west, north, mid_lon),
                (mid_lat, mid_lon, north, east),
            ]
            out: list[Poi] = []
            for s, w, n, e in sub_tiles:
                await sleep_fn(OVERPASS_TILE_GAP_SECONDS)
                out.extend(
                    await _fetch_tile_resilient(
                        poi_provider, s, w, n, e, sleep_fn, depth=depth + 1
                    )
                )
            return out
        print(f"Skipping Overpass tile ({south},{west},{north},{east}): {exc}", file=sys.stderr)
        return []


async def seed_from_overpass(
    poi_provider,
    *,
    tiles: list[tuple[float, float, float, float]] | None = None,
    index: DistrictIndex | None = None,
    rules: RiskRules | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    weather_provider=None,
) -> list[dict]:
    """Query Overpass tile-by-tile with a 2 s gap and process POIs."""
    index = index or load_districts()
    rules = rules or load_rules()
    tiles = tiles if tiles is not None else build_tiles(index)
    all_pois: list[Poi] = []
    for idx, (south, west, north, east) in enumerate(tiles):
        if idx > 0:
            await sleep_fn(OVERPASS_TILE_GAP_SECONDS)
        found = await _fetch_tile_resilient(
            poi_provider, south, west, north, east, sleep_fn
        )
        all_pois.extend(found)
        if sleep_fn is asyncio.sleep:
            print(
                f"[tile {idx + 1}/{len(tiles)}] ({south},{west})->({north},{east}): "
                f"{len(found)} raw POIs",
                flush=True,
            )
    records = process_pois(all_pois, index, rules)
    if weather_provider is not None:
        missing = [r for r in records if r["elevation_m"] is None]
        if missing:
            elevations = await weather_provider.fetch_elevation(
                [(r["lat"], r["lon"]) for r in missing]
            )
            for rec, elev in zip(missing, elevations, strict=False):
                rec["elevation_m"] = float(elev)
    return records


def seed_into_db(session, path: Path = SEED_FILE) -> int:
    """Load district polygons and seed places from JSON into SQLite idempotently."""
    return seed_places_from_file(session, path, dedupe_radius_m=DEDUPE_RADIUS_METERS)


async def _run_live(output_path: Path) -> None:
    settings = get_settings().model_copy(update={"mock_mode": False})
    providers = build_providers(settings)
    try:
        records = await seed_from_overpass(
            providers.pois,
            weather_provider=providers.weather,
        )
    finally:
        await providers.aclose()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(records, indent=2), encoding="utf-8")
    print(f"Wrote {len(records)} seeded places to {output_path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed Uttarakhand & Himachal Pradesh places.")
    parser.add_argument("--live", action="store_true", help="Fetch live Overpass tiles.")
    parser.add_argument("--output", type=Path, default=SEED_FILE, help="Seed JSON path.")
    args = parser.parse_args(argv)

    init_db()
    if args.live:
        asyncio.run(_run_live(args.output))
    with get_session_factory()() as session:
        added = seed_into_db(session, args.output)
        total = session.query(Place).count()
    print(f"Seeded {added} new places ({total} total)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
