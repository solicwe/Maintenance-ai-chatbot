"""Tests for the admin-only GET /api/health/detail observability endpoint.

Read-only: no config mutation, no external network (check_health is cached and
fast-timeout). Verifies the admin can read the snapshot, that the user role and
unauthenticated callers are blocked, and — critically — that NO secret leaks.
"""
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


def test_health_detail_admin_ok(client, monkeypatch):
    _set_pw(monkeypatch)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "adminpw"}).status_code == 200
    r = client.get("/api/health/detail")
    assert r.status_code == 200
    body = r.json()
    expected = {"provider", "chat_model", "base_url_set",
                "vector_db_path", "data_source", "metrics"}
    assert expected <= set(body)
    assert body["provider"] == "local"
    assert "base_url" not in body          # the actual endpoint URL is never returned
    # metrics snapshot is present and shaped for ops dashboards
    m = body["metrics"]
    assert {"chat_total", "error_rate", "latency_ms", "uptime_s"} <= set(m)


def test_health_detail_no_secret_leak(client, monkeypatch):
    _set_pw(monkeypatch)
    # Plant an obvious cloud secret to prove it never appears in the response.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-SHOULD-NOT-LEAK-1234567890")
    client.post("/api/auth/login", json={"username": "admin", "password": "adminpw"})
    r = client.get("/api/health/detail")
    assert r.status_code == 200
    text = r.text
    assert "api_key" not in text
    assert "sk-" not in text
    assert "SHOULD-NOT-LEAK" not in text


def test_health_detail_user_forbidden(client, monkeypatch):
    _set_pw(monkeypatch)
    assert client.post("/api/auth/login", json={"username": "user", "password": "userpw"}).status_code == 200
    # admin-only: not in auth.is_user_allowed → 403 for the user role
    assert client.get("/api/health/detail").status_code == 403


def test_health_detail_unauthenticated(client):
    # Not a public path → 401 without a session
    assert client.get("/api/health/detail").status_code == 401
