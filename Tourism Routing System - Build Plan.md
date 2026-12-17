# Tourism routing system: build plan for the coding agent

Dec 17, 2026 · @Dabberr

Build a FastAPI backend that converts weather and disaster alerts into a per-district risk map, plans tourist itineraries over OpenStreetMap data, and re-plans automatically when conditions change. Ship it with a minimal Leaflet UI on one EC2 instance, with Lambda + CloudFront as the alternative.

## At a glance

*Diagram: Alerts and forecasts become one risk map that drives every plan (system overview · inputs, one EC2 instance, UI)*

Pollers pull alerts and forecasts into the risk engine, which marks every place open, caution or blocked for the time it would be visited. The planner reads that status and the router’s travel times, and repairs the plan when the status changes. Manual overrides and the demo simulator feed the same risk engine.

## Data sources

Use the India Disaster Alerts API for hazard polygons, Open-Meteo for forecast and nowcast-style data, and OSM services for places and roads. Wrap every provider behind an interface (`WeatherProvider`, `AlertProvider`, `PoiProvider`, `RoutingProvider`) so a source can be swapped without touching the risk or planning code.

| Source | Used for | Auth | Limits and rules |
| --- | --- | --- | --- |
| [India Disaster Alerts API](https://india-disaster-alerts-api.vercel.app/docs) | Active alerts from NDMA SACHET, with CAP severity, district and state, plus GeoJSON polygons | None | 100 requests per 15 min per IP; `/v1/alerts/active` is cached 60 s at the edge; it is a mirror, not an official warning channel |
| [Open-Meteo](https://open-meteo.com/en/terms) | Hourly precipitation, snowfall, wind gusts, temperature, weather code per point | None | Free for non-commercial use: under 10,000 calls/day, 5,000/hour, 600/min; CC BY 4.0, so show a visible “Weather data by Open-Meteo.com” link |
| OpenWeather | Optional fallback behind `WeatherProvider` | API key | Check current free-tier limits when registering; do not build the core path on it |
| [Nominatim](https://operations.osmfoundation.org/policies/nominatim/) | Reverse geocoding and rare fallback search | None | 1 request/s per app, identifying User-Agent, cache results, no bulk or periodic geocoding |
| Overpass API | Bulk POI and road-attribute queries by bounding box | None | No fixed per-second rate, so self-limit to one query per 2 s with a 60 s timeout; cache everything |
| [OpenTripMap](https://dev.opentripmap.org/price) | Extra tourist POIs with ratings | API key | Free plan is non-commercial; the plan listing shows 5,000 requests/day and 10/s, but another source quotes 500/day, so confirm on signup; India coverage is untested |
| Valhalla or OSRM on OSM data | Driving routes and travel-time matrices | None | Public OSRM demo is for development only at 1 request/s; self-host for the demo |

**Polling cadence.** Poll `/v1/alerts/active` every 5 minutes (3 of the 100 requests per 15 minutes). Poll Open-Meteo hourly per active itinerary region, batched by coarse grid cell, not per POI. Open-Meteo’s native 15-minute data covers Central Europe and North America only; for India it is interpolated from hourly output, so treat “nowcast” here as hourly-resolution near-term forecast and say so in the UI.

**Attribution to render in the UI footer:** “Map data © OpenStreetMap contributors (ODbL)”, “Weather data by Open-Meteo.com”, and “Alerts mirrored from NDMA SACHET; not an official warning channel”.

## Stack, repo layout and configuration

Use Python 3.12 with FastAPI, so one codebase serves the API, the poller and the planner. Keep the UI a static Leaflet page with no build step.

| Concern | Choice | Reason |
| --- | --- | --- |
| API | FastAPI + Uvicorn, Pydantic v2 | Typed schemas, auto docs at `/docs` |
| HTTP client | `httpx` (async) + `tenacity` retries | One client per provider with timeouts |
| Scheduler | APScheduler running inside the app process | Poller and replanner need no extra infrastructure |
| Geometry | `shapely` 2.x STRtree, `pyproj` only if needed | District polygons and alert polygons in memory |
| Optimizer | Google OR-Tools (routing library) | Optional nodes, time windows, drop penalties |
| Storage | SQLite (WAL) behind a `Repository` interface | One file on the EC2 disk; DynamoDB adapter only for the Lambda path |
| Live updates | Server-Sent Events via `sse-starlette` | One-way push to the map; simpler than WebSockets |
| Tests | `pytest`, `respx` to mock HTTP, recorded fixtures | Providers are tested offline |

```text
tourism-router/
  app/
    main.py                 # FastAPI app, lifespan starts scheduler
    config.py               # env-driven settings
    providers/
      alerts_sachet.py      # India Disaster Alerts API client
      weather_openmeteo.py  # forecast client, grid batching
      weather_openweather.py# optional fallback
      osm_overpass.py       # POI + road queries
      osm_geocode.py        # Open-Meteo geocoding, Nominatim fallback
      poi_opentripmap.py    # optional extra POIs
      routing_valhalla.py   # route + matrix + exclude_polygons
    risk/
      districts.py          # load district polygons, name matching
      scoring.py           # hazard rules -> open/caution/blocked
      store.py              # current risk state + change diff
    planner/
      candidates.py         # POI selection and scoring
      optimizer.py          # OR-Tools model
      replanner.py          # repair, swap, re-solve
    api/                    # routers: itineraries, risk, places, simulate, stream
    db.py  models.py  events.py
  web/                      # index.html, app.js, style.css (Leaflet)
  data/                     # district GeoJSON, seed POIs, fixtures
  tests/
  Dockerfile  docker-compose.yml  deploy/
```

**Environment variables.** `APP_USER_AGENT` (app name + contact email, sent to every OSM service), `OPENTRIPMAP_KEY` (optional), `OPENWEATHER_KEY` (optional), `VALHALLA_URL`, `DB_PATH`, `ALERT_POLL_SECONDS` (300), `WEATHER_POLL_SECONDS` (3600), `MOCK_MODE` (replay fixtures, no network), `ALLOWED_ORIGINS`. Never hard-code keys; read them from the environment or AWS Systems Manager Parameter Store.

## Data model

Create these tables with SQLAlchemy or plain SQL. Store geometry as GeoJSON text and keep the working copy of district and alert polygons in memory.

| Entity | Key fields | Notes |
| --- | --- | --- |
| `district` | `lgd_code`, `name`, `state`, `geometry`, `aliases` | Loaded once from a district GeoJSON in `data/`; alert district names are matched through `aliases` |
| `place` | `id`, `source` (user, osm, otm), `osm_id`, `name`, `category`, `lat`, `lon`, `district_code`, `elevation_m`, `opening_hours`, `visit_minutes`, `base_score` | `district_code` is computed once by point-in-polygon |
| `user_list` / `user_list_item` | `list_id`, `place_id`, `priority` | The user-defined attraction lists from the original design |
| `alert_raw` | `alert_id`, `payload`, `fetched_at`, `expires_at` | Keep the CAP JSON so any risk decision can be replayed |
| `hazard_state` | `district_code` or `polygon`, `hazard`, `level` 0-3, `source` (alert, forecast, sim), `valid_from`, `valid_to`, `alert_id` | One row per active hazard; the risk engine rewrites this table on every poll |
| `place_status` | `place_id`, `status` (open, caution, blocked), `reasons`, `as_of` | Derived and cached; recomputed only for places whose district changed |
| `route_cache` | `key` (hash of coordinates + profile + avoid set), `geometry`, `seconds`, `meters`, `valid_until` | Avoids repeated routing calls |
| `itinerary` | `id`, `base_lat`, `base_lon`, `start_ts`, `end_ts`, `interests`, `pace`, `version`, `status` | Versioned; each re-plan increments `version` |
| `itinerary_stop` | `itinerary_id`, `seq`, `place_id`, `arrive_ts`, `depart_ts`, `frozen` | `frozen` is true for the current and next stop |
| `itinerary_event` | `itinerary_id`, `ts`, `trigger`, `before`, `after`, `reason` | Audit trail that the UI shows as “why did my plan change” |

**Hazard vocabulary.** Use one enum everywhere: `landslide`, `hail`, `snow_blockage`, `blizzard`, `flood`, `heavy_rain`, `thunderstorm`, `heat`, `fog`, `other`. Levels are integers: 0 none, 1 watch, 2 warning, 3 severe.

## Hazard and risk engine

The engine turns alerts and forecasts into a status of **open**, **caution** or **blocked** for any place at any time. It estimates risk; it does not know whether a road is actually closed, so label results as “risk” in the UI and offer a manual override.

**Inputs**

1. SACHET alerts: event text, CAP severity (Extreme, Severe, Moderate, Minor), district or LGD code, polygon, effective and expiry times.
2. Open-Meteo hourly forecast per grid cell (about 0.25°, shared by nearby places): precipitation, snowfall, wind gusts, weather code, temperature.
3. Place elevation, from the OSM `ele` tag or the Open-Meteo elevation API, cached on the `place` row.

**Step 1: classify alerts.** Map the alert’s event or headline text to a hazard with a data-driven table in `risk_rules.yaml` (keywords such as landslide, hail, snow, avalanche, blizzard, flood, thunderstorm). Inspect real responses first and save them under `data/fixtures/`; anything unmatched becomes `other`. Map CAP severity to a level: Minor 1, Moderate 2, Severe 3, Extreme 3.

**Step 2: derive forecast hazards.** Apply these starting thresholds from `risk_rules.yaml`; they are tunable defaults, not official criteria.

| Hazard | Rule | Level |
| --- | --- | --- |
| `heavy_rain` / `landslide` | Rain ≥ 64.5 mm in 24 h (IMD’s heavy-rain class); landslide only where elevation ≥ 500 m | 1 |
| `landslide` | Rain ≥ 115.6 mm in 24 h (IMD’s very-heavy class) at elevation ≥ 500 m | 2 |
| `snow_blockage` | Snowfall ≥ 10 cm in 24 h at elevation ≥ 2,000 m | 2 |
| `blizzard` | Snowfall ≥ 5 cm/h or gusts ≥ 60 km/h with snowfall, at elevation ≥ 2,000 m | 3 |
| `hail` | WMO weather code 96 or 99 in the hour | 2 |

**Step 3: merge.** Write one `hazard_state` row per hazard, district or polygon, and validity window. When an alert and a forecast give the same hazard for the same area, keep the higher level and record both sources in `reasons`.

**Step 4: evaluate a place at a time.** `risk_at(place, t)` takes the maximum level among hazards whose window covers `t` and whose terrain gate passes. Level 3 means blocked, level 2 means caution, level 0 or 1 means open. Evaluate with the planned arrival time, not “now”, so tomorrow’s stop is judged on tomorrow’s forecast.

**Step 5: stabilise.** A place moves from blocked to caution, or from caution to open, only after two consecutive polls agree. Escalations apply immediately. This stops the plan from flip-flopping.

**Step 6: emit changes.** Diff the new `hazard_state` against the old one, find the `place_id`s whose `risk_at` changed within any active itinerary’s time window, and publish a `RiskChanged(place_ids, reasons)` event to the replanner.

**Routing impact.** Turn every level-3 polygon into an avoid area for the routing call. For level-2 areas, multiply the travel time of any route leg that crosses them by 1.5 and add the reason to the leg. Provide `POST /overrides` so a user or operator can force a place or an area to blocked or open.

## OpenStreetMap integration

OSM supplies places, road geometry and routing. Seed the demo regions ahead of time so the live demo never depends on a public OSM server being fast.

**Shared client rules.** Build one `OsmHttpClient` that every OSM-related call uses:

- Send `User-Agent: <APP_USER_AGENT>` on every request, with the app name and a contact email.
- Enforce a per-host rate limiter: Nominatim at most 1 request/s, Overpass one query per 2 s, public OSRM at most 1 request/s.
- Cache every response in SQLite (`place`, `route_cache`) and check the cache before any network call.
- Back off exponentially on 429, 502, 503 and 504; stop after 3 tries and fall back.
- Never geocode in a loop or on a schedule. Nominatim’s policy strongly discourages periodic and bulk geocoding, and it says code generated by LLMs must follow the policy.

**1. Geocoding.** Use the Open-Meteo geocoding API for place-name search. Use Nominatim only for rare reverse lookups, behind the cache and rate limiter.

**2. Points of interest (Overpass).** Seed each demo region with `scripts/seed_region.py`, which splits the region into tiles and queries them one at a time. Store results in `place`, record `region_fetched_at`, and refresh weekly or on demand. In the query below, replace {{bbox}} with the tile’s south,west,north,east values.

```text
[out:json][timeout:60];
(
  nwr["tourism"~"^(attraction|viewpoint|museum|zoo|theme_park|gallery)$"]["name"]({{bbox}});
  nwr["historic"~"^(fort|castle|monument|ruins|archaeological_site|memorial)$"]["name"]({{bbox}});
  nwr["natural"~"^(peak|waterfall|hot_spring|beach|cave_entrance)$"]["name"]({{bbox}});
  nwr["leisure"~"^(park|nature_reserve)$"]["name"]({{bbox}});
  nwr["amenity"="place_of_worship"]["name"]["wikidata"]({{bbox}});
);
out center tags;
```

Post-process the results:

- Drop nameless objects, and dedupe on normalised name within 50 m.
- Set `base_score` from the tag class, plus a bonus for `wikidata`, `wikipedia`, `website` or `opening_hours`.
- Copy `ele` into `elevation_m`; otherwise look it up once and cache it.
- Default `visit_minutes` by category (viewpoint 30, fort 90, museum 90, temple 45, trek start 180) and let user lists override it.
- Parse `opening_hours` with a library such as `opening_hours` or `humanized_opening_hours`; if it fails, assume 09:00 to 18:00.

**3. Routing.** Run Valhalla in Docker on the EC2 instance, built from the smallest Geofabrik extract that covers the demo states. Call `/sources_to_targets` for the travel-time matrix and `/route` for the final legs, passing level-3 polygons as `exclude_polygons`. If Valhalla is down, fall back to public OSRM for development with `alternatives=true`, check each route’s geometry against blocked polygons with Shapely, and as a last resort estimate time as straight-line distance × 1.4 at 30 km/h, flagged “estimated” in the response.

**4. Road tags.** OSM rarely holds live closures. Honour `access=no` through the router, and read `seasonal=winter` or `winter_road` only as a hint that raises a leg’s risk level by one in snow months. Real closures come from alerts, forecasts and manual overrides.

**5. OpenTripMap (optional).** Add `poi_opentripmap.py` behind `PoiProvider`, calling its radius or bounding-box list and then the place details by `xid`. Write `scripts/otm_coverage.py` to count results around five hill towns in the demo states; enable the provider only if it adds places that Overpass lacks.

**6. Map tiles and attribution.** The UI shows OSM tiles through Leaflet with the “© OpenStreetMap contributors” credit visible. The public tile server is for light use; if the demo draws traffic, switch the tile URL in config to a provider that allows it.

## Itinerary optimizer and live re-planning

The planner picks the most valuable set of places that fit the traveler’s time, in a feasible order, with every stop safe at its arrival time. The replanner repairs that plan when risk changes, changing as little as possible.

**Inputs** to `POST /itineraries`: base location, start and end datetimes, daily window (default 09:00 to 19:00), interests, pace (relaxed, normal, packed), must-visit place ids, and a maximum daily driving time.

**Planning pipeline**

1. **Candidates.** Select places within a driving-time bound of the base (use a Valhalla isochrone, or straight-line distance as a cheap prefilter). Drop places that are `blocked` at any time they could be visited. Score each as `base_score × interest_match × status_factor`, with status factor 1.0 for open and 0.5 for caution. Keep the top 50.
2. **Matrix.** Request one travel-time matrix for the base plus candidates and cache it. Inflate the time of any leg crossing a level-2 area by 1.5.
3. **Model.** Build an OR-Tools routing model with one vehicle per day, all starting and ending at the base.
   - Time dimension: travel time plus `visit_minutes` at each stop, with each vehicle’s horizon set to the daily window.
   - Opening hours, nights and any risk window of level 2 or 3 become forbidden intervals on the place’s time variable, so the solver can only schedule it outside them.
   - Every candidate is optional: add a disjunction with drop penalty `int(score × 1000)`. Must-visit places get a very large penalty.
   - Cost is travel seconds. Use `PATH_CHEAPEST_ARC` for the first solution, guided local search, and a 5 to 10 s limit.
4. **Fallback.** If the solver returns nothing in time, use greedy insertion by value per added minute, then 2-opt.
5. **Output.** Ordered stops with arrival and departure times, route geometry per leg, a risk status per stop, and a `not_included` list with reasons such as “landslide warning level 3, 14:00 to 20:00”.

**Re-planning triggers**

- A `RiskChanged` event from the risk engine, which includes a forecast change inside the next 24 hours.
- A manual override.
- A traveler progress update (`POST /itineraries/{id}/progress` with position and time).
- A user pressing “re-plan”.

**Re-planning procedure**

1. Find affected itineraries: any remaining stop in the changed `place_id` set, or any remaining leg whose geometry intersects a changed level-3 polygon (Shapely STRtree).
2. Freeze completed stops, the current stop, and the next stop if it starts within `freeze_minutes` (default 45).
3. Run the repair ladder on the remaining stops, stopping at the first rung that gives a safe, feasible plan:

| Rung | Action | Cost |
| --- | --- | --- |
| 1. Swap | Replace each affected stop with the best open place of the same category that fits the gap and adds little detour | Milliseconds |
| 2. Resequence | Re-solve the order of the remaining stops without changing the set | Under 2 s |
| 3. Re-solve | Full solve for the remaining horizon; give previous stops a 20% higher drop penalty so the solver keeps them | 5 to 10 s |
| 4. No safe plan | Return the best partial plan and a message to hold position or shelter | None |

4. Accept a plan only if no stop is blocked at its arrival time.
5. Save `version + 1`, write an `itinerary_event` with before, after and reason, and push an SSE message `plan_updated` with a human-readable reason, for example “Swapped Kedarnath view for Tungnath: red landslide alert, 14:00 to 20:00”.

**Controls.** Debounce events per itinerary for 30 s, and allow at most one re-plan per 5 minutes unless a stop has just become blocked. Run the replanner in a background worker so API requests stay fast.

## REST API and basic UI

Expose JSON endpoints with Pydantic response models so FastAPI’s `/docs` page doubles as the API reference. Protect `/simulate` and `/admin/*` with an `ADMIN_TOKEN` header; leave the rest open for the demo.

| Method and path | Purpose |
| --- | --- |
| `GET /health` | Version, last alert poll time, last weather poll time, provider status |
| `GET /geocode?q=` | Place-name search through the Open-Meteo geocoder |
| `GET /places?bbox=&category=&min_score=` | Places in a box, each with its current `status` |
| `POST /user-lists` and `POST /user-lists/{id}/items` | Create a user-defined attraction list and add places with priority and visit time |
| `POST /itineraries` | Plan a trip; returns the plan with stops, legs, risk annotations and `not_included` |
| `GET /itineraries/{id}` | Current plan and its `version` |
| `POST /itineraries/{id}/replan` | Force a re-plan |
| `POST /itineraries/{id}/progress` | Report position and time so the plan can freeze visited stops |
| `GET /itineraries/{id}/events` | Audit trail of plan changes with reasons |
| `GET /itineraries/{id}/stream` | Server-Sent Events: `plan_updated`, `risk_changed`, `no_safe_plan` |
| `GET /risk/districts?state=&at=` | GeoJSON of districts with the highest level and hazard list |
| `GET /risk/places?bbox=&at=` | Status and reasons for places at a given time |
| `POST /overrides` | Force a place or polygon to blocked or open, with expiry |
| `POST /simulate` | `MOCK_MODE` only: inject `{district, hazard, level, valid_from, valid_to}` into the risk pipeline |
| `POST /admin/poll` | Run the alert and weather pollers now |

**UI (static files in `web/`, served by FastAPI or from S3).** Build a single page with a Leaflet map, with no framework and no build step.

- **Left panel:** trip form (base place search, dates, interests, pace), a “Plan trip” button, then the day-by-day stop list with arrival times and a status chip on each stop.
- **Map:** OSM tiles, district polygons shaded by risk level (green, yellow, orange, red), stop markers numbered and coloured by status, route polylines per day, and a legend.
- **Live updates:** open an `EventSource` on `/itineraries/{id}/stream`; on `plan_updated` redraw the plan, highlight added and removed stops, and show a banner with the reason.
- **History drawer:** list `itinerary_event` rows so a viewer can see why the plan changed.
- **Demo panel:** shown only when `/health` reports `MOCK_MODE`. A district dropdown, hazard dropdown, level and a “Fire alert” button that calls `/simulate`.
- **Footer:** the three attributions listed under Data sources, plus the line “Risk estimates are advisory and not a road-closure status”.

## AWS deployment

Deploy to a single EC2 instance. It runs the poller, the optimizer and a self-hosted router in one place with no cold starts. Use the Lambda path only if the team already knows it, because it needs extra adapters.

| Concern | Path A: one EC2 (recommended) | Path B: Lambda + CloudFront |
| --- | --- | --- |
| Backend | FastAPI container, one Uvicorn worker | FastAPI wrapped with Mangum in a Lambda container image behind API Gateway |
| Frontend | Served by the app, or S3 + CloudFront | S3 + CloudFront, with `/api/*` routed to the API |
| State | SQLite on the EBS volume | DynamoDB through a `Repository` adapter (extra work) |
| Scheduled polling | APScheduler inside the app | EventBridge Scheduler every 5 min, invoking a poller Lambda |
| Routing | Valhalla in Docker on the same host | No self-hosting; needs a hosted router or a small EC2 anyway |
| Live updates | SSE | Poll `GET /itineraries/{id}` every 10 s |
| Extra effort | Low | High |

### Path A: single EC2

1. Launch Ubuntu LTS with 8 GB RAM to start (resize after the Valhalla tiles are built) and a 30 GB gp3 EBS volume. Attach an Elastic IP so the address survives restarts.
2. Security group: allow 80 and 443 from anywhere, and 22 only from the team’s IP. Keep Valhalla and the app on the internal Docker network only.
3. Write `docker-compose.yml` with three services: `app` (FastAPI, exactly one worker, because the scheduler and SSE state live in the process), `valhalla` (a community Valhalla image with tiles on a mounted volume), and `proxy` (Caddy or nginx).
4. Mount `/opt/tourism/data` from the EBS volume for the SQLite file and the Valhalla tiles. Snapshot the volume before the demo.
5. `deploy/user_data.sh` installs Docker, clones the repo, and runs `docker compose up -d --build`. Updates are `git pull && docker compose up -d --build`.
6. Secrets: store keys in SSM Parameter Store under `/tourism/*`, give the instance role `ssm:GetParameter` on that path, and write them to a `chmod 600` env file at boot. A `.env` file on the host is acceptable for a hackathon.
7. HTTPS: with a domain, let Caddy issue a certificate. Without one, put a CloudFront distribution in front of the instance. For SSE through CloudFront, disable caching for `/itineraries/*/stream`, send a keep-alive comment every 15 s, and if the stream still drops, switch the UI to 10-second polling.
8. Add a `/health` check and watch `docker compose logs`; install the CloudWatch agent only if time allows.

### Path B: Lambda + CloudFront

1. S3 private bucket with the `web/` files, served through CloudFront with origin access control.
2. One CloudFront behavior sends `/api/*` to an API Gateway HTTP API that invokes the backend Lambda.
3. Build the Lambda as a container image because OR-Tools and Shapely make a zip package large. Give it at least 2 GB of memory and a 30 s timeout for planning.
4. Create DynamoDB tables for the entities in the data model, and implement `DynamoRepository` next to the SQLite one.
5. EventBridge Scheduler triggers the poller Lambda; when `hazard_state` changes it sends a message through SQS to the replanner Lambda.
6. Point `VALHALLA_URL` at a router that is not on Lambda.
7. Outbound IPs vary on Lambda, so shared per-IP limits (India Disaster Alerts API at 100 requests per 15 min) can be hit by other users of the same address range. Keep caching and backoff on.

## Build order for the coding agent

Build the milestones in order and do not start one until the previous acceptance check passes. Each milestone should end in a commit.

| Milestone | Build | Acceptance check |
| --- | --- | --- |
| M0 Scaffold | Repo layout, config, SQLite models, `/health`, Dockerfile, CI running `pytest` | `/health` returns 200 locally and in Docker; `pytest` passes |
| M1 Providers | Alert, weather, Overpass, geocoder clients behind interfaces; `MOCK_MODE` replaying `data/fixtures/` | Each provider returns normalised models from fixtures with no network; a `scripts/smoke_live.py` run succeeds against each live service |
| M2 Risk engine | District polygons and alias matching, `risk_rules.yaml`, `risk_at`, hysteresis, diff and `RiskChanged` events | Unit test per hazard rule; the saved alert fixture yields the expected `hazard_state`; unmatched district names are logged and counted |
| M3 Places | `seed_region.py`, dedupe, scoring, user-list import, elevation | At least 200 places for the demo region; every place has `district_code` and `base_score` |
| M4 Routing | Valhalla in Compose, matrix and route calls, `exclude_polygons`, OSRM and estimate fallbacks | A route crossing a level-3 polygon either detours or reports infeasible; fallback results are marked “estimated” |
| M5 Planner | Candidate selection, OR-Tools model with optional nodes and forbidden intervals, greedy fallback | A 3-day plan for a hill-town base returns in under 10 s with no stop blocked at arrival |
| M6 Replanner | Event bus, repair ladder, versioning, audit events, SSE | `POST /simulate` on a district containing a remaining stop produces a new plan version within 10 s, with a reason, frozen stops unchanged; repeated events within 30 s cause one re-plan |
| M7 UI | Map, form, plan list, risk overlay, banner, history drawer, demo panel | The scripted demo works in a browser: plan, fire an alert, watch the plan change |
| M8 Deploy | EC2 with Compose, Elastic IP, HTTPS or CloudFront | Public URL runs the demo; the stack comes back after an instance reboot |
| M9 Hardening | Attribution, rate-limit logging, README, demo script | README lets a new person run it in under 15 minutes |

**Working rules for the agent**

- Tests never call live services; use fixtures and `respx`. Live calls live only in `scripts/smoke_live.py` and the seed scripts.
- Every outbound HTTP call goes through the shared client with rate limiting, caching and the `User-Agent` header.
- Keep thresholds, keyword maps and default visit times in YAML under `data/`, not in code.
- Log each risk decision with its inputs so a plan change can be explained.
- When a requirement is unclear or an API response differs from this plan, record it in `NOTES.md` and choose the simplest option that keeps the demo working.

## Risks, open questions and sources

| Risk | Mitigation |
| --- | --- |
| The alerts mirror is a third-party service, not an official channel, and shares one 100 requests per 15 min limit per IP | Poll every 5 min, cache, keep `MOCK_MODE` replay, and keep the `AlertProvider` interface so direct SACHET feeds or IMD can replace it |
| Open-Meteo has no native 15-minute data for India | Present near-term data as hourly, and never call it live nowcasting in the UI |
| Open-Meteo’s free tier is non-commercial only | Fine for a hackathon; a commercial plan or another provider is needed if this becomes a product |
| Hazard thresholds are heuristic and unvalidated | Keep them in YAML, show the reasons, and let users override; do not present results as official |
| Alert district names may not match the district file | Maintain an alias table, log every unmatched name, and fall back to the alert polygon |
| OSM public servers are volunteer-run and rate-limited | Seed ahead of the demo, cache everything, self-host Valhalla |
| OpenTripMap may add little in India, and its free limit is quoted inconsistently | Run the coverage script before depending on it |
| Valhalla tile build may need more memory or time than planned | Choose the smallest regional extract and build tiles before the hackathon day |
| Plans may look safe while a road is actually closed | Show the advisory line, support manual overrides, and never claim a route is open |

**Open questions for the team**

- Which one or two regions will the demo cover (for example Uttarakhand and Himachal Pradesh)? Seeding and tile building depend on it.
- Is the traveler always in a car? The plan assumes driving; trekking or public transport would need other cost models.
- Is a domain name available for HTTPS, or should CloudFront provide the address?
- Does the team prefer Python? The plan assumes it because of OR-Tools.

**Sources** (pages read through search excerpts, except the alerts API docs, which were opened in full)

- [India Disaster Alerts API documentation](https://india-disaster-alerts-api.vercel.app/docs)
- [Open-Meteo terms of use](https://open-meteo.com/en/terms) and [Open-Meteo home](https://open-meteo.com/)
- [Nominatim usage policy](https://operations.osmfoundation.org/policies/nominatim/)
- [OpenTripMap pricing](https://dev.opentripmap.org/price)
- [IMD API reference](https://api.imd.gov.in/public/api_reference.html) and [IMD APIs page](https://mausam.imd.gov.in/responsive/apis.php), for a later switch back to IMD data
