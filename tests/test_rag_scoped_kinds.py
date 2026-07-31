"""ยืนยันว่า RAG (scoped) ค้นครบทั้ง Manual + Knowledge collection ของ controller.

collection ถูกแยกตาม kind (…_Manual / …_Knowledge) — ถ้า search_manual ยังคิดชื่อ
collection แบบไม่มี kind (ของเดิม) จะหา collection ไม่เจอ = RAG ใช้ไม่ได้.
"""
from engines import rag_engine
from engines.document_processor import _collection_name


def test_scoped_search_covers_both_kinds(monkeypatch):
    manual_col = _collection_name("Robot Controller", "Kawasaki", "T Controller", "Manual")
    know_col = _collection_name("Robot Controller", "Kawasaki", "T Controller", "Knowledge")
    assert manual_col != know_col

    monkeypatch.setattr(rag_engine, "_list_collections", lambda: [manual_col, know_col, "user_feedback"])
    # ห้ามหลุดไป embed จริง (network) — embed-once ถูกทดสอบแยกใน test_rag_embed_once
    monkeypatch.setattr(rag_engine, "_embed_query_once", lambda q: [0.1] * 8)
    searched = []

    def _fake_search(col, q, k, q_emb=None):
        searched.append(col)
        return [(f"doc::{col}", 0.1)]

    monkeypatch.setattr(rag_engine, "_search_collection", _fake_search)
    monkeypatch.setattr(rag_engine, "_format_results", lambda ds: f"RESULT:{len(ds)}")

    out = rag_engine.search_manual("D0001", doc_type="Robot Controller",
                                   brand="Kawasaki", model="T Controller")
    # ค้นทั้งสอง kind ของรุ่นนี้ และไม่แตะ collection อื่น
    assert manual_col in searched and know_col in searched
    assert "user_feedback" not in searched
    assert out == "RESULT:2"   # รวมผลจากทั้งสอง collection


def test_scoped_search_no_collection_returns_empty(monkeypatch):
    # มี collection อื่นอยู่ แต่ไม่มีของรุ่นนี้ → คืน "" (ยังไม่ ingest) ไม่ throw
    monkeypatch.setattr(rag_engine, "_list_collections", lambda: ["something_else"])
    monkeypatch.setattr(rag_engine, "_search_collection",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("ไม่ควรถูกค้น")))
    out = rag_engine.search_manual("D0001", doc_type="Robot Controller",
                                   brand="Kawasaki", model="T Controller")
    assert out == ""
