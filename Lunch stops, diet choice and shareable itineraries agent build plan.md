# Lunch stops, diet choice and shareable itineraries: agent build plan

Dec 19, 2026 · @Dabberr

## Overview

This plan adds three features to Sheikah Slate on the `ui-redesign` branch: a lunch stop with a veg / non-veg choice and a snack fallback, a way to swap that lunch restaurant after the trip is planned, and a share link that lets others view an itinerary but never edit it.

- **What changes:** a new `eatery` data set and seed script, a meal picker that runs after the plan is solved, two new API fields (`diet` in, `meals` out), a few new endpoints, and UI for diet, the lunch card, restaurant change and sharing.
- **What does not change:** the OR-Tools model in `app/planner/optimizer.py`, the risk engine, routing, and the existing columns of every table. The daily lunch slot already exists (`data/time_rules.yaml`: starts 12:00 to 14:00, 60 minutes); this work fills it with a restaurant.
- **Rules that still apply (`AGENTS.md`):** write tests first from this spec and never edit them once merged, add at least two mutants per new behaviour to `scripts/mutation_check.py`, keep thresholds in YAML under `data/`, and send every outbound OSM call through `app/providers/http.py`. Shared files (`app/models.py`, `app/auth_db.py`, `app/api/schemas.py`) change in their own small PRs.
- **Deadline:** the hackathon form closes Sunday 20 December at midnight IST. The task list below has a cut line.

## What the repo already does, and the decisions that follow

The repo already has the pieces this feature needs (a lunch slot, accounts, ownership, SSE, versioned itineraries), so the plan extends them instead of adding new machinery. Read these findings first; the agent should confirm each in the code before relying on it.

| Finding (file) | Decision |
| --- | --- |
| A lunch slot is reserved per day and the optimizer warns “Lunch break could not fit on day N” (`data/time_rules.yaml`, `optimizer.py`, `replanner.py`). Nothing picks a restaurant, handles diet, or suggests snacks. | Add meals as a step after the solve in a new `app/planner/meals.py`. The solver is not touched. |
| Restaurants are not in `/geocode` (Open-Meteo) or in the seeded places. | New `eatery` table and `scripts/seed_eateries.py`, kept out of `place` so restaurants never become sightseeing candidates or appear in `/places`. |
| Ownership lives in a separate auth DB: table `itinerary_owner` in `app/auth_db.py`. `authorize_itinerary_access` guards GET, progress, replan, events and the SSE stream. A trip with an owner row is visible only to its owner or an admin; a trip with no owner row is open to everyone. | Reuse it unchanged for creator-only editing. Add a separate read-only path for share links. |
| Trips planned while signed out get no owner row (`record_itinerary_owner` skips them), IDs are sequential integers, and `REQUIRE_AUTH` defaults to false. | Sharing requires an owner. Trips created signed out cannot be shared. |
| The frontend has no router and the server serves `web/index.html` at `/` only (`app/main.py`). | Share links use `/?share=<token>`; no new server route for pages. |
| The replanner re-solves and rewrites stops whenever `RiskChanged` fires. | Meals are recomputed after every re-plan, and a manual restaurant choice is kept unless it becomes unsafe or too far. |
| `Base.metadata.create_all` creates new tables automatically; `app/db.py` also has an ADD COLUMN helper. The request config is stored as JSON in `itinerary.routing_metadata` (that is where `transport_mode` is read from in `itinerary_response`). | Use new tables only. Store `diet` in `routing_metadata` the same way as `transport_mode`. |

**Decisions**

- **Diet values:** `any` (default), `veg`, `non_veg`. OSM tags `diet:vegetarian` as `only`, `yes` or `no`, and many Indian restaurants are untagged. So `veg` excludes places tagged `no`, ranks tagged `only` and `yes` first, and shows untagged ones as “veg options unverified”. `non_veg` excludes places tagged `only`. The UI never claims a place is certainly veg unless it is tagged `only`.
- **Meals are annotations, not schedule changes.** The lunch slot is already blocked for sightseeing, so picking a restaurant never moves a stop.
- **Share token:** `secrets.token_urlsafe(24)`, stored as given so the owner can copy the link again. It grants only the three read-only `/shared/*` routes and is never accepted anywhere else, so it cannot edit anything.

