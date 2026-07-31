"""Pluggable maintenance data sources — machine list / parts inventory / repair history.

The chat reads ONLY through this adapter layer, never the production server
directly at answer time (see the multi-source plan). The default is the SQL-mirror
MirrorAdapter (real data mirrored to data/mirror/*.json); a plain LocalAdapter
(mc_engine machine list + diagrams from data/diagrams/) and "off" are the other
options, selected by config `sources.provider` ("mssql" | "local" | "off").

The interface is domain-oriented so the adapter, not the caller, owns the joins:

    machine(mc_id)                      -> dict | None
    parts_for(error_code, model, query) -> list[dict]   # parts + MT_Part stock
    repairs_for(mc_id, error_code, q)   -> list[dict]    # Daily-report + outcome
"""

import os
import json

from utils.logger import logger



_LOCAL_DIR = os.path.join("data", "diagrams")

_REAL_CACHE_TTL = 60  # seconds — cache the real MC list so chat doesn't re-read it every query

_DASHBOARD_CAP = 1000000  # effectively "all rows" (dashboard loads one source at a time)



class BaseAdapter:
    """No-op adapter (provider 'off'): returns nothing for every source."""
    provider = "off"

    def machine(self, mc_id):
        return None

    def parts_for(self, mc_id="", error_code="", model="", query=""):
        return []

    def repairs_for(self, mc_id="", error_code="", query=""):
        return []

    def breakdowns_for(self, mc_id="", error_code="", query=""):
        return []

    def diagrams_for(self, error_code="", model="", query=""):
        return []

    def pm_for(self, doc_code=""):
        return []

    def parts_by_number(self, part_no):
        """Look up ONE part by its number (PART_NO / Part_YA / Part_Model) across
        the parts masters + BOM. Returns a composed dict or None if not found."""
        return None

    # Raw dumps for the read-only verification dashboards ("show all columns").
    def all_machines(self):
        return []

    def all_pm_std(self):
        return []

    def all_parts(self):
        return []

    def all_repairs(self):
        return []

    def all_bom(self):
        return []

    def all_parts_mc(self):
        return []

    def all_diagrams(self):
        return []

    def all_rows(self, name):
        """Full (uncapped) rows for one source by name — for the paginated dashboard."""
        return []

    def dashboard_query(self, name, offset=0, limit=100, q=""):
        """One page for the verification dashboard: {total, columns, rows}. Generic
        in-memory paging over all_rows; large SQLite-backed sources override this."""
        rows = self.all_rows(name)
        if q:
            ql = q.strip().lower()
            rows = [r for r in rows if ql in json.dumps(r, ensure_ascii=False, default=str).lower()]
        total = len(rows)
        offset = max(0, int(offset))
        limit = max(1, min(int(limit), 500))
        page = rows[offset:offset + limit]
        cols = []
        for r in page:
            for k in r.keys():
                if k not in cols:
                    cols.append(k)
        return {"total": total, "columns": cols, "rows": page}



def _load_local(name):
    path = os.path.join(_LOCAL_DIR, name)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception as e:
        logger.warning(f"Local source '{name}' not loaded: {e}")
        return []



def _real_machines():
    """Real MC list from the existing local store (data/mc_list.json)."""
    try:
        from engines import mc_engine
        return mc_engine.get_all(limit=100000).get("items", [])
    except Exception as e:
        logger.warning(f"Real MC list unavailable: {e}")
        return []



def _real_breakdown(limit=200):
    """Real breakdown history from the existing SQLite store (capped)."""
    try:
        from engines import breakdown_db
        return breakdown_db.get_all(limit=limit).get("items", [])
    except Exception as e:
        logger.warning(f"Real breakdown unavailable: {e}")
        return []
