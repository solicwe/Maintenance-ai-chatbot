"""Chat pipeline — the SSE streaming generator for POST /api/chat/stream.

Extracted from run_web.py: the route just validates + builds the generator.
event_stream() runs the whole pipeline (folder-browse shortcut, optional image
vision, agent retrieval, troubleshooting, Thai cleanup, source/page-image
selection, prompt assembly, token streaming) and yields SSE frames. Pure domain
logic — imports its collaborators from engines/agents/utils, never from run_web.
"""
import os
import re
import json
import time
import threading
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Optional

from prompts import append_grounding
from utils.logger import logger
from utils import metrics
from utils.patterns import ERROR_CODE_RX
from agents.maintenance_agent import run_agent
from engines import feedback_engine as fb_engine
from engines.llm_client import get_client, get_model, get_temperature, get_max_tokens, check_health
from engines.prompt_store import get_system_prompt
from engines.text_cleanup import _clean_thai, _filter_chinese
from engines.manual_images import (
    _extract_sources, _wants_image, _requested_page,
    _force_page_sources, _top_pages, _vision_filter_sources,
)


# ── Injectable LLM seam (dependency injection) ─────────────────────────
@dataclass(frozen=True)
class ChatLLM:
    """The chat pipeline's LLM dependencies, bundled so they can be INJECTED
    instead of reached for as module globals: the provider client factory, the
    model + sampling params, and the health probe.

    event_stream(..., llm=ChatLLM(...)) lets a caller or a test supply any
    backend with no global state. ChatLLM.default() binds to engines.llm_client
    via THIS module's names, so the existing monkeypatch-based tests (which patch
    chat_pipeline.get_client / check_health) keep working unchanged.
    """
    get_client: Callable[[], object]
    get_model: Callable[[], str]
    get_temperature: Callable[[], float]
    get_max_tokens: Callable[[], int]
    check_health: Callable[[], bool]

    @classmethod
    def default(cls) -> "ChatLLM":
        return cls(get_client, get_model, get_temperature, get_max_tokens, check_health)


@dataclass(frozen=True)
class ChatDeps:
    """ALL of the chat pipeline's stateful/backend collaborators, injected as one
    object so event_stream is a pure function of its dependencies — it reaches for
    NO module global. The LLM seam (ChatLLM) plus the context assembler, the
    feedback lookup, the internet-search source, and the system-prompt builder.

    ChatDeps.default() binds to THIS module's names, so the existing monkeypatch
    tests (which patch chat_pipeline.run_agent / fb_engine / get_client / …) keep
    working unchanged, while a test or an alternate caller can inject a complete
    fake with zero global state.
    """
    llm: ChatLLM
    run_agent: Callable
    feedback_guidance: Callable[[str], str]
    web_context: Callable[[str, str], str]
    system_prompt: Callable[[str], str]

    @classmethod
    def default(cls) -> "ChatDeps":
        from engines import web_search_engine
        return cls(
            llm=ChatLLM.default(),
            run_agent=run_agent,
            feedback_guidance=fb_engine.build_feedback_guidance,
            web_context=web_search_engine.web_context,
            system_prompt=get_system_prompt,
        )


# ── LLM concurrency bound ──────────────────────────────────────────────
# The web tier can queue hundreds of requests, but ONE local model server only
# serves a few generations in parallel before latency collapses. Bound the number
# that hit the model at once to that real capacity; the rest wait up to
# _LLM_WAIT_S, then get a "busy" response instead of piling onto the backend.
# Sized via MTNBOT_LLM_CONCURRENCY (default 3). This is the honest replacement for
# the 200-thread "scaling" fantasy — the bottleneck is the model, not the web tier.
def _llm_concurrency() -> int:
    try:
        return max(1, int(os.getenv("MTNBOT_LLM_CONCURRENCY", "3") or "3"))
    except ValueError:
        return 3


try:
    _LLM_WAIT_S = float(os.getenv("MTNBOT_LLM_WAIT_S", "30") or "30")
except ValueError:
    _LLM_WAIT_S = 30.0

_llm_semaphore = threading.BoundedSemaphore(_llm_concurrency())


@contextmanager
def _llm_slot(timeout=None):
    """Hold one of the bounded LLM generation slots for the duration of a call.

    Yields True if a slot was acquired within `timeout` (default _LLM_WAIT_S),
    or False if the backend is saturated — the caller then sheds the request
    rather than queueing more work onto an overloaded model server.
    """
    wait = _LLM_WAIT_S if timeout is None else timeout
    acquired = _llm_semaphore.acquire(timeout=wait)
    try:
        yield acquired
    finally:
        if acquired:
            _llm_semaphore.release()


