"""Chat image-reference selection — guards against forcing WRONG/supplementary
page images into the answer.

Two reported failure modes:
  1. Common Thai words that merely CONTAIN รูป/ภาพ ("ภาพรวม"=overview,
     "รูปแบบ"=pattern) wrongly trip _wants_image, which then forces page images
     onto a question that didn't ask to see anything.
  2. Once image-mode trips, _top_pages bypassed the relevance gate entirely and
     prepended up to 3 pages regardless of how weak the match was — the
     "เอารูปอื่นมาเสริม" (random supplementary images) the user observed.
"""
from engines import manual_images  # the image/source + cache helpers' real owner
from engines.text_cleanup import _filter_chinese  # CJK filter's real owner


# ── Bug A: _wants_image must not fire on false-friend words ──────────────
def test_wants_image_false_on_overview_word():
    # "ภาพรวม" = overview, NOT a request to see an image
    assert manual_images._wants_image("ขอภาพรวมระบบนี้หน่อย") is False


def test_wants_image_false_on_pattern_word():
    # "รูปแบบ" = pattern/format, NOT a request to see an image
    assert manual_images._wants_image("ปัญหานี้มีรูปแบบไหนบ้าง") is False


def test_wants_image_still_true_on_genuine_requests():
    assert manual_images._wants_image("ขอรูป D0001") is True
    assert manual_images._wants_image("ขอภาพ error นี้") is True
    assert manual_images._wants_image("ขอ diagram วงจร") is True
    assert manual_images._wants_image("ขอหน้า 405") is True
    # "รูปภาพ" (photo) is a real image word — must still trip
    assert manual_images._wants_image("มีรูปภาพประกอบไหม") is True


# ── Bug B: _top_pages must drop weak-relevance pages ─────────────────────
def test_top_pages_drops_weak_relevance():
    ctx = (
        "[Source: good.pdf, Page: 10, relevance: 0.50]\n"
        "[Source: weak.pdf, Page: 20, relevance: 1.50]\n"   # coincidental match
        "[Source: okay.pdf, Page: 30, relevance: 0.90]\n"
    )
    files = {p["file"] for p in manual_images._top_pages(ctx)}
    assert "good.pdf" in files
    assert "okay.pdf" in files
    assert "weak.pdf" not in files   # the bogus 'supplementary' image is gone


def test_top_pages_keeps_authoritative_errordb_page_first():
    # The error-DB page carries NO relevance score → most authoritative, ranks
    # first and is never gated out, even alongside weak RAG pages.
    ctx = (
        "[Source: errdb.pdf, Page: 5]\n"
        "[Source: weak.pdf, Page: 40, relevance: 1.50]\n"
    )
    pages = manual_images._top_pages(ctx)
    assert pages[0]["file"] == "errdb.pdf"
    assert all(p["file"] != "weak.pdf" for p in pages)


# ── Bug C: error-code image gate must require the EXACT code token ────────
# A page that only contains the digits as a substring of another word
# ("Conveyor Line 1002…" → flattened "LINE1002" contains "E1002") must NOT be
# shown for an E1002 query. Only a page that documents the code as a real
# [A-Z]\d{4} token counts. (The fallback path already used exact tokens; the
# primary gate used a loose substring — this asserts they now agree.)
def test_extract_sources_image_gate_requires_exact_code_token(tmp_path, monkeypatch):
    import fitz  # PyMuPDF (already a project dep)

    pdf = tmp_path / "ctrl.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "Conveyor Line 1002 inspection checklist")
    doc.new_page().insert_text((72, 72), "Error E1002 Servo overload. Cause: wiring.")
    doc.save(str(pdf))
    doc.close()

    monkeypatch.setattr(manual_images, "_find_manual_path",
                        lambda b: str(pdf) if b == "ctrl.pdf" else None)
    manual_images._PAGE_INFO_CACHE.clear()
    manual_images._PDF_CODE_INDEX.clear()

    ctx = (
        "=== Error Database: E1002 ===\n"
        "[Source: ctrl.pdf, Page: 1]\n"   # only 'Line 1002' — substring, NOT the code
        "[Source: ctrl.pdf, Page: 2]\n"   # real page documenting E1002
    )
    pages = {s["page"] for s in manual_images._extract_sources(ctx)}
    assert 2 in pages       # real code page kept
    assert 1 not in pages   # 'Line 1002' substring page must be dropped


