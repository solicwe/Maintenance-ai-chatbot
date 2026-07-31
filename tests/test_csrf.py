"""CSRF origin check — loopback (localhost) must always pass.

When MTNBOT_ALLOWED_ORIGINS is set to the production origin only, running the app
locally (http://localhost:8777) made every mutating POST 403 because the dev
Origin isn't in the allow-list. A loopback Origin can only be sent by a browser
on the SAME machine, so a remote CSRF attacker can't forge it — it's safe to
always allow, which keeps local dev working without listing every dev port while
production still requires its real origin.
"""
import run_web


class _Req:
    def __init__(self, method, origin=None, referer=None, host="192.168.1.50:8777", fwd_host=None):
        self.method = method
        self.headers = {}
        if origin:
            self.headers["origin"] = origin
        if referer:
            self.headers["referer"] = referer
        if host:
            self.headers["host"] = host
        if fwd_host:
            self.headers["x-forwarded-host"] = fwd_host


def test_csrf_allows_loopback_origin(monkeypatch):
    monkeypatch.setattr(run_web, "_ALLOWED_ORIGINS", {"https://app.example.com"})
    assert run_web._csrf_ok(_Req("POST", origin="http://localhost:8777")) is True
    assert run_web._csrf_ok(_Req("POST", origin="http://127.0.0.1:8777")) is True


def test_csrf_still_blocks_foreign_origin(monkeypatch):
    monkeypatch.setattr(run_web, "_ALLOWED_ORIGINS", {"https://app.example.com"})
    assert run_web._csrf_ok(_Req("POST", origin="https://evil.example")) is False


def test_csrf_allows_configured_production_origin(monkeypatch):
    monkeypatch.setattr(run_web, "_ALLOWED_ORIGINS", {"https://app.example.com"})
    assert run_web._csrf_ok(_Req("POST", origin="https://app.example.com")) is True


# ── default posture (no allow-list): same-origin is ENFORCED, not opt-in ──────

def test_unconfigured_blocks_cross_site_origin(monkeypatch):
    # LAN install ที่ไม่ได้ตั้ง MTNBOT_ALLOWED_ORIGINS: หน้าเว็บ attacker ที่ origin
    # อื่นยิง POST เข้ามา ต้องโดน block (เดิม return True เฉย ๆ = opt-in)
    monkeypatch.setattr(run_web, "_ALLOWED_ORIGINS", set())
    assert run_web._csrf_ok(_Req("POST", origin="https://evil.example",
                                 host="192.168.1.50:8777")) is False


def test_unconfigured_allows_same_origin(monkeypatch):
    monkeypatch.setattr(run_web, "_ALLOWED_ORIGINS", set())
    assert run_web._csrf_ok(_Req("POST", origin="http://192.168.1.50:8777",
                                 host="192.168.1.50:8777")) is True


def test_unconfigured_allows_forwarded_host_match(monkeypatch):
    # หลัง reverse proxy (IIS): Host ถูกเขียนทับเป็น localhost แต่ X-Forwarded-Host
    # คือโดเมนจริง — ต้องผ่าน
    monkeypatch.setattr(run_web, "_ALLOWED_ORIGINS", set())
    assert run_web._csrf_ok(_Req("POST", origin="https://app.example.com",
                                 host="localhost:8777", fwd_host="app.example.com")) is True


def test_unconfigured_allows_non_browser_client(monkeypatch):
    # ไม่มี Origin/Referer (curl/สคริปต์) → ไม่ใช่ CSRF จาก browser — ผ่านเหมือนเดิม
    monkeypatch.setattr(run_web, "_ALLOWED_ORIGINS", set())
    assert run_web._csrf_ok(_Req("POST")) is True


def test_unconfigured_allows_loopback(monkeypatch):
    monkeypatch.setattr(run_web, "_ALLOWED_ORIGINS", set())
    assert run_web._csrf_ok(_Req("POST", origin="http://localhost:8777",
                                 host="192.168.1.50:8777")) is True
