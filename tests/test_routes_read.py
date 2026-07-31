"""Read-only HTTP route tests for admin endpoints, via FastAPI TestClient.

Additive safety-net for a later refactor of run_web.py. These only hit SAFE,
READ-ONLY GET endpoints after logging in as admin (no config/db/file writes),
plus two permission-denial checks (which 403 in the middleware BEFORE the
handler runs, so they never mutate anything either).

Every path tested below was verified to exist in run_web.py via the
`@app.get("/api/...")` decorators.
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


def _login_admin(client, monkeypatch):
    _set_pw(monkeypatch)
    r = client.post("/api/auth/login", json={"username": "admin", "password": "adminpw"})
    assert r.status_code == 200, "admin login should succeed before read tests"


def _login_user(client, monkeypatch):
    _set_pw(monkeypatch)
    r = client.post("/api/auth/login", json={"username": "user", "password": "userpw"})
    assert r.status_code == 200, "user login should succeed before permission tests"


# SAFE read-only admin GET endpoints. Each should 200 even with empty data.
READ_ENDPOINTS = [
    "/api/documents",
    "/api/documents/meta",
    "/api/knowledge/stats",
    "/api/knowledge/errors",
    "/api/knowledge/errors/sources",
    "/api/settings/prompts",
    "/api/faq",
]


@pytest.mark.parametrize("path", READ_ENDPOINTS)
def test_read_endpoint_returns_200_as_admin(client, monkeypatch, path):
    _login_admin(client, monkeypatch)
    r = client.get(path)
    assert r.status_code == 200, f"{path} should return 200 for admin, got {r.status_code}"
    # All of these endpoints return JSON; confirm it parses (load-bearing shape).
    assert isinstance(r.json(), (dict, list))


def test_documents_shape(client, monkeypatch):
    _login_admin(client, monkeypatch)
    body = client.get("/api/documents").json()
    # list_documents returns documents/tree/collections keys.
    assert {"documents", "tree", "collections"} <= set(body)


def test_documents_meta_shape(client, monkeypatch):
    _login_admin(client, monkeypatch)
    body = client.get("/api/documents/meta").json()
    # ตัวเลือกสำหรับหน้าจัดการเอกสาร: kinds, หมวดต่อ kind, tags
    assert body["kinds"] == ["Manual", "Knowledge"]
    assert body["categories"]["Knowledge"] == ["EIS", "Best Practice"]
    assert "Mechanism" in body["tags"]


def test_settings_prompts_has_style(client, monkeypatch):
    _login_admin(client, monkeypatch)
    body = client.get("/api/settings/prompts").json()
    # get_prompts always injects a default_style of detailed|concise.
    assert body.get("default_style") in ("detailed", "concise")


def test_faq_shape(client, monkeypatch):
    _login_admin(client, monkeypatch)
    body = client.get("/api/faq").json()
    assert "faq" in body and isinstance(body["faq"], list)


# ── Permission tests: a logged-in USER hitting admin-only endpoints → 403. ──
# The auth_guard middleware returns 403 before the handler runs (no mutation).
# Both confirmed admin-only: not in auth.is_user_allowed (test_auth.py asserts
# GET /api/settings is denied; import-error-table is a knowledge admin route).

def test_user_denied_admin_get_settings(client, monkeypatch):
    _login_user(client, monkeypatch)
    assert client.get("/api/settings").status_code == 403


def test_user_denied_admin_post_import_error_table(client, monkeypatch):
    _login_user(client, monkeypatch)
    # 403 is enforced in middleware before the POST handler touches any file.
    assert client.post("/api/knowledge/import-error-table").status_code == 403