## Part 1: lunch restaurant, diet option and snack advice

After the plan is solved, the app picks one lunch restaurant per day near where the traveler is at lunchtime, filtered by diet, and advises carrying snacks when no lunch is realistic.

### Restaurant data

- **Model `Eatery`** (new table, `app/models.py`): `id`, `source` (`osm` or `user`), `osm_id`, `name`, `amenity` (`restaurant`, `cafe`, `fast_food`), `cuisine`, `diet_veg` (`only`, `yes`, `no`, `unknown`), `lat`, `lon`, `district_code`, `opening_hours`, `base_score`.
- **Seed script `scripts/seed_eateries.py`:** copy the tiling and 2-second Overpass spacing from `scripts/seed_region.py` (read it first). Query `nwr["amenity"~"^(restaurant|cafe|fast_food)$"]["name"]` per tile with `out center tags`. Read `diet:vegetarian` and `cuisine` from the tags, dedupe on normalised name within 50 m, compute `district_code` by point-in-polygon, default `opening_hours` to 09:00-21:00 when missing or unparseable. Write `data/seed/eateries_<date>.json` and commit it, because public Overpass mirrors are unstable.
- **Demo file `data/demo_eateries.json`:** about 20 hand-checked eateries around Dehradun, Mussoorie, Shimla, Nainital and Rishikesh, so tests and `MOCK_MODE` do not depend on the full seed.
- **Loader `seed_eateries_from_file(session, path)`:** idempotent, modelled on `seed_places_from_file` in `app/api/places.py`.

### Rules file `data/meal_rules.yaml`

All numbers below are starting values to tune, not requirements:

- `search_radius_km: 5` from the lunch anchor stop
- `manual_max_distance_km: 15` for a restaurant the traveler picks themselves
- `alternatives: 2`
- `default_opening_hours: "09:00-21:00"`
- `snack_message` and `water_message` text templates (keeps wording out of code)

The lunch window itself keeps coming from the `lunch` block in `data/time_rules.yaml`.

### Meal picker `app/planner/meals.py`

For each day of the solved plan:

1. Work out the lunch window with the same logic the optimizer uses. If the optimizer reported that lunch could not fit that day, skip to snack advice.
2. Pick the anchor: the stop that ends last before the lunch window ends, or the base if the day has no such stop.
3. Candidates are eateries within `search_radius_km` of the anchor that are open at the lunch start (reuse `app/planner/hours.py`), not `blocked` at that time (`risk_at` for the eatery’s district), and allowed by the diet rules above.
4. Rank by diet match (tagged before unverified), then distance to the anchor, then `base_score`; ties break on `id` so identical input gives an identical result.
5. Store the top result plus up to `alternatives` runners-up in a new `itinerary_meal` table: `itinerary_id`, `day_index`, `eatery_id` (nullable), `source` (`auto` or `manual`), `diet_match` (`tagged`, `unverified`, `n/a`), `alternatives` (JSON list of eatery ids), `snack_needed`, `snack_reason`.

### Snack and water advice

`snack_needed` is true, with a plain-language reason, when any of these holds for the day:

- no eatery matches within the radius,
- the lunch slot could not fit,
- every candidate is closed or blocked at lunch time.

The advice text says to carry water and dry snacks and names the reason (for example “no veg restaurant found within 5 km of Chopta”). It is also shown, as a short reminder, on days that do have a restaurant, because the restaurant is a suggestion rather than a booking.

### API changes (shared file `app/api/schemas.py`, own PR)

- `ItineraryCreate.diet: Literal["any", "veg", "non_veg"] = "any"`.
- `ItineraryOut.meals: list[MealOut]` where `MealOut` has `day_index`, `lunch_start`, `lunch_end`, `eatery` (or null), `alternatives`, `diet`, `diet_match`, `source`, `snack_needed`, `snack_reason`. Existing fields stay as they are.
- `GET /eateries?lat=&lon=&radius_km=&diet=&q=` returns eateries sorted by distance, with a name search over the local table. It is public and read-only, and feeds the change-restaurant panel in Part 2.

