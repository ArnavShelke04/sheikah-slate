"""Hazard rules, merging, terrain gates and risk_at evaluation.

Thresholds and keyword maps come from data/risk_rules.yaml. Levels are:
0 none, 1 watch, 2 warning, 3 severe. Status mapping: 3 blocked, 2 caution,
0 or 1 open.
"""

import json
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import lru_cache

from shapely.geometry import Point, shape

from app.providers.base import Alert, ForecastPoint
from app.risk.districts import DistrictIndex
from app.risk.rules import RiskRules

log = logging.getLogger(__name__)

LEVEL_WORDS = {1: "watch", 2: "warning", 3: "severe"}


@dataclass(frozen=True)
class Hazard:
    hazard: str
    level: int
    source: str  # alert | forecast | sim (primary source when merged)
    valid_from: datetime
    valid_to: datetime
    district_code: str | None = None
    polygon: str | None = None
    alert_id: str | None = None
    sources: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()

    def all_sources(self) -> tuple[str, ...]:
        return self.sources or (self.source,)


@dataclass
class RiskResult:
    level: int
    status: str
    reasons: list[str]


def alert_to_hazards(
    alerts: list[Alert], index: DistrictIndex, rules: RiskRules
) -> list[Hazard]:
    """Classify alerts into raw hazards, matching districts or keeping polygons."""
    hazards: list[Hazard] = []
    for alert in alerts:
        hazard_name = rules.classify_event(alert.event, alert.headline)
        level = rules.severity_level(alert.severity)
        if level <= 0:
            continue
        if alert.expires <= alert.effective:
            log.info("Skipping alert %s: empty validity window", alert.alert_id)
            continue
        district = index.match(alert.lgd_code, alert.district, alert.state)
        district_code = district.lgd_code if district else None
        polygon = None if district_code else alert.polygon
        if district_code is None and not polygon:
            log.info(
                "Skipping alert %s (%s): no matched district and no polygon",
                alert.alert_id,
                hazard_name,
            )
            continue
        reason = f"alert {alert.alert_id}: {alert.event} ({alert.severity})"
        hazards.append(
            Hazard(
                hazard=hazard_name,
                level=level,
                source="alert",
                valid_from=alert.effective,
                valid_to=alert.expires,
                district_code=district_code,
                polygon=polygon,
                alert_id=alert.alert_id,
                sources=("alert",),
                reasons=(reason,),
            )
        )
    return hazards


