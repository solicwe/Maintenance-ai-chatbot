"""PUT /api/settings/prompts — บันทึก system prompt สองตัว (ละเอียด/ตรงตัว).
ต้องกัน prompt ว่าง (400 เดิม) และ prompt ยักษ์ (400 ใหม่ — กันวางเอกสารทั้งไฟล์
โดยไม่ตั้งใจ ที่ทำให้โมเดลเล็กพัง/context ล้น). Admin-only."""
import pytest
from fastapi.testclient import TestClient

import run_web
from engines import prompt_store


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(prompt_store, "PROMPTS_PATH", str(tmp_path / "custom_prompts.json"))
    return TestClient(run_web.app)


def _login_admin(client, monkeypatch):
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "adminpw")
    monkeypatch.delenv("MTNBOT_ADMIN_USERNAME", raising=False)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "adminpw"}).status_code == 200


def test_prompts_put_ok(client, monkeypatch):
    _login_admin(client, monkeypatch)
    r = client.put("/api/settings/prompts", json={"detailed": "D", "concise": "C"})
    assert r.status_code == 200
    assert prompt_store.get_system_prompt("concise") == "C"


def test_prompts_put_rejects_empty(client, monkeypatch):
    _login_admin(client, monkeypatch)
    r = client.put("/api/settings/prompts", json={"detailed": "  ", "concise": "C"})
    assert r.status_code == 400


def test_prompts_put_rejects_oversized_with_thai_message(client, monkeypatch):
    _login_admin(client, monkeypatch)
    big = "x" * (prompt_store.MAX_PROMPT_CHARS + 1)
    r = client.put("/api/settings/prompts", json={"detailed": big, "concise": "C"})
    assert r.status_code == 400
    assert f"{prompt_store.MAX_PROMPT_CHARS:,}" in r.json()["detail"]   # บอกเพดานให้ผู้ใช้รู้


def test_prompts_put_user_denied(client, monkeypatch):
    monkeypatch.setenv("MTNBOT_USER_PASSWORD", "userpw")
    monkeypatch.delenv("MTNBOT_USER_USERNAME", raising=False)
    assert client.post("/api/auth/login", json={"username": "user", "password": "userpw"}).status_code == 200
    assert client.put("/api/settings/prompts", json={"detailed": "D", "concise": "C"}).status_code == 403
