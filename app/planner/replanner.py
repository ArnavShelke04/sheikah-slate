"""Risk-triggered itinerary repair ladder and background worker (B6)."""

from __future__ import annotations

import asyncio
import json
import logging
import math
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from shapely import STRtree
from shapely.geometry import shape
from sqlalchemy.orm import Session

from app.api.schemas import (
    NoSafePlanEvent,
    PlanUpdatedEvent,
    RiskChangedEvent,
)
from app.events import RiskChanged
from app.models import (
    Eatery,
    Itinerary,
    ItineraryEvent,
    ItineraryMeal,
    ItineraryStop,
    Place,
)
from app.planner.candidates import Candidate
from app.planner.hours import load_time_rules, pace_settings, visit_start_windows
from app.planner.notifications import PlanEventHub
from app.planner.notifications import hub as default_hub
from app.planner.optimizer import (
    NotIncluded,
    PlannedStop,
    PlanRequest,
    SolveResult,
    _build_days,
    _day_start_windows,
)
from app.planner.service import (
    _build_route_legs,
    avoid_polygons_for,
    create_plan_bundle,
    load_places,
    plan_snapshot,
    provider_name,
)
from app.providers.base import NoSafeRouteError, RoutingProvider
from app.providers.routing_estimated import build_routing_provider
from app.risk.rules import RiskRules, load_rules
from app.risk.scoring import (
    Hazard,
    _hazard_covers_place,
    _terrain_gate_ok,
    format_reason,
    risk_at,
)
from app.risk.store import load_hazard_states

log = logging.getLogger(__name__)


def _material_signature(stops) -> tuple:
    return tuple(
        sorted(
            (
                s.place_id,
                s.day_index,
                s.arrive_ts.isoformat(),
                s.depart_ts.isoformat(),
            )
            for s in stops
        )
    )


def _frozen_signature(stops, frozen_ids: set[int]) -> tuple:
    return tuple(
        sorted(
            (
                s.place_id,
                s.day_index,
                s.seq,
                s.arrive_ts.isoformat(),
                s.depart_ts.isoformat(),
            )
            for s in stops
            if s.place_id in frozen_ids
        )
    )


def freeze_ids(stops, now: datetime, freeze_minutes: int = 45) -> set[int]:
    """Freeze completed stops, the current stop and the next stop within freeze_minutes."""
    ordered = sorted(stops, key=lambda s: (s.day_index, s.arrive_ts, s.seq))
    horizon = timedelta(minutes=freeze_minutes)
    frozen = {stop.place_id for stop in ordered if getattr(stop, "frozen", False)}
    for stop in ordered:
        if stop.depart_ts <= now or stop.arrive_ts <= now < stop.depart_ts:
            frozen.add(stop.place_id)
    for stop in ordered:
        if stop.arrive_ts > now:
            if stop.arrive_ts - now <= horizon:
                frozen.add(stop.place_id)
            break
    return frozen


def _level3_shapes(session: Session, hazards: list[Hazard]):
    polygons = avoid_polygons_for(hazards, session, min_level=3)
    shapes = []
    for text in polygons:
        try:
            shapes.append(shape(json.loads(text)))
        except Exception:
            continue
    return shapes


def _legs_for_detection(itinerary: Itinerary, stops: list[ItineraryStop]) -> list[dict]:
    metadata = json.loads(itinerary.routing_metadata) if itinerary.routing_metadata else {}
    legs = metadata.get("legs") or []
    if legs:
        return legs
    by_place = {s.place_id: s for s in stops}
    fallback = []
    for stop in stops:
        if stop.leg_geometry:
            fallback.append(
                {
                    "day_index": stop.day_index,
                    "from_place_id": None,
                    "to_place_id": stop.place_id,
                    "geometry": json.loads(stop.leg_geometry),
                }
            )
    _ = by_place
    return fallback


def _remaining_stop_ids(stops: list[ItineraryStop], now: datetime) -> set[int]:
    return {s.place_id for s in stops if s.depart_ts > now}


def leg_intersects_level3(
    itinerary: Itinerary,
    stops: list[ItineraryStop],
    level3_shapes: list,
    tree: STRtree | None,
    now: datetime,
) -> bool:
    if not level3_shapes or tree is None:
        return False
    remaining = _remaining_stop_ids(stops, now)
    if not remaining:
        return False
    for leg in _legs_for_detection(itinerary, stops):
        dest = leg.get("to_place_id")
        if dest is not None and dest not in remaining:
            continue
        geometry = leg.get("geometry")
        if not geometry:
            continue
        if dest is None:
            day_stops = [s for s in stops if s.day_index == leg.get("day_index")]
            if not any(s.place_id in remaining for s in day_stops):
                continue
        try:
            line = shape(geometry)
        except Exception:
            continue
        for idx in tree.query(line):
            if level3_shapes[int(idx)].intersects(line):
                return True
    return False


def affected_itineraries(
    session: Session,
    event: RiskChanged,
    hazards: list[Hazard],
    now: datetime,
) -> list[Itinerary]:
    """Active itineraries with a remaining changed stop or a remaining leg crossing level 3."""
    changed = set(event.place_ids or [])
    level3 = _level3_shapes(session, hazards)
    tree = STRtree(level3) if level3 else None
    affected: list[Itinerary] = []
    itineraries = session.query(Itinerary).filter(Itinerary.status == "active").all()
    for itinerary in itineraries:
        stops = (
            session.query(ItineraryStop)
            .filter(ItineraryStop.itinerary_id == itinerary.id)
            .order_by(ItineraryStop.seq)
            .all()
        )
        remaining = _remaining_stop_ids(stops, now)
        if changed & remaining:
            affected.append(itinerary)
            continue
        if leg_intersects_level3(itinerary, stops, level3, tree, now):
            affected.append(itinerary)
            continue
        meals = (
            session.query(ItineraryMeal)
            .filter(
                ItineraryMeal.itinerary_id == itinerary.id,
                ItineraryMeal.eatery_id.isnot(None),
            )
            .all()
        )
        if not meals:
            continue
        request = _request_from_itinerary(itinerary)
        days = {day.index: day for day in _build_days(request, load_time_rules())}
        rules = load_rules()
        for meal in meals:
            eatery = session.get(Eatery, meal.eatery_id)
            day = days.get(meal.day_index)
            if eatery is None or day is None or day.lunch_start is None:
                continue
            if risk_at(eatery, day.lunch_start, hazards, rules).status == "blocked":
                affected.append(itinerary)
                break
    return affected


