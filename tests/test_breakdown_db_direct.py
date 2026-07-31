"""เทสตรงของ breakdown_db ส่วนที่เหลือ (เดิม 44%): migrate จาก JSON เก่า,
insert/delete, get_all พร้อมตัวกรอง + LIKE escaping, filter dropdowns, สถิติ,
สรุปรายเครื่อง — ทุกอย่างบน SQLite ชั่วคราว ไม่มีข้อมูลจริง."""
import json

import pytest

from engines import breakdown_db as bd


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "SQLITE_PATH", str(tmp_path / "bd" / "breakdown_history.db"))
    monkeypatch.setattr(bd, "JSON_PATH", str(tmp_path / "breakdown_history.json"))
    bd._local.conn = None
    bd.init_db()
    yield bd
    conn = getattr(bd._local, "conn", None)
    if conn is not None:
        conn.close()
    bd._local.conn = None


def _rec(**kw):
    base = {"equipment_code": "P-0001", "equipment_name": "Press A", "event": "Breakdown",
            "cause": "Bearing", "problem_group": "Mechanical", "job_type": "BM",
            "cause_analysis": "bearing สึก 50% ของอายุ", "countermeasure": "เปลี่ยน bearing",
            "link_to_day": "2026-01-02", "_source": "up1.xlsx", "_source_label": "up1"}
    base.update(kw)
    return base


def test_insert_count_and_get_all_pagination(db):
    bd.insert_records([_rec(), _rec(equipment_name="Press B", link_to_day="2026-01-05"),
                       _rec(equipment_name="Lathe C", event="PM")])
    assert bd.get_count() == 3
    out = bd.get_all(limit=2)
    assert out["total"] == 3 and len(out["items"]) == 2
    assert out["items"][0]["link_to_day"] == "2026-01-05"     # ใหม่ → เก่า


def test_get_all_filters_case_insensitive_and_like_escaped(db):
    bd.insert_records([_rec(), _rec(equipment_name="Press B", event="PM",
                                    cause_analysis="motor ไหม้", countermeasure="เปลี่ยน motor")])
    assert bd.get_all(equipment="press a")["total"] == 1       # exact ไม่สนตัวพิมพ์
    assert bd.get_all(event="pm")["total"] == 1
    assert bd.get_all(search="50%")["total"] == 1              # % ใน search = literal
    assert bd.get_all(search="bearing")["total"] == 1          # ค้นใน cause_analysis
    assert bd.get_all(search="ไม่มีทางเจอ")["total"] == 0


def test_get_filters_excludes_junk_values(db):
    bd.insert_records([_rec(), _rec(equipment_name="Press B", cause="-"),
                       _rec(equipment_name="", cause="NA")])
    f = bd.get_filters()
    assert f["equipments"] == ["Press A", "Press B"]           # ค่าว่างหลุด
    assert f["causes"] == ["Bearing"]                          # "-", "NA" ถูกกรองทิ้ง
    assert f["total_records"] == 3


def test_get_stats_zero_and_counts(db):
    assert bd.get_stats() == {"total_records": 0, "equipments": 0, "sources": 0, "events": 0}
    bd.insert_records([_rec(), _rec(equipment_name="Press B")])
    s = bd.get_stats()
    assert s["total_records"] == 2 and s["equipments"] == 2 and s["events"] == 1


def test_delete_by_source_and_delete_all(db):
    bd.insert_records([_rec(), _rec(_source="up2.xlsx", equipment_name="Press B")])
    assert bd.delete_by_source("up1.xlsx") == 1
    assert bd.get_count() == 1
    assert bd.delete_by_source("no-such.xlsx") == 0
    assert bd.delete_all() == 1 and bd.get_count() == 0


def test_equipment_summary_orders_by_count_and_cleans_junk(db):
    bd.insert_records([_rec(), _rec(link_to_day="2026-02-01"),
                       _rec(equipment_name="Press B", event="-", cause="NA")])
    top = bd.get_equipment_summary()[0]
    assert top["equipment_name"] == "Press A" and top["count"] == 2
    assert top["last_date"] == "2026-02-01"
    other = bd.get_equipment_summary()[1]
    assert other["events"] == [] and other["causes"] == []     # "-"/"NA" ถูกล้าง


def test_migrate_from_json_once(db, tmp_path):
    (tmp_path / "breakdown_history.json").write_text(
        json.dumps([_rec(), _rec(equipment_name="Press B")]), encoding="utf-8")
    assert bd.migrate_from_json() == 2
    assert bd.get_count() == 2
    # เรียกซ้ำเมื่อ DB มีข้อมูลแล้ว → ข้าม (ไม่ import ซ้ำ)
    assert bd.migrate_from_json() == 2
    assert bd.get_count() == 2


def test_migrate_without_json_is_noop(db):
    assert bd.migrate_from_json() == 0 and bd.get_count() == 0
