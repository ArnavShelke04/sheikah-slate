# Notes

Decisions and deviations from the build plan, newest first. When a requirement is unclear
or an API response differs from the plan, record it here and pick the simplest option that
keeps the demo working.

## M1 providers (Dec 17, 2026)

- Fixtures in `data/fixtures/` were recorded live on Dec 17, 2026:
  `alerts_active.json` (23 active alerts at capture), `alerts_area.json` (one polygon),
  `openmeteo_forecast.json` (7 days, Dehradun), `openmeteo_elevation.json`,
  `geocoding_search.json` (Dehradun), `nominatim_reverse.json` (Dehradun),
  `overpass_pois.json` (2 POIs in a small Dehradun box).
- Overpass mirrors were unstable during capture. `overpass-api.de` returned 502
  (queue full), `maps.mail.ru` answered the small query. `OVERPASS_URL` is therefore a
  setting, defaulting to the mail.ru mirror. Cache and retry still apply.
- `Alert` is normalised one row per info/area/district; when an alert expands to multiple
  entries its id gets an `:index` suffix. `fetch_active` makes one request; the polygon is
  fetched separately through `fetch_area_geojson` and reused from cache (keeps polling
  within the 100 requests / 15 min limit).
- Added an `http_cache` table beyond the data model table for generic provider response
  caching (geocoding, Overpass, forecast, elevation).
- Nominatim rejects placeholder `example.com` contact addresses with "Access denied";
  `APP_USER_AGENT` must carry a real contact email.
- In `MOCK_MODE`, the weather fixture is replicated onto each requested grid cell, and
  the geocoder fixture answers every query with the Dehradun result.
- Open-Meteo forecast horizon is `OPEN_METEO_FORECAST_DAYS` (default 7) to cover multi-day
  itineraries; near-term data stays hourly for India.

## M0 scaffold (Dec 17, 2026)

- Python pinned to 3.12 via `requires-python = ">=3.12,<3.13"` and a committed `uv.lock`.
  The host has 3.14, which OR-Tools does not support yet.
- `docker-compose.yml` starts `app` only. `valhalla` joins at M4, `proxy` at M8.
- Scheduler is not wired yet; `/health` reports `null` poll times until M1 adds the pollers.
- `app/events.py` is an in-process asyncio queue bus. Revisit if the Lambda path is chosen,
  where SQS replaces it.
- `app/planner/candidates.py` is a score-sorted stub so the package shape exists. The real
  candidate pipeline (time bound, status factor, top 50) lands at M5.
- `data/risk_rules.yaml` is seeded from the plan's starting thresholds; M2 is the first
  consumer and may adjust keys.

## Open questions

- Demo region: Uttarakhand and/or Himachal Pradesh. Needed before M3 seeding and M4 tiles.
- Travel mode: plan assumes driving. Trekking or public transport would need another cost model.
- Domain for HTTPS, or CloudFront in front of the instance.
- Team confirmed Python for OR-Tools.
