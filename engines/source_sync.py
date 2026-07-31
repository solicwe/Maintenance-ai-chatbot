"""Read-only SQL Server → local file mirror (the SAFE data pull).

ความปลอดภัย (เด็ดขาด — จะไม่ยุ่ง/แก้/ลบ database):
- โมดูลนี้ "อ่านอย่างเดียว" — มีแต่คำสั่ง SELECT เท่านั้น ไม่มี INSERT / UPDATE /
  DELETE / DROP / ALTER / TRUNCATE / MERGE อยู่ในโค้ดเลย แม้แต่บรรทัดเดียว
  (มีตัวกันไว้ด้วย: ถ้า SQL ไม่ได้ขึ้นต้นด้วย SELECT จะ raise ทันที).
- เปิด connection แบบ ApplicationIntent=ReadOnly + autocommit (ไม่มีการ commit
  ธุรกรรมใด ๆ).
- แนะนำอย่างยิ่งให้ใช้ "login แบบอ่านอย่างเดียว" (db_datareader) ไม่ใช่ sa —
  แล้วต่อให้โค้ดผิดพลาด ก็ "เขียนไม่ได้" ที่ระดับ server (ดู GRANT script ใน docs).
- มี TOP cap + timeout ไม่ให้ไปกวน server, และทำงาน "นอกรอบ" (ปุ่ม Sync now หรือ
  Task Scheduler รายวัน) — ไม่เคยยิงตอน chat.

ผลลัพธ์: data/mirror/{machines,parts,daily_report}.json (แถวดิบ ชื่อคอลัมน์ตาม SQL)
+ _meta.json (เวลา sync ล่าสุด + จำนวนแถว). หน้า chat อ่านจากไฟล์เหล่านี้เท่านั้น
ไม่เคยต่อ DB สดตอนตอบ.
"""

import os
import re
import json
import time
import sqlite3
import datetime
import decimal

from config import config
from utils.logger import logger
from utils.atomic_io import write_json_atomic

MIRROR_DIR = os.path.join("data", "mirror")

# Breakdowns are large (~400k rows / ~170MB). Storing them in SQLite (instead of
# a giant JSON the web app would hold in RAM) keeps the running app light: the
# app queries on demand by indexed MC_Code. These column names MUST match the
# "breakdowns" SELECT in _PLANS.
_BD_DB = os.path.join(MIRROR_DIR, "breakdowns.db")
_BD_COLS = ["MC_Code", "MC_Name", "Job_Assign_Date", "Job_Type", "Job_Description",
            "Event", "Cause", "Job_Countermeasure", "Error_Code", "Error_Message",
            "Breakdown_Minute", "Concern", "Shop"]


def bd_norm(s):
    """Normalize an MC_Code for matching (drop spaces, upper) — handles "P - 0006"."""
    return re.sub(r"\s+", "", (s or "")).upper()

