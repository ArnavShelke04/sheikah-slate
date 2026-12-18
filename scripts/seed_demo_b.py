"""Seed B's offline demo places and district polygons into the local DB."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import DATA_DIR
from app.db import get_session_factory, init_db
from app.models import Place
from app.risk.districts import load_districts, store_districts

DEMO_PLACES_PATH = DATA_DIR / "demo_places_b.json"


def seed_demo_places() -> int:
    init_db()
    payload = json.loads(DEMO_PLACES_PATH.read_text())
    if not isinstance(payload, list) or not payload:
        raise ValueError("demo places file must hold a non-empty list")
    session_factory = get_session_factory()
    added = 0
    with session_factory() as session:
        store_districts(session, load_districts())
        existing = session.query(Place).all()
        for entry in payload:
            lat, lon = float(entry["lat"]), float(entry["lon"])
            match = next(
                (
                    place
                    for place in existing
                    if place.name == entry["name"]
                    and abs(place.lat - lat) < 1e-4
                    and abs(place.lon - lon) < 1e-4
                ),
                None,
            )
            if match is not None:
                continue
            session.add(
                Place(
                    source=entry.get("source", "user"),
                    osm_id=entry.get("osm_id"),
                    name=entry["name"],
                    category=entry["category"],
                    lat=lat,
                    lon=lon,
                    district_code=str(entry["district_code"]),
                    elevation_m=entry.get("elevation_m"),
                    opening_hours=entry.get("opening_hours"),
                    visit_minutes=int(entry.get("visit_minutes", 60)),
                    base_score=float(entry.get("base_score", 0.0)),
                )
            )
            added += 1
        session.commit()
        total = session.query(Place).count()
    print(f"Seeded {added} demo places ({total} total places in database)")
    return added


if __name__ == "__main__":
    seed_demo_places()
