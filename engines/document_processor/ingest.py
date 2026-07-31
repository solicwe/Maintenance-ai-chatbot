"""Document processor: upload PDFs with type/brand/model metadata and index into ChromaDB

Each manual (type/brand/model combination) gets its own ChromaDB collection.
Documents can be uploaded first, then processed separately.
"""

import os
import json
import shutil
from datetime import datetime
from config import config
from utils.logger import logger
from utils.exceptions import ProcessingError
from utils.atomic_io import write_json_atomic
from engines.llm_client import vector_db_path

from engines.document_processor._base import _kind_category_from_path, _collection_name, _exclusive_ingest, _load_catalog, _save_catalog, _set_progress, ensure_manual_template, save_uploaded_file, KINDS
from engines.document_processor.catalog import _active_embed_provider, _dedupe_catalog_ids, _is_embedded_for, _mark_embedded, add_to_catalog, prune_missing_files
from engines.document_processor.errors import _delete_errors_by_source, extract_errors_from_pdf



def _get_langchain():
    """Lazy import langchain modules (heavy dependencies)"""
    from langchain_community.document_loaders import PyMuPDFLoader
    from langchain_text_splitters import RecursiveCharacterTextSplitter
    from langchain_chroma import Chroma
    from engines.llm_client import get_embeddings
    return PyMuPDFLoader, RecursiveCharacterTextSplitter, get_embeddings, Chroma



def process_document(file_path: str, doc_type: str, brand: str, model: str) -> dict:
    """Process a single PDF: split into chunks, embed, and add to its own ChromaDB collection.
    Also updates catalog entry status to 'processed'.
    """
    try:
        PyPDFLoader, RecursiveCharacterTextSplitter, make_embeddings, Chroma = _get_langchain()
        kind, category = _kind_category_from_path(file_path)
        col_name = _collection_name(doc_type, brand, model, kind)
        logger.info(f"Processing document: {file_path} -> collection '{col_name}'")

        # Load PDF
        loader = PyPDFLoader(file_path)
        pages = loader.load()

        if not pages:
            raise ProcessingError(f"No pages found in {file_path}")

        # Split into chunks
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=config.get("search.chunk_size"),
            chunk_overlap=config.get("search.chunk_overlap"),
        )
        chunks = splitter.split_documents(pages)

        # ยัด metadata ต่อ chunk (kind + category ใช้กรอง/จัดกลุ่มตอนตอบ)
        for chunk in chunks:
            chunk.metadata["doc_type"] = doc_type
            chunk.metadata["brand"] = brand
            chunk.metadata["model"] = model
            chunk.metadata["kind"] = kind
            chunk.metadata["category"] = category
            chunk.metadata["filename"] = os.path.basename(file_path)

        # Add to collection-specific ChromaDB in batches
        embeddings = make_embeddings()
        db_path = vector_db_path()

        db = Chroma(
            persist_directory=db_path,
            collection_name=col_name,
            embedding_function=embeddings,
        )

        # Truncate oversized chunks
        MAX_CHARS = 6000
        for chunk in chunks:
            if len(chunk.page_content) > MAX_CHARS:
                chunk.page_content = chunk.page_content[:MAX_CHARS]

        BATCH_SIZE = 5
        for i in range(0, len(chunks), BATCH_SIZE):
            batch = chunks[i:i + BATCH_SIZE]
            db.add_documents(batch)
            done = min(i + BATCH_SIZE, len(chunks))
            if done % 50 == 0 or done == len(chunks):
                logger.info(f"  [{col_name}] {done}/{len(chunks)} embedded")

        return {
            "pages": len(pages),
            "chunks": len(chunks),
            "collection": col_name,
        }

    except ProcessingError:
        raise
    except Exception as e:
        logger.error(f"Document processing failed: {e}")
        raise ProcessingError(_friendly_process_error(e))



