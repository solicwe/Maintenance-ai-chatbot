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
import io
import time
from config import config
from utils.logger import logger
from utils.atomic_io import write_json_atomic, read_json

from engines.error_table.columns import _alias_get, _compose_context, _missing_error_columns, _split_parts
import engines.error_table._base as _base  # path CONSTANTS via _base.X → one redirectable source (tests patch _base, not N snapshots)
from engines.error_table._base import T_SCOPE, T_SOURCE_PDF, _ERR_SHEET, _IMPORT_MARKER, _PART_SHEET, _REGISTRY_LOCK, _XLSX_LOCK, _load_registry, _registry_upsert, _save_registry, _scope_error_sheet, _scope_xlsx, ensure_registry, scope_key
from engines.error_table.store import load_error_rows, load_error_rows_for, seed_part_ya_for, seed_part_ya_map
from engines.error_table.context import _PDF_CODE_INDEX  # force_import clears the PDF page-index cache



def import_scope(skey: str) -> dict:
    """Import ONE registered controller's error rows into error_db under its own
    (doc_type, brand, model) scope. Mirrors import_to_error_db but parameterized."""
    e = ensure_registry().get(skey)
    if not e:
        raise ValueError(f"unknown controller {skey}")
    SCOPE = {"doc_type": e["doc_type"], "brand": e["brand"], "model": e["model"]}
    SRC = e.get("source_pdf") or ""
    from engines import error_engine
    path = config.get("database.error_db_path")
    if read_json(path, default=None) is None and os.path.exists(path):
        raise RuntimeError(f"error_db unreadable at {path}; aborting import to avoid data loss")
    added = updated = 0
    with error_engine.ERROR_DB_LOCK:
        try:
            if os.path.exists(path):
                import shutil
                bak = path + ".pre_import.bak"
                if os.path.exists(bak):
                    try:
                        os.replace(bak, bak + ".1")
                    except OSError:
                        pass
                shutil.copyfile(path, bak)
        except Exception as e2:
            logger.warning(f"error_db pre-import backup failed: {e2}")
        db = read_json(path, default=None) if os.path.exists(path) else {}
        if db is None:
            raise RuntimeError(f"error_db became unreadable at {path}; aborting to avoid data loss")
        rows = load_error_rows_for(skey)
        # Warn (don't fail) when the sheet's headers don't carry the content columns —
        # the import would otherwise be silently thin (just Code + blanks).
        if rows:
            miss = _missing_error_columns(list(rows[0].keys()))
            if miss:
                logger.warning("error_table [%s] missing content columns %s — "
                               "those fields import EMPTY (check the Excel headers)", skey, miss)
        for d in rows:
            code = str(d.get("Code")).strip()
            if not code:
                continue
            entry = {
                **SCOPE, "source": SRC, "page": _alias_get(d, "detail_page"),
                "detail_page": _alias_get(d, "detail_page"), "appendix_page": _alias_get(d, "appendix_page"),
                "type": (_alias_get(d, "type") or "").strip(), "category": (_alias_get(d, "category") or "").strip(),
                "error_message": (_alias_get(d, "error_message") or "").strip(),
                "main_cause": (_alias_get(d, "main_cause") or "").strip(),
                "countermeasure": (_alias_get(d, "countermeasure") or "").strip(),
                "replacement_parts": _split_parts(_alias_get(d, "replacement_parts")),
                "context": _compose_context(d), "detail_level": "full", "from_error_table": True,
            }
            cur = db.get(code)
            lst = cur if isinstance(cur, list) else ([cur] if isinstance(cur, dict) else [])
            replaced = False
            for i, ex in enumerate(lst):
                if (isinstance(ex, dict) and ex.get("doc_type") == SCOPE["doc_type"]
                        and ex.get("brand") == SCOPE["brand"] and ex.get("model") == SCOPE["model"]):
                    lst[i] = entry; replaced = True; updated += 1; break
            if not replaced:
                lst.append(entry); added += 1
            db[code] = lst
        write_json_atomic(path, db)
        error_engine.reload_errors()
    stats = {"added": added, "updated": updated, "total_codes": len(db)}
    logger.info(f"error_table import [{skey}] → error_db: {stats}")
    return stats



