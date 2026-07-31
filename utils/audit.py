"""Lightweight security audit log (JSON lines) — who did what, when, from where.

Writes one JSON object per line to ``logs/audit.log``. Identity today is the
session role + session id + client IP; it upgrades to a real per-user id
automatically once per-user accounts land (just add ``user=`` to the record).

Auditing must NEVER break a request, so every failure here is swallowed.
"""

import os
import json
import datetime
import threading

from config import config

# Serialize appends + size-based rotation so concurrent requests don't interleave
# lines or let the file grow without bound.
_audit_lock = threading.Lock()
_MAX_AUDIT_BYTES = 5 * 1024 * 1024  # rotate to audit.log.1 past ~5 MB


def _audit_path() -> str:
    return os.path.join(config.get("logging.log_dir", "logs"), "audit.log")


def _rotate_if_big(path: str):
    try:
        if os.path.getsize(path) > _MAX_AUDIT_BYTES:
            bak = path + ".1"
            try:
                if os.path.exists(bak):
                    os.remove(bak)
            except OSError:
                pass
            os.replace(path, bak)
    except OSError:
        pass


# Reverse proxies whose X-Forwarded-For we trust (the IIS proxy runs on the same
# box). Any OTHER peer's XFF is attacker-forgeable and must be ignored.
_TRUSTED_PROXIES = frozenset(
    ip.strip() for ip in (os.getenv("MTNBOT_FORWARDED_IPS") or "127.0.0.1,::1").split(",") if ip.strip()
)


def _client_ip(request) -> str:
    client = getattr(request, "client", None)
    peer = getattr(client, "host", None) or "-"
    # Only honour X-Forwarded-For when the IMMEDIATE peer is a known proxy;
    # otherwise a client could forge any source IP. Take the RIGHTMOST hop — the
    # one our trusted proxy appended — as the least attacker-controllable value.
    if peer in _TRUSTED_PROXIES:
        xff = (request.headers.get("x-forwarded-for") or "").strip()
        if xff:
            return xff.split(",")[-1].strip() or peer
    return peer


def record(event: str, request=None, **fields):
    """Append one audit event. `event` is a short verb (login_ok, upload, delete…)."""
    try:
        entry = {
            "ts": datetime.datetime.now().isoformat(timespec="seconds"),
            "event": event,
        }
        if request is not None:
            try:
                sess = request.session
            except Exception:
                sess = {}
            entry["role"] = (sess or {}).get("role", "-")
            entry["sid"] = (sess or {}).get("sid", "-")
            entry["ip"] = _client_ip(request)
            entry["ua"] = (request.headers.get("user-agent") or "-")[:200]
            entry["method"] = request.method
            entry["path"] = request.url.path
        entry.update(fields)

        path = _audit_path()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with _audit_lock:
            _rotate_if_big(path)
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        pass  # auditing must never break a request
