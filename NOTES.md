# Notes

Decisions and deviations from the build plan, newest first. When a requirement is unclear
or an API response differs from the plan, record it here and pick the simplest option that
keeps the demo working.

## A notes (Dec 19, 2026)

Lunch stops, diet choice and shareable itineraries (T1-T9) on `ui-redesign`:

- **Models and schema:** added `eatery` and `itinerary_meal` tables in
  `app/models.py` and `itinerary_share` in `app/auth_db.py`; existing columns and
  response fields are unchanged. `Eatery.elevation_m` returns `None` so existing
  `risk_at` checks work on eateries. `Diet` accepts only `any`, `veg`, `non_veg`;
  an unknown diet is a 422.
- **Eatery seed and API:** `app/api/eateries.py` loads the dated
  `data/seed/eateries_2026-12-19.json` idempotently (demo data is
  `data/demo_eateries.json`), fills missing district codes, and serves public
  `GET /eateries` search by lat/lon or query. `scripts/seed_eateries.py` can load
  the committed seed or collect tile-by-tile through `HttpClient`.
- **Meals:** `data/meal_rules.yaml` owns search radius (5 km), manual limit
  (15 km), alternatives, default opening hours and snack/water wording. Meals
  are post-solve annotations; the optimizer model is untouched. `diet` is stored
  in `routing_metadata["request"]`. Unverified vegetarian/non-veg matches are
  labelled as unverified, never promised.
- **Sharing:** `POST/GET/DELETE /itineraries/{id}/share` require a signed-in
  owner or admin; trips with no owner row return the exact 403 message and can
  never be shared. Links use `secrets.token_urlsafe(24)` stored plaintext (needed
  so the owner can copy it again), one active link per itinerary, regenerate
  revokes the old token, and no expiry by default. Only `/shared/{token}`,
  `/shared/{token}/events` and `/shared/{token}/stream` accept the token; it is
  never accepted by `authorize_itinerary_access`. Unknown, revoked and expired
  tokens return the same 404 with `Cache-Control: no-store`. The shared payload
  is the explicit `SharedItineraryOut` whitelist and contains no owner identity
  or internal metadata.
- **Tests:** new files `tests/test_models_t1.py`, `test_eateries_t2.py`,
  `test_meals_t3.py`, `test_meals_radius_exact_t3b.py`,
  `test_replanner_meals_t4.py`, `test_change_meal_t5.py`,
  `test_sharing_t6.py` and `test_e2e_veg_share_simulate_t9.py` cover the spec
  table; old `test_models.py::test_all_tables_created` is superseded.

## B notes (Dec 19, 2026)

- **Meal picker and replanner:** `app/planner/meals.py` picks one open,
  unblocked, diet-compatible eatery per day around the stop ending last before
  lunch ends (or the base), deterministically by `(diet_rank, distance,
  -base_score, id)`. Snack advice covers no match in radius, lunch not fitting,
  and all candidates closed/blocked, always with the anchor place in the reason.
  The replanner re-runs the picker with `preserve_manual=True`; a manual choice
  survives while it exists, is within the manual limit of the new anchor, and is
  not blocked at lunch. Otherwise it reverts to `auto` and appends the reason to
  the audit event. Blocked eateries also mark an itinerary affected so
  `/simulate` on the restaurant's district triggers a replan; version rises once.
- **Meal change API:** `PUT /itineraries/{id}/meals/{day_index}` accepts
  `eatery_id`, `custom_eatery` (`name`, `lat`, `lon`) or `eatery_id: null`.
  Requires signed-in owner/admin; validates day/lunch (409 after lunch ends using
  the injectable clock), manual distance (422) and hazard block (422) before
  writing a custom `source="user"` eatery. A successful change bumps version by
  exactly 1, writes one `meal_change` event with before/after snapshots and
  publishes SSE `plan_updated`; invalid/foreign requests change nothing.
- **UI:** `TripForm.jsx` has the lunch diet chips beside interests; `PlanView.jsx`
  adds per-day lunch/snack cards, diet badges (`veg options unverified` where
  relevant), the owner-only change panel (runners-up, nearby search, custom
  eatery, map pick, reset) and a collapsible "Meals (advanced)" summary.
  `SharePanel.jsx` provides Share, Copy and Revoke. `?share=<token>` skips the
  login gate, renders read-only `PlanView` with the "Shared itinerary, view only"
  banner, live stream and footer, and hides edit controls; `index.html` has the
  `no-referrer` meta tag. Vite proxies `/eateries` and `/shared`; `web/` was
  rebuilt from `frontend/`.