def register_excel(doc_type: str, brand: str, model: str, file_bytes: bytes,
                   source_pdf: str = "", error_sheet: str | None = None, part_sheet: str | None = None) -> dict:
    """Save an uploaded Excel for a controller (REPLACE its file), register it, and
    import it into error_db under its scope. Validates the file first; backs up any
    replaced file to .bak."""
    if not (doc_type and brand and model):
        raise ValueError("ต้องระบุ doc_type / brand / model")
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
    except Exception:
        raise ValueError("ไฟล์ไม่ใช่ Excel (.xlsx) ที่อ่านได้")
    sheets = wb.sheetnames
    esheet = error_sheet or (sheets[0] if sheets else None)
    if not esheet or esheet not in sheets:
        raise ValueError(f"ไม่พบชีตตาราง error (มีชีต: {', '.join(sheets) or '—'})")
    hdr = [c.value for c in wb[esheet][1]]
    if "Code" not in hdr:
        raise ValueError("ชีตตาราง error ต้องมีคอลัมน์ 'Code'")

    key = scope_key(doc_type, brand, model)
    os.makedirs(_base.ERROR_TABLES_DIR, exist_ok=True)
    dest = os.path.join(_base.ERROR_TABLES_DIR, key + ".xlsx")
    with _XLSX_LOCK:
        if os.path.exists(dest):
            try:
                import shutil
                shutil.copyfile(dest, dest + ".bak")
            except Exception as e:
                logger.warning(f"register_excel .bak failed: {e}")
        tmp = dest + ".tmp"
        with open(tmp, "wb") as f:
            f.write(file_bytes)
        os.replace(tmp, dest)
    with _REGISTRY_LOCK:
        reg = ensure_registry()
        reg[key] = {
            "doc_type": doc_type, "brand": brand, "model": model, "file": dest,
            "error_sheet": esheet, "part_sheet": part_sheet or _PART_SHEET,
            "source_pdf": source_pdf, "part_ya_file": os.path.join(_base.ERROR_TABLES_DIR, key + "__part_ya.json"),
            "legacy": False, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "imported_mtime": f"{os.path.getmtime(dest):.0f}",
        }
        _save_registry(reg)
    stats = import_scope(key)
    try:
        seeded = seed_part_ya_for(key)   # populate this controller's own Part→YA list
        stats["part_ya"] = len(seeded)
    except Exception as e:
        logger.warning(f"part_ya seed for {key} failed (kept error import): {e}")
    return {"scope_key": key, "rows": len(load_error_rows_for(key)), **stats}



def _merge_xlsx_bytes(existing_path, new_bytes, sheet, key_col):
    """Append rows from new_bytes into the existing sheet, de-duping by key_col (new
    overwrites old). Returns xlsx bytes of the merged workbook. If existing is missing,
    just returns new_bytes unchanged."""
    import openpyxl
    new_wb = openpyxl.load_workbook(io.BytesIO(new_bytes))
    if not existing_path or not os.path.exists(existing_path):
        return new_bytes
    base_wb = openpyxl.load_workbook(existing_path)
    bsheet = sheet if sheet in base_wb.sheetnames else base_wb.sheetnames[0]
    nsheet = sheet if sheet in new_wb.sheetnames else new_wb.sheetnames[0]
    bws, nws = base_wb[bsheet], new_wb[nsheet]
    bhdr = [c.value for c in bws[1]]
    nhdr = [c.value for c in nws[1]]
    if key_col not in bhdr or key_col not in nhdr:
        return new_bytes   # can't merge safely → treat as replace
    bk, nk = bhdr.index(key_col), nhdr.index(key_col)
    # index existing rows by key
    rowidx = {}
    for r in range(2, bws.max_row + 1):
        k = str(bws.cell(r, bk + 1).value or "").strip()
        if k:
            rowidx[k] = r
    appended = updated = 0
    for nr in nws.iter_rows(min_row=2, values_only=True):
        k = str(nr[nk] or "").strip()
        if not k:
            continue
        vals = {nhdr[i]: nr[i] for i in range(len(nhdr))}
        if k in rowidx:                       # overwrite matching cols in the existing row
            r = rowidx[k]
            for i, h in enumerate(bhdr):
                if h in vals:
                    bws.cell(r, i + 1).value = vals[h]
            updated += 1
        else:                                  # append a new row in the base column order
            bws.append([vals.get(h) for h in bhdr])
            appended += 1
    logger.info(f"merge {sheet}: +{appended} new, {updated} updated")
    buf = io.BytesIO()
    base_wb.save(buf)
    return buf.getvalue()



