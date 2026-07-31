"""Error-table (Excel) loader → error_db import + editable Part→YA map.

Single source of truth: ``data/error_table_list.xlsx``
  • sheet "Kawasaki T Series Controller" — per-code error table (T Controller)
  • sheet "Part_List_Summary"            — Replacement_Parts_Candidate → YA

What this module provides
  • seed/maintain ``data/part_ya_map.json`` (the editable Part→YA map the admin
    page edits by hand; YA links to MT_Part.PART_NO / BOM.Part_YA for stock),
  • import the error table into ``error_db.json`` (scoped to T Controller) so the
    Knowledge dashboard AND the AI use it — enriched with category / cause /
    countermeasure / replacement parts / manual page numbers.

All writes are atomic; the error_db import backs up first and only touches the
T Controller entry of each code (other controllers' entries are preserved).
"""

import os
import json
from utils.logger import logger
from utils.atomic_io import write_json_atomic, read_json

from engines.error_table.columns import _parse_part_rows, _rows_from_xlsx
import engines.error_table._base as _base  # path CONSTANTS via _base.X → one redirectable source (tests patch _base, not N snapshots)
from engines.error_table._base import _ERR_SHEET, _PART_SHEET, _PART_YA_LOCK, _XLSX_LOCK, _part_ya_path, _scope_part_sheet, _scope_xlsx, _scope_ya_xlsx, ensure_registry



def list_controllers(with_counts: bool = False) -> list:
    """Registered controllers for the dropdown / explorer: [{scope_key, doc_type, brand,
    model, …}]. with_counts=True also fills error_rows / part_ya_total / part_ya_unmapped
    per controller (reads each xlsx/json — best-effort, used for the folder labels)."""
    reg = ensure_registry()
    out = []
    for k, e in reg.items():
        item = {"scope_key": k, "doc_type": e.get("doc_type"), "brand": e.get("brand"),
                "model": e.get("model"), "updated_at": e.get("updated_at"),
                "legacy": bool(e.get("legacy")),
                "has_error": os.path.exists(_scope_xlsx(k)),
                "has_ya": os.path.exists(_scope_ya_xlsx(k)),
                "has_file": os.path.exists(_scope_xlsx(k))}
        if with_counts:
            try:
                item["error_rows"] = len(load_error_rows_for(k))
            except Exception:
                item["error_rows"] = None
            try:
                ya = load_part_ya(k)
                item["part_ya_total"] = len(ya)
                item["part_ya_unmapped"] = sum(1 for v in ya.values() if not (v or {}).get("ya"))
            except Exception:
                item["part_ya_total"] = item["part_ya_unmapped"] = None
        out.append(item)
    out.sort(key=lambda x: (x["doc_type"] or "", x["brand"] or "", x["model"] or ""))
    return out



def load_error_rows_for(skey: str) -> list:
    """Error rows for one registered controller (by scope_key)."""
    e = ensure_registry().get(skey)
    if not e:
        return []
    path = _scope_xlsx(skey)   # separate error_file, else combined file
    if not os.path.exists(path):
        return []
    return _rows_from_xlsx(path, e.get("error_sheet") or _ERR_SHEET)



def _load_wb():
    import openpyxl
    return openpyxl.load_workbook(_base.ERROR_TABLE_XLSX, data_only=True)



def load_error_rows() -> list:
    """Every error row from the T-series sheet as a list of dicts (by header)."""
    ws = _load_wb()[_ERR_SHEET]
    hdr = [c.value for c in ws[1]]
    rows = []
    for r in ws.iter_rows(min_row=2, values_only=True):
        d = {hdr[i]: r[i] for i in range(len(hdr))}
        if d.get("Code"):
            rows.append(d)
    return rows



def load_part_candidates() -> list:
    """[(candidate_name, ya)] from the Excel Part_List_Summary sheet (header-aware)."""
    ws = _load_wb()[_PART_SHEET]
    return _parse_part_rows(list(ws.iter_rows(min_row=1, values_only=True)))



