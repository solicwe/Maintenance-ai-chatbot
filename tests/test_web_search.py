import httpx
from config import config
import engines.web_search_engine as ws


def test_web_context_off_when_disabled():
    config.config.setdefault("search", {})["web_enabled"] = False
    assert ws.web_context("anything", "manual ctx") == ""
    assert ws.is_enabled() is False


def test_searxng_parses_results(monkeypatch):
    config.config.setdefault("ai", {}).setdefault("local", {})["searxng_url"] = "http://searx:8080"

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": [
                {"title": "Encoder fix", "content": "do this", "url": "http://a"},
                {"title": "Other", "content": "noise", "url": "http://b"},
            ]}

    monkeypatch.setattr(httpx, "get", lambda url, **kw: _Resp())
    out = ws._searxng("encoder error")
    assert "Encoder fix" in out["text"]
    assert out["citations"][0] == "http://a"


def test_searxng_handles_failure(monkeypatch):
    def _boom(url, **kw):
        raise RuntimeError("down")
    monkeypatch.setattr(httpx, "get", _boom)
    assert ws._searxng("x") == {}     # best-effort: never raises
