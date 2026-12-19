# Sheikah Slate: task split for two people

Dec 17, 2026 · @Dabberr

The `proto-start` branch has the scaffold, all providers and the risk engine done and tested (milestones M0 to M2); everything the traveler sees, the router, the planner and the deployment are still to build. Split the remaining work into a data and infrastructure track (Person A) and a planner and UI track (Person B), joined by four agreed interfaces.

## Where the repo stands

I cloned `proto-start` (one commit, `dce449d`) and ran it: 39 tests pass and `ruff` is clean. The code is about 3,600 lines of Python.

| Milestone | State | What is there and what is missing |
| --- | --- | --- |
| M0 Scaffold | Done | FastAPI app, env settings, SQLite in WAL mode, SQLAlchemy models for every table in the plan, Dockerfile, compose file, CI |
| M1 Providers | Done, one gap | Alerts, Open-Meteo, Overpass and geocoder clients with fixtures, caching, rate limiting and retries. **The scheduler is not started**: `main.py` never runs APScheduler, so nothing polls and `/health` poll times stay empty. OpenTripMap is not built (optional) |
| M2 Risk engine | Done | District matching for 25 districts in Uttarakhand and Himachal Pradesh, hazard rules from YAML, hysteresis, diffing, and `RiskEngine.apply_poll`, which publishes `RiskChanged`. It only emits events when given places and evaluation times, and the hysteresis counters live in memory |
| M3 Places | Not started | No `seed_region.py`, no user lists endpoints; `candidates.py` is a stub that sorts by score |
| M4 Routing | Not started | `RoutingProvider` protocol exists with no implementation; no Valhalla in compose |
| M5 to M7 | Not started | Only `/health` is routed; `web/index.html` is a placeholder page |
| M8 Deploy | Partial | Dockerfile, compose and `user_data.sh` exist, but `REPO_URL` is a placeholder and there is no proxy or HTTPS |

**Findings that shape the split**

- The demo region is effectively decided: the district file covers only Uttarakhand and Himachal Pradesh, so seeding and Valhalla tiles should target those two states.
- Overpass mirrors were unstable when the fixtures were recorded, and the default is now a mail.ru mirror. Seed places early and commit the result under `data/` so the demo works offline.
- Mock mode replays a single Dehradun fixture for every query, so a demo in mock mode needs seeded places and the `/simulate` endpoint, not the fixtures alone.
- CI runs on pushes to `main` and on pull requests, but the work currently lives on `proto-start`. Agree which branch is the integration branch.

## How the work is split

Person A owns everything that gets data into the system and onto AWS. Person B owns everything built on top of it: planning, re-planning and the traveler’s screen. Swap the letters as you like; the split is by directory so two opencode sessions rarely touch the same file.

| Area | Owner | Files they own |
| --- | --- | --- |
| Scheduler and pollers | A | `app/main.py` (lifespan), new `app/jobs.py` |
| Places, user lists, seed data | A | `scripts/seed_region.py`, `data/seed/`, `app/api/places.py`, `app/api/user_lists.py` |
| Risk API, overrides, simulator | A | `app/api/risk.py`, `app/api/admin.py`, `app/risk/` fixes |
| Valhalla routing | A | `app/providers/routing_valhalla.py`, `docker-compose.yml`, `deploy/` |
| Risk map layer and demo panel | A | `web/risk.js` |
| Planner and OR-Tools model | B | `app/planner/` |
| Itinerary API, persistence, audit events | B | `app/api/itineraries.py` |
| Replanner and SSE stream | B | `app/planner/replanner.py`, `app/api/stream.py` |
| Traveler UI | B | `web/index.html`, `web/app.js`, `web/style.css` |
| Shared, change by small pull request | Both | `app/models.py`, `app/providers/base.py`, `app/config.py`, `README.md` |

**Four interfaces to agree in the first joint session**

| Interface | Producer | Consumer | Contract |
| --- | --- | --- | --- |
| Places and status | A | B | `Place` rows with `district_code`, `elevation_m`, `base_score`, plus `place_status`; B reads them through a helper `get_places(session, bbox)` that A writes |
| Routing | A (Valhalla), B (estimated fallback) | B | The existing `RoutingProvider` protocol: `matrix(points, avoid_polygons)` and `route(points, avoid_polygons)` |
| Evaluation times | B | A | `active_eval_times(session)` in `app/planner/active.py` returns each place’s planned arrival times; A’s poller passes it to `RiskEngine.apply_poll` so `RiskChanged` fires for planned stops |
| API schemas | Both | UI | Pydantic models in `app/api/schemas.py` for `/itineraries`, `/risk/districts`, `/places` and the SSE events `plan_updated`, `risk_changed`, `no_safe_plan` |

