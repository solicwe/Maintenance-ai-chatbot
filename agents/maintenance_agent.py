
import os
import re
import time
import threading
import concurrent.futures
from collections import OrderedDict
from engines.error_engine import search_error
from engines.graph_engine import search_graph
from engines.rag_engine import search_manual
from engines.troubleshooting_engine import detect_problem, start, next_step, is_active, cancel
from engines.breakdown_db import search_for_chat as search_breakdown
from config import config
from utils.logger import logger
from utils.exceptions import InvalidQueryError

# Multiple error code patterns for industrial equipment
ERROR_PATTERNS = [
    r'\b[A-Z]\d{4}\b',                    # Standard: E1082, D0001
    r'\bERR\d{1,4}\b',                     # PLC: ERR43, ERR101
    r'\bAL(?:M|ARM)?\d{2,4}\b',            # Alarm: AL001, ALM05
    r'\bFAULT\s?\d{1,4}\b',                # Fault: FAULT1234 (require the WORD; bare 'F123' collides with refrigerants/models — no F-codes in DB)
    r'\b\d{1,2}-\d{3}\b(?!-\d)',           # Numbered: 1-001 (lookahead skips phone-like 02-123-4567)
    # NOTE: no bare lettered-3-digit pattern — error_db has ZERO 3-digit codes, so
    # r'[A-Z]\d{3}' matched nothing real while flagging 'R410' (refrigerant) etc.
    # NOTE: deliberately NO bare-number pattern here. A bare 3-4 digit number in
    # typed text (e.g. "ทุก 1000 ชม", "เครื่อง 204") is almost never an error code
    # and the old r'\b[A-Z]?[0-9]{3,4}\b' fallback flagged those as codes, derailing
    # normal questions into the error-DB "not found" path.
]


# Words that let a user abandon an active guided-troubleshooting flow and ask
# something else, instead of being locked into answering its questions.
_TS_CANCEL_WORDS = ("ยกเลิก", "หยุด", "เลิก", "ไม่เอาแล้ว", "ออกจาก", "cancel", "stop", "exit")


def _is_cancel(user: str) -> bool:
    """True only when the message IS a cancel command, not merely contains one.

    Raw substring matching wrongly aborted the guided flow when a diagnostic
    ANSWER happened to contain a cancel token (e.g. 'Emergency stop is pressed'
    or Thai 'เครื่องไม่หยุด' while answering the engine's own E-Stop question).
    Require an exact match, or — for a short message — an ASCII cancel word as a
    whole token.
    """
    msg = re.sub(r"[\s.!?]+", " ", (user or "").strip().lower()).strip()
    if not msg:
        return False
    if msg in _TS_CANCEL_WORDS:
        return True
    words = msg.split()
    if len(words) <= 3:
        for w in _TS_CANCEL_WORDS:
            if w.isascii() and w in words:
                return True
    return False

# One shared worker pool for the per-request parallel searches, reused across
# requests (NOT created per call). This avoids churning threads on every chat
# and — crucially — lets breakdown_db's thread-local SQLite connections be
# reused instead of leaking a brand-new connection per request. Bounded so
# concurrent chats can't explode the thread/connection count.
#
# NOTE: this pool — not the LLM semaphore — is the app's REAL concurrency
# ceiling: each chat holds up to ~4 workers (graph/error, then breakdown+RAG),
# so 16 workers ≈ 4 fully-parallel chats; beyond that requests queue here.
# Tune via MTNBOT_AGENT_WORKERS when a plant has more simultaneous users.
def _agent_workers() -> int:
    try:
        return max(4, int(os.getenv("MTNBOT_AGENT_WORKERS", "16") or "16"))
    except ValueError:
        return 16


_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=_agent_workers(), thread_name_prefix="mtn-agent")

