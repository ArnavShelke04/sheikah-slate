"""Process-wide runtime state: last poll times and provider health."""

from dataclasses import dataclass, field
from datetime import UTC, datetime


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass
class RuntimeState:
    started_at: datetime = field(default_factory=utcnow)
    last_alert_poll: datetime | None = None
    last_weather_poll: datetime | None = None
    provider_status: dict[str, str] = field(default_factory=dict)


state = RuntimeState()
