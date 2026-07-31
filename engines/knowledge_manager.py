"""Knowledge Manager: CRUD operations for all knowledge sources"""

import json
import os
import re
from config import config
from utils.logger import logger
from utils.atomic_io import write_json_atomic, read_json

# ─── File paths ─────────────────────────────────────────────────────

ERROR_DB_PATH = config.get("database.error_db_path")
GRAPH_PATH = config.get("database.knowledge_graph_path")
TROUBLESHOOTING_PATH = os.path.join("data", "troubleshooting_rules.json")


# ─── Generic JSON helpers ────────────────────────────────────────────

def _load_json(path: str) -> dict:
    # read_json returns the default on a missing OR corrupt file, so a bad
    # error_db/graph/rules file degrades to empty instead of 500-ing every
    # admin endpoint.
    return read_json(path, default={})


def _save_json(path: str, data: dict):
    # Atomic write so a crash mid-save can't truncate the live error_db /
    # knowledge-graph / rules file (which _load_json reads without recovery).
    write_json_atomic(path, data)


def _load_json_strict(path: str) -> dict:
    """Like _load_json but RAISES on a corrupt file (returns {} only if missing).

    Used by the create-* paths: read_json swallows a parse error and returns {},
    and a create then proceeds to _save_json — overwriting EVERY existing entry
    with the single new one. Strict-loading aborts the write instead, so a
    transient/garbled file is preserved rather than wiped.
    """
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ═══════════════════════════════════════════════════════════════════
# 1. ERROR DATABASE  (code → {source, page, context})
# ═══════════════════════════════════════════════════════════════════

def error_list(search: str = "", offset: int = 0, limit: int = 50,
               doc_type: str = "", brand: str = "", model: str = "") -> dict:
    """List error codes with optional search, source filter, pagination.

    error_db stores one entry per code (legacy) OR a list of entries (one per
    controller). We flatten to one row per (code, controller) so each controller's
    version of a shared code (e.g. D0001) shows separately."""
    db = _load_json(ERROR_DB_PATH)
    items = []
    for code, val in db.items():
        for entry in (val if isinstance(val, list) else [val]):
            if isinstance(entry, dict):
                items.append((code, entry))

    # Filter by source metadata
    if doc_type:
        items = [(k, v) for k, v in items if v.get("doc_type", "") == doc_type]
    if brand:
        items = [(k, v) for k, v in items if v.get("brand", "") == brand]
    if model:
        items = [(k, v) for k, v in items if v.get("model", "") == model]

    if search:
        search_lower = search.lower()
        items = [
            (k, v) for k, v in items
            if search_lower in k.lower() or search_lower in v.get("context", "").lower()
        ]

    total = len(items)
    items = items[offset:offset + limit]

    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "items": [
            {"code": k, **v} for k, v in items
        ],
    }


def error_sources() -> list:
    """Get unique doc_type/brand/model sources from error database"""
    db = _load_json(ERROR_DB_PATH)
    sources = {}
    for _code, val in db.items():
        for entry in (val if isinstance(val, list) else [val]):
            if not isinstance(entry, dict):
                continue
            dt = entry.get("doc_type", "")
            br = entry.get("brand", "")
            md = entry.get("model", "")
            if dt:
                key = f"{dt}/{br}/{md}"
                if key not in sources:
                    sources[key] = {"doc_type": dt, "brand": br, "model": md, "count": 0}
                sources[key]["count"] += 1
    return list(sources.values())


def _first_entry(val):
    """Return the first dict entry for a code (handles list- or dict-valued)."""
    if isinstance(val, list):
        return next((e for e in val if isinstance(e, dict)), None)
    return val if isinstance(val, dict) else None


def _ctrl_match(entry: dict, doc_type: str, brand: str, model: str) -> bool:
    return (str(entry.get("doc_type", "")) == doc_type
            and str(entry.get("brand", "")) == brand
            and str(entry.get("model", "")) == model)