**Phases**

1. **Joint session (about an hour).** Write the interface types above as stubs and merge them, and agree the test policy below. A produces `data/seed/places_demo.json` with about 30 hand-checked places so B can plan before the full seed exists. B writes `EstimatedRoutingProvider` (straight-line distance × 1.4 at 30 km/h, flagged estimated) so B never waits for Valhalla.
2. **Parallel build.** A wires the scheduler, seeds places and builds the data endpoints. B builds candidates and the OR-Tools model on the demo places and the estimated router.
3. **Parallel build, second half.** A builds Valhalla and the risk overlay. B builds the itinerary API, the replanner, SSE and the traveler UI.
4. **Integration (together).** Swap the estimated router for Valhalla, run the scripted demo, deploy, rehearse, and fix the README (milestone M9).

**Critical path:** seeded places (A) and the OR-Tools model (B), then the replanner (B), then the UI. Valhalla is off the critical path because the estimated router stands in for it.

## Person A tasks: data, risk plumbing, routing, deploy

Work top to bottom, starting with task A0, the test reset and freeze described under Test policy. Each task is sized for one opencode session and ends in a commit with tests passing.

- [ ] **A1. Wire the scheduler.** In the app lifespan, start APScheduler jobs that call the alert and weather providers every `ALERT_POLL_SECONDS` and `WEATHER_POLL_SECONDS`, build hazards with `RiskEngine.build`, call `apply_poll`, and set `state.last_alert_poll` and `state.last_weather_poll`. Poll weather per coarse grid cell, not per place. Works in `MOCK_MODE`. *Done when:* `/health` shows poll times after startup and a test drives one poll from fixtures.
- [ ] **A2. Seed places (M3).** Write `scripts/seed_region.py`: tile Uttarakhand and Himachal Pradesh, query Overpass one tile at a time with a 2 s gap, dedupe on name within 50 m, set `base_score`, `district_code`, `elevation_m` and default `visit_minutes`, parse `opening_hours` with a 09:00 to 18:00 fallback. Commit the output under `data/seed/`. *Done when:* at least 200 places load and every one has a `district_code`.
- [ ] **A3. User lists.** Import a CSV or JSON file of chosen attractions into `user_list` and `user_list_item`, with priority and visit minutes, plus `POST /user-lists` and `POST /user-lists/{id}/items`. *Done when:* a listed place gets a higher score than an unlisted one in a test.
- [ ] **A4. Data endpoints.** Add `GET /places`, `GET /geocode`, `GET /risk/districts` (GeoJSON with highest level and hazards), `GET /risk/places`, `POST /overrides` (a manual hazard with expiry, fed into `risk_at`), `POST /simulate` (`MOCK_MODE` only) and `POST /admin/poll`. Protect the last two with `ADMIN_TOKEN`. *Done when:* firing `/simulate` for a district changes `/risk/places` and publishes `RiskChanged`.
- [ ] **A5. Persist hysteresis.** Today the pending counters live in process memory, so a restart resets them. Store them in the database, or document the reset in `NOTES.md` if time is short.
- [ ] **A6. Valhalla routing (M4).** Add a `valhalla` service to compose built from the smallest Geofabrik extract covering the two states, a tile-build script, and `ValhallaRoutingProvider` with `matrix`, `route` and `exclude_polygons`, plus `route_cache`. Fall back to public OSRM for development only. *Done when:* a route crossing a level-3 polygon detours or reports infeasible, and fallback results carry `estimated: true`.
- [ ] **A7. Risk map layer.** In `web/risk.js`, draw district polygons from `GET /risk/districts` on the Leaflet map, shaded green, yellow, orange and red, with a legend and a “Fire alert” demo panel that calls `/simulate`. Expose one function B’s `app.js` can call to mount it.
- [ ] **A8. Deploy (M8).** Fix `REPO_URL` and `BRANCH` in `deploy/user_data.sh`, add the proxy service to compose, attach an Elastic IP, keep keys in SSM or a `chmod 600` env file, and add a restart policy. Make CI run on the integration branch. *Done when:* the public URL serves the demo and survives an instance reboot.
- [ ] **A9. Optional: OpenTripMap.** Only if time remains: a `PoiProvider` behind a coverage script. Skip it if Overpass already gives enough places.

## Person B tasks: planner, replanner, itinerary API, UI

B starts on the demo places and the estimated router from the joint session, so none of this waits for A.

