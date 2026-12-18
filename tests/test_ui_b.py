"""B8: traveler UI shells, map wiring, live events and attribution."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "web" / "index.html").read_text()
APP_JS = (ROOT / "web" / "app.js").read_text()
STYLE = (ROOT / "web" / "style.css").read_text()


def test_index_loads_leaflet_and_app_after_optional_risk_layer():
    """Spec B8: Leaflet CSS/JS, optional risk.js, then app.js are loaded."""
    assert "leaflet@1.9.4/dist/leaflet.css" in INDEX
    assert "leaflet@1.9.4/dist/leaflet.js" in INDEX
    assert INDEX.index("/static/risk.js") < INDEX.index("/static/app.js")
    assert INDEX.index("/static/style.css") < INDEX.index("/static/app.js")


def test_index_has_trip_form_map_history_drawer_and_footer_attributions():
    """Spec B8: required UI regions and exact attribution strings are present."""
    assert 'id="trip-form"' in INDEX
    assert 'id="base-search"' in INDEX
    assert 'id="geocode-results"' in INDEX
    assert 'id="map"' in INDEX
    assert 'id="map-fallback"' in INDEX
    assert 'id="live-banner"' in INDEX
    assert 'id="change-highlights"' in INDEX
    assert 'id="itinerary-list"' in INDEX
    assert 'id="not-included"' in INDEX
    assert 'id="history-drawer"' in INDEX
    assert 'id="history-list"' in INDEX
    assert "Plan trip" in INDEX
    assert "Map data © OpenStreetMap contributors (ODbL)" in INDEX
    assert "Weather data by Open-Meteo.com" in INDEX
    assert "Alerts mirrored from NDMA SACHET; not an official warning channel" in INDEX
    assert "Risk estimates are advisory and not a road-closure status" in INDEX


def test_index_form_exposes_required_planning_inputs():
    """Spec B8: base search, coordinates, dates, interests, pace and daily drive exist."""
    assert 'id="base-lat"' in INDEX
    assert 'id="base-lon"' in INDEX
    assert 'id="start-ts"' in INDEX
    assert 'id="end-ts"' in INDEX
    assert 'name="interest"' in INDEX
    assert 'id="pace"' in INDEX
    assert 'id="max-drive"' in INDEX
    assert 'id="daily-start"' in INDEX
    assert 'id="daily-end"' in INDEX


def test_app_js_wires_osm_tile_attribution_and_optional_risk_mount():
    """Spec B8: Leaflet tiles carry OSM attribution and Risk JS mounts when present."""
    assert "tile.openstreetmap.org/{z}/{x}/{y}.png" in APP_JS
    assert "© OpenStreetMap contributors" in APP_JS
    assert "window.SheikahRisk" in APP_JS
    assert "SheikahRisk.mount" in APP_JS
    assert "window.L.map" in APP_JS


def test_app_js_uses_geocode_and_itinerary_endpoints():
    """Spec B8: UI calls /geocode, POST /itineraries, GET /itineraries, /events, /stream."""
    assert "/geocode?q=" in APP_JS
    assert 'fetch("/itineraries"' in APP_JS
    assert "/itineraries/${id}" in APP_JS
    assert "/itineraries/${id}/events" in APP_JS
    assert "/itineraries/${id}/stream" in APP_JS


def test_app_js_sses_three_event_types_and_ten_second_polling_fallback():
    """Spec B7/B8: UI listens to live event names, has 10s polling fallback and retry."""
    assert 'addEventListener("plan_updated"' in APP_JS
    assert 'addEventListener("risk_changed"' in APP_JS
    assert 'addEventListener("no_safe_plan"' in APP_JS
    assert "new EventSource" in APP_JS
    assert "const POLL_INTERVAL_MS = 10000;" in APP_JS
    assert "STREAM_RETRY_MS" in APP_JS
    assert "source.onerror" in APP_JS


def test_app_js_renders_status_chips_banner_highlights_and_history():
    """Spec B8: rendered plan has status chips, update banner, highlights and history."""
    assert "makeChip(stop.status)" in APP_JS
    assert "added-highlight" in APP_JS
    assert "stop.frozen" in APP_JS
    assert "showBanner" in APP_JS
    assert "renderHighlights" in APP_JS
    assert "loadHistory" in APP_JS
    assert "setHistoryOpen" in APP_JS


def test_style_has_chip_banner_frozen_highlight_and_mobile_layout():
    """Spec B8: CSS styles chips, update banner, highlights, frozen stops and mobile."""
    assert ".chip.open" in STYLE
    assert ".chip.caution" in STYLE
    assert ".chip.blocked" in STYLE
    assert ".banner.danger" in STYLE
    assert ".stop-card.added-highlight" in STYLE
    assert ".stop-card.frozen" in STYLE
    assert "@media (max-width: 900px)" in STYLE
