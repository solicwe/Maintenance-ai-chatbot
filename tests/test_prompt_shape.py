"""Lock the v4 prompt design: both modes share ONE scope principle ("ถามอะไร ตอบแค่นั้น")
and differ only by depth; the spare-parts table appears ONLY on an explicit "อะไหล่" ask
(never auto-appended); and the prompt stays reasonably lean (a long prompt was measured to
worsen the local model's Thai garbling on long chats). Guards against silent re-bloat and
against regressing the answer-only-what-was-asked / parts-on-demand rules.
"""
from prompts import PROMPT_DETAILED, PROMPT_CONCISE


# Anti-bloat ceilings (current v4: concise ~6.5k, detailed ~7.2k). Keep a small margin.
_MAX_DETAILED = 7600
_MAX_CONCISE = 7000


def test_prompt_stays_lean():
    assert len(PROMPT_DETAILED) < _MAX_DETAILED, len(PROMPT_DETAILED)
    assert len(PROMPT_CONCISE) < _MAX_CONCISE, len(PROMPT_CONCISE)


def test_both_modes_share_scope_and_parts_on_demand():
    for p in (PROMPT_DETAILED, PROMPT_CONCISE):
        assert "ขอบเขตคำตอบ" in p                          # scope rule
        assert "ถามอะไร ตอบแค่นั้น" in p                    # the single scoping principle
        assert "เทมเพลตตอบ" in p                            # answer template
        assert "เฉพาะเมื่อผู้ใช้พิมพ์คำว่า" in p             # parts table ONLY on explicit "อะไหล่"


def test_detailed_only_fences_external_knowledge():
    # "ข้อมูลเพิ่มเติม" (out-of-manual knowledge, fenced at END) is a DETAILED-only block;
    # concise drops external knowledge entirely.
    assert "ข้อมูลเพิ่มเติม" in PROMPT_DETAILED
    assert "ข้อมูลเพิ่มเติม" not in PROMPT_CONCISE


def test_modes_differ_only_in_depth():
    assert "ลงลึก" in PROMPT_DETAILED and "ลงลึก" not in PROMPT_CONCISE
    assert "~3-6 บรรทัด" in PROMPT_CONCISE and "~3-6 บรรทัด" not in PROMPT_DETAILED


def test_each_rule_stated_once_no_bloat():
    # the duplicate-rule fold: translate-to-Thai should appear once per prompt
    assert PROMPT_DETAILED.count("แปลเป็นไทย") <= 1
    # the old scattered inline tag must be gone (external is fenced at the end instead)
    assert "ติดป้าย" not in PROMPT_DETAILED


def test_no_cjk():
    import re
    assert not re.search(r"[一-鿿぀-ヿ가-힯]", PROMPT_DETAILED + PROMPT_CONCISE)
