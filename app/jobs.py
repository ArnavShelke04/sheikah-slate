"""Scheduled alert and weather polling jobs (A1)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime

from sqlalchemy.orm import Session, sessionmaker

from app.events import RiskChanged
from app.models import HazardState, Place
from app.planner.active import active_eval_times
from app.providers.base import Alert, ForecastPoint
from app.risk.scoring import Hazard, merge_hazards
from app.risk.store import RiskEngine, recompute_place_status
from app.state import RuntimeState
from app.state import state as default_state
from app.timeutil import utcnow

log = logging.getLogger(__name__)

DEFAULT_WEATHER_POINT = (30.3165, 78.0322)
PRESERVED_SOURCES = ("override", "sim")


def _load_preserved_hazards(session: Session, now: datetime) -> list[Hazard]:
    rows = (
        session.query(HazardState)
        .filter(HazardState.source.in_(PRESERVED_SOURCES), HazardState.valid_to > now)
        .order_by(HazardState.id)
        .all()
    )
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
            reasons=(f"{row.source}: {row.hazard}",),
        )
        for row in rows
    ]


def _merge_with_preserved(
    polled: list[Hazard], preserved: list[Hazard]
) -> list[Hazard]:
    overrides = [h for h in preserved if h.source == "override"]
    sims = [h for h in preserved if h.source == "sim"]
    return merge_hazards(polled + sims) + overrides


class RiskPoller:
    """Coordinates alert and weather polling into the risk engine."""

    def __init__(
        self,
        session_factory: sessionmaker[Session] | Callable[[], Session],
        providers,
        risk_engine: RiskEngine,
        *,
        runtime_state: RuntimeState | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.session_factory = session_factory
        self.providers = providers
        self.risk_engine = risk_engine
        self.state = runtime_state or default_state
        self.clock = clock
        self._last_alerts: list[Alert] = []
        self._last_forecasts: list[ForecastPoint] = []

    def _weather_points(self, session: Session) -> list[tuple[float, float]]:
        places = session.query(Place).order_by(Place.id).all()
        if not places:
            return [DEFAULT_WEATHER_POINT]
        return [(place.lat, place.lon) for place in places]

    async def poll_alerts(self) -> RiskChanged | None:
        alerts = await self.providers.alerts.fetch_active()
        self._last_alerts = list(alerts)
        now = self.clock()
        self.state.last_alert_poll = now
        return self._apply(now)

    async def poll_weather(self) -> RiskChanged | None:
        with self.session_factory() as session:
            points = self._weather_points(session)
        forecasts = await self.providers.weather.fetch_hourly(points)
        self._last_forecasts = list(forecasts)
        now = self.clock()
        self.state.last_weather_poll = now
        return self._apply(now)

    async def poll_all(self) -> RiskChanged | None:
        with self.session_factory() as session:
            points = self._weather_points(session)
        alerts = await self.providers.alerts.fetch_active()
        forecasts = await self.providers.weather.fetch_hourly(points)
        self._last_alerts = list(alerts)
        self._last_forecasts = list(forecasts)
        now = self.clock()
        self.state.last_alert_poll = now
        self.state.last_weather_poll = now
        return self._apply(now)

    def _apply(self, now: datetime) -> RiskChanged | None:
        with self.session_factory() as session:
            places = session.query(Place).order_by(Place.id).all()
            eval_times = active_eval_times(session, now=now)
            polled = self.risk_engine.build(self._last_alerts, self._last_forecasts)
            preserved = _load_preserved_hazards(session, now)
            hazards = _merge_with_preserved(polled, preserved)
            event = self.risk_engine.apply_poll(
                session,
                hazards,
                places=places,
                eval_times=eval_times,
            )
            at_by_place = {
                place.id: (eval_times[place.id][0] if place.id in eval_times else now)
                for place in places
            }
            if places:
                recompute_place_status(
                    session,
                    places,
                    hazards,
                    at_by_place,
                    self.risk_engine.rules,
                    self.risk_engine.hysteresis,
                    persist=True,
                )
            return event