def register_error_excel(doc_type, brand, model, file_bytes, mode="replace",
                         source_pdf="", error_sheet=None) -> dict:
    """Save/merge an ERROR xlsx as a controller's OWN error file, then import to error_db.
    mode='replace' overwrites; mode='append' merges rows (de-dup by Code, new wins)."""
    if not (doc_type and brand and model):
        raise ValueError("ต้องระบุ doc_type / brand / model")
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
    except Exception:
        raise ValueError("ไฟล์ไม่ใช่ Excel (.xlsx) ที่อ่านได้")
    sheets = wb.sheetnames
    esheet = error_sheet or (sheets[0] if sheets else None)
    if not esheet or esheet not in sheets:
        raise ValueError(f"ไม่พบชีตตาราง error (มีชีต: {', '.join(sheets) or '—'})")
    if "Code" not in [c.value for c in wb[esheet][1]]:
        raise ValueError("ชีตตาราง error ต้องมีคอลัมน์ 'Code'")
    key = scope_key(doc_type, brand, model)
    os.makedirs(_base.ERROR_TABLES_DIR, exist_ok=True)
    dest = os.path.join(_base.ERROR_TABLES_DIR, key + "__error.xlsx")
    prev = (ensure_registry().get(key) or {})
    cur_error = prev.get("error_file") or (prev.get("file") if prev.get("legacy") else None)
    data = file_bytes
    if mode == "append" and cur_error and os.path.exists(cur_error):
        data = _merge_xlsx_bytes(cur_error, file_bytes, esheet, "Code")
    with _XLSX_LOCK:
        if os.path.exists(dest):
            try:
                import shutil; shutil.copyfile(dest, dest + ".bak")
            except Exception as e:
                logger.warning(f"register_error_excel .bak failed: {e}")
        tmp = dest + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
    _registry_upsert(key, doc_type=doc_type, brand=brand, model=model,
                     error_file=dest, error_sheet=esheet,
                     part_sheet=prev.get("part_sheet") or _PART_SHEET,
                     part_ya_file=prev.get("part_ya_file") or os.path.join(_base.ERROR_TABLES_DIR, key + "__part_ya.json"),
                     source_pdf=source_pdf or prev.get("source_pdf") or "")
    stats = import_scope(key)
    return {"scope_key": key, "kind": "error", "mode": mode, "rows": len(load_error_rows_for(key)), **stats}



