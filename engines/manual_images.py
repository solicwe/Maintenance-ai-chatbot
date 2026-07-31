"""Manual-page image selection + PDF page rendering — extracted from run_web.py.

Turns the assembled chat context (the "[Source: file.pdf, Page N]" citations the
engines emit) into the set of manual page-images to show, and renders/caches those
PDF pages to PNG. Pure domain logic (no FastAPI) — run_web's routes import from here.

Public API: the ``_``-prefixed selection/render helpers + caches (``_extract_sources``,
``_wants_image``, ``_top_pages``, ``_requested_page``, ``_force_page_sources``,
``_vision_filter_sources``, ``_find_manual_path``, ``_render_pdf_page_png``, the page
caches, …). The underscore is historical (these lived in run_web before the
extraction); this module is their OWNER, so chat_pipeline/tests import them from HERE.
run_web re-exports a subset only for its own routes' convenience (back-compat).
"""
import os
import re
import threading
from collections import OrderedDict

from config import config
from utils.logger import logger
from utils.patterns import ERROR_CODE_RX


# Pull the manual pages actually retrieved (filename + page + category) out of the
# assembled context, so the chat can render their page images RELIABLY — even when
# the model doesn't echo [Source: ...] citations in its answer.
_SRC_RX = re.compile(r"\[?\s*Source\s*:\s*([^,\]\n]+?\.pdf)\s*,\s*Page\s*:?\s*(\d+)([^\n\]]*)", re.I)
_REL_RX = re.compile(r"relevance:\s*([0-9.]+)", re.I)
# For an error-code query, a page that mentions this many+ distinct codes is an
# appendix "Error Message List" dump, not focused content about the asked code —
# keep it out of the IMAGE set (it still reaches the LLM as text).
_ERR_LIST_CODE_MAX = config.get("search.error_list_code_max", 5)

# Which retrieved pages become IMAGES. RAG page refs carry a "relevance: X"
# distance score (lower = better); we gate them so weak/coincidental matches
# don't render. For an ERROR-CODE query the manual is searched by the error's
# CONTENT (see maintenance_agent), which is high-precision — a tight bar keeps
# only the code's own + same-subsystem pages and drops appendix/index dumps.
# Semantic ("how do I…") queries get a looser bar for broader coverage. The
# error-DB / knowledge-graph page is written WITHOUT a relevance score and is
# always kept (it is the authoritative page for that code).
_ERR_IMG_THRESHOLD = config.get("search.error_image_threshold", 0.85)
_SEM_IMG_THRESHOLD = config.get("search.image_relevance_threshold", 1.1)


_CODE_HDR_RX = re.compile(r"=== (?:Error Database:|Knowledge Graph for)\s*([A-Za-z0-9-]+)", re.I)


def _resolve_max_refs(default: int = 10) -> int:
    """How many manual page images to show, from images.max_refs (0 = unlimited)."""
    try:
        n = int(config.get("images.max_refs", default))
    except (TypeError, ValueError):
        n = default
    return n if n > 0 else 999   # "ไม่จำกัด" — still bounded by the 80-ref scan cap


