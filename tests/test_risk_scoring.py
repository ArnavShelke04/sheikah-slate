import json
from datetime import datetime, timedelta

from app.models import Place
from app.providers.base import Alert, ForecastPoint
from app.risk.districts import load_districts
from app.risk.rules import load_rules
from app.risk.scoring import (
    Hazard,
    alert_to_hazards,
    forecast_to_hazards,
    merge_hazards,
    risk_at,
)

START = datetime(2026, 1, 1, 0, 0)


def make_point(
    hours: int = 25,
    *,
    precipitation: list[float] | None = None,
    snowfall: list[float] | None = None,
    gusts: list[float] | None = None,
    codes: list[int] | None = None,
) -> ForecastPoint:
    times = [START + timedelta(hours=i) for i in range(hours)]
    return ForecastPoint(
        lat=30.3,
        lon=78.1,
        hourly_ts=times,
        precipitation_mm=precipitation or [0.0] * hours,
        snowfall_cm=snowfall or [0.0] * hours,
        wind_gusts_kmh=gusts or [0.0] * hours,
        temperature_c=[5.0] * hours,
        weather_code=codes or [0] * hours,
    )


def place(district="49", elevation=100.0, pid=1):
    return Place(
        id=pid,
        name="Test Place",
        category="viewpoint",
        lat=30.31,
        lon=78.03,
        district_code=district,
        elevation_m=elevation,
        base_score=1.0,
    )


def test_heavy_rain_rule_triggers_at_64_5_mm():
    rules = load_rules()
    point = make_point(precipitation=[3.0] * 24 + [0.0])  # 72 mm in hours 0-23
    hazards = merge_hazards(forecast_to_hazards(point, "49", rules))
    at = START + timedelta(hours=23, minutes=30)

    heavy = [h for h in hazards if h.hazard == "heavy_rain"]
    assert len(heavy) == 1
    assert heavy[0].level == 1
    assert heavy[0].valid_from == START
    assert heavy[0].valid_to >= START + timedelta(hours=24)
    assert "72.0" not in heavy[0].reasons[0]

    result = risk_at(place(elevation=100), at, hazards, rules)
    assert result.level == 1
    assert result.status == "open"
    assert any("heavy_rain" in reason for reason in result.reasons)

    dry = make_point(precipitation=[2.6] * 24 + [0.0])  # 62.4 mm
    assert not forecast_to_hazards(dry, "49", rules)


def test_landslide_requires_elevation_and_scales_with_very_heavy_rain():
    rules = load_rules()
    heavy = merge_hazards(
        forecast_to_hazards(make_point(precipitation=[3.0] * 24 + [0.0]), "49", rules)
    )
    at = START + timedelta(hours=23, minutes=30)

    low = place(elevation=499)
    assert all(
        "landslide" not in reason
        for reason in risk_at(low, at, heavy, rules).reasons
    )
    high = place(elevation=500)
    high_result = risk_at(high, at, heavy, rules)
    assert high_result.level == 1
    assert any("landslide" in reason for reason in high_result.reasons)

    very_heavy = merge_hazards(
        forecast_to_hazards(make_point(precipitation=[5.0] * 24 + [0.0]), "49", rules)
    )
    blocked_result = risk_at(place(elevation=600), at, very_heavy, rules)
    assert blocked_result.level == 2
    assert blocked_result.status == "caution"

    assert risk_at(place(elevation=100), at, very_heavy, rules).level == 1


def test_heavy_rain_threshold_boundary_115_6():
    rules = load_rules()
    # 115.6 mm over 24 hours: exactly at the very-heavy threshold.
    series = [115.6 / 24] * 24 + [0.0]
    hazards = merge_hazards(forecast_to_hazards(make_point(precipitation=series), "49", rules))
    landslides = [h for h in hazards if h.hazard == "landslide"]
    assert landslides and landslides[0].level == 2


def test_snow_blockage_requires_2000_m():
    rules = load_rules()
    point = make_point(snowfall=[0.5] * 24 + [0.0])  # 12 cm in 24 h
    hazards = merge_hazards(forecast_to_hazards(point, "49", rules))
    at = START + timedelta(hours=23, minutes=30)

    blockage = [h for h in hazards if h.hazard == "snow_blockage"]
    assert len(blockage) == 1
    assert blockage[0].level == 2
    assert not [h for h in hazards if h.hazard == "blizzard"]

    high = risk_at(place(elevation=2000), at, hazards, rules)
    assert high.level == 2 and high.status == "caution"
    low = risk_at(place(elevation=1999), at, hazards, rules)
    assert low.level == 0 and low.status == "open"


def test_blizzard_rule_snowfall_per_hour_and_gust_with_snow():
    rules = load_rules()
    at = START + timedelta(minutes=30)

    snow_burst = merge_hazards(
        forecast_to_hazards(make_point(snowfall=[5.0] + [0.0] * 24), "49", rules)
    )
    assert any(h.hazard == "blizzard" and h.level == 3 for h in snow_burst)
    assert risk_at(place(elevation=2000), at, snow_burst, rules).status == "blocked"
    assert risk_at(place(elevation=1999), at, snow_burst, rules).level == 0

    gust_snow = merge_hazards(
        forecast_to_hazards(
            make_point(snowfall=[1.0] + [0.0] * 24, gusts=[60.0] + [0.0] * 24),
            "49",
            rules,
        )
    )
    assert any(h.hazard == "blizzard" and h.level == 3 for h in gust_snow)

    gust_only = merge_hazards(
        forecast_to_hazards(
            make_point(gusts=[61.0] + [0.0] * 24), "49", rules
        )
    )
    assert not [h for h in gust_only if h.hazard == "blizzard"]