def _fits_daily_schedule(
    stop_arrive: datetime,
    stop_depart: datetime,
    request: PlanRequest,
    time_rules: dict,
) -> bool:
    if stop_arrive < request.start_ts or stop_depart > request.end_ts:
        return False
    midnight = datetime.combine(stop_arrive.date(), datetime.min.time())
    start_min = time_rules["daily_window"]["start"]
    end_min = time_rules["daily_window"]["end"]
    for value, default in ((request.daily_start, start_min), (request.daily_end, end_min)):
        try:
            datetime.strptime((value or default).strip(), "%H:%M")
        except (AttributeError, ValueError):
            return False
    start_clock = datetime.strptime(request.daily_start or start_min, "%H:%M")
    end_clock = datetime.strptime(request.daily_end or end_min, "%H:%M")
    day_start = midnight + timedelta(hours=start_clock.hour, minutes=start_clock.minute)
    day_end = midnight + timedelta(hours=end_clock.hour, minutes=end_clock.minute)
    if stop_arrive < max(request.start_ts, day_start):
        return False
    if stop_depart > min(request.end_ts, day_end):
        return False
    lunch = time_rules.get("lunch", {})
    if lunch.get("enabled", True):
        duration = timedelta(minutes=int(lunch.get("duration_minutes", 60)))
        earliest = midnight + timedelta(minutes=int(lunch.get("earliest_start_minutes", 720)))
        latest = midnight + timedelta(minutes=int(lunch.get("latest_start_minutes", 840)))
        window_start = max(request.start_ts, day_start)
        window_end = min(request.end_ts, day_end)
        lunch_relevant = window_end > earliest and window_start < latest + duration
        lunch_start = max(window_start, earliest)
        if (
            lunch_relevant
            and lunch_start <= latest
            and lunch_start + duration <= window_end
        ):
            lunch_end = lunch_start + duration
            if stop_arrive < lunch_end and stop_depart > lunch_start:
                return False
    return True


def stop_is_safe(
    place: Place,
    arrive: datetime,
    visit_seconds: int,
    hazards: list[Hazard],
    rules: RiskRules,
    *,
    time_rules: dict | None = None,
    check_openings: bool = True,
    request: PlanRequest | None = None,
) -> bool:
    """Whole visit must avoid level >= 2 hazards and fit opening/sun windows."""
    time_rules = time_rules or load_time_rules()
    end = arrive + timedelta(seconds=visit_seconds)
    if request is not None and not _fits_daily_schedule(arrive, end, request, time_rules):
        return False
    for hazard in hazards:
        if hazard.level < 2:
            continue
        if not _terrain_gate_ok(place, hazard, rules):
            continue
        if not _hazard_covers_place(place, hazard):
            continue
        if hazard.valid_from < end and hazard.valid_to > arrive:
            return False
    if risk_at(place, arrive, hazards, rules).level >= 2:
        return False
    if check_openings:
        windows = visit_start_windows(
            place, arrive.date(), visit_seconds / 60.0, rules=time_rules
        )
        if not any(low <= arrive <= high for low, high in windows):
            return False
    return True


def _request_from_itinerary(itinerary: Itinerary) -> PlanRequest:
    metadata = json.loads(itinerary.routing_metadata) if itinerary.routing_metadata else {}
    req = metadata.get("request", {})
    return PlanRequest(
        base_lat=itinerary.base_lat,
        base_lon=itinerary.base_lon,
        start_ts=itinerary.start_ts,
        end_ts=itinerary.end_ts,
        interests=tuple(json.loads(itinerary.interests) if itinerary.interests else []),
        pace=itinerary.pace,
        must_visit_ids=tuple(req.get("must_visit_ids", [])),
        max_daily_drive_seconds=int(req.get("max_daily_drive_seconds", 8 * 3600)),
        daily_start=req.get("daily_start", "09:00"),
        daily_end=req.get("daily_end", "19:00"),
        transport_mode=req.get("transport_mode", "car"),
        diet=req.get("diet", "any"),
    )


def _visit_seconds(place: Place, request: PlanRequest, time_rules: dict) -> int:
    factor, _ = pace_settings(request.pace, time_rules)
    return int(math.ceil(max(0.0, place.visit_minutes * 60.0 * factor)))


def _day_bounds(
    request: PlanRequest, day_date, time_rules: dict
) -> tuple[datetime, datetime]:
    start_text = request.daily_start or time_rules["daily_window"]["start"]
    end_text = request.daily_end or time_rules["daily_window"]["end"]
    start_clock = datetime.strptime(start_text.strip(), "%H:%M")
    end_clock = datetime.strptime(end_text.strip(), "%H:%M")
    midnight = datetime.combine(day_date, datetime.min.time())
    day_start = max(
        request.start_ts,
        midnight + timedelta(hours=start_clock.hour, minutes=start_clock.minute),
    )
    day_end = min(
        request.end_ts,
        midnight + timedelta(hours=end_clock.hour, minutes=end_clock.minute),
    )
    return day_start, day_end


def _finite_travel(matrix, start_idx: int, end_idx: int) -> int | None:
    try:
        value = matrix[start_idx][end_idx]
    except (IndexError, TypeError):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0 or value >= 1e8:
        return None
    return int(math.ceil(float(value)))


def _not_included_reason(place: Place, arrive: datetime, hazards, rules) -> str:
    for hazard in sorted(hazards, key=lambda h: (-h.level, h.hazard)):
        if hazard.level < 2:
            continue
        if not (_terrain_gate_ok(place, hazard, rules) and _hazard_covers_place(place, hazard)):
            continue
        if hazard.valid_from <= arrive < hazard.valid_to:
            return format_reason(hazard)
    for hazard in sorted(hazards, key=lambda h: (-h.level, h.hazard)):
        if hazard.level < 2:
            continue
        if _terrain_gate_ok(place, hazard, rules) and _hazard_covers_place(place, hazard):
            return format_reason(hazard)
    return "no safe plan: blocked or infeasible at planned time"


def original_lookup(stops, place_id: int, fallback: PlannedStop) -> PlannedStop:
    return next((s for s in stops if s.place_id == place_id), fallback)


@dataclass
class _ReplanOutcome:
    stops: list[PlannedStop] | None
    not_included: list[NotIncluded]
    rung: str
    reason: str