def _extract_sources(context: str, limit: int = None):
    context = context or ""
    if limit is None:
        limit = _resolve_max_refs()
    code_answered = ("=== Error Database:" in context) or ("=== Knowledge Graph for" in context)
    threshold = _ERR_IMG_THRESHOLD if code_answered else _SEM_IMG_THRESHOLD
    # Collect EVERY answered code (a question can mention more than one), so pages
    # documenting the 2nd/3rd code aren't dropped just because they lack the 1st.
    code_needles = []
    for cm in _CODE_HDR_RX.finditer(context):
        c = (cm.group(1) or "").upper().replace(" ", "")
        if c and c not in code_needles:
            code_needles.append(c)
    seen = set()
    out = []
    for _i, m in enumerate(_SRC_RX.finditer(context)):
        if _i >= 80:  # bound per-ref PDF reads; a real context has far fewer refs
            break
        tail = m.group(3) or ""
        f = os.path.basename(m.group(1).strip())  # normalize to basename (matches page-image route + dedup key)
        try:
            p = int(m.group(2))
        except ValueError:
            continue
        rel_m = _REL_RX.search(tail)

        if code_answered:
            # Decide from the page's ACTUAL full-page content (error-DB page
            # numbers are not always reliable — some are wrong/out of range).
            n_codes, page_codes = _page_code_info(f, p)
            # 1) Drop appendix "Error Message List" dumps (giant code tables). If a
            #    code lives ONLY in the list (no dedicated page, e.g. D0005), show
            #    no page image rather than the table.
            if n_codes >= _ERR_LIST_CODE_MAX:
                continue
            # 2) The page must document this code as an EXACT [A-Z]\d{4} token —
            #    not merely contain the digits as a substring of another word
            #    ("Line 1002" → "E1002"). Matches the fallback's token logic.
            #    Applies to EVERY ref incl. the error-DB page: a wrong/out-of-range
            #    error-DB page won't contain the code token and is dropped, while
            #    the real page (surfaced by the content search) is kept.
            if code_needles and not any(c in page_codes for c in code_needles):
                continue
            if rel_m:  # RAG page also gated by relevance distance
                try:
                    if float(rel_m.group(1)) > threshold:
                        continue
                except ValueError:
                    pass
        elif rel_m:  # semantic (non-code) query — gate by relevance only
            try:
                if float(rel_m.group(1)) > threshold:
                    continue
            except ValueError:
                pass

        cat_m = re.search(r"Category:\s*([^,\]\n]+)", tail, re.I)
        key = (f, p)
        if key in seen:
            continue
        seen.add(key)
        out.append({"file": f, "page": p, "category": cat_m.group(1).strip() if cat_m else ""})
        if len(out) >= limit:
            break

    # For an error-code query, show the WHOLE topic: include EVERY manual page
    # that documents the code as a real token — not only the relevance-retrieved
    # ones — so e.g. D0001 spanning several pages yields all of them. This scans
    # the referenced PDF(s) once (cached index), skips appendix "list dump" pages,
    # dedups against what RAG already found, and honors max_refs (0 = unlimited).
    # Runs whenever there's still room under the cap (not just when nothing was
    # found), which is what makes the page set complete.
    if code_answered and code_needles and len(out) < limit:
        pdfs = []
        for m in _SRC_RX.finditer(context):
            b = os.path.basename(m.group(1).strip())
            if b and b not in pdfs:
                pdfs.append(b)
        for pdf in pdfs:
            for needle in code_needles:
                for pg in _pdf_code_pages(pdf, needle):
                    if _pdf_page_code_count(pdf, pg) >= _ERR_LIST_CODE_MAX:
                        continue
                    key = (pdf, pg)
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append({"file": pdf, "page": pg, "category": ""})
                    if len(out) >= limit:
                        return out

    # Fallback for appendix-ONLY codes. Most controller error codes (the ~84%
    # 'table' codes, e.g. T/F-Controller D0003) are documented ONLY in the
    # appendix "Error Message List" — they have NO dedicated page, so both passes
    # above dropped every candidate as a "list dump" and the user gets NO image at
    # all. When nothing else was found, surface the appendix page(s) that actually
    # list the code: a crowded list page is still the manual page that documents
    # the code, and far better than a blank reference.
    if code_answered and code_needles and not out:
        pdfs = []
        for m in _SRC_RX.finditer(context):
            b = os.path.basename(m.group(1).strip())
            if b and b not in pdfs:
                pdfs.append(b)
        for pdf in pdfs:
            for needle in code_needles:
                for pg in _pdf_code_pages(pdf, needle):
                    key = (pdf, pg)
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append({"file": pdf, "page": pg, "category": ""})
                    if len(out) >= limit:
                        return out
    return out


