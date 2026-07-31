"""Settings JSON API (/api/settings/*).

Extracted from run_web.py  -  pure move, identical behavior and routes.
The `/settings` Jinja page route stays in run_web.py.
"""
import os
import re


def _has_vectors(path: str) -> bool:
    """True only when the ChromaDB at `path` has actual vector data (not empty dir)."""
    if not os.path.isdir(path):
        return False
    sqlite = os.path.join(path, "chroma.sqlite3")
    if os.path.isfile(sqlite) and os.path.getsize(sqlite) > 40_000:
        return True
    _uuid = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}", re.I)
    return any(_uuid.match(e) for e in os.listdir(path))

from fastapi import APIRouter, Request, HTTPException
from pydantic import BaseModel

from config import config
from utils.logger import logger
from engines.llm_client import (
    get_client, get_model, invalidate_client, invalidate_embeddings,
)
from engines.prompt_store import (
    PROMPTS_PATH as _PROMPTS_PATH,
    PROMPT_DEFAULTS as _PROMPT_DEFAULTS,
    load_prompts as _load_prompts,
    save_prompts as _save_prompts,
)

router = APIRouter()

# ─── Settings APIs ─────────────────────────────────────────────────

class LLMSettings(BaseModel):
    temperature: float = 0
    max_tokens: int = 4000


@router.get("/api/settings")
def get_settings():
    """Current LOCAL AI + search/image settings. No secrets are returned — only
    whether the local endpoint/key are configured (both come from env / config)."""
    return {
        "ai": {
            "chat_model": config.get("ai.local.chat_model", ""),
            "embed_model": config.get("ai.local.embed_model", ""),
            "vision_model": config.get("ai.local.vision_model", ""),
            # The actual endpoint URL is NEVER returned — only whether it's set (view it
            # in .env only). Keeps the Tailscale address off the wire / out of the UI.
            "base_url_from_env": bool(os.getenv("MTNBOT_LOCAL_BASE_URL")),
            "api_key_set": bool(os.getenv("MTNBOT_LOCAL_API_KEY")),  # env-only; key never returned
            "searxng_url": config.get("ai.local.searxng_url", ""),
            "temperature": config.get("ai.local.temperature", 0),
            "max_tokens": config.get("ai.local.max_tokens", 4000),
            "db_local_exists": _has_vectors(config.get("ai.local.vector_db_path") or "db_local"),
        },
        "search": {
            "web_enabled": bool(config.get("search.web_enabled", False)),
            "web_mode": config.get("search.web_mode", "always"),
        },
        "images": {
            "refs_mode": config.get("images.refs_mode", "auto"),  # "auto" | "all" | "off"
            "max_refs": int(config.get("images.max_refs", 10) or 0),  # 0 = ไม่จำกัด
            "vision_verify": bool(config.get("images.vision_verify", False)),
        },
    }


@router.post("/api/settings/ai-local")
async def set_ai_local(http_request: Request):
    """Save the local model names + SearxNG URL (editable from the UI). Applies live
    (drops the cached client/embeddings). The api_key is env-only, never accepted."""
    body = await http_request.json()
    for key in ("chat_model", "vision_model", "embed_model", "searxng_url"):
        if key in body and isinstance(body[key], str):
            config.set(f"ai.local.{key}", body[key].strip())
    invalidate_client()
    invalidate_embeddings()
    logger.info("AI local settings updated")
    return {"status": "success", "message": "บันทึกค่า Local เรียบร้อย"}


@router.get("/api/settings/local-models")
def list_local_models():
    """List the models the local endpoint serves (GET {base_url}/models), so the UI
    can offer a dropdown instead of typing a model id by hand."""
    import httpx
    from engines.llm_client import _shared_base_url
    base = _shared_base_url().rstrip("/")
    key = os.getenv("MTNBOT_LOCAL_API_KEY") or "local"
    if not base:
        return {"models": [], "error": "ยังไม่ได้ตั้ง Local API URL"}
    try:
        r = httpx.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"}, timeout=10.0)
        r.raise_for_status()
        ids = [m.get("id") for m in ((r.json() or {}).get("data") or []) if m.get("id")]
        return {"models": ids}
    except Exception as e:
        logger.warning(f"list local models failed ({base}): {e}")
        return {"models": [], "error": "ดึงรายชื่อโมเดลไม่สำเร็จ (เช็ค URL / API key / เครือข่าย)"}


@router.put("/api/settings/llm")
def update_llm_settings(settings: LLMSettings):
    """Update generation params (temperature / max_tokens) for the local chat model.
    The model names themselves live in config.json / ai-local (set once)."""
    config.set("ai.local.temperature", settings.temperature)
    config.set("ai.local.max_tokens", settings.max_tokens)
    invalidate_client()
    logger.info(f"LLM params updated: temp={settings.temperature} max_tokens={settings.max_tokens}")
    return {"status": "success", "message": "บันทึกค่าโมเดลเรียบร้อย"}


