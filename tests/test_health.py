from fastapi.testclient import TestClient

from app.main import app


def test_health_returns_ok():
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"] == "0.1.0"
    assert body["mock_mode"] is False
    assert body["last_alert_poll"] is None
    assert body["last_weather_poll"] is None
    assert body["providers"] == {
        "alerts": "live",
        "weather": "live",
        "pois": "live",
        "geocoder": "live",
    }


def test_index_served():
    with TestClient(app) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert "Tourism Routing System" in response.text
