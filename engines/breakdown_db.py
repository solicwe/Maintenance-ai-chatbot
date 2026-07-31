"""SQLite backend for breakdown history — replaces 115MB JSON with indexed DB.

Provides the same public API as the JSON-based storage but with:
- Fast indexed queries (equipment_code, equipment_name, cause_analysis)
- Low memory usage (no full load into RAM)
- Pagination at DB level
- Auto-migration from JSON on first use
"""

import os
import json
import re
import atexit
import sqlite3
import threading
from utils.logger import logger

SQLITE_PATH = os.path.join("data", "breakdown_history.db")
JSON_PATH = os.path.join("data", "breakdown_history.json")

# Fields shown (in order) when breakdown history is formatted into chat context.
# (Inlined from the now-deleted engines/breakdown_engine.py — its only live export.)
CHAT_FIELDS_SHORT = [
    ("link_to_day",     "Date"),
    ("equipment_name",  "Equipment"),
    ("event",           "Event"),
    ("cause",           "CAUSE"),
    ("problem_group",   "Problem"),
    ("activities",      "Activities"),
    ("cause_analysis",  "Cause Analysis"),
    ("countermeasure",  "Repair/CounterMeasure"),
    ("part_name",       "Part Name"),
    ("part_no",         "Part No"),
    ("part_spec",       "Part Spec"),
    ("member",          "Technician"),
    ("man_count",       "Technician Count"),
    ("repair_time",     "Downtime (min)"),
    ("job_type",        "Job Type"),
]

# All known fields from the breakdown records
ALL_FIELDS = [
    "event_id", "link_id", "event", "time_from", "time_to",
    "equipment_code", "equipment_name", "repair_time", "lst", "mls",
    "by", "car", "cause", "problem_group", "activities",
    "cause_analysis", "countermeasure", "man_count", "member",
    "job_type", "part_no", "part_name", "part_spec", "unit_no",
    "unit_text", "conic_problem", "non_conic_problem", "guarantee_6m",
    "cntmea", "subportion", "subportion_problem", "not_eq_problem",
    "rca_type", "field0", "id_no", "link_to_day", "shift",
    "pd_time", "bd_attendance",
    "_source", "_sheet", "_source_label", "_imported_at",
]

# Thread-local connections
_local = threading.local()


# Every live connection (across worker threads) so atexit can close them —
# thread-local conns otherwise die unclosed with their threads at interpreter
# shutdown (harmless but noisy ResourceWarnings). check_same_thread=False makes
# the cross-thread close legal. Bounded by the agent pool size.
_all_conns: list = []
_all_conns_lock = threading.Lock()


def _close_all_conns():
    with _all_conns_lock:
        for c in _all_conns:
            try:
                c.close()
            except Exception:
                pass
        _all_conns.clear()


atexit.register(_close_all_conns)


def _get_conn() -> sqlite3.Connection:
    """Get thread-local SQLite connection."""
    if not hasattr(_local, "conn") or _local.conn is None:
        os.makedirs(os.path.dirname(SQLITE_PATH), exist_ok=True)
        conn = sqlite3.connect(SQLITE_PATH, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=15000")  # wait up to 15s on a locked DB instead of erroring
        _local.conn = conn
        with _all_conns_lock:
            _all_conns.append(conn)
    return _local.conn


def _like_escape(s: str) -> str:
    """Escape LIKE wildcards so user input matches literally (use with ESCAPE '\\')."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def init_db():
    """Create table and indexes if not exist."""
    conn = _get_conn()
    cols = ", ".join(f'"{f}" TEXT' for f in ALL_FIELDS)
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS breakdown (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            {cols}
        )
    """)
    # Indexes for common queries
    conn.execute("CREATE INDEX IF NOT EXISTS idx_equipment_code ON breakdown(equipment_code)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_equipment_name ON breakdown(equipment_name)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_event ON breakdown(event)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cause ON breakdown(cause)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_link_to_day ON breakdown(link_to_day)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_source ON breakdown(_source)")
    conn.commit()
    logger.info("Breakdown SQLite DB initialized")


def migrate_from_json():
    """One-time migration from JSON to SQLite."""
    if not os.path.exists(JSON_PATH):
        logger.info("No JSON breakdown file to migrate")
        return 0

    conn = _get_conn()
    # Check if already migrated
    count = conn.execute("SELECT COUNT(*) FROM breakdown").fetchone()[0]
    if count > 0:
        logger.info(f"Breakdown DB already has {count:,} records, skipping migration")
        return count

    logger.info("Migrating breakdown_history.json -> SQLite...")
    with open(JSON_PATH, "r", encoding="utf-8") as f:
        records = json.load(f)

    if not records:
        return 0

    placeholders = ", ".join(["?"] * len(ALL_FIELDS))
    cols = ", ".join(f'"{f}"' for f in ALL_FIELDS)
    sql = f"INSERT INTO breakdown ({cols}) VALUES ({placeholders})"

    # Stream rows in chunks instead of materializing a second full-size list of
    # tuples alongside `records` (that doubled peak RAM for the large legacy JSON
    # at import time on the modest hosts this app targets).
    batch_size = 5000
    chunk = []
    total = 0
    for rec in records:
        chunk.append(tuple(str(rec.get(f, "")) if rec.get(f) is not None else "" for f in ALL_FIELDS))
        if len(chunk) >= batch_size:
            conn.executemany(sql, chunk)
            total += len(chunk)
            chunk = []
    if chunk:
        conn.executemany(sql, chunk)
        total += len(chunk)
    conn.commit()

    logger.info(f"Migration complete: {total:,} records imported to SQLite")
    return total


