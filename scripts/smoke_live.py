"""Live smoke test for every provider. Needs network and a real APP_USER_AGENT.

Usage:
    APP_USER_AGENT="tourism-router/0.1 (you@example.com)" uv run python scripts/smoke_live.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings  # noqa: E402
from app.db import init_db  # noqa: E402
from app.providers import build_providers  # noqa: E402

DEHRADUN = (30.3165, 78.0322)
SMALL_BBOX = (30.30, 77.98, 30.36, 78.06)  # south, west, north, east


async def main() -> int:
    settings = get_settings().model_copy(update={"mock_mode": False})
    if "contact email" in settings.app_user_agent or "@" not in settings.app_user_agent:
        print("Set APP_USER_AGENT to '<app>/<version> (<contact email>)' first.", file=sys.stderr)
        return 2
    init_db()
    providers = build_providers(settings)
    failures = 0

    async def check(name, coro):
        nonlocal failures
        try:
            result = await coro
        except Exception as exc:  # noqa: BLE001 - smoke script reports every failure
            failures += 1
            print(f"[FAIL] {name}: {exc}")
            return
        print(f"[ok]   {name}: {result}")

    try:
        async def alerts():
            items = await providers.alerts.fetch_active()
            if not items:
                raise RuntimeError("no active alerts returned")
            first = items[0]
            return (
                f"{len(items)} alerts, first={first.event!r} "
                f"({first.severity}) in {first.district}"
            )

        async def area():
            items = await providers.alerts.fetch_active()
            geo = await providers.alerts.fetch_area_geojson(items[0].alert_id)
            if not geo:
                raise RuntimeError("empty polygon")
            return f"{len(geo)} chars of GeoJSON"

        async def weather():
            points = await providers.weather.fetch_hourly([DEHRADUN])
            if not points or not points[0].hourly_ts:
                raise RuntimeError("no hourly forecast returned")
            return f"{len(points[0].hourly_ts)} hourly steps from {points[0].hourly_ts[0]}"

        async def elevation():
            values = await providers.weather.fetch_elevation([DEHRADUN])
            return f"{values[0]:.0f} m"

        async def geocode():
            results = await providers.geocoder.search("Dehradun", limit=1)
            if not results:
                raise RuntimeError("no geocoding results")
            place = results[0]
            return f"{place.name}, {place.admin1} ({place.lat:.3f}, {place.lon:.3f})"

        async def reverse():
            result = await providers.geocoder.reverse(*DEHRADUN)
            if result is None:
                raise RuntimeError("no reverse geocoding result")
            return f"{result.name}, {result.admin1}"

        async def pois():
            south, west, north, east = SMALL_BBOX
            items = await providers.pois.fetch_bbox(south, west, north, east)
            if not items:
                raise RuntimeError("no POIs returned")
            return f"{len(items)} POIs, first={items[0].name!r} ({items[0].category})"

        await check("alerts", alerts())
        await check("alert polygon", area())
        await check("weather", weather())
        await check("elevation", elevation())
        await check("geocode", geocode())
        await check("reverse geocode", reverse())
        await check("overpass POIs", pois())
    finally:
        await providers.aclose()

    if failures:
        print(f"{failures} provider check(s) failed", file=sys.stderr)
        return 1
    print("all live provider checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