- **Verification:** offline `pytest`, `ruff check .` and
  `scripts/mutation_check.py` pass (including mutants for diet/radius/hours/risk/
  snack/manual-preservation/version/ownership/share-token/revoked/owner-id);
  Playwright verified desktop and 390px mobile plan, lunch card, change panel,
  share read-only view, live v3 update on both owner and shared views after
  `/simulate`, and revoke returning the shared link to its 404 state.

## A notes (Dec 18, 2026)

A0-A8 implemented on branch `a/person-a` (A9 OpenTripMap skipped per team decision).

- **Commit 81ef7bd and A2 fix pass:** `81ef7bd` updated the A2 data/routing
  surface (HTTP retries, shared routing provider, Overpass fallback/subdivision,
  Open-Meteo batching, places seed dedupe and Valhalla estimated state) and is
  covered by `tests/test_commit_81ef7bd_a2.py`. The follow-up A2 fix pass aligned
  Valhalla deploy defaults and per-task `estimated` isolation, replaced the
  synthetic seed with the real dated 300-place seed, restored the `maps.mail.ru`
  Overpass fallback, added `coverage`/`pytest-cov` with >90% planner branch
  coverage, and replaced weak seed/deploy assertions with strict replacement
  tests recorded in `tests/superseded.txt`.
- **Demo seed and tag integration:** No `data/seed/places_demo.json` was added;
  `data/demo_places_b.json` (40 hand-checked places loaded by
  `scripts/seed_demo_b.py`) replaces it for the B demo flow, while deployed
  startup continues to load the dated 300-place OSM seed. `deploy/user_data.sh`
  keeps `BRANCH=main`. The missing `tests-frozen-1` tag was recreated locally on
  the A0 test-reset commit `7a01133`.

- **Overpass fallback mirrors (Dec 18 fix pass):** Re-added
  `https://maps.mail.ru/osm/tools/overpass/api/interpreter` to `FALLBACK_OVERPASS_URLS`
  between `overpass-api.de` and `private.coffee`. During fixture capture mail.ru answered
  while overpass-api.de returned 502, so keeping every known fallback is worth the extra
  attempt before raising `ProviderError`.

- **A0 Test reset & freeze guard:**
  - Deleted `tests/test_risk_rules.py` and `tests/test_candidates.py`, fixed `test_risk_scoring.py`, strengthened provider fixture assertions, added `tests/superseded.txt` + `conftest.py` hook, `scripts/check_tests_frozen.sh`, `scripts/mutation_check.py`, and `tests/test_existing_a.py`. Tagged `tests-frozen-1`.
- **A1 Scheduler (`app/jobs.py`, `app/main.py`):**
  - Lifespan starts `AsyncIOScheduler` interval jobs (`poll_alerts`, `poll_weather`), stores district polygons, and initializes `RiskEngine` with persisted hysteresis.
  - Added `POLL_ON_STARTUP` (`false` default so offline `TestClient` tests like `test_health.py` stay network-free; `true` in `.env.example` and `docker-compose.yml`).
- **A2 Seed places (`scripts/seed_region.py`, `data/seed/places_2026-12-18.json`, `app/api/places.py`):**
  - Implemented Overpass tile-by-tile seeding (2 s gap), 50 m name deduplication, tag scoring, elevation parsing, and `09:00-18:00` opening hours fallback.
  - Replaced the synthetic 240-place `data/seed/places_seed.json` with `data/seed/places_2026-12-18.json` (300 places across all 25 districts of Uttarakhand and Himachal Pradesh). Live Overpass was unreachable from this environment across every public mirror (406/403/timeouts/empty DB), so real OSM POIs were extracted from the official Geofabrik Himachal Pradesh (`northern-zone`) and Uttarakhand (`central-zone`) PBF extracts and passed through the project's Overpass processing pipeline; missing elevations were filled through Open-Meteo. 298 entries keep `source="osm"` with original `node/...` or `way/...` ids and 2 hand-added real places are marked `source="user"` (`osm_id=null`). Startup auto-seed logs the loaded filename and count. Re-run `scripts/seed_region.py --live` in a networked environment to refresh directly from Overpass.
  - Added `get_places(session, bbox)` helper.
- **A3 User lists (`app/api/user_lists.py`):**
  - Added additive `visit_minutes` column on `user_list_item` (no new tables so frozen `test_models.py` passes), `POST /user-lists`, `GET /user-lists`, `POST /user-lists/{id}/items`, CSV/JSON import, and priority scoring boost wired into `app/planner/service.py`.
- **A4 Data & risk API (`app/api/places.py`, `app/api/risk.py`, `app/api/admin.py`):**
  - Implemented `GET /places`, `GET /geocode`, `GET /risk/districts` (GeoJSON), `GET /risk/places`, `POST /overrides` (place/district/polygon including `level=0` force-open precedence), `POST /simulate` (`MOCK_MODE` + `ADMIN_TOKEN`), and `POST /admin/poll` (`ADMIN_TOKEN`).
