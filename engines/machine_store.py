"""Machine hub store — the /machines page.

The machine LIST is the read-only SQL mirror of the factory MC list
(data/mirror/machines.json, synced from TB_Machine_List). Machines therefore
appear automatically and are never created/edited/deleted here — MC_Code is the
stable primary key (and the QR target). We only overlay the CONTROLLERS that a
user assigns to each machine (a controller = a chat scope doc_type/brand/model),
stored locally keyed by MC_Code in data/machines.json.

Only these mirror columns are surfaced (arranged for the hub UI):
  MC_Code · MC_Name · MC_Shop · MC_PM_Std_MC_Family   (+ MC_Maker for the chat scope)
"""

import os

from utils.atomic_io import read_json, write_json_atomic, FileLock
from utils.logger import logger

# Controller overlay (gitignored, hand-entered): { "<MC_Code>": [ {doc_type,brand,model} ] }
MACHINES_FILE = os.path.join("data", "machines.json")
# Read-only MC list synced from SQL.
MIRROR_MACHINES_FILE = os.path.join("data", "mirror", "machines.json")

# Cache the (deduped, mapped) MC list keyed by the mirror file's mtime so a 12k-row
# file is only re-scanned when a fresh sync rewrites it.
_mc_cache: dict = {"mtime": None, "rows": None, "index": None}


def _mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _map_row(r: dict) -> dict:
    return {
        "mc_code": str(r.get("MC_Code", "") or "").strip(),
        "name": str(r.get("MC_Name", "") or "").strip(),
        "shop": str(r.get("MC_Shop", "") or "").strip(),
        "family": str(r.get("MC_PM_Std_MC_Family", "") or "").strip(),
        "maker": str(r.get("MC_Maker", "") or "").strip(),
        # Facet fields (กรอง/สรุปตัวเลือกแบบ cascading บนหน้า /machines)
        "line": str(r.get("MC_Line", "") or "").strip(),
        "process": str(r.get("MC_Process", "") or "").strip(),
        "doc_code": str(r.get("MC_PM_Std_Doc_Code", "") or "").strip(),
        "rank": str(r.get("MC_Rank", "") or "").strip().upper(),
    }


# Fields the /machines filter bar can facet on (dropdown แบบ cascading + count).
FACET_FIELDS = ("shop", "line", "process", "family", "doc_code", "rank")


def _mc_list() -> list:
    """The MC list from the mirror — one row per MC_Code (first wins), sorted by code.
    Cached by the mirror file's mtime."""
    mt = _mtime(MIRROR_MACHINES_FILE)
    if _mc_cache["mtime"] == mt and _mc_cache["rows"] is not None:
        return _mc_cache["rows"]
    raw = read_json(MIRROR_MACHINES_FILE, default=[])
    rows = raw if isinstance(raw, list) else (raw.get("rows") or raw.get("data") or [])

    # The mirror carries one row per REVISION, so a machine (MC_Code) repeats. Keep
    # the highest MC_Rev per code → one entry per real machine, with current fields.
    def _rev(r) -> int:
        try:
            return int(str(r.get("MC_Rev", "") or "0").strip() or 0)
        except (ValueError, TypeError):
            return 0

    best: dict = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        code = str(r.get("MC_Code", "") or "").strip()
        if not code:
            continue
        if code not in best or _rev(r) > _rev(best[code]):
            best[code] = r
    out = sorted((_map_row(r) for r in best.values()), key=lambda m: m["mc_code"])
    _mc_cache.update(mtime=mt, rows=out, index={m["mc_code"]: m for m in out})
    return out


def _mc_index() -> dict:
    _mc_list()
    return _mc_cache["index"] or {}


# ── Controller overlay ────────────────────────────────────────────────────────

def _clean_controller(c) -> dict:
    if not isinstance(c, dict):
        return {}
    return {
        "doc_type": str(c.get("doc_type", "")).strip(),
        "brand": str(c.get("brand", "")).strip(),
        "model": str(c.get("model", "")).strip(),
    }


def _load_overlay() -> dict:
    """{ mc_code: [controllers] }. Migrates the legacy list-of-machines format
    (each {mc_code, controllers, …}) to the code-keyed map on read."""
    data = read_json(MACHINES_FILE, default={})
    if isinstance(data, dict):
        return data
    if isinstance(data, list):   # legacy shape → migrate in-memory
        out: dict = {}
        for m in data:
            if not isinstance(m, dict):
                continue
            code = str(m.get("mc_code", "")).strip()
            if code:
                out[code] = [_clean_controller(c) for c in (m.get("controllers") or [])]
        return out
    return {}


def _sanitize_controllers(controllers) -> list:
    out, seen = [], set()
    for c in (controllers or []):
        cc = _clean_controller(c)
        if not (cc["doc_type"] and cc["brand"] and cc["model"]):
            continue                      # drop half-specified
        sig = (cc["doc_type"], cc["brand"], cc["model"])
        if sig in seen:
            continue                      # drop duplicates
        seen.add(sig)
        out.append(cc)
    return out[:50]


# ── Public API ────────────────────────────────────────────────────────────────

def _filter_rows(rows: list, q: str = "", linked: str = "",
                 overlay: dict | None = None, **fields) -> list:
    """Shared filter for the list page, the facet counts, and the QR export:
    free-text q · exact match (case-insensitive) on any FACET_FIELDS kwarg
    (shop/line/process/family/doc_code/rank) · linked = '1' ผูกแล้ว / '0' ยังไม่ผูก."""
    ql = (q or "").strip().lower()
    if ql:
        rows = [m for m in rows if ql in m["mc_code"].lower() or ql in m["name"].lower()
                or ql in m["shop"].lower() or ql in m["family"].lower()
                or ql in m["line"].lower() or ql in m["process"].lower()
                or ql in m["doc_code"].lower()]
    for field, want in fields.items():
        w = str(want or "").strip().lower()
        if w and field in FACET_FIELDS:
            rows = [m for m in rows if m[field].lower() == w]
    if linked in ("1", "0"):
        overlay = _load_overlay() if overlay is None else overlay
        want_linked = linked == "1"
        rows = [m for m in rows if bool(overlay.get(m["mc_code"])) == want_linked]
    return rows


