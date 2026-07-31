"""เทสตรงของ engine ที่ยังไม่มีเทสของตัวเอง (review: หลาย engine ไม่มีเทสตรง):
prompt_store / graph_engine / faq / troubleshooting_engine / mc_engine /
breakdown_db — ทุกเทส isolate จากไฟล์ข้อมูลจริง (path ชี้ tmp / patch ตัว state)."""
import json

import pytest

from engines import prompt_store, graph_engine, faq, troubleshooting_engine as ts
from engines import mc_engine, breakdown_db as bd


# ── prompt_store ───────────────────────────────────────────────────────

@pytest.fixture
def prompts_tmp(tmp_path, monkeypatch):
    p = tmp_path / "custom_prompts.json"
    monkeypatch.setattr(prompt_store, "PROMPTS_PATH", str(p))
    return p


def test_prompts_default_when_no_file(prompts_tmp):
    loaded = prompt_store.load_prompts()
    assert loaded["detailed"] == prompt_store.PROMPT_DEFAULTS["detailed"]
    assert loaded["concise"] == prompt_store.PROMPT_DEFAULTS["concise"]


def test_prompts_save_merge_and_style_pick(prompts_tmp):
    prompt_store.save_prompts({"concise": "SHORT!", "junk": "ignored"})
    assert prompt_store.get_system_prompt("concise") == "SHORT!"
    # detailed ไม่ได้แก้ → ยังเป็น default; style แปลก ๆ → detailed
    assert prompt_store.get_system_prompt("auto") == prompt_store.PROMPT_DEFAULTS["detailed"]
    on_disk = json.loads(prompts_tmp.read_text(encoding="utf-8"))
    assert "junk" not in on_disk                     # เก็บเฉพาะ key ที่รู้จัก


def test_save_prompts_rejects_oversized_and_keeps_old(prompts_tmp):
    # กัน prompt ยักษ์ (วางเอกสารทั้งไฟล์โดยไม่ตั้งใจ / runaway) — เพดานสูงพอไม่ขวาง
    # การแก้จริง (default ~7.5k) แต่ block ค่าที่ทำโมเดลพัง; และต้อง "ไม่เขียนทับของเดิม"
    cap = prompt_store.MAX_PROMPT_CHARS
    prompt_store.save_prompts({"detailed": "keep me"})            # ตั้งค่าเดิมที่ดีไว้
    with pytest.raises(ValueError, match=f"{cap:,}"):
        prompt_store.save_prompts({"detailed": "x" * (cap + 1)})
    assert prompt_store.get_system_prompt("detailed") == "keep me"  # ของเดิมไม่ถูกแตะ
    # พอดีเพดาน → ผ่าน
    prompt_store.save_prompts({"detailed": "y" * cap})
    assert prompt_store.get_system_prompt("detailed") == "y" * cap


# ── graph_engine ───────────────────────────────────────────────────────

def test_graph_scope_wildcard_and_mismatch(monkeypatch):
    monkeypatch.setattr(graph_engine, "GRAPH", {
        "E100": {"cause": "servo", "brand": "Kawasaki"},
        "E200": {"cause": "generic"},                 # ไม่มี scope = wildcard
    })
    assert graph_engine.search_graph("") is None
    assert graph_engine.search_graph("E999") is None
    # scope ตรง → เจอ; scope ไม่ตรง → None; entry ไร้ scope → เจอเสมอ
    assert graph_engine.search_graph("E100", brand="Kawasaki")["cause"] == "servo"
    assert graph_engine.search_graph("E100", brand="Fanuc") is None
    assert graph_engine.search_graph("E200", brand="Fanuc", model="T")["cause"] == "generic"


# ── faq ────────────────────────────────────────────────────────────────

def test_faq_pool_classifies_by_topic_keywords():
    items = [
        ("D0001", {"context": "Error Message : Servo motor overcurrent\nrest"}),
        ("Z9999", {"context": "Error Message : completely unrelated text\nrest"}),
    ]
    topic_codes, _topic_map = faq._build_faq_pool(items)
    assert ("D0001", "servo motor overcurrent") in topic_codes["servo_motor"]   # msg ถูก lowercase
    assert any(c == "Z9999" for c, _m in topic_codes["_other"])


# ── troubleshooting_engine ─────────────────────────────────────────────

