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

Map data © OpenStreetMap contributors (ODbL). Weather data by Open-Meteo.com.
Alerts mirrored from NDMA SACHET; not an official warning channel. Risk estimates are
advisory and not a road-closure status.

## Demo script (B9)

Offline setup with the B demo places (40 places across Uttarakhand and Himachal
Pradesh, seeded with the district polygons):

```bash
cp .env.example .env        # optional; defaults work offline
uv run python scripts/seed_demo_b.py
uv run uvicorn app.main:app --reload
```

Open http://localhost:8000/ and keep the browser on the map.

1. **Plan a trip.** Pick hotel/base by search or map click. Set start/end dates and travel mode (`car`/`van`/`bus`/`bike`/`scooter`). Add stops by search or map pin (custom places created via `POST /places/custom` and sent as `must_visit_ids`). Press **Plan trip**. Map shows numbered stops and route lines; side list groups stops by day with status chips (`open`, `caution`, `blocked`) and skipped places under "Not included". Advanced options (pace, day window, max daily travel) are collapsed.
2. **Fire an alert.** In mock mode use A's "Fire alert" demo panel, or call
   `POST /simulate` with a district containing a remaining stop:
   ```bash
   curl -X POST http://localhost:8000/simulate \
     -H "Content-Type: application/json" \
     -H "X-Admin-Token: ${ADMIN_TOKEN:-}" \
     -d '{"district":"Dehradun","hazard":"landslide","level":3,"valid_from":"2026-12-21T09:00:00","valid_to":"2026-12-21T19:00:00"}'
   ```
   (A owns `/simulate` and the scheduler; until they are wired, force the same
   repair ladder with `curl -X POST http://localhost:8000/itineraries/1/replan`.)
3. **Watch the plan change.** The UI receives SSE `plan_updated` (or polls
   `GET /itineraries/{id}` every 10 s as a fallback), shows the update banner,
   highlights changed/added stops, increments the version and replaces or drops
   blocked stops. A `risk_changed` event flashes the risk strip; if nothing
   safe remains, a `no_safe_plan` event shows the reason and the affected stop
   in "Not included". Completed/current/next-45-minute stops stay frozen.
4. **Open the history.** Click **History** in the top bar to open the drawer.
   It loads `GET /itineraries/{id}/events` and lists each audit entry
   (initial plan, replans, progress reports) with before/after stop ids and the
   replan reason. Close the drawer to return to the map.

Verify the same flow from the API if needed:

```bash
curl -s http://localhost:8000/itineraries/1 | uv run python -m json.tool
curl -s http://localhost:8000/itineraries/1/events | uv run python -m json.tool
```

The estimated router is used by default (`ROUTING_PROVIDER=estimated`: haversine
straight-line distance × 1.4 at 30 km/h, every leg flagged `estimated`). Valhalla
replaces it once A sets `ROUTING_PROVIDER=valhalla` and the provider exists.
