"""Authentication helpers for the web app.

Two-tier auth (user / admin) backed by passwords supplied via environment
variables — never stored in config.json or the repo:

    MTNBOT_USER_PASSWORD   password for the "user" role (chat + read)
    MTNBOT_ADMIN_PASSWORD  password for the "admin" role (everything)
    MTNBOT_SECRET_KEY      key used to sign the session cookie (optional;
                           a random one is generated per process if unset)

The app is served behind an HTTPS reverse proxy (IIS), so session cookies are
issued with the Secure flag.

Auth enforcement itself lives in run_web.py as a single HTTP middleware; this
module only provides secret loading + password verification so the logic is
testable and kept out of the request path.
"""

import os
import hmac
import hashlib
import secrets

ROLE_USER = "user"
ROLE_ADMIN = "admin"

# Passwords come ONLY from the environment (MTNBOT_ADMIN_PASSWORD /
# MTNBOT_USER_PASSWORD). There are no built-in defaults: an account whose env
# password is unset is DISABLED (no login possible) — fail-closed by design.
_SECRET_KEY_FILE = os.path.join("data", ".secret_key")

# If the per-install key can't be read or persisted, fall back to a random key
# generated ONCE for this process (cached here) — never a hard-coded constant —
# so a session cookie can't be forged with a value that's public in the repo.
# Trade-off: logins reset on restart. security_warnings() flags this state.
_ephemeral_secret_key = None

# Public paths that never require authentication.
PUBLIC_PATHS = frozenset({
    "/login",
    "/api/auth/login",
    "/api/health",
    "/favicon.ico",
})
PUBLIC_PREFIXES = ("/static/",)


def _read_env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def get_secret_key() -> str:
    """Session-cookie signing key.

    Priority: MTNBOT_SECRET_KEY env  >  a random key auto-generated and persisted
    to data/.secret_key (keeps logins alive across restarts, unique per install)
    >  a per-process random key if that file can't be read/created. A real install
    never uses a shared hard-coded default — an unpersisted key is still random
    and unguessable, so cookies can't be forged offline.
    """
    env_key = _read_env("MTNBOT_SECRET_KEY")
    if env_key:
        return env_key

    global _ephemeral_secret_key
    if _ephemeral_secret_key is not None:
        return _ephemeral_secret_key

    # Reuse a previously-persisted per-install key if we can read it.
    try:
        if os.path.exists(_SECRET_KEY_FILE):
            with open(_SECRET_KEY_FILE, "r", encoding="utf-8") as f:
                key = f.read().strip()
            if key:
                return key
    except Exception:
        pass

    # Generate a fresh key and try to persist it for the next restart.
    key = secrets.token_urlsafe(48)
    try:
        os.makedirs(os.path.dirname(_SECRET_KEY_FILE), exist_ok=True)
        with open(_SECRET_KEY_FILE, "w", encoding="utf-8") as f:
            f.write(key)
        # Best-effort: restrict the cookie-signing key to the owner (POSIX 0600). On
        # Windows this only clears the read-only bit — the data/ dir should be
        # ACL-scoped to the service account by deployment (see DEPLOY.md).
        try:
            os.chmod(_SECRET_KEY_FILE, 0o600)
        except Exception:
            pass
        return key
    except Exception:
        # Couldn't persist — keep this RANDOM key for the life of the process
        # (not a public constant) so sessions stay valid until restart.
        _ephemeral_secret_key = key
        return key


def security_warnings() -> list:
    """Production self-check: list the settings still on insecure defaults.

    Empty list == ready. Used at startup to print a loud warning so a real
    deployment isn't left on built-in passwords / a non-persisted secret.
    """
    warns = []
    if not _read_env("MTNBOT_ADMIN_PASSWORD"):
        warns.append("MTNBOT_ADMIN_PASSWORD not set - the admin account is DISABLED until you set it.")
    if not _read_env("MTNBOT_USER_PASSWORD"):
        warns.append("MTNBOT_USER_PASSWORD not set - the user account is DISABLED until you set it.")
    get_secret_key()  # resolve now so _ephemeral_secret_key is set if it couldn't persist
    if _ephemeral_secret_key is not None:
        warns.append("Session secret couldn't be persisted to data/.secret_key - using a per-process key (logins reset on restart). Set MTNBOT_SECRET_KEY.")
    if not (os.getenv("MTNBOT_LOCAL_BASE_URL") or "").strip():
        warns.append("MTNBOT_LOCAL_BASE_URL not set - set the local AI server URL so chat/embed/vision work.")
    return warns


def admin_username() -> str:
    return _read_env("MTNBOT_ADMIN_USERNAME") or "admin"


def user_username() -> str:
    return _read_env("MTNBOT_USER_USERNAME") or "user"