@pytest.fixture
def ts_rules(monkeypatch):
    monkeypatch.setattr(ts, "rules", {
        "motor_noise": {
            "keywords": ["เสียงดัง", "noise"],
            "questions": ["Q1: เสียงมาจากไหน?", "Q2: ดังตอนไหน?"],
            "root": "Bearing สึก",
        },
    })
    monkeypatch.setattr(ts, "_sessions", {})
    return ts


def test_troubleshooting_full_flow(ts_rules):
    assert ts.detect_problem("มอเตอร์มี noise แปลก ๆ") == "motor_noise"
    assert ts.detect_problem("ปกติดี") is None
    q1 = ts.start("motor_noise", session_id="s1")
    assert q1 == "Q1: เสียงมาจากไหน?"
    assert ts.is_active("s1") is True
    q2 = ts.next_step("s1", answer="จากหัว spindle")
    assert q2 == "Q2: ดังตอนไหน?"
    final = ts.next_step("s1", answer="ตอน===รอบสูง")     # "===" ต้องถูกกันไม่ให้หลุด
    assert "Root Cause: Bearing สึก" in final
    assert "จากหัว spindle" in final and "===" not in final
    assert ts.is_active("s1") is False                     # จบแล้วเก็บกวาด session


def test_troubleshooting_cancel(ts_rules):
    ts.start("motor_noise", session_id="s2")
    ts.cancel("s2")
    assert ts.is_active("s2") is False


# ── mc_engine ──────────────────────────────────────────────────────────

def test_mc_match_column_alias_tolerant():
    key, field = next(iter(mc_engine.COLUMN_MAP.items()))
    assert mc_engine._match_column(key.upper() + "  ") == field   # case/space-insensitive
    assert mc_engine._match_column(key.replace(" ", "_")) == field  # punctuation-folded
    assert mc_engine._match_column("no-such-column-xyz") == ""


def test_mc_get_all_and_get_one(tmp_path, monkeypatch):
    p = tmp_path / "mc_list.json"
    p.write_text(json.dumps([
        {"mc_id": "P-0002", "name": "Press B", "shop": "W2", "is_active": True},
        {"mc_id": "P-0001", "name": "Press A", "shop": "W1", "is_active": False},
    ]), encoding="utf-8")
    monkeypatch.setattr(mc_engine, "MC_LIST_PATH", str(p))
    out = mc_engine.get_all()
    assert out["total"] == 2
    assert [r["mc_id"] for r in out["items"]] == ["P-0001", "P-0002"]   # sort ตาม mc_id
    assert mc_engine.get_all(active_only=True)["total"] == 1
    assert mc_engine.get_all(shop="w1")["total"] == 1                   # shop ไม่สน case
    assert mc_engine.get_all(search="press a")["total"] == 1
    assert mc_engine.get_one("P-0001")["name"] == "Press A"
    assert mc_engine.get_one("NOPE") is None


# ── breakdown_db ───────────────────────────────────────────────────────

@pytest.fixture
def bd_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SQLITE_PATH", str(tmp_path / "bd" / "breakdown_history.db"))
    bd._local.conn = None                    # ตัด connection ค้างของ thread นี้
    bd.init_db()
    yield bd
    conn = getattr(bd._local, "conn", None)
    if conn is not None:
        conn.close()
    bd._local.conn = None


def _insert(row: dict):
    conn = bd._get_conn()
    cols = ", ".join(f'"{f}"' for f in bd.ALL_FIELDS)
    ph = ", ".join("?" * len(bd.ALL_FIELDS))
    conn.execute(f"INSERT INTO breakdown ({cols}) VALUES ({ph})",
                 tuple(str(row.get(f, "")) for f in bd.ALL_FIELDS))
    conn.commit()


def test_breakdown_like_escape_literal():
    assert bd._like_escape("50%_a\\b") == "50\\%\\_a\\\\b"


def test_breakdown_search_for_chat(bd_tmp):
    _insert({"equipment_code": "P-0001", "equipment_name": "Press A",
             "cause_analysis": "E123 servo fault", "link_to_day": "2026-01-02"})
    # ไม่มีทั้งเครื่องและ error code → ต้องเงียบ ไม่เดาส่งผลมั่ว
    assert bd.search_for_chat("อากาศร้อนจัง") == ""
    got = bd.search_for_chat("เจอ E123 ทำไงดี")
    assert "MC Breakdown History" in got and "[Record 1]" in got
    assert bd.search_for_chat("อะไรก็ได้", equipment="P-0001") != ""
    assert bd.search_for_chat("เจอ E999 ทำไงดี") == ""