def _friendly_process_error(e: Exception) -> str:
    """Turn a raw ingest exception into a Thai message the admin can act on.

    The two real-world failures (see logs) are an embedding DIMENSION mismatch
    (collection built with a different embed model) and a CONNECTION error
    (local embedding server down / base_url unset). A generic "ไม่สำเร็จ" hides
    both — surface the cause + the fix instead."""
    msg = str(e) or e.__class__.__name__
    low = msg.lower()
    if "dimension" in low:
        return (
            f"ขนาดเวกเตอร์ (embedding) ไม่ตรงกับฐานข้อมูลเดิม: {msg} — "
            "collection เดิมถูกสร้างด้วยโมเดล embedding คนละขนาด จึงเพิ่มข้อมูลใหม่ไม่ได้ "
            "วิธีแก้: ไปที่ ตั้งค่า → Embedding / RAG แล้วกด Rebuild ฐานข้อมูล "
            "หรือสลับโมเดล embedding กลับเป็นรุ่นเดิม"
        )
    if "connect" in low or "connection" in low or "timed out" in low or "timeout" in low:
        try:
            from engines.llm_client import _embed_provider
            provider = _embed_provider()
        except Exception:
            provider = "?"
        return (
            f"เชื่อมต่อ embedding server ไม่ได้ (provider={provider}): {msg} — "
            "ถ้าใช้โหมด local ตรวจสอบว่า local LLM server เปิดอยู่ และตั้งค่า "
            "MTNBOT_LOCAL_BASE_URL แล้ว (ดูได้ที่ verify_embeddings.py)"
        )
    return f"ประมวลผลไม่สำเร็จ: {msg}"



@_exclusive_ingest
def process_by_id(doc_id: str) -> dict:
    """Process a specific document by its catalog ID"""
    catalog = _load_catalog()
    entry = next((e for e in catalog if e["id"] == doc_id), None)

    if not entry:
        raise ProcessingError(f"Document not found: {doc_id}")

    file_path = entry.get("file_path", "")
    if not os.path.exists(file_path):
        raise ProcessingError(f"File not found: {file_path}")

    doc_type = entry.get("doc_type", "")
    brand = entry.get("brand", "")
    model = entry.get("model", "")

    result = process_document(file_path, doc_type, brand, model)

    # Extract error codes from PDF and merge into error_db
    errors_found = extract_errors_from_pdf(file_path, doc_type, brand, model)
    result["errors_extracted"] = len(errors_found)

    # Update catalog entry
    catalog = _load_catalog()
    for e in catalog:
        if e["id"] == doc_id:
            e["pages"] = result["pages"]
            e["chunks"] = result["chunks"]
            e["collection"] = result["collection"]
            _mark_embedded(e, _active_embed_provider(), result["chunks"], result["collection"])
            e["status"] = "processed"  # coarse global flag (true once any provider has it)
            e["processed_at"] = datetime.now().isoformat()
            break
    _save_catalog(catalog)

    # Invalidate RAG cache
    try:
        from engines.rag_engine import invalidate_cache
        invalidate_cache()
    except Exception as e:
        logger.warning("Vector-store cache invalidation failed after a write — "
                       "searches may return STALE results until restart: %s", e, exc_info=True)

    return result



def upload_and_catalog(file_bytes: bytes, filename: str, brand: str, model: str, kind: str,
                       category: str = "", doc_type: str = "Robot Controller", tag: str = "") -> dict:
    """อัปโหลด + เพิ่ม catalog (ยังไม่ process). คืน catalog entry."""
    file_path = save_uploaded_file(file_bytes, filename, doc_type, brand, model, kind, category)
    entry = add_to_catalog(file_path, brand, model, kind, doc_type, tag)
    return entry



def _delete_entry_vectors(entry: dict) -> None:
    """ลบ chunks ของไฟล์นี้ออกจาก store ที่มันเคยถูก embed (local `db_local` —
    store เดียวที่เหลือหลังถอด cloud). เมื่อ catalog entry ถูกลบ/เปลี่ยนชื่อไปแล้ว
    จะไม่มีอะไรมาเก็บกวาด vector ค้างจนกว่าจะ Rebuild."""
    _fallback_col = entry.get("collection") or _collection_name(
        entry.get("doc_type", ""), entry.get("brand", ""), entry.get("model", ""), entry.get("kind", ""))
    local_db = config.get("ai.local.vector_db_path") or "db_local"
    targets = []  # (db_path, collection_name)
    emb = entry.get("embedded")
    if isinstance(emb, dict):
        for prov, info in emb.items():
            if prov != "local":
                # provider เก่า (cloud "db/") ถูกถอดออกแล้ว — ไม่มี store ให้ลบ;
                # ห้ามเดา path เพราะ Chroma จะสร้าง dir เปล่าขึ้นมาเอง
                logger.warning(f"skip vector delete for retired provider '{prov}' ({entry.get('filename')})")
                continue
            targets.append((local_db, (info or {}).get("collection") or _fallback_col))

    if entry.get("chunks", 0) > 0 and targets:
        try:
            _, _, make_embeddings, Chroma = _get_langchain()
            embeddings = make_embeddings()   # only passed through; get/delete don't embed
            for db_path, col_name in targets:
                try:
                    db = Chroma(persist_directory=db_path, collection_name=col_name,
                                embedding_function=embeddings)
                    results = db.get(where={"filename": entry["filename"]})
                    if results and results["ids"]:
                        db.delete(ids=results["ids"])
                        logger.info(f"Deleted {len(results['ids'])} chunks from '{col_name}' @ {db_path} for {entry['filename']}")
                except Exception as e:
                    logger.error(f"Failed to delete chunks from {db_path}/{col_name}: {e}")
        except Exception as e:
            logger.error(f"Failed to delete chunks from ChromaDB: {e}")


