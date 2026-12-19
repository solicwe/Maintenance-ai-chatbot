from fastapi import FastAPI, Request, HTTPException
from fastapi.templating import Jinja2Templates
from fastapi.responses import StreamingResponse, RedirectResponse, JSONResponse, Response, FileResponse
from starlette.middleware.sessions import SessionMiddleware
from pydantic import BaseModel
from typing import Any, Optional
from contextlib import asynccontextmanager
import io
import os
import time
import uuid
import secrets
import threading
import mimetypes
import uvicorn
from config import config
from utils.logger import logger
from utils.conversation_memory import get_memory, clear_memory
from utils import auth, audit
from engines.llm_client import get_model, check_health
from utils import metrics

# ── Custom Prompts (editable via UI) — shared store in engines/prompt_store.py
# (used by the chat handler here AND the settings/prompts endpoints). ──────────
from services.chat_pipeline import event_stream


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """App startup hook (replaces the deprecated @app.on_event("startup")).

    Raise Starlette's threadpool limit: blocking route handlers (LLM/RAG/SQLite)
    run in that threadpool, capped at 40 by default. Raise it so a single worker
    can serve many more concurrent (mostly I/O-bound) requests. Tune with
    MTNBOT_THREADPOOL."""
    try:
        import anyio.to_thread
        n = int(os.getenv("MTNBOT_THREADPOOL", "200"))
        anyio.to_thread.current_default_thread_limiter().total_tokens = n
        logger.info(f"Threadpool limit set to {n}")
    except Exception as _e:
        logger.warning(f"Could not raise threadpool limit: {_e}")
    # ย้ายโครงเอกสารเก่า manual/ -> Documents/ ครั้งเดียวตอน boot (idempotent)
    try:
        from utils.doc_migration import migrate_documents_layout
        migrate_documents_layout()
    except Exception as _e:
        logger.warning(f"Documents layout migration skipped: {_e}")
    yield


# root_path from env so it works no matter how the app is launched — `python
# run_web.py` (__main__ also passes it to uvicorn) OR a panel running
# `uvicorn run_web:app` directly. Set ROOT_PATH=/AI_CHATBOT behind the IIS proxy.
app = FastAPI(title="Industrial Maintenance AI", version="1.3.0",
              root_path=os.environ.get("ROOT_PATH", ""),
              lifespan=_lifespan)

# ── Auth guard ────────────────────────────────────────────────────────
# A single HTTP middleware enforces authentication for the whole app:
#  - public paths (login, health, static) pass through
#  - no valid session  → 401 for /api/*, redirect to /login for pages
#  - logged-in but not admin → 403 on admin-only (mutating) endpoints
# The frontend is served same-origin, so no CORS middleware is needed.
# (Passwords come ONLY from MTNBOT_ADMIN_PASSWORD / MTNBOT_USER_PASSWORD; an
# unset one disables that account. Surfaced by auth.security_warnings() below.)


# Master production switch. MTNBOT_ENV=production flips the security defaults
# below to fail-closed (Secure cookie + refuse to start on built-in passwords)
# and makes a missing CSRF allow-list a loud startup warning. Each individual
# MTNBOT_* override still wins, so dev/LAN is unchanged unless you opt in.
from utils.runtime_env import is_production, https_only as _decide_https_only, require_non_default_pw, resolve_workers
_PRODUCTION = is_production()


# ── CSRF (defense-in-depth) ───────────────────────────────────────────
# Origin/Referer check on state-changing requests. With MTNBOT_ALLOWED_ORIGINS
# set (comma-separated, e.g. "https://server,https://server/AI_CHATBOT") only
# those origins (+ loopback) pass — strict mode for production. WITHOUT it,
# plain same-origin is still ENFORCED (Origin host must equal the request's
# Host / X-Forwarded-Host) instead of allowing everything — SameSite=Lax on the
# cookie remains the second layer. See the DEPLOY go-live checklist.
_ALLOWED_ORIGINS = {o.strip().rstrip("/") for o in os.getenv("MTNBOT_ALLOWED_ORIGINS", "").split(",") if o.strip()}
_MUTATING_METHODS = {"POST", "PUT", "DELETE", "PATCH"}
# High-frequency, non-state-changing POSTs we don't want flooding the audit log.
_AUDIT_SKIP = {"/api/chat", "/api/chat/stream", "/api/clear-history", "/api/faq"}
# Endpoints the frontend polls BEFORE login — don't log these as access_denied
# (every first page-load hits them; logging would flood the gate log with noise).
_DENY_AUDIT_SKIP = {"/api/auth/me", "/api/health"}


