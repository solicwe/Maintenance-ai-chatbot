"""error_table.context — answer-context builders (READ-only).

The real manual page for a code (found by scanning the PDF, since printed/RAG page
numbers are unreliable), live YA stock across stores, and the resolved error→parts
join. Used by the maintenance agent to assemble prompt context. Split out of `core`
so the write side (import/register/CRUD) and the read side (context) are separate
concerns. Depends only on _base + store (one-directional; no back-edge to core).
"""
import os
import re

from utils.logger import logger
from utils.patterns import ERROR_CODE_RX

from engines.error_table._base import T_SCOPE
from engines.error_table.store import load_part_ya


# ── Manual page lookup (find the REAL page of a code in the PDF) ───────
# error_table's Detail_PDF_Page is the manual's PRINTED page number, which is
# offset from the PDF's physical page; RAG-cited pages are also unreliable. The
# only reliable page is the one whose text literally contains the code — found by
# scanning the source PDF once (cached per process).
_PDF_CODE_INDEX: dict = {}  # basename -> {"code_pages": {CODE:[pages]}, "page_codes": {page:n}, "page_labels": {page:"3-20"}}

# A printed page label is a standalone chapter-page token in the page footer
# (Kawasaki style: "3-20", "1-43"). Anchored so a token EMBEDDED in a longer line
# (a table-of-contents row) doesn't count.
_PAGE_LABEL_RX = re.compile(r"^\s*(\d{1,2}-\d{1,3})\s*$")


def _page_label(text: str) -> str:
    """The PRINTED manual page number (e.g. '3-20') a technician sees on the page —
    the LAST standalone chapter-page token in the page text (the footer). Returns ''
    when none (so the caller falls back to the physical PDF page index)."""
    label = ""
    for line in (text or "").splitlines():
        m = _PAGE_LABEL_RX.match(line)
        if m:
            label = m.group(1)
    return label


def _find_manual_path(basename: str):
    """Delegates to the ONE shared resolver (memoized + duplicate-aware) in
    manual_images — two independent copies kept two caches that could diverge."""
    from engines.manual_images import _find_manual_path as _shared
    return _shared(basename)


def _pdf_index(basename: str) -> dict:
    idx = _PDF_CODE_INDEX.get(basename)
    if idx is None:
        code_pages: dict = {}
        page_codes: dict = {}
        page_labels: dict = {}
        try:
            path = _find_manual_path(basename)
            if path and os.path.exists(path):
                import fitz  # PyMuPDF
                doc = fitz.open(path)
                try:
                    for i in range(doc.page_count):
                        raw = doc.load_page(i).get_text()
                        txt = raw.upper()
                        codes = set(ERROR_CODE_RX.findall(txt))
                        page_codes[i + 1] = len(codes)
                        lbl = _page_label(raw)  # printed "3-20" footer (digits, so case-safe)
                        if lbl:
                            page_labels[i + 1] = lbl
                        for c in codes:
                            code_pages.setdefault(c, []).append(i + 1)
                finally:
                    doc.close()
        except Exception as e:
            logger.warning(f"pdf code index failed for {basename}: {e}")
        idx = {"code_pages": code_pages, "page_codes": page_codes, "page_labels": page_labels}
        _PDF_CODE_INDEX[basename] = idx
    return idx


def manual_pages_for_code(code: str, source: str, max_codes_per_page: int = 8) -> list:
    """Physical PDF page(s) whose text actually contains `code`, in `source`.

    Appendix "Error Message List" dumps (pages packed with many codes) are
    dropped so we point at the code's DETAIL page, not the giant index table.
    """
    if not code or not source:
        return []
    idx = _pdf_index(os.path.basename(source))
    pages = idx["code_pages"].get(str(code).upper().strip(), [])
    detail = [p for p in pages if idx["page_codes"].get(p, 0) < max_codes_per_page]
    if detail:
        return detail
    # All hits are dense appendix/index pages → return only the LEAST-dense one
    # (never a list of appendix pages, which is the wrong-page citation we avoid).
    return sorted(pages, key=lambda p: idx["page_codes"].get(p, 0))[:1]


def manual_reference_context(code: str, doc_type: str | None = None, brand: str | None = None, model: str | None = None) -> str:
    """Context block telling the LLM the REAL manual page for the code (found by
    searching the PDF), so it stops citing wrong RAG/printed page numbers."""
    from engines.error_engine import search_error
    e = search_error(code, doc_type or T_SCOPE["doc_type"], brand or T_SCOPE["brand"],
                     model or T_SCOPE["model"])
    if not e:
        return ""
    source = e.get("source")
    pages = manual_pages_for_code(code, source)
    if not pages:
        return ""
    # Cite the PRINTED page label the technician sees on the page ("3-20") when we
    # could read it from the footer; fall back to the physical PDF page otherwise.
    idx = _pdf_index(os.path.basename(source or ""))
    labels = [idx.get("page_labels", {}).get(p) for p in pages]
    labels = [x for x in labels if x]
    shown = ", ".join(labels) if labels else ", ".join(map(str, pages))
    return (f"=== Manual Reference for {code} ===\n"
            f"คู่มือ: {source} — หน้า {shown} "
            f"(หน้านี้คือหน้าที่มีรหัส {code} จริงในไฟล์ ใช้รูปหน้านี้ประกอบคำตอบ "
            f"และอย่าอ้างเลขหน้าอื่น)")