# Optional second pass: have the VISION model confirm each candidate manual page
# actually answers the question before showing it. Off by default (adds a vision
# call per candidate); toggled by admins via /settings (images.vision_verify).
def _vision_filter_sources(srcs, query, context):
    """Keep only candidate page images the vision model confirms are relevant.

    Verifies EVERY candidate that will be shown (so nothing slips through
    unchecked). Prunes only on a confident NO. Never returns empty: if vision
    rejects every page it could judge (likely over-eager) or is unavailable, the
    original heuristic list is kept. Pages that can't be rendered are kept as-is.
    """
    if not config.get("images.vision_verify", False) or not srcs:
        return srcs
    try:
        from engines.ocr_engine import verify_page_relevant
        from engines.llm_client import get_vision_model
    except Exception:
        return srcs
    if not get_vision_model():   # no VLM configured → nothing to verify with
        return srcs

    # The error code being answered (if any) sharpens the relevance check.
    code = ""
    cm = _CODE_HDR_RX.search(context or "")
    if cm:
        code = (cm.group(1) or "").upper().replace(" ", "")

    import time as _time
    kept, rejected = [], 0
    vision_down = False
    for s in srcs:
        if vision_down:               # endpoint already proved unreachable → keep the rest unverified
            kept.append(s)
            continue
        path = _find_manual_path(s["file"])
        png = None
        if path:
            try:
                png = _render_pdf_page_png(path, s["page"])
            except Exception as e:
                logger.warning(f"vision-verify render failed {s['file']} p{s['page']}: {e}")
        if not png:
            kept.append(s)            # can't render → keep (don't hide on our error)
            continue
        t0 = _time.monotonic()
        verdict = verify_page_relevant(png, query, code)
        # A slow None means the vision endpoint is unreachable/timing out. Don't stall
        # the whole answer verifying every remaining page (the 'sources' event must reach
        # the browser fast) — trip a circuit-breaker and keep the rest as-is.
        if verdict is None and (_time.monotonic() - t0) > 5.0:
            vision_down = True
            logger.info("vision-verify endpoint slow/unreachable; skipping further checks for this answer")
            kept.append(s)
            continue
        if verdict is False:
            rejected += 1
            continue
        kept.append(s)                # True, or fast None → keep
    if not kept and rejected:         # vision rejected everything → fall back
        logger.info("vision-verify rejected all candidate pages; keeping heuristic result")
        return srcs
    return kept


# Explicit "give me page N" request: "ขอรูปหน้า 405", "หน้า 405", "page 405".
# The user asked for a page BY NUMBER, so we must honor it even when the
# relevance gate in _extract_sources would have dropped that page image.
_PAGE_REQ_RX = re.compile(r"(?:หน้า|page)\s*(?:ที่\s*)?(\d{1,4})", re.I)


def _requested_page(query: str):
    if not query:
        return None
    m = _PAGE_REQ_RX.search(query)
    if not m:
        return None
    try:
        n = int(m.group(1))
    except ValueError:
        return None
    return n if 1 <= n <= 5000 else None


def _force_page_sources(context: str, page: int, limit: int = 4):
    """Source refs in the assembled context pointing at the requested page — used
    to honor an explicit 'ขอรูปหน้า N' even when relevance gating drops it. Falls
    back to the most-cited manual when no ref names that exact page (the LLM
    described the page from its text but RAG tagged a different ref page)."""
    out, seen, files = [], set(), []
    for m in _SRC_RX.finditer(context or ""):
        f = os.path.basename(m.group(1).strip())
        if f and f not in files:
            files.append(f)
        try:
            if int(m.group(2)) != page:
                continue
        except ValueError:
            continue
        if (f, page) in seen:
            continue
        seen.add((f, page))
        cat_m = re.search(r"Category:\s*([^,\]\n]+)", m.group(3) or "", re.I)
        out.append({"file": f, "page": page,
                    "category": cat_m.group(1).strip() if cat_m else ""})
        if len(out) >= limit:
            break
    if not out and files:
        out.append({"file": files[0], "page": page, "category": ""})
    return out


# User explicitly wants to SEE something — "ขอรูป", "ภาพ", "diagram", "หน้า N".
# (Not the same as a folder browse: this shows page IMAGES inline.)
# Negative lookaheads exclude common false-friends that merely CONTAIN รูป/ภาพ but
# don't ask to see an image: ภาพรวม (overview), ภาพลักษณ์, ภาพยนตร์, ภาพพจน์,
# รูปแบบ (pattern/format), รูปทรง (shape), รูปธรรม. "รูปภาพ" (photo) still trips.
_IMG_WANT_RX = re.compile(
    r"(รูป(?!แบบ|ทรง|ธรรม)|ภาพ(?!รวม|ลักษณ์|ยนตร์|พจน์)|image|diagram|ไดอะแกรม|"
    r"แผนภาพ|วงจร|schematic|ดูหน้า|ขอหน้า)", re.I)


