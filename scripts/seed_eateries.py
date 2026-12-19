"""Seed eateries for Uttarakhand and Himachal Pradesh (T2).

Usage:
    uv run python scripts/seed_eateries.py          # load committed offline seed into DB
    uv run python scripts/seed_eateries.py --live   # query Overpass tile-by-tile (2 s gap)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.eateries import seed_eateries_from_file  # noqa: E402
from app.config import DATA_DIR, get_settings  # noqa: E402
from app.db import get_session_factory, init_db  # noqa: E402
from app.models import Eatery  # noqa: E402
from app.planner.hours import parse_opening_hours  # noqa: E402
from app.planner.meals import load_meal_rules  # noqa: E402
from app.providers.http import HttpClient, ProviderError  # noqa: E402
from app.risk.districts import DistrictIndex, load_districts, norm_name  # noqa: E402
from scripts.seed_region import build_tiles  # noqa: E402

SEED_DIR = DATA_DIR / "seed"
SEED_FILE = SEED_DIR / "eateries_2026-12-19.json"
DEFAULT_HOURS = "09:00-21:00"
OVERPASS_TILE_GAP_SECONDS = 2.0
DEDUPE_RADIUS_METERS = 50.0
FALLBACK_OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)

EATERY_QUERY_TEMPLATE = """[out:json][timeout:60];
nwr["amenity"~"^(restaurant|cafe|fast_food)$"]["name"]({{bbox}});
out center tags;"""


def build_eatery_query(south: float, west: float, north: float, east: float) -> str:
    return EATERY_QUERY_TEMPLATE.replace(
        "{{bbox}}", f"{south},{west},{north},{east}"
    )


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    earth_m = 6_371_008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * earth_m * math.asin(min(1.0, math.sqrt(a)))


def normalize_opening_hours(raw: str | None) -> str:
    """Default missing or unparseable opening hours to 09:00-21:00."""
    default = str(load_meal_rules().get("default_opening_hours") or DEFAULT_HOURS)
    if not raw or not str(raw).strip():
        return default
    text = str(raw).strip()
    if text == "24/7":
        return "00:00-24:00"
    sentinel = "00:01-00:02"
    parsed = parse_opening_hours(text, fallback=sentinel)
    if parsed == [(1, 2)]:
        return default
    return text


def normalize_diet(value) -> str:
    tag = str(value or "unknown").strip().lower()
    return tag if tag in {"only", "yes", "no", "unknown"} else "unknown"


def parse_overpass_eateries(payload: dict) -> list[dict]:
    if not isinstance(payload, dict) or "elements" not in payload:
        raise ProviderError("Overpass payload has no elements (server error page?)")
    records: list[dict] = []
    for element in payload.get("elements") or []:
        tags = element.get("tags") or {}
        name = (tags.get("name") or "").strip()
        lat = element.get("lat")
        lon = element.get("lon")
        if lat is None or lon is None:
            center = element.get("center") or {}
            lat = center.get("lat")
            lon = center.get("lon")
        if not name or lat is None or lon is None:
            continue
        amenity = str(tags.get("amenity") or "restaurant")
        if amenity not in {"restaurant", "cafe", "fast_food"}:
            continue
        records.append(
            {
                "source": "osm",
                "osm_id": f"{element.get('type')}/{element.get('id')}",
                "name": name,
                "amenity": amenity,
                "cuisine": tags.get("cuisine"),
                "diet_veg": normalize_diet(tags.get("diet:vegetarian")),
                "lat": round(float(lat), 6),
                "lon": round(float(lon), 6),
                "opening_hours": normalize_opening_hours(tags.get("opening_hours")),
                "base_score": 6.0,
            }
        )
    return records


def dedupe_eateries(
    records: list[dict], radius_m: float = DEDUPE_RADIUS_METERS
) -> list[dict]:
    kept: list[dict] = []
    for record in records:
        key = norm_name(record["name"])
        duplicate = any(
            norm_name(existing["name"]) == key
            and _haversine_meters(
                existing["lat"], existing["lon"], record["lat"], record["lon"]
            )
            <= radius_m
            for existing in kept
        )
        if not duplicate:
            kept.append(record)
    return kept


def process_eateries(records: list[dict], index: DistrictIndex) -> list[dict]:
    processed: list[dict] = []
    for record in dedupe_eateries(records):
        district = index.district_at(record["lat"], record["lon"])
        record = dict(record)
        record["district_code"] = district.lgd_code if district else None
        if record["district_code"] is None:
            continue
        processed.append(record)
    processed.sort(key=lambda item: (item["name"].lower(), item["lat"], item["lon"]))
    return processed


async def _post_overpass(http: HttpClient, settings, query: str):
    urls = list(dict.fromkeys([settings.overpass_url, *FALLBACK_OVERPASS_URLS]))
    last_exc: ProviderError | None = None
    for url in urls:
        try:
            return await http.post_json(url, data={"data": query}, cache_ttl=86400)
        except ProviderError as exc:
            last_exc = exc
    assert last_exc is not None
    raise last_exc


async def _fetch_tile(
    http: HttpClient,
    settings,
    south: float,
    west: float,
    north: float,
    east: float,
) -> list[dict]:
    try:
        payload = await _post_overpass(
            http, settings, build_eatery_query(south, west, north, east)
        )
        return parse_overpass_eateries(payload)
    except ProviderError as exc:
        print(
            f"Skipping Overpass tile ({south},{west},{north},{east}): {exc}",
            file=sys.stderr,
        )
        return []


async def seed_from_overpass(
    http: HttpClient,
    *,
    tiles: list[tuple[float, float, float, float]] | None = None,
    index: DistrictIndex | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    settings=None,
) -> list[dict]:
    """Query Overpass tile-by-tile with a 2 s gap and process eateries."""
    settings = settings or get_settings()
    index = index or load_districts()
    tiles = tiles if tiles is not None else build_tiles(index)
    all_records: list[dict] = []
    for idx, (south, west, north, east) in enumerate(tiles):
        if idx > 0:
            await sleep_fn(OVERPASS_TILE_GAP_SECONDS)
        found = await _fetch_tile(http, settings, south, west, north, east)
        all_records.extend(found)
        if sleep_fn is asyncio.sleep:
            print(
                f"[tile {idx + 1}/{len(tiles)}] ({south},{west})->({north},{east}): "
                f"{len(found)} raw eateries",
                flush=True,
            )
    return process_eateries(all_records, index)


def seed_into_db(session, path: Path = SEED_FILE) -> int:
    return seed_eateries_from_file(session, path, dedupe_radius_m=DEDUPE_RADIUS_METERS)


async def _run_live(output_path: Path) -> None:
    settings = get_settings().model_copy(update={"mock_mode": False})
    http = HttpClient(settings)
    try:
        records = await seed_from_overpass(http, settings=settings)
    finally:
        await http.aclose()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(records, indent=2), encoding="utf-8")
    print(f"Wrote {len(records)} seeded eateries to {output_path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Seed Uttarakhand & Himachal Pradesh eateries."
    )
    parser.add_argument("--live", action="store_true", help="Fetch live Overpass tiles.")
    parser.add_argument("--output", type=Path, default=SEED_FILE, help="Seed JSON path.")
    args = parser.parse_args(argv)

    init_db()
    if args.live:
        asyncio.run(_run_live(args.output))
    with get_session_factory()() as session:
        added = seed_into_db(session, args.output)
        total = session.query(Eatery).count()
    print(f"Seeded {added} new eateries ({total} total)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