# Cue phrases that mean "show me this controller's manual folder", not "answer a
# maintenance question". Kept specific so a normal manual question isn't hijacked.
_FOLDER_CUES = (
    "folder", "โฟลเดอร์", "ไฟล์คู่มือ", "คู่มือทั้งหมด", "เอกสารทั้งหมด",
    "มีคู่มืออะไร", "มีไฟล์อะไร", "รายการคู่มือ", "ขอคู่มือ", "ขอ manual",
    "ขอไฟล์", "เปิดคู่มือ", "ดูคู่มือทั้งหมด", "list manual", "manual folder",
)


# A request can target ONE category sub-folder (e.g. "ขอ electrical" → Electrical only).
# Generic "manual"/"คู่มือ" is intentionally NOT a category here — it means the whole
# folder. Aliases map to the REAL categories in _base.CATEGORIES (Manual: Troubleshooting/
# Electrical/Mechanical/Maintenance/Parameter · Knowledge: EIS/Best Practice). Diagram-type
# content is handled by the per-file Tag path ("ขอ Mechanism"), not a category folder.
_CATEGORY_ALIASES = (
    ("Troubleshooting", ("troubleshoot", "ทรับเบิ", "แก้ปัญหา", "วิเคราะห์ปัญหา")),
    ("Electrical", ("electrical", "diagram", "ไฟฟ้า", "วงจร", "schematic", "wiring", "ไดอะแกรม", "แผนภาพ")),
    ("Mechanical", ("mechanical", "เครื่องกล")),
    ("Maintenance", ("maintenance", "บำรุงรักษา", "ซ่อมบำรุง")),
    ("Parameter", ("parameter", "พารามิเตอร์", "param")),
    ("EIS", ("eis", "sop")),
    ("Best Practice", ("best practice", "แนวปฏิบัติ", "แนวทางปฏิบัติ")),
)
# NOTE: deliberately excludes "มี" — it's far too common ("parameter นี้มีค่าเท่าไหร่")
# and would hijack ordinary questions into the folder-browse path.
_REQUEST_VERBS = ("ขอ", "ดู", "เปิด", "อยากได้", "show", "list", "ส่ง")


def _requested_category(text: str):
    t = (text or "").lower()
    for cat, kws in _CATEGORY_ALIASES:
        if any(k in t for k in kws):
            return cat
    return None


def _is_folder_request(text: str) -> bool:
    t = (text or "").lower()
    if any(c in t for c in _FOLDER_CUES):
        return True
    # "ขอ diagram", "ดู troubleshooting" — a category word + a request verb.
    if _requested_category(text) and any(v in t for v in _REQUEST_VERBS):
        return True
    return False


def _folder_norm(s: str) -> str:
    """Normalize a model name / query for loose matching: fold controller→ctrl
    and drop spaces/punctuation, so "T control" matches model "T Controller"."""
    s = (s or "").lower().replace("controller", "ctrl").replace("control", "ctrl")
    return re.sub(r"[^a-z0-9+]", "", s)