def register_ya_excel(doc_type, brand, model, file_bytes, mode="replace", part_sheet=None) -> dict:
    """Save/merge a YA xlsx (Part_List_Summary) as a controller's OWN YA file, then
    (re)seed its Part→YA map. mode='replace' overwrites; 'append' merges (de-dup by
    candidate, new wins)."""
    if not (doc_type and brand and model):
        raise ValueError("ต้องระบุ doc_type / brand / model")
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
    except Exception:
        raise ValueError("ไฟล์ไม่ใช่ Excel (.xlsx) ที่อ่านได้")
    psheet = part_sheet or (_PART_SHEET if _PART_SHEET in wb.sheetnames else (wb.sheetnames[0] if wb.sheetnames else None))
    if not psheet or psheet not in wb.sheetnames:
        raise ValueError(f"ไม่พบชีต YA (ต้องมีชีต '{_PART_SHEET}' หรือเลือกชีต; มีชีต: {', '.join(wb.sheetnames) or '—'})")
    key = scope_key(doc_type, brand, model)
    os.makedirs(_base.ERROR_TABLES_DIR, exist_ok=True)
    dest = os.path.join(_base.ERROR_TABLES_DIR, key + "__ya.xlsx")
    prev = (ensure_registry().get(key) or {})
    cur_ya = prev.get("ya_xlsx") or (prev.get("file") if prev.get("legacy") else None)
    data = file_bytes
    if mode == "append" and cur_ya and os.path.exists(cur_ya):
        data = _merge_xlsx_bytes(cur_ya, file_bytes, psheet, "Replacement_Parts_Candidate")
    with _XLSX_LOCK:
        if os.path.exists(dest):
            try:
                import shutil; shutil.copyfile(dest, dest + ".bak")
            except Exception as e:
                logger.warning(f"register_ya_excel .bak failed: {e}")
        tmp = dest + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
    _registry_upsert(key, doc_type=doc_type, brand=brand, model=model,
                     ya_xlsx=dest, part_sheet=psheet,
                     part_ya_file=prev.get("part_ya_file") or os.path.join(_base.ERROR_TABLES_DIR, key + "__part_ya.json"))
    # reseed: replace = rebuild from the file; append = add new + fill existing from the file's YA
    seeded = seed_part_ya_for(key, overwrite=(mode == "replace"), fill_from_file=(mode == "append"))
    return {"scope_key": key, "kind": "ya", "mode": mode, "part_ya": len(seeded)}



def seed_t_from_files(error_path: str, ya_path: str) -> dict:
    """One-time: make the legacy T controller use SEPARATE Error + YA xlsx (the two
    files the user supplied) as its base, replacing the old combined error_table_list.xlsx."""
    tkey = scope_key(T_SCOPE["doc_type"], T_SCOPE["brand"], T_SCOPE["model"])
    out = {}
    if error_path and os.path.exists(error_path):
        with open(error_path, "rb") as f:
            out["error"] = register_error_excel(T_SCOPE["doc_type"], T_SCOPE["brand"], T_SCOPE["model"],
                                                 f.read(), mode="replace",
                                                 source_pdf=T_SOURCE_PDF, error_sheet=_ERR_SHEET)
    if ya_path and os.path.exists(ya_path):
        with open(ya_path, "rb") as f:
            out["ya"] = register_ya_excel(T_SCOPE["doc_type"], T_SCOPE["brand"], T_SCOPE["model"],
                                          f.read(), mode="replace", part_sheet=_PART_SHEET)
    _registry_upsert(tkey, legacy=True)   # keep T flagged as the default controller
    logger.info(f"seed_t_from_files: {out}")
    return out



def _remove_scope_from_error_db(scope: dict) -> int:
    """Delete every error_db entry that belongs to this controller scope. Backs up
    error_db first. Returns how many entries were removed."""
    from engines import error_engine
    path = config.get("database.error_db_path")
    db = read_json(path, default=None)
    if not isinstance(db, dict):
        return 0
    dt, br, md = scope.get("doc_type"), scope.get("brand"), scope.get("model")
    removed = 0
    with error_engine.ERROR_DB_LOCK:
        try:
            import shutil
            shutil.copyfile(path, path + ".pre_delete.bak")
        except Exception as e:
            logger.warning(f"error_db pre-delete backup failed: {e}")
        for code in list(db.keys()):
            cur = db[code]
            lst = cur if isinstance(cur, list) else ([cur] if isinstance(cur, dict) else [])
            keep = [x for x in lst if not (isinstance(x, dict) and x.get("doc_type") == dt
                                           and x.get("brand") == br and x.get("model") == md)]
            if len(keep) != len(lst):
                removed += len(lst) - len(keep)
                if keep:
                    db[code] = keep
                else:
                    del db[code]
        if removed:
            write_json_atomic(path, db)
            error_engine.reload_errors()
    return removed



