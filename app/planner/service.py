"""Itinerary planning service composing candidates, matrix, optimizer and legs."""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from shapely.geometry import LineString, shape
from sqlalchemy.orm import Session

from app.models import Itinerary, ItineraryEvent, ItineraryMeal, ItineraryStop, Place
from app.planner.candidates import select_candidates
from app.planner.hours import (
    load_time_rules,
    pace_settings,
    visit_start_windows,
)
from app.planner.meals import load_meal_rules
from app.planner.optimizer import (
    NotIncluded,
    PlanRequest,
    SolveResult,
    _build_days,
    _validate_request,
    solve_optimizer,
)
from app.providers.base import RoutingProvider
from app.risk.rules import RiskRules, load_rules
from app.risk.scoring import Hazard, format_reason, risk_at
from app.risk.store import load_hazard_states
from app.timeutil import utcnow

log = logging.getLogger(__name__)


@dataclass
class PlanBundle:
    request: PlanRequest
    result: SolveResult
    legs: list[dict]
    estimated: bool
    provider: str


def load_places(session: Session, bbox=None) -> list[Place]:
    """Read places through A's helper when present, otherwise the model directly."""
    try:
        from app.api import places as places_api  # type: ignore

        helper = getattr(places_api, "get_places", None)
        if helper is not None:
            return list(helper(session, bbox))
    except Exception:  # pragma: no cover - A's module may not exist yet
        pass
    query = session.query(Place).order_by(Place.id)
    if bbox is not None:
        south, west, north, east = bbox
        query = query.filter(
            Place.lat >= south, Place.lat <= north, Place.lon >= west, Place.lon <= east
        )
    return query.all()


def _district_geometries(session: Session, index_cache={}) -> dict[str, str]:  # noqa: B006
    from app.models import District

    rows = session.query(District).all()
    result = {row.lgd_code: row.geometry for row in rows}
    if result:
        return result
    try:
        from app.risk.districts import load_districts

        index = load_districts()
        return {d.lgd_code: json.dumps(d.geometry) for d in index.districts}
    except Exception:  # pragma: no cover
        return {}


def avoid_polygons_for(hazards: list[Hazard], session: Session, min_level: int = 3) -> list[str]:
    """GeoJSON polygons to avoid: level >= min_level, district or polygon hazards."""
    district_geoms = _district_geometries(session)
    polygons: list[str] = []
    for hazard in hazards:
        if hazard.level < min_level:
            continue
        if hazard.polygon:
            polygons.append(hazard.polygon)
        elif hazard.district_code and hazard.district_code in district_geoms:
            polygons.append(district_geoms[hazard.district_code])
    return list(dict.fromkeys(polygons))


def _evaluation_times(
    request: PlanRequest,
    place: Place,
    days,
    time_rules: dict,
    hazards: list[Hazard] | None = None,
) -> list[datetime]:
    """Sample visitable starts for one place across the trip's daily windows."""
    factor, _ = pace_settings(request.pace, time_rules)
    visit = timedelta(minutes=max(1.0, float(place.visit_minutes or 0) * factor))
    samples: set[datetime] = set()
    for day in days:
        for low, high in visit_start_windows(
            place, day.day, visit.total_seconds() / 60.0, rules=time_rules
        ):
            low = max(low, day.start)
            high = min(high, day.end - visit)
            if low > high:
                continue
            samples.add(low)
            samples.add(high)
            step = timedelta(minutes=30)
            current = low
            while current <= high:
                samples.add(current)
                current += step
            for hazard in hazards or ():
                if hazard.valid_to <= hazard.valid_from:
                    continue
                boundary = max(low, hazard.valid_from)
                if boundary <= high:
                    samples.add(boundary)
    return sorted(samples)


def _hazard_polygon_text(hazard: Hazard, session: Session) -> str | None:
    if hazard.polygon:
        return hazard.polygon
    if hazard.district_code:
        return _district_geometries(session).get(hazard.district_code)
    return None