- [ ] **B1. Estimated router.** Implement `EstimatedRoutingProvider` against the `RoutingProvider` protocol: straight-line distance × 1.4 at 30 km/h, every leg flagged `estimated`, honouring `avoid_polygons` by dropping legs that cross them. Select the provider by config so Valhalla can replace it later.
- [ ] **B2. Candidates (M5).** Replace the stub in `app/planner/candidates.py`: filter by a driving-time bound, drop places blocked at any visitable time, score as `base_score × interest_match × status_factor` (open 1.0, caution 0.5), keep the top 50. *Done when:* tests cover each filter.
- [ ] **B3. OR-Tools model (M5).** One vehicle per day, all starting and ending at the base. Use a time dimension with travel time plus visit minutes, forbidden intervals for opening hours, nights and level 2 or 3 risk windows, optional nodes with drop penalty `int(score × 1000)`, very large penalties for must-visit places, `PATH_CHEAPEST_ARC` then guided local search with a 5 to 10 s limit, and a greedy-insertion plus 2-opt fallback. *Done when:* a 3-day plan for a hill-town base returns in under 10 s with no stop blocked at arrival, and `not_included` lists reasons.
- [ ] **B4. Itinerary API.** `POST /itineraries`, `GET /itineraries/{id}`, `POST /itineraries/{id}/progress` and `GET /itineraries/{id}/events`, persisting `itinerary`, `itinerary_stop` and `itinerary_event` with a `version` that increments on each change.
- [ ] **B5. Active evaluation times.** Write `active_eval_times(session)` in `app/planner/active.py` for A’s poller, so risk changes are checked at each remaining stop’s planned arrival time.
- [ ] **B6. Replanner (M6).** Subscribe to `RiskChanged` on the event bus. Find affected itineraries (a remaining stop in the changed set, or a leg crossing a changed level-3 polygon, using a Shapely STRtree). Freeze completed stops, the current stop and any stop starting within `FREEZE_MINUTES`. Run the ladder: swap a stop for the best same-category open place, then resequence, then re-solve with a 20% higher drop penalty on previous stops, then report no safe plan. Debounce events per itinerary for 30 s and allow one re-plan per 5 minutes unless a stop has just become blocked. *Done when:* `POST /simulate` on a stop’s district produces a new version within 10 s with a reason and frozen stops unchanged.
- [ ] **B7. SSE stream.** `GET /itineraries/{id}/stream` with `sse-starlette`, sending `plan_updated`, `risk_changed` and `no_safe_plan`, with a keep-alive comment every 15 s. Provide the 10-second polling fallback in the UI in case a proxy drops the stream.
- [ ] **B8. Traveler UI (M7).** In `web/index.html`, `app.js` and `style.css`: trip form with place search through `/geocode`, a “Plan trip” button, the day-by-day stop list with status chips, a Leaflet map with numbered stops and route lines, a banner and highlight on `plan_updated`, a history drawer from `/events`, and the existing footer attributions. Mount A’s `risk.js` layer.
- [ ] **B9. Demo script.** A written step-by-step demo in `README.md`: plan a trip, fire an alert, watch the plan change, open the history. Rehearse it with A on the deployed instance.

## Test policy: write once, never modify

A test that gets edited to fit the code proves nothing. The review of the current suite found that 25 of 48 deliberate bugs went unnoticed, so every test from here on follows these rules. Each merged test is frozen: when the code and a test disagree, the code changes.

**Rules**

1. **Write from the spec, not from the code.** Take expected values from this plan, the build plan and `data/risk_rules.yaml`. Never run the code and paste its output into an assertion.
2. **Tests first.** Open a `tests:` pull request for each task and merge it before the implementation pull request, so the tests fail first and then pass.
3. **Merged tests are frozen.** A pull request may add files under `tests/` and `data/fixtures/`. It may not modify, rename or delete an existing one. A CI guard enforces this (see below).
4. **Fixtures are frozen too.** Record a new fixture under a new, dated name; never overwrite one.
5. **A wrong test is superseded, not edited.** Add a corrected test in a new file, then append the old test’s id and the reason to `tests/superseded.txt`. `conftest.py` skips every id listed there. Both people approve that pull request.
6. **Assert behaviour around configured values.** Read thresholds from `load_rules()` and test at the value, just below and just above it (for example `heavy_rain_24h_mm` and a tiny step either side). Retuning the YAML then never forces a test edit.
7. **Be exact.** Assert exact values or exact sets. Do not use `len(x) > 0`, `>= 2` or “field exists” checks, and do not assert on log wording or full reason strings; assert on the key tokens (hazard name, level, window).
8. **One behaviour per test**, named `test_<unit>_<condition>_<expected>`, with a docstring that cites the rule it checks. No `if` or loops in the body.
9. **Every behaviour gets four kinds of case:** the normal case, each boundary (at, below, above), the bad input (`None`, empty, malformed, wrong length), and a second consecutive call that proves nothing stale is left behind.
10. **Offline and deterministic.** No network, no randomness, fixed datetimes, no real sleeping (inject a clock), and a fresh in-memory database per test so order never matters.
11. **Mutation gate.** Keep `scripts/mutation_check.py`, which breaks the source in small ways and runs the suite. Every listed mutant must be killed. Each new behaviour adds at least two mutants in the same pull request, and the summary line goes in the pull request description. Run it locally before merging; it takes about five minutes.
12. **Coverage is a floor.** Branch coverage of at least 90% on `app/risk` and `app/planner`. Meeting it never replaces rule 11.

