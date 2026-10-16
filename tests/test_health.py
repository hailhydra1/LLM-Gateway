from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_health_returns_ok():
    client = TestClient(create_app(Settings(app_name="test")))
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_settings_override_from_env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "prod")
    assert Settings().environment == "prod"
