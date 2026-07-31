"""Document Management JSON API (/api/documents/*).

Extracted from run_web.py — pure move, identical behavior and routes.
"""
import threading

from fastapi import APIRouter, UploadFile, File, Form, HTTPException

from engines.document_processor import (
    upload_and_catalog, process_by_id,
    get_catalog, get_catalog_tree, get_collections,
    delete_document, rename_path, set_tag, KINDS, categories_for, TAGS,
)
from utils.exceptions import ProcessingError
from utils.uploads import MAX_UPLOAD_BYTES as _MAX_UPLOAD_BYTES
from utils.logger import logger

router = APIRouter()

# ─── Document Management APIs ───────────────────────────────────────


@router.post("/api/documents/upload")
async def upload_document(
    file: UploadFile = File(...),
    doc_type: str = Form(...),
    brand: str = Form(...),
    model: str = Form(...),
    kind: str = Form(...),
    category: str = Form(""),
    tag: str = Form(""),
):
    """Upload a PDF (saves file + adds to catalog, does NOT auto-process).
    doc_type = ประเภท (Robot Controller/PLC/…); kind = Manual/Knowledge; category ต้องเป็น
    หมวดของ kind นั้น; tag เป็นทางเลือก."""
    try:
        if not file.filename:
            raise HTTPException(status_code=400, detail="ไม่พบไฟล์ (กรุณาเลือกไฟล์)")
        if not file.filename.lower().endswith(".pdf"):
            raise HTTPException(status_code=400, detail="Only PDF files are supported")

        if not doc_type.strip() or not brand.strip() or not model.strip() or not kind.strip():
            raise HTTPException(status_code=400, detail="type, brand, model, and kind are required")
        if kind.strip() not in KINDS:
            raise HTTPException(status_code=400, detail="kind ต้องเป็น Manual หรือ Knowledge")

        # Read with a cap so an oversized upload can't exhaust memory.
        file_bytes = await file.read(_MAX_UPLOAD_BYTES + 1)
        if len(file_bytes) == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty")
        if len(file_bytes) > _MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="ไฟล์ใหญ่เกินกำหนด")
        # Validate real PDF content (magic bytes), not just a .pdf name.
        if not file_bytes[:5].startswith(b"%PDF-"):
            raise HTTPException(status_code=400, detail="ไฟล์ไม่ใช่ PDF ที่ถูกต้อง")

        entry = upload_and_catalog(
            file_bytes, file.filename,
            brand.strip(), model.strip(), kind.strip(),
            category.strip(), doc_type.strip(), tag.strip(),
        )

        logger.info(f"Document uploaded: {file.filename}")
        return {
            "status": "success",
            "message": f"อัปโหลดเรียบร้อย: {file.filename} (รอประมวลผล)",
            "document": entry,
        }

    except HTTPException:
        raise
    except ProcessingError as e:
        # Invalid type/brand/model/filename (path-confinement) → client error.
        logger.warning(f"Upload rejected: {e}")
        raise HTTPException(status_code=400, detail="ข้อมูลอัปโหลดไม่ถูกต้อง")
    except Exception as e:
        logger.error(f"Upload error: {e}")
        raise HTTPException(status_code=500, detail="อัปโหลดไม่สำเร็จ")