def _select_entry(val, doc_type="", brand="", model=""):
    """Pick a code's controller entry. With a scope, return (entry, index) for the
    matching controller; without one, the first dict entry (legacy behaviour).
    Returns (None, -1) when nothing matches."""
    entries = val if isinstance(val, list) else [val]
    scoped = bool(doc_type or brand or model)
    for i, e in enumerate(entries):
        if isinstance(e, dict) and (not scoped or _ctrl_match(e, doc_type, brand, model)):
            return e, i
    return None, -1


def error_get(code: str, doc_type: str = "", brand: str = "", model: str = "") -> dict | None:
    db = _load_json(ERROR_DB_PATH)
    entry, _ = _select_entry(db.get(code), doc_type, brand, model)
    if entry:
        return {"code": code, **entry}
    return None


def _error_db_lock():
    """Shared lock guarding every error_db.json read-modify-write (also held by
    document_processor ingest) so CRUD and ingest can't lose each other's writes."""
    from engines import error_engine
    return error_engine.ERROR_DB_LOCK


def error_create(code: str, source: str, page: int, context: str,
                 doc_type: str = "", brand: str = "", model: str = "") -> dict:
    with _error_db_lock():
        db = _load_json_strict(ERROR_DB_PATH)
        if code in db:
            raise ValueError(f"Error code {code} already exists")
        entry = {"source": source, "page": page, "context": context}
        if doc_type or brand or model:  # keep the per-controller schema when given
            entry.update({"doc_type": doc_type, "brand": brand, "model": model})
        db[code] = [entry]
        _save_json(ERROR_DB_PATH, db)
        _reload_error_engine()
    logger.info(f"Created error code: {code}")
    return {"code": code, **db[code][0]}


def error_update(code: str, source: str = None, page: int = None, context: str = None,
                 doc_type: str = "", brand: str = "", model: str = "") -> dict:
    with _error_db_lock():
        db = _load_json(ERROR_DB_PATH)
        if code not in db:
            raise KeyError(f"Error code {code} not found")
        # Edit the entry for the GIVEN controller (a shared code like D0001 has one
        # entry per controller); without a scope, edit the first (legacy).
        val = db[code] if isinstance(db[code], list) else [db[code]]
        entry, idx = _select_entry(val, doc_type, brand, model)
        if entry is None:
            raise KeyError(f"Error code {code} not found for the given controller")
        if source is not None:
            entry["source"] = source
        if page is not None:
            entry["page"] = page
        if context is not None:
            entry["context"] = context
        val[idx] = entry
        db[code] = val
        _save_json(ERROR_DB_PATH, db)
        _reload_error_engine()
    logger.info(f"Updated error code: {code}")
    return {"code": code, **entry}


def error_delete(code: str, doc_type: str = "", brand: str = "", model: str = "") -> bool:
    with _error_db_lock():
        db = _load_json(ERROR_DB_PATH)
        if code not in db:
            return False
        if doc_type or brand or model:
            # Remove ONLY the matching controller's entry; drop the code only when
            # its list becomes empty (so deleting D0001/T doesn't wipe D0001/S+).
            val = db[code] if isinstance(db[code], list) else [db[code]]
            kept = [e for e in val
                    if not (isinstance(e, dict) and _ctrl_match(e, doc_type, brand, model))]
            if len(kept) == len(val):
                return False  # no entry for that controller
            if kept:
                db[code] = kept
            else:
                del db[code]
        else:
            del db[code]  # legacy: no scope given → remove the whole code
        _save_json(ERROR_DB_PATH, db)
        _reload_error_engine()
    logger.info(f"Deleted error code: {code} (scope={doc_type}/{brand}/{model})")
    return True


def _reload_error_engine():
    """Reload the in-memory ERRORS dict in error_engine"""
    try:
        from engines import error_engine
        error_engine.reload_errors()
    except Exception as e:
        logger.warning("error_engine reload failed after a write — chat may serve "
                       "STALE error data until restart: %s", e, exc_info=True)


# ═══════════════════════════════════════════════════════════════════
# 2. KNOWLEDGE GRAPH  (code → {description, causes, parts, steps, related_codes})
# ═══════════════════════════════════════════════════════════════════

