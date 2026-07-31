"""เทสตรงของ mc_engine ส่วน Excel import (เดิม coverage 23%) — parse_excel คือ
logic เสี่ยงสุด (หา header เอง, map ชื่อคอลัมน์แบบ alias, ข้ามแถวขยะ) และ
upload_mc_list ต้อง upsert ไม่ใช่ append ซ้ำ. สร้าง workbook ในหน่วยความจำจริง
ผ่าน openpyxl (dependency ที่มีอยู่แล้ว) — ไม่มีไฟล์ fixture."""
import io
import json

from openpyxl import Workbook

from engines import mc_engine as mc


def _hdr(field: str) -> str:
    """ชื่อคอลัมน์จริงอันแรกที่ map ไป field นี้ (ไม่ hardcode ชื่อใน COLUMN_MAP)."""
    return next(k for k, v in mc.COLUMN_MAP.items() if v == field)


def _xlsx(rows) -> bytes:
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_excel_finds_header_maps_and_skips_junk():
    rows = [
        ["รายงานเครื่องจักร ประจำปี"],                      # แถวหัวรายงาน (ไม่ใช่ header)
        [_hdr("mc_id"), _hdr("name"), _hdr("shop")],       # header จริงอยู่แถว 2
        ["P-0001", "Press A", "W1"],
        ["", "", ""],                                       # แถวว่าง → ข้าม
        ["", "no id row", "W2"],                            # ไม่มี mc_id → ข้าม
        ["P-0002", "Press B", "W2"],
    ]
    out = mc.parse_excel(_xlsx(rows), "mc.xlsx")
    assert out["total_rows"] == 2
    ids = [r["mc_id"] for r in out["records"]]
    assert ids == ["P-0001", "P-0002"]
    assert out["records"][0]["name"] == "Press A" and out["records"][0]["shop"] == "W1"
    info = out["sheets"][0]
    assert info["columns_found"] == 3 and info["rows"] == 2 and info["skipped"] == 2
    assert out["records"][0]["_source"] == "mc.xlsx"


def test_parse_excel_header_alias_is_punctuation_tolerant():
    # _match_column พับ case/ช่องว่าง/เครื่องหมาย — header พิมพ์เพี้ยนเล็กน้อยต้องยังจับได้
    h = _hdr("mc_id")
    rows = [[h.upper().replace(" ", "_"), _hdr("name")], ["P-1", "A"]]
    out = mc.parse_excel(_xlsx(rows), "m.xlsx")
    assert out["total_rows"] == 1 and out["records"][0]["mc_id"] == "P-1"


def test_parse_excel_no_recognizable_header_returns_empty():
    out = mc.parse_excel(_xlsx([["ก", "ข"], ["1", "2"]]), "junk.xlsx")
    assert out["total_rows"] == 0 and out["records"] == []


def test_upload_mc_list_upserts_by_mc_id(tmp_path, monkeypatch):
    monkeypatch.setattr(mc, "MC_LIST_PATH", str(tmp_path / "mc_list.json"))
    hdr = [_hdr("mc_id"), _hdr("name")]

    r1 = mc.upload_mc_list(_xlsx([hdr, ["P-0001", "Press A"], ["P-0002", "Press B"]]), "v1.xlsx")
    assert r1["added"] == 2 and r1["updated"] == 0

    # ไฟล์ใหม่: แก้ชื่อ P-0001 + เพิ่ม P-0003 → ต้อง update 1 / add 1 ไม่ใช่ append ซ้ำ
    r2 = mc.upload_mc_list(_xlsx([hdr, ["P-0001", "Press A (rev2)"], ["P-0003", "Press C"]]), "v2.xlsx")
    assert r2["added"] == 1 and r2["updated"] == 1 and r2["total_in_db"] == 3

    db = json.loads((tmp_path / "mc_list.json").read_text(encoding="utf-8"))
    by_id = {r["mc_id"]: r for r in db}
    assert len(db) == 3 and by_id["P-0001"]["name"] == "Press A (rev2)"


def test_upload_mc_list_empty_file_reports_no_records(tmp_path, monkeypatch):
    monkeypatch.setattr(mc, "MC_LIST_PATH", str(tmp_path / "mc_list.json"))
    out = mc.upload_mc_list(_xlsx([["ไม่ใช่ header"]]), "junk.xlsx")
    assert out["added"] == 0 and out["updated"] == 0
