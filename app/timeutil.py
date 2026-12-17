"""UTC helpers. Timestamps are stored as naive UTC to match SQLite DateTime."""

from datetime import UTC, datetime


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def parse_ts(value: str | None, default: datetime | None = None) -> datetime:
    """Parse an ISO-8601 timestamp (with offset or Z) into naive UTC."""
    if not value:
        return default or utcnow()
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed
