"""MC List engine: upload Excel, CRUD, JSON storage

Columns: mc_id, name, location, shop, created_at, updated_at, is_active
"""

import os
import io
import json
import re
from datetime import datetime
from openpyxl import load_workbook
from utils.logger import logger
from utils.atomic_io import write_json_atomic

MC_LIST_PATH = os.path.join("data", "mc_list.json")
MC_LINKS_PATH = os.path.join("data", "mc_chat_links.json")

# Maps Excel header names -> internal field names
COLUMN_MAP = {
    "mc_id":        "mc_id",
    "mc id":        "mc_id",
    "mcid":         "mc_id",
    "id":           "mc_id",
    "รหัสเครื่อง":  "mc_id",
    "code":         "mc_id",

    "name":         "name",
    "mc name":      "name",
    "machine name": "name",
    "ชื่อเครื่อง":  "name",
    "equipment":    "name",
    "เครื่องจักร":  "name",

    "location":     "location",
    "ที่ตั้ง":      "location",
    "สถานที่":      "location",

    "shop":         "shop",
    "โรงงาน":       "shop",
    "area":         "shop",

    "created_at":   "created_at",
    "create_date":  "created_at",
    "วันที่สร้าง":  "created_at",

    "updated_at":   "updated_at",
    "update_date":  "updated_at",
    "วันที่อัพเดท": "updated_at",

    "is_active":    "is_active",
    "active":       "is_active",
    "status":       "is_active",
    "สถานะ":        "is_active",
}