def _manual_folder_payload(text, doc_type=None, brand=None, model=None):
    """Resolve a controller (from explicit scope or the text) and list its manual
    PDFs grouped by category. Returns {controller, model, count, items:[{file,
    category, pages}]} or None when nothing resolves / no files on disk."""
    from engines.document_processor import get_catalog
    groups = {}
    for e in get_catalog():
        key = (e.get("doc_type", ""), e.get("brand", ""), e.get("model", ""))
        groups.setdefault(key, []).append(e)

    target = None
    if doc_type and brand and model and (doc_type, brand, model) in groups:
        target = (doc_type, brand, model)
    else:
        nt = _folder_norm(text)
        best_len = 0
        for key in groups:
            nm = _folder_norm(key[2])
            if nm and nm in nt and len(nm) > best_len:
                best_len, target = len(nm), key
    if not target:
        return None

    cat_filter = _requested_category(text)  # alias-based (Thai synonyms) → canonical
    # Fallback: match a LITERAL category-folder name that exists for this controller,
    # so newly-added folders ("Manual"/"Knowledge"/any custom category) filter too —
    # not just the hard-coded alias set. Longest name first to avoid partial hits.
    if not cat_filter:
        tl = (text or "").lower()
        present = sorted({(e.get("category") or "") for e in groups[target]},
                         key=len, reverse=True)
        for c in present:
            # word-boundary match so "man" can't hit "Manual" and a category that is a
            # substring of the model name/another word doesn't filter by accident.
            if c and re.search(r"(?<![a-z0-9])" + re.escape(c.lower()) + r"(?![a-z0-9])", tl):
                cat_filter = c
                break
    items = []
    for e in groups[target]:
        fp = e.get("file_path", "")
        if not fp or not os.path.exists(fp):
            continue
        cat = e.get("category") or "อื่นๆ"
        if cat_filter and cat != cat_filter:
            continue
        items.append({"file": os.path.basename(fp), "category": cat,
                      "pages": e.get("pages", 0)})
    if not items:
        return None
    items.sort(key=lambda x: (x["category"], x["file"]))
    label = " / ".join(t for t in target if t)
    return {"controller": label, "doc_type": target[0], "brand": target[1],
            "model": target[2], "count": len(items),
            "category": cat_filter or "", "items": items}


# ── Tag request ("ขอ Mechanism") — คู่ขนานกับ folder request แต่ดึงตาม TAG ต่อไฟล์ ──
# ตอนนี้เปิดเฉพาะ tag "Mechanism" ก่อน (ตามสเปก) — tag อื่นเติมใน _TAG_ALIASES ภายหลังได้.
_TAG_ALIASES = (
    ("Mechanism", ("mechanism", "กลไก")),
)


def _requested_tag(text: str):
    t = (text or "").lower()
    for tag, kws in _TAG_ALIASES:
        if any(k in t for k in kws):
            return tag
    return None


def _is_tag_request(text: str) -> bool:
    # ต้องมีคำสั่ง (ขอ/ดู/…) นำหน้า เพื่อไม่ไปแย่งคำถามปกติ เช่น "mechanism คืออะไร"
    return bool(_requested_tag(text)) and any(v in (text or "").lower() for v in _REQUEST_VERBS)


def _tag_payload(text, tag, doc_type=None, brand=None, model=None):
    """ดึงไฟล์ที่ติด `tag` โดย scope ตาม controller ปัจจุบัน (จาก scope ชัดเจน หรือชื่อรุ่น
    ในข้อความ). คืน {controller, tag, count, items:[{file, category, pages}]} หรือ None."""
    from engines.document_processor import docs_by_tag, get_catalog
    b, m = brand, model
    if not (b and m):
        # เดา brand/model จากชื่อรุ่นที่โผล่ในข้อความ (เทียบแบบหลวมเหมือน folder request)
        nt = _folder_norm(text)
        best = 0
        for e in get_catalog():
            nm = _folder_norm(e.get("model", ""))
            if nm and nm in nt and len(nm) > best:
                best, b, m = len(nm), e.get("brand", ""), e.get("model", "")
    items = []
    for e in docs_by_tag(tag, b or "", m or ""):
        fp = e.get("file_path", "")
        if not fp or not os.path.exists(fp):
            continue
        items.append({"file": os.path.basename(fp),
                      "category": e.get("category") or e.get("kind") or "",
                      "pages": e.get("pages", 0)})
    if not items:
        return None
    items.sort(key=lambda x: (x["category"], x["file"]))
    label = " / ".join(s for s in (doc_type or "", b or "", m or "") if s) or (m or b or "")
    return {"controller": label, "doc_type": doc_type or "", "brand": b or "",
            "model": m or "", "tag": tag, "count": len(items), "items": items}


# Last controller a folder/page request resolved to, per session — so a follow-up
# that omits the controller (e.g. "ขอหน้า 2 diagram" with no manual selected) still
# works instead of replying "ไม่พบไฟล์". LRU-bounded; sid is a per-login uuid.
_FOLDER_CTRL: "OrderedDict[str, tuple]" = OrderedDict()
_FOLDER_CTRL_LOCK = threading.Lock()
_FOLDER_CTRL_MAX = 1024


def _remember_folder_controller(sid, triple):
    if not sid or not triple or not all(triple):
        return
    with _FOLDER_CTRL_LOCK:
        _FOLDER_CTRL[sid] = tuple(triple)
        _FOLDER_CTRL.move_to_end(sid)
        while len(_FOLDER_CTRL) > _FOLDER_CTRL_MAX:
            _FOLDER_CTRL.popitem(last=False)