def list_mc(q: str = "", offset: int = 0, limit: int = 24, linked: str = "",
            shop: str = "", line: str = "", process: str = "",
            family: str = "", doc_code: str = "", rank: str = "") -> dict:
    """Server-paginated, searchable machine list from the mirror. Each row carries
    its controllers (so the table can toggle assignments inline without an extra
    fetch) + controller_count. Returns {items, total, offset, limit}."""
    overlay = _load_overlay()
    rows = _filter_rows(_mc_list(), q=q, linked=linked, overlay=overlay,
                        shop=shop, line=line, process=process,
                        family=family, doc_code=doc_code, rank=rank)
    total = len(rows)
    offset = max(0, int(offset))
    limit = min(max(1, int(limit)), 100)
    page = []
    for m in rows[offset:offset + limit]:
        item = dict(m)
        ctrls = overlay.get(m["mc_code"], [])
        item["controllers"] = ctrls
        item["controller_count"] = len(ctrls)
        page.append(item)
    return {"items": page, "total": total, "offset": offset, "limit": limit}


def shops() -> list:
    """Distinct shop names in the MC list (sorted) — the table's shop filter."""
    return sorted({m["shop"] for m in _mc_list() if m["shop"]})


def facets(q: str = "", linked: str = "", **sel) -> dict:
    """Dropdown options for the filter bar, แบบ cascading: ตัวเลือกของแต่ละ field
    คิดจากแถวที่ผ่านตัวกรอง "field อื่น ๆ" (ค่าของ field ตัวเองไม่บีบตัวเอง จึง
    สลับค่าได้เสมอ). คืน {field: [(value, count), ...]} เรียงตามจำนวนมาก→น้อย."""
    from collections import Counter
    base = _mc_list()
    overlay = _load_overlay() if linked in ("1", "0") else None
    out = {}
    for field in FACET_FIELDS:
        others = {k: v for k, v in sel.items() if k != field and k in FACET_FIELDS}
        rows = _filter_rows(base, q=q, linked=linked, overlay=overlay, **others)
        counts = Counter(m[field] for m in rows if m[field])
        out[field] = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:500]
    return out


def resolve_mcs(mcs=None, q: str = "", linked: str = "", cap: int = 300,
                shop: str = "", line: str = "", process: str = "",
                family: str = "", doc_code: str = "", rank: str = "") -> list:
    """Machines for the bulk QR export. Explicit `mcs` (in the given order, unknown
    codes dropped) wins over the field filters; the `linked` filter applies to BOTH
    paths so "เฉพาะที่ผูกแล้ว" works with a hand-ticked selection too. Capped."""
    idx = _mc_index()
    if mcs:
        rows = [idx[c.strip()] for c in mcs if c and c.strip() in idx]
        rows = _filter_rows(rows, linked=linked)
    else:
        rows = _filter_rows(_mc_list(), q=q, linked=linked, shop=shop, line=line,
                            process=process, family=family, doc_code=doc_code, rank=rank)
    return [dict(m) for m in rows[:max(1, int(cap))]]


def bulk_set_controllers(mcs, controllers, mode: str = "add") -> int:
    """Assign the SAME controllers to many machines in one locked write (the
    "ติ้กหลายเครื่องแล้วผูกทีเดียว" path). mode='add' merges into each machine's
    existing set; mode='replace' overwrites it. Unknown MC_Codes are skipped.
    Returns how many machines were updated."""
    idx = _mc_index()
    new = _sanitize_controllers(controllers)
    codes = [c.strip() for c in (mcs or []) if c and c.strip() in idx]
    if not codes:
        return 0
    updated = 0
    with FileLock(MACHINES_FILE):
        overlay = _load_overlay()
        for code in codes:
            merged = (overlay.get(code, []) + new) if mode == "add" else list(new)
            clean = _sanitize_controllers(merged)
            if clean:
                overlay[code] = clean
            else:
                overlay.pop(code, None)
            updated += 1
        write_json_atomic(MACHINES_FILE, overlay)
    logger.info(f"Bulk controllers ({mode}) for {updated} machines: {len(new)} controller(s)")
    return updated


def get_mc(mc_code: str):
    """One machine (mirror fields + its controllers), or None if the code is unknown."""
    code = (mc_code or "").strip()
    m = _mc_index().get(code)
    if not m:
        return None
    out = dict(m)
    out["controllers"] = _load_overlay().get(code, [])
    return out


def set_controllers(mc_code: str, controllers) -> dict:
    """Replace the controllers assigned to a machine (admin). The machine must exist
    in the mirror. Empty is allowed (a machine may have no scoped chat yet).
    Raises KeyError for an unknown MC_Code."""
    code = (mc_code or "").strip()
    if not code or code not in _mc_index():
        raise KeyError(code)
    clean = _sanitize_controllers(controllers)
    with FileLock(MACHINES_FILE):
        overlay = _load_overlay()
        if clean:
            overlay[code] = clean
        else:
            overlay.pop(code, None)       # no controllers → drop the entry entirely
        write_json_atomic(MACHINES_FILE, overlay)
    logger.info(f"Controllers set for {code}: {len(clean)}")
    return get_mc(code)
