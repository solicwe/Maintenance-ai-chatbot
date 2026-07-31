"""Vision engine — understand a photo from an industrial-maintenance context.

General image understanding (not just error codes):
- Describe what the image shows (screen, part, wiring, machine, error banner...).
- Identify the equipment / robot-controller brand & model when possible.
- Read ALL visible text in the image.
- Still extract any error code(s) so the existing error-DB / knowledge-graph
  lookups keep working.

The red title banner (where Kawasaki error codes appear) is detected and passed
as an extra, cropped image to help the model read small error text precisely.

Returns: {
  "description", "equipment", "visible_text",
  "error_code", "error_message", "banner_text",
  "raw_text", "codes", "red_banner_detected"
}
"""

import io
import re
import json
import base64

import httpx
import numpy as np
from PIL import Image

from utils.logger import logger

# Guard against decompression-bomb images (a tiny file that expands to a huge
# bitmap and exhausts memory). Pillow raises above this pixel count.
Image.MAX_IMAGE_PIXELS = 40_000_000   # ~40 megapixels

# Kawasaki codes look like E1035 / D0005 (letter + 3-4 digits); also bare 3-4 digits.
_CODE_RE = re.compile(r'\b([A-Z]\d{3,4}|\d{3,4})\b')


def _crop_red_banner(img: Image.Image, pad: int = 12):
    """Find the red/orange banner band and return a cropped image of it.

    Returns None if no convincing red band is found (caller falls back to
    the full image).
    """
    rgb = img.convert("RGB")
    arr = np.asarray(rgb).astype(np.int16)
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]

    # Red/orange: high R, clearly above G and B.
    mask = (r > 120) & (r - g > 45) & (r - b > 45)

    h, w = mask.shape
    rows = mask.sum(axis=1)            # red-pixel count per row
    red_rows = np.where(rows > w * 0.25)[0]  # row is "red" if >25% red
    if len(red_rows) == 0:
        return None

    # Take the contiguous band containing the most red rows (the title bar).
    splits = np.split(red_rows, np.where(np.diff(red_rows) > 5)[0] + 1)
    band = max(splits, key=len)
    if len(band) < 3:
        return None

    y0 = max(0, int(band.min()) - pad)
    y1 = min(h, int(band.max()) + pad)
    return rgb.crop((0, y0, w, y1))


def _to_data_url(img: Image.Image, max_width: int = 2048) -> str:
    """Downscale (if wide) and encode an image as a PNG data URL."""
    if img.width > max_width:
        ratio = max_width / img.width
        img = img.resize((max_width, max(1, int(img.height * ratio))))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    return f"data:image/png;base64,{b64}"


def _extract_codes(text: str) -> list:
    """Pull candidate error codes out of text, de-duplicated, in order."""
    codes, seen = [], set()
    for m in _CODE_RE.findall(text or ""):
        if m not in seen:
            seen.add(m)
            codes.append(m)
    return codes


_VISION_PROMPT = (
    "You are an expert industrial-maintenance vision assistant. You are looking "
    "at a photo that is most likely related to factory equipment — e.g. a robot "
    "or PLC controller, an HMI / teach-pendant screen, a machine part, a "
    "wiring/connector, a nameplate, or an error screen.\n\n"
    "Analyze the image and reply with COMPACT JSON ONLY (no markdown, no extra text):\n"
    "{\n"
    '  "description": "<1-3 sentences: what the image shows>",\n'
    '  "equipment": "<brand / model / type if identifiable from the image, else empty>",\n'
    '  "visible_text": "<all readable text in the image, including any error banner>",\n'
    '  "error_code": "<primary error/alarm code if one is shown, else empty>",\n'
    '  "error_message": "<the error/alarm message text if shown, else empty>"\n'
    "}\n"
    "Write description/equipment in Thai + English technical terms. "
    "Keep visible_text verbatim. If something is unknown, use an empty string.\n"
    "Read every character carefully and accurately, especially the error/alarm "
    "code — do NOT confuse 0/O, 1/I/l, 5/S, 8/B, 2/Z. If a character is unclear, "
    "transcribe your best reading and keep the surrounding text in visible_text."
)


def _empty_vision() -> dict:
    return {"description": "", "equipment": "", "visible_text": "", "error_code": "",
            "error_message": "", "banner_text": "", "raw_text": "", "codes": [],
            "red_banner_detected": False}


_VERIFY_PROMPT = (
    "You are checking whether a MANUAL PAGE image is RELEVANT to a maintenance "
    "question. The image is a rendered page from an equipment/controller manual.\n\n"
    "Question (Thai/English): {q}\n"
    "{code_line}"
    "Is THIS page actually about that — i.e. it documents the asked error/alarm "
    "code, its cause/remedy, or the specific section/diagram the question is "
    "about? A page that only mentions unrelated codes, a generic index, or a "
    "different topic is NOT relevant.\n"
    "Reply with COMPACT JSON ONLY, no other text: {{\"relevant\": true}} or "
    "{{\"relevant\": false}}."
)


