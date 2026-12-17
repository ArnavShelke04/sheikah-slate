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
web/               static Leaflet UI (M7)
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
| M3 Places | next |
| M4 Routing | pending |
| M5 Planner | pending |
| M6 Replanner | pending |
| M7 UI | pending |
| M8 Deploy | pending |
| M9 Hardening | pending |

## Attribution

Map data © OpenStreetMap contributors (ODbL). Weather data by Open-Meteo.com.
Alerts mirrored from NDMA SACHET; not an official warning channel. Risk estimates are
advisory and not a road-closure status.
