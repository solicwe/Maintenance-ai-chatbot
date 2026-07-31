"""Data-source dashboard API (admin): read-only "show all columns" view for
verifying joins, plus the one path that refreshes the SQL mirror.

GET  /api/sources       — metadata (no source) or one server-paginated page
POST /api/sources/sync  — pull SQL Server into data/mirror/*.json (read-only SELECT)

The /sources Jinja page route stays in run_web.py.
"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from utils.logger import logger

router = APIRouter()

# ── Data Sources (admin) — read-only "show all columns" for verifying joins ──

_SOURCE_NAMES = ["machines", "bom", "parts", "parts_mc", "jyobihin", "pm_std", "repairs", "breakdowns"]


@router.get("/api/sources")
def sources_dump(source: str = "", offset: int = 0, limit: int = 100, q: str = ""):
    """Verification view (admin), SERVER-PAGINATED so it scales to any size.

    No `source` → metadata (provider / synced_at / true row counts).
    `?source=<name>&offset=&limit=&q=` → one page of that source's REAL rows
    (every row is reachable by paging; nothing is capped).
    """
    from engines.data_sources import get_source
    from engines import source_sync, custom_sources
    src = get_source()
    if not source:
        meta = source_sync.get_meta()
        counts = dict(meta.get("counts") or {n: src.dashboard_query(n, 0, 1)["total"] for n in _SOURCE_NAMES})
        # surface admin-defined custom sources in the dashboard's source picker too
        for c in custom_sources.list_with_counts():
            counts[f"custom:{c['name']}"] = c["rows"]
        return {"provider": getattr(src, "provider", "off"),
                "synced_at": meta.get("synced_at"),
                "counts": counts}

    if source.startswith("custom:"):     # browse a custom source's mirrored rows
        rows = custom_sources.read_mirror(source[len("custom:"):])
        if q:
            ql = q.strip().lower()
            # Match against row VALUES directly (short-circuits) instead of
            # json.dumps-ing every row to a string first.
            rows = [r for r in rows if any(ql in str(v).lower() for v in r.values())]
        total = len(rows)
        offset = max(0, int(offset)); limit = max(1, min(int(limit), 500))
        page = rows[offset:offset + limit]
        cols = []
        for r in page:
            for k in r.keys():
                if k not in cols:
                    cols.append(k)
        return {"source": source, "total": total, "columns": cols, "rows": page}

    data = src.dashboard_query(source, offset, limit, q)
    return {"source": source, "total": data["total"],
            "columns": data["columns"], "rows": data["rows"]}


@router.post("/api/sources/sync")
def sources_sync():
    """Pull SQL Server into the local mirror files (admin, read-only SELECT).

    This is the ONLY path that touches SQL Server. Chat keeps reading the previous
    mirror until this finishes; on any failure nothing in the DB is changed.
    """
    from engines import source_sync
    try:
        meta = source_sync.sync_all()
        return {"status": "success",
                "message": f"ซิงค์ข้อมูลเรียบร้อย: {meta.get('counts')}", **meta}
    except Exception as e:
        logger.error(f"Source sync failed: {e}", exc_info=True)
        # The /sources page prepends "ซิงค์ไม่สำเร็จ: " itself — detail carries the
        # actionable cause (admin-only endpoint, so surfacing it is fine).
        raise HTTPException(status_code=500, detail=source_sync.friendly_error(e))


# ── Custom admin-defined SQL sources (added from the /sources page) ──────────

class CustomSource(BaseModel):
    name: str = ""             # blank → derived from the table name
    sql: str
    match_by: str = "auto"     # auto (detect on sync) | machine | error | browse
    key_column: str = ""
    description: str = ""


@router.get("/api/sources/custom")
def list_custom_sources():
    from engines import custom_sources
    return {"sources": custom_sources.list_with_counts()}


@router.post("/api/sources/custom")
def add_custom_source(body: CustomSource):
    """Save a read-only SELECT as a custom source (validated SELECT-only). Run a sync
    afterwards (POST /api/sources/sync) to mirror it. Admin-only."""
    from engines import custom_sources
    try:
        return custom_sources.add(body.name, body.sql, body.match_by, body.key_column, body.description)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/api/sources/custom")
def delete_custom_source(name: str):
    from engines import custom_sources
    if not custom_sources.remove(name):
        raise HTTPException(status_code=404, detail="ไม่พบ source นี้")
    return {"status": "success"}


@router.post("/api/sources/custom/sync")
def sync_one_custom_source(name: str):
    """Pull just THIS custom source into its mirror (read-only SELECT). Called right
    after adding so the data shows up without re-running the full sync. Admin-only."""
    from engines import source_sync
    try:
        rows = source_sync.sync_one_custom(name)
        return {"status": "success", "name": name, "rows": rows}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"custom source sync failed [{name}]: {e}")
        raise HTTPException(status_code=500, detail=f"ดึงข้อมูลไม่สำเร็จ: {e}")
