"""Admin-defined custom SQL data sources (added from the /sources page).

Each source is ONE read-only SELECT against the SAME configured MS SQL (sources.mssql).
The query is mirrored to data/mirror/custom_<slug>.json by source_sync (SELECT-only,
row-capped), then — depending on its match_by — surfaced to the chat AI via cross_ref:
  • match_by="machine" → rows whose key_column equals the asked machine code
  • match_by="error"   → rows whose key_column equals the asked error code
  • match_by="browse"  → mirrored + browsable in /sources only (NOT fed to the AI)

This module is pure store + validation + mirror-read (NO pyodbc), so engines that
build chat context can import it without a DB dependency.
"""
import os
import re
import time

from utils.logger import logger
from utils.atomic_io import write_json_atomic, read_json

CUSTOM_PATH = os.path.join("data", "custom_sources.json")
MIRROR_DIR = os.path.join("data", "mirror")
MAX_ROWS = 5000          # hard cap pulled per custom source (keeps the mirror light)
MATCH_BY = ("machine", "error", "browse", "auto")   # "auto" = detect on sync (default)

# Column-name hints used to AUTO-pick how a source binds (so the user only types a table).
_MACHINE_KEYS = ("mccode", "logmccode", "mcid", "machinecode", "machineid", "mcno")
_ERROR_KEYS = ("errorcode", "errcode", "alarmcode")

# Whole-word SQL that must NEVER appear (defense-in-depth; the db_datareader
# read-only login is the real enforcement, and only SELECT is allowed to start).
# OPENROWSET/OPENQUERY/OPENDATASOURCE/BULK are blocked too: even inside a SELECT they
# can read arbitrary files on the SQL host or connect to other servers (SSRF).
_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|MERGE|EXEC|EXECUTE|"
    r"GRANT|REVOKE|BACKUP|RESTORE|SHUTDOWN|INTO|OPENROWSET|OPENQUERY|"
    r"OPENDATASOURCE|OPENXML|BULK|sp_\w*|xp_\w*)\b", re.I)

# Strip SQL comments before the safety checks so a forbidden keyword can't be hidden
# in a comment, and a comment can't smuggle a second statement past the ';' check.
_SQL_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")


def mirror_path(name: str) -> str:
    return os.path.join(MIRROR_DIR, f"custom_{slug(name)}.json")


# A 1–3 part table identifier (db.schema.table), each part optionally bracketed.
_TABLE_RE = re.compile(r"^\[?[A-Za-z_][A-Za-z0-9_]*\]?(?:\.\[?[A-Za-z_][A-Za-z0-9_]*\]?){0,2}$")


def _bracketize(table: str) -> str:
    parts = [p.strip().strip("[]") for p in table.split(".")]
    return ".".join(f"[{p}]" for p in parts)


def normalize_sql(text: str) -> str:
    """Accept EITHER a bare table name (e.g. "YOUR_DB.dbo.TB_Machine_List") — auto-wrapped
    as "SELECT TOP <cap> * FROM [YOUR_DB].[dbo].[TB_Machine_List]" — OR a full SELECT/WITH."""
    s = (text or "").strip().rstrip(";").strip()
    if not s:
        raise ValueError("ต้องใส่ ชื่อตาราง หรือ คำสั่ง SELECT")
    if s.upper().startswith(("SELECT", "WITH")):
        return s
    if _TABLE_RE.match(s):
        return f"SELECT TOP {MAX_ROWS} * FROM {_bracketize(s)}"
    raise ValueError("ใส่ได้แค่ ชื่อตาราง (เช่น YOUR_DB.dbo.TB_Machine_List) หรือ คำสั่ง SELECT")


def validate_select(sql: str) -> str:
    """Return the cleaned SQL or raise ValueError. Read-only, single SELECT only.
    A bare table name is auto-converted to SELECT * (via normalize_sql)."""
    s = normalize_sql(sql)
    if not s.upper().startswith(("SELECT", "WITH")):
        raise ValueError("อนุญาตเฉพาะ SELECT (อ่านอย่างเดียว)")
    # Run the safety checks on a comment-stripped copy (keep `s` as the stored query).
    bare = _SQL_COMMENT.sub(" ", s)
    if ";" in bare:
        raise ValueError("ห้ามมีหลายคำสั่ง (stacked statements)")
    m = _FORBIDDEN.search(bare)
    if m:
        raise ValueError(f"ห้ามใช้คำสั่ง '{m.group(1)}' — อนุญาตเฉพาะการอ่าน (SELECT)")
    return s


def load() -> dict:
    """{name: {sql, match_by, key_column, description, enabled, added_at}}."""
    return read_json(CUSTOM_PATH, default={}) or {}


def save(data: dict):
    write_json_atomic(CUSTOM_PATH, data)


