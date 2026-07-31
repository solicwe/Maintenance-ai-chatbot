"""In-memory chat metrics for ops visibility (no external service — on-prem).

The app already writes rotating file logs, but nothing aggregates them, so
"is it healthy now? how many errors today? is it slow?" means grepping logs.
This keeps a live rolling summary surfaced at /api/health/detail so an admin (or
an uptime probe) sees request volume, error rate, refusal rate, and latency
percentiles at a glance — enough to catch "API died at 2am" and "answers got
slow" without standing up Prometheus.

Process-local (resets on restart), which matches the single-process deployment.
Thread-safe; bounded memory (a fixed-size latency ring buffer).
"""
import threading
import time
from collections import deque

_lock = threading.Lock()
_STARTED = time.time()
_LAT_MAX = 500  # rolling window of recent answer latencies, for percentiles

# outcome buckets — one chat request lands in exactly one
_counts = {"ok": 0, "refusal": 0, "degraded": 0, "llm_down": 0, "error": 0}
_latencies: deque = deque(maxlen=_LAT_MAX)   # ms, successful answers only
_last_error_at = None
_last_error_msg = ""


def record_chat(outcome: str, latency_ms=None, error: str = ""):
    """Record one finished chat request.

    outcome:
      ok       — answered by the LLM (latency_ms = end-to-end ms)
      refusal  — no usable context, returned the "ไม่พบข้อมูล" path (healthy!)
      degraded — a context source threw, so the answer is incomplete/unavailable
                 (distinct from a healthy 'refusal' — surfaces a real failure)
      llm_down — LLM health check failed, served raw context / error
      error    — unexpected exception in the handler
    """
    global _last_error_at, _last_error_msg
    if outcome not in _counts:
        outcome = "error"
    with _lock:
        _counts[outcome] += 1
        if outcome == "ok" and latency_ms is not None:
            _latencies.append(float(latency_ms))
        if outcome in ("error", "llm_down", "degraded"):
            _last_error_at = time.time()
            if error:
                _last_error_msg = error[:160]


def _pct(values, q):
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, int(q * len(s)))])


def snapshot() -> dict:
    """A JSON-safe rolling summary for /api/health/detail."""
    with _lock:
        total = sum(_counts.values())
        lat = list(_latencies)
        bad = _counts["error"] + _counts["llm_down"] + _counts["degraded"]
        return {
            "uptime_s": round(time.time() - _STARTED),
            "chat_total": total,
            "ok": _counts["ok"],
            "refusal": _counts["refusal"],
            "degraded": _counts["degraded"],
            "llm_down": _counts["llm_down"],
            "error": _counts["error"],
            "error_rate": round(bad / total, 3) if total else 0.0,
            "latency_ms": {
                "p50": _pct(lat, 0.50), "p95": _pct(lat, 0.95),
                "p99": _pct(lat, 0.99), "n": len(lat),
            },
            "last_error_s_ago": round(time.time() - _last_error_at) if _last_error_at else None,
            "last_error": _last_error_msg or None,
        }


def reset():
    """Test helper — clear all counters."""
    global _last_error_at, _last_error_msg
    with _lock:
        for k in _counts:
            _counts[k] = 0
        _latencies.clear()
        _last_error_at = None
        _last_error_msg = ""