def _csrf_ok(request: Request) -> bool:
    if request.method not in _MUTATING_METHODS:
        return True
    origin = (request.headers.get("origin") or "").strip()
    if not origin:
        ref = (request.headers.get("referer") or "").strip()
        if not ref:
            return True  # no Origin/Referer (non-browser client)
        from urllib.parse import urlparse
        p = urlparse(ref)
        origin = f"{p.scheme}://{p.netloc}"
    o = origin.rstrip("/")
    if _ALLOWED_ORIGINS and o in _ALLOWED_ORIGINS:
        return True
    # Loopback origins (localhost / 127.0.0.1 / ::1) can only be sent by a browser
    # on the SAME machine pointing at this app — a remote CSRF attacker's page can't
    # forge them. Always allow so local dev works without listing every dev port,
    # while production still requires its real origin in MTNBOT_ALLOWED_ORIGINS.
    from urllib.parse import urlparse as _urlparse
    parsed = _urlparse(o)
    host = (parsed.hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    if _ALLOWED_ORIGINS:
        return False        # strict mode: allow-list + loopback only
    # Allow-list NOT configured → enforce plain same-origin (used to allow
    # everything and lean on SameSite=Lax alone). A same-origin browser POST
    # carries an Origin whose host equals the request's Host — or, behind a
    # reverse proxy that rewrites Host, the X-Forwarded-Host it forwards.
    req_hosts = set()
    for raw in (request.headers.get("x-forwarded-host"), request.headers.get("host")):
        h = (raw or "").split(",")[0].strip().lower()
        if h:
            req_hosts.add(h)
            req_hosts.add(h.rsplit(":", 1)[0])   # host without port
    return (parsed.netloc or "").lower() in req_hosts or host in req_hosts


# ── Chat rate limit + request-size guard (anti-abuse / anti-DoS) ───────
# Sliding-window per session. Generous default so normal use isn't affected;
# it blocks runaway loops / spam that would overload the local AI server, and caps the
# request body so a huge attached image can't exhaust memory.
_RATE_MAX = int(os.getenv("MTNBOT_CHAT_RATE_MAX", "20"))            # chat requests / window
_IMG_RATE_MAX = int(os.getenv("MTNBOT_IMG_RATE_MAX", "240"))        # page-image reqs / window (a chat shows many)
_RATE_WINDOW = 60                                                  # seconds
_MAX_CHAT_BODY = int(os.getenv("MTNBOT_MAX_CHAT_MB", "15")) * 1024 * 1024
_rate_lock = threading.Lock()
_rate_hits: dict = {}
_img_rate_hits: dict = {}


def _rate_check(bucket: dict, sid: str, max_n: int) -> bool:
    """Sliding-window per-session rate check against the given bucket."""
    now = time.time()
    with _rate_lock:
        if len(bucket) > 2000:            # prune only STALE sessions, never wipe
            stale = [k for k, v in bucket.items()
                     if not any(now - t < _RATE_WINDOW for t in v)]
            for k in stale:
                del bucket[k]
        hits = [t for t in bucket.get(sid, []) if now - t < _RATE_WINDOW]
        if len(hits) >= max_n:
            bucket[sid] = hits
            return False
        hits.append(now)
        bucket[sid] = hits
        return True


def _rate_ok(sid: str) -> bool:
    return _rate_check(_rate_hits, sid, _RATE_MAX)


def _img_rate_ok(sid: str) -> bool:
    return _rate_check(_img_rate_hits, sid, _IMG_RATE_MAX)


# Login brute-force throttle: count FAILED attempts per (client-ip, username) in
# the sliding window and block once the cap is passed. Successful logins don't
# count. Keyed on the immediate peer (request.client.host) — not the spoofable
# X-Forwarded-For — plus the attempted username so one account under attack is
# throttled without locking out other users on a shared proxy IP.
_login_fail_hits: dict = {}
_LOGIN_FAIL_MAX = int(os.getenv("MTNBOT_LOGIN_FAIL_MAX", "8"))


def _login_key(request: Request, username: str) -> str:
    ip = (request.client.host if request.client else "") or "?"
    return ip + "|" + (username or "").strip().lower()[:64]


def _login_throttled(key: str) -> bool:
    now = time.time()
    with _rate_lock:
        hits = [t for t in _login_fail_hits.get(key, []) if now - t < _RATE_WINDOW]
        _login_fail_hits[key] = hits
        return len(hits) >= _LOGIN_FAIL_MAX


def _login_record_fail(key: str):
    now = time.time()
    with _rate_lock:
        if len(_login_fail_hits) > 4000:
            stale = [k for k, v in _login_fail_hits.items()
                     if not any(now - t < _RATE_WINDOW for t in v)]
            for k in stale:
                del _login_fail_hits[k]
        _login_fail_hits.setdefault(key, []).append(now)


def _chat_body_ok(http_request: Request) -> bool:
    """Reject an oversized chat request body (e.g. a huge attached image)."""
    try:
        clen = int(http_request.headers.get("content-length") or 0)
    except ValueError:
        return True
    return clen <= _MAX_CHAT_BODY


@app.middleware("http")
async def auth_guard(request: Request, call_next):
    # Behind the IIS reverse proxy, root_path = "/AI_CHATBOT" and request.url.path
    # includes that prefix. Strip it so the public-path / user-allowlist checks
    # (which use bare paths like "/login", "/chat") match. Redirects re-add it.
    path = request.url.path
    rp = request.scope.get("root_path", "")
    if rp and path.startswith(rp):
        path = path[len(rp):] or "/"
    if auth.is_public_path(path):
        return await call_next(request)

    role = request.session.get("role")
    if not role:
        # Security gate: record blocked API access attempts (no session). Skip the
        # benign pre-login polls and page redirects (every first visit hits those).
        if path.startswith("/api/") and path not in _DENY_AUDIT_SKIP:
            audit.record("access_denied", request, reason="no_session", status=401)
        if path.startswith("/api/"):
            return JSONResponse({"detail": "Authentication required"}, status_code=401)
        return RedirectResponse(url=request.scope.get("root_path", "") + "/login", status_code=303)

    # Bind the session to the account's CURRENT password: if it changed since login
    # (password rotated, or account disabled), the stored signature no longer matches
    # so this old cookie is rejected. Closes the hole where a fixed MTNBOT_SECRET_KEY
    # keeps stale cookies valid across a password change. (Sessions minted before
    # this check have no 'pwsig' → they're invalidated once, forcing a fresh login.)
    if request.session.get("pwsig") != auth.session_pw_sig(request.session.get("username", "")):
        request.session.clear()
        if path.startswith("/api/"):
            audit.record("access_denied", request, reason="stale_credential", status=401)
            return JSONResponse({"detail": "รหัสผ่านถูกเปลี่ยน กรุณาเข้าสู่ระบบใหม่"}, status_code=401)
        return RedirectResponse(url=request.scope.get("root_path", "") + "/login", status_code=303)

    # Admin → full access. User → restricted to the Home + Chat allowlist.
    if role != auth.ROLE_ADMIN and not auth.is_user_allowed(request.method, path):
        # A logged-in USER reaching for an admin-only area — always worth recording.
        audit.record("access_denied", request, reason="not_admin", status=403)
        if path.startswith("/api/"):
            return JSONResponse({"detail": "ต้องเป็น admin จึงจะเข้าถึงส่วนนี้ได้"}, status_code=403)
        return RedirectResponse(url=request.scope.get("root_path", "") + "/", status_code=303)

    # CSRF defense-in-depth on state-changing requests.
    if not _csrf_ok(request):
        audit.record("csrf_block", request)
        return JSONResponse({"detail": "CSRF origin check failed"}, status_code=403)

    response = await call_next(request)

    # Audit state-changing actions (skip the high-frequency chat endpoints).
    if request.method in _MUTATING_METHODS and path not in _AUDIT_SKIP:
        audit.record("mutate", request, status=response.status_code)
    return response


# SessionMiddleware is added LAST so it sits OUTERMOST and populates
# request.session before auth_guard runs.
# Secure (HTTPS-only) cookie: default OFF so plain-http LAN login still works (a
# Secure cookie is NOT stored over http://<lan-ip>). Auto-ON only when direct TLS
# is ACTUALLY active — cert+key both set AND present on disk, mirroring the uvicorn
# SSL check — so a partial/typo'd SSL config can't silently break login. Behind an
# HTTPS reverse proxy (or MTNBOT_ENV=production) set MTNBOT_HTTPS_ONLY=1 explicitly.
_ssl_cert_set = (os.getenv("MTNBOT_SSL_CERT") or "").strip()
_ssl_key_set = (os.getenv("MTNBOT_SSL_KEY") or "").strip()
_tls_active = bool(_ssl_cert_set and _ssl_key_set
                   and os.path.exists(_ssl_cert_set) and os.path.exists(_ssl_key_set))
# Explicit MTNBOT_HTTPS_ONLY wins; else Secure when TLS is active OR in production
# (behind the IIS/HTTPS proxy the browser hop is https, so a Secure cookie works).
_https_only = _decide_https_only(tls_active=_tls_active)
app.add_middleware(
    SessionMiddleware,
    secret_key=auth.get_secret_key(),
    https_only=_https_only,
    same_site="lax",
    max_age=12 * 60 * 60,  # 12h
)

# ── Security response headers (defense-in-depth) ──────────────────────
# Applied to EVERY response. Defined after SessionMiddleware so it sits
# outermost and wraps all responses (incl. auth redirects / 401s).
#  - CSP: scripts/images/connections restricted to same-origin. img-src 'self'
#    blocks data-exfiltration image beacons; connect-src 'self' blocks XHR
#    exfil; frame-ancestors 'none' blocks clickjacking. (Alpine is vendored
#    locally, so no external script origin is needed. 'unsafe-inline'/'eval'
#    remain for the inline <script> blocks + Alpine expressions — a P1 follow-up
#    moves those to nonces + the Alpine CSP build to drop them.)
#  - Google Fonts CSS/font origins are allowed (style/font only — not a data path).
#  - script-src authorizes our own inline <script> blocks with a PER-REQUEST nonce
#    (templates emit nonce="{{ request.state.csp_nonce }}") instead of the blanket
#    'unsafe-inline' — so an INJECTED inline script (the classic stored-XSS payload)
#    is refused. 'unsafe-eval' is still required by the vendored Alpine build's
#    expression evaluator; dropping it needs the Alpine CSP build (tracked P1).
def _csp(nonce: str) -> str:
    return (
        "default-src 'self'; "
        f"script-src 'self' 'nonce-{nonce}' 'unsafe-eval'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "form-action 'self'; "
        "frame-ancestors 'none'"
    )


@app.middleware("http")
async def security_headers(request: Request, call_next):
    # Generate the nonce BEFORE the handler runs (it sits outermost) so the
    # template can stamp the same value onto its inline <script> tags.
    nonce = secrets.token_urlsafe(16)
    request.state.csp_nonce = nonce
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = _csp(nonce)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    # HSTS is honored by browsers only over HTTPS; harmless over plain http.
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


# Production self-check: log (once, at import) anything still on an insecure
# default so it's visible in the service log even when not run from __main__.
for _w in auth.security_warnings():
    logger.warning(f"SECURITY: {_w}")

# Config sanity check: warn (never crash) on a malformed config.json value type —
# e.g. a string where an int is expected, which would silently break search/limits.
for _p in config.validate():
    logger.warning(f"CONFIG: {_p}")

# Make the error-table / Part↔YA data ready on boot (idempotent — the heavy
# import only runs when data/error_table_list.xlsx changed since the last import).
try:
    from engines import error_table as _error_table
    _error_table.ensure_loaded()
except Exception as _e:
    logger.warning(f"error_table ensure_loaded failed: {_e}")

# Extracted JSON-API routers (/api/knowledge, /documents, /settings, /feedback,
# /sources, /master-data, /breakdown, /mc) — see routers/__init__.py.
import routers
routers.register(app)

# Pre-warm the data-source adapter in the background (loads the ~60MB SQL mirror +
# builds the parts/PM lookup indexes) so the FIRST chat doesn't pay that cost.
# Non-blocking: a daemon thread, so a slow/missing mirror can't delay startup.
def _prewarm_sources():
    try:
        from engines.data_sources import get_source
        src = get_source()
        for _m in ("_stock_index", "_pm_index", "_bom_by_mc", "_bom_norm_index",
                   "_parts_norm_index", "_partsmc_by_mc", "_partsmc_norm_index"):
            fn = getattr(src, _m, None)
            if callable(fn):
                fn()
        logger.info("Data-source adapter pre-warmed (mirror + lookup indexes)")
    except Exception as e:
        logger.warning("Source pre-warm failed (will lazy-load on first use): %s", e)

threading.Thread(target=_prewarm_sources, name="prewarm-sources", daemon=True).start()

# Static files and templates
# Pin asset MIME types so they don't depend on the Windows registry, where .js /
# .css are sometimes mapped to text/plain — which, under our nosniff header, makes
# the browser REFUSE the stylesheet/script. (mimetypes.guess_type drives FileResponse.)
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("font/woff2", ".woff2")  # bundled Thai webfont

_STATIC_DIR = os.path.realpath("static")


@app.get("/static/{path:path}", name="static")
def serve_static(path: str):
    """Serve files from static/ via a plain route (NOT app.mount).

    Behind a prefix-STRIPPING reverse proxy (IIS: /AI_CHATBOT/* -> /*) WITH
    root_path=/AI_CHATBOT set, a StaticFiles *mount* inherits root_path and derives
    its on-disk lookup as 'static/static/...' -> 404 on EVERY asset (CSS/JS/img),
    which the browser surfaces as a bogus application/json MIME error under nosniff.
    A regular route matches the post-strip path directly and is immune to that
    interaction — works whether or not the proxy strips, root_path set or empty.
    See tests/test_static_serving.py.
    """
    full = os.path.realpath(os.path.join(_STATIC_DIR, path))
    # Confine to the static dir (block ../ traversal / symlink escape).
    if full != _STATIC_DIR and not full.startswith(_STATIC_DIR + os.sep):
        raise HTTPException(status_code=404)
    if not os.path.isfile(full):
        raise HTTPException(status_code=404)
    # Assets are cache-busted by ?v=<asset_version> in templates, so served files are
    # safe to cache long-term — avoids a conditional revalidation on every CSS/JS/font.
    return FileResponse(full, headers={"Cache-Control": "public, max-age=31536000, immutable"})


templates = Jinja2Templates(directory="templates")


def _asset_version() -> str:
    """Cache-busting tag for static JS/CSS: the newest mtime under static/, so a
    deploy that touches any asset changes the ?v= and browsers fetch the fresh file
    instead of a stale cached one. Computed once at startup."""
    latest = 0.0
    for root, _dirs, files in os.walk("static"):
        for fn in files:
            try:
                m = os.path.getmtime(os.path.join(root, fn))
                if m > latest:
                    latest = m
            except OSError:
                pass
    return str(int(latest))


# Exposed to every template as {{ asset_version }} (used in ?v= on <script>/<link>).
templates.env.globals["asset_version"] = _asset_version()


from utils.sessions import session_id as _session_id


# ── Auth routes ───────────────────────────────────────────────────────
@app.get("/login")
def login_page(request: Request):
    if request.session.get("role"):
        return RedirectResponse(url=request.scope.get("root_path", "") + "/", status_code=303)
    return templates.TemplateResponse(request=request, name="login.html")


class LoginRequest(BaseModel):
    username: str = ""
    password: str


@app.post("/api/auth/login")
def auth_login(request: Request, body: LoginRequest):
    lk = _login_key(request, body.username)
    if _login_throttled(lk):
        audit.record("login_fail", request, username_len=len((body.username or "").strip()), throttled=True)
        raise HTTPException(status_code=429, detail="พยายามเข้าสู่ระบบบ่อยเกินไป กรุณารอสักครู่แล้วลองใหม่")
    role = auth.verify_login(body.username, body.password)
    if not role:
        _login_record_fail(lk)
        logger.warning("Failed login attempt")
        # Log only the attempted-username LENGTH, never its value: users often
        # type their password into the username box, and the raw value would then
        # be persisted in cleartext in the audit log.
        audit.record("login_fail", request, username_len=len((body.username or "").strip()))
        raise HTTPException(status_code=401, detail="ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง")
    request.session["role"] = role
    request.session["username"] = body.username.strip()
    request.session["sid"] = uuid.uuid4().hex
    # Bind this session to the current password so a later password change / account
    # disable invalidates it (checked in auth_guard). See auth.session_pw_sig.
    request.session["pwsig"] = auth.session_pw_sig(body.username.strip())
    logger.info(f"Login success (user={body.username.strip()}, role={role})")
    audit.record("login_ok", request, role=role, username=body.username.strip())
    return {"status": "success", "role": role}


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    audit.record("logout", request)
    clear_memory(_session_id(request))
    request.session.clear()
    return {"status": "success"}


@app.get("/api/auth/me")
def auth_me(request: Request):
    return {"role": request.session.get("role"), "username": request.session.get("username")}

class QueryRequest(BaseModel):
    query: str = ""
    doc_type: Optional[str] = None
    brand: Optional[str] = None
    model: Optional[str] = None
    equipment: Optional[str] = None
    image: Optional[str] = None  # data-URL of an attached image (vision)
    style: str = "auto"          # answer style: "auto" | "concise" | "detailed"


@app.get("/")
def home(request: Request):
    return templates.TemplateResponse(request=request, name="home.html")

@app.get("/chat")
def chat_page(request: Request):
    # Server-configured default answer style (the chat seeds its toggle from this
    # unless the user already picked one — stored client-side in localStorage).
    default_style = "concise" if config.get("chat.default_answer_style") == "concise" else "detailed"
    return templates.TemplateResponse(
        request=request, name="index.html",
        context={"default_answer_style": default_style},
    )

@app.get("/machines")
def machines_page(request: Request):
    # Machine-scoped chat hub (demo UI): pick a machine → its controllers → existing
    # scoped /chat. User-role allowed; uses only the already-user-readable catalog.
    return templates.TemplateResponse(request=request, name="machines.html")

@app.get("/documents")
def documents_page(request: Request):
    return templates.TemplateResponse(request=request, name="documents.html")

@app.get("/settings")
def settings_page(request: Request):
    return templates.TemplateResponse(request=request, name="settings.html")

@app.get("/feedback")
def feedback_page(request: Request):
    return templates.TemplateResponse(request=request, name="feedback.html")

@app.get("/sources")
def sources_page(request: Request):
    return templates.TemplateResponse(request=request, name="sources.html")

# Thai/Chinese cleanup for LLM output + manual context (see engines/text_cleanup.py).


# Manual-page image selection + PDF render moved to engines/manual_images.py.
from engines.manual_images import (  # noqa: F401  re-exported for routes + tests
    _extract_sources, _vision_filter_sources, _requested_page, _force_page_sources,
    _wants_image, _top_pages, _resolve_max_refs,
    _find_manual_path, _invalidate_manual_paths, _render_pdf_page_png,
    _page_code_info, _pdf_index, _pdf_code_pages, _pdf_page_code_count,
    _PAGE_IMG_CACHE, _PAGE_IMG_CACHE_MAX, _page_img_lock,
    _PAGE_INFO_CACHE, _PDF_CODE_INDEX, _pdf_cache_lock, _MANUAL_PATH_CACHE,
    _SRC_RX, _REL_RX, _CODE_HDR_RX,
)


# NOTE: the non-streaming POST /api/chat handler was removed — the front-end uses
# ONLY /api/chat/stream (SSE), and the non-stream copy had drifted (it ignored
# attached images). The path stays reserved in auth._USER_API / _AUDIT_SKIP so it
# 404s cleanly if anything still hits it. The live handler is below.

@app.post("/api/chat/stream")
def chat_stream(request: QueryRequest, http_request: Request):
    """SSE streaming version of /api/chat.

    Pushes the entire pipeline (document search + LLM) into the SSE generator
    and yields a ``status`` event before the slow phases. That way the client
    sees streaming activity within milliseconds (a "thinking" indicator
    in the chat bubble) instead of staring at a silent loading indicator until
    the agent finishes searching and the first LLM token arrives.
    """
    if (not request.query or not request.query.strip()) and not request.image:
        raise HTTPException(status_code=400, detail="Query cannot be empty")

    # Capture request fields for the generator closure (sync generator can't
    # access `request` after the outer async function returns).
    query = request.query or ""
    req_doc_type = request.doc_type
    req_brand = request.brand
    req_model = request.model
    req_equipment = request.equipment
    req_image = request.image
    # Accept ONLY inline data: images. A non-data URL (e.g. http://internal/...) would
    # otherwise be forwarded to the vision model and fetched server-side (SSRF / request laundering).
    if req_image and not str(req_image).startswith("data:"):
        req_image = None
    req_style = request.style
    sid = _session_id(http_request)
    if not _chat_body_ok(http_request):
        raise HTTPException(status_code=413, detail="คำขอใหญ่เกินไป (รูปใหญ่เกินกำหนด)")
    # Bound the image directly too: a chunked request with no Content-Length slips
    # past _chat_body_ok (clen=0), so cap the already-parsed base64 image here.
    if req_image and len(req_image) > _MAX_CHAT_BODY:
        raise HTTPException(status_code=413, detail="รูปใหญ่เกินกำหนด")
    if not _rate_ok(sid):
        raise HTTPException(status_code=429, detail="ถามถี่เกินไป กรุณารอสักครู่แล้วลองใหม่")
    memory = get_memory(sid)

    return StreamingResponse(
        event_stream(query=query, req_doc_type=req_doc_type, req_brand=req_brand,
                     req_model=req_model, req_equipment=req_equipment, req_image=req_image,
                     req_style=req_style, sid=sid, memory=memory),
        media_type="text/event-stream")


@app.post("/api/clear-history")
def clear_history(http_request: Request):
    """Clear conversation history for the current session"""
    sid = _session_id(http_request)
    clear_memory(sid)
    try:
        from engines.troubleshooting_engine import cancel as cancel_ts
        cancel_ts(sid)
    except Exception:
        pass
    return {"status": "success", "message": "Conversation history cleared"}

@app.get("/api/health")
def health_check():
    llm_ok = check_health()
    return {
        "status": "healthy" if llm_ok else "degraded",
        "llm_online": llm_ok,
        "version": "1.3.0",
        # Chat reads this to decide whether/how many manual page images to show.
        "images_refs_mode": config.get("images.refs_mode", "auto"),  # "auto" | "all" | "off"
        "images_max_refs": int(config.get("images.max_refs", 10) or 0),  # 0 = ไม่จำกัด
    }


@app.get("/api/health/detail")
def health_detail():
    """Admin-only, read-only health snapshot for ops (esp. Local Mode).

    Admin-only by virtue of the auth_guard middleware: this path is NOT in
    auth.is_user_allowed, so the user role gets 403 and an unauthenticated
    caller gets 401. Returns NO secrets — only the base_url part of the
    endpoint tuple (the api_key, index [1], is never read or returned).
    """
    from engines.llm_client import vector_db_path, get_vision_model
    from engines.data_sources import get_source

    # The endpoint URL is never returned — only whether it's configured (view in .env).
    return {
        "provider": "local",
        "chat_model": get_model(),
        "vision_model": get_vision_model() or "(not set)",
        "base_url_set": bool(os.getenv("MTNBOT_LOCAL_BASE_URL")),
        "llm_healthy": check_health(),
        "vector_db_path": vector_db_path(),
        "db_local_exists": os.path.isdir(vector_db_path()),
        "data_source": getattr(get_source(), "provider", "?"),
        "web_search_enabled": bool(config.get("search.web_enabled", False)),
        # Live rolling chat metrics (volume, error/refusal rate, latency p50/95/99)
        # — process-local, resets on restart. Lets ops spot "died at 2am" / "slow".
        "metrics": metrics.snapshot(),
    }


# (manual page-image render + caches moved to engines/manual_images.py — imported above)


@app.get("/api/manual/page-image")
async def manual_page_image(http_request: Request, file: str, page: int = 1):
    """Render one manual PDF page to PNG (cached) for use as a chat reference."""
    # Generous per-session cap so one client can't loop distinct pages to pin CPU
    # rendering PDFs (a normal chat legitimately requests many images).
    if not _img_rate_ok(_session_id(http_request)):
        raise HTTPException(status_code=429, detail="ขอรูปถี่เกินไป กรุณารอสักครู่")
    base = os.path.basename(file or "")
    if not base.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="invalid file")
    page = max(1, int(page))

    key = (base, page)
    with _page_img_lock:
        png = _PAGE_IMG_CACHE.get(key)
        if png is not None:
            _PAGE_IMG_CACHE.move_to_end(key)  # mark recently used
    if png is None:
        from starlette.concurrency import run_in_threadpool
        # Resolve off the event loop — a cache miss walks the manual/ tree.
        path = await run_in_threadpool(_find_manual_path, base)
        if not path or not os.path.exists(path):
            raise HTTPException(status_code=404, detail="manual not found")
        try:
            png = await run_in_threadpool(_render_pdf_page_png, path, page)
        except Exception as e:
            logger.error(f"Manual page render failed ({base} p.{page}): {e}")
            raise HTTPException(status_code=500, detail="render failed")
        if png is None:
            raise HTTPException(status_code=404, detail="page out of range")
        with _page_img_lock:
            # LRU insert: evict the OLDEST entries (not the whole cache) so the
            # cache stays warm instead of thrashing to empty every 200 misses.
            _PAGE_IMG_CACHE[key] = png
            _PAGE_IMG_CACHE.move_to_end(key)
            while len(_PAGE_IMG_CACHE) > _PAGE_IMG_CACHE_MAX:
                _PAGE_IMG_CACHE.popitem(last=False)

    return Response(content=png, media_type="image/png",
                    headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/qr")
def qr_code(data: str):
    """SVG QR code for an arbitrary short string (e.g. a machine permalink).
    Used by the machine hub to show/print a scannable code. User-role allowed.
    """
    payload = (data or "").strip()
    if not payload or len(payload) > 512:
        raise HTTPException(status_code=400, detail="invalid data")
    try:
        import qrcode
        import qrcode.image.svg as qr_svg
        qr = qrcode.QRCode(box_size=10, border=2,
                           error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(payload)
        qr.make(fit=True)
        img = qr.make_image(image_factory=qr_svg.SvgPathImage)
        buf = io.BytesIO()
        img.save(buf)
        return Response(content=buf.getvalue(), media_type="image/svg+xml",
                        headers={"Cache-Control": "private, max-age=3600"})
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"QR generation failed: {e}")
        raise HTTPException(status_code=500, detail="QR generation failed")


@app.get("/api/manual/file")
def manual_file(http_request: Request, file: str):
    """Serve a manual PDF inline so the chat can open it for reading (click-to-read).
    Path-confined to the manual/ tree by basename (same guard as page-image)."""
    if not _img_rate_ok(_session_id(http_request)):
        raise HTTPException(status_code=429, detail="ขอไฟล์ถี่เกินไป กรุณารอสักครู่")
    base = os.path.basename(file or "")
    if not base.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="invalid file")
    path = _find_manual_path(base)
    if not path or not os.path.exists(path):
        raise HTTPException(status_code=404, detail="manual not found")
    from fastapi.responses import FileResponse
    # ascii-safe filename for the header (some PDFs have non-ascii names).
    safe = base.encode("ascii", "ignore").decode() or "manual.pdf"
    return FileResponse(path, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{safe}"'})


# Chat pipeline (event_stream) + folder-browse helpers -> services/chat_pipeline.py.


# ─── Shared upload helpers ───────────────────────────────────────────
# Document Management JSON API (/api/documents/*) lives in routers/documents.py.

# Upload size cap + Excel magic-byte check — shared by the breakdown and MC upload
# endpoints (and routers/documents). Defined in utils/uploads.py.


# Master-data + MC breakdown history + MC list/manual-links JSON APIs live in
# routers/data_admin.py.


# ─── FAQ API (smart suggestions from manual content) ─────────────────
# FAQ suggestion logic lives in engines/faq.py.
from engines.faq import build_faq


@app.get("/api/faq")
def get_faq(doc_type: str = "", brand: str = "", model: str = "", count: int = 6):
    """Return smart, diverse FAQ suggestions based on manual content."""
    return build_faq(doc_type, brand, model, count)


# ─── Diagram / asset images (shown as references in chat) ─────────────
_DIAGRAM_DIR = os.path.join("data", "diagrams", "diagrams")
_ASSET_CTYPES = {
    "svg": "image/svg+xml", "png": "image/png", "jpg": "image/jpeg",
    "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp",
}


@app.get("/api/asset/diagram")
def asset_diagram(http_request: Request, file: str):
    """Serve a diagram image by file name (from the diagrams store).
    Rate-limited like its sibling file endpoints (page-image / manual-file)."""
    if not _img_rate_ok(_session_id(http_request)):
        raise HTTPException(status_code=429, detail="ขอไฟล์ถี่เกินไป กรุณารอสักครู่")
    base = os.path.basename(file or "")
    if not base or base.startswith(".") or "." not in base:
        raise HTTPException(status_code=400, detail="invalid file")
    path = os.path.join(_DIAGRAM_DIR, base)
    if not os.path.exists(path):
        # Fall back to an image dropped into a manual/ sub-folder (e.g. Diagram/).
        alt = _find_manual_path(base)
        if alt and os.path.exists(alt):
            path = alt
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="diagram not found")
    ext = base.rsplit(".", 1)[-1].lower()
    ctype = _ASSET_CTYPES.get(ext, "application/octet-stream")
    with open(path, "rb") as f:
        data = f.read()
    return Response(content=data, media_type=ctype,
                    headers={"Cache-Control": "private, max-age=86400"})


