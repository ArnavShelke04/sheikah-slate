"""OR-Tools itinerary optimizer with greedy + 2-opt fallback (B3)."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from app.models import Place
from app.planner.candidates import Candidate
from app.planner.hours import load_time_rules, pace_settings, visit_start_windows
from app.risk.rules import RiskRules
from app.risk.scoring import (
    Hazard,
    _hazard_covers_place,
    _terrain_gate_ok,
    format_reason,
    risk_at,
)

log = logging.getLogger(__name__)

DROP_PENALTY_SCALE = 1000
MUST_VISIT_PENALTY = 10**9
INF_TRAVEL = 10**8


@dataclass(frozen=True)
class PlanRequest:
    base_lat: float
    base_lon: float
    start_ts: datetime
    end_ts: datetime
    interests: tuple[str, ...] = ()
    pace: str = "normal"
    must_visit_ids: tuple[int, ...] = ()
    max_daily_drive_seconds: int = 8 * 3600
    daily_start: str = "09:00"
    daily_end: str = "19:00"
    transport_mode: str = "car"


@dataclass(frozen=True)
class PlannedStop:
    place_id: int
    day_index: int
    seq: int
    arrive_ts: datetime
    depart_ts: datetime
    status: str
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class NotIncluded:
    place_id: int | None
    name: str
    reason: str


@dataclass(frozen=True)
class SolveResult:
    stops: tuple[PlannedStop, ...] = ()
    not_included: tuple[NotIncluded, ...] = ()
    solver: str = "ortools"
    notices: tuple[str, ...] = ()


@dataclass
class _Day:
    index: int
    day: date
    start: datetime
    end: datetime
    lunch_start: datetime | None
    lunch_end: datetime | None
    notice: str | None = None


DAY_SECONDS = 24 * 3600


def _clock_minutes(value: str) -> int:
    try:
        parsed = datetime.strptime(value.strip(), "%H:%M")
    except (AttributeError, ValueError) as exc:
        raise ValueError(f"invalid daily time: {value!r}") from exc
    return parsed.hour * 60 + parsed.minute


def _build_days(request: PlanRequest, time_rules: dict) -> list[_Day]:
    if request.end_ts <= request.start_ts:
        raise ValueError("end_ts must be after start_ts")
    start_minute = _clock_minutes(request.daily_start or time_rules["daily_window"]["start"])
    end_minute = _clock_minutes(request.daily_end or time_rules["daily_window"]["end"])
    if end_minute <= start_minute:
        raise ValueError("daily_end must be after daily_start")
    lunch_cfg = time_rules.get("lunch", {})
    lunch_enabled = bool(lunch_cfg.get("enabled", True))
    lunch_duration = timedelta(minutes=int(lunch_cfg.get("duration_minutes", 60)))
    lunch_earliest = int(lunch_cfg.get("earliest_start_minutes", 720))
    lunch_latest = int(lunch_cfg.get("latest_start_minutes", 840))

    days: list[_Day] = []
    current = request.start_ts.date()
    last = request.end_ts.date()
    day_number = 0
    while current <= last:
        midnight = datetime.combine(current, time.min)
        window_start = max(request.start_ts, midnight + timedelta(minutes=start_minute))
        window_end = min(request.end_ts, midnight + timedelta(minutes=end_minute))
        if window_end > window_start:
            lunch_start = None
            lunch_end = None
            notice = None
            earliest = midnight + timedelta(minutes=lunch_earliest)
            latest = midnight + timedelta(minutes=lunch_latest)
            lunch_relevant = (
                window_end > earliest and window_start < latest + lunch_duration
            )
            if lunch_enabled and lunch_relevant:
                candidate_start = max(window_start, earliest)
                if candidate_start <= latest and candidate_start + lunch_duration <= window_end:
                    lunch_start = candidate_start
                    lunch_end = candidate_start + lunch_duration
                else:
                    notice = (
                        f"Lunch break could not fit on day {day_number + 1}: "
                        "no free 60-minute window starting 12:00-14:00"
                    )
            days.append(
                _Day(
                    index=day_number,
                    day=current,
                    start=window_start,
                    end=window_end,
                    lunch_start=lunch_start,
                    lunch_end=lunch_end,
                    notice=notice,
                )
            )
            day_number += 1
        current = current + timedelta(days=1)
    return days


def _day_cost_factor(step: float, day_index: int) -> float:
    """Drive-cost multiplier for a day: 1 + step * day_index (negative steps ignored)."""
    return 1.0 + max(0.0, float(step)) * day_index


def _ceil_seconds(value: float) -> int:
    return int(math.ceil(value))


def _travel_seconds(matrix: list[list[float]], p: int, q: int) -> int:
    value = matrix[p][q]
    if not math.isfinite(value) or value >= INF_TRAVEL:
        return INF_TRAVEL
    return _ceil_seconds(max(0.0, value))


def _subtract_intervals(
    allowed: list[tuple[int, int]], forbidden: list[tuple[int, int]]
) -> list[tuple[int, int]]:
    """Subtract inclusive integer intervals."""
    result = list(allowed)
    for bad_start, bad_end in forbidden:
        if bad_end < bad_start:
            continue
        updated: list[tuple[int, int]] = []
        for start, end in result:
            if bad_end < start or bad_start > end:
                updated.append((start, end))
                continue
            if start < bad_start:
                updated.append((start, bad_start - 1))
            if bad_end < end:
                updated.append((bad_end + 1, end))
        result = updated
    return [(a, b) for a, b in result if a <= b]


def _hazard_blocks_place(place: Place, hazard: Hazard, rules: RiskRules) -> bool:
    if hazard.level < 2 or hazard.valid_to <= hazard.valid_from:
        return False
    if not _terrain_gate_ok(place, hazard, rules):
        return False
    return _hazard_covers_place(place, hazard)


def _day_start_windows(
    place: Place,
    day: _Day,
    request: PlanRequest,
    visit_seconds: int,
    hazards: list[Hazard],
    rules: RiskRules,
    time_rules: dict,
) -> list[tuple[int, int]]:
    """Allowed integer visit starts relative to request.start_ts for one day."""
    if day.end <= day.start:
        return []
    base_offset = 0
    windows: list[tuple[int, int]] = []
    for low_dt, high_dt in visit_start_windows(
        place,
        day.day,
        visit_seconds / 60.0,
        rules=time_rules,
    ):
        low = _ceil_seconds((low_dt - request.start_ts).total_seconds())
        high = math.floor((high_dt - request.start_ts).total_seconds())
        day_low = _ceil_seconds((day.start - request.start_ts).total_seconds())
        day_high = math.floor((day.end - request.start_ts).total_seconds()) - visit_seconds
        low = max(low, day_low, base_offset)
        high = min(high, day_high)
        if low <= high:
            windows.append((low, high))
    forbidden: list[tuple[int, int]] = []
    for hazard in hazards:
        if not _hazard_blocks_place(place, hazard, rules):
            continue
        h_start = _ceil_seconds((hazard.valid_from - request.start_ts).total_seconds())
        h_end = math.floor((hazard.valid_to - request.start_ts).total_seconds())
        # Start s overlaps [h_start, h_end) when s + visit > h_start and s < h_end.
        forbidden.append((h_start - visit_seconds + 1, h_end - 1))
    if day.lunch_start is not None and day.lunch_end is not None:
        l_start = _ceil_seconds((day.lunch_start - request.start_ts).total_seconds())
        l_end = math.floor((day.lunch_end - request.start_ts).total_seconds())
        forbidden.append((l_start - visit_seconds + 1, l_end - 1))
    return _subtract_intervals(windows, forbidden)


def _blocking_hazard_reasons(
    place: Place, hazards: list[Hazard], rules: RiskRules
) -> list[str]:
    reasons: list[str] = []
    for hazard in sorted(hazards, key=lambda h: (-h.level, h.hazard)):
        if _hazard_blocks_place(place, hazard, rules):
            text = format_reason(hazard)
            if text not in reasons:
                reasons.append(text)
    return reasons


def _place_start_windows(
    place: Place,
    days: list[_Day],
    request: PlanRequest,
    visit_seconds: int,
    hazards: list[Hazard],
    rules: RiskRules,
    time_rules: dict,
) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for day in days:
        merged.extend(
            _day_start_windows(
                place, day, request, visit_seconds, hazards, rules, time_rules
            )
        )
    merged.sort()
    return merged


def _drop_reason(
    place: Place,
    request: PlanRequest,
    days: list[_Day],
    visit_seconds: int,
    matrix: list[list[float]],
    place_pos: int,
    hazards: list[Hazard],
    rules: RiskRules,
    time_rules: dict,
    must_visit: bool,
) -> str:
    windows = _place_start_windows(
        place, days, request, visit_seconds, hazards, rules, time_rules
    )
    prefix = "must-visit not included: " if must_visit else ""
    if not windows:
        hazard_reasons = _blocking_hazard_reasons(place, hazards, rules)
        if hazard_reasons:
            return prefix + hazard_reasons[0]
        lowered = (place.name or "").lower()
        if "sunset" in lowered:
            return prefix + "no safe start window: sunset"
        if "sunrise" in lowered:
            return prefix + "no safe start window: sunrise"
        return prefix + "no visitable window (opening hours / sunset)"
    base_drive = _travel_seconds(matrix, 0, place_pos)
    if base_drive > request.max_daily_drive_seconds:
        return prefix + "drive time exceeds daily driving limit"
    return prefix + "not selected: trip time or daily driving limit"


def _fallback_order(candidates: list[Candidate], visit_seconds: dict[int, int]) -> list[int]:
    def key(position: int):
        cand = candidates[position]
        seconds = max(1, visit_seconds[cand.place.id])
        value_per_minute = cand.score / (seconds / 60.0)
        return (-cand.score, -value_per_minute, cand.place.id)

    return sorted(range(len(candidates)), key=key)


def _evaluate_day_order(
    order: list[int],
    day: _Day,
    request: PlanRequest,
    candidates: list[Candidate],
    places: dict[int, Place],
    windows_by_place: dict[int, list[tuple[int, int]]],
    matrix: list[list[float]],
    visit_seconds: dict[int, int],
    buffer_seconds: int,
) -> tuple[list[tuple[int, int, int]], int, int] | None:
    """Return [(candidate_position, arrive_offset, depart_offset)], drive, finish."""
    day_low = _ceil_seconds((day.start - request.start_ts).total_seconds())
    day_high = math.floor((day.end - request.start_ts).total_seconds())
    current_time = day_low
    current_loc = 0  # base in matrix
    drive_total = 0
    schedule: list[tuple[int, int, int]] = []

    for position in order:
        cand = candidates[position]
        place_id = cand.place.id
        travel = _travel_seconds(matrix, current_loc, position + 1)
        if travel >= INF_TRAVEL:
            return None
        drive_total += travel
        if drive_total > request.max_daily_drive_seconds:
            return None
        earliest = current_time + travel
        windows = windows_by_place[place_id]
        # Windows are absolute offsets from trip start; day clipping already done.
        start = None
        for low, high in windows:
            if high < day_low or low > day_high:
                continue
            if high < earliest:
                continue
            start = max(low, earliest)
            if start <= high:
                break
            start = None
        if start is None:
            return None
        visit = visit_seconds[place_id]
        depart = start + visit
        if depart > day_high:
            return None
        schedule.append((position, start, depart))
        current_time = depart + buffer_seconds
        current_loc = position + 1
    return_travel = _travel_seconds(matrix, current_loc, 0)
    if return_travel >= INF_TRAVEL:
        return None
    drive_total += return_travel
    if drive_total > request.max_daily_drive_seconds:
        return None
    finish = current_time + return_travel
    if finish > day_high:
        return None
    return schedule, drive_total, finish


def _greedy_fallback(
    request: PlanRequest,
    candidates: list[Candidate],
    days: list[_Day],
    matrix: list[list[float]],
    hazards: list[Hazard],
    rules: RiskRules,
    time_rules: dict,
    visit_seconds: dict[int, int],
    buffer_seconds: int,
    pre_dropped: dict[int, str],
) -> SolveResult:
    windows_by_place: dict[int, list[tuple[int, int]]] = {
        cand.place.id: _place_start_windows(
            cand.place, days, request, visit_seconds[cand.place.id], hazards, rules, time_rules
        )
        for cand in candidates
        if cand.place.id not in pre_dropped
    }
    must = set(request.must_visit_ids)
    ordered_positions = _fallback_order(candidates, visit_seconds)
    ordered_positions.sort(key=lambda pos: 0 if candidates[pos].place.id in must else 1)
    day_orders: list[list[int]] = [[] for _ in days]
    selected: set[int] = set()
    for position in ordered_positions:
        cand = candidates[position]
        if cand.place.id in pre_dropped:
            continue
        best: tuple[float, int, int, list[int], int] | None = None
        for d_idx, day in enumerate(days):
            base_order = day_orders[d_idx]
            for insert_at in range(len(base_order) + 1):
                trial = base_order[:insert_at] + [position] + base_order[insert_at:]
                result = _evaluate_day_order(
                    trial,
                    day,
                    request,
                    candidates,
                    {},
                    windows_by_place,
                    matrix,
                    visit_seconds,
                    buffer_seconds,
                )
                if result is None:
                    continue
                _, drive, finish = result
                cost = (finish - day_low_seconds(day, request), drive, d_idx, insert_at)
                if best is None or cost < best[0]:
                    best = (cost, d_idx, insert_at, trial, drive)
        if best is not None:
            _, d_idx, _, trial, _ = best
            day_orders[d_idx] = trial
            selected.add(position)

    # Deterministic 2-opt per day: reverse segments when total drive/time improves.
    for d_idx, day in enumerate(days):
        improved = True
        while improved:
            improved = False
            order = day_orders[d_idx]
            current = _evaluate_day_order(
                order, day, request, candidates, {}, windows_by_place, matrix,
                visit_seconds, buffer_seconds,
            )
            if current is None or len(order) < 2:
                continue
            current_cost = current[2]
            for i in range(len(order) - 1):
                for j in range(i + 1, len(order)):
                    trial = order[:i] + list(reversed(order[i : j + 1])) + order[j + 1 :]
                    result = _evaluate_day_order(
                        trial, day, request, candidates, {}, windows_by_place, matrix,
                        visit_seconds, buffer_seconds,
                    )
                    if result is not None and result[2] < current_cost:
                        day_orders[d_idx] = trial
                        improved = True
                        break
                if improved:
                    break

    all_dropped: list[NotIncluded] = []
    stops: list[PlannedStop] = []
    seq = 0
    for d_idx, day in enumerate(days):
        evaluated = _evaluate_day_order(
            day_orders[d_idx], day, request, candidates, {}, windows_by_place, matrix,
            visit_seconds, buffer_seconds,
        )
        if evaluated is None:
            continue
        schedule, _, _ = evaluated
        for position, arrive_off, depart_off in schedule:
            place = candidates[position].place
            arrive = request.start_ts + timedelta(seconds=arrive_off)
            depart = request.start_ts + timedelta(seconds=depart_off)
            result = risk_at(place, arrive, hazards, rules)
            stops.append(
                PlannedStop(
                    place_id=place.id,
                    day_index=day.index,
                    seq=seq,
                    arrive_ts=arrive,
                    depart_ts=depart,
                    status=result.status,
                    reasons=tuple(result.reasons),
                )
            )
            seq += 1
    selected_ids = {stops_item.place_id for stops_item in stops}
    for position, cand in enumerate(candidates):
        if cand.place.id in selected_ids:
            continue
        if cand.place.id in pre_dropped:
            reason = pre_dropped[cand.place.id]
        else:
            reason = _drop_reason(
                cand.place, request, days, visit_seconds[cand.place.id], matrix,
                position + 1, hazards, rules, time_rules, cand.place.id in must,
            )
        all_dropped.append(NotIncluded(cand.place.id, cand.place.name, reason))
    notices = tuple(day.notice for day in days if day.notice)
    return SolveResult(
        stops=tuple(stops), not_included=tuple(all_dropped),
        solver="greedy+2opt", notices=notices,
    )


def day_low_seconds(day: _Day, request: PlanRequest) -> int:
    return _ceil_seconds((day.start - request.start_ts).total_seconds())


def validate_plan_safety(
    result: SolveResult,
    request: PlanRequest,
    hazards: list[Hazard],
    rules: RiskRules,
    *,
    places: dict[int, Place] | None = None,
    time_rules: dict | None = None,
    matrix: list[list[float]] | None = None,
    matrix_index: dict[int, int] | None = None,
) -> bool:
    """Check every stop fits its day, openings, hazards and route budget."""
    if result is None or request is None or hazards is None or rules is None:
        raise ValueError("result, request, hazards and rules are required")
    if matrix is not None and matrix_index is None:
        raise ValueError("matrix_index is required when matrix is supplied")
    time_rules = time_rules or load_time_rules()
    days = _build_days(request, time_rules)
    day_by_index = {day.index: day for day in days}
    by_day: dict[int, list[PlannedStop]] = {}
    for stop in result.stops:
        if stop.depart_ts <= stop.arrive_ts:
            return False
        day = day_by_index.get(stop.day_index)
        if day is None:
            return False
        if stop.arrive_ts.date() != day.day:
            return False
        if stop.arrive_ts < day.start or stop.depart_ts > day.end:
            return False
        if stop.arrive_ts < request.start_ts or stop.depart_ts > request.end_ts:
            return False
        if (
            day.lunch_start is not None
            and day.lunch_end is not None
            and stop.arrive_ts < day.lunch_end
            and stop.depart_ts > day.lunch_start
        ):
            return False
        place = places.get(stop.place_id) if places is not None else None
        if place is not None:
            visit_minutes = (stop.depart_ts - stop.arrive_ts).total_seconds() / 60.0
            windows = visit_start_windows(
                place, day.day, visit_minutes, rules=time_rules
            )
            if not any(low <= stop.arrive_ts <= high for low, high in windows):
                return False
            if risk_at(place, stop.arrive_ts, hazards, rules).level >= 2:
                return False
            for hazard in hazards:
                if not _hazard_blocks_place(place, hazard, rules):
                    continue
                if hazard.valid_from < stop.depart_ts and hazard.valid_to > stop.arrive_ts:
                    return False
        by_day.setdefault(stop.day_index, []).append(stop)
    buffer_seconds = int(pace_settings(request.pace, time_rules)[1] * 60)
    for day_index, day_stops in by_day.items():
        ordered = sorted(day_stops, key=lambda item: (item.arrive_ts, item.place_id))
        for previous, following in zip(ordered, ordered[1:], strict=False):
            if previous.depart_ts > following.arrive_ts:
                return False
        if matrix is None:
            continue
        day = day_by_index[day_index]
        current_index = 0
        current_time = day.start
        total_drive = 0
        for stop in ordered:
            stop_index = matrix_index.get(stop.place_id)
            if stop_index is None:
                return False
            travel = _matrix_seconds(matrix, current_index, stop_index)
            if travel is None:
                return False
            total_drive += travel
            if total_drive > request.max_daily_drive_seconds:
                return False
            if stop.arrive_ts < current_time + timedelta(seconds=travel):
                return False
            current_index = stop_index
            current_time = stop.depart_ts + timedelta(seconds=buffer_seconds)
        return_travel = _matrix_seconds(matrix, current_index, 0)
        if return_travel is None:
            return False
        total_drive += return_travel
        if total_drive > request.max_daily_drive_seconds:
            return False
        if current_time + timedelta(seconds=return_travel) > day.end:
            return False
    return True


def _matrix_seconds(matrix: list[list[float]], source: int, target: int) -> int | None:
    try:
        value = matrix[source][target]
    except (IndexError, TypeError):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0 or value >= INF_TRAVEL:
        return None
    return _ceil_seconds(float(value))


def _validate_request(request: PlanRequest) -> None:
    if request is None:
        raise ValueError("request is required")
    if not isinstance(request.start_ts, datetime) or not isinstance(request.end_ts, datetime):
        raise ValueError("start_ts and end_ts must be datetimes")
    if request.start_ts.tzinfo is not None or request.end_ts.tzinfo is not None:
        raise ValueError("timestamps must be naive local times")
    if not (-90.0 <= float(request.base_lat) <= 90.0):
        raise ValueError("base_lat out of range")
    if not (-180.0 <= float(request.base_lon) <= 180.0):
        raise ValueError("base_lon out of range")
    if request.end_ts <= request.start_ts:
        raise ValueError("end_ts must be after start_ts")
    if request.max_daily_drive_seconds is None or request.max_daily_drive_seconds <= 0:
        raise ValueError("max_daily_drive_seconds must be positive")


def solve_optimizer(
    request: PlanRequest,
    candidates: list[Candidate],
    matrix: list[list[float]],
    hazards: list[Hazard],
    rules: RiskRules,
    *,
    time_rules: dict | None = None,
    time_limit_seconds: float = 5.0,
    force_fallback: bool = False,
    drop_multipliers: dict[int, float] | None = None,
) -> SolveResult:
    """Solve one itinerary. Raises ValueError on malformed request."""
    if candidates is None or matrix is None or hazards is None or rules is None:
        raise ValueError("candidates, matrix, hazards and rules are required")
    _validate_request(request)
    time_rules = time_rules or load_time_rules()
    days = _build_days(request, time_rules)
    must = set(request.must_visit_ids)
    if not days:
        notices = ("daily window does not intersect the trip",)
        dropped = tuple(
            NotIncluded(
                candidate.place.id,
                candidate.place.name,
                ("must-visit not included: " if candidate.place.id in must else "")
                + "no visitable window: outside daily window",
            )
            for candidate in candidates
        )
        return SolveResult(not_included=dropped, notices=notices, solver="ortools")
    pace_factor, pace_buffer = pace_settings(request.pace, time_rules)
    try:
        buffer_seconds = int(pace_buffer * 60)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid pace buffer") from exc
    visit_seconds: dict[int, int] = {}
    for cand in candidates:
        visit_seconds[cand.place.id] = _ceil_seconds(
            max(0.0, cand.place.visit_minutes * 60.0 * pace_factor)
        )
    if len(matrix) != len(candidates) + 1 or any(
        len(row) != len(candidates) + 1 for row in matrix
    ):
        raise ValueError("matrix dimensions must match candidates plus base")
    pre_dropped: dict[int, str] = {}
    for pos, cand in enumerate(candidates):
        windows = _place_start_windows(
            cand.place, days, request, visit_seconds[cand.place.id], hazards, rules, time_rules
        )
        if not windows:
            pre_dropped[cand.place.id] = _drop_reason(
                cand.place, request, days, visit_seconds[cand.place.id], matrix,
                pos + 1, hazards, rules, time_rules, cand.place.id in must,
            )
    if force_fallback:
        return _greedy_fallback(
            request, candidates, days, matrix, hazards, rules, time_rules,
            visit_seconds, buffer_seconds, pre_dropped,
        )

    active_positions = [
        pos for pos, cand in enumerate(candidates) if cand.place.id not in pre_dropped
    ]
    if not active_positions:
        dropped = [
            NotIncluded(c.place.id, c.place.name, pre_dropped[c.place.id])
            for c in candidates
        ]
        notices = tuple(day.notice for day in days if day.notice)
        return SolveResult(not_included=tuple(dropped), notices=notices, solver="ortools")

    day_count = len(days)
    place_count = len(active_positions)
    start_nodes = list(range(day_count))
    end_nodes = list(range(day_count, 2 * day_count))
    place_nodes = list(range(2 * day_count, 2 * day_count + place_count))
    node_count = 2 * day_count + place_count
    node_to_position = {node: active_positions[i] for i, node in enumerate(place_nodes)}
    origin = request.start_ts
    day_offsets: list[tuple[int, int]] = [
        (
            _ceil_seconds((d.start - origin).total_seconds()),
            math.floor((d.end - origin).total_seconds()),
        )
        for d in days
    ]
    max_offset = max(end for _, end in day_offsets)

    def travel_nodes(i: int, j: int) -> int:
        if i < day_count:  # start depot
            src = 0
        elif i < 2 * day_count:  # end depot
            return 0 if j == i else 0
        else:
            src = active_positions[i - 2 * day_count] + 1
        if j < day_count:
            dst = 0
        elif j < 2 * day_count:
            dst = 0
        else:
            dst = active_positions[j - 2 * day_count] + 1
        if src == 0 and dst == 0:
            return 0
        return _travel_seconds(matrix, src, dst)

    def service_node(node: int) -> int:
        if node >= 2 * day_count:
            pos = node - 2 * day_count
            place_id = candidates[active_positions[pos]].place.id
            return visit_seconds[place_id] + buffer_seconds
        return 0

    if not force_fallback:
        result = _solve_with_ortools(
            request=request,
            candidates=candidates,
            active_positions=active_positions,
            days=days,
            day_count=day_count,
            start_nodes=start_nodes,
            end_nodes=end_nodes,
            place_nodes=place_nodes,
            node_count=node_count,
            node_to_position=node_to_position,
            day_offsets=day_offsets,
            max_offset=max_offset,
            travel_nodes=travel_nodes,
            service_node=service_node,
            visit_seconds=visit_seconds,
            buffer_seconds=buffer_seconds,
            hazards=hazards,
            rules=rules,
            time_rules=time_rules,
            pre_dropped=pre_dropped,
            matrix=matrix,
            time_limit_seconds=time_limit_seconds,
            drop_multipliers=drop_multipliers or {},
        )
        if result is not None:
            places_by_id = {cand.place.id: cand.place for cand in candidates}
            if validate_plan_safety(
                result,
                request,
                hazards,
                rules,
                places=places_by_id,
                time_rules=time_rules,
                matrix=matrix,
                matrix_index={
                    cand.place.id: pos + 1 for pos, cand in enumerate(candidates)
                },
            ):
                return result
            log.warning("OR-Tools solution failed safety validation; using greedy fallback")
        log.warning("OR-Tools returned no solution; using greedy fallback")
    return _greedy_fallback(
        request, candidates, days, matrix, hazards, rules, time_rules,
        visit_seconds, buffer_seconds, pre_dropped,
    )


def _solve_with_ortools(
    *,
    request: PlanRequest,
    candidates: list[Candidate],
    active_positions: list[int],
    days: list[_Day],
    day_count: int,
    start_nodes: list[int],
    end_nodes: list[int],
    place_nodes: list[int],
    node_count: int,
    node_to_position: dict[int, int],
    day_offsets: list[tuple[int, int]],
    max_offset: int,
    travel_nodes,
    service_node,
    visit_seconds: dict[int, int],
    buffer_seconds: int,
    hazards: list[Hazard],
    rules: RiskRules,
    time_rules: dict,
    pre_dropped: dict[int, str],
    matrix: list[list[float]],
    time_limit_seconds: float,
    drop_multipliers: dict[int, float],
) -> SolveResult | None:
    manager = pywrapcp.RoutingIndexManager(node_count, day_count, start_nodes, end_nodes)
    routing = pywrapcp.RoutingModel(manager)

    def time_callback(from_index: int, to_index: int) -> int:
        from_node = manager.IndexToNode(from_index)
        to_node = manager.IndexToNode(to_index)
        return service_node(from_node) + travel_nodes(from_node, to_node)

    time_cb = routing.RegisterTransitCallback(time_callback)
    routing.AddDimension(time_cb, max_offset, max_offset, False, "time")
    time_dim = routing.GetDimensionOrDie("time")

    def drive_callback(from_index: int, to_index: int) -> int:
        from_node = manager.IndexToNode(from_index)
        to_node = manager.IndexToNode(to_index)
        return travel_nodes(from_node, to_node)

    drive_cb = routing.RegisterTransitCallback(drive_callback)
    routing.AddDimensionWithVehicleCapacity(
        drive_cb, 0, [int(request.max_daily_drive_seconds)] * day_count, True, "drive"
    )

    # Front-load: driving on later days costs slightly more, so equal-value plans
    # fill earlier days first (forecasts are also more reliable for earlier days).
    # The step lives in data/time_rules.yaml under planning.day_cost_step.
    day_cost_step = float(
        (time_rules.get("planning") or {}).get("day_cost_step", 0.0)
    )
    for d in range(day_count):
        factor = _day_cost_factor(day_cost_step, d)

        def day_cost_callback(
            from_index: int, to_index: int, _factor: float = factor
        ) -> int:
            return int(round(drive_callback(from_index, to_index) * _factor))

        routing.SetArcCostEvaluatorOfVehicle(
            routing.RegisterTransitCallback(day_cost_callback), d
        )

    # Lunch is a real break in the time dimension: the slot reserved by _build_days
    # cannot be spanned by a drive, so a post-solve lunch check always has room.
    solver = routing.solver()
    node_visit_transits = [
        service_node(manager.IndexToNode(i)) for i in range(routing.Size())
    ]
    for d, day in enumerate(days):
        if day.lunch_start is None or day.lunch_end is None:
            continue
        lunch_low = _ceil_seconds((day.lunch_start - request.start_ts).total_seconds())
        lunch_len = int((day.lunch_end - day.lunch_start).total_seconds())
        lunch_break = solver.FixedDurationIntervalVar(
            lunch_low, lunch_low, lunch_len, False, f"lunch_day_{d}"
        )
        time_dim.SetBreakIntervalsOfVehicle([lunch_break], d, node_visit_transits)

    drive_dim = routing.GetDimensionOrDie("drive")
    for d in range(day_count):
        start_index = routing.Start(d)
        end_index = routing.End(d)
        day_start, day_end = day_offsets[d]
        time_dim.CumulVar(start_index).SetRange(day_start, day_start)
        time_dim.CumulVar(end_index).SetRange(day_start, day_end)
        drive_dim.CumulVar(start_index).SetRange(0, 0)
        drive_dim.CumulVar(end_index).SetRange(0, int(request.max_daily_drive_seconds))
        routing.AddVariableMinimizedByFinalizer(time_dim.CumulVar(end_index))

    must = set(request.must_visit_ids)
    for pos, node in enumerate(place_nodes):
        cand = candidates[active_positions[pos]]
        place_id = cand.place.id
        visit = visit_seconds[place_id]
        allowed: list[tuple[int, int]] = []
        for day in days:
            day_allowed = _day_start_windows(
                cand.place, day, request, visit, hazards, rules, time_rules
            )
            allowed.extend(day_allowed)
        allowed.sort()
        merged: list[tuple[int, int]] = []
        for low, high in allowed:
            if merged and low <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], high))
            else:
                merged.append((low, high))
        if not merged:
            return None
        index = manager.NodeToIndex(node)
        cumul = time_dim.CumulVar(index)
        cumul.SetRange(int(merged[0][0]), int(merged[-1][1]))
        for previous, following in zip(merged, merged[1:], strict=False):
            if following[0] > previous[1] + 1:
                cumul.RemoveInterval(int(previous[1] + 1), int(following[0] - 1))
        penalty = MUST_VISIT_PENALTY if place_id in must else int(cand.score * DROP_PENALTY_SCALE)
        multiplier = drop_multipliers.get(place_id, 1.0)
        penalty = int(penalty * multiplier)
        routing.AddDisjunction([index], max(0, penalty))

    parameters = pywrapcp.DefaultRoutingSearchParameters()
    parameters.first_solution_strategy = (
        routing_enums_pb2.FirstSolutionStrategy.PARALLEL_CHEAPEST_INSERTION
    )
    parameters.local_search_metaheuristic = (
        routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    )
    seconds = max(0.05, float(time_limit_seconds))
    parameters.time_limit.seconds = int(seconds)
    parameters.time_limit.nanos = int((seconds - int(seconds)) * 1_000_000_000)
    try:
        solution = routing.SolveWithParameters(parameters)
    except Exception as exc:  # pragma: no cover - defensive OR-Tools guard
        log.warning("OR-Tools solve failed: %s", exc)
        return None
    if solution is None:
        return None

    stops: list[PlannedStop] = []
    seq = 0
    selected_ids: set[int] = set()
    for d in range(day_count):
        index = routing.Start(d)
        guard = 0
        while not routing.IsEnd(index) and guard <= node_count:
            guard += 1
            node = manager.IndexToNode(index)
            if node in node_to_position:
                pos = node_to_position[node]
                cand = candidates[pos]
                place = cand.place
                offset = solution.Value(time_dim.CumulVar(index))
                arrive = request.start_ts + timedelta(seconds=int(offset))
                depart = arrive + timedelta(seconds=int(visit_seconds[place.id]))
                risk_result = risk_at(place, arrive, hazards, rules)
                if risk_result.status == "blocked" or risk_result.level >= 2:
                    return None
                stops.append(
                    PlannedStop(
                        place_id=place.id,
                        day_index=days[d].index,
                        seq=seq,
                        arrive_ts=arrive,
                        depart_ts=depart,
                        status=risk_result.status,
                        reasons=tuple(risk_result.reasons),
                    )
                )
                selected_ids.add(place.id)
                seq += 1
            index = solution.Value(routing.NextVar(index))

    not_included: list[NotIncluded] = []
    for pos, cand in enumerate(candidates):
        place_id = cand.place.id
        if place_id in selected_ids:
            continue
        if place_id in pre_dropped:
            reason = pre_dropped[place_id]
        else:
            reason = _drop_reason(
                cand.place, request, days, visit_seconds[place_id], matrix,
                pos + 1, hazards, rules, time_rules, place_id in must,
            )
        not_included.append(NotIncluded(place_id, cand.place.name, reason))
    notices = tuple(day.notice for day in days if day.notice)
    return SolveResult(
        stops=tuple(stops),
        not_included=tuple(not_included),
        solver="ortools",
        notices=notices,
    )
