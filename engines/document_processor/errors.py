"""Document processor: upload PDFs with type/brand/model metadata and index into ChromaDB

Each manual (type/brand/model combination) gets its own ChromaDB collection.
Documents can be uploaded first, then processed separately.
"""

import os
import re
import json
from config import config
from utils.logger import logger
from utils.atomic_io import write_json_atomic

from engines.document_processor._base import _category_from_path, _exclusive_ingest, _load_catalog



def _extract_structured_error(text: str) -> str:
    """Extract detailed context for a structured error page (has 'Error code : XXXXX').
    Returns full page text (these pages are dedicated to one error).
    """
    return text.strip()



def _extract_table_error_line(text: str, code: str) -> str:
    """Extract the specific line for an error code from a table/list page.
    Tries to capture the error message associated with the code.
    """
    lines = text.split('\n')

    for idx, line in enumerate(lines):
        if code not in line:
            continue

        # Check if this line has the error message (e.g., "E1082 Out of absolute lower...")
        # or if the message is on the next line
        context_lines = []

        # Grab the line with the code + a few lines after
        start = max(0, idx - 1)
        end = min(len(lines), idx + 5)
        context_lines = lines[start:end]

        context = '\n'.join(context_lines).strip()
        if context:
            return context

    return ''



def extract_errors_from_pdf(file_path: str, doc_type: str, brand: str, model: str, accumulator: "dict | None" = None) -> dict:
    """Extract error codes from a PDF with smart context extraction.

    Two extraction modes:
    1. Structured pages ('Error code : XXXXX') → capture full page detail
    2. Table/list pages → capture the specific error line + surrounding context

    Prefers structured (detailed) context over table references.
    Returns dict of newly found error codes.
    """
    import fitz  # pymupdf

    code_patterns = [
        re.compile(r'\b[A-Z]\d{4}\b'),
        re.compile(r'\bERR\d{1,4}\b', re.IGNORECASE),
        re.compile(r'\bAL(?:M|ARM)?\d{2,4}\b', re.IGNORECASE),
        re.compile(r'\bF(?:AULT)?\d{3,4}\b', re.IGNORECASE),
        re.compile(r'\b\d{1,2}-\d{3}\b'),
    ]
    structured_patterns = [
        re.compile(r'Error\s+code\s*:\s*([A-Z]\d{4})'),
        re.compile(r'Error\s+(?:No\.?|Number|Code)\s*[:\s]\s*(ERR\d{1,4})', re.IGNORECASE),
        re.compile(r'Alarm\s+(?:No\.?|Number|Code)\s*[:\s]\s*(AL(?:M|ARM)?\d{2,4})', re.IGNORECASE),
    ]

    new_errors = {}

    try:
        doc = fitz.open(file_path)
        filename = os.path.basename(file_path)
        category = _category_from_path(file_path)
        total_pages = len(doc)
        # Read each page's text ONCE — both passes below reuse it (extracting text
        # twice per page doubled the parse cost on large manuals).
        texts = []
        for _i in range(total_pages):
            try:
                texts.append(doc[_i].get_text() or "")
            except Exception:
                texts.append("")

        # First pass: find structured error pages (detailed descriptions)
        for i in range(total_pages):
            try:
                text = texts[i]
                if not text:
                    continue

                for sp in structured_patterns:
                    structured_matches = sp.findall(text)
                    for code in structured_matches:
                        code = code.upper() if not code[0].isdigit() else code
                        # Full page = detailed error description
                        new_errors[code] = {
                            "source": filename,
                            "page": i + 1,
                            "context": _extract_structured_error(text),
                            "doc_type": doc_type,
                            "brand": brand,
                            "model": model,
                            "category": category,
                            "detail_level": "full",
                        }
            except Exception:
                continue

        # Second pass: find table/list references for codes not yet captured
        for i in range(total_pages):
            try:
                text = texts[i]
                if not text:
                    continue

                all_codes = set()
                for cp in code_patterns:
                    for m in cp.finditer(text):
                        code = m.group(0)
                        code = code.upper() if not code[0].isdigit() else code
                        all_codes.add(code)

                for code in all_codes:
                    if code in new_errors:
                        continue  # Already have detailed version

                    line_context = _extract_table_error_line(text, code)
                    if line_context:
                        new_errors[code] = {
                            "source": filename,
                            "page": i + 1,
                            "context": line_context,
                            "doc_type": doc_type,
                            "brand": brand,
                            "model": model,
                            "category": category,
                            "detail_level": "table",
                        }
            except Exception:
                continue

        doc.close()

    except Exception as e:
        logger.error(f"Error extraction failed for {file_path}: {e}")
        return {}

    if not new_errors:
        return {}

    # Merge into error_db.json under the shared lock so a concurrent admin CRUD
    # edit (knowledge_manager) can't lose this update, and vice-versa.
    from engines import error_engine
    error_db_path = config.get("database.error_db_path")

    def _ctrl_key(e):
        return (e.get("doc_type", ""), e.get("brand", ""), e.get("model", ""))

    def _merge_into(existing):
        added = upgraded = 0
        for code, entry in new_errors.items():
            cur = existing.get(code)
            # Store ONE entry PER controller so the same code (e.g. D0001) can exist
            # for T Controller AND C Controller without overwriting each other.
            if cur is None:
                existing[code] = [entry]
                added += 1
                continue
            # Normalize a legacy single-dict entry into a list.
            if isinstance(cur, dict):
                cur = [cur]
                existing[code] = cur
            key = _ctrl_key(entry)
            for i, e in enumerate(cur):
                if _ctrl_key(e) == key:
                    # Same controller already present → upgrade table → full.
                    if entry.get("detail_level") == "full" and e.get("detail_level") != "full":
                        cur[i] = entry
                        upgraded += 1
                    break
            else:
                # New controller for this code → append.
                cur.append(entry)
                added += 1
        return added, upgraded

    if accumulator is not None:
        # Bulk caller (rebuild / reextract) merges into ITS OWN in-memory dict and
        # writes error_db.json ONCE at the end — avoids re-reading and re-writing
        # the whole file per PDF.
        added, upgraded = _merge_into(accumulator)
    else:
        with error_engine.ERROR_DB_LOCK:
            existing = {}
            if os.path.exists(error_db_path):
                with open(error_db_path, "r", encoding="utf-8") as f:
                    existing = json.load(f)
            added, upgraded = _merge_into(existing)
            write_json_atomic(error_db_path, existing)
            # Reload the in-memory view while still holding the lock so file +
            # memory stay consistent for concurrent readers.
            error_engine.ERRORS = existing

    logger.info(f"Error extraction from {os.path.basename(file_path)}: "
                f"{added} new, {upgraded} upgraded, {len(new_errors)} total found")

    return new_errors



