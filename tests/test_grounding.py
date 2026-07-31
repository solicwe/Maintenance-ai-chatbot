"""The grounding reminder (faithfulness lever) is appended to chat user-turns.

Guards the wiring so a future prompt refactor can't silently drop the reminder —
the answer_eval HONEST score depends on it being present at generation time.
"""
from prompts import GROUNDING_REMINDER, append_grounding


def test_reminder_enforces_labeling_and_no_invention():
    # the two rules the eval's HONEST judge checks for
    assert "แนวทางทั่วไป" in GROUNDING_REMINDER
    assert "ไม่พบในระบบ" in GROUNDING_REMINDER


def test_append_grounding_keeps_prompt_and_adds_reminder():
    base = "Manual context:\n...\n\nUser question:\nD0001 คืออะไร\n"
    out = append_grounding(base)
    assert out.startswith(base)            # original prompt untouched
    assert GROUNDING_REMINDER in out       # reminder appended
    assert out.rstrip().endswith(GROUNDING_REMINDER)  # at the very end (recency)
