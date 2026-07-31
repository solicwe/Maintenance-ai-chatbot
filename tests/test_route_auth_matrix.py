"""Exhaustive auth-contract net: EVERY registered route x {anonymous, user} must
obey the auth guard — so a new endpoint can't be added without auth by accident.

Pure and side-effect-free: anonymous and non-admin users are rejected BEFORE the
handler runs, so this never triggers a real mutation. (Admin execution is covered
by the other route tests + the manual full-route smoke.)
"""
import re

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Route

import run_web
from utils import auth


@pytest.fixture(scope="module")
def app_routes():
    routes = []
    for r in run_web.app.routes:
        if isinstance(r, Route) and not r.path.startswith("/static"):
            for m in sorted(x for x in (r.methods or set()) if x not in ("HEAD", "OPTIONS")):
                routes.append((m, r.path))
    routes.append(("GET", "/static/{path}"))
    assert len(routes) > 50, "route discovery looks broken"
    return routes


def _login(c, who, monkeypatch):
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "adm-pw")
    monkeypatch.setenv("MTNBOT_USER_PASSWORD", "usr-pw")
    pw = "adm-pw" if who == "admin" else "usr-pw"
    assert c.post("/api/auth/login", json={"username": who, "password": pw}).status_code == 200


def _url(path):
    return re.sub(r"\{[^}]+\}", "1", path).replace("/static/1", "/static/css/tailwind.css")


def test_anonymous_is_blocked_on_every_protected_route(app_routes):
    c = TestClient(run_web.app, follow_redirects=False)
    bad = []
    for m, path in app_routes:
        if auth.is_public_path(path):
            continue
        sc = c.request(m, _url(path)).status_code
        if path.startswith("/api/"):
            if sc != 401:
                bad.append(f"{m} {path} -> {sc} (want 401)")
        elif sc not in (302, 303, 307):
            bad.append(f"{m} {path} -> {sc} (want redirect)")
    assert not bad, "anonymous reached protected routes:\n" + "\n".join(bad)


def test_user_role_is_blocked_on_every_admin_route(app_routes, monkeypatch):
    c = TestClient(run_web.app, follow_redirects=False)
    _login(c, "user", monkeypatch)
    bad = []
    for m, path in app_routes:
        if auth.is_public_path(path) or auth.is_user_allowed(m, path):
            continue
        sc = c.request(m, _url(path)).status_code
        if path.startswith("/api/"):
            if sc != 403:
                bad.append(f"{m} {path} -> {sc} (want 403)")
        elif sc not in (302, 303, 307):
            bad.append(f"{m} {path} -> {sc} (want redirect)")
    assert not bad, "user role reached admin-only routes:\n" + "\n".join(bad)
