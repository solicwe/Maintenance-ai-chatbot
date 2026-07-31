"""Session ต้อง "ตาย" เมื่อรหัสผ่านของบัญชีนั้นเปลี่ยน — ช่องโหว่เดิม: ถ้า
MTNBOT_SECRET_KEY ตั้งค่าคงที่ (แนะนำใน production กัน login หลุดตอน restart) cookie
เก่าจะยังใช้ได้แม้เปลี่ยนรหัสไปแล้ว. แก้โดยผูก session กับ signature ของ credential
ปัจจุบัน (HMAC ด้วย secret key ไม่ใช่รหัสดิบ) แล้วตรวจใน auth_guard ทุก request."""
import pytest
from fastapi.testclient import TestClient

import run_web
from utils import auth


@pytest.fixture
def client():
    return TestClient(run_web.app)


# ── session_pw_sig (unit) ─────────────────────────────────────────────────────

def test_sig_changes_when_env_password_changes(monkeypatch):
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "pw-A")
    monkeypatch.delenv("MTNBOT_ADMIN_USERNAME", raising=False)
    sig_a = auth.session_pw_sig("admin")
    assert sig_a and sig_a != "admin"                    # ไม่ใช่รหัสดิบ + ไม่ว่าง
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "pw-B")
    assert auth.session_pw_sig("admin") != sig_a         # เปลี่ยนรหัส → sig เปลี่ยน


def test_sig_empty_when_account_disabled_or_unknown(monkeypatch):
    monkeypatch.delenv("MTNBOT_ADMIN_PASSWORD", raising=False)
    assert auth.session_pw_sig("admin") == ""            # รหัสไม่ตั้ง = บัญชีปิด
    assert auth.session_pw_sig("nobody") == ""
    assert auth.session_pw_sig("") == ""


def test_sig_distinguishes_admin_and_user(monkeypatch):
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "same")
    monkeypatch.setenv("MTNBOT_USER_PASSWORD", "same")
    monkeypatch.delenv("MTNBOT_ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("MTNBOT_USER_USERNAME", raising=False)
    # รหัสเหมือนกันแต่คนละ role → sig ต้องต่างกัน (material มี prefix role)
    assert auth.session_pw_sig("admin") != auth.session_pw_sig("user")


# ── auth_guard (integration) ──────────────────────────────────────────────────

def test_session_dies_when_password_changed(client, monkeypatch):
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "orig-pw")
    monkeypatch.delenv("MTNBOT_ADMIN_USERNAME", raising=False)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "orig-pw"}).status_code == 200
    # cookie ใช้ได้ตอนรหัสยังเดิม
    assert client.get("/api/auth/me").json()["role"] == "admin"

    # แอดมินเปลี่ยนรหัส (เช่นหลัง restart ด้วยรหัสใหม่) — cookie เก่าต้องใช้ไม่ได้แล้ว
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "new-pw")
    r = client.get("/api/settings/prompts")
    assert r.status_code == 401
    assert "เข้าสู่ระบบใหม่" in r.json()["detail"]      # บอกเหตุ: รหัสถูกเปลี่ยน
    # request ถัดไปก็ยังถูกบล็อก (session ถูกล้างไปแล้ว)
    assert client.get("/api/settings/prompts").status_code == 401


def test_session_survives_when_password_unchanged(client, monkeypatch):
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "stable-pw")
    monkeypatch.delenv("MTNBOT_ADMIN_USERNAME", raising=False)
    client.post("/api/auth/login", json={"username": "admin", "password": "stable-pw"})
    # หลาย request ติดกัน รหัสไม่เปลี่ยน → ยังเข้าได้ปกติ
    for _ in range(3):
        assert client.get("/api/auth/me").json()["role"] == "admin"
