"""Deployment-posture decisions derived from the environment.

One master switch, `MTNBOT_ENV=production`, flips the security-relevant defaults
to fail-closed (Secure session cookie + refuse to start on built-in passwords).
Each individual `MTNBOT_*` override still wins, so local/LAN dev is unaffected
unless you opt in. Pure functions (env passed in) so they're unit-testable.
"""
import os

_TRUE = {"1", "true", "yes", "on"}


def _flag(val) -> bool:
    return (val or "").strip().lower() in _TRUE


def is_production(env=None) -> bool:
    """True when MTNBOT_ENV is set to production/prod."""
    env = os.environ if env is None else env
    return (env.get("MTNBOT_ENV") or "").strip().lower() in ("production", "prod")


def https_only(env=None, tls_active: bool = False) -> bool:
    """Whether the session cookie gets the Secure flag.

    Explicit MTNBOT_HTTPS_ONLY always wins (so plain-http LAN can force it OFF);
    otherwise ON when TLS is active locally OR we're in production (served behind
    an HTTPS proxy, where the browser<->proxy hop is already https).
    """
    env = os.environ if env is None else env
    raw = env.get("MTNBOT_HTTPS_ONLY")
    if raw is not None and raw.strip() != "":
        return _flag(raw)
    return bool(tls_active) or is_production(env)


def require_non_default_pw(env=None) -> bool:
    """Refuse to start on the built-in default passwords when in production, or
    when explicitly requested via MTNBOT_REQUIRE_NON_DEFAULT_PW."""
    env = os.environ if env is None else env
    return is_production(env) or _flag(env.get("MTNBOT_REQUIRE_NON_DEFAULT_PW"))


def allow_multiproc(env=None) -> bool:
    """Operator acknowledgement (MTNBOT_ALLOW_MULTIPROC) that running more than
    one uvicorn worker is acceptable despite the process-local limiter/memory."""
    env = os.environ if env is None else env
    return _flag(env.get("MTNBOT_ALLOW_MULTIPROC"))


def resolve_workers(requested, env=None) -> int:
    """Effective uvicorn worker count, guarding the process-local-state hazard.

    The chat rate limiter, the login brute-force throttle, and per-session chat
    memory all live in PROCESS-LOCAL dicts (run_web._rate_hits / _login_fail_hits,
    conversation_memory._registry). Forking N uvicorn workers gives each its own
    copy, so the effective rate-limit and login-fail caps become up to Nx weaker
    (a silent security regression) and a user's chat history fragments across
    workers. Until those stores are shared (e.g. Redis), refuse >1 worker unless
    the operator sets MTNBOT_ALLOW_MULTIPROC=1 to accept the trade-off.

    Returns a worker count >= 1 (a missing/garbage/<=0 value resolves to 1).
    Raises SystemExit when >1 is requested without the acknowledgement —
    fail-loud, mirroring the production password guard in run_web.
    """
    env = os.environ if env is None else env
    try:
        n = int(str(requested).strip())
    except (TypeError, ValueError):
        n = 1
    n = max(1, n)
    if n > 1 and not allow_multiproc(env):
        raise SystemExit(
            f"Refusing to start with MTNBOT_WORKERS={n}: the chat rate limiter, "
            "the login brute-force throttle, and per-session chat memory are "
            "process-local, so multiple workers make the rate/login-fail caps "
            "~Nx weaker and fragment chat history across workers. Set "
            "MTNBOT_WORKERS=1, or set MTNBOT_ALLOW_MULTIPROC=1 once those stores "
            "are shared (see DEPLOY.md)."
        )
    return n