def ya_stock(ya: str) -> "dict | None":
    """Live stock for a YA across ALL stores: {name, total, locations:[{store,qty,loc}],
    machine_count}. Returns None if the YA isn't in MT_Part."""
    ya_n = (ya or "").strip().lower()
    if not ya_n:
        return None
    parts: list = []
    bom: list = []
    try:
        from engines.data_sources import get_source
        src = get_source()
        parts = getattr(src, "_m_parts", None) or []
        bom = getattr(src, "_m_bom", None) or []
    except Exception:
        return None
    matches = [r for r in parts if str(r.get("PART_NO", "")).strip().lower() == ya_n]
    if not matches:
        return None
    total = sum((r.get("LOGICAL_STOCK_QUANTITY") or 0) for r in matches)
    # Storage location is LOCKED to BOM's Part_Stock_Location — MT_Part.STOCK_LOCATION
    # is deliberately NOT used for the answer. One pass over the BOM gets both the
    # location and the machine list for this YA.
    psl = ""
    machines = set()
    for b in bom:
        if str(b.get("Part_YA", "")).strip().lower() != ya_n:
            continue
        if b.get("MC_Code"):
            machines.add(str(b.get("MC_Code", "")).strip())
        if not psl:
            v = str(b.get("Part_Stock_Location") or "").strip()
            if v:
                psl = v
    # List EVERY real storage location (one MT_Part row per bin), so a part split
    # across several warehouses shows them all + the qty in each. Fall back to the
    # BOM Part_Stock_Location only when a row has no MT_Part STOCK_LOCATION.
    locations = [{"store": r.get("BUSINESS_UNIT_STORE"), "qty": r.get("LOGICAL_STOCK_QUANTITY"),
                  "loc": (str(r.get("STOCK_LOCATION") or "").strip() or psl or "-")}
                 for r in matches if (r.get("LOGICAL_STOCK_QUANTITY") or 0)]
    return {"name": matches[0].get("PART_NAME"), "total": total,
            "locations": locations, "machine_count": len(machines)}


def resolve_error(code: str, doc_type: str | None = None, brand: str | None = None, model: str | None = None) -> "dict | None":
    """error code → {error info, manual source, parts:[{name, ya, in_stock, stock,
    location, machine_count}]} by joining error_db + part_ya_map + MT_Part/BOM.

    Defaults to the T Controller scope (this Excel). Parts with no YA mapped yet
    return ya="" / in_stock=None so the admin knows to fill the Part→YA page.
    """
    from engines.error_engine import search_error
    e = search_error(code, doc_type or T_SCOPE["doc_type"], brand or T_SCOPE["brand"],
                     model or T_SCOPE["model"])
    if not e:
        return None
    pmap = load_part_ya()
    parts = []
    for name in (e.get("replacement_parts") or []):
        ya = (pmap.get(name) or {}).get("ya", "")
        info = {"name": name, "ya": ya, "in_stock": None, "total": None,
                "locations": [], "machine_count": 0, "part_name": ""}
        if ya:
            st = ya_stock(ya)
            if st:
                info["part_name"] = st["name"]
                info["total"] = st["total"]
                info["in_stock"] = (st["total"] or 0) > 0
                info["locations"] = st["locations"]
                info["machine_count"] = st["machine_count"]
        parts.append(info)
    return {
        "code": code, "type": e.get("type"), "category": e.get("category"),
        "error_message": e.get("error_message"), "main_cause": e.get("main_cause"),
        "countermeasure": e.get("countermeasure"), "source": e.get("source"),
        "detail_page": e.get("detail_page"), "appendix_page": e.get("appendix_page"),
        "parts": parts,
    }


def format_parts_context(code: str, doc_type: str | None = None, brand: str | None = None, model: str | None = None) -> str:
    """A context block for the LLM prompt listing this code's replacement parts
    with live stock (or '' if the code has no replacement-parts data)."""
    r = resolve_error(code, doc_type, brand, model)
    if not r or not r.get("parts"):
        return ""
    def _n(x):
        try:
            x = float(x)
            return str(int(x)) if x == int(x) else str(x)
        except Exception:
            return str(x or 0)
    lines = [f"=== Spare Parts & Stock for {code} ==="]
    if r.get("category"):
        lines.append(f"Category: {r['category']}")
    for p in r["parts"]:
        name = p.get("name", "")
        ya = p.get("ya", "")
        if not ya:
            lines.append(f"- {name} → (ยังไม่ได้ระบุรหัส YA — เพิ่มในหน้า Part↔YA เพื่อเช็คสต็อก)")
        elif p.get("in_stock"):
            locs = p.get("locations") or []
            _CAP = 20  # list every bin (a part rarely sits in more than a handful)
            shown = "; ".join(f"{l.get('loc') or '-'} ({l.get('store')}: {_n(l.get('qty'))} ชิ้น)" for l in locs[:_CAP])
            more = f" +อีก {len(locs) - _CAP} คลัง" if len(locs) > _CAP else ""
            lines.append(f"- {name} → YA {ya} → มีในสต็อกรวม {_n(p.get('total'))} ชิ้น ใน {len(locs)} คลัง "
                         f"(ไล่ทุกคลัง): [{shown}{more}] · ใช้ในเครื่อง {p.get('machine_count', 0)} รายการ")
        else:
            lines.append(f"- {name} → YA {ya} → ไม่พบในสต็อก/หมด")
    return "\n".join(lines)