def graph_list(search: str = "", offset: int = 0, limit: int = 50) -> dict:
    db = _load_json(GRAPH_PATH)
    items = list(db.items())

    if search:
        search_lower = search.lower()
        items = [
            (k, v) for k, v in items
            if search_lower in k.lower()
            or search_lower in json.dumps(v, ensure_ascii=False).lower()
        ]

    total = len(items)
    items = items[offset:offset + limit]

    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "items": [{"code": k, **v} for k, v in items],
    }


def graph_get(code: str) -> dict | None:
    db = _load_json(GRAPH_PATH)
    entry = db.get(code)
    if entry:
        return {"code": code, **entry}
    return None


def graph_create(code: str, data: dict) -> dict:
    db = _load_json_strict(GRAPH_PATH)
    if code in db:
        raise ValueError(f"Knowledge graph entry {code} already exists")
    entry = _sanitize_graph_entry(data)
    db[code] = entry
    _save_json(GRAPH_PATH, db)
    _reload_graph_engine()
    logger.info(f"Created knowledge graph entry: {code}")
    return {"code": code, **entry}


def graph_update(code: str, data: dict) -> dict:
    db = _load_json(GRAPH_PATH)
    if code not in db:
        raise KeyError(f"Knowledge graph entry {code} not found")
    entry = _sanitize_graph_entry(data)
    db[code] = entry
    _save_json(GRAPH_PATH, db)
    _reload_graph_engine()
    logger.info(f"Updated knowledge graph entry: {code}")
    return {"code": code, **entry}


def graph_delete(code: str) -> bool:
    db = _load_json(GRAPH_PATH)
    if code not in db:
        return False
    del db[code]
    _save_json(GRAPH_PATH, db)
    _reload_graph_engine()
    logger.info(f"Deleted knowledge graph entry: {code}")
    return True


def _sanitize_graph_entry(data: dict) -> dict:
    return {
        "description": data.get("description", ""),
        "causes": data.get("causes", []),
        "parts": data.get("parts", []),
        "steps": data.get("steps", []),
        "related_codes": data.get("related_codes", []),
    }


def _reload_graph_engine():
    try:
        from engines import graph_engine
        graph_engine.reload_graph()
    except Exception as e:
        logger.warning("graph_engine reload failed after a write — chat may serve "
                       "STALE knowledge-graph data until restart: %s", e, exc_info=True)


# ═══════════════════════════════════════════════════════════════════
# 3. TROUBLESHOOTING RULES  (problem → {keywords, questions, root})
# ═══════════════════════════════════════════════════════════════════

def _load_ts_rules() -> dict:
    """Load troubleshooting rules. Migrate from hardcoded if file doesn't exist."""
    if os.path.exists(TROUBLESHOOTING_PATH):
        return _load_json(TROUBLESHOOTING_PATH)

    # Migrate from hardcoded rules in troubleshooting_engine
    try:
        from engines.troubleshooting_engine import rules as hardcoded
        if hardcoded:
            _save_json(TROUBLESHOOTING_PATH, hardcoded)
            return dict(hardcoded)
    except Exception:
        pass
    return {}


def ts_list(search: str = "") -> dict:
    rules = _load_ts_rules()
    items = list(rules.items())

    if search:
        search_lower = search.lower()
        items = [
            (k, v) for k, v in items
            if search_lower in k.lower()
            or any(search_lower in kw.lower() for kw in v.get("keywords", []))
        ]

    return {
        "total": len(items),
        "items": [{"name": k, **v} for k, v in items],
    }


def ts_get(name: str) -> dict | None:
    rules = _load_ts_rules()
    entry = rules.get(name)
    if entry:
        return {"name": name, **entry}
    return None


def ts_create(name: str, keywords: list, questions: list, root: str) -> dict:
    # Strict load when the file exists so a corrupt rules file aborts instead of
    # clobbering; the migrating loader is only for the first-run (missing) case.
    rules = _load_json_strict(TROUBLESHOOTING_PATH) if os.path.exists(TROUBLESHOOTING_PATH) else _load_ts_rules()
    if name in rules:
        raise ValueError(f"Troubleshooting rule '{name}' already exists")
    entry = {"keywords": keywords, "questions": questions, "root": root}
    rules[name] = entry
    _save_json(TROUBLESHOOTING_PATH, rules)
    _reload_ts_engine(rules)
    logger.info(f"Created troubleshooting rule: {name}")
    return {"name": name, **entry}


