"""B3: opening hours, astral windows, pace and time rules."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from app.planner.hours import (
    load_time_rules,
    pace_settings,
    parse_opening_hours,
    sun_times,
    visit_start_windows,
)
from tests.b_support import make_place

DAY = date(2026, 12, 21)
RULES = load_time_rules()


def test_parse_opening_hours_hhmm_range_is_minutes():
    """Spec B3: opening hours HH:MM-HH:MM become minute offsets."""
    assert parse_opening_hours("09:00-17:30") == [(540, 1050)]


def test_parse_opening_hours_comma_separated_ranges_preserved():
    """Spec B3: comma-separated opening ranges are parsed in order."""
    assert parse_opening_hours("09:00-12:00, 13:00-17:00") == [
        (540, 720),
        (780, 1020),
    ]


@pytest.mark.parametrize("value", [None, "", "closed", "09:00", "17:00-09:00", "25:00-26:00"])
def test_parse_opening_hours_bad_value_falls_back_to_nine_to_six(value):
    """Spec B3: malformed, blank or reversed opening hours fall back to 09:00-18:00."""
    assert parse_opening_hours(value) == [(540, 1080)]


def test_parse_opening_hours_24_hour_close_is_allowed():
    """Spec B3: 24:00 is a valid closing boundary."""
    assert parse_opening_hours("18:00-24:00") == [(1080, 1440)]


def test_visit_start_windows_intersect_opening_hours_for_full_visit():
    """Spec B3: start times must keep the whole visit inside opening hours."""
    place = make_place(1, opening_hours="10:00-12:00", category="museum")
    windows = visit_start_windows(place, DAY, 30, rules=RULES)

    expected = [(datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 11, 30))]
    assert windows == expected


def test_visit_start_windows_two_opening_ranges_gives_two_windows():
    """Spec B3: each opening range yields its own valid start interval."""
    place = make_place(1, opening_hours="09:00-11:00,14:00-16:00", category="museum")
    windows = visit_start_windows(place, DAY, 60, rules=RULES)

    assert windows == [
        (datetime(2026, 12, 21, 9, 0), datetime(2026, 12, 21, 10, 0)),
        (datetime(2026, 12, 21, 14, 0), datetime(2026, 12, 21, 15, 0)),
    ]


def test_sun_times_returns_naive_local_ordered_instants():
    """Spec B3: astral sunrise/sunset are naive local India timestamps, sunrise first."""
    sunrise, sunset = sun_times(30.3165, 78.0322, DAY)

    assert sunrise.tzinfo is None
    assert sunset.tzinfo is None
    assert sunrise.date() == DAY
    assert sunset.date() == DAY
    assert sunrise.microsecond == 0
    assert sunset.microsecond == 0
    assert sunrise < sunset


def test_visit_start_windows_outdoor_visit_ends_by_sunset_plus_fifteen_minutes():
    """Spec B3: outdoor stops must finish no later than sunset + 15 minutes."""
    place = make_place(1, category="viewpoint", opening_hours="00:00-24:00")
    _, sunset = sun_times(place.lat, place.lon, DAY)
    windows = visit_start_windows(place, DAY, 45, rules=RULES)

    assert len(windows) == 1
    latest_depart = windows[0][1] + timedelta(minutes=45)
    assert latest_depart == sunset + timedelta(minutes=RULES["outdoor_end_after_sunset_minutes"])
    assert any(category == "viewpoint" for category in RULES["outdoor_categories"])
    assert "viewpoint" not in RULES["indoor_categories"]


def test_visit_start_windows_indoor_visit_can_run_after_sunset_buffer():
    """Spec B3: indoor categories are not capped at the outdoor sunset boundary."""
    place = make_place(1, category="museum", opening_hours="09:00-23:00")
    _, sunset = sun_times(place.lat, place.lon, DAY)
    windows = visit_start_windows(place, DAY, 60, rules=RULES)

    assert len(windows) == 1
    assert windows[0][1] + timedelta(minutes=60) > sunset + timedelta(minutes=15)
    assert windows[0][1] == datetime(2026, 12, 21, 22, 0)


def test_visit_start_windows_sunset_keyword_uses_sunset_start_window():
    """Spec B3: sunset-named places can start in the configured sunset window."""
    place = make_place(1, name="Sunset Point", category="museum", opening_hours="00:00-24:00")
    _, sunset = sun_times(place.lat, place.lon, DAY)
    windows = visit_start_windows(place, DAY, 30, rules=RULES)

    expected_low = sunset - timedelta(minutes=RULES["sunset_start_before_minutes"])
    expected_high = sunset + timedelta(minutes=RULES["sunset_start_after_minutes"])
    assert windows == [(expected_low, expected_high)]


def test_visit_start_windows_sunrise_keyword_uses_sunrise_start_window():
    """Spec B3: sunrise-named places can start in the configured sunrise window."""
    place = make_place(1, name="Sunrise Point", category="museum", opening_hours="00:00-24:00")
    sunrise, _ = sun_times(place.lat, place.lon, DAY)
    windows = visit_start_windows(place, DAY, 30, rules=RULES)

    expected_low = sunrise - timedelta(minutes=RULES["sunrise_start_before_minutes"])
    expected_high = sunrise + timedelta(minutes=RULES["sunrise_start_after_minutes"])
    assert windows == [(expected_low, expected_high)]


def test_visit_start_windows_opening_intersects_sunset_keyword():
    """Spec B3: sunset keyword window is intersected with opening hours."""
    place = make_place(1, name="Sunset Point", category="museum", opening_hours="16:30-17:30")
    _, sunset = sun_times(place.lat, place.lon, DAY)
    windows = visit_start_windows(place, DAY, 30, rules=RULES)

    assert windows == [
        (
            datetime(2026, 12, 21, 16, 30),
            min(
                datetime(2026, 12, 21, 17, 0),
                sunset + timedelta(minutes=RULES["sunset_start_after_minutes"]),
            ),
        )
    ]


def test_pace_settings_multipliers_and_buffers_match_rules():
    """Spec B3: relaxed/normal/packed pace multipliers and buffers come from YAML."""
    assert pace_settings("relaxed", RULES) == (1.5, 20)
    assert pace_settings("normal", RULES) == (1.0, 10)
    assert pace_settings("packed", RULES) == (1.0, 0)


def test_pace_settings_unknown_pace_raises():
    """Spec B3: unknown pace is rejected."""
    with pytest.raises(ValueError):
        pace_settings("teleport", RULES)


def test_time_rules_define_lunch_and_default_daily_window():
    """Spec B3: lunch is 60 minutes starting 12:00-14:00; default day is 09:00-19:00."""
    assert RULES["lunch"]["enabled"] is True
    assert RULES["lunch"]["duration_minutes"] == 60
    assert RULES["lunch"]["earliest_start_minutes"] == 720
    assert RULES["lunch"]["latest_start_minutes"] == 840
    assert RULES["daily_window"] == {"start": "09:00", "end": "19:00"}


def test_load_time_rules_second_call_returns_same_content():
    """Spec B3: repeated rule loads leave no state and return identical mappings."""
    assert load_time_rules() == RULES
