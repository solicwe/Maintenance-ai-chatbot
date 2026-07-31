"""Troubleshooting engine — multi-step guided diagnosis (thread-safe)"""

import json
import os
import re
import time
import threading
from utils.logger import logger

# ── Load rules from JSON file ─────────────────────────────────────────
RULES_PATH = os.path.join("data", "troubleshooting_rules.json")

def _load_rules():
    """Load troubleshooting rules from JSON file."""
    try:
        if os.path.exists(RULES_PATH):
            with open(RULES_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            logger.info(f"Troubleshooting rules loaded: {len(data)} rules")
            return data
    except Exception as e:
        logger.error(f"Failed to load troubleshooting rules: {e}")
    return {}

rules = _load_rules()

def reload_rules():
    """Reload rules from JSON (called by knowledge_manager on CRUD)."""
    global rules
    rules = _load_rules()


# ── Thread-safe sessions (per-user via session_id) ─────────────────────
_sessions = {}
_lock = threading.Lock()

# Abandoned flows expire so they don't hijack a session forever or leak memory.
_SESSION_TTL = 30 * 60  # seconds

# Default session_id for single-user mode (CLI / simple web)
_DEFAULT_SESSION = "__default__"


def _sweep_expired(now=None):
    """Drop every session older than the TTL. Caller MUST hold _lock.

    Without this, only a session that is touched again gets reaped (is_active), so
    an abandoned flow whose session_id never returns would leak memory forever."""
    now = now or time.time()
    stale = [sid for sid, s in _sessions.items() if now - s.get("ts", 0) > _SESSION_TTL]
    for sid in stale:
        _sessions.pop(sid, None)
    if stale:
        logger.info(f"Troubleshooting: reaped {len(stale)} stale session(s)")


def detect_problem(text):
    """Match user text against rule keywords. Returns rule name or None."""
    text_lower = text.lower()
    for name, data in rules.items():
        for keyword in data.get("keywords", []):
            if keyword.lower() in text_lower:
                return name
    return None


def start(problem, session_id=_DEFAULT_SESSION):
    """Start a troubleshooting flow. Returns first question."""
    questions = rules.get(problem, {}).get("questions", [])
    if not questions:
        return None

    with _lock:
        _sweep_expired()
        _sessions[session_id] = {"problem": problem, "step": 0, "answers": [], "ts": time.time()}

    logger.info(f"Troubleshooting started: {problem} (session={session_id})")
    return questions[0]


def next_step(session_id=_DEFAULT_SESSION, answer=None):
    """Advance to next step, recording the user's answer to the previous question.

    Returns the next question, or a final 'Root Cause: ...' message that recaps
    the answers the user gave (so the diagnosis reflects their input). Returns
    None if the session expired.
    """
    with _lock:
        session = _sessions.get(session_id)
        if session is None:
            return None

        # Record the user's answer to the question we asked last turn. Collapse
        # runs of "=" so a pasted answer can't embed "===" into the final recap —
        # run_web uses "===" to tell context blocks from troubleshooting messages.
        if answer is not None and str(answer).strip():
            ans = re.sub(r"={2,}", " ", str(answer).strip())
            session.setdefault("answers", []).append(ans)

        problem = session["problem"]
        session["step"] += 1
        session["ts"] = time.time()
        step = session["step"]
        answers = list(session.get("answers", []))

    questions = rules.get(problem, {}).get("questions", [])
    root = rules.get(problem, {}).get("root", "Unknown cause")

    if step >= len(questions):
        # Flow complete — remove session
        with _lock:
            _sessions.pop(session_id, None)
        logger.info(f"Troubleshooting completed: {problem} → {root}")
        recap = ""
        if answers:
            pairs = [f"- {questions[i]} → {ans}"
                     for i, ans in enumerate(answers) if i < len(questions)]
            if pairs:
                recap = "ข้อมูลที่ได้จากการตอบ:\n" + "\n".join(pairs) + "\n\n"
        return f"{recap}Root Cause: {root}"

    return questions[step]


def is_active(session_id=_DEFAULT_SESSION):
    """Check if a troubleshooting flow is active for this session (expiring stale ones)."""
    with _lock:
        session = _sessions.get(session_id)
        if session is None:
            return False
        if time.time() - session.get("ts", 0) > _SESSION_TTL:
            _sessions.pop(session_id, None)
            logger.info(f"Troubleshooting session expired (session={session_id})")
            return False
        return True


def cancel(session_id=_DEFAULT_SESSION):
    """Cancel an active troubleshooting flow."""
    with _lock:
        removed = _sessions.pop(session_id, None)
    if removed:
        logger.info(f"Troubleshooting cancelled (session={session_id})")
