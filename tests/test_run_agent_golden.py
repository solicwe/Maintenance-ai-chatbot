"""Golden tests ของ run_agent — สมองประกอบ context ของแชท (เดิม coverage 43%:
เทสอื่น fake run_agent ทิ้งหมด จึงไม่มีอะไรจับ regression ของ orchestration นี้).

fake ทุก engine ที่ module ของ agent (ชื่อ bind ไว้ตอน import) + ที่ package
สำหรับ import แบบ lazy (error_table / cross_ref) — ไม่มี AI/DB จริง.
"""
import pytest

from agents import maintenance_agent as ma
from utils.conversation_memory import get_memory, clear_memory


@pytest.fixture
def quiet(monkeypatch):
    """ทุก source เงียบ (เจอศูนย์) — แต่ละเทสค่อย override เฉพาะตัวที่ต้องการ."""
    monkeypatch.setattr(ma, "detect_problem", lambda text: None)
    monkeypatch.setattr(ma, "is_active", lambda sid: False)
    monkeypatch.setattr(ma, "search_graph", lambda code, **k: None)
    monkeypatch.setattr(ma, "search_error", lambda code, **k: None)
    monkeypatch.setattr(ma, "search_manual", lambda q, *a, **k: "")
    monkeypatch.setattr(ma, "search_breakdown", lambda q, e: "")
    monkeypatch.setattr("engines.error_table.manual_reference_context", lambda *a, **k: "")
    monkeypatch.setattr("engines.error_table.format_parts_context", lambda *a, **k: "")
    monkeypatch.setattr("engines.cross_ref.crossref_context", lambda **k: "")
    return monkeypatch


_ERR_FULL = {"source": "manual.pdf", "page": 12, "detail_level": "full",
             "context": "Error message: CPU error (PC=XX). Main cause: Defective 1RA board."}


def test_code_found_assembles_all_blocks_and_content_rag_query(quiet):
    rag_queries = []
    quiet.setattr(ma, "search_graph", lambda code, **k: {"related": "E1001"})
    quiet.setattr(ma, "search_error", lambda code, **k: dict(_ERR_FULL))
    quiet.setattr(ma, "search_manual",
                  lambda q, *a, **k: rag_queries.append(q) or "manual page text about CPU error")
    quiet.setattr("engines.error_table.manual_reference_context", lambda *a, **k: "=== Manual Reference ===\np.3-20")
    quiet.setattr("engines.error_table.format_parts_context", lambda *a, **k: "=== Spare Parts & Stock ===\n1RA board")

    out = ma.run_agent("d0001 คืออะไร", doc_type="Robot Controller", brand="Kawasaki",
                       model="T", session_id="t_golden_found")

    assert "=== Knowledge Graph for D0001 ===" in out
    assert "=== Error Database: D0001 ===" in out and "Defective 1RA board" in out
    assert "=== Manual Reference ===" in out
    assert "=== Spare Parts & Stock ===" in out
    assert "=== Manual Search Results ===" in out
    # RAG ต้องค้นด้วย "เนื้อหาของ error" ไม่ใช่รหัสลอย ๆ (กันหน้า index/part-number)
    assert rag_queries and "CPU error" in rag_queries[0] and "Defective 1RA board" in rag_queries[0]
    # เจอ code ในสโคป → ไม่มี NOTE ว่าไม่พบ
    assert "was NOT found" not in out


def test_unknown_code_in_scope_notes_and_skips_bare_code_rag(quiet):
    called = []
    quiet.setattr(ma, "search_manual", lambda q, *a, **k: called.append(q) or "")
    # มีแค่รหัสลอย ๆ ที่ไม่รู้จัก → มี NOTE + ห้ามเอารหัสเปล่าไปค้น RAG (เป็น noise)
    out = ma.run_agent("E9999", doc_type="Robot Controller", brand="Kawasaki",
                       model="T", session_id="t_golden_unknown")
    assert "E9999 was NOT found in the Robot Controller/Kawasaki/T database" in out
    assert called == []
    # แต่ถ้าพิมพ์คำถามเพิ่มมาด้วย → ค้นด้วยคำถามที่เหลือ (ตัดรหัสออก)
    out2 = ma.run_agent("E9999 เครื่องสั่นผิดปกติ", doc_type="Robot Controller",
                        brand="Kawasaki", model="T", session_id="t_golden_unknown2")
    assert called and "เครื่องสั่นผิดปกติ" in called[0] and "E9999" not in called[0]
    assert out2  # ยังมีบล็อก NOTE ให้โมเดลใช้


