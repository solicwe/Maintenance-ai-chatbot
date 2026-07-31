"""Document processor: upload PDFs with type/brand/model metadata and index into ChromaDB

Each manual (type/brand/model combination) gets its own ChromaDB collection.
Documents can be uploaded first, then processed separately.
"""

import os
import uuid
from datetime import datetime
from utils.logger import logger

from engines.document_processor._base import _kind_category_from_path, _collection_name, _load_catalog, _save_catalog, TAGS as _TAGS



# ── Per-provider embedding status ─────────────────────────────────────
# Embeddings live in a single local vector store (db_local). The catalog records
# which store a doc was embedded into (entry["embedded"] = {"local": {...}}); the
# pending list is computed against it. The per-store bookkeeping is kept generic
# (a "provider" key) so it stays correct, but local is the only provider now.

def _active_embed_provider() -> str:
    """The store read/written right now — always 'local' (cloud removed)."""
    try:
        from engines.llm_client import _embed_provider
        return _embed_provider()
    except Exception:
        return "local"



def _is_embedded_for(entry: dict, provider: str) -> bool:
    """Has this doc been embedded into `provider`'s store? (Cloud-era legacy
    entries with only a global status='processed' no longer exist — the catalog
    was fully migrated; a non-dict `embedded` just means "not embedded".)"""
    emb = entry.get("embedded")
    return isinstance(emb, dict) and provider in emb



def _mark_embedded(entry: dict, provider: str, chunks: int, collection: str) -> None:
    """Record that `entry` is now embedded in `provider`'s store."""
    emb = entry.get("embedded")
    if not isinstance(emb, dict):
        emb = {}
    emb[provider] = {"chunks": chunks, "collection": collection,
                     "at": datetime.now().isoformat()}
    entry["embedded"] = emb



def get_catalog() -> list:
    # Project the per-provider status so the UI's pending list reflects the ACTIVE
    # provider (cloud vs local), not a single global flag.
    prov = _active_embed_provider()
    cat = _load_catalog()
    for e in cat:
        e["status"] = "processed" if _is_embedded_for(e, prov) else "uploaded"
    return cat



def get_catalog_tree() -> dict:
    """โครง doc_type > brand > model > kind (Manual/Knowledge) > [files] จาก catalog."""
    catalog = _load_catalog()
    prov = _active_embed_provider()
    tree: dict = {}
    for entry in catalog:
        t = entry.get("doc_type", "Unknown")
        b = entry.get("brand", "Unknown")
        m = entry.get("model", "Unknown")
        k = entry.get("kind") or "Manual"
        tree.setdefault(t, {}).setdefault(b, {}).setdefault(m, {}).setdefault(k, []).append({
            "id": entry["id"],
            "filename": entry["filename"],
            "uploaded_at": entry["uploaded_at"],
            "chunks": entry.get("chunks", 0),
            "status": "processed" if _is_embedded_for(entry, prov) else "uploaded",
            "category": entry.get("category", ""),
            "tag": entry.get("tag", ""),
        })
    return tree



def get_collections() -> list:
    """List all unique collection names from catalog"""
    catalog = _load_catalog()
    prov = _active_embed_provider()
    seen = set()
    collections = []
    for entry in catalog:
        if not _is_embedded_for(entry, prov):
            continue
        cname = _collection_name(
            entry.get("doc_type", ""),
            entry.get("brand", ""),
            entry.get("model", ""),
            entry.get("kind", ""),
        )
        if cname not in seen:
            seen.add(cname)
            collections.append({
                "name": cname,
                "doc_type": entry.get("doc_type", ""),
                "brand": entry.get("brand", ""),
                "model": entry.get("model", ""),
                "kind": entry.get("kind", ""),
            })
    return collections



def add_to_catalog(file_path: str, brand: str, model: str, kind: str,
                   doc_type: str = "Robot Controller", tag: str = "") -> dict:
    """เพิ่มไฟล์เข้า catalog สถานะ 'uploaded'. kind = Manual/Knowledge; doc_type เก็บเป็น
    metadata (ไม่อยู่ใน path) เพื่อให้ error_db/RAG scope เดิมยังทำงาน. category ดึงจาก path."""
    catalog = _load_catalog()
    _pk, category = _kind_category_from_path(file_path)
    kind = kind or _pk or "Manual"
    # Unique id: microseconds + random suffix so files added in the SAME second don't collide.
    doc_id = f"{brand}_{model}_{kind}_{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{uuid.uuid4().hex[:6]}"
    entry = {
        "id": doc_id,
        "filename": os.path.basename(file_path),
        "file_path": file_path,
        "doc_type": doc_type,
        "brand": brand,
        "model": model,
        "kind": kind,
        "category": category,
        "tag": tag,
        "pages": 0,
        "chunks": 0,
        "status": "uploaded",
        "embedded": {},   # provider -> {chunks, collection, at}; filled on processing
        "collection": _collection_name(doc_type, brand, model, kind),
        "uploaded_at": datetime.now().isoformat(),
    }
    catalog.append(entry)
    _save_catalog(catalog)
    return entry


def set_tag(doc_id: str, tag: str) -> bool:
    """ตั้ง Tag (เช่น 'Mechanism') ให้ไฟล์หนึ่งใน catalog. '' = ล้าง tag. คืน True ถ้าเจอ."""
    tag = (tag or "").strip()
    if tag and tag not in _TAGS:
        raise ValueError(f"unknown tag {tag!r}")
    catalog = _load_catalog()
    for e in catalog:
        if e.get("id") == doc_id:
            e["tag"] = tag
            _save_catalog(catalog)
            return True
    return False


def docs_by_tag(tag: str, brand: str = "", model: str = "") -> list:
    """ไฟล์ที่ติด Tag นี้ (กรองตาม brand/model ของแชทถ้าให้มา). คืน list ของ catalog entry."""
    tag = (tag or "").strip().lower()
    out = []
    for e in _load_catalog():
        if (e.get("tag") or "").strip().lower() != tag:
            continue
        if brand and (e.get("brand") or "") != brand:
            continue
        if model and (e.get("model") or "") != model:
            continue
        out.append(e)
    return out



def prune_missing_files() -> int:
    """Remove catalog entries whose PDF no longer exists on disk (e.g. it was moved
    into a category sub-folder, or deleted outside the app). Returns the count
    removed. Orphaned vectors are cleaned up on the next full Rebuild."""
    catalog = _load_catalog()
    kept = [e for e in catalog if os.path.exists(e.get("file_path", ""))]
    removed = len(catalog) - len(kept)
    if removed:
        _save_catalog(kept)
        logger.info(f"Pruned {removed} catalog entries with missing files")
    return removed



def _dedupe_catalog_ids() -> int:
    """Give every catalog entry a UNIQUE id. Older entries used second-precision
    ids, so files added in the same second collided — which deduped them out of the
    UI list. Returns how many ids were reassigned."""
    catalog = _load_catalog()
    seen = set()
    fixed = 0
    for e in catalog:
        eid = e.get("id", "")
        if not eid or eid in seen:
            e["id"] = f"{e.get('doc_type','')}_{e.get('brand','')}_{e.get('model','')}_{uuid.uuid4().hex}"
            fixed += 1
        seen.add(e["id"])
    if fixed:
        _save_catalog(catalog)
        logger.info(f"Reassigned {fixed} duplicate catalog ids")
    return fixed