def get_count() -> int:
    """Total record count."""
    conn = _get_conn()
    return conn.execute("SELECT COUNT(*) FROM breakdown").fetchone()[0]


def _row_to_dict(row) -> dict:
    """Convert sqlite3.Row to dict, skipping empty values."""
    return {k: row[k] for k in row.keys() if row[k]}


def search_for_chat(query: str, equipment: str = "", limit: int = 5) -> str:
    """Search breakdown history for Chat AI context (smart matching).

    Strategy:
    - Has equipment → search by equipment (exact match on equipment_code/name)
    - Has error code → search records that mention the error code in cause_analysis/countermeasure/activities
    - Has both → combine (equipment AND error code)
    - Has neither → return empty (don't show irrelevant results)
    """
    conn = _get_conn()
    conditions = []
    params = []

    # 1. Equipment filter (fast indexed)
    equipment = equipment.strip()
    if equipment:
        conditions.append("(equipment_code = ? OR equipment_name LIKE ? ESCAPE '\\')")
        params.extend([equipment, f"%{_like_escape(equipment)}%"])

    # 2. Extract error codes from query
    error_codes = re.findall(r'\b[A-Z]\d{3,4}\b|\bERR\d{1,4}\b', query, re.IGNORECASE)

    # 3. Error code → search in repair-related fields only (precise match)
    if error_codes:
        code_conditions = []
        for code in error_codes:
            code_conditions.append(
                "(cause_analysis LIKE ? ESCAPE '\\' OR countermeasure LIKE ? ESCAPE '\\' "
                "OR activities LIKE ? ESCAPE '\\' OR problem_group LIKE ? ESCAPE '\\')"
            )
            like = f"%{_like_escape(code)}%"
            params.extend([like] * 4)
        conditions.append("(" + " OR ".join(code_conditions) + ")")

    # 4. No equipment AND no error code → don't return vague results
    if not equipment and not error_codes:
        return ""

    where = " AND ".join(conditions) if conditions else "1=1"
    sql = f"SELECT * FROM breakdown WHERE {where} ORDER BY link_to_day DESC LIMIT ?"
    params.append(limit)

    rows = conn.execute(sql, params).fetchall()
    if not rows:
        return ""

    # Format output
    eq_label = f" for {equipment}" if equipment else ""
    parts = [f"=== MC Breakdown History ({len(rows)} related records{eq_label}) ==="]

    for i, row in enumerate(rows, 1):
        fields = []
        for field_key, field_label in CHAT_FIELDS_SHORT:
            val = row[field_key] if field_key in row.keys() else ""
            if val:
                fields.append(f"{field_label}: {val}")
        if fields:
            parts.append(f"\n[Record {i}]\n" + "\n".join(fields))

    return "\n".join(parts)


def get_all(search: str = "", equipment: str = "", line: str = "",
            problem_group: str = "", event: str = "", job_type: str = "",
            cause: str = "", offset: int = 0, limit: int = 50) -> dict:
    """List breakdown records with filters (SQL-powered)."""
    conn = _get_conn()
    conditions = []
    params = []

    if equipment:
        conditions.append("LOWER(equipment_name) = LOWER(?)")
        params.append(equipment)
    if line and "line" in ALL_FIELDS:  # 'line' is not a real column → guard (else OperationalError 500)
        conditions.append("LOWER(line) = LOWER(?)")
        params.append(line)
    if problem_group:
        conditions.append("LOWER(problem_group) = LOWER(?)")
        params.append(problem_group)
    if event:
        conditions.append("LOWER(event) = LOWER(?)")
        params.append(event)
    if job_type:
        conditions.append("LOWER(job_type) = LOWER(?)")
        params.append(job_type)
    if cause:
        conditions.append("LOWER(cause) = LOWER(?)")
        params.append(cause)
    if search:
        conditions.append(
            "(LOWER(equipment_name) LIKE ? ESCAPE '\\' OR LOWER(cause_analysis) LIKE ? ESCAPE '\\' "
            "OR LOWER(countermeasure) LIKE ? ESCAPE '\\' OR LOWER(part_name) LIKE ? ESCAPE '\\' "
            "OR LOWER(equipment_code) LIKE ? ESCAPE '\\')"
        )
        like = f"%{_like_escape(search.lower())}%"
        params.extend([like] * 5)

    where = " AND ".join(conditions) if conditions else "1=1"

    # Count total
    total = conn.execute(f"SELECT COUNT(*) FROM breakdown WHERE {where}", params).fetchone()[0]

    # Fetch page
    sql = f"SELECT * FROM breakdown WHERE {where} ORDER BY link_to_day DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    rows = conn.execute(sql, params).fetchall()

    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "items": [_row_to_dict(r) for r in rows],
    }