**The frozen-tests guard.** Add `scripts/check_tests_frozen.sh` and run it in CI on pull requests (check out with `fetch-depth: 0`).

```bash
#!/usr/bin/env bash
# Fail if a PR modifies, deletes or renames an existing test or fixture.
set -euo pipefail
BASE="${1:-origin/main}"
bad=$(git diff --name-status --diff-filter=MDR "$BASE"...HEAD -- tests data/fixtures \
  | grep -v -E '^M[[:space:]]+tests/superseded\.txt$' || true)
removed=$(git diff "$BASE"...HEAD -- tests/superseded.txt | grep -E '^-[^-]' || true)
if [ -n "$bad" ] || [ -n "$removed" ]; then
  echo "Frozen test files changed:"; echo "$bad"; echo "$removed"; exit 1
fi
```

**The supersede hook** in `tests/conftest.py`, with one line per superseded test in `tests/superseded.txt` as `tests/test_x.py::test_y  # reason; replaced by tests/test_x_v2.py::test_z`:

```python
def pytest_collection_modifyitems(config, items):
    path = Path(__file__).parent / "superseded.txt"
    if not path.exists():
        return
    ids = {line.split("#")[0].strip() for line in path.read_text().splitlines()}
    ids.discard("")
    skip = pytest.mark.skip(reason="superseded; see tests/superseded.txt")
    for item in items:
        if item.nodeid in ids:
            item.add_marker(skip)
```

**Task A0: one-time reset, then freeze.** Before anything else merges, Person A opens one `tests-reset` pull request that is allowed to edit existing tests:

- Delete `test_risk_rules.py`, which only compares the YAML file to a copy of itself; keep its useful check (every alert keyword group names a known hazard) as a test that calls `load_rules()`.
- Delete `test_candidates.py`, which tests a stub that M5 replaces.
- Remove the meaningless assertion `"72.0" not in heavy[0].reasons[0]` and fix the test that asserts `caution` but is named `blocked_result`.
- Strengthen the weak `len(...) > 0` provider tests to exact assertions.
- Add the guard script, the supersede hook, `tests/superseded.txt` and `scripts/mutation_check.py` (I can supply the runner I used for the review).
- Add the required tests in the table below for code that already exists.

After it merges, tag the commit `tests-frozen-1`. From that point rule 3 applies to everything.

**Required tests.** Each row names the bug it must catch, taken from the mutation review. “Existing” means the code is already in the repo.