# Per-session lock so concurrent duplicate requests for the SAME session can't
# double-advance the guided troubleshooting flow (is_active → next_step/start).
# LRU-bounded: session_id is a fresh uuid per login, so an unbounded dict would
# slowly leak one Lock per login over the process lifetime.
_session_locks: "OrderedDict[str, threading.Lock]" = OrderedDict()
_session_locks_guard = threading.Lock()
_MAX_SESSION_LOCKS = 1024


def _session_lock(session_id):
    with _session_locks_guard:
        lk = _session_locks.get(session_id)
        if lk is None:
            lk = threading.Lock()
            _session_locks[session_id] = lk
            # Evict least-recently-used. Dropping a lock only matters if a request
            # for that exact session is in flight at eviction time — vanishingly
            # rare at this cap, and the guarded section is short.
            while len(_session_locks) > _MAX_SESSION_LOCKS:
                _session_locks.popitem(last=False)
        else:
            _session_locks.move_to_end(session_id)
        return lk


def _detect_error_code(text):
    """Detect error code from user text using multiple patterns"""
    for pat in ERROR_PATTERNS:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            code = m.group(0)
            return code.upper() if not code[0].isdigit() else code
    return None


# Cue words marking a vague FOLLOW-UP about the error code discussed just before
# (the user typed NO code this turn, e.g. "อะไหล่อะไรพัง", "เปลี่ยนตัวไหน",
# "มีสต็อกไหม", "สาเหตุ", "แก้ยังไง"). When one appears and the current message
# has no code, we inherit the last code from this session's history so the answer
# stays on-topic instead of asking "which error?".
_FOLLOWUP_CUES = (
    # spare parts / stock
    "อะไหล่", "อะไหร่", "ชิ้นส่วน", "พาร์ท", "สต็อก", "สต๊อก", "สตอก", "คงเหลือ",
    "มีของ", "เบิก", "ของเหลือ",
    # repair / cause / how-to
    "พัง", "เสีย", "ชำรุด", "ซ่อม", "เปลี่ยน", "สาเหตุ", "แก้", "วิธี",
    "ทำไง", "ทำยังไง", "ยังไง", "fix", "repair", "cause", "replace", "solve",
    # manual page / image
    "คู่มือ", "หน้าไหน", "หน้าคู่มือ", "รูป", "ภาพ", "manual", "page",
    # demonstratives referring back to the code
    "ตัวนี้", "อันนี้", "ตัวมัน", "อันไหน", "ตัวไหน", "มันคือ",
)

# A specific machine reference (RB-204, MC123, KF-12): if the follow-up names a
# machine it's about THAT machine, not the prior error, so don't inherit. The
# 2+ leading letters keep this from matching error codes (single letter + digits).
_MACHINE_TOKEN_RE = re.compile(r"\b[A-Za-z]{2,4}-?\d{2,5}\b")


def _is_followup(text):
    """True when the message looks like a bare follow-up about the prior code."""
    t = (text or "").strip().lower()
    if not t:
        return False
    if _MACHINE_TOKEN_RE.search(text or ""):
        return False  # names a specific machine → not a bare follow-up
    return any(cue in t for cue in _FOLLOWUP_CUES)


def _last_code_from_memory(session_id):
    """Most-recent error code mentioned earlier in this session (user or bot)."""
    try:
        from utils.conversation_memory import get_memory
        for msg in reversed(get_memory(session_id).snapshot()):
            for field in ("user", "bot"):
                c = _detect_error_code(msg.get(field) or "")
                if c:
                    return c
    except Exception as e:
        logger.warning(f"Last-code lookup from memory failed: {e}")
    return None


