"""A7: Leaflet district risk overlay, legend and mock-mode Fire alert demo panel."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RISK_JS_PATH = ROOT / "web" / "risk.js"


def test_risk_js_exposes_mount_and_fetches_risk_districts():
    """Rule A7: web/risk.js exposes window.SheikahRisk.mount and fetches /risk/districts."""
    source = RISK_JS_PATH.read_text(encoding="utf-8")
    assert "window.SheikahRisk" in source
    assert "mount" in source
    assert "/risk/districts" in source
    assert "L.geoJSON" in source


def test_risk_js_uses_green_yellow_orange_red_levels_and_legend():
    """Rule A7: district polygons are shaded green, yellow, orange and red with a legend."""
    source = RISK_JS_PATH.read_text(encoding="utf-8")
    assert "#22c55e" in source  # green (level 0)
    assert "#eab308" in source  # yellow (level 1)
    assert "#f97316" in source  # orange (level 2)
    assert "#ef4444" in source  # red (level 3)
    assert "Risk" in source
    assert "L.control" in source


def test_risk_js_checks_health_mock_mode_and_wires_fire_alert_panel():
    """Rule A7: demo panel checks /health mock_mode and calls POST /simulate on Fire alert."""
    source = RISK_JS_PATH.read_text(encoding="utf-8")
    assert "/health" in source
    assert "mock_mode" in source
    assert "Fire alert" in source
    assert "/simulate" in source
    assert "X-Admin-Token" in source