@_exclusive_ingest
def delete_document(doc_id: str) -> bool:
    """Remove a document from catalog, its chunks from ChromaDB, and its error codes from error_db"""
    catalog = _load_catalog()
    entry = next((e for e in catalog if e["id"] == doc_id), None)

    if not entry:
        return False

    _delete_entry_vectors(entry)

    # Remove error codes from error_db that came from this file
    _delete_errors_by_source(entry["filename"])

    # Remove physical file
    if os.path.exists(entry.get("file_path", "")):
        os.remove(entry["file_path"])

    # Update catalog
    catalog = [e for e in catalog if e["id"] != doc_id]
    _save_catalog(catalog)

    # Invalidate RAG cache
    try:
        from engines.rag_engine import invalidate_cache
        invalidate_cache()
    except Exception as e:
        logger.warning("Vector-store cache invalidation failed after a write — "
                       "searches may return STALE results until restart: %s", e, exc_info=True)

    return True



@_exclusive_ingest
def rename_path(target: str, new_name: str) -> dict:
    """เปลี่ยนชื่อไฟล์ (.pdf) หรือโฟลเดอร์ใต้ Documents/ แล้วสะท้อนลงดิสก์ + catalog.

    - target: path ของไฟล์/โฟลเดอร์ (relative กับ manual_dir หรือ absolute ใต้ manual_dir)
    - new_name: ชื่อใหม่ (basename เดียว ห้ามมี / \\ : ..)
    entries ที่กระทบจะถูกลบ vector เดิม + ตั้งสถานะ 'uploaded' ให้ re-embed ใหม่
    (กด Process/Rebuild). คืน {old, new, affected, is_dir}.
    """
    manual_dir = config.get("manuals.manual_dir")
    root = os.path.realpath(manual_dir)

    # ── validate ชื่อใหม่ (basename เดียว) ──
    new_name = (new_name or "").strip()
    if not new_name or new_name in (".", "..") or any(s in new_name for s in ("/", "\\", ":", "\0")):
        raise ProcessingError("ชื่อใหม่ไม่ถูกต้อง")

    # ── resolve + confine path เดิม ──
    # target มาได้ 2 แบบ: (ก) file_path ใน catalog ที่ขึ้นต้นด้วย manual_dir อยู่แล้ว
    # (เช่น "Documents/Kawasaki/..") = relative กับ CWD, หรือ (ข) path จากต้นไม้โฟลเดอร์
    # ที่เป็น relative กับ manual_dir (เช่น "Kawasaki/T/Manual/Electrical"). ลองทั้งสองแบบ
    # แล้วเลือกอันที่อยู่ใต้ root และมีจริง.
    if os.path.isabs(target):
        cands = [target]
    else:
        cands = [os.path.join(manual_dir, target), target]
    old_real = None
    for cand in cands:
        rp = os.path.realpath(cand)
        if rp.startswith(root + os.sep) and os.path.exists(rp):
            old_real = rp
            break
    if old_real is None:
        rp = os.path.realpath(cands[0])
        if not rp.startswith(root + os.sep):     # กันหลุดออกนอก Documents/ + กันแตะ root
            raise ProcessingError("path อยู่นอกขอบเขต Documents/")
        raise ProcessingError("ไม่พบไฟล์/โฟลเดอร์")

    is_dir = os.path.isdir(old_real)
    # ไฟล์ .pdf → คงนามสกุล .pdf ไว้
    if not is_dir and old_real.lower().endswith(".pdf") and not new_name.lower().endswith(".pdf"):
        new_name += ".pdf"

    new_real = os.path.realpath(os.path.join(os.path.dirname(old_real), new_name))
    if not new_real.startswith(root + os.sep):
        raise ProcessingError("ปลายทางอยู่นอกขอบเขต")
    if os.path.exists(new_real):
        raise ProcessingError("มีชื่อนี้อยู่แล้ว")
    if not is_dir:
        # ชื่อไฟล์ต้อง unique ทั้งต้นไม้ (การอ้างอิงหน้าใช้ basename เป็น key) —
        # rename เป็นการตั้งชื่อโดยตั้งใจ จึงปฏิเสธตรง ๆ ไม่เติม timestamp ให้เอง
        from engines.document_processor._base import _basename_taken_elsewhere
        taken = _basename_taken_elsewhere(manual_dir, os.path.basename(new_real), exclude=old_real)
        if taken:
            raise ProcessingError(
                f"มีไฟล์ชื่อนี้อยู่แล้วที่ {os.path.relpath(taken, root)} — "
                "ใช้ชื่ออื่น เพื่อไม่ให้การอ้างอิงหน้าเอกสารชนกัน")

    # ── หา catalog entries ที่กระทบ (ไฟล์ตรง ๆ หรืออยู่ใต้โฟลเดอร์) ──
    catalog = _load_catalog()

    def _match(fp: str) -> bool:
        if not fp:
            return False
        r = os.path.realpath(fp)
        return r == old_real or r.startswith(old_real + os.sep)

    affected = [e for e in catalog if _match(e.get("file_path", ""))]

    # ── ลบ vector เดิม (กัน chunk ค้างชื่อ/สโคปเก่า) ──
    for e in affected:
        _delete_entry_vectors(e)

    # ── rename บนดิสก์ ──
    os.rename(old_real, new_real)

    # ── อัปเดต catalog (path/scope/collection) + ตั้ง pending ──
    old_filenames = []
    for e in affected:
        old_fp = os.path.realpath(e.get("file_path", ""))
        new_fp = new_real + old_fp[len(old_real):]   # dir: swap prefix; file: = new_real
        old_bn = e.get("filename", "")
        e["file_path"] = new_fp
        e["filename"] = os.path.basename(new_fp)
        # โครง path เปลี่ยน → คำนวณ doc_type/brand/model/kind/category ใหม่
        # layout: <manual_dir>/<doc_type>/<brand>/<model>/<kind>/<category>/<file>
        # (doc_type อยู่ parts[0] — เดิม bug อ่าน brand/model จาก parts[0]/[1] จึงเพี้ยน)
        _k, _cat = _kind_category_from_path(new_fp)
        try:
            parts = os.path.relpath(new_fp, manual_dir).split(os.sep)
            if len(parts) >= 3:
                e["doc_type"], e["brand"], e["model"] = parts[0], parts[1], parts[2]
        except Exception:
            pass
        if _k:
            e["kind"] = _k
        e["category"] = _cat
        e["collection"] = _collection_name(
            e.get("doc_type", ""), e.get("brand", ""), e.get("model", ""), e.get("kind", ""))
        e["embedded"] = {}
        e["status"] = "uploaded"
        e["chunks"] = 0
        if e["filename"] != old_bn and old_bn:
            old_filenames.append(old_bn)
    _save_catalog(catalog)

    # ── error_db: ลบ entry ที่อ้างชื่อไฟล์เก่า (จะถูก re-extract ตอน Process) ──
    for bn in set(old_filenames):
        try:
            _delete_errors_by_source(bn)
        except Exception as _e:
            logger.warning(f"error_db repath skip {bn}: {_e}")

    # ── invalidate RAG cache ──
    try:
        from engines.rag_engine import invalidate_cache
        invalidate_cache()
    except Exception as _e:
        logger.warning("RAG cache invalidation after rename failed: %s", _e)

    return {
        "old": os.path.relpath(old_real, root),
        "new": os.path.relpath(new_real, root),
        "affected": len(affected),
        "is_dir": is_dir,
    }



