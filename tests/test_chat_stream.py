"""End-to-end test of the streaming chat endpoint (POST /api/chat/stream).

Drives the whole SSE pipeline through TestClient with the LLM + agent stubbed, so
it runs with NO AI server. This is the safety net for refactoring the chat
pipeline out of run_web.py — it asserts the SSE event contract (sources → tokens →
done → [DONE]) and the folder-browse + no-info branches end to end.

The pipeline lives in services/chat_pipeline.py; run_web re-imports event_stream
and the stubbable collaborators (run_agent / check_health / get_client / fb_engine),
so the patches target the pipeline module.
"""
import types

import pytest
from fastapi.testclient import TestClient

import run_web
from services import chat_pipeline


@pytest.fixture
def client():
    return TestClient(run_web.app)


def _login(client, monkeypatch):
    monkeypatch.setenv("MTNBOT_USER_PASSWORD", "userpw")
    monkeypatch.delenv("MTNBOT_USER_USERNAME", raising=False)
    assert client.post("/api/auth/login",
                       json={"username": "user", "password": "userpw"}).status_code == 200


def _fake_client(tokens):
    """A minimal OpenAI-compatible client whose stream yields `tokens`."""
    def _chunk(t):
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(delta=types.SimpleNamespace(content=t))])

    class _Comp:
        def create(self, **kw):
            assert kw.get("stream") is True
            return iter([_chunk(t) for t in tokens])

    class _Chat:
        completions = _Comp()

    return types.SimpleNamespace(chat=_Chat())


def _stub_llm(monkeypatch, *, context, tokens, healthy=True):
    monkeypatch.setattr(chat_pipeline, "run_agent", lambda *a, **k: context)
    monkeypatch.setattr(chat_pipeline, "check_health", lambda: healthy)
    monkeypatch.setattr(chat_pipeline, "get_client", lambda: _fake_client(tokens))
    monkeypatch.setattr(chat_pipeline.fb_engine, "build_feedback_guidance", lambda q: "")


def test_chat_stream_streams_tokens_sources_and_done(client, monkeypatch):
    _login(client, monkeypatch)
    _stub_llm(monkeypatch,
              context="=== Error Database: D0001 ===\nSource: none.pdf, Page: 1\nContext: CPU error detail. " * 2,
              tokens=["สวัสดี", "ครับ"])
    r = client.post("/api/chat/stream", json={"query": "D0001 คืออะไร"})
    assert r.status_code == 200
    body = r.text
    assert '"type": "sources"' in body          # authoritative reference event (may be empty)
    assert '"type": "token"' in body            # token events
    assert "สวัสดี" in body and "ครับ" in body   # the streamed answer
    assert '"type": "done"' in body and "[DONE]" in body


def test_chat_stream_no_info_when_nothing_found(client, monkeypatch):
    _login(client, monkeypatch)
    # Empty context + no image + no web → the "no info" branch.
    _stub_llm(monkeypatch, context="", tokens=["unused"])
    r = client.post("/api/chat/stream", json={"query": "อะไรสักอย่างที่ไม่มีในระบบ"})
    assert r.status_code == 200
    assert '"type": "no_info"' in r.text and "[DONE]" in r.text


def test_chat_stream_degraded_when_a_source_errors(client, monkeypatch):
    _login(client, monkeypatch)
    # run_agent returns EMPTY context but reports a real source failure through
    # the errors accumulator. The user must NOT see the healthy "no_info" message
    # (which is indistinguishable from a genuine miss) — they get a 'degraded'
    # event, and ops sees it in the metrics 'degraded' bucket.
    from utils import metrics
    metrics.reset()

    def _agent_with_error(*a, errors=None, **k):
        if errors is not None:
            errors.append("cross_ref")
        return ""

    monkeypatch.setattr(chat_pipeline, "run_agent", _agent_with_error)
    monkeypatch.setattr(chat_pipeline, "check_health", lambda: True)
    monkeypatch.setattr(chat_pipeline.fb_engine, "build_feedback_guidance", lambda q: "")
    r = client.post("/api/chat/stream", json={"query": "D9999 คืออะไร"})
    assert r.status_code == 200
    body = r.text
    assert '"type": "degraded"' in body
    assert '"type": "no_info"' not in body   # must NOT masquerade as a healthy miss
    assert "[DONE]" in body
    assert metrics.snapshot()["degraded"] == 1


def test_chat_stream_folder_browse_branch(client, monkeypatch):
    _login(client, monkeypatch)
    # Folder-browse shortcut: lists a controller's manuals instead of running the LLM.
    monkeypatch.setattr(chat_pipeline, "_is_folder_request", lambda q: True)
    monkeypatch.setattr(chat_pipeline, "_manual_folder_payload", lambda *a, **k: {
        "controller": "T Controller", "doc_type": "Robot Controller", "brand": "Kawasaki",
        "model": "T Controller", "count": 1, "category": "",
        "items": [{"file": "x.pdf", "category": "Manual", "pages": 10}]})
    r = client.post("/api/chat/stream", json={"query": "ขอคู่มือทั้งหมด T Controller"})
    assert r.status_code == 200
    assert '"type": "manual_folder"' in r.text and "[DONE]" in r.text