def verify_login(username: str, password: str):
    """Return the role for a (username, password) pair, or None.

    Checks in order:
    1. The two env-configured accounts (MTNBOT_ADMIN_PASSWORD / MTNBOT_USER_PASSWORD)
       — backward-compat; the "admin" / "user" shared passwords keep working.
    2. Named per-user accounts in data/users.json (utils/user_store) — allows each
       factory technician to have their own credential so a leaked password doesn't
       compromise everyone and there is a per-person audit trail in the logs.

    Constant-time on env comparison; PBKDF2 cost on user-store comparison.
    """
    if not username or not password:
        return None

    u = username.strip()
    admin_pw = _read_env("MTNBOT_ADMIN_PASSWORD")
    user_pw = _read_env("MTNBOT_USER_PASSWORD")

    admin_user_ok = hmac.compare_digest(u, admin_username())
    admin_pw_ok = bool(admin_pw) and hmac.compare_digest(password, admin_pw)
    user_user_ok = hmac.compare_digest(u, user_username())
    user_pw_ok = bool(user_pw) and hmac.compare_digest(password, user_pw)
    is_admin = admin_user_ok and admin_pw_ok
    is_user = user_user_ok and user_pw_ok

    if is_admin:
        return ROLE_ADMIN
    if is_user:
        return ROLE_USER

    # Fall through to named user store (PBKDF2 — slower but still constant-time
    # across matched usernames; returns None quickly if the file doesn't exist yet)
    try:
        from utils.user_store import verify_user
        return verify_user(u, password)
    except Exception:
        return None


def session_pw_sig(username: str) -> str:
    """Signature ที่ผูก session เข้ากับ "รหัสผ่านที่ใช้อยู่ตอนนี้" ของ username นั้น.

    เก็บใน session ตอน login แล้วตรวจซ้ำทุก request (auth_guard): พอรหัสผ่านเปลี่ยน
    (env หรือ users.json) ค่านี้เปลี่ยน → cookie เก่าใช้ไม่ได้ ต้อง login ใหม่. ปิดช่องที่
    ตั้ง MTNBOT_SECRET_KEY คงที่ (แนะนำใน production) แล้ว cookie เก่ารอดข้ามการเปลี่ยนรหัส.

    ไม่ใช่รหัสดิบ — HMAC ด้วย secret key. คืน "" เมื่อบัญชีถูกปิด/ไม่รู้จัก (บังคับ logout).
    ลำดับการเลือก credential ตรงกับ verify_login (env admin → env user → user store)."""
    u = (username or "").strip()
    if not u:
        return ""
    admin_pw = _read_env("MTNBOT_ADMIN_PASSWORD")
    user_pw = _read_env("MTNBOT_USER_PASSWORD")
    material = ""
    if admin_pw and hmac.compare_digest(u, admin_username()):
        material = "admin:" + admin_pw
    elif user_pw and hmac.compare_digest(u, user_username()):
        material = "user:" + user_pw
    else:
        try:
            from utils.user_store import stored_hash
            h = stored_hash(u)
            if h:
                material = "store:" + h
        except Exception:
            material = ""
    if not material:
        return ""
    return hmac.new(get_secret_key().encode("utf-8"),
                    material.encode("utf-8"), hashlib.sha256).hexdigest()[:20]


def is_public_path(path: str) -> bool:
    if path in PUBLIC_PATHS:
        return True
    return any(path.startswith(p) for p in PUBLIC_PREFIXES)


# Paths a non-admin "user" may access. The user role is limited to the Home
# page and the AI chat; everything else (knowledge, breakdown, MC, documents,
# settings, and their APIs) is admin-only.
_USER_PAGES = frozenset({"/", "/chat", "/machines"})
_USER_API = frozenset({
    "/api/health",
    "/api/auth/login", "/api/auth/logout", "/api/auth/me",
    "/api/chat", "/api/chat/stream", "/api/clear-history",
    "/api/faq", "/api/feedback",
})


def is_user_allowed(method: str, path: str) -> bool:
    """Whether the 'user' role may access this path (admin gets everything)."""
    if path in _USER_PAGES or path in _USER_API:
        return True
    if method.upper() in ("GET", "HEAD"):
        # Home page tree + chat manual selector read the documents list; chat
        # shows rendered manual pages as references.
        if path == "/api/documents" or path == "/api/manual/page-image":
            return True
        # home dashboard cards + donut (aggregate counts only — safe to read).
        if path == "/api/knowledge/stats":
            return True
        # chat can list a controller's manual folder and open its PDFs to read.
        if path == "/api/manual/file":
            return True
        if path == "/api/asset/diagram":
            return True
        # machine hub renders a QR for its permalink, and lists machines to show
        # (creating/editing/deleting them stays admin-only — those aren't GET).
        if path == "/api/qr":
            return True
        if path == "/api/machines":
            return True
        # machine detail (a QR scan deep-links to it); editing a machine's
        # controllers is a PUT, so it stays admin-only.
        if path.startswith("/api/machines/"):
            return True
    return False