class Replanner:
    def __init__(
        self,
        session_factory=None,
        *,
        clock=None,
        bus=None,
        hub: PlanEventHub | None = None,
        routing: RoutingProvider | None = None,
        rules: RiskRules | None = None,
        debounce_seconds: int = 30,
        min_interval_seconds: int = 300,
        freeze_minutes: int = 45,
        solver_time_limit_seconds: float = 5.0,
        resequence_time_limit_seconds: float = 2.0,
    ) -> None:
        if session_factory is None:
            from app.db import get_session_factory

            session_factory = get_session_factory()
        self.session_factory = session_factory
        self.clock = clock or (lambda: datetime.now())
        self.bus = bus
        self.hub = hub or default_hub
        self.routing = routing or build_routing_provider()
        self.rules = rules or load_rules()
        self.debounce_seconds = debounce_seconds
        self.min_interval_seconds = min_interval_seconds
        self.freeze_minutes = freeze_minutes
        self.solver_time_limit_seconds = solver_time_limit_seconds
        self.resequence_time_limit_seconds = resequence_time_limit_seconds
        self._state: dict[int, dict] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._task: asyncio.Task | None = None
        self._queue = None

    def _lock(self, itinerary_id: int) -> asyncio.Lock:
        if itinerary_id not in self._locks:
            self._locks[itinerary_id] = asyncio.Lock()
        return self._locks[itinerary_id]

    def _now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is not None:
            return value.replace(tzinfo=None)
        return value

    def _gate(self, itinerary_id: int, now: datetime, newly_blocked: bool) -> bool:
        state = self._state.setdefault(
            itinerary_id, {"last_event": None, "last_replan": None}
        )
        if newly_blocked:
            return True
        if state["last_event"] is not None:
            elapsed = (now - state["last_event"]).total_seconds()
            if 0 <= elapsed < self.debounce_seconds:
                return False
        if state["last_replan"] is not None:
            elapsed = (now - state["last_replan"]).total_seconds()
            if 0 <= elapsed < self.min_interval_seconds:
                return False
        return True

    def _newly_blocked(
        self,
        session: Session,
        itinerary: Itinerary,
        event: RiskChanged,
        hazards: list[Hazard],
        now: datetime,
    ) -> bool:
        changed = set(event.place_ids or [])
        if not changed:
            return False
        stops = (
            session.query(ItineraryStop)
            .filter(ItineraryStop.itinerary_id == itinerary.id)
            .order_by(ItineraryStop.seq)
            .all()
        )
        for stop in stops:
            if stop.depart_ts <= now or stop.place_id not in changed:
                continue
            place = session.get(Place, stop.place_id)
            if place is None:
                continue
            if risk_at(place, stop.arrive_ts, hazards, self.rules).status == "blocked":
                return True
            for hazard in hazards:
                if hazard.level < 3:
                    continue
                if not _terrain_gate_ok(place, hazard, self.rules):
                    continue
                if not _hazard_covers_place(place, hazard):
                    continue
                if hazard.valid_from < stop.depart_ts and hazard.valid_to > stop.arrive_ts:
                    return True
        return False

    async def handle_event(self, event: RiskChanged) -> list[int]:
        now = self._now()
        affected_ids: list[int] = []
        with self.session_factory() as session:
            hazards = load_hazard_states(session)
            affected = affected_itineraries(session, event, hazards, now)
            for itinerary in affected:
                itinerary_id = itinerary.id
                newly_blocked = self._newly_blocked(
                    session, itinerary, event, hazards, now
                )
                # risk_changed is pushed even when the replan gate suppresses work.
                state = self._state.get(itinerary_id)
                reason_map = {
                    str(k): list(v) for k, v in (event.reasons or {}).items()
                }
                self.hub.publish(
                    itinerary_id,
                    "risk_changed",
                    RiskChangedEvent(
                        itinerary_id=itinerary_id,
                        place_ids=list(event.place_ids or []),
                        reasons=reason_map,
                    ).model_dump(),
                )
                if not self._gate(itinerary_id, now, newly_blocked):
                    if state is not None:
                        pass
                    continue
                gate_state = self._state.setdefault(
                    itinerary_id, {"last_event": None, "last_replan": None}
                )
                gate_state["last_event"] = now
                async with self._lock(itinerary_id):
                    try:
                        succeeded = await self._replan(
                            session, itinerary_id, event, hazards, now, newly_blocked
                        )
                    except Exception:
                        log.exception("Replan failed for itinerary %s", itinerary_id)
                        succeeded = False
                    if succeeded:
                        gate_state["last_replan"] = now
                        affected_ids.append(itinerary_id)
        return affected_ids

    def _plan_signature(self, session: Session, itinerary_id: int) -> tuple:
        stops = (
            session.query(ItineraryStop)
            .filter(ItineraryStop.itinerary_id == itinerary_id)
            .order_by(ItineraryStop.seq)
            .all()
        )
        return tuple(
            (s.place_id, s.day_index, s.arrive_ts.isoformat(), s.depart_ts.isoformat())
            for s in stops
        )

    async def _replan(
        self,
        session: Session,
        itinerary_id: int,
        event: RiskChanged,
        hazards: list[Hazard],
        now: datetime,
        newly_blocked: bool,
        *,
        trigger: str = "risk",
    ) -> bool:
        itinerary = session.get(Itinerary, itinerary_id)
        if itinerary is None:
            return False
        rows = (
            session.query(ItineraryStop)
            .filter(ItineraryStop.itinerary_id == itinerary_id)
            .order_by(ItineraryStop.seq)
            .all()
        )
        request = _request_from_itinerary(itinerary)
        places = {p.id: p for p in load_places(session)}
        existing_stops = [
            PlannedStop(
                place_id=r.place_id,
                day_index=r.day_index,
                seq=r.seq,
                arrive_ts=r.arrive_ts,
                depart_ts=r.depart_ts,
                status="open",
                reasons=(),
            )
            for r in rows
        ]
        original_frozen = {
            r.place_id
            for r in rows
            if r.frozen or r.place_id in freeze_ids(existing_stops, now, self.freeze_minutes)
        }
        original_frozen_sig = _frozen_signature(existing_stops, original_frozen)
        changed = set(event.place_ids or [])
        duration_map = {
            s.place_id: _visit_seconds(places[s.place_id], request, load_time_rules())
            for s in existing_stops
            if s.place_id in places
        }
        outcome: _ReplanOutcome | None = None

        # Rung 1: swap affected non-frozen stops for same-category safe places.
        swap = await self._rung_swap(
            session, request, existing_stops, original_frozen, changed, places,
            hazards, duration_map,
        )
        if swap is not None:
            outcome = swap
        if outcome is None:
            # Rung 2: resequence the same set in 2 seconds or less.
            reseq = await self._rung_resequence(
                session, request, existing_stops, original_frozen, places, hazards,
                duration_map,
            )
            if reseq is not None:
                outcome = reseq
        if outcome is None:
            # Rung 3: re-solve with previous stops' penalties x1.2.
            resolved = await self._rung_resolve(
                session, request, existing_stops, original_frozen, changed, places,
                hazards, rows,
            )
            if resolved is not None:
                outcome = resolved
        if outcome is None:
            # Rung 4: best safe partial plan, hold position or shelter.
            outcome = self._rung_partial(
                request, existing_stops, original_frozen, places, hazards, duration_map
            )

        if outcome.stops is None:
            return False
        new_stops = sorted(
            outcome.stops, key=lambda s: (s.day_index, s.arrive_ts, s.place_id)
        )
        # Frozen stops must be present exactly as they were (place, day, seq, times).
        frozen_rows = {s.place_id: s for s in existing_stops if s.place_id in original_frozen}
        if not set(frozen_rows) <= {s.place_id for s in new_stops}:
            return False
        new_stops = [
            frozen_rows[s.place_id] if s.place_id in frozen_rows else s for s in new_stops
        ]
        new_stops.sort(key=lambda s: (s.day_index, s.arrive_ts, s.place_id))

        time_rules = load_time_rules()
        # Reject any rung that is unsafe. Frozen stops cannot change, so they are
        # kept even if a hazard now covers their past arrival.
        checked_stops: list[PlannedStop] = []
        for stop in new_stops:
            if stop.place_id in original_frozen:
                checked_stops.append(stop)
                continue
            place = places.get(stop.place_id)
            if place is None or stop.day_index < 0:
                return False
            visit = duration_map.get(stop.place_id) or _visit_seconds(
                place, request, time_rules
            )
            stop_depart = stop.arrive_ts + timedelta(seconds=visit)
            if not stop_is_safe(
                place,
                stop.arrive_ts,
                visit,
                hazards,
                self.rules,
                time_rules=time_rules,
                request=request,
            ):
                return False
            checked_stops.append(
                PlannedStop(
                    place_id=stop.place_id,
                    day_index=stop.day_index,
                    seq=stop.seq,
                    arrive_ts=stop.arrive_ts,
                    depart_ts=stop_depart,
                    status=stop.status,
                    reasons=stop.reasons,
                )
            )
        new_stops = checked_stops
        by_day: dict[int, list[PlannedStop]] = {}
        for stop in new_stops:
            by_day.setdefault(stop.day_index, []).append(stop)
        for day_stops in by_day.values():
            ordered_day = sorted(
                day_stops, key=lambda item: (item.arrive_ts, item.place_id)
            )
            for previous, following in zip(ordered_day, ordered_day[1:], strict=False):
                if previous.depart_ts > following.arrive_ts:
                    return False
        if _frozen_signature(new_stops, original_frozen) != original_frozen_sig:
            return False

        # Assign sequence numbers: frozen stop seq values stay fixed, remaining
        # stops are numbered after them in day/time order.
        frozen_seq = {pid: row.seq for pid, row in frozen_rows.items()}
        next_seq = max(frozen_seq.values(), default=-1) + 1
        numbered: list[PlannedStop] = []
        for stop in new_stops:
            seq = frozen_seq.get(stop.place_id, next_seq)
            if stop.place_id not in frozen_seq:
                next_seq += 1
            numbered.append(
                PlannedStop(
                    place_id=stop.place_id,
                    day_index=stop.day_index,
                    seq=seq,
                    arrive_ts=stop.arrive_ts,
                    depart_ts=stop.depart_ts,
                    status=stop.status,
                    reasons=stop.reasons,
                )
            )
        new_stops = numbered
        if _frozen_signature(new_stops, original_frozen) != original_frozen_sig:
            return False

        # Material change check ignores frozen flags only; compare stop layouts.
        old_sig = _material_signature(
            [
                PlannedStop(
                    s.place_id, s.day_index, s.seq, s.arrive_ts, s.depart_ts, "open"
                )
                for s in existing_stops
            ]
        )
        new_sig = _material_signature(new_stops)
        stops_changed = old_sig != new_sig
        from app.planner.meals import (
            apply_meal_plan,
            load_meal_rules,
            meal_rows_for_itinerary,
            meal_rows_match,
            plan_meals,
        )

        existing_meals = meal_rows_for_itinerary(session, itinerary_id)
        planned_meals, meal_reasons = plan_meals(
            request=request,
            days=_build_days(request, time_rules),
            stops=new_stops,
            places_by_id=places,
            eateries=session.query(Eatery).order_by(Eatery.id).all(),
            hazards=hazards,
            risk_rules=self.rules,
            time_rules=time_rules,
            meal_rules=load_meal_rules(),
            existing=existing_meals,
            preserve_manual=True,
        )
        meals_differ = not meal_rows_match(planned_meals, existing_meals)
        meals_changed = (bool(existing_meals) and meals_differ) or (
            stops_changed and planned_meals != []
        )
        material = stops_changed or meals_changed
        if not material:
            # Persist only new frozen markers; no version/event/plan_updated.
            if meals_differ and planned_meals:
                apply_meal_plan(session, itinerary_id, planned_meals)
                session.commit()
            self._persist_frozen(session, itinerary_id, original_frozen)
            return False

        try:
            legs = await self._refresh_legs(
                request, new_stops, places, session, hazards, rows
            )
        except NoSafeRouteError:
            if outcome.rung != "no_safe_plan":
                log.info(
                    "Replan for itinerary %s crosses a level-3 polygon", itinerary_id
                )
                return False
            # Rung 4 reports the best safe partial plan even when remaining legs
            # still touch a hazard polygon; the no_safe_plan event tells the
            # traveler to hold position or shelter.
            legs = await self._refresh_legs(
                request, new_stops, places, session, hazards, rows, avoid_polygons=[]
            )
        except ValueError:
            log.info("Replan for itinerary %s has invalid route input", itinerary_id)
            return False
        before = plan_snapshot(session, itinerary)
        old_not_included = (
            json.loads(itinerary.not_included) if itinerary.not_included else []
        )
        removed_ids = {s.place_id for s in existing_stops} - {
            s.place_id for s in new_stops
        }
        added_ids = {s.place_id for s in new_stops} - {
            s.place_id for s in existing_stops
        }
        not_included = [
            item for item in old_not_included if item.get("place_id") not in added_ids
        ]
        for removed_id in removed_ids:
            place = places.get(removed_id)
            if place is None:
                continue
            reason = outcome.reason
            if removed_id not in {n.place_id for n in outcome.not_included}:
                not_included.append(
                    {"place_id": removed_id, "name": place.name, "reason": reason}
                )
        for item in outcome.not_included:
            if item.place_id is None:
                continue
            if item.place_id not in {x.get("place_id") for x in not_included}:
                not_included.append(
                    {
                        "place_id": item.place_id,
                        "name": item.name,
                        "reason": item.reason,
                    }
                )
        if material:
            itinerary.version += 1
        itinerary.not_included = json.dumps(not_included)
        metadata = json.loads(itinerary.routing_metadata) if itinerary.routing_metadata else {}
        metadata["legs"] = legs
        itinerary.routing_metadata = json.dumps(metadata)
        estimated = bool(getattr(self.routing, "estimated", False))
        itinerary.routing_estimated = estimated
        itinerary.routing_provider = provider_name(self.routing)
        session.query(ItineraryStop).filter(
            ItineraryStop.itinerary_id == itinerary_id
        ).delete()
        frozen_places = original_frozen
        for stop in new_stops:
            incoming = next(
                (
                    leg
                    for leg in legs
                    if leg["day_index"] == stop.day_index
                    and leg["to_place_id"] == stop.place_id
                ),
                None,
            )
            session.add(
                ItineraryStop(
                    itinerary_id=itinerary_id,
                    seq=stop.seq,
                    place_id=stop.place_id,
                    arrive_ts=stop.arrive_ts,
                    depart_ts=stop.depart_ts,
                    frozen=stop.place_id in frozen_places,
                    day_index=stop.day_index,
                    leg_geometry=json.dumps(incoming["geometry"])
                    if incoming and incoming.get("geometry")
                    else None,
                    leg_seconds=incoming["seconds"] if incoming else None,
                    leg_meters=incoming["meters"] if incoming else None,
                    leg_estimated=bool(incoming["estimated"]) if incoming else False,
                )
            )
        session.flush()
        if planned_meals:
            apply_meal_plan(session, itinerary_id, planned_meals)
        event_reason = outcome.reason
        if meal_reasons:
            event_reason = "; ".join([outcome.reason, *meal_reasons])
        after = plan_snapshot(session, itinerary)
        session.add(
            ItineraryEvent(
                itinerary_id=itinerary_id,
                ts=now,
                trigger=trigger,
                before=json.dumps(before),
                after=json.dumps(after),
                reason=event_reason,
            )
        )
        session.commit()
        if outcome.rung == "no_safe_plan":
            self.hub.publish(
                itinerary_id,
                "no_safe_plan",
                NoSafePlanEvent(
                    itinerary_id=itinerary_id,
                    version=itinerary.version,
                    reason=event_reason,
                ).model_dump(),
            )
        else:
            self.hub.publish(
                itinerary_id,
                "plan_updated",
                PlanUpdatedEvent(
                    itinerary_id=itinerary_id,
                    version=itinerary.version,
                    reason=event_reason,
                    added_place_ids=sorted(added_ids),
                    removed_place_ids=sorted(removed_ids),
                ).model_dump(),
            )
        return True

    def _persist_frozen(self, session: Session, itinerary_id: int, frozen: set[int]) -> None:
        rows = (
            session.query(ItineraryStop)
            .filter(ItineraryStop.itinerary_id == itinerary_id)
            .all()
        )
        changed = False
        for row in rows:
            if row.place_id in frozen and not row.frozen:
                row.frozen = True
                changed = True
        if changed:
            session.commit()

    async def _refresh_legs(
        self, request, stops, places, session, hazards, rows, *, avoid_polygons=None
    ):
        if not stops:
            return []
        candidates = [
            Candidate(place=places[pid], score=places[pid].base_score)
            for pid in dict.fromkeys(s.place_id for s in stops)
            if pid in places
        ]
        result = SolveResult(stops=tuple(stops))
        avoid = (
            avoid_polygons_for(hazards, session, min_level=3)
            if avoid_polygons is None
            else list(avoid_polygons)
        )
        return await _build_route_legs(
            request,
            result,
            candidates,
            self.routing,
            avoid,
            hazards=hazards,
            session=session,
        )

    async def _rung_swap(
        self,
        session,
        request,
        stops,
        frozen,
        changed,
        places,
        hazards,
        duration_map,
    ) -> _ReplanOutcome | None:
        targets = [
            s for s in stops if s.place_id not in frozen and s.place_id in changed
        ]
        if not targets:
            return None
        used = {s.place_id for s in stops}
        replacements: dict[int, tuple[Place, datetime, datetime]] = {}
        time_rules = load_time_rules()
        buffer_seconds = int(pace_settings(request.pace, time_rules)[1] * 60)
        avoid = avoid_polygons_for(hazards, session, min_level=3)
        for target in targets:
            old_place = places.get(target.place_id)
            if old_place is None:
                return None
            day_rows = sorted(
                [s for s in stops if s.day_index == target.day_index],
                key=lambda s: s.seq,
            )
            idx = next(
                (i for i, s in enumerate(day_rows) if s.place_id == target.place_id),
                None,
            )
            if idx is None:
                return None
            prev_stop = day_rows[idx - 1] if idx > 0 else None
            next_stop = day_rows[idx + 1] if idx + 1 < len(day_rows) else None
            prev_place = places.get(prev_stop.place_id) if prev_stop else None
            next_place = places.get(next_stop.place_id) if next_stop else None
            prev_point = (
                (prev_place.lat, prev_place.lon)
                if prev_place is not None
                else (request.base_lat, request.base_lon)
            )
            next_point = (
                (next_place.lat, next_place.lon)
                if next_place is not None
                else (request.base_lat, request.base_lon)
            )
            old_point = (old_place.lat, old_place.lon)
            day_start, day_end = _day_bounds(
                request, target.arrive_ts.date(), time_rules
            )
            prev_ready = (
                prev_stop.depart_ts + timedelta(seconds=buffer_seconds)
                if prev_stop
                else day_start
            )
            next_arrive = next_stop.arrive_ts if next_stop else day_end
            best: tuple[tuple, Place, datetime, datetime] | None = None
            for place in places.values():
                if place.id in used or place.id in replacements:
                    continue
                if (place.category or "").lower() != (old_place.category or "").lower():
                    continue
                visit_seconds = _visit_seconds(place, request, time_rules)
                try:
                    matrix = await self.routing.matrix(
                        [prev_point, old_point, (place.lat, place.lon), next_point],
                        avoid,
                    )
                except Exception:
                    continue
                if len(matrix) < 4 or any(len(row) < 4 for row in matrix):
                    continue
                to_new = matrix[0][2]
                from_new = matrix[2][3]
                if (
                    not math.isfinite(to_new)
                    or not math.isfinite(from_new)
                    or to_new >= 1e8
                    or from_new >= 1e8
                ):
                    continue
                old_path = matrix[0][1] + matrix[1][3]
                new_path = to_new + from_new
                if not math.isfinite(old_path):
                    old_path = 0.0
                earliest_arrive = prev_ready + timedelta(seconds=to_new)
                arrive = max(target.arrive_ts, earliest_arrive)
                depart = arrive + timedelta(seconds=visit_seconds)
                if depart + timedelta(
                    seconds=buffer_seconds + from_new
                ) > next_arrive:
                    continue
                if not stop_is_safe(
                    place,
                    arrive,
                    visit_seconds,
                    hazards,
                    self.rules,
                    time_rules=time_rules,
                    request=request,
                ):
                    continue
                if any(row.place_id not in places for row in day_rows):
                    continue
                trial_day = [
                    (
                        place.lat,
                        place.lon,
                    )
                    if row.place_id == target.place_id
                    else (
                        places[row.place_id].lat,
                        places[row.place_id].lon,
                    )
                    for row in day_rows
                ]
                day_points = [
                    (request.base_lat, request.base_lon),
                    *trial_day,
                    (request.base_lat, request.base_lon),
                ]
                try:
                    day_matrix = await self.routing.matrix(day_points, avoid)
                except Exception:
                    continue
                if len(day_matrix) != len(day_points):
                    continue
                total_drive = 0
                route_ok = True
                for i in range(len(day_points) - 1):
                    edge = _finite_travel(day_matrix, i, i + 1)
                    if edge is None:
                        route_ok = False
                        break
                    total_drive += edge
                if not route_ok or total_drive > request.max_daily_drive_seconds:
                    continue
                detour = new_path - old_path
                key = (-float(place.base_score), detour, place.id)
                if best is None or key < best[0]:
                    best = (key, place, arrive, depart)
            if best is None:
                return None
            _, replacement, arrive, depart = best
            replacements[target.place_id] = (replacement, arrive, depart)
            used.add(replacement.id)
        new_stops: list[PlannedStop] = []
        for stop in stops:
            if stop.place_id in replacements:
                place, arrive, depart = replacements[stop.place_id]
                new_stops.append(
                    PlannedStop(
                        place_id=place.id,
                        day_index=stop.day_index,
                        seq=stop.seq,
                        arrive_ts=arrive,
                        depart_ts=depart,
                        status="open",
                        reasons=(),
                    )
                )
            else:
                new_stops.append(stop)
        reason_bits = []
        for old_id in sorted(replacements):
            new_place, _, _ = replacements[old_id]
            old_place = places[old_id]
            target = next(s for s in stops if s.place_id == old_id)
            detail = _not_included_reason(old_place, target.arrive_ts, hazards, self.rules)
            reason_bits.append(
                f"Swapped {old_place.name} for {new_place.name}: {detail}"
            )
        reason = "; ".join(reason_bits) + " (risk changed)"
        return _ReplanOutcome(new_stops, [], "swap", reason)

    def _day_stops_safe(
        self,
        day_stops: list[PlannedStop],
        request: PlanRequest,
        places: dict[int, Place],
        frozen: set[int],
        hazards: list[Hazard],
        duration_map: dict[int, int],
        time_rules: dict,
    ) -> bool:
        ordered = sorted(day_stops, key=lambda s: (s.arrive_ts, s.seq))
        previous = None
        for stop in ordered:
            if previous is not None and previous.depart_ts > stop.arrive_ts:
                return False
            if stop.place_id not in frozen:
                place = places.get(stop.place_id)
                if place is None:
                    return False
                visit = duration_map.get(stop.place_id) or _visit_seconds(
                    place, request, time_rules
                )
                if not stop_is_safe(
                    place,
                    stop.arrive_ts,
                    visit,
                    hazards,
                    self.rules,
                    time_rules=time_rules,
                    request=request,
                ):
                    return False
                if stop.depart_ts <= stop.arrive_ts:
                    return False
            previous = stop
        return True

    def _existing_day_valid(
        self,
        day_stops: list[PlannedStop],
        matrix,
        day_start: datetime,
        day_end: datetime,
        request: PlanRequest,
        places: dict[int, Place],
        frozen: set[int],
        hazards: list[Hazard],
        duration_map: dict[int, int],
        time_rules: dict,
    ) -> bool:
        buffer_seconds = int(pace_settings(request.pace, time_rules)[1] * 60)
        current_idx = 0
        current_time = day_start
        total_drive = 0
        last_depart = day_start
        for stop in day_stops:
            place = places.get(stop.place_id)
            if place is None:
                return False
            stop_idx = next(
                (i + 1 for i, item in enumerate(day_stops) if item is stop), None
            )
            if stop_idx is None:
                return False
            travel = _finite_travel(matrix, current_idx, stop_idx)
            if travel is None:
                return False
            total_drive += travel
            if total_drive > request.max_daily_drive_seconds:
                return False
            if current_time + timedelta(seconds=travel) > stop.arrive_ts:
                return False
            if stop.depart_ts <= stop.arrive_ts:
                return False
            if stop.place_id not in frozen:
                visit = duration_map.get(stop.place_id) or _visit_seconds(
                    place, request, time_rules
                )
                if not stop_is_safe(
                    place,
                    stop.arrive_ts,
                    visit,
                    hazards,
                    self.rules,
                    time_rules=time_rules,
                    request=request,
                ):
                    return False
            current_idx = stop_idx
            current_time = stop.depart_ts + timedelta(seconds=buffer_seconds)
            last_depart = stop.depart_ts
        return_travel = _finite_travel(matrix, current_idx, 0)
        if return_travel is None:
            return False
        total_drive += return_travel
        if total_drive > request.max_daily_drive_seconds:
            return False
        finish = last_depart + timedelta(
            seconds=buffer_seconds + return_travel
        )
        return finish <= day_end

    def _evaluate_resequence_order(
        self,
        order: list[PlannedStop],
        matrix,
        day,
        day_start: datetime,
        day_end: datetime,
        request: PlanRequest,
        places: dict[int, Place],
        frozen: set[int],
        hazards: list[Hazard],
        duration_map: dict[int, int],
        time_rules: dict,
        original_by_id: dict[int, PlannedStop],
    ) -> tuple[list[PlannedStop], tuple[int, int, tuple[int, ...]]] | None:
        """Recompute earliest safe arrivals for one candidate day order."""
        matrix_index = {
            stop.place_id: index + 1 for index, stop in enumerate(original_by_id.values())
        }
        # Build matrix indices from the caller-provided order of original stops.
        # The caller supplies ``matrix_index`` via attribute on the matrix row list? No:
        # we pass a dedicated mapping through original_by_id insertion order below.
        buffer_seconds = int(pace_settings(request.pace, time_rules)[1] * 60)
        current_idx = 0
        current_time = day_start
        total_drive = 0
        last_depart = day_start
        scheduled: list[PlannedStop] = []
        for stop in order:
            place = places.get(stop.place_id)
            if place is None:
                return None
            stop_idx = matrix_index.get(stop.place_id)
            if stop_idx is None:
                return None
            travel = _finite_travel(matrix, current_idx, stop_idx)
            if travel is None:
                return None
            total_drive += travel
            if total_drive > request.max_daily_drive_seconds:
                return None
            if stop.place_id in frozen:
                if current_time + timedelta(seconds=travel) > stop.arrive_ts:
                    return None
                if stop.depart_ts <= stop.arrive_ts:
                    return None
                if stop.arrive_ts < day_start or stop.depart_ts > day_end:
                    return None
                scheduled.append(
                    PlannedStop(
                        place_id=stop.place_id,
                        day_index=stop.day_index,
                        seq=stop.seq,
                        arrive_ts=stop.arrive_ts,
                        depart_ts=stop.depart_ts,
                        status=stop.status,
                        reasons=stop.reasons,
                    )
                )
                current_idx = stop_idx
                current_time = stop.depart_ts + timedelta(seconds=buffer_seconds)
                last_depart = stop.depart_ts
                continue
            visit = duration_map.get(stop.place_id) or _visit_seconds(
                place, request, time_rules
            )
            earliest = current_time + timedelta(seconds=travel)
            earliest_offset = math.ceil(
                (earliest - request.start_ts).total_seconds()
            )
            allowed = _day_start_windows(
                place, day, request, visit, hazards, self.rules, time_rules
            )
            chosen = None
            for low, high in allowed:
                if high < earliest_offset:
                    continue
                offset = max(low, earliest_offset)
                if offset <= high:
                    chosen = offset
                    break
            if chosen is None:
                return None
            arrive = request.start_ts + timedelta(seconds=int(chosen))
            depart = arrive + timedelta(seconds=visit)
            if arrive < day_start or depart > day_end:
                return None
            if not stop_is_safe(
                place,
                arrive,
                visit,
                hazards,
                self.rules,
                time_rules=time_rules,
                request=request,
            ):
                return None
            risk = risk_at(place, arrive, hazards, self.rules)
            scheduled.append(
                PlannedStop(
                    place_id=stop.place_id,
                    day_index=stop.day_index,
                    seq=stop.seq,
                    arrive_ts=arrive,
                    depart_ts=depart,
                    status=risk.status,
                    reasons=tuple(risk.reasons),
                )
            )
            current_idx = stop_idx
            current_time = depart + timedelta(seconds=buffer_seconds)
            last_depart = depart
        return_travel = _finite_travel(matrix, current_idx, 0)
        if return_travel is None:
            return None
        total_drive += return_travel
        if total_drive > request.max_daily_drive_seconds:
            return None
        finish = last_depart + timedelta(
            seconds=buffer_seconds + return_travel
        )
        if finish > day_end:
            return None
        finish_offset = int((finish - request.start_ts).total_seconds())
        return scheduled, (total_drive, finish_offset, tuple(s.place_id for s in scheduled))

    async def _rung_resequence(
        self,
        session,
        request,
        stops,
        frozen,
        places,
        hazards,
        duration_map,
    ) -> _ReplanOutcome | None:
        import itertools

        time_rules = load_time_rules()
        days = _build_days(request, time_rules)
        day_by_date = {day.day: day for day in days}
        avoid = avoid_polygons_for(hazards, session, min_level=3)
        day_map: dict[int, list[PlannedStop]] = {}
        changed_any = False
        for day_index in sorted({s.day_index for s in stops}):
            day_stops = sorted(
                [s for s in stops if s.day_index == day_index],
                key=lambda s: (s.arrive_ts, s.seq),
            )
            day_date = day_stops[0].arrive_ts.date()
            day_struct = day_by_date.get(day_date)
            if day_struct is None:
                if any(s.place_id not in frozen for s in day_stops):
                    return None
                day_map[day_index] = day_stops
                continue
            points = [(request.base_lat, request.base_lon)] + [
                (places[s.place_id].lat, places[s.place_id].lon)
                for s in day_stops
                if s.place_id in places
            ]
            if len(points) != len(day_stops) + 1:
                if any(s.place_id not in frozen for s in day_stops):
                    return None
                day_map[day_index] = day_stops
                continue
            try:
                matrix = await self.routing.matrix(points, avoid)
            except NoSafeRouteError:
                matrix = None
            if matrix is None:
                if any(s.place_id not in frozen for s in day_stops):
                    return None
                day_map[day_index] = day_stops
                continue
            day_start, day_end = _day_bounds(request, day_date, time_rules)
            if self._existing_day_valid(
                day_stops,
                matrix,
                day_start,
                day_end,
                request,
                places,
                frozen,
                hazards,
                duration_map,
                time_rules,
            ):
                day_map[day_index] = day_stops
                continue
            original_by_id = {s.place_id: s for s in day_stops}
            slots = [i for i, s in enumerate(day_stops) if s.place_id not in frozen]
            movable = [s for s in day_stops if s.place_id not in frozen]
            if not movable:
                return None
            candidate_orders: list[tuple[int, ...]] = []
            if len(movable) <= 7:
                candidate_orders.extend(itertools.permutations(range(len(movable))))
            else:
                base = tuple(range(len(movable)))
                candidate_orders.append(base)
                candidate_orders.append(tuple(reversed(base)))
                for i in range(len(movable)):
                    for j in range(len(movable)):
                        if i == j:
                            continue
                        order = list(base)
                        item = order.pop(i)
                        order.insert(j, item)
                        candidate_orders.append(tuple(order))
                for i in range(len(movable) - 1):
                    order = list(base)
                    order[i], order[i + 1] = order[i + 1], order[i]
                    candidate_orders.append(tuple(order))
            seen_orders: set[tuple[int, ...]] = set()
            best: tuple[
                tuple[int, int, tuple[int, ...]],
                list[PlannedStop],
            ] | None = None
            for perm in candidate_orders:
                if perm in seen_orders:
                    continue
                seen_orders.add(perm)
                trial: list[PlannedStop | None] = [None] * len(day_stops)
                for position, stop in enumerate(day_stops):
                    if stop.place_id in frozen:
                        trial[position] = stop
                for slot, item_idx in zip(slots, perm, strict=True):
                    trial[slot] = movable[item_idx]
                evaluated = self._evaluate_resequence_order(
                    [s for s in trial if s is not None],
                    matrix,
                    day_struct,
                    day_start,
                    day_end,
                    request,
                    places,
                    frozen,
                    hazards,
                    duration_map,
                    time_rules,
                    original_by_id,
                )
                if evaluated is None:
                    continue
                scheduled, key = evaluated
                if best is None or key < best[0]:
                    best = (key, scheduled)
            if best is None:
                return None
            best_schedule = best[1]
            unchanged = [
                (s.place_id, s.arrive_ts, s.depart_ts) for s in day_stops
            ] == [
                (s.place_id, s.arrive_ts, s.depart_ts) for s in best_schedule
            ]
            if unchanged:
                day_map[day_index] = day_stops
                continue
            day_map[day_index] = best_schedule
            changed_any = True
        if not changed_any:
            return None
        new_stops: list[PlannedStop] = []
        for day_index in sorted(day_map):
            for stop in day_map[day_index]:
                if stop.place_id in frozen:
                    new_stops.append(original_lookup(stops, stop.place_id, stop))
                else:
                    new_stops.append(stop)
        return _ReplanOutcome(
            new_stops, [], "resequence", "resequenced remaining stops around risk windows"
        )

    async def _rung_resolve(
        self,
        session,
        request,
        stops,
        frozen,
        changed,
        places,
        hazards,
        rows,
    ) -> _ReplanOutcome | None:
        time_rules = load_time_rules()
        frozen_places = [s for s in stops if s.place_id in frozen]
        multipliers = {
            s.place_id: 1.2 for s in stops if s.place_id not in frozen
        }
        remaining_must = tuple(
            pid for pid in request.must_visit_ids if pid not in frozen
        )
        segments: list[PlanRequest] = []
        if frozen_places:
            last = max(frozen_places, key=lambda s: (s.depart_ts, s.seq))
            buffer_seconds = int(pace_settings(request.pace, time_rules)[1] * 60)
            place = places.get(last.place_id)
            same_day_start = last.depart_ts + timedelta(seconds=buffer_seconds)
            _, last_day_end = _day_bounds(
                request, last.arrive_ts.date(), time_rules
            )
            same_day_end = min(request.end_ts, last_day_end)
            if same_day_start < same_day_end:
                segments.append(
                    PlanRequest(
                        base_lat=place.lat if place is not None else request.base_lat,
                        base_lon=place.lon if place is not None else request.base_lon,
                        start_ts=same_day_start,
                        end_ts=same_day_end,
                        interests=request.interests,
                        pace=request.pace,
                        must_visit_ids=remaining_must,
                        max_daily_drive_seconds=request.max_daily_drive_seconds,
                        daily_start=request.daily_start,
                        daily_end=request.daily_end,
                        transport_mode=request.transport_mode,
                        diet=request.diet,
                    )
                )
            next_day = last.arrive_ts.date() + timedelta(days=1)
            if next_day <= request.end_ts.date():
                later_start = datetime.combine(next_day, datetime.min.time())
                later_start = max(request.start_ts, later_start)
                if later_start < request.end_ts:
                    segments.append(
                        PlanRequest(
                            base_lat=request.base_lat,
                            base_lon=request.base_lon,
                            start_ts=later_start,
                            end_ts=request.end_ts,
                            interests=request.interests,
                            pace=request.pace,
                            must_visit_ids=remaining_must,
                            max_daily_drive_seconds=request.max_daily_drive_seconds,
                            daily_start=request.daily_start,
                            daily_end=request.daily_end,
                            transport_mode=request.transport_mode,
                        )
                    )
        else:
            segments.append(request)

        outer_days = {
            day.day: day.index for day in _build_days(request, time_rules)
        }
        resolved_stops: list[PlannedStop] = []
        resolved_not_included: list[NotIncluded] = []
        selected_ids = set(frozen)
        any_resolved = False
        for segment in segments:
            pool = [
                place
                for place in places.values()
                if place.id not in frozen and place.id not in selected_ids
            ]
            segment_must = tuple(
                pid
                for pid in segment.must_visit_ids
                if pid not in frozen and pid not in selected_ids
            )
            segment = replace(segment, must_visit_ids=segment_must)
            try:
                bundle = await create_plan_bundle(
                    session,
                    segment,
                    self.routing,
                    hazards,
                    self.rules,
                    time_limit_seconds=self.solver_time_limit_seconds,
                    places=pool,
                    drop_multipliers=multipliers,
                )
            except (NoSafeRouteError, ValueError):
                continue
            if bundle.result.stops:
                any_resolved = True
            for stop in bundle.result.stops:
                mapped_day = outer_days.get(stop.arrive_ts.date())
                if mapped_day is None:
                    return None
                if stop.place_id in selected_ids:
                    continue
                selected_ids.add(stop.place_id)
                resolved_stops.append(
                    PlannedStop(
                        place_id=stop.place_id,
                        day_index=mapped_day,
                        seq=0,
                        arrive_ts=stop.arrive_ts,
                        depart_ts=stop.depart_ts,
                        status=stop.status,
                        reasons=stop.reasons,
                    )
                )
            resolved_not_included.extend(bundle.result.not_included)
        if not any_resolved:
            return None
        final_not_included: list[NotIncluded] = []
        seen_dropped: set[int | None] = set()
        for item in resolved_not_included:
            if item.place_id in selected_ids or item.place_id in seen_dropped:
                continue
            seen_dropped.add(item.place_id)
            final_not_included.append(item)
        # Do not allow the new solve to duplicate a frozen place.
        combined = list(frozen_places) + resolved_stops
        return _ReplanOutcome(
            combined,
            final_not_included,
            "resolve",
            "re-solved remaining trip after risk change",
        )

    def _rung_partial(
        self,
        request,
        stops,
        frozen,
        places,
        hazards,
        duration_map,
    ) -> _ReplanOutcome:
        time_rules = load_time_rules()
        kept: list[PlannedStop] = []
        dropped: list[NotIncluded] = []
        for stop in stops:
            place = places.get(stop.place_id)
            if place is None:
                continue
            if stop.place_id in frozen or stop_is_safe(
                place,
                stop.arrive_ts,
                duration_map.get(stop.place_id, 3600),
                hazards,
                self.rules,
                time_rules=time_rules,
                request=request,
            ):
                kept.append(stop)
            else:
                dropped.append(
                    NotIncluded(
                        stop.place_id,
                        place.name,
                        _not_included_reason(place, stop.arrive_ts, hazards, self.rules),
                    )
                )
        reason = "no safe plan: hold position or shelter until conditions improve"
        if dropped:
            detail = dropped[0].reason
            names = ", ".join(item.name for item in dropped[:3])
            reason = f"{reason}; removed {names}: {detail}"
        return _ReplanOutcome(
            kept,
            dropped,
            "no_safe_plan",
            reason,
        )

    async def replan_now(
        self,
        session: Session,
        itinerary_id: int,
        *,
        now: datetime | None = None,
        trigger: str = "replan",
    ) -> bool:
        """Force a re-plan for one itinerary, bypassing debounce and interval gates."""
        if session is None:
            raise ValueError("session is required")
        if session.get(Itinerary, itinerary_id) is None:
            return False
        reference = self._now() if now is None else now
        if reference.tzinfo is not None:
            reference = reference.replace(tzinfo=None)
        hazards = load_hazard_states(session)
        event = RiskChanged(place_ids=[], reasons={})
        async with self._lock(itinerary_id):
            changed = await self._replan(
                session,
                itinerary_id,
                event,
                hazards,
                reference,
                False,
                trigger=trigger,
            )
        state = self._state.setdefault(
            itinerary_id, {"last_event": None, "last_replan": None}
        )
        state["last_event"] = reference
        if changed:
            state["last_replan"] = reference
        return changed

    async def run_worker(self) -> None:
        if self.bus is None:
            from app.events import bus as default_bus

            self.bus = default_bus
        queue = self.bus.subscribe()
        self._queue = queue
        try:
            while True:
                event = await queue.get()
                try:
                    await self.handle_event(event)
                except Exception:
                    log.exception("Replanner failed to handle RiskChanged")
        finally:
            if self.bus is not None:
                self.bus.unsubscribe(queue)

    def start(self) -> asyncio.Task:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run_worker())
        return self._task

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None


_default_replanner: Replanner | None = None


def get_default_replanner() -> Replanner:
    global _default_replanner
    if _default_replanner is None:
        from app.config import get_settings
        from app.db import get_session_factory
        from app.providers.routing_estimated import build_routing_provider

        settings = get_settings()
        _default_replanner = Replanner(
            get_session_factory(),
            bus=None,
            hub=default_hub,
            routing=build_routing_provider(settings),
            debounce_seconds=settings.replan_debounce_seconds,
            min_interval_seconds=settings.replan_min_interval_seconds,
            freeze_minutes=settings.freeze_minutes,
            solver_time_limit_seconds=settings.solver_time_limit_seconds,
        )
    return _default_replanner


async def start_default_replanner() -> None:
    get_default_replanner().start()


async def stop_default_replanner() -> None:
    if _default_replanner is not None:
        await _default_replanner.stop()
