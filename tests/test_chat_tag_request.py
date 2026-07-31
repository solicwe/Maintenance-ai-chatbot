"""ทดสอบ helper ของ chat "ขอ Mechanism" (tag request) ใน chat_pipeline.

ไม่แตะ AI จริง — เทส pure logic ของ _requested_tag / _is_tag_request / _tag_payload.
"""
from services import chat_pipeline as cp


def test_requested_tag_detects_mechanism():
    assert cp._requested_tag("ขอ Mechanism T controller") == "Mechanism"
    assert cp._requested_tag("อยากได้กลไก") == "Mechanism"
    assert cp._requested_tag("ราคาเท่าไหร่") is None


def test_is_tag_request_needs_a_command_verb():
    assert cp._is_tag_request("ขอ Mechanism T") is True
    assert cp._is_tag_request("ดู mechanism ของ C") is True
    # ไม่มีคำสั่ง (ขอ/ดู/…) → เป็นคำถามปกติ ไม่ใช่ tag request
    assert cp._is_tag_request("mechanism คืออะไร") is False


def test_tag_payload_scopes_by_controller(tmp_path, monkeypatch):
    f = tmp_path / "mech.pdf"
    f.write_bytes(b"%PDF-1.4")
    fake = [
        {"brand": "Kawasaki", "model": "T", "kind": "Manual", "category": "Mechanical",
         "tag": "Mechanism", "file_path": str(f), "pages": 3},
        {"brand": "Kawasaki", "model": "T", "kind": "Manual", "category": "Electrical",
         "tag": "", "file_path": str(f)},
    ]
    import engines.document_processor as dp

    def _docs_by_tag(tag, brand="", model=""):
        out = []
        for e in fake:
            if (e.get("tag") or "").lower() != tag.lower():
                continue
            if brand and e["brand"] != brand:
                continue
            if model and e["model"] != model:
                continue
            out.append(e)
        return out

    monkeypatch.setattr(dp, "get_catalog", lambda: fake)
    monkeypatch.setattr(dp, "docs_by_tag", _docs_by_tag)

    p = cp._tag_payload("ขอ Mechanism", "Mechanism", None, "Kawasaki", "T")
    assert p is not None
    assert p["count"] == 1
    assert p["tag"] == "Mechanism"
    assert p["items"][0]["file"] == "mech.pdf"
    # ไม่มีไฟล์ tag นี้สำหรับ controller อื่น → None
    assert cp._tag_payload("ขอ Mechanism", "Mechanism", None, "Fanuc", "R30") is None


def test_tag_payload_skips_missing_files(monkeypatch):
    fake = [{"brand": "K", "model": "T", "tag": "Mechanism",
             "file_path": "/no/such/file.pdf", "category": "Mechanical"}]
    import engines.document_processor as dp
    monkeypatch.setattr(dp, "get_catalog", lambda: fake)
    monkeypatch.setattr(dp, "docs_by_tag", lambda *a, **k: fake)
    assert cp._tag_payload("ขอ Mechanism", "Mechanism", None, "K", "T") is None
