"""Feedback learning loop — proves it actually works, offline.

Covers the full cycle the owner asked to demonstrate: save → list → it gets
indexed for retrieval ("ถามได้") → edit → delete. The ChromaDB vector store and
the LLM embeddings are stubbed with an in-memory fake, so the test needs neither
the AI server nor a real db/ directory.
"""
import pytest
import engines.feedback_engine as fb


class _FakeVS:
    """Minimal stand-in for the user_feedback Chroma collection."""
    def __init__(self):
        self.docs = {}

    def add_texts(self, texts, metadatas, ids):
        for t, m, i in zip(texts, metadatas, ids, strict=False):
            self.docs[i] = {"text": t, "meta": m}

    def delete(self, ids):
        for i in ids:
            self.docs.pop(i, None)


@pytest.fixture
def fb_env(tmp_path, monkeypatch):
    monkeypatch.setattr(fb, "FEEDBACK_PATH", str(tmp_path / "feedback.json"))
    vs = _FakeVS()
    monkeypatch.setattr(fb, "_get_db", lambda: vs)
    return vs


def test_save_list_index_edit_delete(fb_env):
    # save  →  audit log + vector index
    fb.save_feedback("เครื่องไม่ทำงาน ทำยังไง", "ลองรีสตาร์ทคอนโทรลเลอร์", "up", "ตอบดี", session="s1")
    items = fb.list_feedback()
    assert len(items) == 1
    fid = items[0]["id"]
    assert items[0]["rating"] == "up"
    assert items[0]["question"].startswith("เครื่อง")
    assert fid in fb_env.docs                      # indexed so similar questions can retrieve it

    # edit  →  rating/comment change + re-index
    fb.update_feedback(fid, rating="down", comment="อยากให้บอกหน้า manual ด้วย")
    edited = fb.list_feedback()[0]
    assert edited["rating"] == "down" and "manual" in edited["comment"]
    assert fb_env.docs[fid]["meta"]["rating"] == "down"

    # delete  →  gone from both stores
    assert fb.delete_feedback(fid) is True
    assert fb.list_feedback() == []
    assert fid not in fb_env.docs
    assert fb.delete_feedback(fid) is False        # already gone


def test_guidance_built_from_past_feedback(monkeypatch):
    # "ถามได้": a similar new question pulls the past lesson into the prompt block
    monkeypatch.setattr(fb, "get_relevant_feedback", lambda q: [
        {"rating": "down", "comment": "ต้องบอกหน้าคู่มือด้วย", "question": "error D0001 คืออะไร"},
    ])
    g = fb.build_feedback_guidance("D0001 แก้ยังไง")
    assert "ต้องบอกหน้าคู่มือด้วย" in g
    assert "บทเรียนจาก feedback" in g


def test_guidance_empty_when_no_match(monkeypatch):
    monkeypatch.setattr(fb, "get_relevant_feedback", lambda q: [])
    assert fb.build_feedback_guidance("คำถามที่ไม่เคยมีใครถาม") == ""