def _error_content_query(err, fallback="", code=""):
    """Build a high-precision manual-search query from an error DB entry.

    Searching the vector store by the bare code (e.g. "D0001") matches
    part-number-dense pages (spare-parts lists / indexes) that are NOT about the
    error. Searching by the error's documented text — Error message + Content +
    Main cause — reliably surfaces the code's OWN troubleshooting page and
    same-subsystem neighbours instead (measured: distance 0.59–0.83 vs the
    bare-code noise at 0.92–1.07).
    """
    ctx = err.get("context", "") if isinstance(err, dict) else ""
    if not ctx:
        return fallback
    flat = re.sub(r"\s+", " ", ctx).strip()
    parts = []
    # Accept common label variants (and Thai) so a slightly different heading
    # still yields a focused query instead of falling back to the noisy raw blob.
    m = re.search(r"(?:Error message|Alarm message|Message|Description|อาการ|ข้อความ)\s*:?\s*(.+?)(?:\s*Error processing|\s*Error reset|\s*Content|\s*Main cause|\s*Cause|\s*สาเหตุ|$)", flat, re.I)
    if m:
        parts.append(m.group(1).strip())
    m = re.search(r"(?:Content|Detail|รายละเอียด)\s*:?\s*(.+?)(?:\s*Main cause|\s*Cause|\s*Countermeasure|\s*การแก้|$)", flat, re.I)
    if m:
        parts.append(m.group(1).strip())
    m = re.search(r"(?:Main cause|Cause|สาเหตุ)\s*:?\s*(.+?)(?:\s*Countermeasure|\s*การแก้|$)", flat, re.I)
    if m:
        parts.append(m.group(1).strip())
    q = " ".join(p for p in parts if p).strip()
    # Thin "table" entry: no parseable labels, so `flat` is a raw MULTI-code line
    # dump (e.g. "E0903 -1019 Check sum error. E1000 -561 ADC channel error.
    # E1001 ..."). Using that whole blob as the query drags in neighbouring,
    # UNRELATED codes — the cause of irrelevant page images and weak answers for
    # the ~84% of codes that have only a table snippet. Isolate just THIS code's
    # own segment (up to the next code token) so the manual search stays on-topic.
    if not q and code:
        seg = re.search(re.escape(code) + r"\b(.*?)(?=\b[A-Za-z]\d{3,4}\b|$)", flat, re.I)
        if seg:
            cand = (code + " " + seg.group(1)).strip()
            if len(cand) >= 6:
                q = cand
    return (q or flat)[:500] or fallback