def test_hail_rule_maps_codes_96_and_99():
    rules = load_rules()
    at = START + timedelta(minutes=30)

    for code in (96, 99):
        hazards = merge_hazards(
            forecast_to_hazards(make_point(codes=[code] + [0] * 24), "49", rules)
        )
        result = risk_at(place(elevation=0), at, hazards, rules)
        assert result.level == 2
        assert result.status == "caution"
        assert any("hail" in reason for reason in result.reasons)

    quiet = merge_hazards(
        forecast_to_hazards(make_point(codes=[95] + [0] * 24), "49", rules)
    )
    assert not quiet


def test_alert_keyword_and_severity_mapping():
    rules = load_rules()

    expected = {
        "Landslide near shrine": "landslide",
        "Hailstorm warning": "hail",
        "Snowfall alert": "snow_blockage",
        "Avalanche above 4200 meters": "blizzard",
        "Flash flood warning": "flood",
        "Heavy rainfall expected": "heavy_rain",
        "Thunderstorm with lightning": "thunderstorm",
        "Heat wave conditions": "heat",
        "Dense Fog": "fog",
        "Pre Fire Alert": "other",
    }
    for text, hazard in expected.items():
        assert rules.classify_event(text) == hazard

    assert rules.severity_level("Minor") == 1
    assert rules.severity_level("Moderate") == 2
    assert rules.severity_level("Severe") == 3
    assert rules.severity_level("Extreme") == 3
    assert rules.severity_level("Unknown") == 0


def test_merge_keeps_higher_level_and_records_both_sources():
    start = START
    end = START + timedelta(hours=4)
    alert_hazard = Hazard(
        hazard="landslide",
        level=3,
        source="alert",
        valid_from=start,
        valid_to=start + timedelta(hours=2),
        district_code="49",
        sources=("alert",),
        reasons=("alert A1: Severe",),
    )
    forecast_hazard = Hazard(
        hazard="landslide",
        level=2,
        source="forecast",
        valid_from=start + timedelta(hours=1),
        valid_to=end,
        district_code="49",
        sources=("forecast",),
        reasons=("forecast: 24h rain 130.0 mm",),
    )

    merged = merge_hazards([alert_hazard, forecast_hazard])

    assert [(h.valid_from, h.valid_to, h.level) for h in merged] == [
        (start, start + timedelta(hours=1), 3),
        (start + timedelta(hours=1), start + timedelta(hours=2), 3),
        (start + timedelta(hours=2), end, 2),
    ]
    middle = merged[1]
    assert middle.source == "alert"
    assert middle.sources == ("alert", "forecast")
    assert any("alert" in reason for reason in middle.reasons)
    assert any("forecast" in reason for reason in middle.reasons)


def test_risk_at_uses_planned_arrival_time_and_status_mapping():
    rules = load_rules()
    hazard = Hazard(
        hazard="flood",
        level=2,
        source="alert",
        valid_from=START + timedelta(hours=2),
        valid_to=START + timedelta(hours=4),
        district_code="49",
        sources=("alert",),
        reasons=("alert A1: Flood",),
    )
    before = risk_at(place(), START + timedelta(hours=1), [hazard], rules)
    during = risk_at(place(), START + timedelta(hours=3), [hazard], rules)
    after = risk_at(place(), START + timedelta(hours=5), [hazard], rules)

    assert (before.level, before.status) == (0, "open")
    assert (during.level, during.status) == (2, "caution")
    assert (after.level, after.status) == (0, "open")

    severe = Hazard(
        hazard="flood",
        level=3,
        source="sim",
        valid_from=START,
        valid_to=START + timedelta(hours=1),
        district_code="49",
    )
    assert risk_at(place(), START, [severe], rules).status == "blocked"


def test_alert_polygon_fallback_when_district_unmatched():
    rules = load_rules()
    index = load_districts()
    polygon = json.dumps(
        {
            "type": "Polygon",
            "coordinates": [
                [[78.0, 30.3], [78.1, 30.3], [78.1, 30.4], [78.0, 30.4], [78.0, 30.3]]
            ],
        }
    )
    alert = Alert(
        alert_id="A1",
        event="Landslide",
        headline="Landslide warning",
        severity="Severe",
        district="Unknown District",
        state="Unknown",
        lgd_code=None,
        effective=START,
        expires=START + timedelta(hours=3),
        polygon=polygon,
    )
    hazards = merge_hazards(alert_to_hazards([alert], index, rules))

    assert len(hazards) == 1
    assert hazards[0].district_code is None
    assert hazards[0].polygon == polygon
    assert index.unmatched_total == 1

    inside = Place(
        id=9,
        name="Inside",
        category="viewpoint",
        lat=30.35,
        lon=78.05,
        district_code=None,
        elevation_m=1000,
        base_score=1.0,
    )
    outside = Place(
        id=10,
        name="Outside",
        category="viewpoint",
        lat=29.0,
        lon=77.0,
        district_code=None,
        elevation_m=1000,
        base_score=1.0,
    )
    at = START + timedelta(hours=1)
    assert risk_at(inside, at, hazards, rules).status == "blocked"
    assert risk_at(outside, at, hazards, rules).status == "open"
