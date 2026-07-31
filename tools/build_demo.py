#!/usr/bin/env python
"""Build the static demo site into docs/ (served by GitHub Pages).

Renders the REAL Jinja templates with a stub request + demo session, rewrites the
server-side routes to plain .html files, and injects tools/demo_assets/mock-api.js
so every /api/* call is answered client-side. No backend is needed to view it.

    python tools/build_demo.py

Output: docs/  →  enable Pages with "Deploy from a branch: main /docs".
"""
from __future__ import annotations

import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from jinja2 import Environment, FileSystemLoader, select_autoescape  # noqa: E402

OUT = os.path.join(ROOT, "docs")
ASSETS = os.path.join(ROOT, "tools", "demo_assets")

# route path (as used in templates/nav) → output file
ROUTE_FILE = {
    "/": "index.html",
    "/chat": "chat.html",
    "/machines": "machines.html",
    "/documents": "documents.html",
    "/sources": "sources.html",
    "/feedback": "feedback.html",
    "/settings": "settings.html",
    "/login": "login.html",
}

# output file → (template, extra context)
PAGES = [
    ("index.html", "home.html", {}),
    ("chat.html", "index.html", {"default_answer_style": "concise"}),
    ("machines.html", "machines.html", {}),
    ("documents.html", "documents.html", {}),
    ("sources.html", "sources.html", {}),
    ("feedback.html", "feedback.html", {}),
    ("settings.html", "settings.html", {}),
    ("login.html", "login.html", {}),
]


# ── Stub request (mimics the few Starlette attributes templates touch) ────────
class _Scope(dict):
    __getattr__ = dict.get


class _State:
    csp_nonce = "demo"


class StubRequest:
    """Just enough of starlette.Request for the templates: scope.root_path,
    state.csp_nonce, and a session dict (rendered as the admin role so the demo
    shows the full menu)."""

    def __init__(self) -> None:
        # "." keeps every asset URL relative, so the site works under
        # https://<user>.github.io/<repo>/ without knowing the repo name.
        self.scope = _Scope(root_path=".")
        self.state = _State()
        self.session = {"role": "admin", "username": "demo-admin", "emp_id": "", "emp_name": ""}
        self.url = type("U", (), {"path": "/"})()


def render_all() -> dict:
    env = Environment(
        loader=FileSystemLoader(os.path.join(ROOT, "templates")),
        autoescape=select_autoescape(["html", "xml"]),
    )
    env.globals["asset_version"] = "demo"
    req = StubRequest()
    out = {}
    for name, template, ctx in PAGES:
        out[name] = env.get_template(template).render(request=req, **ctx)
    return out


# ── Post-processing: server routes → static files ────────────────────────────
# Longest paths first so "/machines" isn't shortened by a "/" rule.
_ROUTE_ORDER = sorted(ROUTE_FILE, key=len, reverse=True)

_ISACTIVE_SRC = """isActive(path) {
                const cur = (window.location.pathname || '/').replace(/\\/+$/, '') || '/';
                const full = (ROOT + path).replace(/\\/+$/, '') || '/';
                return cur === full;
            },"""

_ISACTIVE_DEMO = """isActive(path) {
                // static demo: routes are plain .html files
                const file = (window.location.pathname.split('/').pop() || 'index.html') || 'index.html';
                const want = (path === '/') ? 'index.html' : path.replace(/^\\//, '') + '.html';
                return file === want;
            },"""

# Toast, not a permanent overlay: pointer-events:none guarantees it can never sit on
# top of a control (the send button lives in the same corner), and it fades itself out.
_BADGE = """
<div id="demo-badge" style="position:fixed;right:12px;bottom:12px;z-index:9999;
     pointer-events:none;opacity:1;transition:opacity .6s ease;
     font:500 12px/1.35 system-ui,-apple-system,'Segoe UI',sans-serif;
     background:#0f1830;color:#e2e8f0;border:1px solid rgba(255,255,255,.15);
     border-radius:10px;padding:8px 12px;box-shadow:0 4px 16px rgba(0,0,0,.25);
     max-width:240px">
  <strong style="color:#a5b4fc">DEMO</strong> — หน้าตัวอย่างแบบ static<br>
  <span style="color:#94a3b8">ข้อมูลเป็นตัวอย่าง ไม่ได้ต่อเซิร์ฟเวอร์จริง</span>
</div>
<script>
  document.title = '[DEMO] ' + document.title;
  setTimeout(function () {
    var b = document.getElementById('demo-badge');
    if (!b) return;
    b.style.opacity = '0';
    setTimeout(function () { b.remove(); }, 700);
  }, 7000);
</script>
"""


def postprocess(html: str) -> str:
    # 1) nav links: href="./chat" → href="chat.html"  (href="./" → index.html)
    #    Only href attributes are touched — a blanket replace of the "." literal
    #    would corrupt ordinary JS such as split('.').
    for route in _ROUTE_ORDER:
        if route == "/":
            continue
        html = html.replace('href=".%s"' % route, 'href="%s"' % ROUTE_FILE[route])
    html = html.replace('href="./"', 'href="index.html"')
    html = html.replace('href="."', 'href="index.html"')

    # 2) JS page navigation: ROOT + '/chat?...' → 'chat.html?...'
    for route in _ROUTE_ORDER:
        if route == "/":
            continue
        target = ROUTE_FILE[route]
        html = html.replace("ROOT + '%s'" % route, "'%s'" % target)
        html = html.replace("ROOT + '%s?" % route, "'%s?" % target)

    # 3) active-link highlight compares filenames in the static build
    html = html.replace(_ISACTIVE_SRC, _ISACTIVE_DEMO)

    # 4) post-login / home redirects
    html = html.replace("window.location.href = ROOT + '/'", "window.location.href = 'index.html'")
    html = html.replace('window.location.href = ROOT + "/"', "window.location.href = 'index.html'")

    # 5) mock API must be installed before Alpine / page scripts run
    html = html.replace("<head>", '<head>\n    <script src="demo/mock-api.js"></script>', 1)

    # 6) demo badge — anchor on the LAST </body>. machines.html builds a printable
    #    QR page with w.document.write('...</body></html>'), so the first match is
    #    inside a JS string literal; injecting there would break the script.
    cut = html.rfind("</body>")
    if cut >= 0:
        html = html[:cut] + _BADGE + html[cut:]
    return html


def main() -> int:
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT, exist_ok=True)

    pages = render_all()
    for name, html in pages.items():
        with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
            f.write(postprocess(html))

    # static assets (css/js/fonts/img) exactly as the app serves them
    shutil.copytree(os.path.join(ROOT, "static"), os.path.join(OUT, "static"))

    os.makedirs(os.path.join(OUT, "demo"), exist_ok=True)
    shutil.copyfile(os.path.join(ASSETS, "mock-api.js"), os.path.join(OUT, "demo", "mock-api.js"))

    # tell GitHub Pages not to run Jekyll (it would skip files starting with "_")
    open(os.path.join(OUT, ".nojekyll"), "w").close()

    print("built %d pages into docs/" % len(pages))
    for name in sorted(pages):
        print("  docs/%s" % name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