def test_thin_table_entry_adds_honesty_note(quiet):
    thin = {"source": "m.pdf", "page": 1, "detail_level": "table",
            "context": "E1000 -561 ADC channel error."}
    quiet.setattr(ma, "search_error", lambda code, **k: dict(thin))
    out = ma.run_agent("E1000", session_id="t_golden_thin")
    assert "แบบย่อ" in out and "อย่าเดา" in out       # honesty note สำหรับ entry บาง


def test_followup_inherits_code_without_notfound_note(quiet):
    sid = "t_golden_inherit"
    clear_memory(sid)
    get_memory(sid).add_message("d0001 คืออะไร", "D0001 : CPU error ...", "ai_response")
    seen = []
    quiet.setattr(ma, "search_error", lambda code, **k: seen.append(code) or None)
    try:
        out = ma.run_agent("อะไหล่อะไรพัง", doc_type="Robot Controller", brand="Kawasaki",
                           model="T", session_id=sid)
        assert seen == ["D0001"]                     # สืบทอดรหัสจากบทสนทนาก่อนหน้า
        # รหัสที่สืบทอดมา (ผู้ใช้ไม่ได้พิมพ์เอง) → ไม่ควรมีคำเตือน "ไม่พบรหัส"
        assert "was NOT found" not in (out or "")
    finally:
        clear_memory(sid)


def test_each_failing_source_is_tagged_degraded_but_pipeline_continues(quiet):
    def boom(*a, **k):
        raise RuntimeError("down")
    quiet.setattr(ma, "search_graph", boom)
    quiet.setattr(ma, "search_error", boom)
    quiet.setattr(ma, "search_manual", boom)
    quiet.setattr("engines.error_table.manual_reference_context", boom)
    quiet.setattr("engines.cross_ref.crossref_context", boom)
    errors: list = []
    out = ma.run_agent("D0001 เสียทำไง", session_id="t_golden_degraded", errors=errors)
    # ทุก source ที่ throw ถูกติดแท็ก (ให้ pipeline โชว์ degraded ไม่ใช่ refusal)
    assert set(errors) == {"graph", "error_db", "rag", "parts_manual", "cross_ref"}
    assert out == "" or "===" not in out             # ไม่มี context ปลอมหลุดออกไป


def test_troubleshooting_start_and_cancel(quiet):
    quiet.setattr(ma, "detect_problem", lambda text: "motor_noise")
    quiet.setattr(ma, "start", lambda p, sid: "Q1: เสียงมาจากไหน?")
    assert ma.run_agent("มอเตอร์เสียงดัง", session_id="t_golden_ts") == "Q1: เสียงมาจากไหน?"

    # flow ค้างอยู่ + ผู้ใช้พิมพ์ยกเลิก → cancel แล้วไหลลงการค้นหาปกติ
    cancelled = []
    quiet.setattr(ma, "detect_problem", lambda text: None)
    quiet.setattr(ma, "is_active", lambda sid: True)
    quiet.setattr(ma, "cancel", lambda sid: cancelled.append(sid))
    out = ma.run_agent("ยกเลิก", session_id="t_golden_cancel")
    assert cancelled == ["t_golden_cancel"]
    assert out == ""                                  # ไม่มี context อะไรเจอ → คืนว่าง


def test_local_provider_includes_breakdown_history(quiet, monkeypatch):
    from config import config
    monkeypatch.setitem(config.config.setdefault("sources", {}), "provider", "local")
    quiet.setattr(ma, "search_breakdown", lambda q, e: "=== MC Breakdown History ===\n[Record 1]")
    out = ma.run_agent("เครื่อง P-0001 เคยพังไหม", equipment="P-0001", session_id="t_golden_bd")
    assert "MC Breakdown History" in out


def test_crossref_block_is_appended(quiet):
    quiet.setattr("engines.cross_ref.crossref_context",
                  lambda **k: "=== Machine Info ===\nP-0001 Press A")
    out = ma.run_agent("P-0001 คือเครื่องอะไร", session_id="t_golden_xref")
    assert "=== Machine Info ===" in out
