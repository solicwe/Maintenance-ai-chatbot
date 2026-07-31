"""Document processor: upload PDFs with type/brand/model metadata and index into ChromaDB

Each manual (type/brand/model combination) gets its own ChromaDB collection.
Documents can be uploaded first, then processed separately.
"""

import os
import re
import json
import threading
import functools
from datetime import datetime
from config import config
from utils.logger import logger
from utils.exceptions import ProcessingError
from utils.atomic_io import write_json_atomic



def _catalog_path() -> str:
    """path ของ catalog.json อิง manual_dir ปัจจุบัน (อ่านสด เผื่อ migration สลับ dir ตอน boot)."""
    return os.path.join(config.get("manuals.manual_dir"), "catalog.json")


# back-compat alias (ค่าคงที่ตอน import; read/write ใช้ _catalog_path() แทน)
CATALOG_FILE = _catalog_path()


# Serializes heavy ingest/index operations so they never write the same ChromaDB
# store / catalog.json concurrently (e.g. a full rebuild racing an incremental
# update, or two rebuilds). Reentrant so process_all_pending() can call
# process_by_id() within the same thread without deadlocking.
_INGEST_LOCK = threading.RLock()



def _exclusive_ingest(fn):
    """Decorator: run at most one ingest/index op at a time (else raise busy)."""
    @functools.wraps(fn)
    def _wrapped(*args, **kwargs):
        if not _INGEST_LOCK.acquire(blocking=False):
            raise ProcessingError("มีงานประมวลผล/rebuild กำลังทำงานอยู่ กรุณารอให้เสร็จก่อน")
        try:
            return fn(*args, **kwargs)
        finally:
            _INGEST_LOCK.release()
    return _wrapped



# catalog.json is read on nearly every /documents (and folder-browse) request.
# Cache the RAW TEXT keyed by (path, mtime_ns, size) so an unchanged file costs
# no disk read; keep parsing per call — callers mutate the returned entries
# before saving, so every call must get fresh objects (never a shared parse).
_catalog_text_cache: dict = {"key": None, "text": ""}
_catalog_cache_lock = threading.Lock()


def _load_catalog() -> list:
    path = _catalog_path()
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (path, st.st_mtime_ns, st.st_size)
    with _catalog_cache_lock:
        text = _catalog_text_cache["text"] if _catalog_text_cache["key"] == key else None
    if text is None:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
        with _catalog_cache_lock:
            _catalog_text_cache["key"] = key
            _catalog_text_cache["text"] = text
    return json.loads(text)



def _save_catalog(catalog: list):
    # Atomic so a crash mid-write can't truncate the catalog (which _load_catalog
    # reads without recovery).
    write_json_atomic(_catalog_path(), catalog)



# Live progress for the Rebuild Vector DB job (polled by the UI for a % bar).
_rebuild_progress = {"running": False, "stage": "", "current": 0, "total": 0,
                     "percent": 0, "done": False, "error": None}



def get_rebuild_progress() -> dict:
    """Snapshot of the current/last rebuild progress (for the UI to poll)."""
    return dict(_rebuild_progress)



def _set_progress(**kw):
    _rebuild_progress.update(kw)



def _collection_name(doc_type: str, brand: str, model: str, kind: str = "") -> str:
    """Generate ChromaDB collection name from metadata.
    Collection names: 3-63 chars, start/end with alphanumeric, no consecutive dots.
    `kind` แยก Manual/Knowledge ของรุ่นเดียวกันออกเป็นคนละ collection.
    """
    name = f"{doc_type}_{brand}_{model}_{kind}"
    # Replace spaces and hyphens with underscores
    name = name.replace(" ", "_").replace("-", "_")
    # Remove non-alphanumeric except underscores and dots
    name = re.sub(r'[^a-zA-Z0-9_.]', '', name)
    # Remove consecutive dots
    name = re.sub(r'\.{2,}', '.', name)
    # Ensure starts and ends with alphanumeric
    name = re.sub(r'^[^a-zA-Z0-9]+', '', name)
    name = re.sub(r'[^a-zA-Z0-9]+$', '', name)
    # Clamp length. If the sanitized name exceeds Chroma's 63-char limit, plain
    # truncation could let two DISTINCT triples collide — append a short stable
    # hash so they stay distinct. Names ≤63 chars (the common case, incl. all
    # current controllers) are returned UNCHANGED, so existing collections keep
    # their names.
    if len(name) < 3:
        name = name + "_col"
    if len(name) > 63:
        import hashlib
        h = hashlib.md5(f"{doc_type}|{brand}|{model}|{kind}".encode("utf-8")).hexdigest()[:8]
        name = name[:54] + "_" + h
    return name[:63]



