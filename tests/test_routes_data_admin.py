"""HTTP route tests for the data-admin + sources routers (extracted from run_web).

Covers routers/data_admin.py (master-data taxonomy) and routers/sources.py. Every
service call is monkeypatched on the ROUTER's module object, so handlers run
end-to-end (auth, parsing, response shaping, error-code mapping) WITHOUT any real
file/DB side effect:
- master-data: patch data_admin._load_master / _save_master (no data/ write).
- sources: handlers import engines lazily, so patch engines.data_sources /
  engines.source_sync directly.

The legacy /api/mc/* and /api/breakdown/* routes were retired (no front-end
caller); their tests went with them. All remaining endpoints are admin-only (none
are in auth.is_user_allowed), so the guard tests assert 401 (unauthenticated) and
403 (user role).
"""
import pytest
from fastapi.testclient import TestClient

import run_web
from routers import data_admin
from engines import data_sources as ds
from engines import source_sync as ss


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
    assert client.post("/api/auth/login", json={"username": "admin", "password": "adminpw"}).status_code == 200


def _login_user(client, monkeypatch):
    _set_pw(monkeypatch)
    assert client.post("/api/auth/login", json={"username": "user", "password": "userpw"}).status_code == 200


class _Recorder:
    """Records calls; performs NO real side effect. Returns a configurable value."""

    def __init__(self, ret=None, raises=None):
        self.calls = []
        self.ret = ret
        self.raises = raises

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.raises is not None:
            raise self.raises
        return self.ret

    @property
    def called(self):
        return len(self.calls) > 0


# ───────────────────────── master-data ─────────────────────────

def test_master_data_get(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(data_admin, "_load_master",
                        lambda: {"types": ["Robot"], "brands": ["Nachi"]})
    r = client.get("/api/master-data")
    assert r.status_code == 200
    assert r.json() == {"types": ["Robot"], "brands": ["Nachi"]}


def test_master_data_add_type_saves_sorted(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(data_admin, "_load_master", lambda: {"types": ["Zebra"], "brands": []})
    save = _Recorder()
    monkeypatch.setattr(data_admin, "_save_master", save)
    r = client.post("/api/master-data/types", json={"value": "Apple"})
    assert r.status_code == 200
    assert r.json()["types"] == ["Apple", "Zebra"]  # sorted
    assert save.called  # persisted via patched saver (no real write)


def test_master_data_add_type_blank_400(client, monkeypatch):
    _login_admin(client, monkeypatch)
    save = _Recorder()
    monkeypatch.setattr(data_admin, "_save_master", save)
    r = client.post("/api/master-data/types", json={"value": "   "})
    assert r.status_code == 400
    assert not save.called


def test_master_data_add_type_duplicate_409(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(data_admin, "_load_master", lambda: {"types": ["Robot"], "brands": []})
    save = _Recorder()
    monkeypatch.setattr(data_admin, "_save_master", save)
    r = client.post("/api/master-data/types", json={"value": "Robot"})
    assert r.status_code == 409
    assert not save.called


def test_master_data_delete_type(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(data_admin, "_load_master", lambda: {"types": ["Robot", "PLC"], "brands": []})
    save = _Recorder()
    monkeypatch.setattr(data_admin, "_save_master", save)
    r = client.delete("/api/master-data/types/Robot")
    assert r.status_code == 200
    assert r.json()["types"] == ["PLC"]
    assert save.called


def test_master_data_delete_type_404(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(data_admin, "_load_master", lambda: {"types": [], "brands": []})
    save = _Recorder()
    monkeypatch.setattr(data_admin, "_save_master", save)
    r = client.delete("/api/master-data/types/Nope")
    assert r.status_code == 404
    assert not save.called


def test_master_data_add_brand_duplicate_409(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(data_admin, "_load_master", lambda: {"types": [], "brands": ["Nachi"]})
    save = _Recorder()
    monkeypatch.setattr(data_admin, "_save_master", save)
    r = client.post("/api/master-data/brands", json={"value": "Nachi"})
    assert r.status_code == 409
    assert not save.called


# ───────────────────────── sources ─────────────────────────

class _FakeSource:
    provider = "mssql"

    def dashboard_query(self, name, offset, limit, q):
        return {"total": 2, "columns": ["a", "b"], "rows": [{"a": 1, "b": 2}]}


def test_sources_meta(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(ds, "get_source", lambda: _FakeSource())
    monkeypatch.setattr(ss, "get_meta", lambda: {"synced_at": "2026-01-01", "counts": {"machines": 5}})
    r = client.get("/api/sources")
    assert r.status_code == 200
    body = r.json()
    assert body["provider"] == "mssql"
    assert body["counts"] == {"machines": 5}


def test_sources_page(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(ds, "get_source", lambda: _FakeSource())
    r = client.get("/api/sources?source=machines&offset=0&limit=10")
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "machines" and body["total"] == 2
    assert body["columns"] == ["a", "b"]


def test_sources_sync_ok(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(ss, "sync_all", lambda: {"counts": {"machines": 5}, "synced_at": "2026-01-01"})
    r = client.post("/api/sources/sync")
    assert r.status_code == 200
    assert r.json()["status"] == "success"


def test_sources_sync_failure_500(client, monkeypatch):
    _login_admin(client, monkeypatch)
    def boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(ss, "sync_all", boom)
    r = client.post("/api/sources/sync")
    assert r.status_code == 500
    # The admin must see WHY it failed (the page used to show the useless
    # "ซิงค์ไม่สำเร็จ: ซิงค์ไม่สำเร็จ"). The UI prepends "ซิงค์ไม่สำเร็จ: " itself.
    assert "db down" in r.json()["detail"]
    assert "ซิงค์ไม่สำเร็จ" not in r.json()["detail"]


# ───────────────────────── permission guards ─────────────────────────

def test_user_denied_master_data_add_403(client, monkeypatch):
    _login_user(client, monkeypatch)
    save = _Recorder()
    monkeypatch.setattr(data_admin, "_save_master", save)
    r = client.post("/api/master-data/types", json={"value": "X"})
    assert r.status_code == 403
    assert not save.called  # handler never ran


def test_user_denied_sources_sync_403(client, monkeypatch):
    _login_user(client, monkeypatch)
    fake = _Recorder(ret={})
    monkeypatch.setattr(ss, "sync_all", fake)
    r = client.post("/api/sources/sync")
    assert r.status_code == 403
    assert not fake.called


def test_unauthenticated_master_data_get_401(client):
    assert client.get("/api/master-data").status_code == 401
