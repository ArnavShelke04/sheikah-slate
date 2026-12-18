"""Persist hazard_state and place_status, hysteresis, diffing and RiskChanged events."""

import json
import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from app.events import RiskChanged
from app.models import HazardState, PlaceStatus
from app.risk.districts import DistrictIndex
from app.risk.rules import RiskRules
from app.risk.scoring import Hazard, RiskResult, build_hazards, risk_at
from app.timeutil import utcnow

log = logging.getLogger(__name__)

STATUS_RANK = {"open": 0, "caution": 1, "blocked": 2}


def write_hazard_states(session: Session, hazards: list[Hazard]) -> None:
    """Rewrite hazard_state on every poll."""
    session.query(HazardState).delete()
    for hazard in hazards:
        if (
            hazard.level <= 0 and hazard.source != "override"
        ) or hazard.valid_to <= hazard.valid_from:
            continue
        session.add(
            HazardState(
                district_code=hazard.district_code,
                polygon=hazard.polygon,
                hazard=hazard.hazard,
                level=hazard.level,
                source=hazard.source,
                valid_from=hazard.valid_from,
                valid_to=hazard.valid_to,
                alert_id=hazard.alert_id,
            )
        )
    session.commit()


def load_hazard_states(session: Session) -> list[Hazard]:
    rows = session.query(HazardState).order_by(HazardState.id).all()
    return [
        Hazard(
            hazard=row.hazard,
            level=row.level,
            source=row.source,
            valid_from=row.valid_from,
            valid_to=row.valid_to,
            district_code=row.district_code,
            polygon=row.polygon,
            alert_id=row.alert_id,
            sources=(row.source,),
            reasons=(),
        )
        for row in rows
    ]


@dataclass(frozen=True)
class HazardChange:
    kind: str  # added | removed | level_changed
    hazard: str
    district_code: str | None
    level: int
    old_level: int | None
    valid_from: datetime
    valid_to: datetime
    source: str


def _hazard_key(hazard: Hazard) -> tuple:
    return (
        hazard.hazard,
        hazard.district_code,
        hazard.polygon,
        hazard.source,
        hazard.alert_id,
        hazard.valid_from,
        hazard.valid_to,
    )


def diff_hazard_states(old: list[Hazard], new: list[Hazard]) -> list[HazardChange]:
    old_by_key = {_hazard_key(h): h for h in old}
    new_by_key = {_hazard_key(h): h for h in new}
    changes: list[HazardChange] = []
    for key, hazard in new_by_key.items():
        previous = old_by_key.get(key)
        if previous is None:
            changes.append(_change("added", hazard, None))
        elif previous.level != hazard.level:
            changes.append(_change("level_changed", hazard, previous.level))
    for key, hazard in old_by_key.items():
        if key not in new_by_key:
            changes.append(_change("removed", hazard, hazard.level))
    changes.sort(
        key=lambda c: (c.district_code or "", c.hazard, c.valid_from, c.kind)
    )
    return changes


def _change(kind: str, hazard: Hazard, old_level: int | None) -> HazardChange:
    return HazardChange(
        kind=kind,
        hazard=hazard.hazard,
        district_code=hazard.district_code,
        level=hazard.level,
        old_level=old_level,
        valid_from=hazard.valid_from,
        valid_to=hazard.valid_to,
        source=hazard.source,
    )


@dataclass(frozen=True)
class HysteresisEntry:
    status: str
    pending: str | None = None
    pending_count: int = 0


