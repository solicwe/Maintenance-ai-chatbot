"""Editable system prompts (data/custom_prompts.json), shared by the chat handler
and the settings/prompts endpoints. Defaults come from prompts.py.

Two prompts selected by the chat answer-style button: "detailed" (ละเอียด) and
"concise" (ตรงตัว); a legacy "auto" maps to detailed.
"""
import os
import json

from prompts import PROMPT_DETAILED, PROMPT_CONCISE
from utils.atomic_io import write_json_atomic

PROMPTS_PATH = os.path.join("data", "custom_prompts.json")
PROMPT_DEFAULTS = {"detailed": PROMPT_DETAILED, "concise": PROMPT_CONCISE}

# Safety cap on a single custom prompt. The default detailed prompt is ~7.5k, so
# 20k leaves generous headroom for real edits while blocking a runaway/accidental
# whole-document paste that would blow the model's context or (on the small local
# model) make it echo the prompt back. Not a tuning knob — a guard rail; the
# prompt's CONTENT is the operator's domain, only its raw SIZE is bounded here.
MAX_PROMPT_CHARS = 20000


def load_prompts() -> dict:
    """Load custom prompts from file, filling any missing key with its default."""
    data = {}
    if os.path.exists(PROMPTS_PATH):
        try:
            with open(PROMPTS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
    return {k: (data.get(k) or default) for k, default in PROMPT_DEFAULTS.items()}


def save_prompts(updates: dict):
    """Merge the given prompt fields into the custom prompts file (atomic write).

    Raises ValueError if any updated prompt exceeds MAX_PROMPT_CHARS — validated
    BEFORE the merge/write so a too-big value never overwrites a good one on disk.
    """
    for k in PROMPT_DEFAULTS:
        v = updates.get(k)
        if v is not None and len(v) > MAX_PROMPT_CHARS:
            raise ValueError(
                f"prompt '{k}' ยาว {len(v):,} ตัวอักษร เกินเพดาน {MAX_PROMPT_CHARS:,} "
                "— ตัดให้สั้นลง (prompt ที่ยาวเกินไปทำให้โมเดลตอบเพี้ยน/ช้า)")
    merged = load_prompts()
    for k in PROMPT_DEFAULTS:
        if k in updates and updates[k] is not None:
            merged[k] = updates[k]
    write_json_atomic(PROMPTS_PATH, merged)


def get_system_prompt(style: str) -> str:
    """Active system prompt by answer style: 'concise' → ตรงตัว, else ละเอียด."""
    p = load_prompts()
    return p["concise"] if (style or "").strip().lower() == "concise" else p["detailed"]