if __name__ == "__main__":
    try:
        # Port is env-configurable (MTNBOT_PORT, or PORT) so this app can share a
        # server with OTHER web apps without colliding. Default 8777.
        try:
            port = int(os.getenv("MTNBOT_PORT") or os.getenv("PORT") or "8777")
        except ValueError:
            port = 8777
        # Set ROOT_PATH=/AI_CHATBOT in the service env when running behind the
        # IIS reverse proxy so url_for / redirects generate the right URLs.
        # Empty (the default) keeps direct localhost:8777 access working.
        # NOTE: root_path is applied ONLY on the FastAPI app (see app=FastAPI(...)
        # above), NOT here on uvicorn. uvicorn's root_path PREPENDS the prefix to
        # scope["path"] (full_path = root_path + path); if the IIS proxy does not
        # strip the prefix, that prepends it a SECOND time → "/AI_CHATBOT/AI_CHATBOT/.."
        # and the login redirect loops forever (303). The app-level root_path only
        # sets scope["root_path"] for link generation, and Starlette's routing
        # tolerates the prefix being present or absent — so it is safe either way.
        root_path = os.environ.get("ROOT_PATH", "")
        logger.info(f"Starting web server on port {port} (root_path={root_path!r})")

        # Passwords come only from the env; an unset one DISABLES that account.
        user_pw_unset = not (os.getenv("MTNBOT_USER_PASSWORD") or "").strip()
        admin_pw_unset = not (os.getenv("MTNBOT_ADMIN_PASSWORD") or "").strip()
        # Production guard (auto-ON when MTNBOT_ENV=production, or opt-in via
        # MTNBOT_REQUIRE_NON_DEFAULT_PW): refuse to start if a password is unset.
        if require_non_default_pw() and (user_pw_unset or admin_pw_unset):
            raise SystemExit(
                "Refusing to start: MTNBOT_ADMIN_PASSWORD / MTNBOT_USER_PASSWORD must "
                "be set while MTNBOT_ENV=production (or MTNBOT_REQUIRE_NON_DEFAULT_PW)."
            )
        print("\n" + "=" * 56)
        print("  Maintenance AI  ->  http://localhost:%d/" % port)
        if admin_pw_unset or user_pw_unset:
            print("  WARNING: %s%s account disabled (env password not set)."
                  % ("admin " if admin_pw_unset else "", "user" if user_pw_unset else ""))
        print("  Login: credentials from MTNBOT_ADMIN_PASSWORD / MTNBOT_USER_PASSWORD (.env)")
        if not os.getenv("MTNBOT_LOCAL_BASE_URL"):
            print("  WARNING: MTNBOT_LOCAL_BASE_URL not set - set the local AI server URL in .env "
                  "(chat/embed/vision all run there).")
        warns = list(auth.security_warnings())
        # In production, a missing CSRF Origin allow-list isn't fatal (same-origin
        # is still enforced against Host/X-Forwarded-Host, and SameSite=Lax blocks
        # cross-site POSTs) but the explicit allow-list is the posture we want set.
        if _PRODUCTION and not _ALLOWED_ORIGINS:
            warns.append("MTNBOT_ALLOWED_ORIGINS is not set — set it (e.g. "
                         "https://server,https://server/AI_CHATBOT) to enable strict CSRF.")
        if warns:
            print("  " + "-" * 52)
            print("  PRODUCTION CHECKLIST (still on insecure defaults):")
            for w in warns:
                print("   ! " + w)
            print("  See DEPLOY.md to fix before going live.")
        print("=" * 56 + "\n")

        # proxy_headers + forwarded_allow_ips: trust the X-Forwarded-* that the
        # IIS reverse proxy adds (it runs on this same machine, so only localhost
        # is trusted by default — a direct LAN client on :8777 can't spoof its IP).
        # Override with MTNBOT_FORWARDED_IPS if the proxy is on another host.
        fwd_ips = os.getenv("MTNBOT_FORWARDED_IPS", "127.0.0.1")
        # SECURITY: bind to localhost so ONLY the IIS reverse proxy (same host)
        # can reach the app — it is never directly exposed on the LAN. Override
        # with MTNBOT_BIND_HOST=0.0.0.0 only for direct LAN access during dev.
        bind_host = os.getenv("MTNBOT_BIND_HOST", "127.0.0.1")
        # Optional direct HTTPS: set MTNBOT_SSL_CERT + MTNBOT_SSL_KEY (PEM files) to
        # serve TLS without a separate proxy — e.g. local testing with a self-signed
        # cert, or a deploy where the app terminates TLS itself. When TLS is on,
        # also set MTNBOT_HTTPS_ONLY=1 so the session cookie is Secure.
        ssl_cert = (os.getenv("MTNBOT_SSL_CERT") or "").strip()
        ssl_key = (os.getenv("MTNBOT_SSL_KEY") or "").strip()
        # Heterogeneous kwargs bags splatted into uvicorn.run — typed as dict[str, Any]
        # so mypy doesn't match each value against run()'s many specific param types.
        ssl_kwargs: dict[str, Any] = {}
        if ssl_cert and ssl_key and os.path.exists(ssl_cert) and os.path.exists(ssl_key):
            ssl_kwargs = {"ssl_certfile": ssl_cert, "ssl_keyfile": ssl_key}
        scheme = "https" if ssl_kwargs else "http"
        logger.info(f"Binding web server to {scheme}://{bind_host}:{port}")
        # MTNBOT_WORKERS: run N uvicorn workers. Sessions (signed cookies) and
        # feedback writes (FileLock) are cross-process safe, BUT the chat rate
        # limiter, the login brute-force throttle, and per-session chat memory are
        # process-local — so >1 worker silently makes those caps ~Nx weaker and
        # fragments chat history. It is therefore gated behind MTNBOT_ALLOW_MULTIPROC
        # (resolve_workers refuses otherwise). Default 1 = single-process & safe.
        # NOTE: uvicorn `workers=N` forks from __main__, so it only works when
        # invoked as `python run_web.py` (NSSM service), NOT via `uvicorn` CLI
        # (the CLI has its own --workers flag and manages workers differently).
        # resolve_workers() refuses >1 unless MTNBOT_ALLOW_MULTIPROC=1, because the
        # rate limiter / login throttle / chat memory are process-local (see its
        # docstring + tests/test_runtime_env.py).
        _workers = resolve_workers(os.getenv("MTNBOT_WORKERS"))
        _worker_kwargs: dict[str, Any] = {"workers": _workers} if _workers > 1 else {}
        if _workers > 1:
            logger.info(f"Starting {_workers} uvicorn workers (MTNBOT_WORKERS={_workers})")
        # root_path intentionally NOT passed to uvicorn — it lives on the FastAPI
        # app only (passing it here too double-prepends behind a non-stripping proxy).
        uvicorn.run(app, host=bind_host, port=port, server_header=False,
                    proxy_headers=True, forwarded_allow_ips=fwd_ips,
                    **ssl_kwargs, **_worker_kwargs)
    except Exception as e:
        logger.error(f"Failed to start web server: {e}")
        print(f"Error starting server: {e}")