def load_part_candidates_for(scope: str | None = None) -> list:
    """[(candidate_name, ya)] from one scope's YA Excel Part_List_Summary sheet."""
    path, sheet = _scope_ya_xlsx(scope), _scope_part_sheet(scope)
    if not os.path.exists(path):
        return []
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    if sheet not in wb.sheetnames:
        return []
    return _parse_part_rows(list(wb[sheet].iter_rows(min_row=1, values_only=True)))



def load_part_ya(scope: str | None = None) -> dict:
    """{candidate_name: {"ya": "...", "note": "..."}} — read for the admin page / resolver.
    scope = a controller scope_key (None/legacy T → the global part_ya_map.json)."""
    return read_json(_part_ya_path(scope), default={}) or {}



def save_part_ya(data: dict, scope: str | None = None):
    write_json_atomic(_part_ya_path(scope), data)



def _write_part_ya_to_excel(candidate: str, ya: str, scope: str | None = None) -> bool:
    """Mirror a candidate→YA mapping into the scope's Excel Part_List_Summary sheet so
    the xlsx stays the single source of truth (col A = candidate, col B = YA).
    Upsert: update the matching row, else append a new one. Backs up to .bak and
    writes atomically. BEST-EFFORT — returns False (logged, not raised) if the file
    is missing or locked (e.g. open in Excel on Windows); the JSON map is already saved."""
    cand = (candidate or "").strip()
    xlsx, psheet = _scope_ya_xlsx(scope), _scope_part_sheet(scope)
    if not cand or not os.path.exists(xlsx):
        return False
    try:
        import openpyxl, shutil
        with _XLSX_LOCK:
            try:
                shutil.copyfile(xlsx, xlsx + ".bak")
            except Exception as e:
                logger.warning(f"part_ya excel .bak failed: {e}")
            wb = openpyxl.load_workbook(xlsx)
            ws = wb[psheet] if psheet in wb.sheetnames else wb.create_sheet(psheet)
            if ws.max_row < 1 or not (ws[1] and ws[1][0].value):
                ws.cell(row=1, column=1, value="Replacement_Parts_Candidate")
                ws.cell(row=1, column=2, value="YA")
            hit = False
            for row in ws.iter_rows(min_row=2):
                if str(row[0].value or "").strip() == cand:
                    row[1].value = ya or None
                    hit = True
                    break
            if not hit:
                ws.append([cand, ya or None])
            tmp = xlsx + ".tmp"
            wb.save(tmp)
            os.replace(tmp, xlsx)
        return True
    except Exception as e:
        logger.warning(f"part_ya excel write-back failed for {cand!r} (kept in JSON): {e}")
        return False



def seed_part_ya_map(overwrite: bool = False) -> dict:
    """Create/refresh part_ya_map.json from the Excel.

    Manual edits are PRESERVED (existing candidates keep their YA) unless
    overwrite=True; new candidates found in the Excel are always added (blank YA
    if the Excel has none) so the admin can fill them in.
    """
    existing = {} if overwrite else load_part_ya()
    added = 0
    for cand, ya in load_part_candidates():
        if cand not in existing:
            existing[cand] = {"ya": ya, "note": ""}
            added += 1
        elif overwrite:
            existing[cand]["ya"] = ya
    save_part_ya(existing)
    logger.info(f"part_ya_map seeded: {len(existing)} candidates (+{added} new), overwrite={overwrite}")
    return existing