# SELECT-only pull plans. Caps keep it light; daily_report is newest-first.
# NEVER add anything but SELECT here.
_PLANS = {
    # Full machine list + parts inventory (high cap so nothing is missed).
    "machines": "SELECT TOP 100000 * FROM [YOUR_DB].[dbo].[TB_Machine_List]",
    "parts": "SELECT TOP 100000 * FROM [YOUR_DB].[dbo].[MT_Part]",
    # BOM: spare parts per machine (MC_Code -> Part_YA = MT_Part.PART_NO).
    "bom": ("SELECT MC_Code, MC_Name, MC_Portion, Part_Name, Part_YA, Part_Model, "
            "Part_Spec, Part_Stock_Location, Maker "
            "FROM [YOUR_DB].[dbo].[TB_Q2_Spare_Part_List_By_Machine]"),
    # Fallback BOM (MC_Code -> PART_NO) for machines not in the Q2 list.
    "parts_mc": "SELECT MC_Code, PART_NO FROM [YOUR_DB].[dbo].[Parts_MC]",
    # Secondary parts/stock master (常備品). Fills stock/location for parts not in
    # MT_Part (+102 Parts_MC parts) and adds EQUIVALENT_PART_NO (alternative part).
    "jyobihin": ("SELECT PART_NO, PART_NAME, MODEL, MAKER_NAME, SPECIFICATION, UNIT_CODE, "
                 "STOCK_LOCATION, LOGICAL_STOCK_QUANTITY, EQUIVALENT_PART_NO, SUPPLIER_NAME, "
                 "STOP_USING FROM [YOUR_DB].[dbo].[TB_Jyobihin_Data]"),
    # PM standards: how to maintain (joins machine.MC_PM_Std_Doc_Code = PM_Doc_Code).
    "pm_std": ("SELECT TOP 60000 PM_Doc_Code, PM_Std, PM_Portion_Contents, PM_Check_Items, "
               "PM_Std_Detail, PM_Tool, PM_Part, PM_Period_Time, PM_Period_Volumn "
               "FROM [YOUR_DB].[dbo].[TB_PM_Std]"),
    # Repair history: only the PM log rows that actually recorded a problem.
    "repairs": ("SELECT TOP 20000 Log_MC_Code, Log_MC_Name, Log_PM_Working_Date, "
                "Log_PM_Record_Problem, Log_PM_Rootcause, Log_PM_Countmeasure, "
                "Log_PM_Part, Log_PM_Job_Type "
                "FROM [YOUR_DB].[dbo].[TB_Log_Record] "
                "WHERE LTRIM(RTRIM(ISNULL(Log_PM_Record_Problem,''))) <> '' "
                "OR LTRIM(RTRIM(ISNULL(Log_PM_Countmeasure,''))) <> '' "
                "OR LTRIM(RTRIM(ISNULL(Log_PM_Rootcause,''))) <> '' "
                "ORDER BY Log_PM_Working_Date DESC"),
    # Breakdown / problem history (the rich one): daily job reports that recorded
    # an actual problem -> cause -> countermeasure, keyed by MC_Code. Far broader
    # coverage than TB_Log_Record (7,800+ machines). Image/PDF columns excluded
    # (binary). NO TOP cap — every problem row is mirrored so the AI sees the full
    # history for EVERY machine (newest first; only rows that carry real content).
    "breakdowns": ("SELECT MC_Code, MC_Name, Job_Assign_Date, Job_Type, "
                   "Job_Description, Event, Cause, Job_Countermeasure, Error_Code, "
                   "Error_Message, Breakdown_Minute, Concern, Shop "
                   "FROM [YOUR_DB].[dbo].[TB_Job_Assign_Daily_Report] "
                   "WHERE LTRIM(RTRIM(ISNULL(Cause,''))) <> '' "
                   "OR LTRIM(RTRIM(ISNULL(Job_Countermeasure,''))) <> '' "
                   "OR LTRIM(RTRIM(ISNULL(Job_Description,''))) <> '' "
                   "OR LTRIM(RTRIM(ISNULL(Event,''))) <> '' "
                   "ORDER BY Create_DT DESC"),
}


def _connect():
    """Open a READ-ONLY connection. Requires pyodbc + the MS ODBC driver."""
    import pyodbc
    cfg = config.get("sources.mssql", {}) or {}
    conn_str = (
        f"DRIVER={{{cfg.get('driver', 'ODBC Driver 18 for SQL Server')}}};"
        f"SERVER={cfg.get('server', '')};"
        f"UID={cfg.get('username', '')};"
        f"PWD={os.getenv('MTNBOT_MSSQL_PASSWORD', '')};"
        f"Encrypt={cfg.get('encrypt', 'no')};TrustServerCertificate=yes;"
        f"ApplicationIntent=ReadOnly"
    )
    # autocommit=True → no transaction is ever opened/committed by us.
    return pyodbc.connect(conn_str, timeout=10, autocommit=True)


