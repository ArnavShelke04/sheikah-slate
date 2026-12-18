"""Load tunable risk rules from data/risk_rules.yaml."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from app.config import DATA_DIR

RULES_PATH = DATA_DIR / "risk_rules.yaml"


@dataclass(frozen=True)
class RiskRules:
    data: dict

    @property
    def hazards(self) -> list[str]:
        return list(self.data["hazards"])

    @property
    def thresholds(self) -> dict:
        return self.data["forecast_thresholds"]

    def classify_event(self, *texts: str | None) -> str:
        """Map alert event/headline text to a hazard; unmatched becomes 'other'."""
        haystack = " ".join(text for text in texts if text).lower()
        for hazard, keywords in self.data["alert_keywords"].items():
            if any(str(keyword).lower() in haystack for keyword in keywords):
                return hazard
        return "other"

    def severity_level(self, severity: str | None) -> int:
        if not severity:
            return 0
        lookup = {
            str(name).lower(): int(level)
            for name, level in self.data["severity_levels"].items()
        }
        return lookup.get(severity.strip().lower(), 0)

    def status_for_level(self, level: int) -> str:
        return str(self.data["status_by_level"].get(int(level), "open"))

    def visit_minutes(self, category: str) -> int:
        defaults = self.data.get("visit_minutes", {})
        return int(defaults.get(category, defaults.get("default", 60)))


@lru_cache
def load_rules(path: Path = RULES_PATH) -> RiskRules:
    return RiskRules(data=yaml.safe_load(path.read_text()))
