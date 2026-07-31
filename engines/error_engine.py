
import json
import threading
from config import config
from utils.logger import logger

# Guards every read-modify-write of error_db.json so admin CRUD
# (knowledge_manager) and PDF ingest (document_processor) can't interleave and
# lose each other's updates. Reentrant; acquired (blocking) by both writers
# around their load→mutate→save. Lives here because both writers already import
# error_engine and this module owns the in-memory ERRORS view.
ERROR_DB_LOCK = threading.RLock()


def _load_errors() -> dict:
    """Load the error DB, returning {} on any failure (never crash the import).

    A transient read error (e.g. a Windows file lock at startup) must not take
    down the whole app — chat degrades to 'code not found' instead.
    """
    try:
        with open(config.get("database.error_db_path"), encoding="utf-8") as f:
            data = json.load(f)
        logger.info(f"Error database loaded with {len(data)} error codes")
        return data
    except FileNotFoundError:
        logger.error("Error database file not found")
    except json.JSONDecodeError as e:
        logger.error(f"Error parsing error database: {e}")
    except Exception as e:
        logger.error(f"Unexpected error loading error database: {e}")
    return {}


ERRORS = _load_errors()


def reload_errors():
    """Re-read error_db.json into memory (after a CRUD edit / rebuild)."""
    global ERRORS
    ERRORS = _load_errors()

def _matches_scope(entry, doc_type, brand, model) -> bool:
    """True if this error entry belongs to the given controller scope."""
    if doc_type and entry.get("doc_type", "") != doc_type:
        return False
    if brand and entry.get("brand", "") != brand:
        return False
    if model and entry.get("model", "") != model:
        return False
    return True


def _prefer_full(entries: list) -> list:
    """Sort so a 'full'-detail entry wins over a 'table' one."""
    return sorted(entries, key=lambda e: 0 if e.get("detail_level") == "full" else 1)


def search_error(code, doc_type=None, brand=None, model=None):
    """Look up an error code, scoped to a controller.

    error_db.json stores either ONE entry per code (legacy) or a LIST of entries
    (one per controller) so the SAME code (e.g. D0001) can exist for T Controller
    AND C Controller without colliding. In a locked chat (doc_type+brand+model),
    only the matching controller's entry is returned — never another controller's.
    Returns a single dict (best match) or None.
    """
    try:
        if not code or not code.strip():
            logger.warning("Empty error code provided")
            return None

        result = ERRORS.get(code)
        if result is None:
            logger.log_error_code(code, False)
            return None

        # Normalize legacy dict → list so both shapes work.
        entries = result if isinstance(result, list) else [result]
        entries = [e for e in entries if isinstance(e, dict)]
        if not entries:
            logger.log_error_code(code, False)
            return None

        # Scoped chat: keep ONLY this controller's entries.
        if doc_type or brand or model:
            scoped = [e for e in entries if _matches_scope(e, doc_type, brand, model)]
            if not scoped:
                # Code exists, but not for THIS controller → treat as not found in
                # scope (the agent then tells the user it's not in this manual).
                logger.log_error_code(code, False)
                return None
            entries = scoped

        logger.log_error_code(code, True)
        return _prefer_full(entries)[0]

    except Exception as e:
        logger.error(f"Error in search_error: {e}")
        return None
