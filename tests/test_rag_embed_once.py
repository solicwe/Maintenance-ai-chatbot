"""RAG ต้อง embed คำถาม "ครั้งเดียวต่อ request" แล้วค้นทุก collection ด้วย vector
เดิม search_manual เรียก similarity_search_with_score ต่อ collection ซึ่ง embed
คำถามเดิมซ้ำผ่าน API ทุกครั้ง (ไม่ scope = 8 collection → 8 round-trips ต่อคำถาม).

fake ทั้ง embeddings/db/lexical — ไม่มี network/Chroma จริง (นโยบาย: verify ผ่านเทส
ไม่ยิง AI จริง)."""
import pytest

from config import config
from engines import rag_engine


class _Doc:
    def __init__(self, content):
        self.page_content = content
        self.metadata = {"filename": content, "page": 1}


class _FakeEmb:
    def __init__(self, fail=False):
        self.calls = 0
        self.fail = fail

    def embed_query(self, q):
        self.calls += 1
        if self.fail:
            raise RuntimeError("embed server down")
        return [0.1] * 8


class _FakeDB:
    def __init__(self, name, log):
        self.name = name
        self.log = log

    def similarity_search_by_vector_with_relevance_scores(self, emb, k):
        self.log.append(("by_vector", self.name))
        return [(_Doc(f"chunk::{self.name}"), 0.5)]

    def similarity_search_with_score(self, q, k):
        self.log.append(("embed_each", self.name))
        return [(_Doc(f"chunk::{self.name}"), 0.5)]


@pytest.fixture
def rag(monkeypatch):
    """Wire fakes: 3 manual collections + hybrid OFF (BM25 ทดสอบแยกอยู่แล้ว)."""
    monkeypatch.setitem(config.config.setdefault("search", {}), "hybrid_enabled", False)
    log = []
    emb = _FakeEmb()
    monkeypatch.setattr(rag_engine, "_get_embeddings", lambda: emb)
    monkeypatch.setattr(rag_engine, "_get_db", lambda collection_name=None: _FakeDB(collection_name, log))
    monkeypatch.setattr(rag_engine, "_list_collections", lambda: ["col_a", "col_b", "col_c", "user_feedback"])
    monkeypatch.setattr(rag_engine, "_format_results", lambda ds: f"RESULT:{len(ds)}")
    return emb, log


def test_unscoped_search_embeds_query_once(rag):
    emb, log = rag
    out = rag_engine.search_manual("มอเตอร์สั่นผิดปกติ")
    assert out.startswith("RESULT:")
    assert emb.calls == 1                                # embed ครั้งเดียว ไม่ใช่ N ครั้ง
    assert [c for c in log if c[0] == "by_vector"] and not [c for c in log if c[0] == "embed_each"]
    assert {name for _m, name in log} == {"col_a", "col_b", "col_c"}   # ครบทุก manual col


def test_scoped_search_embeds_query_once(monkeypatch, rag):
    emb, log = rag
    from engines.document_processor import _collection_name
    cols = [_collection_name("Robot Controller", "Kawasaki", "T", k) for k in ("Manual", "Knowledge")]
    monkeypatch.setattr(rag_engine, "_list_collections", lambda: cols)
    out = rag_engine.search_manual("D0001", doc_type="Robot Controller", brand="Kawasaki", model="T")
    assert out.startswith("RESULT:")
    assert emb.calls == 1
    assert not [c for c in log if c[0] == "embed_each"]


def test_embed_failure_falls_back_to_per_collection(monkeypatch, rag):
    _emb, log = rag
    bad = _FakeEmb(fail=True)
    monkeypatch.setattr(rag_engine, "_get_embeddings", lambda: bad)
    out = rag_engine.search_manual("มอเตอร์สั่น")
    # embed ล้ม → ใช้ทางเดิม (db embed เองต่อ collection) — ผลลัพธ์ยังมา ไม่ throw
    assert out.startswith("RESULT:")
    assert [c for c in log if c[0] == "embed_each"] and not [c for c in log if c[0] == "by_vector"]
