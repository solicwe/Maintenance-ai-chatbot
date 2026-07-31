"""HTTP route + auth tests via FastAPI TestClient. No external network: only
read endpoints and validation/permission paths (no config-mutating calls)."""
import pytest
from fastapi.testclient import TestClient

import run_web


@pytest.fixture
def client():
    return TestClient(run_web.app)


def _set_pw(monkeypatch):
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "adminpw")
    monkeypatch.setenv("MTNBOT_USER_PASSWORD", "userpw")
    monkeypatch.delenv("MTNBOT_ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("MTNBOT_USER_USERNAME", raising=False)


def test_health_is_public(client):
    assert client.get("/api/health").status_code == 200


def test_login_rejects_and_accepts(client, monkeypatch):
    _set_pw(monkeypatch)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "wrong"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "adminpw"}).status_code == 200


def test_api_requires_auth(client):
    assert client.get("/api/settings").status_code == 401


def test_settings_as_admin(client, monkeypatch):
    _set_pw(monkeypatch)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "adminpw"}).status_code == 200
    r = client.get("/api/settings")
    assert r.status_code == 200
    body = r.json()
    assert {"ai", "search", "images"} <= set(body)   # local-only shape
    assert "chat_model" in body["ai"]
    assert "vision_model" in body["ai"]


def test_user_role_blocked_from_admin_endpoint(client, monkeypatch):
    _set_pw(monkeypatch)
    assert client.post("/api/auth/login", json={"username": "user", "password": "userpw"}).status_code == 200
    # admin-only mutating endpoint → 403 for the user role (checked before the handler runs)
    assert client.post("/api/documents/rebuild").status_code == 403


def test_login_page_public(client):
    r = client.get("/login")
    assert r.status_code == 200
    assert "logo-bot" in r.text   # the logo we wired onto the login page