# ── Bug D: _filter_chinese must not fabricate words ──────────────────────
# Cutting trailing Chinese left a dangling Thai preposition; the old code
# appended the literal word "Encoder" to it, producing nonsense Thai.
def test_filter_chinese_drops_chinese_without_injecting_words():
    out = _filter_chinese("ระบบเชื่อมต่อกับ 控制器")
    assert "控" not in out          # Chinese removed
    assert "Encoder" not in out         # must NOT invent a word


# ── Vision-verify pass (admin opt-in: images.vision_verify) ──────────────
def _enable_vision_verify(monkeypatch):
    import engines.llm_client as llm
    monkeypatch.setattr(llm, "get_vision_model", lambda: "vlm")
    orig_get = manual_images.config.get
    monkeypatch.setattr(manual_images.config, "get",
                        lambda k, d=None: True if k == "images.vision_verify" else orig_get(k, d))
    monkeypatch.setattr(manual_images, "_find_manual_path", lambda b: "/fake/" + b)
    # render returns the path bytes so the stubbed verifier can tell pages apart
    monkeypatch.setattr(manual_images, "_render_pdf_page_png", lambda path, page: path.encode())


def test_vision_verify_disabled_is_noop(monkeypatch):
    # Flag off → list returned untouched, no vision involved.
    orig = manual_images.config.get
    monkeypatch.setattr(manual_images.config, "get",
                        lambda k, d=None: False if k == "images.vision_verify" else orig(k, d))
    srcs = [{"file": "a.pdf", "page": 1, "category": ""}]
    assert manual_images._vision_filter_sources(srcs, "E1002 คืออะไร", "") is srcs


def test_vision_verify_prunes_rejected_pages(monkeypatch):
    _enable_vision_verify(monkeypatch)
    import engines.ocr_engine as ocr
    # keep a.pdf, reject b.pdf
    monkeypatch.setattr(ocr, "verify_page_relevant",
                        lambda png, q, code="": b"a.pdf" in png)
    srcs = [{"file": "a.pdf", "page": 1, "category": ""},
            {"file": "b.pdf", "page": 2, "category": ""}]
    out = manual_images._vision_filter_sources(srcs, "ขอข้อมูล", "=== Error Database: E1002 ===")
    files = {s["file"] for s in out}
    assert files == {"a.pdf"}


# ── Configurable image count (images.max_refs; 0 = unlimited) ────────────
def _force_max_refs(monkeypatch, value):
    orig = manual_images.config.get
    monkeypatch.setattr(manual_images.config, "get",
                        lambda k, d=None: value if k == "images.max_refs" else orig(k, d))


def test_extract_sources_respects_max_refs(monkeypatch):
    _force_max_refs(monkeypatch, 3)
    # semantic (non-code) context, refs with no relevance score → all eligible
    ctx = "".join(f"[Source: f{i}.pdf, Page: {i}]\n" for i in range(1, 9))  # 8 refs
    assert len(manual_images._extract_sources(ctx)) == 3


def test_extract_sources_unlimited_when_zero(monkeypatch):
    _force_max_refs(monkeypatch, 0)
    ctx = "".join(f"[Source: f{i}.pdf, Page: {i}]\n" for i in range(1, 21))  # 20 refs
    assert len(manual_images._extract_sources(ctx)) == 20


