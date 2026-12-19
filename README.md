# sheikah-slate

Weather- and disaster-aware tourism routing over OpenStreetMap data. FastAPI backend,
SQLite state, Leaflet UI, single EC2 deployment. The full design lives in
[`Tourism Routing System - Build Plan.md`](Tourism%20Routing%20System%20-%20Build%20Plan.md).

## Quick start

```bash
uv sync
cp .env.example .env        # set APP_USER_AGENT to a real contact
uv run uvicorn app.main:app --reload
```

- UI: http://localhost:8000/
- API docs: http://localhost:8000/docs
- Health: http://localhost:8000/health

Frontend (React + Vite, builds static files into `web/`):

```bash
cd frontend
npm install
npm run build        # outputs to ../web
```

Docker:

```bash
docker compose up --build
```

Tests never touch the network:

```bash
uv run pytest
uv run ruff check .
```

Live provider check (needs real contact in `APP_USER_AGENT`; Nominatim rejects
placeholder addresses):

```bash
APP_USER_AGENT="tourism-router/0.1 (you@example.com)" uv run python scripts/smoke_live.py
```

`MOCK_MODE=true` makes every provider replay `data/fixtures/` with no network.

## Layout

```text
app/
  main.py          FastAPI app, lifespan starts storage (scheduler at M1)
  config.py        env-driven settings
  db.py            SQLite engine (WAL), session factory
  models.py        district, place, alert, hazard, itinerary tables
  state.py         last poll times and provider health
  events.py        in-process RiskChanged event bus
  providers/       SACHET alerts, Open-Meteo weather, Overpass POIs, geocoder,
                   shared HttpClient (UA, rate limit, retries, SQLite cache)
  risk/            district polygons + aliases, rules, scoring, hysteresis, diff
  planner/         candidates, OR-Tools model, repair ladder (M5-M6)
  api/             routers; /health today
web/               built static UI served by FastAPI (/static, index at /)
frontend/          React + Vite source; `npm run build` writes static output to web/
data/              risk_rules.yaml, district GeoJSON, fixtures, SQLite file
tests/             offline tests
scripts/           smoke_live.py (live checks), seed_region.py (M3)
deploy/            EC2 user data
```

## Configuration

All settings come from the environment (see `.env.example`). `APP_USER_AGENT` must carry
an app name and contact email because every OSM service requires it. `MOCK_MODE=true`
replays fixtures instead of calling live services.

## External APIs

| API | Purpose | Endpoint | Auth |
| --- | --- | --- | --- |
| **Photon (Komoot)** | Geocoding search (place/address lookup) | `https://photon.komoot.io/api` | None |
| **Nominatim (OSM)** | Reverse geocoding (lat/lon → address) | `https://nominatim.openstreetmap.org/reverse` | None (requires valid User-Agent) |
| **Open-Meteo** | Weather forecast (hourly precip, temp, wind, weather code) | `https://api.open-meteo.com/v1/forecast` | None |
| **Open-Meteo** | Elevation lookup | `https://api.open-meteo.com/v1/elevation` | None |
| **Overpass API** | POI queries (tourism, amenities, etc.) | `https://overpass-api.de/api/interpreter` | None |
| **NDMA SACHET** | Disaster alerts (landslide, flood, etc.) | `https://sachet.ndma.gov.in/api/v1/*` | None |
| **Valhalla** | Turn-by-turn routing (optional, self-hosted) | Configurable | None |

All OSM-derived services (Photon, Nominatim, Overpass) require a descriptive `User-Agent` header with contact info. Set `APP_USER_AGENT` in `.env`.

## Milestones

| Milestone | Status |
| --- | --- |
| M0 Scaffold | done |
| M1 Providers | done |
| M2 Risk engine | done |
| M3 Places | done |
| M4 Routing | done; Valhalla tile build pending |
| M5 Planner | done |
| M6 Replanner | done |
| M7 UI | done |
| M8 Deploy | done; live deploy rehearsal pending |
| M9 Hardening | pending |

## Attribution