### UI

- `frontend/src/components/TripForm.jsx`: a diet choice (Any / Veg / Non-veg) in step 4 next to Interests, passed to `createItinerary`.
- `frontend/src/components/PlanView.jsx`: a lunch card in each day’s stop list, placed by time, showing the restaurant, its distance, a “veg options unverified” label where relevant, and the snack tip. Days with no restaurant show the snack tip as the card.

## Part 2: change the lunch restaurant after planning

The trip owner can replace any day’s lunch restaurant after the itinerary exists, from a “Change restaurant” action on the lunch card, and that choice survives re-plans.

### Endpoint

`PUT /itineraries/{id}/meals/{day_index}` with one of three bodies:

- `{"eatery_id": 42}` pick a restaurant from the list.
- `{"custom_eatery": {"name": "...", "lat": 0.0, "lon": 0.0}}` add a restaurant that is not in OSM. It creates an `eatery` row with `source = "user"`, the same way `POST /places/custom` works, so a missing restaurant never blocks the traveler.
- `{"eatery_id": null}` go back to the automatic pick.

Behaviour:

- **Who:** the owner or an admin only. Use the same ownership check as the other mutating routes and require a signed-in user; a recipient of a share link gets 401 or 403 and nothing changes.
- **Validation:** 404 for an unknown itinerary or eatery. 422 if the restaurant is farther than `manual_max_distance_km` from the day’s anchor, or is `blocked` by risk at lunch time; the detail message names the reason. 409 if that day’s lunch slot has already ended (use the injected clock from `app/timeutil.py`, not the real one).
- **Effect:** set the meal row to `source = "manual"` with the chosen `eatery_id`, increment `itinerary.version` by exactly 1, and write an `itinerary_event` with trigger `meal_change`, before and after snapshots, and a reason such as “Lunch on day 2 changed to X”. Publish `plan_updated` over SSE the same way the replanner does, so open pages refresh.
- **Revert:** `eatery_id: null` sets the row back to `source = "auto"` and re-runs the picker for that day.

### Keeping the choice across re-plans

The replanner (`app/planner/replanner.py`) must run the meal picker after every re-plan and apply this rule per day:

- If the meal is `manual` and its eatery is still within `manual_max_distance_km` of the new anchor and not blocked at lunch time, keep it unchanged.
- Otherwise switch that day to `auto`, pick a new restaurant, and add the reason to the audit event (for example “Your chosen restaurant X is blocked by a landslide warning; switched to Y”).
- A day with `snack_needed` after the re-plan keeps the snack advice.

### UI

