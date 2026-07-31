"""Named per-user accounts (factory multi-user support).

Problem with shared passwords: one technician leaks the password → everyone
is compromised, and there's no audit trail of who did what.

Stores named accounts in `data/users.json` (gitignored, backed up by
backup_data.ps1). The two legacy env accounts (MTNBOT_ADMIN_PASSWORD /
MTNBOT_USER_PASSWORD) still work for backward-compat — this layer is
additive: `verify_login` in auth.py checks env accounts first, then here.

Passwords hashed with PBKDF2-SHA256 (260k iterations — OWASP 2023 minimum
for password-equivalent secrets). Pure stdlib — no bcrypt/argon2 dep.
"""
import hashlib
import hmac
import os
import secrets
import threading

from utils.atomic_io import read_json, write_json_atomic

_USERS_PATH = os.path.join("data", "users.json")
_PBKDF2_ITERS = 260_000
_SALT_BYTES = 32
_lock = threading.Lock()


def _hash_pw(password: str, salt_hex: str) -> str:
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        _PBKDF2_ITERS,
    )
    return dk.hex()


def _load() -> list:
    return read_json(_USERS_PATH, default=[]) or []


def _save(users: list):
    write_json_atomic(_USERS_PATH, users)


def stored_hash(username: str) -> str:
    """PBKDF2 hash ปัจจุบันของ username (หรือ "" ถ้าไม่มีบัญชีนี้) — ใช้ผูก session
    เข้ากับรหัสผ่าน (auth.session_pw_sig): เปลี่ยนรหัส → hash เปลี่ยน → session เก่าตาย."""
    u = (username or "").strip()
    for rec in _load():
        if rec.get("username") == u:
            return rec.get("hash", "")
    return ""


def list_users() -> list:
    """Public list (no hashes/salts) for admin UI."""
    return [
        {"username": u["username"], "role": u["role"],
         "display_name": u.get("display_name", "")}
        for u in _load()
    ]


def verify_user(username: str, password: str) -> str | None:
    """Return the role if credentials match a named account, else None.

    Constant-time: always iterates the full list so timing doesn't reveal
    whether a username exists. PBKDF2 cost is per-record but the list is
    small (factory crew), so worst-case is a few hundred ms for a very
    large team — acceptable for a login path.
    """
    if not username or not password:
        return None
    uname = username.strip().lower()   # stored lowercased; compare lowercased
    # Always run EXACTLY ONE PBKDF2 (after the scan) so response time doesn't reveal
    # whether the username exists — a non-existent user must cost the same as a wrong
    # password for a real one. Hash against the matched record's salt, or a throwaway
    # valid-hex salt when nothing matched.
    dummy_salt = "00" * _SALT_BYTES
    target_salt, target_hash, found_role = dummy_salt, "", None
    for u in _load():
        if hmac.compare_digest(u.get("username", ""), uname):
            target_salt = u.get("salt") or dummy_salt
            target_hash = u.get("hash", "")
            found_role = u.get("role", "user")
    candidate = _hash_pw(password, target_salt)
    if found_role is not None and hmac.compare_digest(candidate, target_hash):
        return found_role
    return None


def create_user(username: str, password: str, role: str = "user",
                display_name: str = "") -> dict:
    """Create a new named user. Raises ValueError on duplicate or bad input."""
    username = (username or "").strip().lower()
    if not username or not password:
        raise ValueError("username and password are required")
    if role not in ("user", "admin"):
        raise ValueError("role must be 'user' or 'admin'")
    with _lock:
        users = _load()
        if any(u["username"] == username for u in users):
            raise ValueError(f"username '{username}' already exists")
        salt = secrets.token_hex(_SALT_BYTES)
        entry = {
            "username": username,
            "role": role,
            "display_name": display_name or username,
            "salt": salt,
            "hash": _hash_pw(password, salt),
        }
        users.append(entry)
        _save(users)
    return {"username": username, "role": role, "display_name": display_name or username}


def delete_user(username: str) -> bool:
    """Delete a user by username. Returns True if found and deleted."""
    username = (username or "").strip().lower()
    with _lock:
        users = _load()
        before = len(users)
        users = [u for u in users if u["username"] != username]
        if len(users) == before:
            return False
        _save(users)
    return True


def change_password(username: str, new_password: str) -> bool:
    """Update a user's password. Returns True if found."""
    if not new_password:
        raise ValueError("new_password is required")
    username = (username or "").strip().lower()
    with _lock:
        users = _load()
        found = False
        for u in users:
            if u["username"] == username:
                u["salt"] = secrets.token_hex(_SALT_BYTES)
                u["hash"] = _hash_pw(new_password, u["salt"])
                found = True
        if found:
            _save(users)
    return found
