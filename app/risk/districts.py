"""District polygons, alias matching and point-in-polygon lookups in memory."""

import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml
from shapely import STRtree
from shapely.geometry import Point, shape
from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.models import District as DistrictRow

log = logging.getLogger(__name__)

DISTRICTS_PATH = DATA_DIR / "districts" / "india_demo_states.geojson"
ALIASES_PATH = DATA_DIR / "district_aliases.yaml"


def norm_name(value: str | None) -> str:
    if not value:
        return ""
    cleaned = value.lower().replace("&", " and ")
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned)
    return " ".join(cleaned.split())


@dataclass(frozen=True)
class District:
    lgd_code: str
    name: str
    state: str
    geometry: dict
    aliases: tuple[str, ...] = ()


class DistrictIndex:
    """Working copy of district polygons plus name/alias lookup and unmatched counters."""

    def __init__(self, districts: list[District]) -> None:
        self.districts = list(districts)
        self._by_code = {d.lgd_code: d for d in self.districts}
        self._by_alias_state: dict[tuple[str, str], District] = {}
        self._by_name: dict[str, list[District]] = {}
        for district in self.districts:
            state_key = norm_name(district.state)
            for alias in (district.name, *district.aliases):
                self._by_alias_state[(norm_name(alias), state_key)] = district
            self._by_name.setdefault(norm_name(district.name), []).append(district)
        self._shapes = [shape(d.geometry) for d in self.districts]
        self._tree = STRtree(self._shapes)
        self.unmatched_counts: Counter[str] = Counter()
        self.unmatched_total = 0

    def match(
        self, lgd_code: str | None, district: str | None, state: str | None
    ) -> District | None:
        """Match an alert's district by LGD code, then normalised name/alias."""
        code = str(lgd_code).strip() if lgd_code else ""
        if code and code in self._by_code:
            return self._by_code[code]

        state_key = norm_name(state)
        name_key = norm_name(district)
        if name_key:
            found = self._by_alias_state.get((name_key, state_key))
            if found is not None:
                return found
            global_matches = self._by_name.get(name_key, [])
            if len(global_matches) == 1:
                return global_matches[0]

        label = (district or state or code or "unknown").strip()
        self.unmatched_counts[label] += 1
        self.unmatched_total += 1
        log.warning(
            "Unmatched alert district name %r (state=%r, lgd=%r) [total unmatched=%d]",
            district,
            state,
            lgd_code,
            self.unmatched_total,
        )
        return None

    def district_at(self, lat: float, lon: float) -> District | None:
        """Return the district polygon containing a coordinate, if any."""
        if not self._shapes:
            return None
        point = Point(lon, lat)
        for index in self._tree.query(point):
            if self._shapes[int(index)].covers(point):
                return self.districts[int(index)]
        return None

    def reset_unmatched(self) -> None:
        self.unmatched_counts.clear()
        self.unmatched_total = 0


def load_districts(
    geojson_path: Path = DISTRICTS_PATH, aliases_path: Path = ALIASES_PATH
) -> DistrictIndex:
    payload = json.loads(Path(geojson_path).read_text())
    aliases_by_code: dict[str, list[str]] = {}
    if Path(aliases_path).exists():
        raw_aliases = yaml.safe_load(Path(aliases_path).read_text()) or {}
        for entry in raw_aliases.get("aliases") or []:
            code = str(entry["lgd_code"])
            aliases_by_code.setdefault(code, []).extend(entry.get("aliases") or [])

    districts: list[District] = []
    for feature in payload.get("features") or []:
        props = feature.get("properties") or {}
        lgd_code = props.get("lgd_code", props.get("dist_lgd"))
        name = props.get("name", props.get("dtname", props.get("District")))
        state = props.get("state", props.get("stname", props.get("STATE")))
        geometry = feature.get("geometry")
        if lgd_code is None or not name or not state or not geometry:
            log.warning("Skipping incomplete district feature: %r", props)
            continue
        code = str(lgd_code)
        districts.append(
            District(
                lgd_code=code,
                name=str(name),
                state=str(state),
                geometry=geometry,
                aliases=tuple(aliases_by_code.get(code, [])),
            )
        )
    if not districts:
        raise ValueError(f"no districts loaded from {geojson_path}")
    log.info("Loaded %d district polygons", len(districts))
    return DistrictIndex(districts)


@lru_cache
def get_district_index() -> DistrictIndex:
    return load_districts()


def store_districts(session: Session, index: DistrictIndex) -> None:
    """Persist the loaded polygons and aliases into the district table."""
    for district in index.districts:
        row = DistrictRow(
            lgd_code=district.lgd_code,
            name=district.name,
            state=district.state,
            geometry=json.dumps(district.geometry),
            aliases=json.dumps(list(district.aliases)),
        )
        session.merge(row)
    session.commit()
