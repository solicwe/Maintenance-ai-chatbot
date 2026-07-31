from agents.maintenance_agent import (
    _detect_error_code, _is_followup, _is_cancel, _error_content_query,
)


def test_detect_error_code():
    assert _detect_error_code("เครื่องขึ้น E1035 ทำไง") == "E1035"
    assert _detect_error_code("d0001 คืออะไร") == "D0001"   # uppercased
    assert _detect_error_code("ไม่มีรหัสในนี้") is None


def test_is_followup():
    assert _is_followup("อะไหล่อะไรพัง")        # spare-parts follow-up cue
    assert _is_followup("แก้ยังไง")
    assert not _is_followup("RB-204 คืออะไร")    # names a specific machine
    assert not _is_followup("สวัสดีครับ")


def test_is_cancel():
    assert _is_cancel("ยกเลิก")
    assert _is_cancel("stop")
    assert not _is_cancel("เครื่องไม่หยุด")      # contains 'หยุด' but isn't a cancel command
    assert not _is_cancel("อธิบายการทำงาน")


def test_error_content_query_isolates_code_from_table_dump():
    # A thin "table" entry is a multi-code line dump. The manual-search query must
    # isolate THIS code's own segment, not the whole blob (which drags in
    # neighbouring unrelated codes → irrelevant page images + weaker answers).
    ctx = ("E0903 -1019 Check sum error of system data. "
           "E1000 -561 ADC channel error. "
           "E1001 -562 ADC input range error.")
    q = _error_content_query({"context": ctx}, fallback="user q", code="E1000")
    assert "E1000" in q and "ADC channel error" in q
    assert "E0903" not in q and "E1001" not in q   # neighbours excluded


def test_error_content_query_prefers_labeled_content():
    # A "full" entry with labels → query built from the documented text; the new
    # code-isolation branch does not interfere.
    ctx = "Error message: CPU error (PC=XX). Main cause: Defective 1RA board."
    q = _error_content_query({"context": ctx}, fallback="user q", code="D0001")
    assert "CPU error" in q and "Defective 1RA board" in q


def test_error_content_query_falls_back_when_no_context():
    assert _error_content_query({"context": ""}, fallback="ask", code="E1000") == "ask"


def test_run_agent_unexpected_error_flags_degraded(monkeypatch):
    # An UNEXPECTED failure inside run_agent must NOT be handed back as a
    # human-facing string (the chat pipeline would feed it to the model as
    # "manual context"). It returns "" AND flags the errors list so the pipeline
    # shows its 'degraded' message + metric instead of a healthy refusal.
    from agents import maintenance_agent as ma

    def boom(*a, **k):
        raise RuntimeError("context source down")

    monkeypatch.setattr(ma, "detect_problem", boom)
    errors: list = []
    out = ma.run_agent("เครื่องเสียทำไง", session_id="t_err_unexpected", errors=errors)
    assert out == ""
    assert errors == ["agent"]


def test_agent_workers_env_tunable(monkeypatch):
    # เพดาน concurrency จริงของแอปปรับได้ผ่าน env; ค่าขยะ → default 16, ต่ำสุด 4
    from agents.maintenance_agent import _agent_workers
    monkeypatch.setenv("MTNBOT_AGENT_WORKERS", "32")
    assert _agent_workers() == 32
    monkeypatch.setenv("MTNBOT_AGENT_WORKERS", "1")
    assert _agent_workers() == 4
    monkeypatch.setenv("MTNBOT_AGENT_WORKERS", "abc")
    assert _agent_workers() == 16
    monkeypatch.delenv("MTNBOT_AGENT_WORKERS")
    assert _agent_workers() == 16


def test_run_agent_empty_query_is_clean_refusal():
    # Empty/blank input is a healthy "nothing to answer", not a system failure:
    # return "" (→ clean no-info refusal) and do NOT flag it as degraded.
    from agents import maintenance_agent as ma

    errors: list = []
    out = ma.run_agent("   ", session_id="t_err_empty", errors=errors)
    assert out == ""
    assert errors == []