def _wants_image(query: str) -> bool:
    if not query:
        return False
    return bool(_IMG_WANT_RX.search(query)) or _requested_page(query) is not None


def _top_pages(context: str, limit: int = 2):
    """Best retrieved manual pages (by relevance, best first) — used when the user
    explicitly asks to SEE a page/diagram but the TIGHT error gate dropped
    everything. Still applies a LOOSE relevance ceiling (_SEM_IMG_THRESHOLD) so a
    genuinely-irrelevant page is never forced in just because the user said
    'ขอรูป' — that was the source of the bogus 'แปะรูปอื่นมาเสริม' images. The
    error-DB page (no relevance score, rel<0) is the most authoritative → ranks
    first and is never gated out."""
    cands, seen = [], set()
    for m in _SRC_RX.finditer(context or ""):
        f = os.path.basename(m.group(1).strip())
        try:
            p = int(m.group(2))
        except ValueError:
            continue
        if (f, p) in seen:
            continue
        seen.add((f, p))
        tail = m.group(3) or ""
        rel_m = _REL_RX.search(tail)
        try:
            rel = float(rel_m.group(1)) if rel_m else -1.0
        except ValueError:
            rel = -1.0
        # Loose ceiling: keep the authoritative error-DB page (rel<0) and pages
        # within the semantic bar; drop weak/coincidental matches that would
        # otherwise surface as wrong "supplementary" images.
        if rel >= 0 and rel > _SEM_IMG_THRESHOLD:
            continue
        cat_m = re.search(r"Category:\s*([^,\]\n]+)", tail, re.I)
        cands.append((rel, {"file": f, "page": p,
                            "category": cat_m.group(1).strip() if cat_m else ""}))
    cands.sort(key=lambda x: x[0])
    return [c[1] for c in cands[:limit]]

# ─── Manual Page Image (visual reference in chat) ─────────────────────
# Renders a single PDF page of a cited manual to PNG so the chat can show the
# actual page next to a "[Source: file, Page X]" citation. Cached in memory.

_PAGE_IMG_CACHE = OrderedDict()   # (basename, page) -> png bytes (LRU-evicted)
_PAGE_IMG_CACHE_MAX = 200
_page_img_lock = threading.Lock()


_MANUAL_PATH_CACHE = {}   # basename -> absolute path (memoize the manual/ tree walk)


def _find_manual_path(basename: str):
    """Locate a manual PDF by file name under the manuals directory (memoized).

    An os.walk of the whole manual/ tree on EVERY page-image request is wasteful;
    cache basename->path. A missing/deleted cached file falls back to a fresh walk
    (so deletes self-heal). Call _invalidate_manual_paths() after the tree changes.
    """
    base = os.path.basename(basename or "")
    if not base:
        return None
    cached = _MANUAL_PATH_CACHE.get(base)
    if cached and os.path.exists(cached):
        return cached
    manual_dir = config.get("manuals.manual_dir", "manual")
    matches = []
    for root, _dirs, files in os.walk(manual_dir):
        if base in files:
            matches.append(os.path.join(root, base))
    if not matches:
        return None
    # The page-image/QR/chat-source contract keys files by BASENAME, so a name
    # duplicated across controllers is inherently ambiguous. Upload/rename now
    # prevent new duplicates; for a pre-existing tree pick DETERMINISTICALLY
    # (sorted path — stable across restarts/FS order) and tell ops to rename.
    if len(matches) > 1:
        logger.warning("Duplicate manual filename %r found at %s — serving %s. "
                       "Rename the others so page references stay unambiguous.",
                       base, matches, sorted(matches)[0])
    p = sorted(matches)[0]
    with _pdf_cache_lock:
        _MANUAL_PATH_CACHE[base] = p
    return p


def _invalidate_manual_paths():
    """Drop the basename->path cache (call after manuals are added/removed)."""
    with _pdf_cache_lock:
        _MANUAL_PATH_CACHE.clear()


_PAGE_INFO_CACHE = {}    # (basename, page) -> (n_distinct_codes, frozenset_of_codes)
_pdf_cache_lock = threading.Lock()  # guards mutations of _PAGE_INFO_CACHE + _PDF_CODE_INDEX


