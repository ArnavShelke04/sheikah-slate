"""Shared async HTTP client for every outbound provider call.

Sends the configured User-Agent, enforces per-host rate limits, retries
429/502/503/504 and transport errors with exponential backoff (3 tries), and
caches successful JSON responses in SQLite.
"""

import asyncio
import hashlib
import json
import logging
import time
from datetime import timedelta
from typing import Any

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential

from app.config import Settings, get_settings
from app.db import get_session_factory
from app.models import HttpCache
from app.timeutil import utcnow

log = logging.getLogger(__name__)

RETRY_STATUSES = {429, 502, 503, 504}

# Per-host minimum spacing in seconds, matching provider usage policies.
DEFAULT_MIN_INTERVALS: dict[str, float] = {
    "nominatim.openstreetmap.org": 1.0,
    "router.project-osrm.org": 1.0,
    "overpass-api.de": 2.0,
    "overpass.private.coffee": 2.0,
    "maps.mail.ru": 2.0,
}


class ProviderError(RuntimeError):
    """A provider call failed or returned an unusable response."""


class _RetryableStatus(Exception):
    def __init__(self, response: httpx.Response) -> None:
        super().__init__(f"HTTP {response.status_code} from {response.request.url}")
        self.response = response


def _is_retryable(exc: BaseException) -> bool:
    return isinstance(exc, (_RetryableStatus, httpx.TransportError))


class RateLimiter:
    """Minimum spacing per host, serialised with a per-host lock."""

    def __init__(self, min_intervals: dict[str, float]) -> None:
        self._intervals = min_intervals
        self._locks: dict[str, asyncio.Lock] = {}
        self._next_at: dict[str, float] = {}

    async def wait(self, host: str) -> None:
        interval = self._intervals.get(host, 0.0)
        if interval <= 0:
            return
        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            delay = self._next_at.get(host, 0.0) - now
            if delay > 0:
                await asyncio.sleep(delay)
            self._next_at[host] = time.monotonic() + interval


class HttpClient:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        session_factory=None,
        min_intervals: dict[str, float] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._session_factory = session_factory or get_session_factory()
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(60.0, connect=10.0),
            headers={
                "User-Agent": self.settings.app_user_agent,
                "Accept": "application/json",
            },
            transport=transport,
            follow_redirects=True,
        )
        intervals = DEFAULT_MIN_INTERVALS if min_intervals is None else min_intervals
        self._limiter = RateLimiter(intervals)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get_json(
        self, url: str, params: dict[str, Any] | None = None, *, cache_ttl: int = 300
    ) -> Any:
        return await self._request_json(
            "GET", url, params=params, data=None, cache_ttl=cache_ttl, headers=None
        )

    async def post_json(
        self,
        url: str,
        data: dict[str, Any] | None = None,
        *,
        cache_ttl: int = 300,
        headers: dict[str, str] | None = None,
    ) -> Any:
        return await self._request_json(
            "POST", url, params=None, data=data, cache_ttl=cache_ttl, headers=headers
        )

    async def post_body(
        self,
        url: str,
        json_body: Any,
        *,
        cache_ttl: int = 0,
        headers: dict[str, str] | None = None,
    ) -> Any:
        return await self._request_json(
            "POST",
            url,
            params=None,
            data=None,
            json_body=json_body,
            cache_ttl=cache_ttl,
            headers=headers,
        )

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None,
        data: dict[str, Any] | None,
        cache_ttl: int,
        headers: dict[str, str] | None,
        json_body: Any = None,
    ) -> Any:
        cache_key = self._cache_key(method, url, params, data if data is not None else json_body)
        if cache_ttl > 0:
            cached = self._cache_read(cache_key)
            if cached is not None:
                return cached

        host = httpx.URL(url).host
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential(multiplier=1, min=1, max=8),
                retry=retry_if_exception(_is_retryable),
                reraise=True,
            ):
                with attempt:
                    await self._limiter.wait(host)
                    response = await self._client.request(
                        method, url, params=params, data=data, json=json_body, headers=headers
                    )
                    if response.status_code in RETRY_STATUSES:
                        raise _RetryableStatus(response)
                    response.raise_for_status()
                    payload = response.json()
        except (_RetryableStatus, httpx.HTTPError, ValueError) as exc:
            raise ProviderError(f"{method} {url} failed: {exc}") from exc

        if cache_ttl > 0:
            self._cache_write(cache_key, payload, cache_ttl)
        return payload

    @staticmethod
    def _cache_key(
        method: str,
        url: str,
        params: dict[str, Any] | None,
        data: dict[str, Any] | None,
    ) -> str:
        raw = json.dumps(
            {"m": method, "url": url, "params": params, "data": data},
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(raw.encode()).hexdigest()

    def _cache_read(self, key: str) -> Any | None:
        session = self._session_factory()
        try:
            row = session.get(HttpCache, key)
            if row is None:
                return None
            if row.expires_at is not None and row.expires_at <= utcnow():
                return None
            return json.loads(row.body)
        finally:
            session.close()

    def _cache_write(self, key: str, payload: Any, ttl_seconds: int) -> None:
        session = self._session_factory()
        try:
            session.merge(
                HttpCache(
                    key=key,
                    body=json.dumps(payload),
                    fetched_at=utcnow(),
                    expires_at=utcnow() + timedelta(seconds=ttl_seconds),
                )
            )
            session.commit()
        finally:
            session.close()