def _candidate_exclusion_reason(
    place: Place,
    request: PlanRequest,
    times: list[datetime],
    drive: float | None,
    hazards: list[Hazard],
    rules: RiskRules,
    *,
    is_must_visit: bool,
    time_rules: dict,
) -> str:
    prefix = "must-visit not included: " if is_must_visit else ""
    if not times:
        has_openings = False
        current_day = request.start_ts.date()
        last_day = request.end_ts.date()
        while current_day <= last_day:
            if visit_start_windows(
                place,
                current_day,
                float(place.visit_minutes or 0),
                rules=time_rules,
            ):
                has_openings = True
                break
            current_day += timedelta(days=1)
        if has_openings:
            return prefix + "no visitable window: outside daily window"
        return prefix + "no visitable window (opening hours / sunset)"
    if (
        drive is None
        or isinstance(drive, bool)
        or not isinstance(drive, (int, float))
        or not math.isfinite(drive)
    ):
        return prefix + "drive time unavailable"
    if drive < 0:
        return prefix + "drive time unavailable"
    if drive > request.max_daily_drive_seconds:
        return prefix + "drive time exceeds daily driving limit"
    for at in times:
        result = risk_at(place, at, hazards, rules)
        if result.status == "blocked":
            return prefix + (
                result.reasons[0] if result.reasons else "blocked at planned time"
            )
    return prefix + "not selected: outside candidate limit"


async def _matrix(provider: RoutingProvider, points, avoid, mode):
    try:
        return await provider.matrix(points, avoid, mode=mode)
    except TypeError:
        return await provider.matrix(points, avoid)


async def _route(provider: RoutingProvider, points, avoid, mode):
    try:
        return await provider.route(points, avoid, mode=mode)
    except TypeError:
        return await provider.route(points, avoid)


async def create_plan_bundle(
    session: Session,
    request: PlanRequest,
    routing_provider: RoutingProvider,
    hazards: list[Hazard] | None = None,
    rules: RiskRules | None = None,
    *,
    time_limit_seconds: float = 5.0,
    force_fallback: bool = False,
    places: list[Place] | None = None,
    drop_multipliers: dict[int, float] | None = None,
) -> PlanBundle:
    if session is None or routing_provider is None:
        raise ValueError("session and routing_provider are required")
    _validate_request(request)
    rules = rules or load_rules()
    hazards = list(hazards if hazards is not None else load_hazard_states(session))
    time_rules = load_time_rules()
    pace_settings(request.pace, time_rules)  # validates pace early
    days = _build_days(request, time_rules)
    places = list(places) if places is not None else load_places(session)
    from app.api.user_lists import apply_user_list_scores

    places = apply_user_list_scores(session, places)
    avoid = avoid_polygons_for(hazards, session, min_level=3)

    eval_times = {
        place.id: _evaluation_times(request, place, days, time_rules, hazards)
        for place in places
    }
    base_point = (request.base_lat, request.base_lon)
    points = [base_point] + [(p.lat, p.lon) for p in places]
    base_matrix = (
        await _matrix(routing_provider, points, avoid, request.transport_mode)
        if places
        else [[0.0]]
    )
    drive_seconds = {
        place.id: base_matrix[0][idx + 1]
        if idx + 1 < len(base_matrix) and len(base_matrix[0]) > idx + 1
        else None
        for idx, place in enumerate(places)
    }
    candidates = select_candidates(
        places,
        drive_seconds=drive_seconds,
        max_drive_seconds=request.max_daily_drive_seconds,
        eval_times=eval_times,
        hazards=hazards,
        rules=rules,
        interests=request.interests,
        limit=50,
    )
    candidate_points = [base_point] + [(c.place.lat, c.place.lon) for c in candidates]
    matrix = (
        await _matrix(routing_provider, candidate_points, avoid, request.transport_mode)
        if candidates
        else [[0.0]]
    )
    matrix = [list(row) for row in matrix]
    # Level-2 hazard polygons inflate a leg's travel time by 1.5 (build plan).
    level2_polys = [
        shape(json.loads(p))
        for p in avoid_polygons_for(hazards, session, min_level=2)
        if p not in avoid
    ]
    if level2_polys and candidates:
        for i in range(len(candidate_points)):
            for j in range(len(candidate_points)):
                if i == j or i >= len(matrix) or j >= len(matrix[i]):
                    continue
                if not (matrix[i][j] < 1e8):
                    continue
                line = LineString(
                    [
                        (candidate_points[i][1], candidate_points[i][0]),
                        (candidate_points[j][1], candidate_points[j][0]),
                    ]
                )
                if any(line.intersects(poly) for poly in level2_polys):
                    matrix[i][j] = matrix[i][j] * 1.5
    result = solve_optimizer(
        request,
        candidates,
        matrix,
        hazards,
        rules,
        time_rules=time_rules,
        time_limit_seconds=time_limit_seconds,
        force_fallback=force_fallback,
        drop_multipliers=drop_multipliers,
    )
    selected_ids = {candidate.place.id for candidate in candidates}
    must = set(request.must_visit_ids)
    extra_not_included = [
        NotIncluded(
            place.id,
            place.name,
            _candidate_exclusion_reason(
                place,
                request,
                eval_times.get(place.id) or [],
                drive_seconds.get(place.id),
                hazards,
                rules,
                is_must_visit=place.id in must,
                time_rules=time_rules,
            ),
        )
        for place in places
        if place.id not in selected_ids
    ]
    existing_ids = {item.place_id for item in result.not_included}
    merged = list(result.not_included) + [
        item for item in extra_not_included if item.place_id not in existing_ids
    ]
    if merged:
        result = replace(result, not_included=tuple(merged))
    legs = await _build_route_legs(
        request,
        result,
        candidates,
        routing_provider,
        avoid,
        hazards=hazards,
        session=session,
    )
    estimated = bool(getattr(routing_provider, "estimated", False))
    provider = provider_name(routing_provider)
    return PlanBundle(
        request=request,
        result=result,
        legs=legs,
        estimated=estimated,
        provider=provider,
    )


