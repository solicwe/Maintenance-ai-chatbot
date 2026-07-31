"""ปุ่ม "ทดสอบการเชื่อมต่อ" (POST /api/settings/test-connection) ต้องบอก "สาเหตุจริง"
ของแต่ละบริการ ไม่ใช่แค่ "ต่อไม่ได้" ก้อนเดียว — แยก ต่อ endpoint ไม่ได้ / ไม่พบโมเดล /
timeout / auth เพื่อให้ผู้ดูแลแก้ถูกจุด (เหตุจริง: chat ล่มเพราะ 'Connection error'
ขณะที่ embed/vision ต่อได้ = คนละ endpoint/โมเดล ไม่ใช่เน็ตทั้งระบบ)."""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import run_web
from routers import settings as st


# ── classifier ────────────────────────────────────────────────────────────────

def test_conn_error_reason_classifies_each_failure():
    assert "เชื่อมต่อ" in st._conn_error_reason(Exception("Connection error."))
    # 404 "model does not exist" (เคสจริงบน server: ชื่อโมเดลไม่ตรง)
    assert "ชื่อโมเดล" in st._conn_error_reason(
        Exception("Error code: 404 - {'error': {'message': 'The model `Qwen/Qwen3.6-35B-A3B-FP8` does not exist.'}}"))
    assert "ชื่อโมเดล" in st._conn_error_reason(Exception("The model `X` does not exist"))
    assert "timeout" in st._conn_error_reason(Exception("Request timed out")).lower()
    assert "API_KEY" in st._conn_error_reason(Exception("Error code: 401 - invalid api key"))
    # เคสอื่น → คืนข้อความจริงแบบสั้น (ไม่ใช่ "ต่อไม่ได้" ลอย ๆ)
    assert "boom" in st._conn_error_reason(Exception("weird boom xyz"))


def test_conn_error_reason_502_gateway_strips_html_and_points_at_upstream():
    # เคสจริงบน server: nginx คืนหน้า HTML 502 — ต้องไม่พ่น HTML ดิบ และต้องบอกว่า
    # "proxy ต่อได้ แต่ตัวโมเดล (upstream) ล่ม" (แก้คนละทางกับชื่อโมเดลผิด)
    html502 = ("<html>\n<head><title>502 Bad Gateway</title></head>\n<body>\n"
               "<center><h1>502 Bad Gateway</h1></center>\n<hr><center>nginx/1.30.2</center>\n</body>\n</html>")
    r = st._conn_error_reason(Exception(html502))
    assert "<" not in r and "html" not in r.lower()      # HTML ถูกตัดทิ้ง
    assert "upstream" in r or "โมเดล" in r
    # 503 / 504 ก็เข้าเคสเดียวกัน
    assert st._conn_error_reason(Exception("503 Service Temporarily Unavailable")) == r or "upstream" in st._conn_error_reason(Exception("503 Service Temporarily Unavailable"))


# ── endpoint ──────────────────────────────────────────────────────────────────

@pytest.fixture
def client():
    return TestClient(run_web.app)


def _login_admin(client, monkeypatch):
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "adminpw")
    monkeypatch.delenv("MTNBOT_ADMIN_USERNAME", raising=False)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "adminpw"}).status_code == 200


class _ChatBoom:
    def __init__(self, exc):
        self._exc = exc
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        raise self._exc


def test_chat_failure_surfaces_real_reason(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(st, "get_client", lambda: _ChatBoom(Exception("Connection error.")))
    monkeypatch.setattr(st, "get_model", lambda: "Qwen/Qwen3.6-35B-A3B-FP8")
    # embed + vision: ให้ผ่านเพื่อโฟกัสข้อความของ chat
    monkeypatch.setattr("engines.llm_client.get_embeddings",
                        lambda: SimpleNamespace(embed_query=lambda t: [0.0] * 4096))
    monkeypatch.setattr("engines.llm_client.get_vision_model", lambda: "")
    r = client.post("/api/settings/test-connection")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "partial"          # chat ล้ม แต่ embed ผ่าน
    assert "💬 Chat" in body["message"]
    assert "เชื่อมต่อ" in body["message"]        # โชว์สาเหตุจริง ไม่ใช่ "ต่อไม่ได้"
    assert "❌" in body["message"] and "✅" in body["message"]