def verify_page_relevant(image_bytes: bytes, question: str, code: str = "", timeout: float = 12.0):
    """Ask the vision model whether a rendered manual page is relevant to the
    question (and error code, if any).

    Returns True / False, or **None** when vision is unavailable or errors — the
    caller treats None as "keep the page" so a vision outage never hides a
    legitimate reference. `timeout` is kept short: this gates whether a chat image
    shows, so a slow/unreachable VLM must fail fast (not stall the whole answer).
    """
    from engines.llm_client import get_vision_client, get_vision_model
    model = get_vision_model()
    if not model:
        return None
    try:
        img = Image.open(io.BytesIO(image_bytes))
        if img.width * img.height > Image.MAX_IMAGE_PIXELS:
            return None
        img.load()
    except Exception as e:
        logger.warning(f"verify_page_relevant: image decode failed: {e}")
        return None

    code_line = f"Error/alarm code asked: {code}\n" if code else ""
    prompt = _VERIFY_PROMPT.format(q=(question or "").strip()[:500], code_line=code_line)
    content = [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": _to_data_url(img), "detail": "high"}},
    ]
    try:
        client = get_vision_client()
        # max_retries=0: this is a relevance GATE — if the VLM is unreachable, fail in
        # ONE short attempt (the SDK default of 2 retries turns a down endpoint into a
        # ~3x-timeout stall that delays the whole chat answer).
        try:
            client = client.with_options(max_retries=0)
        except Exception:
            pass
        res = client.chat.completions.create(
            model=model, temperature=0, max_tokens=20,
            messages=[{"role": "user", "content": content}],
            # Keep a SHORT connect budget: a bare float here would set
            # connect=read=`timeout`, so a silently-unreachable host would block the
            # full `timeout` before the circuit-breaker can trip. connect=5s fails a
            # dead endpoint fast.
            timeout=httpx.Timeout(float(timeout), connect=5.0),
        )
        raw = (res.choices[0].message.content or "")
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        if m:
            try:
                return bool(json.loads(m.group(0)).get("relevant"))
            except json.JSONDecodeError:
                pass
        low = raw.lower()
        if "true" in low:
            return True
        if "false" in low:
            return False
        return None
    except Exception as e:
        logger.warning(f"verify_page_relevant failed: {e}")
        return None


def analyze_image(image_bytes: bytes) -> dict:
    """General vision analysis of an uploaded photo (see module docstring)."""
    try:
        img = Image.open(io.BytesIO(image_bytes))
        if img.width * img.height > Image.MAX_IMAGE_PIXELS:
            raise ValueError(f"image too large: {img.width}x{img.height}")
        img.load()   # force decode now so a malformed / bomb image fails safely here
    except Exception as e:
        logger.warning(f"Image rejected (decode/size guard): {e}")
        return _empty_vision()

    banner = _crop_red_banner(img)
    has_banner = banner is not None

    # Send the full image (general understanding); if a red error banner was
    # detected, attach the crop too so small error text is read accurately.
    content = [
        {"type": "text", "text": _VISION_PROMPT},
        {"type": "image_url", "image_url": {"url": _to_data_url(img), "detail": "high"}},
    ]
    if has_banner:
        content.append({"type": "text", "text": "Cropped error banner for detail:"})
        content.append({"type": "image_url", "image_url": {"url": _to_data_url(banner), "detail": "high"}})

    from engines.llm_client import get_vision_client, get_vision_model
    model = get_vision_model()   # ai.local.vision_model (e.g. Qwen3-VL-8B-Instruct)
    if not model:
        # No local VLM configured yet → degrade gracefully (the chat continues
        # text-only). Set ai.local.vision_model once the server serves a VL model.
        logger.info("No local vision model configured (ai.local.vision_model) — skipping image analysis")
        return _empty_vision()
    client = get_vision_client()
    logger.info(f"Vision analyze: model={model}, red_banner={'yes' if has_banner else 'no'}")

    # Fail fast + fail safe when the vision endpoint is down/unreachable. Without
    # this, the SDK's default 2 retries turn a dead endpoint into a ~3x-timeout
    # stall, and an uncaught exception bubbles to the caller's bare `except` (which
    # silently swallows it) — so a single image could hang the whole chat answer.
    # max_retries=0 + connect=5s + return-empty-on-error degrades to a text-only
    # answer instead.
    try:
        try:
            client = client.with_options(max_retries=0)
        except Exception:
            pass
        res = client.chat.completions.create(
            model=model,
            temperature=0,
            max_tokens=600,
            messages=[{"role": "user", "content": content}],
            timeout=httpx.Timeout(60.0, connect=5.0),
        )
    except Exception as e:
        logger.warning(f"Vision analyze failed (endpoint down/unreachable?): {e}")
        return _empty_vision()
    raw = (res.choices[0].message.content or "").strip()

    # Parse the JSON the model returned (tolerate code fences / extra text).
    description = equipment = visible_text = error_code = error_message = ""
    m = re.search(r'\{.*\}', raw, re.DOTALL)
    if m:
        try:
            data = json.loads(m.group(0))
            description = (data.get("description") or "").strip()
            equipment = (data.get("equipment") or "").strip()
            visible_text = (data.get("visible_text") or "").strip()
            error_code = (data.get("error_code") or "").strip().upper()
            error_message = (data.get("error_message") or "").strip()
        except json.JSONDecodeError:
            pass

    # If JSON parsing failed entirely, fall back to the raw text as the reading.
    if not (description or visible_text):
        visible_text = raw

    # Regex fallback / validation against everything the model said.
    codes = _extract_codes(f"{error_code} {visible_text} {raw}")
    if not error_code and codes:
        error_code = codes[0]

    return {
        "description": description,
        "equipment": equipment,
        "visible_text": visible_text,
        "error_code": error_code,
        "error_message": error_message,
        "banner_text": visible_text or raw,
        "raw_text": raw,
        "codes": codes,
        "red_banner_detected": has_banner,
    }