Map data © OpenStreetMap contributors (ODbL). Geocoding by Photon (Komoot). Weather data by Open-Meteo.com.
Alerts mirrored from NDMA SACHET; not an official warning channel. Risk estimates are
advisory and not a road-closure status.

## Demo script (B9)

Offline setup with the B demo places (40 places across Uttarakhand and Himachal
Pradesh, seeded with the district polygons) and the seeded demo eateries (startup
also loads `data/demo_eateries.json` automatically when the eatery table is empty):

```bash
cp .env.example .env        # optional; defaults work offline
uv run python scripts/seed_demo_b.py
uv run python scripts/seed_eateries.py
MOCK_MODE=true ADMIN_TOKEN=test-admin-token uv run uvicorn app.main:app --reload
```

Open http://localhost:8000/ and keep the browser on the map.

1. **Plan a trip.** Pick hotel/base by search or map click. Set start/end dates and travel mode (`car`/`van`/`bus`/`bike`/`scooter`). Add stops by search or map pin (custom places created via `POST /places/custom` and sent as `must_visit_ids`). Choose a **Lunch preference** (`Any`, `Veg` or `Non-veg`) and press **Plan trip**. Map shows numbered stops and route lines; side list groups stops by day with status chips (`open`, `caution`, `blocked`), a lunch stop or snack-advice card for each day, and skipped places under "Not included". Advanced options (pace, day window, max daily travel) are collapsed.
2. **Adjust lunch and share.** Sign in (or create an account) so the trip has an owner, then press **Share** and **Copy**. Open the `/?share=<token>` link in a private window (no login needed): it shows "Shared itinerary, view only" with no edit controls and receives live `plan_updated` updates. In the owner window press **Change restaurant** beside a day's lunch to pick a runner-up, search nearby eateries, add a custom restaurant or reset to the automatic pick; the version increases and a `meal_change` event is recorded. Use **Revoke** to disable the link.
3. **Fire an alert.** In mock mode use A's "Fire alert" demo panel, or call
   `POST /simulate` on the district of the chosen lunch restaurant:
   ```bash
   curl -X POST http://localhost:8000/simulate \
     -H "Content-Type: application/json" \
     -H "X-Admin-Token: ${ADMIN_TOKEN:-test-admin-token}" \
     -d '{"district":"Dehradun","hazard":"landslide","level":3,"valid_from":"2026-12-21T09:00:00","valid_to":"2026-12-21T19:00:00"}'
   ```
   The invalid or blocked manual lunch choice reverts to a safe automatic pick or snack advice with the reason recorded in the audit event. (Until the scheduler is wired, force the same repair ladder with `curl -X POST http://localhost:8000/itineraries/1/replan`.)
4. **Watch the plan change.** Both the owner and the shared view receive SSE
   `plan_updated` (or poll `GET /itineraries/{id}` / `GET /shared/{token}` every
   10 s as a fallback), show the update banner, highlight changed/added stops,
   increment the version and replace or drop blocked stops. A `risk_changed`
   event flashes the risk strip; if nothing safe remains, a `no_safe_plan` event
   shows the reason and the affected stop in "Not included".
   Completed/current/next-45-minute stops stay frozen.
5. **Open the history.** Click **Plan history** in the top bar to open the drawer.
   It loads `GET /itineraries/{id}/events` (or `/shared/{token}/events` in the
   shared view) and lists each audit entry (initial plan, meal changes, replans,
   progress reports) with before/after snapshots, stop ids and the replan or
   meal-change reason. Close the drawer to return to the map.

Verify the same flow from the API if needed:

```bash
curl -s http://localhost:8000/itineraries/1 | uv run python -m json.tool
curl -s http://localhost:8000/itineraries/1/events | uv run python -m json.tool
```

The estimated router is used by default (`ROUTING_PROVIDER=estimated`: haversine
straight-line distance × 1.4 at 30 km/h, every leg flagged `estimated`). Valhalla
replaces it once A sets `ROUTING_PROVIDER=valhalla` and the provider exists.