def provider_name(provider: RoutingProvider) -> str:
    if getattr(provider, "estimated", False):
        return "estimated"
    return provider.__class__.__name__.replace("RoutingProvider", "").lower() or "valhalla"


async def _build_route_legs(
    request: PlanRequest,
    result: SolveResult,
    candidates: list,
    routing_provider: RoutingProvider,
    avoid: list[str],
    *,
    hazards: list[Hazard] | None = None,
    session: Session | None = None,
) -> list[dict]:
    candidate_map = {cand.place.id: cand.place for cand in candidates}
    if not result.stops:
        return []
    level2: list[tuple[object, Hazard]] = []
    if hazards and session is not None:
        for hazard in hazards:
            if hazard.level < 2:
                continue
            polygon_text = _hazard_polygon_text(hazard, session)
            if not polygon_text:
                continue
            try:
                level2.append((shape(json.loads(polygon_text)), hazard))
            except Exception:
                continue
    legs: list[dict] = []
    by_day: dict[int, list] = {}
    for stop in sorted(result.stops, key=lambda s: (s.day_index, s.seq)):
        by_day.setdefault(stop.day_index, []).append(stop)
    for day_idx, day_stops in sorted(by_day.items()):
        points = (
            [(request.base_lat, request.base_lon)]
            + [
                (candidate_map[s.place_id].lat, candidate_map[s.place_id].lon)
                for s in day_stops
            ]
            + [(request.base_lat, request.base_lon)]
        )
        route_legs = await _route(routing_provider, points, avoid, request.transport_mode)
        for i, leg in enumerate(route_legs):
            from_id = None if i == 0 else day_stops[i - 1].place_id
            to_id = None if i == len(day_stops) else day_stops[i].place_id
            geometry = json.loads(leg.geometry) if leg.geometry else None
            line = None
            if geometry is not None:
                try:
                    line = shape(geometry)
                except Exception:
                    line = None
            if line is None and i + 1 < len(points):
                first, second = points[i], points[i + 1]
                line = LineString([(first[1], first[0]), (second[1], second[0])])
            reasons: list[str] = []
            seconds = float(leg.seconds)
            if line is not None and level2:
                for polygon, hazard in level2:
                    if polygon.intersects(line):
                        detail = format_reason(hazard)
                        if detail not in reasons:
                            reasons.append(detail)
                if reasons:
                    seconds *= 1.5
            legs.append(
                {
                    "day_index": day_idx,
                    "from_place_id": from_id,
                    "to_place_id": to_id,
                    "seconds": seconds,
                    "meters": float(leg.meters),
                    "geometry": geometry,
                    "estimated": bool(leg.estimated),
                    "reasons": reasons,
                }
            )
    return legs