def delete_controller(scope_key: str) -> dict:
    """Delete a controller: its Error + YA xlsx (+.bak), its Part→YA json, and its
    error_db entries. The legacy/default T controller is protected. Returns a summary."""
    reg = ensure_registry()
    e = reg.get(scope_key)
    if not e:
        raise ValueError("ไม่พบ Controller นี้")
    if e.get("legacy"):
        raise ValueError("ลบ Controller ค่าเริ่มต้น (T) ไม่ได้")
    files_removed = 0
    for p in (e.get("error_file"), e.get("ya_xlsx"), e.get("part_ya_file"), e.get("file")):
        if not p:
            continue
        for path in (p, p + ".bak", p + ".tmp"):
            if os.path.exists(path):
                try:
                    os.remove(path)
                    files_removed += 1
                except OSError as ex:
                    logger.warning(f"delete_controller: could not remove {path}: {ex}")
    db_removed = 0
    try:
        db_removed = _remove_scope_from_error_db(e)
    except Exception as ex:
        logger.warning(f"delete_controller: error_db cleanup failed for {scope_key}: {ex}")
    with _REGISTRY_LOCK:
        reg2 = _load_registry()
        reg2.pop(scope_key, None)
        _save_registry(reg2)
    logger.info(f"delete_controller {scope_key}: files={files_removed} db_entries={db_removed}")
    return {"scope_key": scope_key, "files_removed": files_removed, "error_db_removed": db_removed}



def update_error_row(code: str, updates: dict, scope: str | None = None) -> bool:
    """Edit one row (matched by Code) IN PLACE in a controller's source Excel.
    scope = a controller scope_key (None/legacy T → the global error_table_list.xlsx).
    Backs up to .bak first, writes atomically. Returns True if a row matched.
    The caller should re-import the scope so error_db (what the chat reads) reflects it."""
    import openpyxl, shutil
    code = str(code or "").strip()
    xlsx, sheet = _scope_xlsx(scope), _scope_error_sheet(scope)
    if not code or not os.path.exists(xlsx):
        return False
    with _XLSX_LOCK:
        try:
            shutil.copyfile(xlsx, xlsx + ".bak")
        except Exception as e:
            logger.warning(f"error_table .bak failed: {e}")
        wb = openpyxl.load_workbook(xlsx)   # writable (keep cell types)
        ws = wb[sheet] if sheet in wb.sheetnames else wb[wb.sheetnames[0]]
        hdr = [c.value for c in ws[1]]
        idx = {h: i for i, h in enumerate(hdr)}
        if "Code" not in idx:
            return False
        ccol = idx["Code"]
        hit = False
        for row in ws.iter_rows(min_row=2):
            if str(row[ccol].value or "").strip() == code:
                for k, v in (updates or {}).items():
                    if k in idx and k != "Code":
                        row[idx[k]].value = v
                hit = True
                break
        if hit:
            # atomic-ish: write to temp then replace
            tmp = xlsx + ".tmp"
            wb.save(tmp)
            os.replace(tmp, xlsx)
        return hit



