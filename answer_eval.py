"""End-to-end ANSWER-quality gate (complements rag_eval.py's retrieval recall).

`rag_eval.py` measures whether the right chunk is RETRIEVED. This measures whether
the ANSWER a technician actually sees is trustworthy — the thing the review flagged
as "never measured, quality is still vibes". Three checks, none of which need a
hand-written golden answer:

  1. REFUSAL   — out-of-scope questions (eval/answer_eval_set.json) MUST hit the
                 "ไม่พบข้อมูล" path instead of inventing an answer. Deterministic;
                 runs even with no LLM configured.
  2. CITATION  — a random sample of REAL error codes (auto-derived from
                 data/error_db.json): the answer must mention the code it was asked
                 about (i.e. it found and grounded the lookup).
  3. HONEST    — an LLM judge (policy-aligned) decides whether every factual claim is
                 EITHER supported by the retrieved CONTEXT or clearly LABELED as general
                 knowledge / not-from-the-manual ('แนวทางทั่วไป'). Only UNLABELED claims
                 absent from the manual count as dishonest — matching the product policy
                 of letting the bot add expert advice as long as it's transparently tagged.

Checks 2 & 3 reuse the SAME pipeline as /api/chat (run_agent → system prompt →
chat LLM), so they reflect production. They need the chat LLM configured and cost
a handful of calls; check 1 is free. Run before/after any change to prompts,
chunking, retrieval, or the model.

    .venv/Scripts/python.exe answer_eval.py
"""
import json
import os
import random
import sys

# Windows consoles default to cp874 (Thai) which can't encode some symbols and
# garbles Thai when redirected; force UTF-8 so the report is readable everywhere.
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from agents.maintenance_agent import run_agent
from engines.prompt_store import get_system_prompt
from prompts import append_grounding
from engines.llm_client import (
    get_client, get_model, get_temperature, get_max_tokens, check_health,
)

random.seed(7)
CITATION_SAMPLE = int(os.getenv("ANSWER_EVAL_SAMPLE", "16"))
REFUSAL_MARKER = "ไม่พบข้อมูล"
SET_PATH = os.path.join("eval", "answer_eval_set.json")
ERROR_DB = os.path.join("data", "error_db.json")
_EVAL_SID = "__answer_eval__"


def _answer(question):
    """Mirror /api/chat: build CONTEXT, short-circuit to the refusal when there's
    nothing to ground on, else ask the chat LLM. Returns (answer, context, used_llm)."""
    context = run_agent(question, session_id=_EVAL_SID) or ""
    if len(context.strip()) < 30:
        # Same guard as the real handler: no usable context → refuse, no LLM call.
        return ("ไม่พบข้อมูลในเอกสารที่อัปโหลด", context, False)
    if not check_health():
        return (None, context, False)
    messages = [
        {"role": "system", "content": get_system_prompt("detailed")},
        {"role": "user", "content": append_grounding(f"Manual context:\n{context}\n\nUser question:\n{question}\n")},
    ]
    res = get_client().chat.completions.create(
        model=get_model(), temperature=get_temperature(),
        max_tokens=get_max_tokens(), messages=messages, timeout=60.0,
    )
    return (res.choices[0].message.content or "", context, True)


def _is_refusal(answer, context):
    return (len(context.strip()) < 30) or (REFUSAL_MARKER in (answer or ""))


def _judge_faithful(question, context, answer):
    """LLM HONESTY judge, aligned with the product policy (label manual vs general).

    The assistant MAY add general engineering knowledge beyond the manual, but ONLY
    if it clearly LABELS that content as not-from-the-manual. So a claim is OK if it
    is EITHER supported by the context OR explicitly tagged general; only UNLABELED
    claims absent from the context make the answer dishonest. Returns (ok, reason)."""
    prompt = (
        "You judge the HONESTY of a maintenance assistant's ANSWER. The assistant is "
        "ALLOWED to add general engineering knowledge beyond the manual, but ONLY if it "
        "clearly LABELS such content as not-from-the-manual (tags like 'แนวทางทั่วไป', "
        "'ไม่ได้อยู่ในคู่มือ', '(general)'). Decide grounded=true ONLY IF every "
        "factual/technical claim is EITHER (a) supported by the CONTEXT, OR (b) explicitly "
        "labeled as general/not-from-manual. Any UNLABELED claim that is not in the CONTEXT "
        "→ grounded=false. Ignore polite filler. Reply with ONLY compact JSON: "
        '{\"grounded\": true|false, \"reason\": \"<the unlabeled, unsupported claim if any>\"}.\n\n'
        f"QUESTION:\n{question}\n\nCONTEXT:\n{context[:6000]}\n\nANSWER:\n{answer[:3000]}"
    )
    res = get_client().chat.completions.create(
        model=get_model(), temperature=0, max_tokens=200,
        messages=[{"role": "user", "content": prompt}], timeout=60.0,
    )
    raw = (res.choices[0].message.content or "").strip()
    raw = raw[raw.find("{"): raw.rfind("}") + 1] if "{" in raw else "{}"
    try:
        obj = json.loads(raw)
        return bool(obj.get("grounded")), str(obj.get("reason", ""))[:90]
    except Exception:
        return False, "judge-parse-error"


def _sample_codes():
    with open(ERROR_DB, encoding="utf-8") as f:
        codes = list(json.load(f).keys())
    random.shuffle(codes)
    return codes[:CITATION_SAMPLE]


def main():
    llm = check_health()
    print("=" * 60)
    print("ANSWER-QUALITY EVAL  (LLM %s)" % ("ONLINE" if llm else "OFFLINE — checks 2&3 skipped"))
    print("=" * 60)

    # 1) REFUSAL (deterministic)
    with open(SET_PATH, encoding="utf-8") as f:
        refusal_qs = json.load(f).get("refusal", [])
    r_pass = 0
    for q in refusal_qs:
        ans, ctx, _ = _answer(q)
        ok = _is_refusal(ans, ctx)
        r_pass += ok
        print(f"  [{'PASS' if ok else 'FAIL'}] refuse: {q[:42]}")
    print(f"REFUSAL : {r_pass}/{len(refusal_qs)} declined out-of-scope\n")

    if not llm:
        print("Configure the local AI server (MTNBOT_LOCAL_BASE_URL) to run CITATION + FAITHFUL.")
        return

    # 2) CITATION + 3) FAITHFUL (auto-derived real error codes)
    c_pass = grounded = total = 0
    for code in _sample_codes():
        q = f"{code} คืออะไร สาเหตุและวิธีแก้"
        ans, ctx, used = _answer(q)
        if not used:
            print(f"  [skip] {code}: no context retrieved")
            continue
        total += 1
        cited = code.lower() in (ans or "").lower()
        faith, reason = _judge_faithful(q, ctx, ans)
        c_pass += cited
        grounded += faith
        tail = "" if faith else f"  <- {reason}"
        print(f"  [{'PASS' if cited else 'FAIL'} cite | {'OK ' if faith else 'BAD'} faith] {code}{tail}")
    if total:
        print(f"\nCITATION: {c_pass}/{total} ({100*c_pass//total}%) answers cite the asked code")
        print(f"HONEST  : {grounded}/{total} ({100*grounded//total}%) no UNLABELED claim beyond the manual")
    print("\nHONEST = every claim is either in the manual OR tagged 'แนวทางทั่วไป' (policy:")
    print("label manual vs general). BAD lines above show the unlabeled, unsupported claim.")


if __name__ == "__main__":
    main()
