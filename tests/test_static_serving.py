"""Static assets must serve correctly behind a prefix-STRIPPING reverse proxy.

Production shape: IIS forwards `/AI_CHATBOT/*` -> `localhost:8777/*` (it STRIPS the
prefix) while the app sets `root_path=/AI_CHATBOT` (for URL generation in templates).

Regression: with a StaticFiles *mount* + root_path, Starlette derived the on-disk
lookup as `static/static/...` and 404'd EVERY asset (CSS/JS/img). The browser saw
that JSON 404 as: "Refused to apply style ... MIME type ('application/json') ...
strict MIME checking is enabled" (because of the nosniff header). Pages still worked,
so the breakage was static-only. See the `/static/{path}` route in run_web.py.

`TestClient(app, root_path="/AI_CHATBOT")` reproduces the exact production shape
(prefix already stripped from the path, root_path set) deterministically — independent
of whether a developer `.env` happens to set ROOT_PATH.
"""
from fastapi.testclient import TestClient

import run_web


def _client_behind_stripping_proxy():
    return TestClient(run_web.app, root_path="/AI_CHATBOT")


def test_static_css_served_with_root_path():
    c = _client_behind_stripping_proxy()
    r = c.get("/static/css/tailwind.css")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/css")


def test_static_js_served_with_root_path():
    c = _client_behind_stripping_proxy()
    r = c.get("/static/js/chat.js")
    assert r.status_code == 200, r.text
    # nosniff is set app-wide, so the JS MIME must be a real script type
    assert "javascript" in r.headers["content-type"]


def test_static_image_served_with_root_path():
    c = _client_behind_stripping_proxy()
    r = c.get("/static/img/logo-bot.svg")
    assert r.status_code == 200
    assert "svg" in r.headers["content-type"]


def test_static_missing_file_404():
    c = _client_behind_stripping_proxy()
    assert c.get("/static/css/does-not-exist.css").status_code == 404


def test_static_traversal_does_not_leak_config():
    c = _client_behind_stripping_proxy()
    r = c.get("/static/%2e%2e/config.json")
    # Must never serve the app config, whether blocked (404) or normalized away.
    assert "vector_db_path" not in r.text