def add_error_row(row: dict, scope: str | None = None) -> str:
    """Append a NEW row to a controller's source Excel (cells filled by matching
    header). scope = controller scope_key (None/legacy T → global xlsx). Backs up to
    .bak, writes atomically. Returns the Code. Raises ValueError if Code missing/dup.
    The caller should re-import the scope so error_db includes the new row."""
    import openpyxl, shutil
    code = str((row or {}).get("Code") or "").strip()
    xlsx, sheet = _scope_xlsx(scope), _scope_error_sheet(scope)
    if not code:
        raise ValueError("ต้องมี Code")
    if not os.path.exists(xlsx):
        raise FileNotFoundError(xlsx)
    with _XLSX_LOCK:
        try:
            shutil.copyfile(xlsx, xlsx + ".bak")
        except Exception as e:
            logger.warning(f"error_table .bak failed: {e}")
        wb = openpyxl.load_workbook(xlsx)
        ws = wb[sheet] if sheet in wb.sheetnames else wb[wb.sheetnames[0]]
        hdr = [c.value for c in ws[1]]
        idx = {h: i for i, h in enumerate(hdr)}
        if "Code" not in idx:
            raise ValueError("ชีตไม่มีคอลัมน์ Code")
        ccol = idx["Code"]
        for r in ws.iter_rows(min_row=2):
            if str(r[ccol].value or "").strip() == code:
                raise ValueError(f"มี Code {code} อยู่แล้ว")
        new: list = [None] * len(hdr)
        for k, v in (row or {}).items():
            if k in idx:
                new[idx[k]] = v
        new[ccol] = code
        ws.append(new)
        tmp = xlsx + ".tmp"
        wb.save(tmp)
        os.replace(tmp, xlsx)
    return code



def reimport_scope(scope: str | None = None) -> dict:
    """Re-import a scope's error rows into error_db after an edit (so the chat sees it).
    Legacy T (scope None) uses the global import; a registered controller re-imports
    only its own scope."""
    if scope:
        return import_scope(scope)
    return import_to_error_db()


def import_to_error_db() -> dict:
    """Merge the T-series error table into error_db.json (T Controller scope).

    Backs up first, writes atomically, and replaces only the T Controller entry
    of each code (any other controller's entry for the same code is kept).
    """
    from engines import error_engine
    path = config.get("database.error_db_path")
    if read_json(path, default=None) is None and os.path.exists(path):
        raise RuntimeError(f"error_db unreadable at {path}; aborting import to avoid data loss")

    added = updated = 0
    with error_engine.ERROR_DB_LOCK:
        # Backup before mutating the live file; keep ONE previous generation so a
        # second import can't clobber the last-good snapshot with a bad one. Done
        # INSIDE the lock so two concurrent imports can't interleave the rotation
        # and overwrite the good .bak.1 with a stale .bak.
        try:
            if os.path.exists(path):
                import shutil
                bak = path + ".pre_import.bak"
                if os.path.exists(bak):
                    try:
                        os.replace(bak, bak + ".1")
                    except OSError:
                        pass
                shutil.copyfile(path, bak)
        except Exception as e:
            logger.warning(f"error_db pre-import backup failed: {e}")

        # Re-read under the lock. If the file EXISTS but is now unreadable, ABORT —
        # never overwrite it with a DB that's missing every non-T controller entry.
        if os.path.exists(path):
            db = read_json(path, default=None)
            if db is None:
                raise RuntimeError(f"error_db became unreadable at {path}; aborting to avoid data loss")
        else:
            db = {}
        for d in load_error_rows():
            code = str(d.get("Code")).strip()
            if not code:
                continue
            entry = {
                **T_SCOPE,
                "source": T_SOURCE_PDF,
                "page": d.get("Detail_PDF_Page"),
                "detail_page": d.get("Detail_PDF_Page"),
                "appendix_page": d.get("Appendix_PDF_Page"),
                "type": (d.get("Type") or "").strip(),
                "category": (d.get("Category") or "").strip(),
                "error_message": (d.get("Error_Message") or "").strip(),
                "main_cause": (d.get("Main_Cause") or "").strip(),
                "countermeasure": (d.get("Countermeasure") or "").strip(),
                "replacement_parts": _split_parts(d.get("Replacement_Parts_Candidate")),
                "context": _compose_context(d),
                "detail_level": "full",
                "from_error_table": True,
            }
            cur = db.get(code)
            lst = cur if isinstance(cur, list) else ([cur] if isinstance(cur, dict) else [])
            replaced = False
            for i, ex in enumerate(lst):
                if (isinstance(ex, dict) and ex.get("doc_type") == T_SCOPE["doc_type"]
                        and ex.get("brand") == T_SCOPE["brand"] and ex.get("model") == T_SCOPE["model"]):
                    lst[i] = entry
                    replaced = True
                    updated += 1
                    break
            if not replaced:
                lst.append(entry)
                added += 1
            db[code] = lst
        write_json_atomic(path, db)
        error_engine.reload_errors()
    stats = {"added": added, "updated": updated, "total_codes": len(db)}
    logger.info(f"error_table import → error_db: {stats}")
    return stats