def forecast_to_hazards(
    point: ForecastPoint,
    district_code: str | None,
    rules: RiskRules,
    polygon: str | None = None,
) -> list[Hazard]:
    """Derive forecast hazards from hourly data; elevation gates apply in risk_at."""
    if district_code is None and not polygon:
        return []
    times = point.hourly_ts
    count = len(times)
    for name, series in (
        ("precipitation_mm", point.precipitation_mm),
        ("snowfall_cm", point.snowfall_cm),
        ("wind_gusts_kmh", point.wind_gusts_kmh),
        ("weather_code", point.weather_code),
    ):
        if len(series) != count:
            raise ValueError(f"forecast series {name} length mismatch")

    thresholds = rules.thresholds
    heavy_rain = float(thresholds["heavy_rain_24h_mm"])
    very_heavy_rain = float(thresholds["very_heavy_rain_24h_mm"])
    snow_threshold = float(thresholds["snow_blockage_24h_cm"])
    blizzard_snow_hourly = float(thresholds["blizzard_snow_hourly_cm"])
    blizzard_gust = float(thresholds["blizzard_gust_kmh"])
    hail_codes = {int(code) for code in thresholds["hail_weather_codes"]}
    landslide_min_elev = int(thresholds["landslide_min_elevation_m"])
    snow_min_elev = int(thresholds["snow_blockage_min_elevation_m"])
    blizzard_min_elev = int(thresholds["blizzard_min_elevation_m"])

    hazards: list[Hazard] = []

    def add(
        hazard: str,
        level: int,
        start: datetime,
        end: datetime,
        reason: str,
    ) -> None:
        hazards.append(
            Hazard(
                hazard=hazard,
                level=level,
                source="forecast",
                valid_from=start,
                valid_to=end,
                district_code=district_code,
                polygon=polygon,
                sources=("forecast",),
                reasons=(f"forecast: {reason}",),
            )
        )

    for i in range(count):
        hour_end = times[i] + timedelta(hours=1)
        if i >= 23:
            window_start = times[i - 23]
            rain_24h = sum(point.precipitation_mm[i - 23 : i + 1])
            if rain_24h >= heavy_rain:
                add(
                    "heavy_rain",
                    1,
                    window_start,
                    hour_end,
                    f"24h rain >= {heavy_rain} mm",
                )
                if rain_24h >= very_heavy_rain:
                    add(
                        "landslide",
                        2,
                        window_start,
                        hour_end,
                        f"24h rain >= {very_heavy_rain} mm at elevation >= "
                        f"{landslide_min_elev} m",
                    )
                else:
                    add(
                        "landslide",
                        1,
                        window_start,
                        hour_end,
                        f"24h rain >= {heavy_rain} mm at elevation >= "
                        f"{landslide_min_elev} m",
                    )
            snow_24h = sum(point.snowfall_cm[i - 23 : i + 1])
            if snow_24h >= snow_threshold:
                add(
                    "snow_blockage",
                    2,
                    window_start,
                    hour_end,
                    f"24h snowfall >= {snow_threshold} cm at elevation >= "
                    f"{snow_min_elev} m",
                )

        hour_snow = point.snowfall_cm[i]
        hour_gust = point.wind_gusts_kmh[i]
        if hour_snow >= blizzard_snow_hourly or (
            hour_gust >= blizzard_gust and hour_snow > 0
        ):
            add(
                "blizzard",
                3,
                times[i],
                hour_end,
                f"snowfall >= {blizzard_snow_hourly} cm/h or gusts >= "
                f"{blizzard_gust} km/h with snowfall at elevation >= "
                f"{blizzard_min_elev} m",
            )

        if int(point.weather_code[i]) in hail_codes:
            add(
                "hail",
                2,
                times[i],
                hour_end,
                f"weather code {int(point.weather_code[i])}",
            )

    return hazards


def _primary_source(sources: tuple[str, ...]) -> str:
    if "alert" in sources:
        return "alert"
    if "sim" in sources:
        return "sim"
    return "forecast"


def merge_hazards(hazards: list[Hazard]) -> list[Hazard]:
    """Merge hazards by hazard+area over time, keeping the higher level and all sources."""
    groups: dict[tuple[str, str | None, str | None], list[Hazard]] = {}
    for hazard in hazards:
        if hazard.level <= 0 or hazard.valid_to <= hazard.valid_from:
            continue
        key = (hazard.hazard, hazard.district_code, hazard.polygon)
        groups.setdefault(key, []).append(hazard)

    merged: list[Hazard] = []
    for (hazard_name, district_code, polygon), group in groups.items():
        boundaries = sorted(
            {h.valid_from for h in group} | {h.valid_to for h in group}
        )
        for start, end in zip(boundaries, boundaries[1:], strict=False):
            active = [
                h for h in group if h.valid_from <= start and h.valid_to >= end
            ]
            if not active:
                continue
            max_level = max(h.level for h in active)
            sources = tuple(
                sorted({source for h in active for source in h.all_sources()})
            )
            reasons = tuple(
                dict.fromkeys(
                    reason
                    for h in sorted(active, key=lambda x: (-x.level, x.source))
                    for reason in h.reasons
                )
            )
            alert_ids = [h.alert_id for h in active if h.alert_id]
            entry = Hazard(
                hazard=hazard_name,
                level=max_level,
                source=_primary_source(sources),
                valid_from=start,
                valid_to=end,
                district_code=district_code,
                polygon=polygon,
                alert_id=alert_ids[0] if alert_ids else None,
                sources=sources,
                reasons=reasons,
            )
            if merged and _can_extend(merged[-1], entry):
                merged[-1] = replace(merged[-1], valid_to=end)
            else:
                merged.append(entry)
    merged.sort(
        key=lambda h: (
            h.district_code or "",
            h.polygon or "",
            h.hazard,
            h.valid_from,
            h.valid_to,
        )
    )
    return merged


