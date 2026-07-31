"""CSP hardening: script-src must authorize inline scripts with a per-request
nonce instead of the blanket 'unsafe-inline' (which lets an injected <script>
payload run — the classic stored-XSS vector). 'unsafe-eval' is intentionally
kept for now (the vendored Alpine build needs it); migrating that away requires
the Alpine CSP build (a separate, larger task).
"""
import re

from fastapi.testclient import TestClient

import run_web


def _script_src(csp: str) -> str:
    m = re.search(r"script-src ([^;]+)", csp)
    assert m, f"no script-src in CSP: {csp}"
    return m.group(1)


def test_script_src_uses_nonce_not_unsafe_inline():
    c = TestClient(run_web.app)
    r = c.get("/login")               # public page WITH an inline <script>
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    src = _script_src(csp)
    # the dangerous blanket allowance is gone …
    assert "'unsafe-inline'" not in src, src
    # … replaced by a real nonce …
    m = re.search(r"'nonce-([A-Za-z0-9_-]+)'", src)
    assert m, src
    nonce = m.group(1)
    # … and that exact nonce authorizes the page's inline <script>.
    assert f'nonce="{nonce}"' in r.text


def test_csp_nonce_is_per_request_not_static():
    c = TestClient(run_web.app)
    n1 = re.search(r"'nonce-([^']+)'", c.get("/login").headers["content-security-policy"]).group(1)
    n2 = re.search(r"'nonce-([^']+)'", c.get("/login").headers["content-security-policy"]).group(1)
    assert n1 != n2, "nonce must be freshly generated per request"
