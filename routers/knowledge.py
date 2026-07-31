"""Knowledge Management JSON API (/api/knowledge/*).

Extracted from run_web.py — pure move, identical behavior and routes.
"""
import os
import threading

from fastapi import APIRouter, HTTPException, UploadFile, File, Form
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from engines import knowledge_manager as km
from utils.logger import logger
from utils.uploads import is_excel_bytes, xlsx_uncompressed_ok

router = APIRouter()

# ─── Knowledge Management APIs ───────────────────────────────────────

@router.get("/api/knowledge/stats")
def knowledge_stats():
    return km.get_stats()

# --- Error Table (the source Excel — first sheet preview + file download) ---

@router.get("/api/knowledge/controllers")
def knowledge_controllers(counts: bool = False):
    """Registered controllers (each its own uploaded Excel). counts=1 adds per-controller
    error_rows / part_ya_total / part_ya_unmapped for the folder labels in the explorer."""
    from engines import error_table as et
    return {"controllers": et.list_controllers(with_counts=counts)}


@router.delete("/api/knowledge/controllers")
def delete_knowledge_controller(controller: str):
    """Delete a controller (its Error + YA xlsx, Part→YA map, and error_db entries).
    The default T controller is protected. Admin-only."""
    from engines import error_table as et
    if not controller:
        raise HTTPException(status_code=400, detail="ต้องระบุ controller")
    try:
        return et.delete_controller(controller)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"delete controller failed [{controller}]: {e}")
        raise HTTPException(status_code=500, detail="ลบไม่สำเร็จ")


@router.get("/api/knowledge/error-table")
def knowledge_error_table(controller: str = ""):
    """Error-table rows for a controller. `controller` = scope_key from
    /api/knowledge/controllers; omitted = the legacy T-Controller sheet."""
    from engines import error_table as et
    if controller:
        entry = et.ensure_registry().get(controller)
        if not entry:
            raise HTTPException(status_code=404, detail="ไม่พบ controller นี้")
        try:
            rows = et.load_error_rows_for(controller)
        except Exception as e:
            logger.error(f"error-table read failed [{controller}]: {e}")
            raise HTTPException(status_code=500, detail="อ่านไฟล์ Excel ไม่สำเร็จ")
        headers = list(rows[0].keys()) if rows else []
        return {"sheet": entry.get("error_sheet"), "headers": headers, "rows": rows,
                "count": len(rows), "controller": controller}
    # Legacy default (T Controller) — unchanged behavior.
    if not os.path.exists(et.ERROR_TABLE_XLSX):
        raise HTTPException(status_code=404, detail="ไม่พบไฟล์ error_table_list.xlsx")
    try:
        rows = et.load_error_rows()
    except Exception as e:
        logger.error(f"error-table read failed: {e}")
        raise HTTPException(status_code=500, detail="อ่านไฟล์ Excel ไม่สำเร็จ")
    headers = list(rows[0].keys()) if rows else []
    return {"sheet": et._ERR_SHEET, "headers": headers, "rows": rows, "count": len(rows)}


@router.post("/api/knowledge/error-table/upload")
async def upload_error_table(file: UploadFile = File(...), doc_type: str = Form(...),
                             brand: str = Form(...), model: str = Form(...),
                             kind: str = Form("error"), mode: str = Form("replace"),
                             source_pdf: str = Form(""), error_sheet: str = Form("")):
    """Upload a SEPARATE Error or YA Excel for a controller. kind=error|ya;
    mode=replace (overwrite) | append (merge rows, new wins). Imports/seeds the scope.
    Admin-only (the whole /api/knowledge/* tree is)."""
    from engines import error_table as et
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="ไฟล์ว่าง")
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="ไฟล์ใหญ่เกิน 20MB")
    if not is_excel_bytes(data):
        raise HTTPException(status_code=400, detail="ไฟล์ต้องเป็น Excel (.xlsx)")
    if not xlsx_uncompressed_ok(data):
        raise HTTPException(status_code=413, detail="ไฟล์ Excel ขยายตัวใหญ่ผิดปกติ (zip bomb?)")
    mode = "append" if mode == "append" else "replace"
    try:
        # openpyxl parse + error_db rewrite are blocking/CPU-bound — run them OFF the
        # event loop so one large upload can't freeze every other request.
        if (kind or "error").lower() == "ya":
            res = await run_in_threadpool(et.register_ya_excel, doc_type, brand, model, data, mode=mode)
            msg = f"อัปโหลด YA ของ {doc_type}/{brand}/{model} เรียบร้อย ({res.get('part_ya', 0)} รายการ)"
        else:
            res = await run_in_threadpool(
                et.register_error_excel, doc_type, brand, model, data,
                mode=mode, source_pdf=source_pdf or "", error_sheet=error_sheet or None)
            msg = f"อัปโหลด Error ของ {doc_type}/{brand}/{model} เรียบร้อย ({res.get('rows', 0)} แถว)"
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"error-table upload failed [{kind}/{mode}]: {e}")
        raise HTTPException(status_code=500, detail="อัปโหลด/นำเข้าไม่สำเร็จ")
    return {"status": "success", "message": msg, **res}


