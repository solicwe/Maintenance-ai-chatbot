"""Thai / Chinese text cleanup for LLM output + manual context.

Pure functions, no web/app dependency — extracted from run_web.py so the chat
pipeline's text hygiene lives with the other domain logic. Applied to the model's
answer AND the injected manual context so garble never compounds over a long chat.
The visible stream is also cleaned client-side (static/js/chat.js _sanitizeThai).

Public API (imported by chat_pipeline + tests): ``_clean_thai``, ``_filter_chinese``.
The leading underscore is historical — these were private to run_web before the
extraction — but they ARE this module's public interface, so import them from HERE
(the owner), never via run_web's back-compat re-export.
"""
import re

from utils.logger import logger

# ── Chinese text filter (the local Qwen model occasionally emits CJK) ──────────
_CHINESE_RE = re.compile(r'[一-鿿㐀-䶿豈-﫿]')


def _filter_chinese(text: str) -> str:
    """Remove Chinese text from LLM output and clean up artifacts."""
    if not _CHINESE_RE.search(text):
        return text  # No Chinese found

    # Words that indicate a dangling/incomplete sentence when at end of line
    _DANGLING = re.compile(r'\s*(จาก|ของ|กับ|ที่|ใน|และ|หรือ|ว่า|ให้|ไป|มา|ถึง|เกี่ยวข้องกับ|เชื่อมต่อกับ|ตอบสนองต่อ)\s*$')

    lines = text.split('\n')
    cleaned = []
    seen_lines = set()

    for line in lines:
        # If line contains Chinese → cut everything from first Chinese char onward
        match = _CHINESE_RE.search(line)
        if match:
            before = line[:match.start()].rstrip(' ,，、：:')
            if not before or len(before.strip()) < 3:
                continue
            # The cut may have left a dangling preposition ("...เชื่อมต่อกับ") —
            # drop it so the line ends cleanly. (Do NOT invent a replacement word.)
            before = _DANGLING.sub('', before).rstrip(' ,，、：:')
            if len(before.strip()) < 3:
                continue
            line = before

        stripped = line.strip()
        if not stripped:
            continue

        # Remove duplicate lines (Chinese repetition loop artifact)
        if stripped in seen_lines:
            continue
        seen_lines.add(stripped)
        cleaned.append(line)

    result = '\n'.join(cleaned)
    if result != text:
        logger.warning(f"Chinese text filtered from LLM response ({len(text)} → {len(result)} chars)")
    return result


# Thai cleanup mirroring the client-side _sanitizeThai: strip PUA garbage (PDF
# symbol fonts), fix "เเ"→"แ", and collapse repeated identical tone/vowel marks
# ("ข้้้อ"→"ข้อ"). Applied to the model's answer BEFORE it's stored in memory so
# the chat history fed back to the model stays clean and garble doesn't compound
# over a long conversation (the visible stream is also cleaned client-side).
_THAI_TONE = (0x0E48, 0x0E49, 0x0E4A, 0x0E4B)                       # ่ ้ ๊ ๋
_THAI_UPPER = (0x0E31, 0x0E34, 0x0E35, 0x0E36, 0x0E37, 0x0E47)      # ั ิ ี ึ ื ็


def _thai_mark_class(c):
    if c in _THAI_TONE:
        return "T"          # tone mark
    if c in _THAI_UPPER:
        return "U"          # upper vowel
    if 0x0E38 <= c <= 0x0E3A:
        return "L"          # below vowel
    if c in (0x0E4C, 0x0E4D, 0x0E4E):
        return "O"          # thanthakhat / nikhahit / yamakkan
    return ""


def _clean_thai(text):
    # Char-code loop (encoding-safe). Removes the garble the LOCAL model emits on long
    # chats — but ONLY the mechanically-invalid forms (it cannot restore a wrong/dropped
    # char): drop PUA (U+E000-F8FF); fix SARA E+SARA E -> SARA AE (เเ->แ); and collapse
    # INVALID Thai-mark stacks — an identical repeated mark, two tone marks in a row
    # ("นั้่น"->"นั้น"), or two upper-vowels in a row. A legit upper-vowel+tone ("ที่")
    # is KEPT. Applied to the model's answer AND the manual context (both directions),
    # so neither stored history nor the injected manual text feeds garble back.
    if not text:
        return text
    text = text.replace(chr(0x0E40) + chr(0x0E40), chr(0x0E41))
    out = []
    prev_mark = -1     # codepoint of the last emitted combining mark, else -1
    prev_cls = ""
    for ch in text:
        c = ord(ch)
        if 0xE000 <= c <= 0xF8FF:                  # PUA garbage from PDF symbol fonts
            continue
        k = _thai_mark_class(c)
        if k:
            if c == prev_mark:                      # identical mark repeated
                continue
            if k == "T" and prev_cls == "T":        # two different tone marks stacked
                continue
            if k == "U" and prev_cls == "U":        # two upper vowels stacked
                continue
            out.append(ch)
            prev_mark = c
            prev_cls = k
        else:
            out.append(ch)
            prev_mark = -1
            prev_cls = ""
    return "".join(out)