def ts_update(name: str, keywords: list = None, questions: list = None, root: str = None) -> dict:
    rules = _load_ts_rules()
    if name not in rules:
        raise KeyError(f"Troubleshooting rule '{name}' not found")
    if keywords is not None:
        rules[name]["keywords"] = keywords
    if questions is not None:
        rules[name]["questions"] = questions
    if root is not None:
        rules[name]["root"] = root
    _save_json(TROUBLESHOOTING_PATH, rules)
    _reload_ts_engine(rules)
    logger.info(f"Updated troubleshooting rule: {name}")
    return {"name": name, **rules[name]}


def ts_delete(name: str) -> bool:
    rules = _load_ts_rules()
    if name not in rules:
        return False
    del rules[name]
    _save_json(TROUBLESHOOTING_PATH, rules)
    _reload_ts_engine(rules)
    logger.info(f"Deleted troubleshooting rule: {name}")
    return True


def _reload_ts_engine(rules: dict):
    try:
        from engines import troubleshooting_engine
        troubleshooting_engine.rules = rules
    except Exception as e:
        logger.warning("troubleshooting_engine reload failed after a write — chat "
                       "may use STALE rules until restart: %s", e, exc_info=True)


# ═══════════════════════════════════════════════════════════════════
# 4. DASHBOARD STATS
# ═══════════════════════════════════════════════════════════════════

# Cache the dashboard stats and only recompute when a source file actually changes —
# get_stats() is hit on every Knowledge-page open and otherwise re-parses the xlsx
# (openpyxl) + 3 JSONs every time.
_STATS_CACHE = {"key": None, "value": None}


def _mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def get_stats() -> dict:
    from engines import error_table as _et
    cache_key = (_mtime(ERROR_DB_PATH), _mtime(GRAPH_PATH), _mtime(TROUBLESHOOTING_PATH),
                 _mtime(_et.ERROR_TABLE_XLSX), _mtime(_et.PART_YA_PATH),
                 _mtime(_et.REGISTRY_PATH))   # registry changes (import/reimport) must bust the cache
    if _STATS_CACHE["key"] == cache_key and _STATS_CACHE["value"] is not None:
        return _STATS_CACHE["value"]

    error_db = _load_json(ERROR_DB_PATH)
    graph_db = _load_json(GRAPH_PATH)
    ts_rules = _load_ts_rules()

    # Count error code prefixes
    prefix_counts = {}
    for code in error_db:
        match = re.match(r'^([A-Z])', code)
        if match:
            prefix = match.group(1)
            prefix_counts[prefix] = prefix_counts.get(prefix, 0) + 1

    # Error-table row count + how many Part→YA are still unmapped, for the at-a-glance
    # cards on the Data tab. The CURRENT system registers one or more controllers
    # (data/errorandYa/registry.json), so sum across ALL of them. Fall back to the
    # legacy single-file layout only when nothing is registered yet.
    error_table_rows = 0
    part_ya_unmapped = 0
    try:
        controllers = _et.list_controllers(with_counts=True)
        if controllers:
            error_table_rows = sum((c.get("error_rows") or 0) for c in controllers)
            part_ya_unmapped = sum((c.get("part_ya_unmapped") or 0) for c in controllers)
        elif os.path.exists(_et.ERROR_TABLE_XLSX):
            error_table_rows = len(_et.load_error_rows())
            _pya = _et.part_ya_list()
            part_ya_unmapped = sum(1 for it in _pya.get("items", []) if not it.get("ya"))
    except Exception as e:
        logger.warning(f"stats: error_table / part_ya count failed: {e}")

    result = {
        "error_codes": len(error_db),
        "error_prefixes": prefix_counts,
        "knowledge_graph_entries": len(graph_db),
        "troubleshooting_rules": len(ts_rules),
        "error_table_rows": error_table_rows,
        "part_ya_unmapped": part_ya_unmapped,
    }
    _STATS_CACHE["key"] = cache_key
    _STATS_CACHE["value"] = result
    return result