class SearchSettings(BaseModel):
    web_enabled: bool = False
    web_mode: str = "always"   # "always" | "fallback"


@router.put("/api/settings/search")
def update_search_settings(settings: SearchSettings):
    """Enable/disable the SearxNG internet-search source and its mode (admin)."""
    mode = settings.web_mode if settings.web_mode in ("always", "fallback") else "always"
    config.set("search.web_enabled", bool(settings.web_enabled))
    config.set("search.web_mode", mode)
    logger.info(f"Web search settings updated: enabled={settings.web_enabled}, mode={mode}")
    return {
        "status": "success",
        "message": f"อัปเดต Web Search เรียบร้อย (เปิด={settings.web_enabled}, โหมด={mode})",
        "web_enabled": bool(settings.web_enabled),
        "web_mode": mode,
    }


class ImageSettings(BaseModel):
    refs_mode: str = "auto"        # "auto" | "all" | "off"
    max_refs: int = 10             # how many page images to show; 0 = ไม่จำกัด
    vision_verify: bool = False    # let the vision model confirm each page is relevant


@router.put("/api/settings/images")
def update_image_settings(settings: ImageSettings):
    """Set how manual page images appear in chat: mode (auto/all/off), how many
    (max_refs; 0 = unlimited), plus the optional vision-verify pass (admin). The
    UI always sends all three fields."""
    mode = settings.refs_mode if settings.refs_mode in ("auto", "all", "off") else "auto"
    try:
        n = int(settings.max_refs)
    except (TypeError, ValueError):
        n = 10
    n = max(0, min(n, 100))   # 0 = unlimited; clamp the upper bound for sanity
    config.set("images.refs_mode", mode)
    config.set("images.max_refs", n)
    config.set("images.vision_verify", bool(settings.vision_verify))
    logger.info(f"Image settings updated: refs_mode={mode}, max_refs={n}, vision_verify={bool(settings.vision_verify)}")
    count_txt = "ไม่จำกัด" if n == 0 else f"สูงสุด {n} รูป"
    return {"status": "success",
            "message": f"อัปเดตรูปอ้างอิง: {mode} ({count_txt})" + (" + ให้ AI ช่วยตรวจรูป" if settings.vision_verify else ""),
            "refs_mode": mode, "max_refs": n, "vision_verify": bool(settings.vision_verify)}


def _conn_error_reason(e: Exception) -> str:
    """แปลง exception ตอนทดสอบ AI เป็น "สาเหตุจริงที่ต้องไปแก้" — แยก proxy/upstream ล่ม
    (502) / ชื่อโมเดลผิด (404) / ต่อไม่ได้ / timeout / auth ให้ต่างกัน (เดิมทุกเคสเป็น
    "ต่อไม่ได้" ก้อนเดียว ซึ่งซ่อนความต่างที่แก้คนละทางกันสิ้นเชิง — เช่น '502 nginx' คือ
    ตัวโมเดล upstream ล่ม แต่ '404 model does not exist' คือชื่อโมเดลไม่ตรง)."""
    import re as _re
    raw = str(e)
    # nginx/proxy คืน error page เป็น HTML — ตัดแท็กออกก่อน ไม่ให้พ่น markup ดิบ
    s = _re.sub(r"<[^>]+>", " ", raw)
    s = _re.sub(r"\s+", " ", s).strip()
    low = s.lower()
    # 502/503/504 = proxy (เช่น nginx) ต่อได้ แต่ upstream (ตัวโมเดล) ไม่ตอบ — คนละเรื่องกับชื่อโมเดล
    if ("502" in low or "503" in low or "504" in low or "bad gateway" in low
            or "gateway time" in low or "service unavailable" in low or "service temporarily" in low):
        return ("proxy (เช่น nginx) ต่อได้ แต่ตัวโมเดล (upstream) ไม่ตอบ — "
                "สตาร์ท/เช็ค server โมเดลนี้ (อาจ crash หรือ VRAM ไม่พอ)")
    if "timeout" in low or "timed out" in low:
        return "ต่อช้าเกิน (timeout) — โมเดลอาจกำลังโหลด หรือ endpoint ตอบช้า"
    # ชื่อโมเดลไม่ตรง (404 does not exist / no such model) — ตรวจก่อน 404 ทั่วไป
    if "does not exist" in low or "no such model" in low or ("model" in low and "not found" in low):
        return "ต่อ endpoint ได้ แต่ไม่พบโมเดลนี้ — แก้ชื่อโมเดลใน config ให้ตรงกับที่ server serve จริง"
    if "connection" in low or "connect" in low or "refused" in low or "name resolution" in low:
        return "เชื่อมต่อ endpoint ไม่ได้ — เช็ค base_url / เครื่อง AI เปิดอยู่ / VPN ต่อติด"
    if "401" in low or "403" in low or "unauthorized" in low or "api key" in low or "api_key" in low:
        return "endpoint ปฏิเสธสิทธิ์ — เช็ค MTNBOT_LOCAL_API_KEY"
    if "404" in low or "not found" in low:
        return "endpoint path อาจผิด (404) — เช็ค base_url ให้ลงท้าย /v1 และชื่อโมเดล"
    return s[:150] or type(e).__name__