def scan_and_process_new() -> dict:
    """สแกน Documents/ หาไฟล์ PDF ที่ยังไม่อยู่ใน catalog แล้วเพิ่มสถานะ 'uploaded'.

    โครง: Documents/<doc_type>/<brand>/<model>/<kind>/<category>/*.pdf  (kind = Manual/Knowledge)
    เพิ่มเฉพาะไฟล์ที่ยังไม่มีใน catalog (เทียบ file_path); ไม่ auto-process.
    """
    manual_dir = config.get("manuals.manual_dir")
    # Drop catalog entries whose PDF was moved/deleted (prevents duplicate rows when
    # a file is moved into a category sub-folder).
    prune_missing_files()
    # Fix any legacy duplicate ids (second-precision timestamps collided).
    _dedupe_catalog_ids()
    catalog = _load_catalog()

    # Ensure every existing controller folder has the standard category template.
    ensure_manual_template()

    # Build set of already-cataloged file paths (normalized)
    cataloged_paths = set()
    for entry in catalog:
        fp = entry.get("file_path", "")
        cataloged_paths.add(os.path.normpath(fp))

    # สแกน: Documents/<doc_type>/<brand>/<model>/<kind>/<category>/*.pdf
    new_files = []
    for root, _dirs, files in os.walk(manual_dir):
        rel = os.path.relpath(root, manual_dir)
        parts = rel.split(os.sep)
        if len(parts) < 4:
            continue  # ต้องลึกอย่างน้อยถึง <kind>

        doc_type = parts[0]
        brand = parts[1]
        model = parts[2]
        kind = parts[3]
        if kind not in KINDS:
            continue  # โฟลเดอร์ที่ไม่ใช่ Manual/Knowledge ข้ามไป
        # คาดหวัง <type>/<brand>/<model>/<kind>/[<category>]/<file>. ลึกกว่านั้น = วางผิดที่
        # (category จะดึงจาก parts[4]) — เตือนไว้ให้เห็น แต่ยังเก็บเข้า catalog
        if len(parts) > 5:
            logger.warning(f"Unexpected folder depth for docs: '{rel}' (deeper than <kind>/<category>)")

        for f in files:
            if not f.lower().endswith(".pdf"):
                continue
            full_path = os.path.join(root, f)
            if os.path.normpath(full_path) in cataloged_paths:
                continue
            new_files.append((full_path, doc_type, brand, model, kind))

    if not new_files:
        return {"found": 0, "files": [], "message": "ไม่มีไฟล์ใหม่ที่ต้องเพิ่ม"}

    # Report per-file progress (stage/current/percent only — the running/done
    # lifecycle is owned by the caller, so this stays correct when rebuild_vector_db
    # calls us mid-rebuild).
    results = []
    total = len(new_files)
    _set_progress(stage="scanning", total=total, current=0, percent=0)
    for _i, (file_path, doc_type, brand, model, kind) in enumerate(new_files):
        entry = add_to_catalog(file_path, brand, model, kind, doc_type)
        results.append(entry)
        _set_progress(stage="scanning", total=total, current=_i + 1,
                      percent=int((_i + 1) * 100 / total) if total else 100)

    return {
        "found": len(results),
        "files": results,
        "message": f"พบไฟล์ใหม่ {len(results)} ไฟล์ (รอประมวลผล)",
    }



