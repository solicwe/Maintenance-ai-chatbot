"""Pluggable maintenance data sources — machine list / parts inventory / repair history.

The chat reads ONLY through this adapter layer, never the production server
directly at answer time (see the multi-source plan). The base LocalAdapter uses
the REAL local data (machine list via mc_engine, breakdown history via SQLite)
and reads diagrams from data/diagrams/. The real MssqlAdapter (MirrorAdapter) —
read-only, nightly-mirrored from `machine list GW` / `MT_Part` / `Daliy report`
on SQL Server — drops in behind the SAME interface, selected by config
`sources.provider` ("mssql" | "local" | "off").

The interface is domain-oriented so the adapter, not the caller, owns the joins:

    machine(mc_id)                      -> dict | None
    parts_for(error_code, model, query) -> list[dict]   # parts + MT_Part stock
    repairs_for(mc_id, error_code, q)   -> list[dict]    # Daily-report + outcome
"""

import re
import time
import threading


from engines.data_sources._base import BaseAdapter, _DASHBOARD_CAP, _REAL_CACHE_TTL, _load_local, _real_breakdown, _real_machines



class LocalAdapter(BaseAdapter):
    """Local-file data adapter (provider 'local') — shared base for MirrorAdapter.

    Uses the REAL existing local data: the machine list (mc_engine, via
    _real_machines) and breakdown history (SQLite, via _real_breakdown). Parts
    and repairs return nothing here — a subclass (MirrorAdapter) supplies them
    from the SQL mirror. Diagrams are read from data/diagrams/diagrams.json
    (empty until real diagram SVGs are added). No fake/sample seed data.
    """
    provider = "local"

    def __init__(self):
        self._parts = []
        self._repairs = []
        self._diagrams = _load_local("diagrams.json")
        self._mc_cache = None
        self._mc_cache_at = 0.0
        self._mc_index = None
        # Guards lazy cache builds; the singleton adapter is shared across the
        # threadpool that serves concurrent chats.
        self._lock = threading.RLock()

    def _machines(self):
        """Real MC list (mc_engine), cached for _REAL_CACHE_TTL so a busy chat
        doesn't re-read the (thousands of rows) MC list on every query; MC-list
        edits show within the TTL, and invalidate() / a provider change drops the
        cache immediately.
        """
        now = time.time()
        if self._mc_cache is not None and (now - self._mc_cache_at) <= _REAL_CACHE_TTL:
            return self._mc_cache

        with self._lock:
            # Re-check after acquiring: another thread may have just refreshed it.
            now = time.time()
            if self._mc_cache is not None and (now - self._mc_cache_at) <= _REAL_CACHE_TTL:
                return self._mc_cache

            real = _real_machines()
            self._mc_cache = real
            self._mc_cache_at = now
            self._mc_index = None  # rebuild lazily for the new data
            return real

    def machine(self, mc_id):
        if not mc_id:
            return None
        machines = self._machines()
        key = str(mc_id).strip().lower()
        # Direct match: an exact id/code, or the machine name (real shape uses
        # MC_Code / MC_Name; legacy shape uses mc_id / name).
        # Pass 1 — EXACT id/code or EXACT name over ALL machines first, so an
        # exact match always wins over an earlier machine whose NAME merely
        # contains the key (e.g. 'RB-204' must not resolve to 'RB-2040 spare jig').
        for m in machines:
            ids = [str(m.get(k, "") or "").strip().lower() for k in ("mc_id", "MC_ID", "MC_Code")]
            names = [str(m.get(k, "") or "").strip().lower() for k in ("name", "MC_Name")]
            if key in ids or any(n and key == n for n in names):
                return m
        # Pass 2 — name substring, only after no exact match exists anywhere.
        for m in machines:
            names = [str(m.get(k, "") or "").strip().lower() for k in ("name", "MC_Name")]
            if any(n and key in n for n in names):
                return m
        # Free-text question ("W - 5450 คืออะไร"): match an id/code token, then
        # try a space-normalized contains (handles codes like "W - 5450").
        idx = self._machine_index(machines)
        for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-_/.]+", key):
            if tok in idx:
                return idx[tok]
        qn = re.sub(r"\s+", "", key)
        if len(qn) >= 4:
            for code, m in idx.items():
                cn = re.sub(r"\s+", "", code)
                if len(cn) >= 4 and cn in qn:
                    return m
        return None

    def _machine_index(self, machines):
        with self._lock:
            if self._mc_index is None:
                idx = {}
                for m in machines:
                    for k in ("mc_id", "MC_ID", "MC_Code"):
                        v = m.get(k)
                        if v:
                            idx[str(v).strip().lower()] = m
                self._mc_index = idx
            return self._mc_index

    def parts_for(self, mc_id="", error_code="", model="", query=""):
        # No local parts store in the base; a subclass (MirrorAdapter) supplies them.
        return []

    def repairs_for(self, mc_id="", error_code="", query=""):
        # No local repair store in the base; a subclass (MirrorAdapter) supplies them.
        return []

    def diagrams_for(self, error_code="", model="", query=""):
        code = (error_code or "").upper()
        mdl = (model or "").strip().lower()
        out = []
        for d in self._diagrams:
            codes = [c.upper() for c in d.get("error_codes", [])]
            if code and code in codes:
                out.append(d)
            elif mdl and not code and d.get("model", "").lower() == mdl:
                out.append(d)
        return out

    def all_machines(self):
        # Capped for the verification dashboard (real MC list can be thousands of
        # rows; the page is for spot-checking joins, not exhaustive browsing).
        return self._machines()[:_DASHBOARD_CAP]

    def all_parts(self):
        return list(self._parts)

    def all_repairs(self):
        # Real breakdown for the verification dashboard (capped).
        return _real_breakdown(200)

    def all_bom(self):
        return []

    def all_parts_mc(self):
        return []

    def pm_for(self, doc_code=""):
        return []

    def all_pm_std(self):
        return []

    def all_diagrams(self):
        return list(self._diagrams)

    def all_rows(self, name):
        return {
            "machines": self._machines(),
            "parts": self._parts,
            "repairs": self._repairs,
            "diagrams": self._diagrams,
        }.get(name, [])
