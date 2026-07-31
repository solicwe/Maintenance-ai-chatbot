"""เทสตรงของ knowledge_manager (เดิม coverage 34%) — CRUD ของ error DB ที่หน้า
/documents แท็บข้อมูลใช้ รวมถึงตัวกันข้อมูลหาย (_load_json_strict) ที่สำคัญสุด:
create บนไฟล์เสียต้อง "พังดัง ๆ" ไม่ใช่เงียบ ๆ แล้วเขียนทับทั้งฐาน.

isolate: ชี้ ERROR_DB_PATH ไป tmp + ปิด _reload_error_engine (แตะ engine จริง)."""
import json

import pytest

from engines import knowledge_manager as km


@pytest.fixture
def edb(tmp_path, monkeypatch):
    p = tmp_path / "error_db.json"
    monkeypatch.setattr(km, "ERROR_DB_PATH", str(p))
    monkeypatch.setattr(km, "_reload_error_engine", lambda: None)
    return p


_T = {"doc_type": "Robot Controller", "brand": "Kawasaki", "model": "T"}
_S = {"doc_type": "Robot Controller", "brand": "Kawasaki", "model": "S+"}


def test_create_get_roundtrip_scoped(edb):
    km.error_create("D0001", "m.pdf", 12, "CPU error", **_T)
    got = km.error_get("D0001", **_T)
    assert got["context"] == "CPU error" and got["page"] == 12
    assert km.error_get("D0001", **_S) is None          # คนละ controller → ไม่เจอ
    assert km.error_get("NOPE") is None


def test_create_duplicate_raises(edb):
    km.error_create("D0001", "m.pdf", 1, "x")
    with pytest.raises(ValueError):
        km.error_create("D0001", "m.pdf", 1, "y")


def test_create_on_corrupt_file_aborts_instead_of_wiping(edb):
    # การ์ดข้อมูลหาย: read_json ปกติจะกลืนไฟล์เสียเป็น {} → create แล้ว save
    # จะ"เขียนทับทุก entry ที่เคยมี" — ต้อง raise และคงไฟล์เดิมไว้แทน
    edb.write_text('{"D0001": [{"source": "m.pdf"', encoding="utf-8")   # JSON ขาด
    before = edb.read_text(encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        km.error_create("E9999", "m.pdf", 1, "new")
    assert edb.read_text(encoding="utf-8") == before     # ไฟล์เดิมไม่ถูกแตะ


def test_update_edits_only_that_controller(edb):
    km.error_create("D0001", "t.pdf", 1, "T text", **_T)
    # เติม controller ที่สองให้ code เดียวกัน (schema per-controller list)
    db = json.loads(edb.read_text(encoding="utf-8"))
    db["D0001"].append({"source": "s.pdf", "page": 2, "context": "S text", **_S})
    edb.write_text(json.dumps(db), encoding="utf-8")

    km.error_update("D0001", context="T text v2", **_T)
    assert km.error_get("D0001", **_T)["context"] == "T text v2"
    assert km.error_get("D0001", **_S)["context"] == "S text"   # อีกตัวไม่ถูกแตะ

    with pytest.raises(KeyError):
        km.error_update("D0001", context="x", doc_type="PLC", brand="DemoPLC", model="PCS")
    with pytest.raises(KeyError):
        km.error_update("NOPE", context="x")


def test_delete_scoped_keeps_other_controllers(edb):
    km.error_create("D0001", "t.pdf", 1, "T text", **_T)
    db = json.loads(edb.read_text(encoding="utf-8"))
    db["D0001"].append({"source": "s.pdf", "page": 2, "context": "S text", **_S})
    edb.write_text(json.dumps(db), encoding="utf-8")

    assert km.error_delete("D0001", **_T) is True        # ลบเฉพาะฝั่ง T
    assert km.error_get("D0001", **_S)["context"] == "S text"
    assert km.error_delete("D0001", **_T) is False       # ลบซ้ำ → ไม่มีแล้ว
    assert km.error_delete("D0001", **_S) is True        # ตัวสุดท้าย → code หายทั้งตัว
    assert "D0001" not in json.loads(edb.read_text(encoding="utf-8"))
    assert km.error_delete("D0001") is False


def test_error_list_flattens_filters_and_paginates(edb):
    km.error_create("D0001", "t.pdf", 1, "CPU error", **_T)
    db = json.loads(edb.read_text(encoding="utf-8"))
    db["D0001"].append({"source": "s.pdf", "page": 2, "context": "CPU error S", **_S})
    db["E1000"] = [{"source": "t.pdf", "page": 3, "context": "ADC error", **_T}]
    edb.write_text(json.dumps(db), encoding="utf-8")

    out = km.error_list()
    assert out["total"] == 3                             # หนึ่งแถวต่อ (code, controller)
    assert km.error_list(model="S+")["total"] == 1
    assert km.error_list(search="adc")["total"] == 1     # ค้นใน context แบบไม่สนตัวพิมพ์
    page = km.error_list(offset=1, limit=1)
    assert page["total"] == 3 and len(page["items"]) == 1