def run_agent(user, doc_type=None, brand=None, model=None, equipment=None, session_id="__default__", errors=None):
    """Assemble answer CONTEXT from all sources.

    `errors` (optional): a caller-supplied list. When a context source RAISES
    (as opposed to legitimately returning nothing), a short tag is appended so the
    caller can tell "a source failed" apart from "a source found nothing" — the
    chat pipeline uses this to show a 'degraded' message + metric instead of the
    healthy 'no info' refusal. Passing nothing keeps the old behaviour.
    """
    def _note_error(tag):
        if errors is not None:
            errors.append(tag)

    try:
        if not user or not user.strip():
            raise InvalidQueryError("Empty user query provided")

        t_start = time.time()
        logger.log_user_query(user)

        # Troubleshooting flow — serialize per session so concurrent duplicate
        # requests can't double-advance the same flow (is_active → next_step/start).
        with _session_lock(session_id):
            if is_active(session_id):
                # Let the user abandon the guided flow and ask something else.
                if _is_cancel(user):
                    cancel(session_id)
                    logger.info(f"Troubleshooting cancelled by user (session={session_id})")
                    # fall through to normal search below
                else:
                    try:
                        q = next_step(session_id, answer=user)
                        if q is None:
                            pass  # session expired, continue to normal search
                        else:
                            return q
                    except Exception as e:
                        logger.error(f"Error in troubleshooting flow: {e}")
                        return "เกิดข้อผิดพลาดในขั้นตอนวิเคราะห์ปัญหา กรุณาลองใหม่ครับ"

            problem = detect_problem(user)
            if problem:
                logger.info(f"Troubleshooting flow started for problem: {problem}")
                return start(problem, session_id)

        # Detect error code
        code = _detect_error_code(user)
        inherited_code = False
        if code:
            logger.info(f"Error code detected: {code}")
        elif _is_followup(user):
            # Vague follow-up (no code this turn) → reuse the code we were just
            # discussing so "อะไหล่อะไรพัง" answers about that code, not "which?".
            prev = _last_code_from_memory(session_id)
            if prev:
                code = prev
                inherited_code = True
                logger.info(f"Inherited error code from conversation context: {code}")

        context_parts = []
        code_found_in_scope = False
        err = None

        executor = _EXECUTOR  # shared, process-lifetime pool (see _EXECUTOR above)
        try:
            # ── Error-code lookups FIRST (fast, in-memory) ───────────────
            # We need the error's documented text BEFORE the manual search so we
            # can search the manual by the error's CONTENT (high precision)
            # rather than the bare code string, which matches part-number-dense
            # spare-parts/index pages — almost pure noise.
            if code:
                f_graph = executor.submit(search_graph, code, doc_type=doc_type, brand=brand, model=model)
                f_error = executor.submit(search_error, code, doc_type=doc_type, brand=brand, model=model)
                try:
                    graph = f_graph.result(timeout=5)
                    if graph:
                        context_parts.append(f"=== Knowledge Graph for {code} ===\n{graph}")
                        logger.info(f"Found graph result for code: {code}")
                        code_found_in_scope = True
                except Exception as e:
                    logger.error(f"Graph search failed for code {code}: {e}", exc_info=True)
                    _note_error("graph")

                try:
                    err = f_error.result(timeout=5)
                    if err:
                        err_text = f"=== Error Database: {code} ===\n"
                        if isinstance(err, dict):
                            err_text += f"Source: {err.get('source', 'N/A')}, Page: {err.get('page', 'N/A')}\n"
                            err_text += f"Context:\n{err.get('context', '')}"
                        else:
                            err_text += str(err)
                        context_parts.append(err_text)
                        logger.info(f"Found error database result for code: {code}")
                        code_found_in_scope = True
                except Exception as e:
                    logger.error(f"Error search failed for code {code}: {e}", exc_info=True)
                    _note_error("error_db")

                # If error code not found in scope. Skip this note for an
                # INHERITED code (the user didn't type it this turn — a "not
                # found" warning would be confusing and off-topic).
                if not code_found_in_scope and doc_type and not inherited_code:
                    scope_label = f"{doc_type}/{brand}/{model}" if brand else doc_type
                    context_parts.append(
                        f"=== NOTE ===\nError code {code} was NOT found in the {scope_label} database. "
                        f"This code may not exist for this equipment type. "
                        f"Please inform the user that this error code is not in the current manual scope."
                    )

                # Thin entry: the DB holds only a brief one-line "table" summary for
                # this code (no full troubleshooting page / countermeasure). ~84% of
                # codes are table-only — which is why answers for codes other than the
                # few well-documented ones look weak. Tell the model to answer with
                # what's available and be honest about the gap rather than inventing a
                # fix that isn't in the documents.
                if isinstance(err, dict) and err.get("detail_level") == "table":
                    context_parts.append(
                        "=== NOTE ===\n"
                        f"ฐานข้อมูลมีข้อมูลของรหัส {code} แบบย่อ (สรุปสั้น ๆ) เท่านั้น "
                        "ยังไม่มีหน้าวิธีแก้ไขแบบเต็มในระบบ — ให้ตอบเท่าที่มีข้อมูลจริงจากคู่มือ/บริบทด้านบน "
                        "และแจ้งผู้ใช้ตามตรงว่าข้อมูลของรหัสนี้ในระบบมีจำกัด อย่าเดาหรือแต่งวิธีแก้ที่ไม่มีในเอกสาร"
                    )

                # Real manual page (found by searching the PDF for the code) +
                # spare parts with LIVE stock (replacement parts → Part↔YA → MT_Part/BOM).
                try:
                    from engines.error_table import manual_reference_context, format_parts_context
                    _mr = manual_reference_context(code, doc_type, brand, model)
                    if _mr:
                        context_parts.append(_mr)
                    _pc = format_parts_context(code, doc_type, brand, model)
                    if _pc:
                        context_parts.append(_pc)
                except Exception as e:
                    logger.error(f"Parts/manual context failed for {code}: {e}", exc_info=True)
                    _note_error("parts_manual")

            # ── Decide the manual-search query ───────────────────────────
            if code and err:
                # Search by the error's documented content (message + cause) so
                # the surfaced page images are the error's own + same-subsystem
                # troubleshooting pages, not coincidental part-number matches.
                # Tolerate a non-dict err (defensive) by wrapping it as context.
                err_ctx = err if isinstance(err, dict) else {"context": str(err)}
                rag_query = _error_content_query(err_ctx, fallback=user, code=code)
            elif code and not code_found_in_scope:
                # Unknown code: bare-code RAG is noise. Search only the user's
                # extra words (if any); otherwise skip the manual search.
                stripped = re.sub(re.escape(code), "", user, flags=re.IGNORECASE).strip()
                rag_query = stripped if len(stripped) >= 4 else None
            else:
                rag_query = user

            # ── Breakdown + RAG (slower, I/O bound) in parallel ──────────
            # When the SQL mirror is the data source, repair history comes from
            # the Daily Report (via cross-reference below), so skip the old
            # local breakdown search.
            use_local_breakdown = config.get("sources.provider", "mssql") != "mssql"
            f_breakdown = executor.submit(search_breakdown, user, equipment or "") if use_local_breakdown else None
            f_rag = executor.submit(search_manual, rag_query, doc_type, brand, model) if rag_query else None

            try:
                breakdown_context = f_breakdown.result(timeout=10) if f_breakdown else ""
                if breakdown_context:
                    context_parts.append(breakdown_context)
                    logger.info(f"Breakdown history found for query: {user}")
            except Exception as e:
                logger.error(f"Breakdown search failed: {e}", exc_info=True)
                _note_error("breakdown")

            try:
                manual_context = f_rag.result(timeout=30) if f_rag else ""
                if manual_context and len(manual_context.strip()) > 20:
                    context_parts.append(f"=== Manual Search Results ===\n{manual_context}")
                    logger.info(f"Manual search completed [filter: {doc_type}/{brand}/{model}] query={rag_query!r}")
            except Exception as e:
                logger.error(f"Manual search failed: {e}", exc_info=True)
                _note_error("rag")
        finally:
            # Shared pool — deliberately NOT shut down per request, so its worker
            # threads (and their reused thread-local SQLite connections) persist
            # instead of leaking a new thread+connection on every chat.
            pass

        t_search = time.time() - t_start
        logger.info(f"All searches completed in {t_search:.2f}s ({len(context_parts)} sources found)")

        # Cross-reference the structured sources (machine list / parts inventory /
        # repair history) so the answer can also say which part caused the error,
        # whether the spare is in stock, and what was already tried on this machine.
        # Best-effort; returns "" unless the data source has something relevant.
        try:
            from engines.cross_ref import crossref_context
            # equipment scope first; otherwise let the question resolve an MC id
            # it mentions (e.g. "RB-204 คืออะไร").
            xref = crossref_context(mc_hint=equipment or user, error_code=code or "", model=model or "", query=user)
            if xref:
                context_parts.append(xref)
        except Exception as e:
            logger.error(f"Cross-ref lookup failed: {e}", exc_info=True)
            _note_error("cross_ref")

        if not context_parts:
            return ""

        return "\n\n".join(context_parts)

    except InvalidQueryError:
        # Bad/empty user input — a healthy "nothing to answer", NOT a system
        # failure. Return empty so the chat pipeline shows its clean no-info
        # refusal instead of feeding an English error string to the model.
        logger.warning("Invalid query received")
        return ""
    except Exception as e:
        # An UNEXPECTED failure. Flag it as a failed source (→ degraded) and
        # return empty: never hand a human-facing error string back as "manual
        # context", which the model would then try to answer from.
        logger.error(f"Unexpected error in run_agent: {e}", exc_info=True)
        _note_error("agent")
        return ""
