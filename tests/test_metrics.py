"""Unit tests for utils/metrics — the in-memory chat observability collector."""
from utils import metrics


def setup_function():
    metrics.reset()


def test_outcomes_counted_and_rate():
    metrics.record_chat("ok", latency_ms=100)
    metrics.record_chat("ok", latency_ms=300)
    metrics.record_chat("refusal")
    metrics.record_chat("error", error="boom")
    metrics.record_chat("llm_down", error="health check failed")
    s = metrics.snapshot()
    assert s["chat_total"] == 5
    assert s["ok"] == 2 and s["refusal"] == 1 and s["error"] == 1 and s["llm_down"] == 1
    # error_rate = (error + llm_down) / total
    assert s["error_rate"] == round(2 / 5, 3)
    # refusal is healthy, must NOT count as an error
    assert s["last_error"] == "health check failed" or s["last_error"] == "boom"
    assert s["last_error_s_ago"] is not None


def test_latency_percentiles_only_from_ok():
    for v in (10, 20, 30, 40, 100):
        metrics.record_chat("ok", latency_ms=v)
    metrics.record_chat("refusal")  # no latency contribution
    lat = metrics.snapshot()["latency_ms"]
    assert lat["n"] == 5
    assert lat["p50"] == 30
    assert lat["p99"] == 100


def test_unknown_outcome_buckets_as_error():
    metrics.record_chat("weird")
    s = metrics.snapshot()
    assert s["error"] == 1 and s["chat_total"] == 1


def test_degraded_is_its_own_bucket_and_counts_toward_error_rate():
    # A "degraded" answer (a context source threw) is a distinct, first-class
    # outcome — NOT silently folded into the generic 'error' bucket, and NOT a
    # healthy 'refusal'. It must be visible to ops and raise the error rate.
    metrics.record_chat("ok", latency_ms=100)
    metrics.record_chat("degraded", error="cross_ref failed")
    s = metrics.snapshot()
    assert s["degraded"] == 1
    assert s["error"] == 0                       # not coerced into 'error'
    assert s["chat_total"] == 2
    assert s["error_rate"] == round(1 / 2, 3)    # degraded counts as bad
    assert s["last_error"] == "cross_ref failed"


def test_empty_snapshot_is_safe():
    s = metrics.snapshot()
    assert s["chat_total"] == 0
    assert s["error_rate"] == 0.0
    assert s["latency_ms"]["p95"] is None
    assert s["last_error"] is None