def _can_extend(previous: Hazard, current: Hazard) -> bool:
    return (
        previous.hazard == current.hazard
        and previous.district_code == current.district_code
        and previous.polygon == current.polygon
        and previous.level == current.level
        and previous.sources == current.sources
        and previous.reasons == current.reasons
        and previous.alert_id == current.alert_id
        and previous.valid_to == current.valid_from
    )


@lru_cache(maxsize=256)
def _polygon_shape(polygon: str):
    return shape(json.loads(polygon))


def _terrain_gate_ok(place, hazard: Hazard, rules: RiskRules) -> bool:
    """Forecast hazards only apply above their elevation gates."""
    sources = set(hazard.all_sources())
    if not sources <= {"forecast"}:
        return True
    thresholds = rules.thresholds
    elevation = place.elevation_m
    if hazard.hazard == "landslide":
        minimum = float(thresholds["landslide_min_elevation_m"])
    elif hazard.hazard == "snow_blockage":
        minimum = float(thresholds["snow_blockage_min_elevation_m"])
    elif hazard.hazard == "blizzard":
        minimum = float(thresholds["blizzard_min_elevation_m"])
    else:
        return True
    return elevation is not None and elevation >= minimum


def _hazard_covers_place(place, hazard: Hazard) -> bool:
    if hazard.district_code is not None and place.district_code == hazard.district_code:
        return True
    if hazard.polygon:
        return _polygon_shape(hazard.polygon).covers(Point(place.lon, place.lat))
    return False


def format_reason(hazard: Hazard) -> str:
    level_word = LEVEL_WORDS.get(hazard.level, "watch")
    sources = "+".join(hazard.all_sources())
    window = (
        f"{hazard.valid_from.strftime('%Y-%m-%d %H:%M')} to "
        f"{hazard.valid_to.strftime('%Y-%m-%d %H:%M')}"
    )
    text = (
        f"{hazard.hazard} {level_word} level {hazard.level} "
        f"({sources}), {window}"
    )
    if hazard.reasons:
        text += ": " + "; ".join(hazard.reasons)
    return text


def risk_at(place, t: datetime, hazards: list[Hazard], rules: RiskRules) -> RiskResult:
    """Evaluate a place at a planned arrival time, not 'now'."""
    overrides = [
        hazard
        for hazard in hazards
        if hazard.source == "override"
        and hazard.valid_from <= t < hazard.valid_to
        and _hazard_covers_place(place, hazard)
    ]
    if overrides:
        chosen = max(overrides, key=lambda h: (h.level, h.valid_from))
        level = chosen.level
        status = rules.status_for_level(level)
        reasons = [format_reason(chosen)]
        return RiskResult(level=level, status=status, reasons=reasons)

    matched = [
        hazard
        for hazard in hazards
        if hazard.level > 0
        and hazard.valid_from <= t < hazard.valid_to
        and _hazard_covers_place(place, hazard)
        and _terrain_gate_ok(place, hazard, rules)
    ]
    if not matched:
        level = 0
    else:
        level = max(hazard.level for hazard in matched)
    status = rules.status_for_level(level)
    reasons = list(
        dict.fromkeys(
            format_reason(hazard)
            for hazard in sorted(matched, key=lambda h: (-h.level, h.hazard))
        )
    )
    log.info(
        "risk_at place=%s district=%s elevation=%s t=%s -> level=%s status=%s reasons=%s",
        getattr(place, "id", None),
        place.district_code,
        place.elevation_m,
        t.isoformat(),
        level,
        status,
        reasons,
    )
    return RiskResult(level=level, status=status, reasons=reasons)


def build_hazards(
    alerts: list[Alert],
    forecast_points: list[ForecastPoint],
    index: DistrictIndex,
    rules: RiskRules,
) -> list[Hazard]:
    raw = alert_to_hazards(alerts, index, rules)
    for point in forecast_points:
        district = index.district_at(point.lat, point.lon)
        if district is None:
            log.info(
                "Forecast point %.3f,%.3f is outside loaded districts; skipped",
                point.lat,
                point.lon,
            )
            continue
        raw.extend(forecast_to_hazards(point, district.lgd_code, rules))
    return merge_hazards(raw)