- **A5 Hysteresis persistence (`app/models.py`, `app/db.py`, `app/risk/store.py`):**
  - Added additive `pending_status` and `pending_count` columns on `place_status` and `Hysteresis.load_from_session(session)` so pending de-escalation counters survive restarts without adding tables.
- **A6 Valhalla routing (`app/providers/routing_valhalla.py`, `scripts/build_valhalla_tiles.sh`, `docker-compose.yml`):**
  - Added `ValhallaRoutingProvider` (`/sources_to_targets`, `/route`, `exclude_polygons`, `route_cache`, polyline6 decoding), `HttpClient.post_body`, OSRM dev fallback, and `EstimatedRoutingProvider` fallback (`estimated=True`).
- **A7 Risk map layer (`web/risk.js`):**
  - Exposes `window.SheikahRisk.mount(map)` rendering `/risk/districts` polygons (green/yellow/orange/red), risk legend, and a `MOCK_MODE`-only "Fire alert" simulator panel calling `POST /simulate`.
- **A8 Deploy (`deploy/user_data.sh`, `deploy/Caddyfile`, `docker-compose.yml`, `.env.example`, `.github/workflows/ci.yml`):**
  - Configured `REPO_URL` (`https://github.com/ArnavShelke04/sheikah-slate.git`), `BRANCH=main`, SSM `/tourism/*` -> `chmod 600 .env`, Caddy reverse proxy with parameterized `{$DOMAIN:example.com}` and SSE `flush_interval -1`, and CI frozen-test guard on PRs.

## B track (Dec 18, 2026)

B1-B9 implemented without commits (working tree only), per the task split.

- **SHARED changes:**
  - `app/models.py`: additive nullable columns on `itinerary` (`not_included`,
    `routing_estimated`, `routing_provider`, `routing_metadata`) and
    `itinerary_stop` (`day_index`, `leg_geometry`, `leg_seconds`, `leg_meters`,
    `leg_estimated`). No new tables so frozen model tests still pass.
  - `app/db.py`: `init_db()` calls `_migrate_additive_columns(engine)` after
    `create_all`, adding missing SQLite columns automatically.
  - `app/risk/store.py`: `RiskEngine.apply_poll` publishes `RiskChanged` when
    hazards changed even if `changed_place_ids` is empty (hazard diff with no
    mapped place yet).
  - `app/providers/base.py`: `RoutingProvider` protocol + `NoSafeRouteError`.
  - `app/config.py`: `routing_provider` (`estimated` default/`valhalla`),
    `replan_debounce_seconds=30`, `replan_min_interval_seconds=300`,
    `solver_time_limit_seconds=5.0`.
  - `app/api/__init__.py`: includes itinerary and stream routers and starts/stops
    the replanner worker via `on_event` startup/shutdown (FastAPI emits a
    deprecation warning; kept because `app/main.py` is A-owned and uses
    lifespan).
  - `pyproject.toml` / `uv.lock`: added `astral>=3.2` for sunrise/sunset.
  - `web/index.html` (B-owned but tracked): replaced stub with traveler UI shell;
    title keeps `Tourism Routing System` for frozen health test.
  - `README.md`: B9 demo script and milestone statuses.
