from pathlib import Path

import yaml

RULES_PATH = Path(__file__).resolve().parent.parent / "data" / "risk_rules.yaml"


def test_rules_load_and_cover_vocabulary():
    rules = yaml.safe_load(RULES_PATH.read_text())

    assert rules["hazards"] == [
        "landslide",
        "hail",
        "snow_blockage",
        "blizzard",
        "flood",
        "heavy_rain",
        "thunderstorm",
        "heat",
        "fog",
        "other",
    ]
    assert set(rules["alert_keywords"]) <= set(rules["hazards"])
    assert rules["status_by_level"] == {0: "open", 1: "open", 2: "caution", 3: "blocked"}
    assert rules["forecast_thresholds"]["heavy_rain_24h_mm"] == 64.5