def _kind_category_from_path(file_path: str):
    """(kind, category) จาก Documents/<brand>/<model>/<kind>/<category>/<file>.
    ('','') ถ้าแยกไม่ได้; category เป็น '' ได้ถ้าไฟล์อยู่ใต้ kind ตรง ๆ."""
    try:
        parts = os.path.relpath(file_path, config.get("manuals.manual_dir")).split(os.sep)
        # [doc_type, brand, model, kind, category, file]  (category ไม่บังคับ)
        kind = parts[3] if len(parts) >= 5 else ""
        category = parts[4] if len(parts) >= 6 else ""
        return kind, category
    except Exception:
        return "", ""


def _category_from_path(file_path: str) -> str:
    """หมวด (category) จาก path — ตัวช่วยเดิมสำหรับ caller ที่อยากได้แค่ category."""
    return _kind_category_from_path(file_path)[1]



# หมวดย่อยแยกตาม KIND — Manual = คู่มือจาก maker, Knowledge = ที่เราอัปเอง
CATEGORIES = {
    "Manual": ["Troubleshooting", "Electrical", "Mechanical", "Maintenance", "Parameter"],
    "Knowledge": ["EIS", "Best Practice"],
}
KINDS = tuple(CATEGORIES.keys())
ALL_CATEGORIES = [c for cats in CATEGORIES.values() for c in cats]
# back-compat alias (external readers); category validation now goes per-kind.
MANUAL_CATEGORIES = ALL_CATEGORIES


def categories_for(kind: str) -> list:
    """หมวดที่อนุญาตของ kind นั้น ('Manual'/'Knowledge')."""
    return CATEGORIES.get(kind, [])


# Tag (= "Document Type" ในรูป) — ป้ายไขว้หมวด แยกจาก category. แชทเริ่มใช้ 'Mechanism' ก่อน.
TAGS = ["Flow Chart", "Matrix", "Wiring Diagram", "Mechanism", "Exploded View"]



def ensure_manual_template(doc_type: "str | None" = None, brand: "str | None" = None,
                           model: "str | None" = None) -> int:
    """สร้างโฟลเดอร์ {Manual,Knowledge}/<หมวด> ให้รุ่นหนึ่ง — หรือทุกรุ่นใน Documents/
    เมื่อเรียกแบบไม่มี args. idempotent; คืนจำนวนโฟลเดอร์ที่สร้างใหม่.
    Structure: Documents/<doc_type>/<brand>/<model>/<kind>/<category>."""
    manual_dir = config.get("manuals.manual_dir")
    bases = []
    if doc_type and brand and model:
        bases = [os.path.join(manual_dir, doc_type, brand, model)]
    elif os.path.isdir(manual_dir):
        # เดินโครง manual_dir/<type>/<brand>/<model>
        for t in os.listdir(manual_dir):
            tp = os.path.join(manual_dir, t)
            if not os.path.isdir(tp):
                continue
            for b in os.listdir(tp):
                bp = os.path.join(tp, b)
                if not os.path.isdir(bp):
                    continue
                for m in os.listdir(bp):
                    mp = os.path.join(bp, m)
                    if os.path.isdir(mp):
                        bases.append(mp)
    created = 0
    for base in bases:
        for kind, cats in CATEGORIES.items():
            for cat in cats:
                d = os.path.join(base, kind, cat)
                if not os.path.isdir(d):
                    try:
                        os.makedirs(d, exist_ok=True)
                        created += 1
                    except Exception:
                        pass
    return created