- The lunch card shows “Change restaurant” for the owner only. It opens a panel with the two runners-up, a search box backed by `GET /eateries`, and an “Add my own” form (name plus a point picked on the map or typed coordinates).
- Also add a collapsible “Meals (advanced)” section under the plan that lists each day’s lunch with the same change control. The existing “Advanced” section in \`TripForm.jsx\` is only shown before planning, so it cannot hold this.
- After a successful change the page shows the new lunch and a banner with the reason; a 422 or 409 shows the server’s message beside the panel.

## Part 3: shareable itinerary, editable only by its creator

The owner creates a share link; anyone with the link, signed in or not, sees a live, read-only copy of the trip, and only the owner (or an admin) can change it.

### The guarantee, in one rule

A share token is accepted by exactly three GET routes under `/shared/` and by nothing else. It is never passed to `authorize_itinerary_access`. Every route that changes anything requires a signed-in owner or admin, so a recipient has no code path that edits.

| Route | Who can call it | Changes data? |
| --- | --- | --- |
| `POST /itineraries/{id}/share`, `GET /itineraries/{id}/share`, `DELETE /itineraries/{id}/share` | Signed-in owner or admin | Yes (create, read, revoke link) |
| `POST /itineraries/{id}/progress`, `POST /itineraries/{id}/replan`, `PUT /itineraries/{id}/meals/{day_index}` | Signed-in owner or admin | Yes |
| `GET /shared/{token}`, `GET /shared/{token}/events`, `GET /shared/{token}/stream` | Anyone with the token | No |

### Data (shared file `app/auth_db.py`, own PR)

New table `itinerary_share` in the auth database, next to `itinerary_owner`: `token` (primary key), `itinerary_id` (indexed), `created_by` (user id), `created_at`, `expires_at` (nullable), `revoked` (boolean). One active link per itinerary: creating again returns the existing active link; regenerating revokes the old token and issues a new one.

### Endpoints

- **`POST /itineraries/{id}/share`:** requires a signed-in user who owns the trip (or an admin). If the trip has no owner row, return 403 with “trips created while signed out can’t be shared; sign in and plan again”. Returns `token`, `path` (`/?share=<token>`), `created_at`, `expires_at`.
- **`GET /itineraries/{id}/share`:** the current active link, or 404.
- **`DELETE /itineraries/{id}/share`:** revoke. The old link stops working immediately.
- **`GET /shared/{token}`:** no authentication. Returns `SharedItineraryOut`, an explicit whitelist model rather than `ItineraryOut` with fields removed: itinerary id, dates, stops, legs, risk status, `not_included`, `meals`, `version`, `transport_mode`, and `read_only: true`. It contains no email, user id, owner id or internal metadata. Unknown, revoked and expired tokens all return the same 404 so a caller learns nothing. Send `Cache-Control: no-store`.
- **`GET /shared/{token}/events`:** the same audit trail as `/itineraries/{id}/events`, read-only.
- **`GET /shared/{token}/stream`:** reuse the generator in `app/api/stream.py` with the itinerary id resolved from the token, so recipients see re-plans and risk changes live. Automatic re-plans still run on a shared trip; they are the system’s changes, not a recipient’s.

### UI

- **Owner view:** a “Share” button on the itinerary page. It calls the endpoint, shows the full link (`window.location.origin` plus `path`) with Copy and Revoke buttons. If the trip has no owner, the button explains that sign-in is needed.
- **Recipient view:** when `?share=` is in the URL, `frontend/src/App.jsx` skips the login gate, fetches `/shared/{token}`, and renders `PlanView` with a `readOnly` prop. In read-only mode hide Plan, Re-plan, progress, Change restaurant and Share. Show a banner: “Shared itinerary, view only”. Keep the live stream and the footer attributions.
- **Privacy:** add `<meta name="referrer" content="no-referrer">` to the shared page so the token is not leaked in referrer headers.

## Tasks for the agent

Work top to bottom; each task is one session and ends in a commit with `uv run pytest`, `uv run ruff check .` and `uv run python scripts/mutation_check.py` all passing. For every task, open the `tests:` PR first (written from this document, not from the code), merge it, then do the implementation PR. A and B follow the earlier split (A: data, auth and infrastructure; B: planner and UI); swap the letters freely.

- [ ] **T1. Shared models and schemas (A).** Add `Eatery` and `ItineraryMeal` to `app/models.py`, `ItineraryShare` to `app/auth_db.py`, and the schema stubs to `app/api/schemas.py` (`diet` on `ItineraryCreate`, `MealOut`, `meals` on `ItineraryOut`, `SharedItineraryOut`). One small PR per shared file. *Done when:* the app starts, the new tables exist after startup, no existing column or response field changed, and the current test suite still passes.
- [ ] **T2. Eatery data (A).** `data/meal_rules.yaml`, `data/demo_eateries.json` (about 20 hand-checked), `seed_eateries_from_file`, `scripts/seed_eateries.py`, `GET /eateries`. Do the demo file first and the full Overpass seed last. *Done when:* the demo file loads twice without duplicates, every row has a `district_code`, and `/eateries` returns the exact expected set for a given point, radius and diet.
- [ ] **T3. Meal picker and planning integration (B, needs T1 and T2).** `app/planner/meals.py`, called after the solve in `app/planner/service.py`; fill `meals` in `itinerary_response`; store `diet` in `routing_metadata`. *Done when:* a 2-day Dehradun trip with `diet=veg` returns one open, unblocked, diet-compatible restaurant per day within the radius, and removing all nearby eateries produces the snack advice with a reason.
- [ ] **T4. Replanner keeps meals (B, needs T3).** Re-run the picker after every re-plan; keep a `manual` choice only while valid; record the reason in the audit event. *Done when:* `POST /simulate` on the chosen restaurant’s district produces a new version with a different restaurant and a reason, and a still-valid manual choice is unchanged.
- [ ] **T5. Change-restaurant endpoint (B, needs T3 and T4).** `PUT /itineraries/{id}/meals/{day_index}` with the validation, versioning, audit event and SSE push from Part 2. *Done when:* an owner’s change bumps `version` by exactly 1 and writes a `meal_change` event, and invalid or foreign requests change nothing.
- [ ] **T6. Sharing backend (A, needs T1).** Share endpoints, `/shared/*` routes, the `SharedItineraryOut` whitelist, token lookup that treats unknown, revoked and expired the same. *Done when:* the tests in the next section pass, in particular that a token never works on any mutating route.
- [ ] **T7. UI: diet and lunch card (B, needs T3).** Diet choice in `TripForm.jsx`, lunch card and snack tip in `PlanView.jsx`. *Done when:* planning with each diet shows the matching card or tip in the browser, with “veg options unverified” where relevant.
- [ ] **T8. UI: change panel, share button, read-only view (B, needs T5 and T6).** Change-restaurant panel, Share button with Copy and Revoke, and `?share=` mode with the login gate skipped and every edit control hidden. *Done when:* opening a share link in a private window shows the trip with no edit controls and live updates.
- [ ] **T9. End to end and docs (both).** In mock mode: plan with `diet=veg`, share the trip, open the share view, change lunch as the owner, fire `POST /simulate` on that restaurant’s district, and confirm the owner and the shared view both show the new version. Add this to the demo script in `README.md` and record decisions under “A notes” and “B notes” in `NOTES.md`.

**Cut line.** If time runs short on Saturday night, ship in this order: T1, T2 (demo file only), T3, T7, T6, the share part of T8, then T5 and the change panel, then T4. For T4 the minimum is re-running the automatic picker after a re-plan. Drop first: the full Overpass eatery seed (use the demo file), share-link expiry, the custom-restaurant option and the extra “Meals (advanced)” section.

## Tests and mutants

These tests are written first, from this document, and are frozen once merged: if code and test disagree, change the code. Read thresholds (radius, distances, lunch window) from `data/meal_rules.yaml` and `data/time_rules.yaml` and test at the value, just below and just above it. Assert exact values and exact sets, use fixed datetimes and an injected clock, and keep each test to one behaviour named `test_<unit>_<condition>_<expected>`. New fixtures get new dated names.

| Test | What it checks | Bug it must catch | Task |
| --- | --- | --- | --- |
| Diet filter | `veg` drops eateries tagged `no` and ranks `only` and `yes` before `unknown`; `non_veg` drops `only`; `any` keeps all | Filter inverted, or unknown eateries dropped | T3 |
| Radius boundary | An eatery exactly at the radius is chosen, one just beyond is not | `<=` changed to `<` | T3 |
| Opening hours | An eatery that opens after the lunch start is not chosen; one open at that minute is | Opening hours ignored | T3 |
| Risk gate | An eatery in a district `blocked` at lunch time is never chosen | Risk ignored | T3 |
| Determinism and tie-break | Same input twice gives the same pick; equal distances resolve by `id`; a second call leaves exactly one meal row per day | Random order, stale or duplicate rows | T3 |
| Snack triggers | Each of the three triggers sets `snack_needed` with the matching reason token; a normal day sets it false | One trigger missing | T3 |
| Bad input | Unknown `diet` gives 422; an empty eatery table gives `eatery: null` plus snack advice with no exception; an eatery with no `district_code` is handled | Crash or silent pass | T3 |
| Replanner and meals | A valid manual choice survives a re-plan; an invalid one reverts to `auto` with the reason in the audit event; `version` rises exactly once | Manual choice overwritten, or reason lost | T4 |
| Change restaurant | Owner change: `version` +1, one `meal_change` event, SSE `plan_updated`. Too far or blocked: 422. Lunch already over: 409. `null` reverts to auto. Custom eatery is saved with `source = "user"` | Missing validation or event | T5 |
| Share lifecycle | Create returns a token; creating again returns the same one; regenerate revokes the old; revoked, expired and unknown tokens return identical 404s; a trip with no owner gives 403; a signed-in non-owner gives 403 | Revoked link still served, or ownerless trip shared | T6 |
| Token cannot edit | A valid token sent as a header, cookie or query value to progress, replan, meals PUT and share routes is rejected, and `version` and the event table are unchanged | Token accepted by `authorize_itinerary_access` | T6 |
| Recipient cannot edit | An anonymous caller and a different signed-in user get 401 and 403 on every mutating route of a shared trip; the owner and an admin succeed | Recipient write path | T6 |
| Shared payload | `GET /shared/{token}` returns exactly the whitelisted key set and no email, user id or owner id | Field leak | T6 |
| Shared stream | A re-plan produces `plan_updated` on `/shared/{token}/stream`, keep-alives arrive, and a revoked token gets 404 | Silent stream | T6 |
| End to end | Mock mode: plan with `diet=veg`, share, owner changes lunch, `/simulate` on that district, both views show the new version | Pieces pass alone but not together | T9 |

**Mutants to add to `scripts/mutation_check.py`** (at least two per behaviour; all must be killed):

- diet filter inverted; unknown-diet eateries dropped for `veg`
- radius comparison `<=` changed to `<`; radius read from the wrong key
- opening-hours check removed; blocked-risk check removed
- snack flag not set when the lunch slot could not fit; reason string emptied
- manual meal overwritten by the replanner; `version` incremented twice on a change
- ownership check skipped on `PUT /meals`; share token accepted by `authorize_itinerary_access`
- revoked token still resolves; `SharedItineraryOut` includes the owner id

Coverage stays at or above the repo floor (90% branch on `app/risk` and `app/planner`), and does not replace the mutation gate.

## Risks and open questions

The biggest risk is data quality: restaurant and diet information from OpenStreetMap will be incomplete in hill areas, so the UI must say “suggestion” and “unverified” rather than promise a meal.

| Risk | Mitigation |
| --- | --- |
| `diet:vegetarian` is sparsely tagged, so veg results are partly guesses. | Rank tagged places first, label the rest “veg options unverified”, never call an untagged place veg. |
| Remote stops may have no eatery nearby, and `opening_hours` is often missing. | The snack and water advice is the designed fallback; missing hours default to 09:00-21:00 from `data/meal_rules.yaml`. |
| Trips planned while signed out have no owner and sequential IDs, so anyone can edit them by guessing the number. | They cannot be shared. Consider setting `REQUIRE_AUTH=true` for the deployed demo so every trip has an owner. |
| A share link in a URL can leak through browser history or referrer headers. | `no-referrer` meta tag on the shared page, revocable links, 192-bit random tokens, `Cache-Control: no-store`. |
| The token is stored in plain text so the owner can copy the link again. | Acceptable because it grants read-only access only; if that is not acceptable, store a hash and show the link once. |
| Public Overpass mirrors are unreliable. | Commit the seeded eateries and the demo file under `data/`. |
| Time: this adds three features on Saturday afternoon with a Sunday midnight deadline. | Follow the cut line in the task list. |

**Open questions**

- Should the shared view show the owner’s name, or stay anonymous? The plan assumes anonymous.
- Should share links expire by default? The plan assumes no expiry, with manual revoke.
- Should a recipient be able to copy a shared trip into their own account? The plan treats that as out of scope.
- Should the demo turn on `REQUIRE_AUTH`, so that every trip is shareable?
- Is `5 km` a sensible lunch search radius for hill roads, or should it be a driving-time limit? The plan uses straight-line distance because it needs no routing call.