def seed_part_ya_for(scope: str | None = None, overwrite: bool = False, fill_from_file: bool = False) -> dict:
    """Seed/refresh ONE controller scope's Part→YA map from its Excel Part_List_Summary.
    - overwrite=True (replace upload): rebuild fully from the file (file YA wins).
    - default (boot reseed): add new candidates only; keep admin-filled YA untouched.
    - fill_from_file=True (append upload): also UPDATE an existing candidate when the file
      provides a non-empty YA (so a re-uploaded YA file fills/corrects values), but never
      blanks an admin-filled YA when the file's cell is empty."""
    existing = {} if overwrite else load_part_ya(scope)
    added = 0
    for cand, ya in load_part_candidates_for(scope):
        if cand not in existing:
            existing[cand] = {"ya": ya, "note": ""}
            added += 1
        elif overwrite:
            existing[cand]["ya"] = ya
        elif fill_from_file and ya:
            existing[cand]["ya"] = ya
    save_part_ya(existing, scope)
    logger.info(f"part_ya seeded [{scope or 'T'}]: {len(existing)} candidates (+{added} new)")
    return existing



# ── Import error table → error_db.json ─────────────────────────────────
# ── Part→YA CRUD (for the admin "Part ↔ YA" page) ──────────────────────
def part_ya_list(search: str = "", scope: str | None = None) -> dict:
    """{total, items:[{candidate, ya, note}]} — blanks (no YA yet) sorted first.
    scope = a controller scope_key (None/legacy T → the global map)."""
    m = load_part_ya(scope)
    items = [{"candidate": k, "ya": (v or {}).get("ya", ""), "note": (v or {}).get("note", "")}
             for k, v in m.items()]
    if search:
        s = search.lower()
        items = [it for it in items if s in it["candidate"].lower() or s in (it["ya"] or "").lower()]
    items.sort(key=lambda it: (bool(it["ya"]), it["candidate"].lower()))  # unmapped first
    return {"total": len(items), "items": items}



def _load_part_ya_strict(scope: str | None = None) -> dict:
    """Like load_part_ya but RAISES on a corrupt file (returns {} only if missing),
    so a transient unreadable file isn't silently clobbered down to one entry."""
    path = _part_ya_path(scope)
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)



def part_ya_set(candidate: str, ya: str = "", note: str = "", scope: str | None = None) -> dict:
    """Upsert one candidate→YA mapping (the admin page's save action)."""
    candidate = (candidate or "").strip()[:200]
    if not candidate:
        raise ValueError("candidate is required")
    ya = (ya or "").strip()[:64]
    note = (note or "").strip()[:500]
    with _PART_YA_LOCK:
        m = _load_part_ya_strict(scope)   # strict: don't overwrite the whole map on a bad read
        m[candidate] = {"ya": ya, "note": note}
        save_part_ya(m, scope)
    excel_ok = _write_part_ya_to_excel(candidate, ya, scope)   # mirror into the source Excel
    logger.info(f"part_ya set [{scope or 'T'}]: {candidate!r} -> {ya!r} (excel={excel_ok})")
    return {"candidate": candidate, "ya": ya, "note": note, "excel_saved": excel_ok}



def part_ya_delete(candidate: str, scope: str | None = None) -> bool:
    candidate = (candidate or "").strip()
    with _PART_YA_LOCK:
        m = load_part_ya(scope)
        if candidate not in m:
            return False
        del m[candidate]
        save_part_ya(m, scope)
    _write_part_ya_to_excel(candidate, "", scope)   # clear the YA cell in the source Excel too
    return True



def search_parts(q: str, limit: int = 20) -> list:
    """Search MT_Part for the YA picker: [{ya, name, stock, location}] by PART_NO/PART_NAME."""
    q = (q or "").strip().lower()
    if len(q) < 2:
        return []
    rows: list = []
    try:
        from engines.data_sources import get_source
        rows = getattr(get_source(), "_m_parts", None) or []
    except Exception:
        rows = []
    out = []
    for r in rows:
        pn = str(r.get("PART_NO", "") or "")
        nm = str(r.get("PART_NAME", "") or "")
        if q in pn.lower() or q in nm.lower():
            out.append({"ya": pn, "name": nm,
                        "stock": r.get("LOGICAL_STOCK_QUANTITY"),
                        "location": r.get("STOCK_LOCATION", "")})
            if len(out) >= limit:
                break
    return out