def _safe_path_segment(value: str, field: str) -> str:
    """Validate a single path segment (type/brand/model) so it can't escape the
    manual/ tree. Allows letters/digits/space and + - _ . ( ) (e.g. "S+ Controller"),
    but rejects path separators, parent refs, NUL, and drive colons.
    """
    v = (value or "").strip()
    if not v or v in (".", ".."):
        raise ProcessingError(f"Invalid {field}")
    if ":" in v or any(sep in v for sep in ("/", "\\", "\0")):
        raise ProcessingError(f"Invalid {field}")
    return v



def _basename_taken_elsewhere(manual_dir: str, filename: str, exclude: str = "") -> str:
    """Path ของไฟล์ที่ "ชื่อเดียวกัน" ที่มีอยู่แล้วที่อื่นใต้ manual_dir (ยกเว้น
    `exclude`) หรือ "" ถ้าไม่มี — ระบบอ้างอิงหน้า (page-image/QR/chat sources)
    ใช้ basename เป็น key จึงต้อง unique ทั้งต้นไม้ ไม่ใช่แค่ในโฟลเดอร์เดียว."""
    ex = os.path.realpath(exclude) if exclude else ""
    for root, _dirs, files in os.walk(manual_dir):
        if filename in files:
            p = os.path.join(root, filename)
            if os.path.realpath(p) != ex:
                return p
    return ""


def save_uploaded_file(file_bytes: bytes, filename: str, doc_type: str, brand: str, model: str,
                       kind: str, category: str = "") -> str:
    """บันทึกไฟล์ไป Documents/<doc_type>/<brand>/<model>/<kind>/[<category>]/ — path-confined.

    doc_type/brand/model/kind ถูก validate + filename เหลือแค่ basename กัน traversal.
    category ต้องอยู่ในหมวดของ kind นั้น. ปลายทางถูกเช็คซ้ำว่าอยู่ใต้ manual_dir.
    """
    manual_dir = config.get("manuals.manual_dir")
    doc_type = _safe_path_segment(doc_type, "doc_type")
    brand = _safe_path_segment(brand, "brand")
    model = _safe_path_segment(model, "model")
    kind = _safe_path_segment(kind, "kind")
    if kind not in KINDS:
        raise ProcessingError("Invalid kind")
    category = (category or "").strip()
    if category and category not in categories_for(kind):
        raise ProcessingError("Invalid category")

    # Filename: drop any directory components; reject traversal / non-PDF.
    filename = os.path.basename((filename or "").replace("\\", "/"))
    if not filename or filename in (".", "..") or not filename.lower().endswith(".pdf"):
        raise ProcessingError("Invalid filename")

    root = os.path.realpath(manual_dir)
    # เตรียมโครงหมวดของรุ่นนี้ให้ครบ (Manual/Knowledge/<หมวด>)
    ensure_manual_template(doc_type, brand, model)
    dest_dir = os.path.join(manual_dir, doc_type, brand, model, kind, category) if category \
        else os.path.join(manual_dir, doc_type, brand, model, kind)
    if not os.path.realpath(dest_dir).startswith(root + os.sep):
        raise ProcessingError("Invalid destination path")
    os.makedirs(dest_dir, exist_ok=True)

    dest_path = os.path.join(dest_dir, filename)
    # Avoid overwrite AND tree-wide basename duplicates (same policy: append a
    # timestamp) — a name repeated under another controller would make every
    # page reference for both files ambiguous.
    if os.path.exists(dest_path) or _basename_taken_elsewhere(manual_dir, filename):
        name, ext = os.path.splitext(filename)
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        filename = f"{name}_{timestamp}{ext}"
        dest_path = os.path.join(dest_dir, filename)

    # Final confinement check on the actual file path.
    if not os.path.realpath(dest_path).startswith(root + os.sep):
        raise ProcessingError("Invalid destination path")

    with open(dest_path, "wb") as f:
        f.write(file_bytes)

    logger.info(f"Saved uploaded file: {dest_path}")
    return dest_path