def get_filters() -> dict:
    """Get unique values for filter dropdowns (SQL DISTINCT)."""
    conn = _get_conn()

    def _distinct(field):
        rows = conn.execute(
            f'SELECT DISTINCT "{field}" FROM breakdown WHERE "{field}" != "" AND "{field}" IS NOT NULL'
        ).fetchall()
        return sorted(r[0] for r in rows if r[0] and r[0].strip() not in ("-", "NA", "N/A", "0"))

    return {
        "equipments": _distinct("equipment_name"),
        "equipment_codes": _distinct("equipment_code"),
        "lines": _distinct("line") if "line" in ALL_FIELDS else [],
        "problem_groups": _distinct("problem_group"),
        "events": _distinct("event"),
        "job_types": _distinct("job_type"),
        "causes": _distinct("cause"),
        "sources": _distinct("_source_label"),
        "total_records": get_count(),
    }


def get_stats() -> dict:
    """Breakdown statistics."""
    conn = _get_conn()
    total = get_count()
    if total == 0:
        return {"total_records": 0, "equipments": 0, "sources": 0, "events": 0}

    equip = conn.execute(
        'SELECT COUNT(DISTINCT equipment_name) FROM breakdown WHERE equipment_name != ""'
    ).fetchone()[0]
    sources = conn.execute(
        'SELECT COUNT(DISTINCT _source_label) FROM breakdown WHERE _source_label != ""'
    ).fetchone()[0]
    events = conn.execute(
        'SELECT COUNT(DISTINCT event) FROM breakdown WHERE event != ""'
    ).fetchone()[0]

    return {"total_records": total, "equipments": equip, "sources": sources, "events": events}


def insert_records(records: list):
    """Insert multiple records into SQLite."""
    if not records:
        return
    conn = _get_conn()
    placeholders = ", ".join(["?"] * len(ALL_FIELDS))
    cols = ", ".join(f'"{f}"' for f in ALL_FIELDS)
    sql = f"INSERT INTO breakdown ({cols}) VALUES ({placeholders})"

    batch = []
    for rec in records:
        row = tuple(str(rec.get(f, "")) if rec.get(f) is not None else "" for f in ALL_FIELDS)
        batch.append(row)

    conn.executemany(sql, batch)
    conn.commit()
    logger.info(f"Inserted {len(records)} breakdown records into SQLite")


def delete_by_source(filename: str) -> int:
    """Delete all records from a specific source."""
    conn = _get_conn()
    cursor = conn.execute('DELETE FROM breakdown WHERE _source = ?', (filename,))
    conn.commit()
    deleted = cursor.rowcount
    if deleted > 0:
        logger.info(f"Deleted {deleted} breakdown records from source '{filename}'")
    return deleted


def delete_all() -> int:
    """Delete all breakdown records."""
    conn = _get_conn()
    count = get_count()
    conn.execute("DELETE FROM breakdown")
    conn.commit()
    logger.info(f"Deleted all {count} breakdown records from SQLite")
    return count


def get_equipment_summary() -> list:
    """Per-equipment summary sorted by count descending."""
    conn = _get_conn()
    rows = conn.execute("""
        SELECT equipment_name, equipment_code,
               COUNT(*) as cnt,
               MAX(COALESCE(link_to_day, time_from)) as last_date,
               GROUP_CONCAT(DISTINCT event) as events,
               GROUP_CONCAT(DISTINCT cause) as causes
        FROM breakdown
        WHERE equipment_name != '' AND equipment_name IS NOT NULL
        GROUP BY equipment_name
        ORDER BY cnt DESC
    """).fetchall()

    result = []
    for r in rows:
        events = [e for e in (r["events"] or "").split(",") if e and e.strip() not in ("-", "NA", "0")]
        causes = [c for c in (r["causes"] or "").split(",") if c and c.strip() not in ("-", "NA", "0")]
        result.append({
            "equipment_name": r["equipment_name"],
            "equipment_code": r["equipment_code"] or "",
            "count": r["cnt"],
            "last_date": (r["last_date"] or "").split(" ")[0],
            "events": sorted(set(events)),
            "causes": sorted(set(causes)),
        })
    return result


# Auto-init on import
init_db()
migrate_from_json()
