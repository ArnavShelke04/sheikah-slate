"""Opening hours, sunrise/sunset and time-of-day constraints (B3).

All datetimes are naive local (India) timestamps.  Astral computes sunrise and
sunset in Asia/Kolkata; the timezone is stripped immediately.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from astral import LocationInfo
from astral.sun import sunrise as astral_sunrise
from astral.sun import sunset as astral_sunset

from app.config import DATA_DIR

TIME_RULES_PATH = DATA_DIR / "time_rules.yaml"
KOLKATA = ZoneInfo("Asia/Kolkata")
DEFAULT_OPEN_MINUTES = 9 * 60
DEFAULT_CLOSE_MINUTES = 18 * 60


@lru_cache
def load_time_rules(path: Path = TIME_RULES_PATH) -> dict:
    return yaml.safe_load(Path(path).read_text())


def _parse_hhmm(value: str) -> int:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError("bad time")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 24 and 0 <= minute < 60):
        raise ValueError("bad time")
    if hour == 24 and minute != 0:
        raise ValueError("bad time")
    return hour * 60 + minute


DEFAULT_OPENING_HOURS = "09:00-18:00"


def _parse_ranges(value: str) -> list[tuple[int, int]] | None:
    ranges: list[tuple[int, int]] = []
    try:
        for chunk in value.split(","):
            start_text, end_text = chunk.strip().split("-", 1)
            start = _parse_hhmm(start_text)
            end = _parse_hhmm(end_text)
            if end <= start:
                return None
            ranges.append((start, end))
    except (ValueError, AttributeError):
        return None
    return ranges or None


def parse_opening_hours(value: str | None, fallback: str | None = None) -> list[tuple[int, int]]:
    """Parse comma-separated HH:MM-HH:MM ranges; fallback 09:00-18:00 by default."""
    fallback_text = fallback or DEFAULT_OPENING_HOURS
    fallback_ranges = _parse_ranges(fallback_text) or [
        (DEFAULT_OPEN_MINUTES, DEFAULT_CLOSE_MINUTES)
    ]
    if not value or not str(value).strip():
        return fallback_ranges
    parsed = _parse_ranges(str(value))
    return parsed or fallback_ranges


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time.min)


@lru_cache(maxsize=4096)
def sun_times(lat: float, lon: float, day: date) -> tuple[datetime, datetime]:
    """Return naive local sunrise and sunset in Asia/Kolkata."""
    location = LocationInfo(latitude=lat, longitude=lon, timezone="Asia/Kolkata")
    sun = astral_sunrise(location.observer, date=day, tzinfo=KOLKATA)
    set_ = astral_sunset(location.observer, date=day, tzinfo=KOLKATA)
    def _nearest_second(value: datetime) -> datetime:
        value = value.replace(tzinfo=None)
        if value.microsecond >= 500_000:
            value = value + timedelta(seconds=1)
        return value.replace(microsecond=0)

    return _nearest_second(sun), _nearest_second(set_)


def _name_rule(name: str | None, rules: dict) -> str | None:
    lowered = (name or "").lower()
    for keyword in rules.get("sunset_keywords", []):
        if str(keyword).lower() in lowered:
            return "sunset"
    for keyword in rules.get("sunrise_keywords", []):
        if str(keyword).lower() in lowered:
            return "sunrise"
    return None


def visit_start_windows(
    place,
    day: date,
    visit_minutes: int,
    rules: dict | None = None,
) -> list[tuple[datetime, datetime]]:
    """Allowed start instants on ``day`` for a full visit, inclusive bounds."""
    rules = rules or load_time_rules()
    base = _midnight(day)
    visit = timedelta(minutes=visit_minutes)
    opens = [
        (base + timedelta(minutes=a), base + timedelta(minutes=b))
        for a, b in parse_opening_hours(place.opening_hours)
    ]

    category = (getattr(place, "category", "") or "").strip().lower()
    outdoor_categories = {str(c).lower() for c in rules.get("outdoor_categories", [])}
    keyword = _name_rule(getattr(place, "name", ""), rules)
    sun_rise, sun_set = sun_times(place.lat, place.lon, day)

    day_constraint: tuple[datetime, datetime] | None = None
    if keyword == "sunset":
        day_constraint = (
            sun_set - timedelta(minutes=int(rules["sunset_start_before_minutes"])),
            sun_set + timedelta(minutes=int(rules["sunset_start_after_minutes"])),
        )
    elif keyword == "sunrise":
        day_constraint = (
            sun_rise - timedelta(minutes=int(rules["sunrise_start_before_minutes"])),
            sun_rise + timedelta(minutes=int(rules["sunrise_start_after_minutes"])),
        )

    result: list[tuple[datetime, datetime]] = []
    for open_start, open_end in opens:
        start_low, start_high = open_start, open_end - visit
        if day_constraint is not None:
            start_low = max(start_low, day_constraint[0])
            start_high = min(start_high, day_constraint[1])
        if category in outdoor_categories:
            outdoor_end = sun_set + timedelta(
                minutes=int(rules["outdoor_end_after_sunset_minutes"])
            )
            start_high = min(start_high, outdoor_end - visit)
        if start_low <= start_high:
            result.append((start_low, start_high))
    return sorted(result)


def pace_settings(pace: str, rules: dict | None = None) -> tuple[float, int]:
    rules = rules or load_time_rules()
    entry = rules["pace"].get(str(pace).lower())
    if entry is None:
        raise ValueError(f"unknown pace: {pace}")
    return float(entry["visit_factor"]), int(entry["buffer_minutes"])