def _load_db() -> list:
    if os.path.exists(MC_LIST_PATH):
        with open(MC_LIST_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def _save_db(data: list):
    write_json_atomic(MC_LIST_PATH, data, default=str)


def _match_column(header: str) -> str:
    h = header.strip().lower()
    if h in COLUMN_MAP:
        return COLUMN_MAP[h]
    # Punctuation/space-tolerant fallback. Keep the THAI block in the fold —
    # stripping only to [a-z0-9] reduced every Thai alias (และ header ไทยใด ๆ)
    # to "", so ANY Thai header matched the first Thai alias (→ junk sheets
    # parsed as an MC list).
    def _fold(s: str) -> str:
        return re.sub(r'[^a-z0-9ก-๙]', '', s)
    h_clean = _fold(h)
    if not h_clean:
        return ""
    for key, field in COLUMN_MAP.items():
        if _fold(key) == h_clean:
            return field
    return ""


def _cell_value(cell) -> str:
    if cell is None:
        return ""
    if isinstance(cell, datetime):
        return cell.strftime("%Y-%m-%d")
    if isinstance(cell, (int, float)):
        if cell == int(cell):
            return str(int(cell))
        return str(cell)
    return str(cell).strip()


def _load_workbook_any(file_bytes: bytes, filename: str):
    """Load Excel file, supporting both .xlsx (openpyxl) and .xls (xlrd).
    Returns list of (sheet_name, rows) where rows = list of list of values.
    """
    if filename.lower().endswith(".xls") and not filename.lower().endswith(".xlsx"):
        import xlrd
        wb = xlrd.open_workbook(file_contents=file_bytes)
        sheets = []
        for sheet_name in wb.sheet_names():
            ws = wb.sheet_by_name(sheet_name)
            rows = []
            for row_idx in range(ws.nrows):
                row_vals = []
                for col_idx in range(ws.ncols):
                    cell = ws.cell(row_idx, col_idx)
                    # xlrd date handling
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        try:
                            dt = xlrd.xldate_as_datetime(cell.value, wb.datemode)
                            row_vals.append(dt)
                        except Exception:
                            row_vals.append(cell.value)
                    else:
                        row_vals.append(cell.value)
                rows.append(row_vals)
            sheets.append((sheet_name, rows))
        return sheets
    else:
        wb = load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
        sheets = []
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows = []
            for row in ws.iter_rows():
                rows.append([cell.value if hasattr(cell, 'value') else cell for cell in row])
            sheets.append((sheet_name, rows))
        wb.close()
        return sheets


def parse_excel(file_bytes: bytes, filename: str) -> dict:
    """Parse an Excel file and extract MC list records."""
    sheets = _load_workbook_any(file_bytes, filename)

    all_records = []
    sheets_info = []

    for sheet_name, rows in sheets:
        if not rows:
            continue

        # Find header row
        header_row_idx = None
        col_map = {}
        col_headers = {}

        for row_idx, row in enumerate(rows[:10]):
            temp_map = {}
            temp_headers = {}
            for col_idx, cell in enumerate(row):
                val = _cell_value(cell)
                if not val:
                    continue
                field = _match_column(val)
                if field:
                    temp_map[col_idx] = field
                    temp_headers[col_idx] = val

            if len(temp_map) >= 2:
                header_row_idx = row_idx
                col_map = temp_map
                col_headers = temp_headers
                break

        if header_row_idx is None:
            continue

        # Parse data rows
        records = []
        skipped = 0
        for row in rows[header_row_idx + 1:]:
            record = {}
            has_data = False
            for col_idx, field in col_map.items():
                if col_idx < len(row):
                    val = _cell_value(row[col_idx])
                    if val:
                        has_data = True
                    record[field] = val

            if not has_data:
                skipped += 1
                continue

            # Normalize is_active to boolean-like
            active_val = record.get("is_active", "1")
            record["is_active"] = active_val in ("1", "true", "True", "yes", "Yes", "active", "Active", "")

            # Ensure required fields
            if not record.get("mc_id"):
                skipped += 1
                continue

            now = datetime.now().strftime("%Y-%m-%d")
            if not record.get("created_at"):
                record["created_at"] = now
            if not record.get("updated_at"):
                record["updated_at"] = now

            record["_source"] = filename
            record["_imported_at"] = datetime.now().isoformat()

            records.append(record)

        all_records.extend(records)
        mapped_names = {col_headers.get(k, ""): v for k, v in col_map.items()}
        sheets_info.append({
            "sheet": sheet_name,
            "columns_found": len(col_map),
            "columns_mapped": mapped_names,
            "rows": len(records),
            "skipped": skipped,
        })

    return {
        "records": all_records,
        "sheets": sheets_info,
        "total_rows": len(all_records),
        "filename": filename,
    }


def upload_mc_list(file_bytes: bytes, filename: str) -> dict:
    """Parse Excel and merge/upsert records into mc_list.json.
    If mc_id already exists, update it. Otherwise, add new.
    """
    result = parse_excel(file_bytes, filename)

    if not result["records"]:
        return {"added": 0, "updated": 0, "message": "ไม่พบข้อมูลที่ตรงรูปแบบในไฟล์ Excel", **result}

    db = _load_db()
    existing = {r["mc_id"]: i for i, r in enumerate(db)}

    added = 0
    updated = 0
    for rec in result["records"]:
        mc_id = rec["mc_id"]
        if mc_id in existing:
            # Update existing
            idx = existing[mc_id]
            rec["created_at"] = db[idx].get("created_at", rec.get("created_at", ""))
            rec["updated_at"] = datetime.now().strftime("%Y-%m-%d")
            db[idx] = rec
            updated += 1
        else:
            db.append(rec)
            existing[mc_id] = len(db) - 1
            added += 1

    _save_db(db)
    logger.info(f"MC List: added {added}, updated {updated} from {filename}")

    return {
        "added": added,
        "updated": updated,
        "total_in_db": len(db),
        "sheets": result["sheets"],
        "message": f"นำเข้า {added} รายการใหม่, อัพเดท {updated} รายการ จาก {filename}",
    }


def get_all(search: str = "", shop: str = "", active_only: bool = False,
            offset: int = 0, limit: int = 50) -> dict:
    """List MC records with optional search/filter"""
    db = _load_db()
    search_lower = search.lower()

    filtered = []
    for rec in db:
        if active_only and not rec.get("is_active", True):
            continue
        if shop and rec.get("shop", "").lower() != shop.lower():
            continue
        if search_lower:
            text = " ".join(str(v) for v in rec.values()).lower()
            if search_lower not in text:
                continue
        filtered.append(rec)

    # Sort by mc_id
    filtered.sort(key=lambda r: r.get("mc_id", ""))

    return {
        "total": len(filtered),
        "offset": offset,
        "limit": limit,
        "items": filtered[offset:offset + limit],
    }


def get_one(mc_id: str) -> dict | None:
    db = _load_db()
    for rec in db:
        if rec.get("mc_id") == mc_id:
            return rec
    return None


def create(mc_id: str, name: str, location: str = "", shop: str = "") -> dict:
    db = _load_db()
    for rec in db:
        if rec.get("mc_id") == mc_id:
            raise ValueError(f"MC ID '{mc_id}' already exists")

    now = datetime.now().strftime("%Y-%m-%d")
    entry = {
        "mc_id": mc_id,
        "name": name,
        "location": location,
        "shop": shop,
        "created_at": now,
        "updated_at": now,
        "is_active": True,
    }
    db.append(entry)
    _save_db(db)
    logger.info(f"MC created: {mc_id} - {name}")
    return entry


def update(mc_id: str, name: str = None, location: str = None,
           shop: str = None, is_active: bool = None) -> dict:
    db = _load_db()
    for rec in db:
        if rec.get("mc_id") == mc_id:
            if name is not None:
                rec["name"] = name
            if location is not None:
                rec["location"] = location
            if shop is not None:
                rec["shop"] = shop
            if is_active is not None:
                rec["is_active"] = is_active
            rec["updated_at"] = datetime.now().strftime("%Y-%m-%d")
            _save_db(db)
            logger.info(f"MC updated: {mc_id}")
            return rec
    raise KeyError(f"MC ID '{mc_id}' not found")


def delete(mc_id: str) -> bool:
    db = _load_db()
    original = len(db)
    db = [r for r in db if r.get("mc_id") != mc_id]
    if len(db) < original:
        _save_db(db)
        logger.info(f"MC deleted: {mc_id}")
        return True
    return False


def delete_all() -> int:
    db = _load_db()
    count = len(db)
    _save_db([])
    logger.info(f"Deleted all {count} MC records")
    return count


def get_stats() -> dict:
    db = _load_db()
    active = sum(1 for r in db if r.get("is_active", True))
    shops = set(r.get("shop", "") for r in db if r.get("shop"))
    sources = set(r.get("_source", "") for r in db if r.get("_source"))
    return {
        "total": len(db),
        "active": active,
        "inactive": len(db) - active,
        "shops": len(shops),
        "shop_list": sorted(shops),
        "sources": len(sources),
    }


def get_filters() -> dict:
    db = _load_db()
    shops = set()
    sources = set()
    for rec in db:
        v = rec.get("shop", "")
        if v:
            shops.add(v)
        v = rec.get("_source", "")
        if v:
            sources.add(v)
    return {
        "shops": sorted(shops),
        "sources": sorted(sources),
        "total": len(db),
    }


# ─── MC ↔ Manual (Chat AI) Links ─────────────────────────────────

def _load_links() -> list:
    if os.path.exists(MC_LINKS_PATH):
        with open(MC_LINKS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def _save_links(data: list):
    write_json_atomic(MC_LINKS_PATH, data)


def get_links(mc_id: str) -> list:
    """Get all manual links for an MC"""
    links = _load_links()
    return [l for l in links if l.get("mc_id") == mc_id]


def add_link(mc_id: str, doc_type: str, brand: str, model: str) -> dict:
    """Link an MC to a manual scope (doc_type/brand/model)"""
    links = _load_links()
    # Check duplicate
    for l in links:
        if (l.get("mc_id") == mc_id and l.get("doc_type") == doc_type
                and l.get("brand") == brand and l.get("model") == model):
            raise ValueError("Link already exists")

    entry = {
        "mc_id": mc_id,
        "doc_type": doc_type,
        "brand": brand,
        "model": model,
        "linked_at": datetime.now().isoformat(),
    }
    links.append(entry)
    _save_links(links)
    logger.info(f"MC link added: {mc_id} -> {doc_type}/{brand}/{model}")
    return entry


def remove_link(mc_id: str, doc_type: str, brand: str, model: str) -> bool:
    """Remove a specific MC-manual link"""
    links = _load_links()
    original = len(links)
    links = [l for l in links if not (
        l.get("mc_id") == mc_id and l.get("doc_type") == doc_type
        and l.get("brand") == brand and l.get("model") == model
    )]
    if len(links) < original:
        _save_links(links)
        logger.info(f"MC link removed: {mc_id} -> {doc_type}/{brand}/{model}")
        return True
    return False


def get_all_links() -> list:
    """Get all MC-manual links"""
    return _load_links()