@_exclusive_ingest
def process_all_pending() -> dict:
    """Process all documents with status='uploaded' into their ChromaDB collections"""
    PyPDFLoader, RecursiveCharacterTextSplitter, make_embeddings, Chroma = _get_langchain()

    catalog = _load_catalog()
    # Pending = not yet embedded for the ACTIVE provider's store (cloud vs local
    # are tracked independently), so switching mode re-surfaces the right files.
    prov = _active_embed_provider()
    pending = [e for e in catalog if not _is_embedded_for(e, prov)]

    if not pending:
        return {"processed": 0, "message": f"ไม่มีไฟล์ที่รอประมวลผล (ฝั่ง {prov})"}

    # Per-document progress (stage/current/percent only; lifecycle owned by caller).
    results = []
    total = len(pending)
    _set_progress(stage="embedding", total=total, current=0, percent=0)
    for _i, entry in enumerate(pending):
        try:
            result = process_by_id(entry["id"])
            results.append({"id": entry["id"], "filename": entry["filename"], **result})
        except Exception as e:
            logger.error(f"Failed to process {entry['filename']}: {e}")
            results.append({"id": entry["id"], "filename": entry["filename"], "error": str(e)})
        _set_progress(stage="embedding", total=total, current=_i + 1,
                      percent=int((_i + 1) * 100 / total) if total else 100)

    success_count = sum(1 for r in results if "error" not in r)
    failed = [r for r in results if "error" in r]
    message = f"ประมวลผล {success_count}/{len(pending)} ไฟล์เรียบร้อย"
    if failed:
        # Surface the actual cause (dimension/connection/...) instead of a count.
        message += " — ผิดพลาด: " + failed[0]["error"]
    return {
        "processed": success_count,
        "failed": len(failed),
        "total": len(pending),
        "files": results,
        "message": message,
    }