@router.post("/api/documents/{doc_id}/process")
def process_single_document(doc_id: str):
    """Process a single document into its ChromaDB collection"""
    try:
        result = process_by_id(doc_id)
        return {
            "status": "success",
            "message": f"ประมวลผลเรียบร้อย ({result['chunks']} chunks -> {result['collection']})",
            **result,
        }
    except ProcessingError as e:
        # The message is already a curated, admin-actionable Thai string
        # (dimension mismatch / local server down / ...) — pass it through.
        logger.error(f"Process error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:
        logger.error(f"Process error: {e}")
        raise HTTPException(status_code=500, detail="ประมวลผลเอกสารไม่สำเร็จ")


@router.post("/api/documents/process-pending")
def process_pending_documents():
    """Process all 'uploaded' docs in the BACKGROUND, reporting % into the shared
    progress (polled at /api/documents/rebuild/progress). Returns immediately."""
    from engines import document_processor as dp
    if dp.get_rebuild_progress().get("running"):
        return {"status": "running", "message": "กำลังทำงานอยู่แล้ว"}

    def _worker():
        dp._set_progress(running=True, done=False, error=None, stage="embedding",
                         current=0, total=0, percent=0, message="")
        try:
            res = dp.process_all_pending()
            if res.get("failed"):
                # At least one file failed — show the real cause in the red toast,
                # not a green "done" that hides a dimension/connection error.
                dp._set_progress(running=False, done=True, stage="done", percent=100,
                                 error=res.get("message", "ประมวลผลไม่สำเร็จบางไฟล์"))
            else:
                dp._set_progress(running=False, done=True, stage="done", percent=100,
                                 message=res.get("message", "ประมวลผลเสร็จสิ้น"))
        except Exception as e:
            logger.error(f"Process pending error: {e}")
            dp._set_progress(running=False, done=True, error=f"ประมวลผลไม่สำเร็จ: {e}")

    threading.Thread(target=_worker, daemon=True).start()
    return {"status": "started", "message": "เริ่มประมวลผลแล้ว"}


@router.get("/api/documents")
def list_documents():
    """List all uploaded documents (catalog + folder tree + collections)."""
    return {
        "documents": get_catalog(),
        "tree": get_catalog_tree(),
        "collections": get_collections(),
    }


@router.get("/api/documents/meta")
def documents_meta():
    """ตัวเลือกสำหรับหน้าจัดการเอกสาร: kind, หมวดต่อ kind, และ tag ทั้งหมด."""
    return {
        "kinds": list(KINDS),
        "categories": {k: categories_for(k) for k in KINDS},
        "tags": list(TAGS),
    }


@router.post("/api/documents/rename")
def rename_document_path(target: str = Form(...), new_name: str = Form(...)):
    """เปลี่ยนชื่อไฟล์/โฟลเดอร์ใต้ Documents/ (สะท้อนลงดิสก์ + catalog). path-confined.
    ไฟล์ที่กระทบจะกลับเป็น 'รอประมวลผล' — กด Process/Rebuild เพื่อ re-embed."""
    try:
        res = rename_path(target.strip(), new_name.strip())
    except ProcessingError as e:
        logger.warning(f"Rename rejected: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Rename error: {e}")
        raise HTTPException(status_code=500, detail="เปลี่ยนชื่อไม่สำเร็จ")
    return {"status": "success",
            "message": f"เปลี่ยนชื่อเรียบร้อย ({res['affected']} ไฟล์กระทบ — กด Process/Rebuild)",
            **res}


@router.post("/api/documents/{doc_id}/tag")
def set_document_tag(doc_id: str, tag: str = Form("")):
    """ตั้ง/ล้าง Tag ให้ไฟล์หนึ่ง (1 tag/ไฟล์). '' = ล้าง."""
    try:
        ok = set_tag(doc_id, tag.strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="tag ไม่ถูกต้อง")
    if not ok:
        raise HTTPException(status_code=404, detail="Document not found")
    return {"status": "success", "message": "อัปเดต tag เรียบร้อย", "tag": tag.strip()}


@router.delete("/api/documents/{doc_id}")
def remove_document(doc_id: str):
    """Delete a document and its chunks from the vector database"""
    success = delete_document(doc_id)
    if not success:
        raise HTTPException(status_code=404, detail="Document not found")
    return {"status": "success", "message": "ลบเอกสารเรียบร้อย"}


@router.post("/api/documents/scan-new")
def scan_new_files():
    """Scan manual/ for new PDFs and add them to the catalog, in the BACKGROUND with
    a % (polled at /api/documents/rebuild/progress). Returns immediately."""
    from engines import document_processor as dp
    if dp.get_rebuild_progress().get("running"):
        return {"status": "running", "message": "กำลังทำงานอยู่แล้ว"}

    def _worker():
        dp._set_progress(running=True, done=False, error=None, stage="scanning",
                         current=0, total=0, percent=0, message="")
        try:
            res = dp.scan_and_process_new()
            dp._set_progress(running=False, done=True, stage="done", percent=100,
                             message=res.get("message", "สแกนเสร็จสิ้น"))
        except Exception as e:
            logger.error(f"Scan new files error: {e}")
            dp._set_progress(running=False, done=True, error="สแกนไฟล์ไม่สำเร็จ")

    threading.Thread(target=_worker, daemon=True).start()
    return {"status": "started", "message": "เริ่มสแกนแล้ว"}


@router.post("/api/documents/update-incremental")
def update_incremental():
    """Incremental update: scan manual/ for NEW files and embed ONLY those — no full
    re-embed of everything (fast, cheap). Runs in the background; server stays live."""
    from engines import document_processor as dp

    def _worker():
        try:
            dp.scan_and_process_new()
            res = dp.process_all_pending()
            logger.info(f"Incremental update done: {res}")
        except Exception as e:
            logger.error(f"Incremental update failed: {e}")

    threading.Thread(target=_worker, daemon=True).start()
    return {"status": "started", "message": "กำลังเพิ่มไฟล์ใหม่แบบ incremental (ดูผลใน log)"}


@router.post("/api/documents/reextract-errors")
def reextract_errors_route():
    """Re-scan error codes from all PDFs into per-controller entries — NO re-embedding.
    This makes the per-chat scoping (e.g. D0001 for T vs C Controller) populate cheaply.
    Background; error DB reloads live (no restart)."""
    from engines import document_processor as dp

    def _worker():
        try:
            res = dp.reextract_all_errors()
            logger.info(f"Re-extract errors done: {res}")
        except Exception as e:
            logger.error(f"Re-extract errors failed: {e}")

    threading.Thread(target=_worker, daemon=True).start()
    return {"status": "started", "message": "กำลังสแกน error code ใหม่ แยกตามรุ่น (ดูผลใน log)"}


@router.post("/api/documents/rebuild")
def rebuild_db():
    """Start a vector-DB rebuild in the BACKGROUND (auto-scans manual/ first).
    Returns immediately; the UI polls /api/documents/rebuild/progress for the %.
    The server keeps serving other requests throughout.
    """
    from engines import document_processor as dp
    if dp.get_rebuild_progress().get("running"):
        return {"status": "running", "message": "กำลัง Rebuild อยู่แล้ว"}

    def _worker():
        try:
            dp.rebuild_vector_db()
        except Exception as e:
            logger.error(f"Rebuild failed: {e}")
            dp._set_progress(running=False, done=True, error=str(e))

    threading.Thread(target=_worker, daemon=True).start()
    return {"status": "started", "message": "เริ่ม Rebuild แล้ว"}


@router.get("/api/documents/rebuild/progress")
def rebuild_db_progress():
    """Live progress of the rebuild (for the % bar): {running, stage, percent, ...}."""
    from engines import document_processor as dp
    return dp.get_rebuild_progress()