def _page_code_info(file: str, page: int):
    """(distinct_error_code_count, set_of_codes) for a manual PDF page (cached).

    Used to decide what becomes an IMAGE for an error-code query:
    - high distinct-code count → an appendix "Error Message List" dump (a giant
      table), NOT a useful page image — even if the error DB points at it.
    - the code SET lets us require that a page documents the asked code as an
      EXACT [A-Z]\\d{4} token, so a page that merely contains the digits inside
      another word ("Line 1002" → "E1002") is not shown for that code.
    """
    base = os.path.basename(file or "")
    try:
        page = int(page)
    except (TypeError, ValueError):
        return (0, frozenset())
    key = (base, page)
    cached = _PAGE_INFO_CACHE.get(key)
    if cached is not None:
        return cached
    codes = frozenset()
    try:
        path = _find_manual_path(base)
        if path and os.path.exists(path):
            import fitz  # PyMuPDF
            doc = fitz.open(path)
            try:
                if 1 <= page <= doc.page_count:
                    txt = doc.load_page(page - 1).get_text().upper()
                    codes = frozenset(ERROR_CODE_RX.findall(txt))
            finally:
                doc.close()
    except Exception as e:
        logger.warning(f"page-code-info failed for {base} p{page}: {e}")
        codes = frozenset()
    info = (len(codes), codes)
    with _pdf_cache_lock:
        if len(_PAGE_INFO_CACHE) > 4000:
            _PAGE_INFO_CACHE.clear()
        _PAGE_INFO_CACHE[key] = info
    return info


# Per-PDF index from ONE full-text scan, cached for the process:
#   code_pages: {CODE: [page, ...]}  — locate a code's real page directly
#   page_codes: {page: n_distinct}   — appendix "list dump" detection per page
# Both come from the same scan, so the code-page fallback never re-opens the PDF.
_PDF_CODE_INDEX = {}    # basename -> {"code_pages": {...}, "page_codes": {...}}


def _pdf_index(file: str) -> dict:
    """Build (once) and return the per-PDF code/page index described above."""
    base = os.path.basename(file or "")
    idx = _PDF_CODE_INDEX.get(base)
    if idx is None:
        code_pages, page_codes = {}, {}
        try:
            path = _find_manual_path(base)
            if path and os.path.exists(path):
                import fitz  # PyMuPDF
                doc = fitz.open(path)
                try:
                    for i in range(doc.page_count):
                        txt = doc.load_page(i).get_text().upper()
                        codes = set(ERROR_CODE_RX.findall(txt))
                        page_codes[i + 1] = len(codes)
                        for c in codes:
                            code_pages.setdefault(c, []).append(i + 1)
                finally:
                    doc.close()
        except Exception as e:
            logger.warning(f"pdf code index failed for {base}: {e}")
        idx = {"code_pages": code_pages, "page_codes": page_codes}
        with _pdf_cache_lock:
            _PDF_CODE_INDEX[base] = idx
    return idx


def _pdf_code_pages(file: str, code: str):
    """Pages of a manual PDF whose text contains the error code (cached per PDF).

    Lets us locate a code's real page directly when the error-DB page number is
    wrong/out of range and the content search missed it.
    """
    code = (code or "").upper().replace(" ", "")
    return _pdf_index(file)["code_pages"].get(code, [])


def _pdf_page_code_count(file: str, page: int) -> int:
    """Distinct error-code count for one page, from the cached full-PDF scan."""
    try:
        page = int(page)
    except (TypeError, ValueError):
        return 0
    return _pdf_index(file)["page_codes"].get(page, 0)


def _render_pdf_page_png(path: str, page: int):
    """Render one PDF page to PNG bytes; None if the page is out of range.

    Blocking (PyMuPDF) — MUST be called via run_in_threadpool so it never runs
    on the async event loop and stalls every other concurrent request.
    """
    import fitz  # PyMuPDF
    doc = fitz.open(path)
    try:
        if page > doc.page_count:
            return None
        return doc.load_page(page - 1).get_pixmap(dpi=120).tobytes("png")
    finally:
        doc.close()
