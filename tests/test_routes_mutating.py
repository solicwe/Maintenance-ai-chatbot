"""Mutating (write) HTTP route tests via FastAPI TestClient.

Additive safety-net for an upcoming refactor of run_web.py. These hit the
MUTATING endpoints (POST/PUT/DELETE) but **monkeypatch the underlying service
function** for every one of them, so the handler runs end-to-end (auth check,
request parsing, response shaping) WITHOUT performing the real side effect:
NO file is written, NO DB is touched, and config.json is NOT modified.

Strategy:
- The service modules (knowledge_manager / feedback_engine / error_table) are
  shared singletons, and the handlers call them via attribute access
  (`km.error_create(...)`). So we patch the REAL module objects directly — that
  patch is visible to whichever module imported them, regardless of where the
  route now lives (the handlers moved into routers/, not run_web).
- settings writes call `config.set(...)` on the shared Config singleton; we
  replace `run_web.config.set` (same instance everywhere) with a recorder, so
  config.json is never written and we can assert the call.
"""
import hashlib
import os

import pytest
from fastapi.testclient import TestClient

import run_web
from routers import documents as documents_router
from engines import error_table as et
from engines import knowledge_manager as km
from engines import feedback_engine as fb_engine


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
    assert r.status_code == 200, "admin login should succeed"


def _login_user(client, monkeypatch):
    _set_pw(monkeypatch)
    r = client.post("/api/auth/login", json={"username": "user", "password": "userpw"})
    assert r.status_code == 200, "user login should succeed"


class _Recorder:
    """Records calls so we can assert the handler invoked the service, while the
    fake itself performs NO real side effect. Returns a configurable value."""

    def __init__(self, ret=None):
        self.calls = []
        self.ret = ret

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.ret

    @property
    def called(self):
        return len(self.calls) > 0


# ───────────────────────── Documents ─────────────────────────

def test_documents_process_single_calls_service(client, monkeypatch):
    _login_admin(client, monkeypatch)
    fake = _Recorder(ret={"chunks": 7, "collection": "manual_x"})
    monkeypatch.setattr(documents_router, "process_by_id", fake)
    r = client.post("/api/documents/doc123/process")
    assert r.status_code == 200
    assert r.json()["status"] == "success"
    assert fake.called
    assert fake.calls[0][0][0] == "doc123"


def _wait_called(fake, timeout=2.0):
    """Background-job endpoints spawn a thread; wait for the service to be invoked."""
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        if fake.called:
            return True
        time.sleep(0.02)
    return False


def test_documents_process_pending_calls_service(client, monkeypatch):
    _login_admin(client, monkeypatch)
    from engines import document_processor as dp
    fake = _Recorder(ret={"processed": 3, "message": "ok"})
    # The endpoint now runs in the background and calls dp.process_all_pending().
    monkeypatch.setattr(dp, "process_all_pending", fake)
    monkeypatch.setattr(dp, "get_rebuild_progress", lambda: {"running": False})
    r = client.post("/api/documents/process-pending")
    assert r.status_code == 200
    assert r.json()["status"] == "started"
    assert _wait_called(fake)


def test_documents_scan_new_calls_service(client, monkeypatch):
    _login_admin(client, monkeypatch)
    from engines import document_processor as dp
    fake = _Recorder(ret={"found": 2, "message": "ok"})
    monkeypatch.setattr(dp, "scan_and_process_new", fake)
    monkeypatch.setattr(dp, "get_rebuild_progress", lambda: {"running": False})
    r = client.post("/api/documents/scan-new")
    assert r.status_code == 200
    assert r.json()["status"] == "started"
    assert _wait_called(fake)


def test_documents_set_tag_calls_service(client, monkeypatch):
    _login_admin(client, monkeypatch)
    fake = _Recorder(ret=True)
    monkeypatch.setattr(documents_router, "set_tag", fake)
    r = client.post("/api/documents/doc123/tag", data={"tag": "Mechanism"})
    assert r.status_code == 200 and r.json()["tag"] == "Mechanism"
    assert fake.calls[0][0] == ("doc123", "Mechanism")


def test_documents_set_tag_unknown_is_400(client, monkeypatch):
    _login_admin(client, monkeypatch)
    def _raise(*a, **k):
        raise ValueError("unknown tag")
    monkeypatch.setattr(documents_router, "set_tag", _raise)
    r = client.post("/api/documents/doc123/tag", data={"tag": "Nope"})
    assert r.status_code == 400


