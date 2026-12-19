"""Admin and demo simulation endpoints protected by ADMIN_TOKEN (A4)."""

from __future__ import annotations

import hmac
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.api.auth import AuthDbSession, extract_session_token
from app.api.schemas import SimulateCreate
from app.auth_db import UserAccount, UserSession, hash_token
from app.config import Settings, get_settings
from app.db import get_session_factory
from app.events import bus
from app.jobs import RiskPoller
from app.models import Place
from app.planner.active import active_eval_times
from app.providers import build_providers
from app.risk.districts import District, DistrictIndex, get_district_index, norm_name
from app.risk.rules import load_rules
from app.risk.scoring import Hazard, merge_hazards
from app.risk.store import RiskEngine, load_hazard_states, recompute_place_status
from app.state import state
from app.timeutil import utcnow

router = APIRouter(tags=["admin"])


def get_db():
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def get_settings_dep() -> Settings:
    return get_settings()


def get_risk_engine(request: Request) -> RiskEngine:
    engine = getattr(request.app.state, "risk_engine", None)
    if engine is not None:
        return engine
    return RiskEngine(get_district_index(), load_rules(), event_bus=bus)


def get_poller(request: Request) -> RiskPoller:
    poller = getattr(request.app.state, "poller", None)
    if poller is not None:
        return poller
    settings = get_settings()
    return RiskPoller(
        get_session_factory(),
        build_providers(settings),
        get_risk_engine(request),
        runtime_state=state,
    )


DbSession = Annotated[Session, Depends(get_db)]
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
EngineDep = Annotated[RiskEngine, Depends(get_risk_engine)]
PollerDep = Annotated[RiskPoller, Depends(get_poller)]


def require_admin_token(
    request: Request,
    settings: SettingsDep,
    auth_session: AuthDbSession,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> None:
    expected = (settings.admin_token or "").strip()
    supplied = (x_admin_token or "").strip()
    if not supplied and authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
    if expected and supplied and hmac.compare_digest(supplied, expected):
        return

    raw_token = extract_session_token(request)
    if raw_token:
        sess = auth_session.get(UserSession, hash_token(raw_token))
        if sess is not None and not sess.revoked and sess.expires_at > utcnow():
            user = auth_session.get(UserAccount, sess.user_id)
            if user is not None and user.is_active:
                if user.role == "admin":
                    return
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="admin role required",
                )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="invalid or missing admin token",
    )


def _resolve_district(index: DistrictIndex, query: str) -> District | None:
    found = index.match(query, query, None)
    if found is not None:
        return found
    key = norm_name(query)
    for district in index.districts:
        if norm_name(district.name) == key:
            return district
        if any(norm_name(alias) == key for alias in district.aliases):
            return district
    return None


def _strip_tz(value: datetime) -> datetime:
    return value.replace(tzinfo=None)


@router.post(
    "/simulate",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin_token)],
)
def simulate_hazard(
    payload: SimulateCreate,
    session: DbSession,
    settings: SettingsDep,
    engine: EngineDep,
) -> dict:
    if not settings.mock_mode:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="simulate is only available in MOCK_MODE",
        )
    district = _resolve_district(engine.index, payload.district)
    if district is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"unknown district: {payload.district}",
        )

    valid_from = _strip_tz(payload.valid_from)
    valid_to = _strip_tz(payload.valid_to)
    reason = payload.reason or f"simulated {payload.hazard} level {payload.level}"
    sim_hazard = Hazard(
        hazard=payload.hazard,
        level=payload.level,
        source="sim",
        valid_from=valid_from,
        valid_to=valid_to,
        district_code=district.lgd_code,
        alert_id=f"sim:{uuid.uuid4().hex[:10]}",
        sources=("sim",),
        reasons=(reason,),
    )

    existing = load_hazard_states(session)
    overrides = [h for h in existing if h.source == "override"]
    others = [h for h in existing if h.source != "override"]
    new_hazards = merge_hazards(others + [sim_hazard]) + overrides

    places = session.query(Place).order_by(Place.id).all()
    eval_times = active_eval_times(session, now=min(valid_from, utcnow()))
    if not eval_times:
        eval_times = {p.id: [valid_from] for p in places if p.district_code == district.lgd_code}

    event = engine.apply_poll(session, new_hazards, places=places, eval_times=eval_times)
    if places:
        at_by_place = {
            p.id: (eval_times[p.id][0] if p.id in eval_times else valid_from)
            for p in places
        }
        recompute_place_status(
            session,
            places,
            new_hazards,
            at_by_place,
            engine.rules,
            engine.hysteresis,
            persist=True,
        )
    return {
        "status": "ok",
        "district_code": district.lgd_code,
        "district": district.name,
        "hazard": payload.hazard,
        "level": payload.level,
        "published": event is not None,
        "changed_place_ids": event.place_ids if event else [],
    }


@router.post("/admin/poll", dependencies=[Depends(require_admin_token)])
async def trigger_admin_poll(poller: PollerDep) -> dict:
    event = await poller.poll_all()
    return {
        "status": "ok",
        "last_alert_poll": (
            state.last_alert_poll.isoformat() if state.last_alert_poll else None
        ),
        "last_weather_poll": (
            state.last_weather_poll.isoformat() if state.last_weather_poll else None
        ),
        "published": event is not None,
        "changed_place_ids": event.place_ids if event else [],
    }