@_exclusive_ingest
def rebuild_vector_db():
    """Rebuild entire vector database from all cataloged documents (using separate collections).
    If catalog is empty, auto-scan manual/ folder first.
    """
    PyPDFLoader, RecursiveCharacterTextSplitter, make_embeddings, Chroma = _get_langchain()
    _set_progress(running=True, done=False, error=None, stage="scanning",
                  current=0, total=0, percent=0)

    # Always scan manual/ first so files dropped straight into a folder (the
    # folder-drop workflow) get picked up — scan only adds files not already
    # in the catalog, so it's safe to run every rebuild.
    logger.info("Scanning manual/ for new files before rebuild...")
    scan_and_process_new()
    catalog = _load_catalog()
    if not catalog:
        _set_progress(running=False, done=True, error="no files")
        raise ProcessingError("ไม่พบไฟล์ PDF ในระบบ กรุณาอัปโหลดเอกสารก่อน")

    # Clear existing collections via ChromaDB API (no file lock issues)
    try:
        from engines.rag_engine import invalidate_cache
        invalidate_cache()
    except Exception as e:
        logger.warning("Vector-store cache invalidation failed after a write — "
                       "searches may return STALE results until restart: %s", e, exc_info=True)

    db_path = vector_db_path()
    if os.path.exists(db_path):
        try:
            import chromadb
            client = chromadb.PersistentClient(path=db_path)
            for col in client.list_collections():
                client.delete_collection(col.name)
                logger.info(f"Deleted collection: {col.name}")
            del client
        except Exception as e:
            logger.warning(f"Could not clear collections via API: {e}")
            # Fallback: try rmtree
            import gc
            gc.collect()
            try:
                shutil.rmtree(db_path)
            except PermissionError:
                backup = db_path + f"_old_{int(datetime.now().timestamp())}"
                os.rename(db_path, backup)
                logger.warning(f"Could not delete DB, renamed to {backup}")

    embeddings = make_embeddings()
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=config.get("search.chunk_size"),
        chunk_overlap=config.get("search.chunk_overlap"),
    )

    # A full rebuild re-embeds every catalog entry into the ACTIVE provider's store.
    _rebuild_prov = _active_embed_provider()

    # Group by collection
    collection_docs = {}
    # Accumulate error codes in memory; write error_db.json ONCE after the parse
    # loop instead of re-reading + re-writing the whole file per PDF.
    from engines import error_engine
    _err_db_path = config.get("database.error_db_path")
    _error_acc = {}
    if os.path.exists(_err_db_path):
        try:
            with open(_err_db_path, "r", encoding="utf-8") as f:
                _error_acc = json.load(f)
        except Exception:
            _error_acc = {}
    _set_progress(stage="loading", total=len(catalog), current=0, percent=0)
    for _i, entry in enumerate(catalog):
        file_path = entry.get("file_path", "")
        if not os.path.exists(file_path):
            logger.warning(f"File not found, skipping: {file_path}")
            continue

        _pk, _pcat = _kind_category_from_path(file_path)
        kind = entry.get("kind") or _pk
        col_name = _collection_name(
            entry.get("doc_type", ""),
            entry.get("brand", ""),
            entry.get("model", ""),
            kind,
        )

        loader = PyPDFLoader(file_path)
        pages = loader.load()
        chunks = splitter.split_documents(pages)

        category = entry.get("category") or _pcat
        for chunk in chunks:
            chunk.metadata["doc_type"] = entry.get("doc_type", "")
            chunk.metadata["brand"] = entry.get("brand", "")
            chunk.metadata["model"] = entry.get("model", "")
            chunk.metadata["kind"] = kind
            chunk.metadata["category"] = category
            chunk.metadata["filename"] = entry.get("filename", "")

        collection_docs.setdefault(col_name, []).extend(chunks)

        # Extract error codes from this PDF (into the in-memory accumulator)
        extract_errors_from_pdf(
            file_path,
            entry.get("doc_type", ""),
            entry.get("brand", ""),
            entry.get("model", ""),
            accumulator=_error_acc,
        )

        # Update entry status
        entry["pages"] = len(pages)
        entry["chunks"] = len(chunks)
        entry["collection"] = col_name
        _mark_embedded(entry, _rebuild_prov, len(chunks), col_name)
        entry["status"] = "processed"
        entry["processed_at"] = datetime.now().isoformat()
        _set_progress(stage="loading", current=_i + 1, total=len(catalog),
                      percent=int((_i + 1) * 100 / len(catalog)) if catalog else 0)

    # Persist ALL extracted error codes once (after parsing every PDF).
    with error_engine.ERROR_DB_LOCK:
        # Re-read under the lock and preserve any codes added on-disk during the
        # (long, lock-free) parse loop, so a concurrent admin create isn't
        # overwritten by this rebuild's stale accumulator.
        current = {}
        if os.path.exists(_err_db_path):
            try:
                with open(_err_db_path, "r", encoding="utf-8") as f:
                    current = json.load(f)
            except Exception:
                current = {}
        for _code, _val in current.items():
            if _code not in _error_acc:
                _error_acc[_code] = _val
        write_json_atomic(_err_db_path, _error_acc)
        error_engine.ERRORS = _error_acc

    # Embedding phase — percent now tracks chunks embedded (the slow part).
    total_to_embed = sum(len(c) for c in collection_docs.values())
    _set_progress(stage="embedding", current=0, total=total_to_embed, percent=0)
    gdone = 0

    total_chunks = 0
    BATCH_SIZE = 5  # small batches to avoid context length limit
    for col_name, chunks in collection_docs.items():
        if not chunks:
            continue
        logger.info(f"Embedding collection '{col_name}': {len(chunks)} chunks...")

        # Truncate any oversized chunks (nomic-embed-text max ~8000 tokens)
        MAX_CHARS = 6000
        for chunk in chunks:
            if len(chunk.page_content) > MAX_CHARS:
                chunk.page_content = chunk.page_content[:MAX_CHARS]

        # First batch creates the collection
        first_batch = chunks[:BATCH_SIZE]
        db = Chroma.from_documents(
            first_batch, embeddings,
            persist_directory=db_path,
            collection_name=col_name,
        )
        done = len(first_batch)
        gdone += len(first_batch)
        _set_progress(current=gdone, percent=int(gdone * 100 / total_to_embed) if total_to_embed else 0)
        logger.info(f"  [{col_name}] {done}/{len(chunks)} embedded")

        # Remaining batches
        for i in range(BATCH_SIZE, len(chunks), BATCH_SIZE):
            batch = chunks[i:i + BATCH_SIZE]
            db.add_documents(batch)
            done += len(batch)
            gdone += len(batch)
            _set_progress(current=gdone, percent=int(gdone * 100 / total_to_embed) if total_to_embed else 0)
            if done % 50 == 0 or done == len(chunks):
                logger.info(f"  [{col_name}] {done}/{len(chunks)} embedded")

        total_chunks += len(chunks)
        logger.info(f"Collection '{col_name}': {len(chunks)} chunks done")

    _save_catalog(catalog)

    if total_chunks == 0:
        _set_progress(running=False, done=True, error="no valid PDFs")
        raise ProcessingError("ไม่พบไฟล์ PDF ที่ถูกต้องสำหรับ Rebuild")

    logger.info(f"Rebuilt vector database: {len(collection_docs)} collections, {total_chunks} chunks")

    # Invalidate RAG cache
    try:
        from engines.rag_engine import invalidate_cache
        invalidate_cache()
    except Exception as e:
        logger.warning("Vector-store cache invalidation failed after a write — "
                       "searches may return STALE results until restart: %s", e, exc_info=True)

    _set_progress(running=False, done=True, stage="done", percent=100,
                  current=total_to_embed, total=total_to_embed)
    return {"collections": len(collection_docs), "chunks": total_chunks}