def _not_included_json(result: SolveResult) -> str:
    items = [
        {"place_id": item.place_id, "name": item.name, "reason": item.reason}
        for item in result.not_included
    ]
    return json.dumps(items)


def _metadata_json(bundle: PlanBundle) -> str:
    return json.dumps(
        {
            "legs": bundle.legs,
            "request": {
                "start_ts": bundle.request.start_ts.isoformat(),
                "end_ts": bundle.request.end_ts.isoformat(),
                "interests": list(bundle.request.interests),
                "pace": bundle.request.pace,
                "must_visit_ids": list(bundle.request.must_visit_ids),
                "max_daily_drive_seconds": bundle.request.max_daily_drive_seconds,
                "daily_start": bundle.request.daily_start,
                "daily_end": bundle.request.daily_end,
                "transport_mode": bundle.request.transport_mode,
                "diet": bundle.request.diet,
            },
            "notices": list(bundle.result.notices),
        }
    )


def _leg_for_stop(bundle: PlanBundle, day_index: int, place_id: int) -> dict | None:
    for leg in bundle.legs:
        if leg["day_index"] == day_index and leg["to_place_id"] == place_id:
            return leg
    return None


def save_new_itinerary(session: Session, bundle: PlanBundle) -> Itinerary:
    req = bundle.request
    itinerary = Itinerary(
        base_lat=req.base_lat,
        base_lon=req.base_lon,
        start_ts=req.start_ts,
        end_ts=req.end_ts,
        interests=json.dumps(list(req.interests)),
        pace=req.pace,
        version=1,
        status="active",
        not_included=_not_included_json(bundle.result),
        routing_estimated=bundle.estimated,
        routing_provider=bundle.provider,
        routing_metadata=_metadata_json(bundle),
    )
    session.add(itinerary)
    session.flush()
    stops = _stop_rows(bundle, itinerary.id)
    session.add_all(stops)
    session.flush()

    from app.planner.meals import apply_meal_plan, meal_plan_for_itinerary

    time_rules = load_time_rules()
    days = _build_days(req, time_rules)
    place_ids = {int(stop.place_id) for stop in stops}
    places_by_id = {
        int(p.id): p
        for p in session.query(Place).filter(Place.id.in_(place_ids)).all()
    } if place_ids else {}
    planned, _ = meal_plan_for_itinerary(
        session,
        itinerary,
        request=req,
        days=days,
        stops=stops,
        places_by_id=places_by_id,
        hazards=load_hazard_states(session),
        risk_rules=load_rules(),
        meal_rules=load_meal_rules(),
    )
    apply_meal_plan(session, itinerary.id, planned)
    snapshot = plan_snapshot(session, itinerary)
    session.add(
        ItineraryEvent(
            itinerary_id=itinerary.id,
            ts=utcnow(),
            trigger="created",
            before=None,
            after=json.dumps(snapshot),
            reason="Plan created",
        )
    )
    session.commit()
    return itinerary


def _stop_rows(
    bundle: PlanBundle, itinerary_id: int, frozen_ids: set[int] | None = None
) -> list[ItineraryStop]:
    frozen_ids = frozen_ids or set()
    rows: list[ItineraryStop] = []
    for stop in bundle.result.stops:
        leg = _leg_for_stop(bundle, stop.day_index, stop.place_id)
        rows.append(
            ItineraryStop(
                itinerary_id=itinerary_id,
                seq=stop.seq,
                place_id=stop.place_id,
                arrive_ts=stop.arrive_ts,
                depart_ts=stop.depart_ts,
                frozen=(stop.place_id in frozen_ids),
                day_index=stop.day_index,
                leg_geometry=json.dumps(leg["geometry"]) if leg and leg.get("geometry") else None,
                leg_seconds=leg["seconds"] if leg else None,
                leg_meters=leg["meters"] if leg else None,
                leg_estimated=bool(leg["estimated"]) if leg else False,
            )
        )
    return rows