def _json_safe(value):
    """Make any SQL cell JSON-serializable (datetime/date/time/Decimal/bytes/etc.)."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime.datetime):
        return value.isoformat(sep=" ")[:19]   # datetime supports sep
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()               # date/time do NOT take args
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (bytes, bytearray)):
        return None
    return str(value)                          # fallback for any other type


def _select(conn, sql):
    """Run ONE read-only SELECT and return list[dict]. Refuses non-SELECT."""
    s = sql.strip()
    if not s.upper().startswith("SELECT"):
        raise ValueError("source_sync is read-only: only SELECT is allowed")
    # Defense-in-depth: reject stacked statements (a ';' before the trailing one).
    # _PLANS are static so this never triggers legitimately; the db_datareader
    # read-only login is the real enforcement.
    if ";" in s.rstrip().rstrip(";"):
        raise ValueError("source_sync: stacked statements are not allowed")
    cur = conn.cursor()
    try:
        cur.execute(sql)
        cols = [c[0] for c in cur.description]
        return [{cols[i]: _json_safe(v) for i, v in enumerate(row)} for row in cur.fetchall()]
    finally:
        cur.close()


def _select_capped(conn, sql, cap):
    """Run an admin-defined custom SELECT, row-capped. Re-validates SELECT-only +
    no-stacked + no-DDL via custom_sources.validate_select (defense-in-depth)."""
    from engines import custom_sources
    sql = custom_sources.validate_select(sql)
    cur = conn.cursor()
    try:
        cur.execute(sql)
        cols = [c[0] for c in cur.description]
        return [{cols[i]: _json_safe(v) for i, v in enumerate(row)} for row in cur.fetchmany(cap)]
    finally:
        cur.close()


def write_breakdowns_db(rows):
    """Write breakdown rows to an indexed SQLite file (atomically via a temp file),
    then drop the legacy breakdowns.json. The web app reads this on demand so it
    never holds the full ~400k rows in RAM."""
    tmp = _BD_DB + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    col_defs = ", ".join(f'"{c}" TEXT' for c in _BD_COLS)
    col_names = ", ".join(f'"{c}"' for c in _BD_COLS)
    placeholders = ", ".join("?" * (len(_BD_COLS) + 2))
    con = sqlite3.connect(tmp)
    try:
        con.execute(f"CREATE TABLE breakdowns (mc_norm TEXT, _search TEXT, {col_defs})")
        ins = f"INSERT INTO breakdowns (mc_norm, _search, {col_names}) VALUES ({placeholders})"
        batch = []
        for r in rows:
            vals = ["" if r.get(c) is None else str(r.get(c)) for c in _BD_COLS]
            batch.append([bd_norm(r.get("MC_Code")), " ".join(vals).lower()] + vals)
            if len(batch) >= 2000:
                con.executemany(ins, batch)
                batch = []
        if batch:
            con.executemany(ins, batch)
        con.execute("CREATE INDEX idx_mc ON breakdowns(mc_norm)")
        # Expression index so the chat's exact error-code lookup
        # (WHERE UPPER("Error_Code")=?) doesn't scan all ~400k rows.
        con.execute('CREATE INDEX idx_err ON breakdowns(UPPER("Error_Code"))')
        con.commit()
    finally:
        con.close()
    # os.replace can raise PermissionError on Windows if a reader still holds the
    # target DB open; retry briefly so a transient lock doesn't abort the sync.
    import time as _time
    for _attempt in range(5):
        try:
            os.replace(tmp, _BD_DB)
            break
        except PermissionError:
            if _attempt == 4:
                # Clean up the orphaned temp DB before giving up (otherwise a
                # ~170MB .tmp lingers until the next sync removes it).
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            _time.sleep(0.3)
    legacy = os.path.join(MIRROR_DIR, "breakdowns.json")
    if os.path.exists(legacy):
        try:
            os.remove(legacy)
        except OSError:
            pass
    return len(rows)


def sync_all() -> dict:
    """Pull all configured tables into data/mirror/*.json. Returns sync meta.

    Read-only and out-of-band. Raises on connection/query failure (the caller
    surfaces the message); it can never modify the database.
    """
    os.makedirs(MIRROR_DIR, exist_ok=True)
    counts = {}
    custom_errors = {}
    conn = _connect()
    try:
        for name, sql in _PLANS.items():
            rows = _select(conn, sql)
            if name == "breakdowns":
                write_breakdowns_db(rows)   # SQLite (keeps the web app's RAM low)
            else:
                write_json_atomic(os.path.join(MIRROR_DIR, f"{name}.json"), rows, indent=None)
            counts[name] = len(rows)
            logger.info(f"Mirror synced: {name} = {len(rows)} rows")

        # Admin-defined custom sources (SELECT-only, row-capped). Each is isolated so
        # one bad query can't abort the whole sync — its error is recorded in _meta.
        try:
            from engines import custom_sources
            custom = custom_sources.load()
        except Exception as e:
            logger.warning(f"custom sources load failed: {e}")
            custom = {}
        for name, s in custom.items():
            if not s.get("enabled", True):
                continue
            try:
                rows = _select_capped(conn, s.get("sql", ""), custom_sources.MAX_ROWS)
                write_json_atomic(custom_sources.mirror_path(name), rows, indent=None)
                if rows:
                    custom_sources.resolve_auto(name, list(rows[0].keys()))
                counts[f"custom:{name}"] = len(rows)
                logger.info(f"Mirror synced custom: {name} = {len(rows)} rows")
            except Exception as e:
                custom_errors[name] = str(e)
                logger.warning(f"custom source sync failed [{name}]: {e}")
    finally:
        conn.close()

    meta = {"synced_at": time.strftime("%Y-%m-%d %H:%M:%S"), "counts": counts}
    if custom_errors:
        meta["custom_errors"] = custom_errors
    write_json_atomic(os.path.join(MIRROR_DIR, "_meta.json"), meta)

    # Drop the cached adapter so chat immediately reads the fresh mirror.
    try:
        from engines.data_sources import invalidate
        invalidate()
    except Exception as e:
        logger.warning("Data-source cache invalidation failed after sync — chat may "
                       "read the OLD mirror until restart: %s", e, exc_info=True)
    return meta


def sync_one_custom(name: str) -> int:
    """Pull ONE custom source into its mirror (used right after it's added, so the data
    appears without re-running the whole sync). Read-only SELECT, row-capped."""
    from engines import custom_sources
    s = custom_sources.load().get(name)
    if not s:
        raise ValueError("ไม่พบ source นี้")
    os.makedirs(MIRROR_DIR, exist_ok=True)
    conn = _connect()
    try:
        rows = _select_capped(conn, s.get("sql", ""), custom_sources.MAX_ROWS)
    finally:
        conn.close()
    write_json_atomic(custom_sources.mirror_path(name), rows, indent=None)
    if rows:                                 # auto-detect machine/error/browse from columns
        custom_sources.resolve_auto(name, list(rows[0].keys()))
    logger.info(f"Mirror synced custom (one): {name} = {len(rows)} rows")
    try:
        from engines.data_sources import invalidate
        invalidate()
    except Exception as e:
        logger.warning("Data-source cache invalidation failed after sync — chat may "
                       "read the OLD mirror until restart: %s", e, exc_info=True)
    return len(rows)


def friendly_error(e: Exception) -> str:
    """แปลง exception ตอน sync เป็นข้อความสั้นที่บอกว่า "ต้องไปเช็คอะไร" (โชว์ใน
    หน้า /sources ซึ่งเป็น admin-only) ครอบคลุมเคส deploy ที่เจอบ่อย; เคสอื่น
    โชว์ข้อความจริงแบบตัดสั้น — traceback เต็มอยู่ใน log เสมอ."""
    s = re.sub(r"\s+", " ", str(e)).strip()
    low = s.lower()
    if isinstance(e, ModuleNotFoundError):
        return "ยังไม่ได้ติดตั้ง pyodbc บนเครื่องที่รันแอป (pip install pyodbc)"
    if "data source name not found" in low or "im002" in low:
        drv = (config.get("sources.mssql", {}) or {}).get("driver", "")
        return (f"ไม่พบ ODBC driver '{drv}' บนเครื่องที่รันแอป — ติดตั้ง "
                "Microsoft ODBC Driver 17/18 for SQL Server หรือแก้ชื่อ driver ใน config")
    if "login failed" in low:
        return ("SQL Server ปฏิเสธ login — เช็ค username ใน config.json และรหัสผ่านใน "
                "MTNBOT_MSSQL_PASSWORD (.env) ของเครื่องที่รันแอป")
    if "permission was denied" in low:
        return f"login อ่านบางตารางไม่ได้ — ขอสิทธิ์ db_datareader/SELECT เพิ่ม ({s[:150]})"
    if ("network-related" in low or "named pipes provider" in low
            or "login timeout expired" in low or "tcp provider" in low):
        server = (config.get("sources.mssql", {}) or {}).get("server", "")
        return (f"เชื่อมต่อ SQL Server ไม่ได้ ({server}) — เช็คว่าเครื่อง DB เปิดอยู่ / "
                "VPN (WireGuard) ต่อติด / IP+firewall ถูกต้อง")
    return s[:250] or type(e).__name__


def get_meta() -> dict:
    """Last sync time + row counts (or empty if never synced)."""
    try:
        with open(os.path.join(MIRROR_DIR, "_meta.json"), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"synced_at": None, "counts": {}}