class Hysteresis:
    """Escalate immediately; de-escalate only after two consecutive polls agree."""

    def __init__(
        self,
        initial: dict[int, str] | None = None,
        *,
        entries: dict[int, HysteresisEntry] | None = None,
    ) -> None:
        self._entries: dict[int, HysteresisEntry] = {
            place_id: HysteresisEntry(status=status)
            for place_id, status in (initial or {}).items()
        }
        if entries:
            self._entries.update(entries)

    @classmethod
    def load_from_session(cls, session: Session) -> "Hysteresis":
        rows = session.query(PlaceStatus).all()
        loaded = {
            row.place_id: HysteresisEntry(
                status=row.status or "open",
                pending=row.pending_status,
                pending_count=int(row.pending_count or 0),
            )
            for row in rows
        }
        return cls(entries=loaded)

    def entry_of(self, place_id: int) -> HysteresisEntry | None:
        return self._entries.get(place_id)

    def status_of(self, place_id: int) -> str | None:
        entry = self._entries.get(place_id)
        return entry.status if entry else None

    def update(self, place_id: int, raw_status: str) -> str:
        entry = self._entries.get(place_id)
        if entry is None:
            self._entries[place_id] = HysteresisEntry(status=raw_status)
            return raw_status
        if raw_status == entry.status:
            self._entries[place_id] = HysteresisEntry(status=entry.status)
            return entry.status
        if STATUS_RANK[raw_status] > STATUS_RANK[entry.status]:
            self._entries[place_id] = HysteresisEntry(status=raw_status)
            return raw_status

        count = entry.pending_count + 1 if entry.pending == raw_status else 1
        if count >= 2:
            self._entries[place_id] = HysteresisEntry(status=raw_status)
            return raw_status
        self._entries[place_id] = HysteresisEntry(
            status=entry.status, pending=raw_status, pending_count=count
        )
        return entry.status


def changed_place_ids(
    old_hazards: list[Hazard],
    new_hazards: list[Hazard],
    places: list,
    eval_times: dict[int, list[datetime]],
    rules: RiskRules,
) -> tuple[list[int], dict[int, list[str]]]:
    """Places whose risk_at changed at any evaluation time (for example stop arrival)."""
    changed: list[int] = []
    reasons: dict[int, list[str]] = {}
    for place in places:
        times = eval_times.get(place.id) or []
        for t in times:
            before = risk_at(place, t, old_hazards, rules)
            after = risk_at(place, t, new_hazards, rules)
            if before.level != after.level or before.status != after.status:
                changed.append(place.id)
                detail = after.reasons or before.reasons or []
                reasons[place.id] = list(dict.fromkeys(detail))
                break
    return sorted(changed), reasons


def recompute_place_status(
    session: Session,
    places: list,
    hazards: list[Hazard],
    at_by_place: dict[int, datetime],
    rules: RiskRules,
    hysteresis: Hysteresis,
    *,
    persist: bool = True,
) -> dict[int, RiskResult]:
    """Evaluate places, apply hysteresis and cache place_status rows."""
    results: dict[int, RiskResult] = {}
    now = utcnow()
    for place in places:
        t = at_by_place.get(place.id, now)
        raw = risk_at(place, t, hazards, rules)
        status = hysteresis.update(place.id, raw.status)
        result = RiskResult(level=raw.level, status=status, reasons=raw.reasons)
        results[place.id] = result
        if persist:
            entry = hysteresis.entry_of(place.id)
            session.merge(
                PlaceStatus(
                    place_id=place.id,
                    status=status,
                    reasons=json.dumps(raw.reasons),
                    as_of=now,
                    pending_status=entry.pending if entry else None,
                    pending_count=entry.pending_count if entry else 0,
                )
            )
    if persist:
        session.commit()
    return results


class RiskEngine:
    """Builds hazard state on poll and publishes RiskChanged for affected places."""

    def __init__(
        self,
        index: DistrictIndex,
        rules: RiskRules | None = None,
        event_bus=None,
        hysteresis: Hysteresis | None = None,
    ) -> None:
        from app.events import bus
        from app.risk.rules import load_rules

        self.index = index
        self.rules = rules or load_rules()
        self.event_bus = event_bus or bus
        self.hysteresis = hysteresis or Hysteresis()

    def build(
        self, alerts: list = (), forecast_points: list = ()
    ) -> list[Hazard]:
        return build_hazards(alerts, forecast_points, self.index, self.rules)

    def apply_poll(
        self,
        session: Session,
        hazards: list[Hazard],
        places: list = (),
        eval_times: dict[int, list[datetime]] | None = None,
    ) -> RiskChanged | None:
        old = load_hazard_states(session)
        changes = diff_hazard_states(old, hazards)
        write_hazard_states(session, hazards)
        log.info(
            "Risk poll wrote %d hazard states (%d changes)",
            len(hazards),
            len(changes),
        )

        changed: list[int] = []
        reasons: dict[int, list[str]] = {}
        if places and eval_times:
            changed, reasons = changed_place_ids(
                old, hazards, list(places), eval_times, self.rules
            )
        event: RiskChanged | None = None
        if changed or changes:
            event = RiskChanged(place_ids=changed, reasons=reasons)
            self.event_bus.publish(event)
            log.info("Published RiskChanged for places %s", changed)
        return event