def _xlsx_mtime() -> str:
    try:
        return f"{os.path.getmtime(_base.ERROR_TABLE_XLSX):.0f}"
    except OSError:
        return ""



def force_import() -> dict:
    """Manual 'Import from Excel' (admin button): seed Part→YA + import error
    table + update the marker. Returns stats."""
    _PDF_CODE_INDEX.clear()  # re-scan manuals in case a PDF was replaced
    seeded = seed_part_ya_map()
    stats = import_to_error_db()
    try:
        with open(_IMPORT_MARKER, "w", encoding="utf-8") as f:
            f.write(_xlsx_mtime())
    except Exception as e:
        logger.warning(f"write import marker failed: {e}")
    return {"part_candidates": len(seeded), **stats}



def ensure_loaded() -> dict:
    """Startup hook — make the server ready with NO manual steps.

    • seeds the Part→YA map if new candidates appeared (manual YA edits kept),
    • imports the error table into error_db ONCE per xlsx version (by mtime).
    Safe on every boot: the heavy import only runs when error_table_list.xlsx
    changes, so normal restarts are cheap.
    """
    result: dict = {"seeded": False, "imported": False}
    reg = ensure_registry()
    tkey = scope_key(T_SCOPE["doc_type"], T_SCOPE["brand"], T_SCOPE["model"])
    # T is "migrated" once it has its own separate error_file (seed_t_from_files); until
    # then its data lives in the combined error_table_list.xlsx (the legacy path below).
    t_migrated = bool((reg.get(tkey) or {}).get("error_file"))

    if not t_migrated and os.path.exists(_base.ERROR_TABLE_XLSX):
        try:
            seed_part_ya_map()  # overwrite=False → preserves admin-filled YA
            result["seeded"] = True
        except Exception as e:
            logger.warning(f"ensure_loaded seed failed: {e}")
        try:
            mtime = _xlsx_mtime()
            prev = ""
            if os.path.exists(_IMPORT_MARKER):
                with open(_IMPORT_MARKER, encoding="utf-8") as f:
                    prev = f.read().strip()
            if mtime and prev != mtime:
                result["stats"] = import_to_error_db()
                with open(_IMPORT_MARKER, "w", encoding="utf-8") as f:
                    f.write(mtime)
                result["imported"] = True
            else:
                logger.info("error_table unchanged since last import; skipping import")
        except Exception as e:
            logger.warning(f"ensure_loaded import failed: {e}")

    # Import every registered controller whose Excel changed since last import —
    # incl. a migrated T (via its own error_file). Skip only the UN-migrated legacy T
    # (handled by the combined-file path above) to avoid a redundant double import.
    try:
        imported = []
        for k, ent in reg.items():
            if (k == tkey or ent.get("legacy")) and not ent.get("error_file"):
                continue
            xpath = _scope_xlsx(k)
            if not os.path.exists(xpath):
                continue
            mt = f"{os.path.getmtime(xpath):.0f}"
            if mt != ent.get("imported_mtime", ""):
                import_scope(k)
                ent["imported_mtime"] = mt
                imported.append(k)
        if imported:
            _save_registry(reg)
            result["controllers_imported"] = imported
    except Exception as e:
        logger.warning(f"ensure_loaded multi-controller import failed: {e}")
    return result
