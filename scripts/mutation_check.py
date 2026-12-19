"""Mutation gate runner for Sheikah Slate.

Applies small single-line source mutations in an isolated temporary copy of the
repository and verifies the test suite kills every mutant.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Mutant:
    name: str
    rel_path: str
    old: str
    new: str
    test_target: str = "tests"


MUTANTS: list[Mutant] = [
    Mutant(
        name="risk_store:write_hazard_states_skip_delete",
        rel_path="app/risk/store.py",
        old="    session.query(HazardState).delete()",
        new="    pass",
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="risk_store:diff_ignore_level_decrease",
        rel_path="app/risk/store.py",
        old="        elif previous.level != hazard.level:",
        new="        elif hazard.level > previous.level:",
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="events:publish_noop",
        rel_path="app/events.py",
        old="                queue.put_nowait(event)",
        new="                pass",
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="http:zero_nominatim_interval",
        rel_path="app/providers/http.py",
        old='    "nominatim.openstreetmap.org": 1.0,',
        new='    "nominatim.openstreetmap.org": 0.0,',
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="http:skip_429_retry",
        rel_path="app/providers/http.py",
        old="RETRY_STATUSES = {429, 502, 503, 504}",
        new="RETRY_STATUSES = {502, 503, 504}",
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="http:cache_never_expires",
        rel_path="app/providers/http.py",
        old="            if row.expires_at is not None and row.expires_at <= utcnow():",
        new="            if False:",
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="risk_scoring:heavy_rain_strict_gt",
        rel_path="app/risk/scoring.py",
        old="            if rain_24h >= heavy_rain:",
        new="            if rain_24h > heavy_rain:",
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="risk_scoring:very_heavy_rain_strict_gt",
        rel_path="app/risk/scoring.py",
        old="                if rain_24h >= very_heavy_rain:",
        new="                if rain_24h > very_heavy_rain:",
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="risk_scoring:snow_strict_gt",
        rel_path="app/risk/scoring.py",
        old="            if snow_24h >= snow_threshold:",
        new="            if snow_24h > snow_threshold:",
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="risk_scoring:risk_at_closed_end",
        rel_path="app/risk/scoring.py",
        old="        if hazard.level > 0\n        and hazard.valid_from <= t < hazard.valid_to",
        new="        if hazard.level > 0\n        and hazard.valid_from <= t <= hazard.valid_to",
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="risk_scoring:unknown_elevation_passes",
        rel_path="app/risk/scoring.py",
        old="    return elevation is not None and elevation >= minimum",
        new="    return elevation is None or elevation >= minimum",
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="risk_scoring:gate_alerts_too",
        rel_path="app/risk/scoring.py",
        old='    if not sources <= {"forecast"}:',
        new="    if False:",
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="alerts_sachet:skip_success_check",
        rel_path="app/providers/alerts_sachet.py",
        old='    if not isinstance(payload, dict) or not payload.get("success"):',
        new="    if not isinstance(payload, dict):",
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="overpass:skip_elements_check",
        rel_path="app/providers/osm_overpass.py",
        old='    if "elements" not in payload:',
        new="    if False:",
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="overpass:temple_becomes_attraction",
        rel_path="app/providers/osm_overpass.py",
        old='        return "temple"',
        new='        return "attraction"',
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="districts:accept_ambiguous_name",
        rel_path="app/risk/districts.py",
        old="            if len(global_matches) == 1:",
        new="            if len(global_matches) >= 1:",
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="rules:visit_minutes_fallback_changed",
        rel_path="app/risk/rules.py",
        old='        return int(defaults.get(category, defaults.get("default", 60)))',
        new='        return int(defaults.get(category, 999))',
        test_target="tests/test_existing_a.py",
    ),
    Mutant(
        name="jobs:skip_active_eval_times",
        rel_path="app/jobs.py",
        old="            eval_times = active_eval_times(session, now=now)",
        new="            eval_times = {}",
        test_target="tests/test_jobs_a1.py",
    ),
    Mutant(
        name="jobs:skip_alert_poll_timestamp",
        rel_path="app/jobs.py",
        old="        self.state.last_alert_poll = now\n        self.state.last_weather_poll = now",
        new="        self.state.last_weather_poll = now",
        test_target="tests/test_jobs_a1.py",
    ),
    Mutant(
        name="hysteresis:drop_pending_count_load",
        rel_path="app/risk/store.py",
        old="                pending_count=int(row.pending_count or 0),",
        new="                pending_count=0,",
        test_target="tests/test_hysteresis_persist_a5.py",
    ),
    Mutant(
        name="hysteresis:drop_pending_status_persist",
        rel_path="app/risk/store.py",
        old="                    pending_status=entry.pending if entry else None,",
        new="                    pending_status=None,",
        test_target="tests/test_hysteresis_persist_a5.py",
    ),
    Mutant(
        name="seed:disable_50m_dedupe",
        rel_path="scripts/seed_region.py",
        old=(
            "            if _haversine_meters(existing.lat, existing.lon, poi.lat, poi.lon)"
            " <= radius_m:"
        ),
        new="            if False:",
        test_target="tests/test_seed_a2.py",
    ),
    Mutant(
        name="seed:skip_two_second_tile_gap",
        rel_path="scripts/seed_region.py",
        old="        if idx > 0:\n            await sleep_fn(OVERPASS_TILE_GAP_SECONDS)",
        new="        if False:\n            await sleep_fn(OVERPASS_TILE_GAP_SECONDS)",
        test_target="tests/test_seed_strict_a2.py",
    ),
    Mutant(
        name="user_lists:skip_score_boost",
        rel_path="app/api/user_lists.py",
        old="    return round(float(base_score or 0.0) * (1.5 + 0.25 * max(0, priority)) + 2.0, 4)",
        new="    return float(base_score or 0.0)",
        test_target="tests/test_user_lists_a3.py",
    ),
    Mutant(
        name="user_lists:drop_visit_minutes_override",
        rel_path="app/api/user_lists.py",
        old=(
            "                    visit_override if visit_override is not None"
            " else place.visit_minutes"
        ),
        new="                    place.visit_minutes",
        test_target="tests/test_user_lists_a3.py",
    ),
    Mutant(
        name="admin:skip_token_check",
        rel_path="app/api/admin.py",
        old="    if expected and supplied and hmac.compare_digest(supplied, expected):",
        new="    if False:",
        test_target="tests/test_data_api_a4.py",
    ),
    Mutant(
        name="risk:override_level_zero_ignored",
        rel_path="app/risk/scoring.py",
        old=(
            '    overrides = [\n        hazard\n        for hazard in hazards\n'
            '        if hazard.source == "override"'
        ),
        new=(
            "    overrides = []\n    _unused = [\n        hazard\n"
            "        for hazard in hazards\n        if False"
        ),
        test_target="tests/test_data_api_a4.py",
    ),
    Mutant(
        name="valhalla:skip_exclude_polygons_matrix",
        rel_path="app/providers/routing_valhalla.py",
        old=(
            '        body: dict = {"sources": locs, "targets": locs, '
            '"costing": self._costing_for_mode(mode)}\n'
            '        if exclude:\n            body["exclude_polygons"] = exclude'
        ),
        new=(
            '        body: dict = {"sources": locs, "targets": locs, '
            '"costing": self._costing_for_mode(mode)}'
        ),
        test_target="tests/test_valhalla_a6.py",
    ),
    Mutant(
        name="valhalla:skip_estimated_flag_on_fallback",
        rel_path="app/providers/routing_valhalla.py",
        old=(
            "        self.estimated = True\n"
            "        if self.allow_osrm_fallback and (mode or \"car\").lower() "
            "in {\"car\", \"van\", \"bus\"}:"
        ),
        new=(
            "        self.estimated = False\n"
            "        if self.allow_osrm_fallback and (mode or \"car\").lower() "
            "in {\"car\", \"van\", \"bus\"}:"
        ),
        test_target="tests/test_valhalla_a6.py",
    ),
    Mutant(
        name="seed_file:skip_osm_id_dedupe",
        rel_path="app/api/places.py",
        old='                if (entry.get("osm_id") and p.osm_id == entry.get("osm_id"))',
        new="                if False",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="seed_file:skip_name_distance_dedupe",
        rel_path="app/api/places.py",
        old=(
            "                    norm_name(p.name) == norm_name(entry[\"name\"])\n"
            "                    and _haversine_meters(p.lat, p.lon, lat, lon) <= dedupe_radius_m"
        ),
        new=(
            "                    norm_name(p.name) == norm_name(entry[\"name\"])\n"
            "                    and False"
        ),
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="tiles:include_empty_gap_tiles",
        rel_path="scripts/seed_region.py",
        old="            if any(tile_box.intersects(poly) for poly in shapes):",
        new="            if True:",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="tiles:require_all_districts_intersect",
        rel_path="scripts/seed_region.py",
        old="            if any(tile_box.intersects(poly) for poly in shapes):",
        new="            if all(tile_box.intersects(poly) for poly in shapes):",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="overpass:skip_fallback_mirrors",
        rel_path="app/providers/osm_overpass.py",
        old=(
            "            urls = list(dict.fromkeys("
            "[self.settings.overpass_url, *FALLBACK_OVERPASS_URLS]))"
        ),
        new="            urls = [self.settings.overpass_url]",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="overpass:do_not_catch_provider_error",
        rel_path="app/providers/osm_overpass.py",
        old="                except ProviderError as exc:",
        new="                except ValueError as exc:",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="tile_split:disable_subdivision",
        rel_path="scripts/seed_region.py",
        old="        if depth < 1 and (north - south) > 0.35 and (east - west) > 0.35:",
        new="        if False:",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="tile_split:depth_never_splits",
        rel_path="scripts/seed_region.py",
        old="        if depth < 1 and (north - south) > 0.35 and (east - west) > 0.35:",
        new="        if depth < 0 and (north - south) > 0.35 and (east - west) > 0.35:",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="openmeteo:batch_size_too_large",
        rel_path="app/providers/weather_openmeteo.py",
        old="BATCH_SIZE = 50",
        new="BATCH_SIZE = 5000",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="openmeteo:forecast_batch_step_doubled",
        rel_path="app/providers/weather_openmeteo.py",
        old="        for offset in range(0, len(cells), BATCH_SIZE):",
        new="        for offset in range(0, len(cells), BATCH_SIZE * 2):",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="openmeteo:elevation_batch_step_doubled",
        rel_path="app/providers/weather_openmeteo.py",
        old="            for offset in range(0, len(unique), BATCH_SIZE):",
        new="            for offset in range(0, len(unique), BATCH_SIZE * 2):",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="http:leak_bad_json_value_error",
        rel_path="app/providers/http.py",
        old="        except (_RetryableStatus, httpx.HTTPError, ValueError) as exc:",
        new="        except (_RetryableStatus, httpx.HTTPError) as exc:",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="http:ignore_json_body",
        rel_path="app/providers/http.py",
        old="                    payload = response.json()",
        new="                    payload = {}",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="routing:valhalla_cooldown_zero",
        rel_path="app/providers/routing_estimated.py",
        old="            unhealthy_cooldown_seconds=30.0,",
        new="            unhealthy_cooldown_seconds=0.0,",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="valhalla:disable_cooldown_check",
        rel_path="app/providers/routing_valhalla.py",
        old=(
            "        return self.unhealthy_cooldown_seconds > 0 "
            "and time.monotonic() < self._unhealthy_until"
        ),
        new="        return False",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="valhalla:mark_unhealthy_no_duration",
        rel_path="app/providers/routing_valhalla.py",
        old=(
            "            self._unhealthy_until = "
            "time.monotonic() + self.unhealthy_cooldown_seconds"
        ),
        new="            self._unhealthy_until = time.monotonic()",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="routing:ignore_shared_state_provider",
        rel_path="app/api/itineraries.py",
        old="    if shared is not None:\n        return shared",
        new="    if False:\n        return shared",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="routing:build_new_provider_per_request",
        rel_path="app/api/itineraries.py",
        old="    if shared is not None:\n        return shared",
        new="    if shared is not None:\n        return build_routing_provider()",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="main:do_not_store_routing_on_app_state",
        rel_path="app/main.py",
        old="    app.state.routing = routing",
        new="    app.state.routing = None",
        test_target="tests/test_commit_81ef7bd_a2.py",
    ),
    Mutant(
        name="routing_estimated:silence_warning",
        rel_path="app/providers/routing_estimated.py",
        old="        log.warning(\n            \"ROUTING_PROVIDER=estimated:",
        new="        log.debug(\n            \"ROUTING_PROVIDER=estimated:",
        test_target="tests/test_valhalla_deploy_a2.py",
    ),
    Mutant(
        name="valhalla:estimated_getter_uses_shared_attr",
        rel_path="app/providers/routing_valhalla.py",
        old="        return self._estimated_var.get()",
        new='        return getattr(self, "_estimated_shared", False)',
        test_target="tests/test_valhalla_deploy_a2.py",
    ),
    Mutant(
        name="valhalla:estimated_setter_uses_shared_attr",
        rel_path="app/providers/routing_valhalla.py",
        old="        self._estimated_var.set(bool(value))",
        new="        self._estimated_shared = bool(value)",
        test_target="tests/test_valhalla_deploy_a2.py",
    ),
    Mutant(
        name="deploy:env_example_estimated_default",
        rel_path=".env.example",
        old="ROUTING_PROVIDER=valhalla",
        new="ROUTING_PROVIDER=estimated",
        test_target="tests/test_valhalla_deploy_a2.py",
    ),
    Mutant(
        name="deploy:compose_estimated_default",
        rel_path="docker-compose.yml",
        old="${ROUTING_PROVIDER:-valhalla}",
        new="${ROUTING_PROVIDER:-estimated}",
        test_target="tests/test_valhalla_deploy_a2.py",
    ),
    Mutant(
        name="deploy:tiles_script_skips_tar_build",
        rel_path="scripts/build_valhalla_tiles.sh",
        old="  -e build_tar=True \\",
        new="  -e build_tar=False \\",
        test_target="tests/test_valhalla_deploy_a2.py",
    ),
    Mutant(
        name="seed_file:point_to_old_synthetic_file",
        rel_path="scripts/seed_region.py",
        old='SEED_FILE = SEED_DIR / "places_2026-12-18.json"',
        new='SEED_FILE = SEED_DIR / "places_seed.json"',
        test_target="tests/test_seed_dated_a2.py",
    ),
    Mutant(
        name="main:auto_seed_old_synthetic_file",
        rel_path="app/main.py",
        old='        seed_path = DATA_DIR / "seed" / "places_2026-12-18.json"',
        new='        seed_path = DATA_DIR / "seed" / "places_seed.json"',
        test_target="tests/test_seed_dated_a2.py",
    ),
    Mutant(
        name="main:auto_seed_wrong_log_count",
        rel_path="app/main.py",
        old='            log.info("Loaded %d seed places from %s", added, seed_path)',
        new='            log.info("Loaded %d seed places from %s", 0, seed_path)',
        test_target="tests/test_seed_dated_a2.py",
    ),
    Mutant(
        name="overpass:drop_mail_ru_fallback",
        rel_path="app/providers/osm_overpass.py",
        old='    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",\n',
        new="",
        test_target="tests/test_overpass_fallback_a2.py",
    ),
    Mutant(
        name="overpass:mail_ru_after_private_coffee",
        rel_path="app/providers/osm_overpass.py",
        old=(
            "FALLBACK_OVERPASS_URLS = (\n"
            '    "https://overpass-api.de/api/interpreter",\n'
            '    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",\n'
            '    "https://overpass.private.coffee/api/interpreter",\n'
            ")"
        ),
        new=(
            "FALLBACK_OVERPASS_URLS = (\n"
            '    "https://overpass-api.de/api/interpreter",\n'
            '    "https://overpass.private.coffee/api/interpreter",\n'
            '    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",\n'
            ")"
        ),
        test_target="tests/test_overpass_fallback_a2.py",
    ),
    Mutant(
        name="optimizer:clock_error_wrong_exception",
        rel_path="app/planner/optimizer.py",
        old="    except (AttributeError, ValueError) as exc:",
        new="    except (AttributeError,) as exc:",
        test_target="tests/test_optimizer_spec_a2.py",
    ),
    Mutant(
        name="optimizer:invalid_hazard_window_still_blocks",
        rel_path="app/planner/optimizer.py",
        old="    if hazard.level < 2 or hazard.valid_to <= hazard.valid_from:",
        new="    if hazard.level < 2 and hazard.valid_to <= hazard.valid_from:",
        test_target="tests/test_optimizer_spec_a2.py",
    ),
    Mutant(
        name="service:outside_window_reason_wrong",
        rel_path="app/planner/service.py",
        old="        has_openings = False\n",
        new="        has_openings = True\n",
        test_target="tests/test_planner_service_cov_a2.py",
    ),
    Mutant(
        name="service:drive_limit_reason_wrong",
        rel_path="app/planner/service.py",
        old='        return prefix + "drive time exceeds daily driving limit"',
        new='        return prefix + "drive time unavailable"',
        test_target="tests/test_planner_service_cov_a2.py",
    ),
    Mutant(
        name="service:skip_level2_route_penalty",
        rel_path="app/planner/service.py",
        old="                if reasons:\n                    seconds *= 1.5",
        new="                if reasons:\n                    seconds *= 1.0",
        test_target="tests/test_planner_service_cov_a2.py",
    ),
    Mutant(
        name="replanner:finite_travel_accepts_bool",
        rel_path="app/planner/replanner.py",
        old="    if isinstance(value, bool) or not isinstance(value, (int, float)):",
        new="    if not isinstance(value, (int, float)):",
        test_target="tests/test_replanner_spec_cov_a2.py",
    ),
    Mutant(
        name="replanner:lunch_overlap_too_strict",
        rel_path="app/planner/replanner.py",
        old="            if stop_arrive < lunch_end and stop_depart > lunch_start:",
        new="            if stop_arrive < lunch_end or stop_depart > lunch_start:",
        test_target="tests/test_replanner_spec_cov_a2.py",
    ),
    Mutant(
        name="replanner:legs_fallback_ignores_geometry",
        rel_path="app/planner/replanner.py",
        old="        if stop.leg_geometry:",
        new="        if False:",
        test_target="tests/test_replanner_spec_cov_a2.py",
    ),
    Mutant(
        name="replanner:resequence_frozen_recomputed",
        rel_path="app/planner/replanner.py",
        old=(
            "            if stop.place_id in frozen:\n"
            "                if current_time + timedelta(seconds=travel) > stop.arrive_ts:"
        ),
        new=(
            "            if False:\n"
            "                if current_time + timedelta(seconds=travel) > stop.arrive_ts:"
        ),
        test_target="tests/test_replanner_spec_cov_a2.py",
    ),
    Mutant(
        name="replanner:resequence_unchanged_returns_outcome",
        rel_path="app/planner/replanner.py",
        old="        if not changed_any:\n            return None",
        new="        if False:\n            return None",
        test_target="tests/test_replanner_spec_cov_a2.py",
    ),
    Mutant(
        name="replanner:resolve_keeps_duplicate_dropped",
        rel_path="app/planner/replanner.py",
        old="            if item.place_id in selected_ids or item.place_id in seen_dropped:",
        new="            if item.place_id in selected_ids:",
        test_target="tests/test_replanner_spec_cov_a2.py",
    ),
    Mutant(
        name="replanner:keep_null_dropped_item",
        rel_path="app/planner/replanner.py",
        old="            if item.place_id is None:\n                continue",
        new="            if item.place_id is None:\n                pass",
        test_target="tests/test_replanner_spec_cov_a2.py",
    ),
    Mutant(
        name="seed_strict:tile_rounding_two_places",
        rel_path="scripts/seed_region.py",
        old=(
            "                    (round(lat, 4), round(lon, 4), round(next_lat, 4),"
            " round(next_lon, 4))"
        ),
        new=(
            "                    (round(lat, 2), round(lon, 2), round(next_lat, 2),"
            " round(next_lon, 2))"
        ),
        test_target="tests/test_seed_strict_a2.py",
    ),
    Mutant(
        name="seed_strict:double_added_count",
        rel_path="app/api/places.py",
        old="        added += 1\n    session.commit()\n    return added",
        new="        added += 2\n    session.commit()\n    return added",
        test_target="tests/test_seed_strict_a2.py",
    ),
    Mutant(
        name="seed_strict:default_hours_changed",
        rel_path="scripts/seed_region.py",
        old='DEFAULT_HOURS = "09:00-18:00"',
        new='DEFAULT_HOURS = "08:00-18:00"',
        test_target="tests/test_seed_strict_a2.py",
    ),
    Mutant(
        name="seed_strict:bbox_filter_inverted",
        rel_path="app/api/places.py",
        old="    if bbox is not None:",
        new="    if bbox is None:",
        test_target="tests/test_seed_strict_a2.py",
    ),
    Mutant(
        name="deploy_strict:compose_drop_https_port",
        rel_path="docker-compose.yml",
        old='      - "443:443"',
        new='      - "444:443"',
        test_target="tests/test_deploy_strict_a2.py",
    ),
    Mutant(
        name="deploy_strict:ci_fetch_depth_shallow",
        rel_path=".github/workflows/ci.yml",
        old="          fetch-depth: 0",
        new="          fetch-depth: 1",
        test_target="tests/test_deploy_strict_a2.py",
    ),
    Mutant(
        name="deploy_strict:ci_guard_base_ref_main",
        rel_path=".github/workflows/ci.yml",
        old='run: bash scripts/check_tests_frozen.sh "origin/${{ github.base_ref }}"',
        new='run: bash scripts/check_tests_frozen.sh "origin/main"',
        test_target="tests/test_deploy_strict_a2.py",
    ),
    Mutant(
        name="deploy_strict:ci_push_branch_develop",
        rel_path=".github/workflows/ci.yml",
        old="    branches: [main]",
        new="    branches: [develop]",
        test_target="tests/test_deploy_strict_a2.py",
    ),
    Mutant(
        name="deploy_strict:env_example_domain_changed",
        rel_path=".env.example",
        old="DOMAIN=example.com",
        new="DOMAIN=example.org",
        test_target="tests/test_deploy_strict_a2.py",
    ),
    Mutant(
        name="deploy_strict:caddy_flush_interval_changed",
        rel_path="deploy/Caddyfile",
        old="		flush_interval -1",
        new="		flush_interval 0",
        test_target="tests/test_deploy_strict_a2.py",
    ),
    Mutant(
        name="deploy_strict:simulate_never_published",
        rel_path="app/api/admin.py",
        old=(
            '        "level": payload.level,\n'
            '        "published": event is not None,\n'
            '        "changed_place_ids": event.place_ids if event else [],'
        ),
        new=(
            '        "level": payload.level,\n'
            '        "published": False,\n'
            '        "changed_place_ids": event.place_ids if event else [],'
        ),
        test_target="tests/test_deploy_strict_a2.py",
    ),
    Mutant(
        name="deploy_strict:simulate_drop_changed_ids",
        rel_path="app/api/admin.py",
        old=(
            '        "level": payload.level,\n'
            '        "published": event is not None,\n'
            '        "changed_place_ids": event.place_ids if event else [],'
        ),
        new=(
            '        "level": payload.level,\n'
            '        "published": event is not None,\n'
            '        "changed_place_ids": [],'
        ),
        test_target="tests/test_deploy_strict_a2.py",
    ),

    Mutant(
        name="api_lifespan:skip_replanner_start",
        rel_path="app/api/__init__.py",
        old="    await start_default_replanner()",
        new="    pass",
        test_target="tests/test_replanner_worker_b.py",
    ),
    Mutant(
        name="api_lifespan:skip_replanner_stop",
        rel_path="app/api/__init__.py",
        old="        await stop_default_replanner()",
        new="        pass",
        test_target="tests/test_replanner_worker_b.py",
    ),
    Mutant(
        name="meals:veg_filter_inverted",
        rel_path="app/planner/meals.py",
        old='        return tag != "no"',
        new='        return tag == "no"',
        test_target="tests/test_meals_t3.py",
    ),
    Mutant(
        name="meals:veg_drops_unknown",
        rel_path="app/planner/meals.py",
        old='        return tag != "no"',
        new='        return tag in {"only", "yes"}',
        test_target="tests/test_meals_t3.py",
    ),
    Mutant(
        name="meals:radius_boundary_exclusive",
        rel_path="app/planner/meals.py",
        old="    within = [(e, dist) for e, dist in within if dist <= radius]",
        new="    within = [(e, dist) for e, dist in within if dist < radius]",
        test_target="tests/test_meals_radius_exact_t3b.py",
    ),
    Mutant(
        name="meals:radius_wrong_key",
        rel_path="app/planner/meals.py",
        old='    radius = float(meal_rules.get("search_radius_km", 5))',
        new='    radius = float(meal_rules.get("manual_max_distance_km", 5))',
        test_target="tests/test_meals_t3.py",
    ),
    Mutant(
        name="meals:opening_hours_ignored",
        rel_path="app/planner/meals.py",
        old="    return any(start <= minute < end for start, end in ranges)",
        new="    return True",
        test_target="tests/test_meals_t3.py",
    ),
    Mutant(
        name="meals:blocked_risk_ignored",
        rel_path="app/planner/meals.py",
        old='    return risk_at(eatery, at, hazards, risk_rules).status == "blocked"',
        new="    return False",
        test_target="tests/test_meals_t3.py",
    ),
    Mutant(
        name="meals:snack_flag_not_set",
        rel_path="app/planner/meals.py",
        old='        "snack_needed": True,',
        new='        "snack_needed": False,',
        test_target="tests/test_meals_t3.py",
    ),
    Mutant(
        name="meals:snack_reason_emptied",
        rel_path="app/planner/meals.py",
        old='        "snack_reason": _snack_message(reason, meal_rules),',
        new='        "snack_reason": "",',
        test_target="tests/test_meals_t3.py",
    ),
    Mutant(
        name="meals:manual_overwritten_by_auto",
        rel_path="app/planner/meals.py",
        old="        chosen = kept if kept is not None else auto",
        new="        chosen = auto",
        test_target="tests/test_replanner_meals_t4.py",
    ),
    Mutant(
        name="replanner:manual_preservation_disabled",
        rel_path="app/planner/replanner.py",
        old="            preserve_manual=True,",
        new="            preserve_manual=False,",
        test_target="tests/test_replanner_meals_t4.py",
    ),
    Mutant(
        name="replanner:meal_manual_reason_lost",
        rel_path="app/planner/replanner.py",
        old='            event_reason = "; ".join([outcome.reason, *meal_reasons])',
        new="            event_reason = outcome.reason",
        test_target="tests/test_replanner_meals_t4.py",
    ),
    Mutant(
        name="itineraries:meal_change_version_twice",
        rel_path="app/api/itineraries.py",
        old="    itinerary.version += 1\n    session.flush()",
        new="    itinerary.version += 2\n    session.flush()",
        test_target="tests/test_change_meal_t5.py",
    ),
    Mutant(
        name="itineraries:meal_change_ownership_skipped",
        rel_path="app/api/itineraries.py",
        old=(
            "    authorize_itinerary_access(auth_session, itinerary_id, current_user)\n"
            "    stops = (\n"
            "        session.query(ItineraryStop)\n"
            "        .filter(ItineraryStop.itinerary_id == itinerary_id)\n"
            "        .order_by(ItineraryStop.seq)\n"
            "        .all()\n"
            "    )\n"
            "    metadata = json.loads(itinerary.routing_metadata) "
            "if itinerary.routing_metadata else {}"
        ),
        new=(
            "    pass\n"
            "    stops = (\n"
            "        session.query(ItineraryStop)\n"
            "        .filter(ItineraryStop.itinerary_id == itinerary_id)\n"
            "        .order_by(ItineraryStop.seq)\n"
            "        .all()\n"
            "    )\n"
            "    metadata = json.loads(itinerary.routing_metadata) "
            "if itinerary.routing_metadata else {}"
        ),
        test_target="tests/test_change_meal_t5.py",
    ),
    Mutant(
        name="auth:owner_check_skipped",
        rel_path="app/api/auth.py",
        old=(
            '    if user.role != "admin" and owner.owner_user_id != user.id:\n'
            "        raise HTTPException(\n"
            "            status_code=status.HTTP_403_FORBIDDEN,\n"
            '            detail="not authorized to access this itinerary",\n'
            "        )"
        ),
        new="    pass",
        test_target="tests/test_sharing_t6.py",
    ),
    Mutant(
        name="sharing:revoked_token_resolves",
        rel_path="app/api/sharing.py",
        old="    if row.revoked:\n        return False",
        new="    if row.revoked:\n        return True",
        test_target="tests/test_sharing_t6.py",
    ),
    Mutant(
        name="sharing:expiry_ignored",
        rel_path="app/api/sharing.py",
        old="    return row.expires_at is None or row.expires_at > now",
        new="    return True",
        test_target="tests/test_sharing_t6.py",
    ),
    Mutant(
        name="schemas:shared_out_includes_owner_id",
        rel_path="app/api/schemas.py",
        old=(
            "class SharedItineraryOut(BaseModel):\n"
            "    id: int\n"
            "    version: int\n"
            "    status: str"
        ),
        new=(
            "class SharedItineraryOut(BaseModel):\n"
            "    id: int\n"
            "    version: int\n"
            "    owner_id: int | None = None\n"
            "    status: str"
        ),
        test_target="tests/test_sharing_t6.py",
    ),

]


def _copy_repo(dest: Path) -> None:
    for item in (
        "app",
        "tests",
        "data",
        "web",
        "scripts",
        "deploy",
        ".github",
        "pyproject.toml",
        ".env.example",
        "docker-compose.yml",
    ):
        src = ROOT / item
        if src.is_dir():
            shutil.copytree(src, dest / item)
        elif src.exists():
            shutil.copy2(src, dest / item)


def run_mutations(full_suite: bool = False, only: str | None = None) -> int:
    selected = [m for m in MUTANTS if not only or only in m.name]
    killed = 0
    survived: list[str] = []
    with tempfile.TemporaryDirectory(prefix="mutation-gate-") as tmp:
        work = Path(tmp)
        _copy_repo(work)
        env = dict(os.environ)
        env["PYTHONPATH"] = str(work)
        for mutant in selected:
            target = work / mutant.rel_path
            original = target.read_text(encoding="utf-8")
            if original.count(mutant.old) != 1:
                count = original.count(mutant.old)
                print(
                    f"[ERROR] {mutant.name}: pattern count={count} in {mutant.rel_path}",
                    flush=True,
                )
                survived.append(mutant.name)
                continue
            target.write_text(original.replace(mutant.old, mutant.new, 1), encoding="utf-8")
            try:
                cmd = [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-x",
                    "-q",
                    "tests" if full_suite else mutant.test_target,
                ]
                proc = subprocess.run(
                    cmd,
                    cwd=work,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                if proc.returncode != 0:
                    killed += 1
                    print(f"[KILLED]   {mutant.name}", flush=True)
                else:
                    survived.append(mutant.name)
                    print(f"[SURVIVED] {mutant.name}", flush=True)
            finally:
                target.write_text(original, encoding="utf-8")

    total = len(selected)
    print(f"Mutants: {killed}/{total} killed")
    if survived:
        print("Survived:", ", ".join(survived))
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Run mutation checks against the test suite.")
    parser.add_argument("--full", action="store_true", help="Run full pytest suite per mutant.")
    parser.add_argument("--only", help="Run only mutants whose name contains this substring.")
    args = parser.parse_args()
    return run_mutations(full_suite=args.full, only=args.only)


if __name__ == "__main__":
    raise SystemExit(main())
