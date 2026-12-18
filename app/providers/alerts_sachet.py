"""India Disaster Alerts API client (NDMA SACHET mirror)."""

import json

from app.providers.base import Alert
from app.providers.fixtures import fixture_text, load_fixture
from app.providers.http import HttpClient, ProviderError
from app.timeutil import parse_ts

API_BASE = "https://india-disaster-alerts-api.vercel.app"


class SachetAlertProvider:
    def __init__(
        self,
        http: HttpClient | None = None,
        *,
        mock_mode: bool = False,
    ) -> None:
        if not mock_mode and http is None:
            raise ValueError("live alert provider needs an HttpClient")
        self.http = http
        self.mock_mode = mock_mode

    async def fetch_active(self) -> list[Alert]:
        if self.mock_mode:
            payload = load_fixture("alerts_active.json")
        else:
            assert self.http is not None
            payload = await self.http.get_json(
                f"{API_BASE}/v1/alerts/active", cache_ttl=60
            )
        return parse_active(payload)

    async def fetch_area_geojson(self, alert_id: str) -> str | None:
        """Fetch the alert's GeoJSON polygon. alert_id may carry an area suffix."""
        if self.mock_mode:
            try:
                return fixture_text("alerts_area.json")
            except FileNotFoundError:
                return None
        assert self.http is not None
        raw_id = alert_id.split(":")[0]
        url = f"{API_BASE}/v1/alerts/{raw_id}/area.geojson"
        payload = await self.http.get_json(url, cache_ttl=3600)
        return json.dumps(payload)


def parse_active(payload: dict) -> list[Alert]:
    if not isinstance(payload, dict) or not payload.get("success"):
        raise ProviderError("unexpected alerts payload: missing success flag")

    alerts: list[Alert] = []
    for item in payload.get("data") or []:
        raw_id = str(item.get("id") or item.get("feedId") or "")
        if not raw_id:
            continue
        sent = item.get("sent")
        infos = item.get("info") or []
        # SACHET often repeats the same alert in HI and en-IN; keep English when present.
        english = [
            info
            for info in infos
            if str(info.get("language") or "").lower().startswith("en")
        ]
        if english:
            infos = english
        for info in infos:
            event = (info.get("event") or "").strip()
            headline = (info.get("headline") or event).strip()
            severity = (info.get("severity") or "Unknown").strip()
            effective = parse_ts(info.get("effective") or info.get("onset") or sent)
            expires = parse_ts(info.get("expires") or info.get("effective") or sent, effective)
            areas = info.get("areas") or [{}]
            entries: list[Alert] = []
            for area in areas:
                for district, state, lgd_code in _districts(area):
                    entries.append(
                        Alert(
                            alert_id=raw_id,
                            event=event,
                            headline=headline,
                            severity=severity,
                            district=district,
                            state=state,
                            lgd_code=lgd_code,
                            effective=effective,
                            expires=expires,
                            polygon=None,
                            raw=item,
                        )
                    )
            if len(entries) == 1:
                alerts.extend(entries)
            else:
                for index, entry in enumerate(entries):
                    alerts.append(_with_id(entry, f"{raw_id}:{index}"))
    return alerts


def _districts(area: dict) -> list[tuple[str | None, str | None, str | None]]:
    lgd = area.get("lgd") or {}
    districts = lgd.get("districts") or []
    if districts:
        return [
            (d.get("name"), d.get("state") or lgd.get("state"), d.get("code"))
            for d in districts
        ]
    code = None
    for geocode in area.get("geocodes") or []:
        if "district" in str(geocode.get("name", "")).lower():
            code = geocode.get("value")
    return [(None, lgd.get("state"), code)]


def _with_id(alert: Alert, alert_id: str) -> Alert:
    return Alert(
        alert_id=alert_id,
        event=alert.event,
        headline=alert.headline,
        severity=alert.severity,
        district=alert.district,
        state=alert.state,
        lgd_code=alert.lgd_code,
        effective=alert.effective,
        expires=alert.expires,
        polygon=alert.polygon,
        raw=alert.raw,
    )