def _delete_errors_by_source(filename: str) -> int:
    """Delete all error codes from error_db.json that came from a specific source file.
    Returns number of deleted entries.
    """
    from engines import error_engine
    error_db_path = config.get("database.error_db_path")
    if not os.path.exists(error_db_path):
        return 0

    with error_engine.ERROR_DB_LOCK:
        with open(error_db_path, "r", encoding="utf-8") as f:
            db = json.load(f)

        original_count = sum((len(v) if isinstance(v, list) else 1) for v in db.values())
        new_db = {}
        for code, val in db.items():
            entries = val if isinstance(val, list) else [val]
            kept = [e for e in entries if isinstance(e, dict) and e.get("source") != filename]
            if kept:
                new_db[code] = kept  # always store list form going forward
        db = new_db
        deleted = original_count - sum(len(v) for v in db.values())

        if deleted > 0:
            write_json_atomic(error_db_path, db)
            error_engine.ERRORS = db  # reload in-memory view under the lock

    if deleted > 0:
        logger.info(f"Deleted {deleted} error codes from source '{filename}'")

    return deleted



@_exclusive_ingest
def reextract_all_errors() -> dict:
    """Re-run error-code extraction for every cataloged PDF — NO re-embedding.

    Cheap (parses PDF text only) and rewrites error_db.json with one entry PER
    controller, so the same code (e.g. D0001) is stored separately for T/C/F...
    This is what makes the per-chat scoping populate without a full vector rebuild.
    """
    catalog = _load_catalog()
    files = 0
    codes = 0
    from engines import error_engine
    error_db_path = config.get("database.error_db_path")

    # Parse every PDF into an in-memory accumulator OUTSIDE the lock — parsing the
    # whole catalog can take minutes, and holding ERROR_DB_LOCK that long would
    # block all admin error-DB edits. Seed from a snapshot so the per-PDF merge
    # (detail-level upgrades) behaves the same; we reconcile under the lock below.
    acc = {}
    if os.path.exists(error_db_path):
        try:
            with open(error_db_path, "r", encoding="utf-8") as f:
                acc = json.load(f)
        except Exception:
            acc = {}
    for entry in catalog:
        fp = entry.get("file_path", "")
        if not fp or not os.path.exists(fp):
            continue
        try:
            found = extract_errors_from_pdf(
                fp, entry.get("doc_type", ""), entry.get("brand", ""), entry.get("model", ""),
                accumulator=acc,
            )
            codes += len(found)
            files += 1
        except Exception as e:
            logger.warning(f"Re-extract errors failed for {fp}: {e}")

    # Brief critical section: re-read current on-disk state and preserve any codes
    # an admin added during the (lock-free) parse, then write once.
    with error_engine.ERROR_DB_LOCK:
        current = {}
        if os.path.exists(error_db_path):
            try:
                with open(error_db_path, "r", encoding="utf-8") as f:
                    current = json.load(f)
            except Exception:
                current = {}
        for _code, _val in current.items():
            if _code not in acc:
                acc[_code] = _val
        write_json_atomic(error_db_path, acc)
        error_engine.ERRORS = acc
    return {"files": files, "codes": codes,
            "message": f"สแกน error code ใหม่จาก {files} ไฟล์ (แยกตามรุ่นแล้ว)"}
