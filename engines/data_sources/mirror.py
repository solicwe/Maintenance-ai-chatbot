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
import re
import json
import sqlite3

from utils.logger import logger
from engines.source_sync import _BD_DB, _BD_COLS, bd_norm

from engines.data_sources._base import _DASHBOARD_CAP
from engines.data_sources.local import LocalAdapter


_bd_code_idx_done = False


def _ensure_bd_code_index():
    """Best-effort, once per process: a breakdowns.db synced BEFORE idx_err existed
    lacks the expression index the error-code lookup uses — create it in place so
    an already-deployed DB gets fast lookups without waiting for a re-sync."""
    global _bd_code_idx_done
    if _bd_code_idx_done:
        return
    _bd_code_idx_done = True
    if not os.path.exists(_BD_DB):
        return
    try:
        con = sqlite3.connect(_BD_DB)
        try:
            con.execute('CREATE INDEX IF NOT EXISTS idx_err ON breakdowns(UPPER("Error_Code"))')
            con.commit()
        finally:
            con.close()
    except sqlite3.Error as e:
        logger.warning("breakdowns idx_err create failed (code lookups stay unindexed): %s", e)


class MirrorAdapter(LocalAdapter):
    """Reads the LOCAL mirror files written by engines/source_sync.py.

    The chat never touches SQL Server — only the out-of-band sync does (read-only
    SELECT → data/mirror/*.json). This adapter just reads those files:
      machines ← machines.json  (TB_Machine_List)
      parts    ← parts.json      (MT_Part — inventory, keyed by PART_NO)
      bom      ← bom.json        (TB_Q2_Spare_Part_List_By_Machine — MC_Code -> parts)
      repairs  ← repairs.json    (TB_Log_Record problem rows, by Log_MC_Code)
    Real join: machine MC_Code -> BOM parts -> Part_YA = MT_Part.PART_NO -> stock.
    Diagrams are inherited from LocalAdapter (data/diagrams/, empty until real
    diagram SVGs are added). Empty until the first sync — fails soft.
    """
    provider = "mssql"

    def __init__(self):
        super().__init__()  # seed diagrams + cache fields
        self._m_machines = _load_mirror("machines.json")
        self._m_parts = _load_mirror("parts.json")
        self._m_bom = _load_mirror("bom.json")
        self._m_parts_mc = _load_mirror("parts_mc.json")   # fallback BOM (MC_Code->PART_NO)
        self._m_jyobihin = _load_mirror("jyobihin.json")   # secondary parts/stock master
        self._m_repairs = _load_mirror("repairs.json")
        self._m_pm = _load_mirror("pm_std.json")           # PM standards (how to maintain)
        # Breakdowns live in SQLite (data/mirror/breakdowns.db), queried on demand —
        # never loaded into RAM (the table is ~400k rows).
        _ensure_bd_code_index()
        self._stock = None
        self._pm_idx = None
        # Lazy lookup indexes (built once) so per-chat parts queries are O(1)/O(k)
        # instead of scanning the full mirror lists (bom 8k, parts 16k, jyobihin 29k).
        self._bom_mc_idx = None       # MC_Code(lower) -> [bom rows]
        self._partsmc_mc_idx = None   # MC_Code(lower) -> [parts_mc rows]
        self._parts_norm_idx = None   # alnum(PART_NO|MODEL) -> detail row (parts→jyobihin, first wins)
        self._bom_norm_idx = None     # alnum(Part_YA|Part_Model) -> [bom rows]
        self._partsmc_norm_idx = None # alnum(PART_NO) -> [parts_mc rows]

    # machine()/_machine_index are inherited and work on these rows (MC_ID/MC_Code).
    def _machines(self):
        return self._m_machines

    def all_machines(self):
        return self._m_machines[:_DASHBOARD_CAP]

    def _stock_index(self):
        """PART_NO (lower) -> stock row, for joining BOM Part_YA to live stock.
        MT_Part is primary; TB_Jyobihin_Data fills PART_NOs MT_Part doesn't have
        (and carries EQUIVALENT_PART_NO). Both share the same column names."""
        if self._stock is not None:
            return self._stock
        with self._lock:
            if self._stock is None:
                # Build into a LOCAL dict, then publish — so a concurrent reader
                # never sees a half-populated self._stock.
                stock = {}
                for p in self._m_parts:            # MT_Part first (primary)
                    pn = str(p.get("PART_NO", "") or "").strip().lower()
                    if pn:
                        stock[pn] = p
                for p in self._m_jyobihin:         # Jyobihin fills the gaps only
                    pn = str(p.get("PART_NO", "") or "").strip().lower()
                    if pn and pn not in stock:
                        stock[pn] = p
                self._stock = stock
            return self._stock

    # ── Lookup indexes (built once) — turn per-chat O(n) list scans into O(1)/O(k) ──
    def _bom_by_mc(self):
        if self._bom_mc_idx is None:
            with self._lock:
                if self._bom_mc_idx is None:
                    idx = {}
                    for b in self._m_bom:
                        k = str(b.get("MC_Code", "") or "").strip().lower()
                        if k:
                            idx.setdefault(k, []).append(b)
                    self._bom_mc_idx = idx
        return self._bom_mc_idx

    def _partsmc_by_mc(self):
        if self._partsmc_mc_idx is None:
            with self._lock:
                if self._partsmc_mc_idx is None:
                    idx = {}
                    for pm in self._m_parts_mc:
                        k = str(pm.get("MC_Code", "") or "").strip().lower()
                        if k:
                            idx.setdefault(k, []).append(pm)
                    self._partsmc_mc_idx = idx
        return self._partsmc_mc_idx

    def _parts_norm_index(self):
        """alnum(PART_NO|MODEL) -> first detail row. MT_Part first then Jyobihin,
        first-match wins — identical priority to the old linear scan."""
        if self._parts_norm_idx is None:
            with self._lock:
                if self._parts_norm_idx is None:
                    idx = {}
                    for p in self._m_parts:
                        for k in (_alnum(p.get("PART_NO")), _alnum(p.get("MODEL"))):
                            if k:
                                idx.setdefault(k, p)
                    for p in self._m_jyobihin:
                        for k in (_alnum(p.get("PART_NO")), _alnum(p.get("MODEL"))):
                            if k:
                                idx.setdefault(k, p)
                    self._parts_norm_idx = idx
        return self._parts_norm_idx

    def _bom_norm_index(self):
        """alnum(Part_YA|Part_Model) -> [bom rows] in original order."""
        if self._bom_norm_idx is None:
            with self._lock:
                if self._bom_norm_idx is None:
                    idx = {}
                    for b in self._m_bom:
                        for k in {_alnum(b.get("Part_YA")), _alnum(b.get("Part_Model"))}:
                            if k:
                                idx.setdefault(k, []).append(b)
                    self._bom_norm_idx = idx
        return self._bom_norm_idx

    def _partsmc_norm_index(self):
        if self._partsmc_norm_idx is None:
            with self._lock:
                if self._partsmc_norm_idx is None:
                    idx = {}
                    for pm in self._m_parts_mc:
                        k = _alnum(pm.get("PART_NO"))
                        if k:
                            idx.setdefault(k, []).append(pm)
                    self._partsmc_norm_idx = idx
        return self._partsmc_norm_idx

    def parts_for(self, mc_id="", error_code="", model="", query=""):
        # Spare parts for THIS machine from the BOM, each enriched with live stock.
        key = (mc_id or "").strip().lower()
        if not key:
            return []
        stock = self._stock_index()
        out = []
        for b in self._bom_by_mc().get(key, []):
            ya = str(b.get("Part_YA", "") or "").strip()
            if not ya and not str(b.get("Part_Name", "") or "").strip():
                continue  # skip BOM rows with no part number AND no name (noise)
            mt = stock.get(ya.lower())
            out.append({
                "PART_NO": ya,
                "PART_NAME": b.get("Part_Name"),
                "MODEL": b.get("Part_Model"),
                "Part_Spec": b.get("Part_Spec"),
                "MC_Portion": b.get("MC_Portion"),
                "Maker": b.get("Maker"),
                "STOCK_LOCATION": b.get("Part_Stock_Location") or "",  # locked to Part_Stock_Location
                "LOGICAL_STOCK_QUANTITY": (mt.get("LOGICAL_STOCK_QUANTITY") if mt else None),
                "UNIT_CODE": (mt.get("UNIT_CODE") if mt else ""),
                "EQUIVALENT_PART_NO": (mt.get("EQUIVALENT_PART_NO") if mt else ""),
            })
            if len(out) >= 200:  # effectively "all parts" for any one machine
                break
        # Fallback: machine not in the Q2 BOM → use Parts_MC (MC_Code->PART_NO)
        # and pull the part details/stock from MT_Part.
        if not out:
            for pm in self._partsmc_by_mc().get(key, []):
                pn = str(pm.get("PART_NO", "") or "").strip()
                mt = stock.get(pn.lower())
                out.append({
                    "PART_NO": pn,
                    "PART_NAME": (mt.get("PART_NAME") if mt else ""),
                    "MODEL": (mt.get("MODEL") if mt else ""),
                    "STOCK_LOCATION": "",  # Parts_MC fallback has no Part_Stock_Location (locked field)
                    "LOGICAL_STOCK_QUANTITY": (mt.get("LOGICAL_STOCK_QUANTITY") if mt else None),
                    "UNIT_CODE": (mt.get("UNIT_CODE") if mt else ""),
                    "EQUIVALENT_PART_NO": (mt.get("EQUIVALENT_PART_NO") if mt else ""),
                })
                if len(out) >= 200:
                    break
        return out

    def parts_by_number(self, part_no):
        # Direct lookup by a part number the user typed (no machine context).
        # Matches EXACTLY (normalized) on PART_NO / MODEL in MT_Part + Jyobihin,
        # Part_YA / Part_Model in BOM, and PART_NO in Parts_MC. Exact (not
        # substring) so typing "50601" can't return a different, longer part like
        # "150601-7" — which would mislead a technician into the wrong spare.
        q = _alnum(part_no)
        if len(q) < 4:
            return None
        detail = self._parts_norm_index().get(q)   # parts→jyobihin, first-match wins
        machines, bom_hit = {}, None
        for b in self._bom_norm_index().get(q, []):
            if bom_hit is None:
                bom_hit = b
            mc = str(b.get("MC_Code", "") or "").strip()
            if mc:
                machines.setdefault(mc, b.get("MC_Name") or "")
        for pm in self._partsmc_norm_index().get(q, []):
            mc = str(pm.get("MC_Code", "") or "").strip()
            if mc:
                machines.setdefault(mc, "")
        if detail is None and bom_hit is None and not machines:
            return None
        return {
            "part_no": part_no,
            "name": (detail.get("PART_NAME") if detail else None) or (bom_hit.get("Part_Name") if bom_hit else ""),
            "model": (detail.get("MODEL") if detail else None) or (bom_hit.get("Part_Model") if bom_hit else ""),
            "stock": (detail.get("LOGICAL_STOCK_QUANTITY") if detail else None),
            "unit": (detail.get("UNIT_CODE") if detail else ""),
            "location": (bom_hit.get("Part_Stock_Location") if bom_hit else ""),  # locked to Part_Stock_Location
            "maker": (detail.get("MAKER_NAME") if detail else None) or (bom_hit.get("Maker") if bom_hit else ""),
            "equivalent": (detail.get("EQUIVALENT_PART_NO") if detail else ""),
            "machine_count": len(machines),
            "machines": [{"MC_Code": k, "MC_Name": v} for k, v in list(machines.items())[:30]],
        }

    def all_parts(self):
        return self._m_parts[:_DASHBOARD_CAP]

    def all_bom(self):
        return self._m_bom[:_DASHBOARD_CAP]

    def all_parts_mc(self):
        return self._m_parts_mc[:_DASHBOARD_CAP]

    def _pm_index(self):
        """PM_Doc_Code -> [PM standard rows]."""
        if self._pm_idx is not None:
            return self._pm_idx
        with self._lock:
            if self._pm_idx is None:
                idx = {}
                for r in self._m_pm:
                    dc = str(r.get("PM_Doc_Code", "") or "").strip().lower()
                    if dc:
                        idx.setdefault(dc, []).append(r)
                self._pm_idx = idx
            return self._pm_idx

    def pm_for(self, doc_code=""):
        dc = (doc_code or "").strip().lower()
        if not dc:
            return []
        return self._pm_index().get(dc, [])[:40]

    def all_pm_std(self):
        return self._m_pm[:_DASHBOARD_CAP]

    def repairs_for(self, mc_id="", error_code="", query=""):
        # TB_Log_Record problem rows for THIS machine (Log_MC_Code), newest first.
        # Normalize both sides (bd_norm strips spaces/dashes) so "A-0001",
        # "A - 0001", "a 0001" all match — same matching breakdowns_for uses.
        key = bd_norm(mc_id)
        if not key:
            return []
        out = []
        for r in self._m_repairs:
            mc = bd_norm(str(r.get("Log_MC_Code", "") or ""))
            if mc and (key == mc or key in mc or mc in key):
                out.append(r)
                if len(out) >= 15:   # rows are stored newest-first; the first 15 matches ARE the result
                    break
        return out

    def all_repairs(self):
        return self._m_repairs[:_DASHBOARD_CAP]

    def _bd_connect(self):
        """Read-only SQLite connection to the breakdowns DB (or None if not synced)."""
        if not os.path.exists(_BD_DB):
            return None
        try:
            return sqlite3.connect(f"file:{_BD_DB}?mode=ro", uri=True)
        except sqlite3.Error as e:
            logger.warning("breakdowns SQLite connect failed (treating as not-synced): %s", e, exc_info=True)
            return None

    def breakdowns_for(self, mc_id="", error_code="", query=""):
        # Newest 20 breakdown rows from SQLite (queried on demand — nothing in RAM).
        #   • machine given  → that machine's breakdowns (by normalized MC_Code)
        #   • else error code → breakdowns that mention the code (Error_Code column
        #     OR the code text in Job_Description / Error_Message) across machines,
        #     so asking "D0001" shows its past breakdown/fix history.
        key = bd_norm(mc_id)
        code = (error_code or "").strip().upper()
        if not key and not code:
            return []
        con = self._bd_connect()
        if con is None:
            return []
        try:
            sel = ", ".join(f'"{c}"' for c in _BD_COLS)
            if key:
                cur = con.execute(f"SELECT {sel} FROM breakdowns WHERE mc_norm=? LIMIT 20", (key,))
                cols = [d[0] for d in cur.description]
                return [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]
            # Error-code lookup in two steps. The old single OR query
            # (Error_Code=? OR Job_Description LIKE ? OR Error_Message LIKE ?)
            # forced a full ~400k-row scan on every chat question that carried a
            # code. Exact Error_Code hits come from idx_err; the substring scan
            # runs only for the remainder — and the exact hits (the rows a
            # technician actually wants first) now lead the result.
            cur = con.execute(
                f'SELECT rowid, {sel} FROM breakdowns WHERE UPPER("Error_Code")=? LIMIT 20',
                (code,))
            cols = [d[0] for d in cur.description][1:]
            exact = cur.fetchall()
            rows = [dict(zip(cols, r[1:], strict=False)) for r in exact]
            if len(rows) < 20:
                like = f"%{code}%"
                seen_ids = [r[0] for r in exact]
                not_in = f' AND rowid NOT IN ({",".join("?" * len(seen_ids))})' if seen_ids else ""
                cur = con.execute(
                    f'SELECT {sel} FROM breakdowns '
                    f'WHERE (UPPER("Job_Description") LIKE ? OR UPPER("Error_Message") LIKE ?)'
                    f'{not_in} LIMIT ?',
                    [like, like, *seen_ids, 20 - len(rows)])
                cols = [d[0] for d in cur.description]
                rows.extend(dict(zip(cols, r, strict=False)) for r in cur.fetchall())
            return rows
        except sqlite3.Error as e:
            logger.warning("breakdowns query failed (returning empty): %s", e, exc_info=True)
            return []
        finally:
            con.close()

    def all_rows(self, name):
        # Note: "breakdowns" is intentionally absent — it lives in SQLite and is
        # paged via dashboard_query (never materialized as a list in RAM).
        return {
            "machines": self._m_machines,
            "bom": self._m_bom,
            "parts": self._m_parts,
            "parts_mc": self._m_parts_mc,
            "jyobihin": self._m_jyobihin,
            "pm_std": self._m_pm,
            "repairs": self._m_repairs,
            "diagrams": self._diagrams,
        }.get(name, [])

    def dashboard_query(self, name, offset=0, limit=100, q=""):
        # Breakdowns: page straight from SQLite (count + LIMIT/OFFSET, optional
        # LIKE search) so the dashboard scales without loading rows into RAM.
        if name != "breakdowns":
            return super().dashboard_query(name, offset, limit, q)
        con = self._bd_connect()
        if con is None:
            return {"total": 0, "columns": [], "rows": []}
        try:
            offset = max(0, int(offset))
            limit = max(1, min(int(limit), 500))
            where, params = "", []
            if q:
                where = " WHERE _search LIKE ? ESCAPE '\\'"
                term = (q.strip().lower().replace("\\", "\\\\")
                        .replace("%", "\\%").replace("_", "\\_"))  # match wildcards literally
                params = ["%" + term + "%"]
            total = con.execute(f"SELECT COUNT(*) FROM breakdowns{where}", params).fetchone()[0]
            sel = ", ".join(f'"{c}"' for c in _BD_COLS)
            cur = con.execute(
                f"SELECT {sel} FROM breakdowns{where} ORDER BY rowid LIMIT ? OFFSET ?",
                params + [limit, offset])
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r, strict=False)) for r in cur.fetchall()]
            return {"total": total, "columns": cols, "rows": rows}
        except sqlite3.Error:
            return {"total": 0, "columns": [], "rows": []}
        finally:
            con.close()



def _alnum(s):
    """Alphanumerics only, lowercased — for exact (normalized) part-number matching.
    Ignores spaces/hyphens/dots so "50601-7" == "50601 - 7", but a full match is
    still required (so "50601" can't match the longer part "150601-7")."""
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())



def _load_mirror(name):
    path = os.path.join("data", "mirror", name)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception as e:
        logger.warning("mirror file '%s' unreadable — chat will see NO data from it "
                       "until re-sync: %s", name, e, exc_info=True)
        return []
