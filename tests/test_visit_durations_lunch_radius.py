"""Spec: every category gets adequate visit time; lunch search widens day by day."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

from app.planner.hours import load_time_rules
from app.planner.optimizer import PlanRequest
from app.planner.service import _lunch_radii, resolve_lunch_breaks
from app.providers.base import Poi
from app.risk.rules import load_rules

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "data" / "seed" / "places_2026-12-18.json"
START = datetime(2026, 12, 20, 9, 0)


def test_visit_minutes_theme_park_is_three_hours():
    """Rule visit_minutes: a theme park needs 180 minutes, not the 60 minute default."""
    assert load_rules().visit_minutes("theme_park") == 180


def test_visit_minutes_zoo_is_two_hours():
    """Rule visit_minutes: a zoo needs 120 minutes."""
    assert load_rules().visit_minutes("zoo") == 120


def test_visit_minutes_nature_reserve_is_two_hours():
    """Rule visit_minutes: wildlife sanctuaries need 120 minutes."""
    assert load_rules().visit_minutes("nature_reserve") == 120


def test_visit_minutes_castle_matches_fort():
    """Rule visit_minutes: a castle takes as long as a fort."""
    rules = load_rules()
    assert rules.visit_minutes("castle") == rules.visit_minutes("fort")


def test_visit_minutes_monument_is_half_an_hour():
    """Rule visit_minutes: a monument is a short stop."""
    assert load_rules().visit_minutes("monument") == 30


def test_visit_minutes_unknown_category_keeps_default():
    """Rule visit_minutes: an unlisted category still uses the YAML default."""
    rules = load_rules()
    assert rules.visit_minutes("made_up_category") == int(rules.data["visit_minutes"]["default"])


def test_seed_every_place_duration_matches_its_category_rule():
    """Rule visit_minutes: the committed seed holds the category duration for each place."""
    rules = load_rules()
    places = json.loads(SEED.read_text(encoding="utf-8"))
    wrong = [
        p["name"] for p in places if p["visit_minutes"] != rules.visit_minutes(p["category"])
    ]
    assert wrong == []


def test_seed_theme_parks_are_not_one_hour():
    """Rule visit_minutes: no seeded theme park keeps the old 60 minute default."""
    places = json.loads(SEED.read_text(encoding="utf-8"))
    durations = {p["visit_minutes"] for p in places if p["category"] == "theme_park"}
    assert durations == {180}


def test_lunch_radii_without_yaml_steps_is_base_only():
    """Rule lunch.search_radii_m: with no steps only the base radius is tried."""
    assert _lunch_radii(2000.0, {"lunch": {}}, explicit=False) == [2000.0]


def test_lunch_radii_adds_only_wider_steps_in_order():
    """Rule lunch.search_radii_m: steps not wider than the base are dropped."""
    rules = {"lunch": {"search_radii_m": [10000, 2000, 5000]}}
    assert _lunch_radii(2000.0, rules, explicit=False) == [2000.0, 5000.0, 10000.0]


def test_lunch_radii_explicit_radius_is_never_widened():
    """Rule: an explicit radius argument keeps the single-radius behaviour."""
    rules = {"lunch": {"search_radii_m": [2000, 5000]}}
    assert _lunch_radii(1000.0, rules, explicit=True) == [1000.0]


def test_yaml_lunch_radii_start_at_two_km_and_widen():
    """Rule lunch.search_radii_m: shipped steps are 2, 5 and 10 km."""
    assert load_time_rules()["lunch"]["search_radii_m"] == [2000, 5000, 10000]


class _FixedDining:
    """Returns one restaurant 0.04 degrees north of the anchor (about 4.4 km)."""

    async def fetch_nearby(self, lat, lon, radius_m=None):
        return [
            Poi(osm_id="n/1", name="Far Dhaba", category="restaurant", lat=lat + 0.04, lon=lon)
        ]


def _lunch_for_one_stop(dining, radius_m=None):
    request = PlanRequest(31.1, 77.1, START, datetime(2026, 12, 20, 19, 0))
    stop = {
        "place_id": 1, "name": "Stop", "lat": 31.1, "lon": 77.1, "seq": 0, "day_index": 0,
        "arrive_ts": datetime(2026, 12, 20, 10, 0), "depart_ts": datetime(2026, 12, 20, 11, 55),
    }
    breaks, warnings = asyncio.run(
        resolve_lunch_breaks(
            request, [stop], [], load_time_rules(), dining_provider=dining, radius_m=radius_m
        )
    )
    return breaks[0], warnings


def test_lunch_restaurant_five_km_away_is_found_by_widening():
    """Rule lunch.search_radii_m: a restaurant 4.4 km away is found after 2 km finds none."""
    lunch, _ = _lunch_for_one_stop(_FixedDining())
    assert [r["name"] for r in lunch["restaurants"]] == ["Far Dhaba"]


def test_lunch_restaurant_found_by_widening_reports_used_radius():
    """Rule lunch.search_radii_m: the radius that produced results is recorded."""
    lunch, _ = _lunch_for_one_stop(_FixedDining())
    assert lunch["search_radius_m"] == 5000.0


def test_lunch_explicit_small_radius_does_not_widen():
    """Rule: an explicit 2 km radius leaves the 4.4 km restaurant out and warns."""
    lunch, warnings = _lunch_for_one_stop(_FixedDining(), radius_m=2000.0)
    assert lunch["restaurants"] == []
    assert len(warnings) == 1


class _RadiusAwareDining:
    """Like the real provider: only returns restaurants inside the requested radius."""

    async def fetch_nearby(self, lat, lon, radius_m=None):
        if radius_m is None or radius_m < 4500.0:
            return []
        return [
            Poi(osm_id="n/2", name="Hill Cafe", category="cafe", lat=lat + 0.04, lon=lon)
        ]


def test_lunch_lookup_asks_provider_for_the_widest_radius():
    """Rule lunch.search_radii_m: one lookup at the widest radius serves every step."""
    lunch, _ = _lunch_for_one_stop(_RadiusAwareDining())
    assert [r["name"] for r in lunch["restaurants"]] == ["Hill Cafe"]