def test_documents_set_tag_missing_doc_is_404(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(documents_router, "set_tag", _Recorder(ret=False))
    r = client.post("/api/documents/nope/tag", data={"tag": ""})
    assert r.status_code == 404


def test_documents_rename_calls_service(client, monkeypatch):
    _login_admin(client, monkeypatch)
    fake = _Recorder(ret={"old": "K/T/Manual/Electrical/a.pdf",
                          "new": "K/T/Manual/Electrical/b.pdf", "affected": 1, "is_dir": False})
    monkeypatch.setattr(documents_router, "rename_path", fake)
    r = client.post("/api/documents/rename",
                    data={"target": "K/T/Manual/Electrical/a.pdf", "new_name": "b.pdf"})
    assert r.status_code == 200 and r.json()["affected"] == 1
    assert fake.calls[0][0] == ("K/T/Manual/Electrical/a.pdf", "b.pdf")


def test_documents_rename_bad_path_is_400(client, monkeypatch):
    _login_admin(client, monkeypatch)
    from utils.exceptions import ProcessingError
    def _raise(*a, **k):
        raise ProcessingError("path อยู่นอกขอบเขต Documents/")
    monkeypatch.setattr(documents_router, "rename_path", _raise)
    r = client.post("/api/documents/rename", data={"target": "../x", "new_name": "y"})
    assert r.status_code == 400


def test_user_denied_documents_rename(client, monkeypatch):
    # rename เป็น admin-only (ไม่อยู่ใน is_user_allowed) → user โดน 403 ที่ middleware
    _login_user(client, monkeypatch)
    r = client.post("/api/documents/rename", data={"target": "a", "new_name": "b"})
    assert r.status_code == 403


# ───────────────────────── Knowledge: errors CRUD ─────────────────────────

def test_knowledge_error_create_calls_km(client, monkeypatch):
    _login_admin(client, monkeypatch)
    fake = _Recorder(ret={"code": "E-100", "status": "created"})
    monkeypatch.setattr(km, "error_create", fake)
    r = client.post("/api/knowledge/errors", json={"code": "E-100", "context": "test"})
    assert r.status_code == 200
    assert fake.called
    assert fake.calls[0][0][0] == "E-100"


def test_knowledge_error_update_calls_km(client, monkeypatch):
    _login_admin(client, monkeypatch)
    fake = _Recorder(ret={"code": "E-100", "status": "updated"})
    monkeypatch.setattr(km, "error_update", fake)
    r = client.put("/api/knowledge/errors/E-100", json={"code": "E-100", "context": "x"})
    assert r.status_code == 200
    assert fake.called
    assert fake.calls[0][0][0] == "E-100"


def test_knowledge_error_delete_calls_km(client, monkeypatch):
    _login_admin(client, monkeypatch)
    fake = _Recorder(ret=True)
    monkeypatch.setattr(km, "error_delete", fake)
    r = client.delete("/api/knowledge/errors/E-100")
    assert r.status_code == 200
    assert r.json()["status"] == "success"
    assert fake.called


def test_knowledge_error_delete_404_when_missing(client, monkeypatch):
    _login_admin(client, monkeypatch)
    fake = _Recorder(ret=False)  # km says "not found" → handler raises 404
    monkeypatch.setattr(km, "error_delete", fake)
    r = client.delete("/api/knowledge/errors/NOPE")
    assert r.status_code == 404
    assert fake.called


# ─────────────────── Knowledge: graph / troubleshooting / part-ya ───────────────────

def test_knowledge_graph_create_calls_km(client, monkeypatch):
    _login_admin(client, monkeypatch)
    fake = _Recorder(ret={"code": "G1"})
    monkeypatch.setattr(km, "graph_create", fake)
    r = client.post("/api/knowledge/graph", json={"code": "G1", "description": "d"})
    assert r.status_code == 200
    assert fake.called
    assert fake.calls[0][0][0] == "G1"


def test_knowledge_troubleshooting_create_calls_km(client, monkeypatch):
    _login_admin(client, monkeypatch)
    fake = _Recorder(ret={"name": "rule1"})
    monkeypatch.setattr(km, "ts_create", fake)
    r = client.post("/api/knowledge/troubleshooting", json={"name": "rule1"})
    assert r.status_code == 200
    assert fake.called
    assert fake.calls[0][0][0] == "rule1"


def test_knowledge_part_ya_set_calls_error_table(client, monkeypatch):
    _login_admin(client, monkeypatch)
    # Handler imports `error_table` lazily from `engines`; patch it there.
    fake = _Recorder(ret={"candidate": "PART-A", "ya": "YA-1"})
    monkeypatch.setattr(et, "part_ya_set", fake)
    r = client.post("/api/knowledge/part-ya", json={"candidate": "PART-A", "ya": "YA-1"})
    assert r.status_code == 200
    assert fake.called
    assert fake.calls[0][0][0] == "PART-A"


# ───────────────────────── Feedback (user-allowed) ─────────────────────────

def test_feedback_post_calls_engine_as_user(client, monkeypatch):
    _login_user(client, monkeypatch)
    fake = _Recorder(ret={"id": "fb1"})
    monkeypatch.setattr(fb_engine, "save_feedback", fake)
    r = client.post("/api/feedback", json={"rating": "up", "question": "q", "answer": "a"})
    assert r.status_code == 200
    assert r.json()["status"] == "success"
    assert fake.called
    assert fake.calls[0][1].get("rating") == "up"


def test_feedback_post_400_without_rating_or_comment(client, monkeypatch):
    _login_user(client, monkeypatch)
    # Validation rejects empty before any engine call; still patch to be safe.
    fake = _Recorder(ret={"id": "fb1"})
    monkeypatch.setattr(fb_engine, "save_feedback", fake)
    r = client.post("/api/feedback", json={"rating": "", "comment": ""})
    assert r.status_code == 400
    assert not fake.called  # never reached the engine


# ───────────────────────── Settings writes (config.set intercepted) ─────────────────────────

def _patch_config_set(monkeypatch):
    """Replace config.set with a recorder so config.json is NEVER written."""
    rec = _Recorder(ret=None)
    monkeypatch.setattr(run_web.config, "set", rec)
    return rec


def test_settings_llm_put_records_config_set(client, monkeypatch):
    _login_admin(client, monkeypatch)
    rec = _patch_config_set(monkeypatch)
    r = client.put("/api/settings/llm", json={"temperature": 0.2, "max_tokens": 2000})
    assert r.status_code == 200
    assert rec.called
    keys = {c[0][0] for c in rec.calls}
    assert {"ai.local.temperature", "ai.local.max_tokens"} <= keys


def test_settings_images_put_records_config_set(client, monkeypatch):
    _login_admin(client, monkeypatch)
    rec = _patch_config_set(monkeypatch)
    r = client.put("/api/settings/images", json={"refs_mode": "all"})
    assert r.status_code == 200
    assert r.json()["refs_mode"] == "all"
    keys = {c[0][0] for c in rec.calls}
    assert "images.refs_mode" in keys


def test_settings_search_put_records_config_set(client, monkeypatch):
    _login_admin(client, monkeypatch)
    rec = _patch_config_set(monkeypatch)
    r = client.put("/api/settings/search", json={"web_enabled": True, "web_mode": "fallback"})
    assert r.status_code == 200
    keys = {c[0][0] for c in rec.calls}
    assert {"search.web_enabled", "search.web_mode"} <= keys


def test_settings_ai_local_records_config_set(client, monkeypatch):
    _login_admin(client, monkeypatch)
    rec = _patch_config_set(monkeypatch)
    r = client.post("/api/settings/ai-local", json={"chat_model": "m"})
    assert r.status_code == 200
    keys = {c[0][0] for c in rec.calls}
    assert "ai.local.chat_model" in keys and "ai.local.base_url" not in keys


# ───────────────────────── Permission / auth guards ─────────────────────────

def test_user_denied_settings_llm_put(client, monkeypatch):
    _login_user(client, monkeypatch)
    rec = _patch_config_set(monkeypatch)  # belt-and-braces: even if it leaked, no write
    r = client.put("/api/settings/llm", json={"model": "gpt-4.1-mini"})
    assert r.status_code == 403
    assert not rec.called


def test_user_denied_knowledge_error_create(client, monkeypatch):
    _login_user(client, monkeypatch)
    fake = _Recorder()
    monkeypatch.setattr(km, "error_create", fake)
    r = client.post("/api/knowledge/errors", json={"code": "E-1"})
    assert r.status_code == 403
    assert not fake.called


def test_unauthenticated_settings_llm_put_401(client, monkeypatch):
    rec = _patch_config_set(monkeypatch)
    r = client.put("/api/settings/llm", json={"model": "gpt-4.1-mini"})
    assert r.status_code == 401
    assert not rec.called


def test_unauthenticated_documents_rebuild_401(client):
    r = client.post("/api/documents/rebuild")
    assert r.status_code == 401


# ───────────────────────── Guard: config.json untouched ─────────────────────────

def _config_path():
    return os.path.join(os.path.dirname(os.path.dirname(__file__)), "config.json")


def test_config_json_not_modified_by_settings_writes(client, monkeypatch):
    """End-to-end guard: drive several settings writes with config.set patched and
    confirm config.json's bytes are byte-for-byte identical before and after."""
    path = _config_path()
    before = None
    if os.path.exists(path):
        with open(path, "rb") as f:
            before = hashlib.sha256(f.read()).hexdigest()

    _login_admin(client, monkeypatch)
    rec = _patch_config_set(monkeypatch)
    assert client.put("/api/settings/llm", json={"temperature": 0, "max_tokens": 4000}).status_code == 200
    assert client.put("/api/settings/images", json={"refs_mode": "off"}).status_code == 200
    assert client.put("/api/settings/search", json={"web_enabled": True, "web_mode": "fallback"}).status_code == 200
    assert rec.called  # proves we intercepted the writes

    after = None
    if os.path.exists(path):
        with open(path, "rb") as f:
            after = hashlib.sha256(f.read()).hexdigest()
    assert before == after, "config.json must be unchanged by mocked settings writes"