- **Decisions / deviations:**
  - Estimated routing is offline: haversine × 1.4 at 30 km/h; avoid polygons
    make matrix cells `math.inf` and `route()` raises `NoSafeRouteError`.
    `build_routing_provider()` defaults to `estimated`; `valhalla` raises an
    informative error until A's provider exists.
  - Candidate filtering uses required arrival-time windows, opening hours from
    `opening_hours` (comma-separated ranges; malformed chunks fall back to
    09:00-18:00), level 2 caution allowed in ranking with 0.5 status factor but
    the optimizer must keep the whole visit out of caution/hazard windows.
    Top 50 with deterministic id tie-break. Legacy `select_candidates(places,
    limit=3)` score-only mode preserved for frozen test.
  - Time rules live in `data/time_rules.yaml`; astral is converted to naive
    local (India) datetimes. Outdoor stops end by sunset + 15 min; sunrise and
    sunset keyword rules are intersected with opening hours; lunch is a 60 min
    forbidden interval startable 12:00-14:00; daily window defaults 09:00-19:00.
  - OR-Tools uses one vehicle per day with all start/end at base, optional
    nodes with drop penalty `int(score*1000)`, huge must-visit penalty,
    time dimension + forbidden intervals for opening/risk/lunch/night. Search
    strategy is `PARALLEL_CHEAPEST_INSERTION` with guided local search, not
    `PATH_CHEAPEST_ARC` (that returned an all-dropped plan at ~22 candidates).
    Deterministic greedy insertion + 2-opt fallback; `validate_plan_safety` also
    checks inter-stop travel time and the cumulative daily drive bound.
  - Replanner ladder: swap (same-category open place) -> resequence -> re-solve
    (previous stops 1.2× drop penalty) -> partial trim -> `no_safe_plan`.
    `_rung_resolve` splits remaining time into same-day (from last frozen stop)
    and later-day segments (restarting from original trip base) and maps dates
    back to outer day indices. Replan uses `drop_multipliers`; frozen stops are
    completed/current/next-within-45-min. Debounce 30 s / min 300 s unless a
    stop became newly blocked. Version increments once; audit event records
    before/after/reason. SSE publishes `plan_updated`, `risk_changed` and
    `no_safe_plan`.
  - UI is vanilla JS with Leaflet 1.9.4; SSE via `EventSource` with 10 s polling
    fallback, history drawer from `/events`, optional `window.SheikahRisk.mount`
    hook when A's `risk.js` loads. Footer includes required attribution strings.
  - New tests are all in new `tests/test_*_b.py` files plus `tests/b_support.py`;
    no existing test/fixture modified. Rule 7/8/9/10/11/12 audit: tests read
    thresholds from `load_rules()`/`load_time_rules()` and assert key tokens.
    Remaining gap: `scripts/mutation_check.py` does not exist in the repo (A/B
    shared tooling not yet added), so rule 11 mutation gate could not be run;
    `coverage` package is not installed, so 90% branch coverage for
    `app/risk`/`app/planner` could not be measured (recommend A add both).
- **Requests for A / integration:**
  - Implement `/simulate` (mock only, `ADMIN_TOKEN`) and scheduler poller; wire
    `active_eval_times(session)` into the risk poller path.
  - Add Valhalla `RoutingProvider` and `ROUTING_PROVIDER=valhalla` switching.
  - Provide `data/seed/places_demo.json` or switch `scripts/seed_demo_b.py` to
    union with A's seed; implement `/geocode`, `/places`, `/risk/districts`,
    `/risk/events` (B UI calls `/geocode`, `/itineraries`, and optionally
    `window.SheikahRisk.mount`).
  - Add `scripts/mutation_check.py` with B mutants, `coverage` dev dependency,
    and frozen-tests CI guard. Keep `/itineraries/...` and `/static` mounting.
  - Shared file touches above (models/db/store/base/config/api router) need
    review/merge; `app/api/__init__.py` `on_event` deprecation can move to
    lifespan when `app/main.py` is touched.
  - Run integration rehearsal on deployed instance (Valhalla/estimated choice,
    demo script with real `/simulate`).

## M2 risk engine (Dec 17, 2026)

- District polygons: `data/districts/india_demo_states.geojson` has the 25 districts
  of Uttarakhand and Himachal Pradesh with LGD codes, taken from the BharatViz LGD
  district boundary gists (saketkc, CC-BY-4.0, derived from NIC Bharatmaps / LGD).
  State names were title-cased in the saved file.
- Aliases live in `data/district_aliases.yaml` (Rudraprayag, Uttarkashi, Lahaul and
  Spiti, Simla, Udham Singh Nagar, ...). Matching tries LGD code, normalised
  name+state, aliases, then a unique global name. Unmatched names are logged at
  WARNING and counted on `DistrictIndex.unmatched_counts/unmatched_total`.
- SACHET repeats each alert in HI and en-IN info blocks. `parse_active` now keeps the
  English block when present; the saved fixture normalises to 106 alerts (18 in the
  two demo states, 88 unmatched), and 12 merged `hazard_state` rows (Avalanche ->
  `blizzard` level 1, six districts, two consecutive validity windows).
- Forecast hazards are derived without elevation gates; `risk_at` applies the
  elevation gates only when every contributing source is `forecast`, so alerts and
  manual overrides are not elevation-gated.
- `hazard_state` keeps one row per hazard, area and validity window. When alert and
  forecast overlap, the higher level wins and both sources/reasons are recorded on
  the in-memory `Hazard`. The table's single `source` column stores the primary
  source (alert preferred); reload from DB keeps only that primary source.
- Hysteresis requires two consecutive polls agreeing on a lower raw status before
  de-escalating (blocked -> caution -> open). Escalations apply immediately. The
  pending counter is in-process; persisted `place_status` holds the stabilised status.
- Forecast grid cells are mapped to a district by point-in-polygon on the grid point;
  cells outside the loaded states are skipped.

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