def _recall_folder_controller(sid):
    with _FOLDER_CTRL_LOCK:
        t = _FOLDER_CTRL.get(sid)
        if t:
            _FOLDER_CTRL.move_to_end(sid)
        return t


def _generate_answer_frames(*, query, context, web_block, vision, req_style, req_image,
                            memory, deps, t_total_start):
    """Assemble the prompt, hold a bounded LLM slot, stream the answer, and yield
    the SSE frames (token* → done → [DONE]). Sheds with a 'busy' frame when the
    backend is saturated. Raises on transport/LLM errors so the caller emits the
    fallback frame. Extracted from event_stream so the generator stays a thin
    dispatcher over its branches."""
    system_prompt = deps.system_prompt(req_style)
    # Lessons from past user feedback on similar questions (empty if none).
    fb_guidance = deps.feedback_guidance(query)

    # What the vision model saw (empty when no image attached).
    vision_block = ""
    if vision and any(vision.get(k) for k in ("description", "equipment", "visible_text", "error_code", "error_message")):
        vision_block = (
            "=== Image Analysis ===\n"
            f"สิ่งที่เห็นในภาพ: {vision.get('description','')}\n"
            f"อุปกรณ์ที่คาดว่าเป็น: {vision.get('equipment','')}\n"
            f"ข้อความในภาพ: {vision.get('visible_text','')}\n\n"
        )

    user_question = query or "(ผู้ใช้แนบรูปภาพ ช่วยวิเคราะห์รูปและตอบคำถามที่เกี่ยวข้อง)"
    prompt = append_grounding(f"{fb_guidance}{vision_block}{web_block}Manual context:\n{context}\n\nUser question:\n{user_question}\n")

    msgs = [{"role": "system", "content": system_prompt}]
    msgs.extend(memory.get_chat_messages())  # last 2 pairs, prior answers head-truncated (curbs long-chat garble)
    # TEXT-only turn: an attached image was already folded into the prompt as
    # vision_block by the vision model; the text chat model never gets the raw
    # image_url (it cannot read images, and it would only bloat the request).
    msgs.append({"role": "user", "content": prompt})

    model = deps.llm.get_model()
    logger.log_api_call(model)
    t_llm = time.time()

    # Bound concurrent generations to the backend's real capacity; shed if saturated.
    full_text = []
    with _llm_slot() as slot:
        if not slot:
            logger.warning("LLM concurrency limit reached (%d) — shedding request", _llm_concurrency())
            metrics.record_chat("llm_down", error="llm busy: concurrency limit")
            busy = "ระบบกำลังประมวลผลคำขออื่นอยู่จำนวนมาก กรุณาลองใหม่อีกสักครู่ครับ"
            memory.add_message(query or "(แนบรูปภาพ)", busy, "error", image=req_image)
            yield f"data: {json.dumps({'type': 'error', 'content': busy}, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"
            return
        client = deps.llm.get_client()
        stream = client.chat.completions.create(
            model=model,
            temperature=deps.llm.get_temperature(),
            max_tokens=deps.llm.get_max_tokens(),
            messages=msgs,
            timeout=60.0,
            stream=True,
        )
        for chunk in stream:
            delta = chunk.choices[0].delta if chunk.choices else None
            if delta and delta.content:
                token = delta.content
                full_text.append(token)
                yield f"data: {json.dumps({'type': 'token', 'content': token}, ensure_ascii=False)}\n\n"

    response_text = _clean_thai(_filter_chinese("".join(full_text)))
    llm_ms = (time.time() - t_llm) * 1000
    total_ms = (time.time() - t_total_start) * 1000
    logger.log_response_time("/api/chat/stream", total_ms, llm_ms=f"{llm_ms:.0f}", model=model)
    metrics.record_chat("ok", latency_ms=total_ms)
    memory.add_message(query or "(แนบรูปภาพ)", response_text, "ai_response", image=req_image)
    yield f"data: {json.dumps({'type': 'done', 'timing': {'total_ms': round(total_ms), 'llm_ms': round(llm_ms)}}, ensure_ascii=False)}\n\n"
    yield "data: [DONE]\n\n"