@router.post("/api/settings/test-connection")
def test_llm_connection():
    """Test all THREE local AI services separately (chat / embedding / vision) so
    the user can see exactly which one works — vision lives on its own endpoint
    (/vl/v1) and used to fail silently."""
    from engines.llm_client import (get_embeddings,
                                     get_vision_client, get_vision_model)
    results = []  # (key, ok, detail)

    # 1) Chat
    try:
        res = get_client().chat.completions.create(
            model=get_model(),
            messages=[{"role": "user", "content": "ตอบสั้นๆ: 1+1=?"}],
            max_tokens=20, temperature=0,
        )
        results.append(("chat", True, f"ตอบ: {(res.choices[0].message.content or '').strip()[:20]}"))
    except Exception as e:
        logger.error(f"test-connection chat failed: {e}")
        results.append(("chat", False, _conn_error_reason(e)))

    # 2) Embedding — dimension MUST match the vector DB (4096)
    try:
        dim = len(get_embeddings().embed_query("ทดสอบ"))
        results.append(("embed", dim == 4096,
                        f"{dim} มิติ" + ("" if dim == 4096 else " ⚠ ไม่ตรง DB (4096)")))
    except Exception as e:
        logger.error(f"test-connection embed failed: {e}")
        results.append(("embed", False, _conn_error_reason(e)))

    # 3) Vision — separate endpoint (vision_base_url / .../vl/v1)
    vm = get_vision_model()
    if not vm:
        results.append(("vision", False, "ยังไม่ได้ตั้ง vision_model"))
    else:
        try:
            ids = [m.id for m in get_vision_client().models.list().data]
            results.append(("vision", vm in ids,
                            f"{vm} พร้อม" if vm in ids else f"ต่อ endpoint ได้ แต่ไม่พบโมเดล {vm}"))
        except Exception as e:
            logger.error(f"test-connection vision failed: {e}")
            results.append(("vision", False, _conn_error_reason(e) + " (vision อยู่ endpoint แยก: vision_base_url)"))

    icons = {"chat": "💬 Chat", "embed": "🔢 Embedding", "vision": "🖼️ Vision"}
    lines = [f"{'✅' if ok else '❌'} {icons[k]}: {d}" for k, ok, d in results]
    all_ok = all(ok for _, ok, _ in results)
    status = "success" if all_ok else ("partial" if any(ok for _, ok, _ in results) else "error")
    return {"status": status, "ok": all_ok, "message": "\n".join(lines)}


# ─── Prompt Settings API ──────────────────────────────────────────────

@router.get("/api/settings/prompts")
def get_prompts():
    """Get current system prompts + answer-style presets (custom or default)."""
    p = dict(_load_prompts())
    p["default_style"] = "concise" if config.get("chat.default_answer_style") == "concise" else "detailed"
    return p


class AnswerStyleSetting(BaseModel):
    default_style: str

@router.put("/api/settings/answer-style")
def update_answer_style(setting: AnswerStyleSetting):
    """Set the default chat answer style ('concise' = ตรงตัว, 'detailed' = ละเอียด)."""
    style = (setting.default_style or "").strip().lower()
    if style not in ("concise", "detailed"):
        raise HTTPException(status_code=400, detail="default_style must be 'concise' or 'detailed'")
    config.set("chat.default_answer_style", style)
    logger.info(f"Default answer style set to: {style}")
    return {"status": "success", "default_style": style, "message": "บันทึกค่าเริ่มต้นรูปแบบคำตอบเรียบร้อย"}


class PromptSettings(BaseModel):
    detailed: str
    concise: str

@router.put("/api/settings/prompts")
def update_prompts(settings: PromptSettings):
    """Save the two custom system prompts (ละเอียด / ตรงตัว)."""
    if not settings.detailed.strip() or not settings.concise.strip():
        raise HTTPException(status_code=400, detail="Prompt cannot be empty")
    try:
        _save_prompts(settings.model_dump())
    except ValueError as e:                       # over the size cap → actionable 400
        raise HTTPException(status_code=400, detail=str(e))
    logger.info("System prompts updated")
    return {"status": "success", "message": "บันทึก System Prompt เรียบร้อย"}


@router.post("/api/settings/prompts/reset")
def reset_prompts():
    """Reset all prompts to default (delete custom file)."""
    # Delete directly and ignore "already gone" — an exists()-then-remove() race
    # (two concurrent resets) would otherwise raise FileNotFoundError → 500.
    try:
        os.remove(_PROMPTS_PATH)
    except FileNotFoundError:
        pass
    logger.info("System prompts reset to default")
    return {"status": "success", **_PROMPT_DEFAULTS}
