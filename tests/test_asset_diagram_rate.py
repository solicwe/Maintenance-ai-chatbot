"""/api/asset/diagram ต้องมี rate limit เหมือน endpoint ไฟล์พี่น้อง
(page-image / manual/file) — เดิมเป็นตัวเดียวที่อ่านไฟล์จากดิสก์ได้ไม่จำกัด."""
import pytest
from fastapi.testclient import TestClient

import run_web


@pytest.fixture
def client():
    return TestClient(run_web.app)


def _login_admin(client, monkeypatch):
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "adminpw")
    monkeypatch.delenv("MTNBOT_ADMIN_USERNAME", raising=False)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "adminpw"}).status_code == 200


def test_asset_diagram_rate_limited(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(run_web, "_img_rate_ok", lambda sid: False)
    r = client.get("/api/asset/diagram?file=x.svg")
    assert r.status_code == 429


def test_asset_diagram_still_404_when_not_limited(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(run_web, "_img_rate_ok", lambda sid: True)
    r = client.get("/api/asset/diagram?file=no-such-file.svg")
    assert r.status_code == 404