def test_extract_sources_gathers_ALL_code_pages_for_error(tmp_path, monkeypatch):
    # Error topic spans pages 1-3; page 4 is an appendix list dump. Even though
    # RAG/error-DB only referenced page 1, the chat must show the WHOLE topic
    # (pages 1,2,3) and exclude the appendix (page 4).
    import fitz
    _force_max_refs(monkeypatch, 10)
    pdf = tmp_path / "ctrl.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "D0001 Servo overload - cause and check")
    doc.new_page().insert_text((72, 72), "D0001 troubleshooting steps continued")
    doc.new_page().insert_text((72, 72), "D0001 wiring diagram reference")
    doc.new_page().insert_text((72, 72), "D0001 D0002 D0003 D0004 D0005 D0006 list")  # appendix (6 codes)
    doc.save(str(pdf))
    doc.close()
    monkeypatch.setattr(manual_images, "_find_manual_path", lambda b: str(pdf) if b == "ctrl.pdf" else None)
    manual_images._PAGE_INFO_CACHE.clear()
    manual_images._PDF_CODE_INDEX.clear()
    ctx = "=== Error Database: D0001 ===\nSource: ctrl.pdf, Page: 1\n"   # only page 1 retrieved
    pages = sorted(s["page"] for s in manual_images._extract_sources(ctx))
    assert pages == [1, 2, 3]   # complete topic, appendix page 4 dropped


def test_extract_sources_appendix_fallback_when_no_dedicated_page(tmp_path, monkeypatch):
    # A code documented ONLY in the appendix "Error Message List" (no dedicated
    # page) must still surface that appendix page — otherwise the user gets NO
    # image at all. This is the real-world D0003 / T-Controller case: its only
    # occurrence in the PDF is the crowded appendix list. The appendix-dump filter
    # still wins when a dedicated page exists (see the ALL-code-pages test above).
    import fitz
    _force_max_refs(monkeypatch, 10)
    pdf = tmp_path / "ctrl.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "introduction and safety notes")             # 1 - no code
    doc.new_page().insert_text((72, 72), "D0001 D0002 D0003 D0004 D0005 D0006 list")  # 2 - appendix (6 codes)
    doc.save(str(pdf))
    doc.close()
    monkeypatch.setattr(manual_images, "_find_manual_path", lambda b: str(pdf) if b == "ctrl.pdf" else None)
    manual_images._PAGE_INFO_CACHE.clear()
    manual_images._PDF_CODE_INDEX.clear()
    ctx = "=== Error Database: D0003 ===\nSource: ctrl.pdf, Page: 2\n"   # D0003 only on appendix p.2
    pages = [s["page"] for s in manual_images._extract_sources(ctx)]
    assert pages == [2]   # appendix page surfaced as fallback (was [] before the fix)


def test_high_cap_is_a_ceiling_not_a_target(tmp_path, monkeypatch):
    # max_refs set very high, but only 3 pages document the code. The result must
    # be exactly those 3 — NOT padded up to the cap with unrelated pages.
    import fitz
    _force_max_refs(monkeypatch, 50)
    pdf = tmp_path / "ctrl.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "D0001 cause and check")          # 1 - code
    doc.new_page().insert_text((72, 72), "D0001 troubleshooting steps")    # 2 - code
    doc.new_page().insert_text((72, 72), "D0001 wiring diagram")           # 3 - code
    doc.new_page().insert_text((72, 72), "general lubrication schedule")   # 4 - no code
    doc.new_page().insert_text((72, 72), "safety notes and warranty")      # 5 - no code
    doc.save(str(pdf))
    doc.close()
    monkeypatch.setattr(manual_images, "_find_manual_path", lambda b: str(pdf) if b == "ctrl.pdf" else None)
    manual_images._PAGE_INFO_CACHE.clear()
    manual_images._PDF_CODE_INDEX.clear()
    ctx = "=== Error Database: D0001 ===\nSource: ctrl.pdf, Page: 1\n"
    pages = sorted(s["page"] for s in manual_images._extract_sources(ctx))
    assert pages == [1, 2, 3]   # stops when real pages run out; unrelated 4,5 NOT added


def test_vision_verify_keeps_all_when_everything_rejected(monkeypatch):
    # Vision rejects every page (likely over-eager) → fall back to heuristic list.
    _enable_vision_verify(monkeypatch)
    import engines.ocr_engine as ocr
    monkeypatch.setattr(ocr, "verify_page_relevant", lambda png, q, code="": False)
    srcs = [{"file": "a.pdf", "page": 1, "category": ""},
            {"file": "b.pdf", "page": 2, "category": ""}]
    out = manual_images._vision_filter_sources(srcs, "q", "")
    assert out is srcs   # unchanged fallback