def _tag_branch(query, req_image, req_doc_type, req_brand, req_model, sid, memory):
    """Tag request: "ขอ Mechanism [T control]" → list this controller's PDFs tagged
    Mechanism as click-to-open links (reuses the manual_folder SSE contract, so the
    UI renderer is shared). Checked BEFORE the folder branch; skipped on
    image/error-code turns. A generator: yields the SSE frames and RETURNS True when
    it handled the turn, False (no frames) when it isn't a tag request at all."""
    if not (query and not req_image and _is_tag_request(query)
            and not ERROR_CODE_RX.search(query)):
        return False
    _tag = _requested_tag(query)
    payload = _tag_payload(query, _tag, req_doc_type, req_brand, req_model)
    if not payload:
        _prev = _recall_folder_controller(sid)
        if _prev:
            payload = _tag_payload(query, _tag, *_prev)
    if payload and payload.get("items"):
        _remember_folder_controller(
            sid, (payload["doc_type"], payload["brand"], payload["model"]))
        header = (f"**{_tag} ของ {payload['controller']}** — "
                  f"{payload['count']} ไฟล์ (กดที่ไฟล์เพื่อเปิดอ่าน PDF ได้เลย)")
        memory.add_message(query, header, "manual_folder")
        yield ("data: " + json.dumps(
            {"type": "manual_folder", "content": header,
             "controller": payload["controller"], "items": payload["items"]},
            ensure_ascii=False) + "\n\n")
        yield "data: [DONE]\n\n"
        return True
    # ไม่พบไฟล์ tag นี้ → ตอบสั้น ไม่ตกไปที่ LLM (กัน reply ผูกกับ context เดิม)
    _scope = (req_model or req_brand or req_doc_type or "").strip()
    _msg = (f"ไม่พบไฟล์ tag {_tag}" + (f" ของ {_scope}" if _scope else "")
            + " ในระบบ — ลองตั้ง tag ให้ไฟล์ในหน้าจัดการเอกสารก่อนครับ")
    memory.add_message(query, _msg, "manual_folder")
    yield ("data: " + json.dumps(
        {"type": "manual_folder", "content": _msg, "items": []},
        ensure_ascii=False) + "\n\n")
    yield "data: [DONE]\n\n"
    return True


def _folder_branch(query, req_image, req_doc_type, req_brand, req_model, sid, memory):
    """Manual-folder request: "ขอ folder คู่มือ T control" → list that controller's
    PDFs (grouped by category) as click-to-open links, instead of running the normal
    RAG/answer pipeline. Skipped when the message carries an error code (that's a
    specific lookup, not a folder browse). Generator: yields SSE frames + RETURNS
    True when handled, False when it isn't a folder request."""
    if not (query and not req_image and _is_folder_request(query)
            and not ERROR_CODE_RX.search(query)):
        return False
    folder = _manual_folder_payload(query, req_doc_type, req_brand, req_model)
    # Follow-up that omits the controller (no manual selected, none in text) → reuse
    # the controller this session last resolved, so "ขอหน้า 2 diagram" keeps working.
    if not folder:
        _prev = _recall_folder_controller(sid)
        if _prev:
            folder = _manual_folder_payload(query, *_prev)
    if folder:
        _remember_folder_controller(
            sid, (folder["doc_type"], folder["brand"], folder["model"]))
    _fpage = _requested_page(query)
    if folder and folder.get("items") and _fpage:
        # "ขอ diagram หน้า 40" → show that PAGE IMAGE from the category's file(s).
        page_srcs = [{"file": it["file"], "page": _fpage,
                      "category": it.get("category", "")}
                     for it in folder["items"][:3]]
        _what = folder.get("category") or "คู่มือ"
        _hdr = f"📄 {_what} ของ {folder['controller']} — หน้า {_fpage}"
        memory.add_message(query, _hdr, "manual_search")
        yield ("data: " + json.dumps(
            {"type": "sources", "items": page_srcs}, ensure_ascii=False) + "\n\n")
        yield ("data: " + json.dumps(
            {"type": "manual_search", "content": _hdr}, ensure_ascii=False) + "\n\n")
        yield "data: [DONE]\n\n"
        return True
    if folder and folder.get("items"):
        _what = folder.get("category") or "คู่มือทั้งหมด"
        header = (f"**{_what} ของ {folder['controller']}** — "
                  f"{folder['count']} ไฟล์ (กดที่ไฟล์เพื่อเปิดอ่าน PDF ได้เลย)")
        memory.add_message(query, header, "manual_folder")
        yield ("data: " + json.dumps(
            {"type": "manual_folder", "content": header,
             "controller": folder["controller"], "items": folder["items"]},
            ensure_ascii=False) + "\n\n")
        yield "data: [DONE]\n\n"
        return True
    # Folder request but no files on disk → answer plainly. Do NOT fall through to
    # the LLM (it would tie the reply to the chat context, e.g. a prior code D0001).
    _cat = _requested_category(query) or "คู่มือ"
    _scope = (req_model or req_brand or req_doc_type or "").strip()
    _msg = ("ไม่พบไฟล์หมวด " + _cat + (f" ของ {_scope}" if _scope else "")
            + " ในระบบ — ลองเลือก Manual ด้านบน หรือเลือกหมวดอื่นครับ")
    memory.add_message(query, _msg, "manual_folder")
    yield ("data: " + json.dumps(
        {"type": "manual_folder", "content": _msg, "items": []},
        ensure_ascii=False) + "\n\n")
    yield "data: [DONE]\n\n"
    return True


