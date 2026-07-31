"""ทุกหน้า Jinja ต้อง render ผ่าน _base.html ได้จริง (กัน regress จากการรื้อ
head boilerplate ไปไว้ base layout เดียว): 200 + มี marker ของหน้า + มี nav
(ยกเว้น login) + ไม่มี Jinja tag หลุดออกมาดิบ ๆ."""
import pytest
from fastapi.testclient import TestClient

import run_web


@pytest.fixture
def client():
    return TestClient(run_web.app)


def _login_admin(client, monkeypatch):
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "adminpw")
    monkeypatch.setenv("MTNBOT_USER_PASSWORD", "userpw")
    monkeypatch.delenv("MTNBOT_ADMIN_USERNAME", raising=False)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "adminpw"}).status_code == 200


# (path, ต้อง login ไหม, marker เฉพาะหน้า)
_PAGES = [
    ("/", True, 'x-data="homePage()"'),
    ("/chat", True, 'x-data="maintenanceAI()"'),
    ("/machines", True, 'x-data="machinesPage()"'),
    ("/settings", True, 'x-data="settingsPage()"'),
    ("/feedback", True, 'x-data="feedbackPage()"'),
    ("/sources", True, 'x-data="sourcesPage()"'),
    ("/documents", True, "hubTab"),
    ("/login", False, "loginForm"),
]


@pytest.mark.parametrize("path,needs_login,marker", _PAGES)
def test_page_renders_through_base_layout(client, monkeypatch, path, needs_login, marker):
    if needs_login:
        _login_admin(client, monkeypatch)
    r = client.get(path)
    assert r.status_code == 200, f"{path} -> {r.status_code}"
    html = r.text
    assert marker in html, f"{path}: missing page marker {marker!r}"
    assert "tailwind.css" in html                      # base head มาแล้ว
    assert "{%" not in html and "{{" not in html       # ไม่มี Jinja ดิบหลุด
    # จบเอกสารพอดี (machines มี '</html>' อีกตัวใน JS string ของ popup ปริ้น QR)
    assert html.rstrip().endswith("</html>")
    if path == "/login":
        assert "_nav" not in html and "alpine.min.js" not in html   # หน้า public: ไม่มี nav/Alpine
    else:
        assert 'id="sidebar"' in html or "$store.nav" in html       # sidebar drawer จาก _nav.html
        assert "alpine.min.js" in html
