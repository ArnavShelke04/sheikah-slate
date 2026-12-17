"""Health and provider status."""

from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel

from app.config import get_settings
from app.state import state

router = APIRouter(tags=["health"])


class Health(BaseModel):
    status: str
    version: str
    mock_mode: bool
    started_at: datetime
    last_alert_poll: datetime | None
    last_weather_poll: datetime | None
    providers: dict[str, str]


@router.get("/health", response_model=Health)
def health() -> Health:
    settings = get_settings()
    return Health(
        status="ok",
        version=settings.app_version,
        mock_mode=settings.mock_mode,
        started_at=state.started_at,
        last_alert_poll=state.last_alert_poll,
        last_weather_poll=state.last_weather_poll,
        providers=state.provider_status,
    )