@router.get("/api/knowledge/error-table/file")
def knowledge_error_table_file(controller: str = "", kind: str = "error"):
    """Download a controller's Excel — kind=error (the Error xlsx) or kind=ya (the YA
    xlsx). `controller`=scope_key; omitted = the legacy T-Controller file."""
    from engines import error_table as et
    path = et._scope_ya_xlsx(controller or None) if (kind or "").lower() == "ya" else et._scope_xlsx(controller or None)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="ไม่พบไฟล์")
    from fastapi.responses import FileResponse
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=os.path.basename(path))


class ErrorTableEdit(BaseModel):
    code: str
    updates: dict = {}
    controller: str = ""   # scope_key; "" = legacy/global T file

@router.put("/api/knowledge/error-table/row")
def edit_error_table_row(body: ErrorTableEdit):
    """Edit one row (by Code) of a controller's source Excel from the web, then
    re-import that scope so error_db (what the chat reads) reflects the change."""
    from engines import error_table as et
    scope = body.controller or None
    if not os.path.exists(et._scope_xlsx(scope)):
        raise HTTPException(status_code=404, detail="ไม่พบไฟล์ Excel")
    try:
        ok = et.update_error_row(body.code, body.updates or {}, scope=scope)
    except Exception as e:
        logger.error(f"error-table edit failed [{scope}]: {e}")
        raise HTTPException(status_code=500, detail="บันทึกไม่สำเร็จ")
    if not ok:
        raise HTTPException(status_code=404, detail=f"ไม่พบ Code {body.code} ในตาราง")
    try:
        et.reimport_scope(scope)   # sync error_db so the chat uses the edited data
    except Exception as e:
        logger.warning(f"re-import after error-table edit failed [{scope}]: {e}")
    return {"status": "success", "message": f"บันทึก {body.code} เรียบร้อย"}


@router.post("/api/knowledge/error-table/row")
def add_error_table_row(body: ErrorTableEdit):
    """Append a NEW row to a controller's source Excel (so it persists in the shareable
    file), then re-import that scope so error_db (what the chat reads) includes it."""
    from engines import error_table as et
    scope = body.controller or None
    if not os.path.exists(et._scope_xlsx(scope)):
        raise HTTPException(status_code=404, detail="ไม่พบไฟล์ Excel")
    row = dict(body.updates or {})
    row["Code"] = body.code
    try:
        et.add_error_row(row, scope=scope)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        logger.error(f"error-table add failed [{scope}]: {e}")
        raise HTTPException(status_code=500, detail="เพิ่มไม่สำเร็จ")
    try:
        et.reimport_scope(scope)
    except Exception as e:
        logger.warning(f"re-import after error-table add failed [{scope}]: {e}")
    return {"status": "success", "message": f"เพิ่ม {body.code} เรียบร้อย"}

# --- Error Database ---

class ErrorEntry(BaseModel):
    code: str
    source: str = ""
    page: int = 0
    context: str = ""
    doc_type: str = ""
    brand: str = ""
    model: str = ""

@router.get("/api/knowledge/errors")
def list_errors(search: str = "", offset: int = 0, limit: int = 50,
                      doc_type: str = "", brand: str = "", model: str = ""):
    return km.error_list(search, offset, limit, doc_type, brand, model)

@router.get("/api/knowledge/errors/sources")
def error_sources():
    return km.error_sources()

@router.get("/api/knowledge/errors/{code}")
def get_error(code: str):
    entry = km.error_get(code)
    if not entry:
        raise HTTPException(status_code=404, detail="Error code not found")
    return entry

@router.post("/api/knowledge/errors")
def create_error(entry: ErrorEntry):
    try:
        return km.error_create(entry.code, entry.source, entry.page, entry.context,
                               entry.doc_type, entry.brand, entry.model)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))

@router.put("/api/knowledge/errors/{code}")
def update_error(code: str, entry: ErrorEntry):
    try:
        return km.error_update(code, entry.source, entry.page, entry.context,
                               entry.doc_type, entry.brand, entry.model)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))