def plan_snapshot(session: Session, itinerary: Itinerary) -> dict:
    stops = (
        session.query(ItineraryStop)
        .filter(ItineraryStop.itinerary_id == itinerary.id)
        .order_by(ItineraryStop.seq)
        .all()
    )
    meals = (
        session.query(ItineraryMeal)
        .filter(ItineraryMeal.itinerary_id == itinerary.id)
        .order_by(ItineraryMeal.day_index)
        .all()
    )
    return {
        "version": itinerary.version,
        "status": itinerary.status,
        "stops": [
            {
                "place_id": s.place_id,
                "seq": s.seq,
                "day_index": s.day_index,
                "arrive_ts": s.arrive_ts.isoformat(),
                "depart_ts": s.depart_ts.isoformat(),
                "frozen": bool(s.frozen),
            }
            for s in stops
        ],
        "meals": [
            {
                "day_index": m.day_index,
                "eatery_id": m.eatery_id,
                "source": m.source,
                "diet_match": m.diet_match,
                "snack_needed": bool(m.snack_needed),
            }
            for m in meals
        ],
    }


def itinerary_response(session: Session, itinerary: Itinerary) -> dict:
    stops = (
        session.query(ItineraryStop)
        .filter(ItineraryStop.itinerary_id == itinerary.id)
        .order_by(ItineraryStop.seq)
        .all()
    )
    place_ids = {s.place_id for s in stops}
    places = {
        p.id: p
        for p in session.query(Place).filter(Place.id.in_(place_ids)).all()
    } if place_ids else {}
    rules = load_rules()
    hazards = load_hazard_states(session)
    metadata = json.loads(itinerary.routing_metadata) if itinerary.routing_metadata else {}
    request_meta = metadata.get("request", {})
    stop_out = []
    for row in stops:
        place = places.get(row.place_id)
        if place is None:
            continue
        risk = risk_at(place, row.arrive_ts, hazards, rules)
        stop_out.append(
            {
                "place_id": row.place_id,
                "name": place.name,
                "category": place.category,
                "lat": place.lat,
                "lon": place.lon,
                "seq": row.seq,
                "day_index": row.day_index,
                "arrive_ts": row.arrive_ts,
                "depart_ts": row.depart_ts,
                "frozen": bool(row.frozen),
                "status": risk.status,
                "reasons": risk.reasons,
            }
        )
    not_included = json.loads(itinerary.not_included) if itinerary.not_included else []
    notices = metadata.get("notices", [])
    plan_request = PlanRequest(
        base_lat=itinerary.base_lat,
        base_lon=itinerary.base_lon,
        start_ts=itinerary.start_ts,
        end_ts=itinerary.end_ts,
        interests=tuple(json.loads(itinerary.interests) if itinerary.interests else []),
        pace=itinerary.pace,
        must_visit_ids=tuple(request_meta.get("must_visit_ids", [])),
        max_daily_drive_seconds=int(request_meta.get("max_daily_drive_seconds", 8 * 3600)),
        daily_start=request_meta.get("daily_start", "09:00"),
        daily_end=request_meta.get("daily_end", "19:00"),
        transport_mode=request_meta.get("transport_mode", "car"),
        diet=request_meta.get("diet", "any"),
    )
    days = _build_days(plan_request, load_time_rules())
    from app.planner.meals import build_meal_outs

    meals = build_meal_outs(
        session,
        itinerary,
        request=plan_request,
        days=days,
        stops=stops,
        places_by_id=places,
    )
    return {
        "id": itinerary.id,
        "version": itinerary.version,
        "status": itinerary.status,
        "base_lat": itinerary.base_lat,
        "base_lon": itinerary.base_lon,
        "start_ts": itinerary.start_ts,
        "end_ts": itinerary.end_ts,
        "interests": json.loads(itinerary.interests) if itinerary.interests else [],
        "pace": itinerary.pace,
        "must_visit_ids": request_meta.get("must_visit_ids", []),
        "max_daily_drive_seconds": request_meta.get("max_daily_drive_seconds", 8 * 3600),
        "daily_start": request_meta.get("daily_start", "09:00"),
        "daily_end": request_meta.get("daily_end", "19:00"),
        "transport_mode": request_meta.get("transport_mode", "car"),
        "routing_estimated": bool(itinerary.routing_estimated),
        "routing_provider": itinerary.routing_provider or "estimated",
        "stops": stop_out,
        "legs": metadata.get("legs", []),
        "not_included": not_included,
        "notices": notices,
        "meals": meals,
    }