def add(name: str, sql: str, match_by: str = "auto", key_column: str = "",
        description: str = "") -> dict:
    """Save a custom source. Default match_by='auto' → the binding (machine/error/browse)
    + key_column are detected from the table's columns on the next sync, so the user can
    just type a table name and pick nothing else."""
    sql = validate_select(sql)               # also turns a bare table name into SELECT *
    name = (name or "").strip()[:60] or _name_from_sql(sql)
    if not name or slug(name) == "":
        raise ValueError("ต้องตั้งชื่อ source (หรือพิมพ์ชื่อตารางให้ระบบตั้งให้)")
    match_by = match_by if match_by in MATCH_BY else "auto"
    if match_by in ("machine", "error") and not (key_column or "").strip():
        raise ValueError("ผูกกับรหัสเครื่อง/รหัส error ต้องระบุ 'คอลัมน์ที่ใช้จับคู่' (key_column)")
    data = load()
    entry = {
        "sql": sql, "match_by": match_by, "key_column": (key_column or "").strip(),
        "description": (description or "").strip()[:300], "enabled": True,
        "added_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    data[name] = {**(data.get(name) or {}), **entry}
    save(data)
    logger.info(f"custom source saved: {name!r} (match_by={match_by}, key={key_column or '-'})")
    return {"name": name, **entry}


def _name_from_sql(sql: str) -> str:
    """Default a source name from a 'SELECT ... FROM [db].[schema].[Table]' → 'Table'."""
    m = re.search(r"\bFROM\s+([A-Za-z0-9_\[\]\.]+)", sql, re.I)
    if not m:
        return ""
    return (m.group(1).split(".")[-1].strip("[]"))[:60]


def detect_binding(columns):
    """Guess (match_by, key_column) from column names: a machine-code-like column →
    ('machine', col); an error-code-like → ('error', col); else ('browse', '')."""
    norm = [(c, re.sub(r"[^a-z0-9]", "", str(c).lower())) for c in (columns or [])]
    for c, n in norm:
        if n in _MACHINE_KEYS:
            return ("machine", c)
    for c, n in norm:
        if any(k in n for k in _MACHINE_KEYS):
            return ("machine", c)
    for c, n in norm:
        if n in _ERROR_KEYS:
            return ("error", c)
    for c, n in norm:
        if any(k in n for k in _ERROR_KEYS) or n == "code":
            return ("error", c)
    return ("browse", "")


def resolve_auto(name, columns):
    """If source `name` is still 'auto', detect its binding from `columns` and persist it
    (called from the sync once the real columns are known). Returns the entry or None."""
    data = load()
    s = data.get(name)
    if not s or s.get("match_by") != "auto":
        return s
    mb, kc = detect_binding(columns)
    s["match_by"], s["key_column"] = mb, kc
    data[name] = s
    save(data)
    logger.info(f"custom source auto-bound: {name!r} → {mb} ({kc or '-'})")
    return s


def remove(name: str) -> bool:
    data = load()
    if name not in data:
        return False
    del data[name]
    save(data)
    try:
        p = mirror_path(name)
        if os.path.exists(p):
            os.remove(p)
    except OSError as e:
        logger.warning(f"custom source mirror remove failed for {name!r}: {e}")
    logger.info(f"custom source removed: {name!r}")
    return True


def list_with_counts() -> list:
    """For the /sources UI: each source + how many rows are currently mirrored."""
    out = []
    for name, s in load().items():
        p = mirror_path(name)
        n = None
        if os.path.exists(p):
            rows = read_json(p, default=None)
            n = len(rows) if isinstance(rows, list) else None
        out.append({"name": name, "match_by": s.get("match_by", "browse"),
                    "key_column": s.get("key_column", ""), "description": s.get("description", ""),
                    "sql": s.get("sql", ""), "enabled": bool(s.get("enabled", True)), "rows": n,
                    "mirror": f"custom_{slug(name)}", "added_at": s.get("added_at", "")})
    out.sort(key=lambda x: x["name"].lower())
    return out


def read_mirror(name: str) -> list:
    rows = read_json(mirror_path(name), default=None)
    return rows if isinstance(rows, list) else []


def _norm(s) -> str:
    # alphanumerics only, uppercased — so "A - 0001" / "A-0001" / "A0001" all match,
    # and "E1038" matches regardless of stray spaces. Lenient on purpose.
    return re.sub(r"[^A-Za-z0-9]", "", str(s or "")).upper()


def matched_context(mc_code: str = "", error_code: str = "", per_source: int = 20) -> list:
    """[(name, description, rows)] for enabled machine/error sources whose key_column
    matches the asked code. Browse-only sources are never returned (not fed to the AI)."""
    out = []
    mcn = _norm(mc_code)
    ecn = _norm(error_code)
    for name, s in load().items():
        if not s.get("enabled", True):
            continue
        mb = s.get("match_by", "browse")
        kc = (s.get("key_column") or "").strip()
        if mb == "machine" and mcn and kc:
            rows = [r for r in read_mirror(name) if _norm(r.get(kc)) == mcn]
        elif mb == "error" and ecn and kc:
            rows = [r for r in read_mirror(name) if _norm(r.get(kc)) == ecn]
        else:
            continue
        if rows:
            out.append((name, s.get("description", ""), rows[:per_source]))
    return out


def context_text(mc_code: str = "", error_code: str = "") -> str:
    """Plain-text "=== name ===" blocks for cross_ref to append to the chat context."""
    blocks = []
    for name, desc, rows in matched_context(mc_code, error_code):
        cols = [c for c in (rows[0].keys() if rows else [])][:8]
        lines = [f"=== {name} (custom) ==="]
        if desc:
            lines.append(desc)
        for r in rows:
            parts = [f"{c}: {r.get(c)}" for c in cols if r.get(c) not in (None, "")]
            if parts:
                lines.append(" · ".join(parts))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