| Test | What it checks | Bug it must catch | Owner |
| --- | --- | --- | --- |
| `write_hazard_states` twice | Writing 3 hazards, then 1, leaves exactly 1 row | Old rows never cleared | A, existing |
| Hazard diff | Reports added, removed, raised, **lowered** and unchanged | Level decreases ignored | A, existing |
| `EventBus` | Delivers to every subscriber in order; unsubscribe stops delivery; a full queue drops the event with a warning and no exception | Bus delivers nothing | A, existing |
| Default request spacing | `DEFAULT_MIN_INTERVALS` has at least 1.0 s for Nominatim and OSRM and 2.0 s for Overpass hosts, and a default client enforces it with a fake clock | Spacing set near zero | A, existing |
| `build_hazards` end to end | Alert fixture plus one forecast point inside Dehradun and one outside the loaded states gives hazards only for the inside point, with no exception | Outside point crashes or leaks | A, existing |
| Threshold boundaries | For heavy rain, very heavy rain, 24 h snow, hourly snow and gusts: triggers at the configured value, not just below it | `>=` changed to `>` | A, existing |
| `risk_at` window | Active at `valid_from`, inactive at `valid_to`, one minute either side behaves correctly | Half-open window made closed | A, existing |
| Elevation gate | Forecast landslide, snow and blizzard do not apply when elevation is `None` or below the gate; alert hazards are never gated | Unknown elevation passes; alerts gated | A, existing |
| Retry rules | 429, 502, 503 and 504 retry up to 3 tries; 400 and 404 do not retry; failure raises `ProviderError` | 429 not retried | A, existing |
| Cache | Fresh entry served; expired entry refetched; different params use different keys | Cache never expires | A, existing |
| Parser edge cases | Null hourly values become 0; mismatched series length raises; wrong grid block count raises; alert payload without `success` raises; Overpass payload without `elements` raises; a way with `center` is parsed; `place_of_worship` maps to `temple`; nameless elements are skipped; multi-district alerts get unique suffixed ids | Each parser guard removed | A, existing |
| District matching | Same district name in two states resolves by state; an ambiguous name without a state is unmatched and counted | State ignored; ambiguity accepted | A, existing |
| `visit_minutes` | Each category default and the fallback | Default changed | A, existing |
| Scheduler job (A1) | One poll from fixtures writes hazards, updates `last_*_poll` and publishes `RiskChanged` for a planned stop | Poll runs but nothing downstream | A |
| Overrides and simulate (A4) | Both change `risk_at` and publish `RiskChanged`; `/simulate` is refused without the token | Override ignored | A |
| Candidates (B2) | Blocked places excluded, caution halves score, interest match raises score, limit of 50, deterministic order | Wrong filter or sort | B |
| Optimizer (B3) | No stop blocked at arrival; opening hours and daily window respected; must-visit kept; lowest score dropped first when over budget; identical input gives identical plan; infeasible case fills `not_included` with reasons | Constraint missing | B |
| Replanner (B6) | Affected itineraries found; frozen stops unchanged; ladder order is swap, resequence, re-solve, no safe plan; debounce and minimum interval with an injected clock; version increments exactly once; audit event holds the reason | Re-plan storm or lost reason | B |
| Itinerary API (B4, B7) | Invalid input gives 422; unknown id gives 404; progress freezes visited stops; SSE delivers `plan_updated` and keep-alives | Silent bad input | B |
| End to end | In mock mode: plan, `POST /simulate` on a stop’s district, new plan version with a reason | Pieces pass alone but not together | Both |

## Working with opencode and open questions

**Working agreement**

- Use short-lived branches named `a/<task>` and `b/<task>`, one per task, opened as pull requests into the integration branch. Merge only when CI is green, and rebase before starting the next task.
- Edit only the files you own in the table above. Change a shared file (`models.py`, `base.py`, `config.py`, `README.md`) in its own small pull request and tell the other person when it merges.
- Record decisions in `NOTES.md` under a heading for your own track (“A notes”, “B notes”) instead of adding at the top, which would conflict on every merge.
- Run `uv run pytest` and `uv run ruff check .` before every commit. Tests never call live services; live calls belong only in `scripts/smoke_live.py` and the seed script.
- Keep every task to about half a day. If a task grows, split it and update this doc. Write tests as the Test policy describes and never edit a merged test.
- Post a one-line message whenever an interface from the table changes, so the other person’s session does not work from a stale contract.

**Prompting opencode.** Commit an `AGENTS.md` at the repo root, since opencode reads it as project rules (check that your version does). Then paste a single task from this doc into each session. A starting `AGENTS.md`:

```markdown
# Rules for agents
- Read NOTES.md and "Tourism Routing System - Build Plan.md" before changing code.
- Python 3.12 via uv. Before each commit run `uv run pytest` and `uv run ruff check .`.
- Tests must not use the network. Use fixtures in data/fixtures and respx.
- Tests are write-once. Write them from the spec first, in their own PR. Never edit, rename or delete a merged test or fixture; fix the code instead, or supersede the test through tests/superseded.txt.
- Read thresholds from load_rules() in tests. Assert exact values, not len(x) > 0.
- Run scripts/mutation_check.py and add at least two mutants for each new behaviour.
- Every outbound OSM call goes through app/providers/http.py (User-Agent, rate limit, cache).
- Change only the files your task lists. Shared files need a separate small PR.
- Thresholds and keyword maps live in YAML under data/, not in code.
- Log each risk decision with its inputs. Record deviations in NOTES.md.
```

**Open questions for you two**

- What is the hackathon deadline? The phases above are ordered but not dated; with a date, each phase gets a cut-off and A9 and A5 are the first to drop.
- Which branch is the integration branch: `proto-start` or `main`?
- Who is A and who is B?
- Will Valhalla’s tile build fit on the instance you choose? Test it on a small extract first; if it does not fit, ship the demo on the estimated router and say so.
- Do you have a domain for HTTPS, or will CloudFront sit in front of the instance?