def event_stream(*, query, req_doc_type, req_brand, req_model, req_equipment, req_image, req_style, sid, memory,
                 deps: "Optional[ChatDeps]" = None):
    # Injected dependencies; default to the real backends (see ChatDeps). The
    # pipeline reaches for no module global — everything comes through `deps`.
    deps = deps or ChatDeps.default()
    t_total_start = time.time()
    context = ""
    try:
        logger.log_user_query(query)

        # Tiny first-byte ping (zero-length SSE comment) so the response
        # starts streaming immediately. The UI shows its own typing-dots
        # animation in the empty bubble until the first real token arrives,
        # so we deliberately avoid sending any user-facing status text.
        yield ": ping\n\n"

        # Tag request: "ขอ Mechanism [T control]" → list this controller's PDFs
        # tagged Mechanism as click-to-open links (reuses the manual_folder SSE
        # contract, so the UI renderer is shared). Checked BEFORE the folder
        # branch; skipped on image/error-code turns.
        if query and not req_image and _is_tag_request(query) \
                and not ERROR_CODE_RX.search(query):
            _tag = _requested_tag(query)
            payload = _tag_payload(query, _tag, req_doc_type, req_brand, req_model)
            if not payload:
                _prev = _recall_folder_controller(sid)
                if _prev:
                    payload = _tag_payload(query, _tag, *_prev)
            if payload and payload.get("items"):
                _remember_folder_controller(
                    sid, (payload["doc_type"], payload["brand"], payload["model"]))
                header = (f"**{_tag} ของ {payload['controller']}** — "
                          f"{payload['count']} ไฟล์ (กดที่ไฟล์เพื่อเปิดอ่าน PDF ได้เลย)")
                memory.add_message(query, header, "manual_folder")
                yield ("data: " + json.dumps(
                    {"type": "manual_folder", "content": header,
                     "controller": payload["controller"], "items": payload["items"]},
                    ensure_ascii=False) + "\n\n")
                yield "data: [DONE]\n\n"
                return
            # ไม่พบไฟล์ tag นี้ → ตอบสั้น ไม่ตกไปที่ LLM (กัน reply ผูกกับ context เดิม)
            _scope = (req_model or req_brand or req_doc_type or "").strip()
            _msg = (f"ไม่พบไฟล์ tag {_tag}" + (f" ของ {_scope}" if _scope else "")
                    + " ในระบบ — ลองตั้ง tag ให้ไฟล์ในหน้าจัดการเอกสารก่อนครับ")
            memory.add_message(query, _msg, "manual_folder")
            yield ("data: " + json.dumps(
                {"type": "manual_folder", "content": _msg, "items": []},
                ensure_ascii=False) + "\n\n")
            yield "data: [DONE]\n\n"
            return

        # Manual-folder request: "ขอ folder คู่มือ T control" → list that
        # controller's PDFs (grouped by category) as click-to-open links,
        # instead of running the normal RAG/answer pipeline. Skipped when the
        # message carries an error code (that's a specific lookup, not a
        # folder browse).
        if query and not req_image and _is_folder_request(query) \
                and not ERROR_CODE_RX.search(query):
            folder = _manual_folder_payload(query, req_doc_type, req_brand, req_model)
            # Follow-up that omits the controller (no manual selected, none in
            # text) → reuse the controller this session last resolved, so
            # "ขอหน้า 2 diagram" keeps working after the first request.
            if not folder:
                _prev = _recall_folder_controller(sid)
                if _prev:
                    folder = _manual_folder_payload(query, *_prev)
            if folder:
                _remember_folder_controller(
                    sid, (folder["doc_type"], folder["brand"], folder["model"]))
            _fpage = _requested_page(query)
            if folder and folder.get("items") and _fpage:
                # "ขอ diagram หน้า 40" → show that PAGE IMAGE from the
                # category's file(s), not the clickable file list.
                page_srcs = [{"file": it["file"], "page": _fpage,
                              "category": it.get("category", "")}
                             for it in folder["items"][:3]]
                _what = folder.get("category") or "คู่มือ"
                _hdr = f"📄 {_what} ของ {folder['controller']} — หน้า {_fpage}"
                memory.add_message(query, _hdr, "manual_search")
                yield ("data: " + json.dumps(
                    {"type": "sources", "items": page_srcs},
                    ensure_ascii=False) + "\n\n")
                yield ("data: " + json.dumps(
                    {"type": "manual_search", "content": _hdr},
                    ensure_ascii=False) + "\n\n")
                yield "data: [DONE]\n\n"
                return
            if folder and folder.get("items"):
                _what = folder.get("category") or "คู่มือทั้งหมด"
                header = (f"**{_what} ของ {folder['controller']}** — "
                          f"{folder['count']} ไฟล์ (กดที่ไฟล์เพื่อเปิดอ่าน PDF ได้เลย)")
                memory.add_message(query, header, "manual_folder")
                yield ("data: " + json.dumps(
                    {"type": "manual_folder", "content": header,
                     "controller": folder["controller"], "items": folder["items"]},
                    ensure_ascii=False) + "\n\n")
                yield "data: [DONE]\n\n"
                return
            # Folder request but no files on disk → answer plainly. Do NOT fall
            # through to the LLM (it would tie the reply to the chat context,
            # e.g. a previously-discussed error code like D0001).
            _cat = _requested_category(query) or "คู่มือ"
            _scope = (req_model or req_brand or req_doc_type or "").strip()
            _msg = ("ไม่พบไฟล์หมวด " + _cat + (f" ของ {_scope}" if _scope else "")
                    + " ในระบบ — ลองเลือก Manual ด้านบน หรือเลือกหมวดอื่นครับ")
            memory.add_message(query, _msg, "manual_folder")
            yield ("data: " + json.dumps(
                {"type": "manual_folder", "content": _msg, "items": []},
                ensure_ascii=False) + "\n\n")
            yield "data: [DONE]\n\n"
            return

        # If an image was attached, analyze it (general vision) and use what
        # we see to ground the manual/error search. The raw image is also
        # sent to the model below so it can answer beyond the extracted text.
        vision = None
        search_text = query
        if req_image:
            try:
                import base64 as _b64
                _, _, _b64data = req_image.partition(",")
                img_bytes = _b64.b64decode(_b64data or req_image)
                from engines.ocr_engine import analyze_image
                vision = analyze_image(img_bytes)
                extra = " ".join(filter(None, [
                    vision.get("error_code", ""),
                    vision.get("equipment", ""),
                    vision.get("visible_text", ""),
                ]))
                search_text = (query + " " + extra).strip()
            except Exception as e:
                logger.warning(f"Image analysis failed: {e}")

        # `agent_errors` collects tags for any context source that RAISED (vs.
        # legitimately found nothing). A non-empty list means the answer is
        # degraded — surfaced to the user + ops below, never hidden behind the
        # healthy "no info" refusal.
        agent_errors: list = []
        result = deps.run_agent(
            search_text,
            doc_type=req_doc_type,
            brand=req_brand,
            model=req_model,
            equipment=req_equipment,
            session_id=sid,
            errors=agent_errors,
        ) if search_text.strip() else ""
        degraded = bool(agent_errors)

        # Troubleshooting flow — single event, not token streamed. Detect it
        # via the ACTIVE session (its guided questions are short and would
        # otherwise be swallowed by the no-info gate below) plus the final
        # "Root Cause" message emitted as the session closes.
        ts_active = False
        try:
            from engines.troubleshooting_engine import is_active as _ts_is_active
            ts_active = _ts_is_active(sid)
        except Exception:
            pass
        if result and (ts_active or ("Root Cause" in result and "===" not in result)):
            memory.add_message(query, result, "troubleshooting", image=req_image)
            yield f"data: {json.dumps({'type': 'troubleshooting', 'content': result}, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"
            return

        context = _clean_thai(result if result else "")   # strip PUA/garble from manual/error-db text BEFORE it reaches the model

        # Optional internet source (admin toggle in /settings). Best-effort —
        # returns "" when disabled or on any failure.
        web_block = ""
        try:
            web_block = deps.web_context(query or search_text, context)
        except Exception as e:
            # web_context already swallows an unreachable SearxNG (returns "") —
            # reaching here means an UNEXPECTED failure, so the answer is degraded.
            logger.error(f"Web context failed: {e}", exc_info=True)
            degraded = True

        # Dead-end with nothing to work with: no manual context, no image, no
        # internet result. Two DISTINCT cases that used to look identical to the
        # user and to ops:
        #   • degraded — a context source THREW, so we genuinely don't know
        #     (an outage). Tell the user it's a system hiccup + record it so the
        #     /api/health/detail error rate reflects the failure.
        #   • refusal — every source ran fine and simply found nothing (healthy).
        if len(context.strip()) < 30 and not req_image and not web_block:
            if degraded:
                msg = ("ระบบดึงข้อมูลบางส่วนขัดข้องชั่วคราว จึงยังไม่มีข้อมูลพอจะตอบได้ "
                       "กรุณาลองใหม่อีกครั้งครับ")
                memory.add_message(query, msg, "degraded")
                metrics.record_chat("degraded", error="context source failed: " + ",".join(agent_errors))
                yield f"data: {json.dumps({'type': 'degraded', 'content': msg}, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
                return
            msg = "ไม่พบข้อมูลในเอกสารที่อัปโหลด กรุณาตรวจสอบว่าได้ประมวลผลเอกสารแล้ว"
            memory.add_message(query, msg, "no_info")
            metrics.record_chat("refusal")
            yield f"data: {json.dumps({'type': 'no_info', 'content': msg}, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"
            return

        if not deps.llm.check_health():
            metrics.record_chat("llm_down", error="health check failed")
            if context and len(context.strip()) > 30:
                memory.add_message(query, context, "manual_search", image=req_image)
                yield f"data: {json.dumps({'type': 'manual_search', 'content': context}, ensure_ascii=False)}\n\n"
            else:
                yield f"data: {json.dumps({'type': 'error', 'content': 'LLM server ไม่พร้อมใช้งาน'}, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"
            return

        # Send the actually-retrieved manual pages so the chat shows their images
        # reliably (independent of whether the model cites them). ALWAYS emit
        # (even when empty) so the front-end treats this as the authoritative
        # reference list and does NOT fall back to scraping the model's text
        # (which could re-introduce wrong/appendix pages for codes with no
        # dedicated manual page).
        srcs = _extract_sources(context)
        # User asked to SEE something ("ขอรูป", "diagram", "หน้า N") — force the
        # relevant page image(s) in even if the relevance gate dropped them.
        # A numbered request → that exact page; otherwise → top retrieved pages.
        if _wants_image(query):
            req_page = _requested_page(query)
            forced = _force_page_sources(context, req_page) if req_page \
                else _top_pages(context)
            have = {(s["file"], s["page"]) for s in srcs}
            forced = [s for s in forced if (s["file"], s["page"]) not in have]
            srcs = forced + srcs
        # Optional vision pass: let the VLM confirm each page is relevant before
        # showing it (admin toggle images.vision_verify; off by default).
        srcs = _vision_filter_sources(srcs, query, context)
        yield f"data: {json.dumps({'type': 'sources', 'items': srcs}, ensure_ascii=False)}\n\n"

        # Generate + stream the answer (prompt assembly, bounded LLM slot, token
        # streaming). Extracted so this generator reads as a sequence of branches.
        yield from _generate_answer_frames(
            query=query, context=context, web_block=web_block, vision=vision,
            req_style=req_style, req_image=req_image, memory=memory, deps=deps,
            t_total_start=t_total_start)

    except Exception as e:
        logger.error(f"Stream API call failed: {e}")
        metrics.record_chat("error", error=str(e))
        if context and len(context.strip()) > 30:
            memory.add_message(query, context, "manual_search", image=req_image)
            yield f"data: {json.dumps({'type': 'manual_search', 'content': context}, ensure_ascii=False)}\n\n"
        else:
            yield f"data: {json.dumps({'type': 'error', 'content': 'LLM ไม่ตอบสนอง กรุณาลองใหม่อีกครั้ง'}, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"