def test_chat_stream_tag_request_branch(client, monkeypatch):
    _login(client, monkeypatch)
    # "ขอ Mechanism" → list this controller's Mechanism-tagged PDFs, reusing the
    # manual_folder SSE contract (shared renderer). Never runs the LLM.
    monkeypatch.setattr(chat_pipeline, "_is_tag_request", lambda q: True)
    monkeypatch.setattr(chat_pipeline, "_requested_tag", lambda q: "Mechanism")
    monkeypatch.setattr(chat_pipeline, "_tag_payload", lambda *a, **k: {
        "controller": "Kawasaki / T Controller", "doc_type": "", "brand": "Kawasaki",
        "model": "T Controller", "tag": "Mechanism", "count": 1,
        "items": [{"file": "mech.pdf", "category": "Mechanical", "pages": 3}]})
    r = client.post("/api/chat/stream", json={"query": "ขอ Mechanism T Controller"})
    assert r.status_code == 200
    assert '"type": "manual_folder"' in r.text and "Mechanism" in r.text and "[DONE]" in r.text


def test_event_stream_runs_with_fully_injected_deps():
    # DI proof: drive the WHOLE pipeline with a fully-injected ChatDeps and ZERO
    # monkeypatching. If the pipeline still secretly reached for any module global
    # (run_agent, fb_engine, web search, prompt, or the LLM client), this would fail.
    from utils.conversation_memory import ConversationMemory

    deps = chat_pipeline.ChatDeps(
        llm=chat_pipeline.ChatLLM(
            get_client=lambda: _fake_client(["ตอบ", "กลับ"]),
            get_model=lambda: "test-model",
            get_temperature=lambda: 0.0,
            get_max_tokens=lambda: 256,
            check_health=lambda: True,
        ),
        run_agent=lambda *a, **k: "=== Error Database: D0001 ===\nContext: snippet here. " * 2,
        feedback_guidance=lambda q: "",
        web_context=lambda q, ctx: "",
        system_prompt=lambda style: "You are a test assistant.",
    )
    frames = "".join(chat_pipeline.event_stream(
        query="D0001", req_doc_type=None, req_brand=None, req_model=None,
        req_equipment=None, req_image=None, req_style="auto",
        sid="di-test", memory=ConversationMemory(), deps=deps))
    assert '"type": "token"' in frames
    assert "ตอบ" in frames and "กลับ" in frames
    assert "[DONE]" in frames


def test_llm_slot_grants_then_sheds_when_saturated(monkeypatch):
    # The slot bounds concurrent generations to the backend's real capacity.
    import threading
    sem = threading.BoundedSemaphore(1)
    monkeypatch.setattr(chat_pipeline, "_llm_semaphore", sem)
    assert sem.acquire(timeout=0.5)                       # take the only slot
    with chat_pipeline._llm_slot(timeout=0.05) as slot:
        assert slot is False                              # no capacity → backpressure
    sem.release()
    with chat_pipeline._llm_slot(timeout=0.5) as slot:    # capacity restored …
        assert slot is True
    # … and the slot is released again on exit (acquirable twice on a size-2 sem)
    sem2 = threading.BoundedSemaphore(2)
    monkeypatch.setattr(chat_pipeline, "_llm_semaphore", sem2)
    with chat_pipeline._llm_slot(timeout=0.5) as slot:
        assert slot is True
    assert sem2.acquire(timeout=0.1) and sem2.acquire(timeout=0.1)


def test_chat_stream_busy_when_llm_concurrency_exhausted(client, monkeypatch):
    import threading
    _login(client, monkeypatch)
    monkeypatch.setattr(chat_pipeline, "run_agent",
                        lambda *a, **k: "=== Error Database: D0001 ===\nContext: real manual snippet here. " * 2)
    monkeypatch.setattr(chat_pipeline, "check_health", lambda: True)
    monkeypatch.setattr(chat_pipeline.fb_engine, "build_feedback_guidance", lambda q: "")
    monkeypatch.setattr(chat_pipeline, "get_client", lambda: _fake_client(["token-should-not-appear"]))
    # Saturate the single slot and make the wait instant → the request is shed.
    sem = threading.BoundedSemaphore(1)
    assert sem.acquire(timeout=0.5)
    monkeypatch.setattr(chat_pipeline, "_llm_semaphore", sem)
    monkeypatch.setattr(chat_pipeline, "_LLM_WAIT_S", 0.05)
    r = client.post("/api/chat/stream", json={"query": "D0001"})
    assert r.status_code == 200
    assert '"type": "error"' in r.text and "[DONE]" in r.text
    # The generation never ran: no tokens streamed, and the busy message is shown.
    assert '"type": "token"' not in r.text
    assert "token-should-not-appear" not in r.text
    assert "กรุณาลองใหม่" in r.text


def test_chat_stream_llm_down_falls_back_to_context(client, monkeypatch):
    _login(client, monkeypatch)
    _stub_llm(monkeypatch,
              context="=== Error Database: D0001 ===\nContext: a substantial manual snippet here. " * 2,
              tokens=["x"], healthy=False)   # health check fails → no LLM call
    r = client.post("/api/chat/stream", json={"query": "D0001"})
    assert r.status_code == 200
    assert '"type": "manual_search"' in r.text and "[DONE]" in r.text