@router.delete("/api/knowledge/errors/{code}")
def delete_error(code: str, doc_type: str = "", brand: str = "", model: str = ""):
    # Optional controller scope: delete only that controller's entry (the table
    # shows one row per controller). No scope → legacy whole-code delete.
    if not km.error_delete(code, doc_type, brand, model):
        raise HTTPException(status_code=404, detail="Error code not found")
    return {"status": "success"}

# --- Knowledge Graph ---

class GraphEntry(BaseModel):
    code: str
    description: str = ""
    causes: list = []
    parts: list = []
    steps: list = []
    related_codes: list = []

@router.get("/api/knowledge/graph")
def list_graph(search: str = "", offset: int = 0, limit: int = 50):
    return km.graph_list(search, offset, limit)

@router.get("/api/knowledge/graph/{code}")
def get_graph(code: str):
    entry = km.graph_get(code)
    if not entry:
        raise HTTPException(status_code=404, detail="Graph entry not found")
    return entry

@router.post("/api/knowledge/graph")
def create_graph(entry: GraphEntry):
    try:
        return km.graph_create(entry.code, entry.model_dump())
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))

@router.put("/api/knowledge/graph/{code}")
def update_graph(code: str, entry: GraphEntry):
    try:
        return km.graph_update(code, entry.model_dump())
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))

@router.delete("/api/knowledge/graph/{code}")
def delete_graph(code: str):
    if not km.graph_delete(code):
        raise HTTPException(status_code=404, detail="Graph entry not found")
    return {"status": "success"}

# --- Troubleshooting Rules ---

class TsRuleEntry(BaseModel):
    name: str
    keywords: list = []
    questions: list = []
    root: str = ""

@router.get("/api/knowledge/troubleshooting")
def list_ts(search: str = ""):
    return km.ts_list(search)

@router.get("/api/knowledge/troubleshooting/{name}")
def get_ts(name: str):
    entry = km.ts_get(name)
    if not entry:
        raise HTTPException(status_code=404, detail="Rule not found")
    return entry

@router.post("/api/knowledge/troubleshooting")
def create_ts(entry: TsRuleEntry):
    try:
        return km.ts_create(entry.name, entry.keywords, entry.questions, entry.root)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))

@router.put("/api/knowledge/troubleshooting/{name}")
def update_ts(name: str, entry: TsRuleEntry):
    try:
        return km.ts_update(name, entry.keywords, entry.questions, entry.root)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))

@router.delete("/api/knowledge/troubleshooting/{name}")
def delete_ts(name: str):
    if not km.ts_delete(name):
        raise HTTPException(status_code=404, detail="Rule not found")
    return {"status": "success"}

# --- Part → YA map (links an error's replacement parts to stock via MT_Part) ---

class PartYaEntry(BaseModel):
    candidate: str
    ya: str = ""
    note: str = ""
    controller: str = ""   # scope_key; "" = legacy/global T map

@router.get("/api/knowledge/part-ya")
def list_part_ya(search: str = "", controller: str = ""):
    from engines import error_table as et
    return et.part_ya_list(search, scope=controller or None)

@router.get("/api/knowledge/part-ya/search-ya")
def search_ya(q: str = ""):
    """Find YA candidates in MT_Part for the picker (by PART_NO / PART_NAME)."""
    from engines import error_table as et
    return et.search_parts(q)

@router.post("/api/knowledge/part-ya")
def set_part_ya(entry: PartYaEntry):
    from engines import error_table as et
    try:
        return et.part_ya_set(entry.candidate, entry.ya, entry.note, scope=entry.controller or None)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.delete("/api/knowledge/part-ya")
def delete_part_ya(candidate: str, controller: str = ""):
    from engines import error_table as et
    if not et.part_ya_delete(candidate, scope=controller or None):
        raise HTTPException(status_code=404, detail="candidate not found")
    return {"status": "success"}

_error_import_lock = threading.Lock()

@router.post("/api/knowledge/import-error-table")
def import_error_table():
    """Admin button: (re)import error_table_list.xlsx → error_db + seed Part→YA map.

    Sync handler so FastAPI runs it in the threadpool (the heavy xlsx read + 4MB
    JSON rewrite never blocks the event loop / live chats); a non-blocking lock
    rejects concurrent/spam clicks instead of queueing heavy work.
    """
    from engines import error_table as et
    if not _error_import_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="กำลังนำเข้าข้อมูลอยู่ กรุณารอสักครู่")
    try:
        return {"status": "success", **et.force_import()}
    finally:
        _error_import_lock.release()
