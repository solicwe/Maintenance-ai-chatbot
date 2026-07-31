"""_clean_thai is the garble filter applied to BOTH the model's output AND the
manual/error-db context fed into the prompt (PUA from PDF extraction was the root
cause of Thai garbling compounding over a conversation). Lock its behavior.
"""
from engines.text_cleanup import _clean_thai


def test_strips_pua_bullet():
    # U+F06E is the PDF bullet glyph that polluted error_db context (591 of them)
    assert _clean_thai("ก" + chr(0xF06E) + "ข") == "กข"


def test_strips_pua_range_edges():
    assert _clean_thai(chr(0xE000) + "ตรวจ" + chr(0xF8FF)) == "ตรวจ"


def test_collapses_repeated_identical_mark():
    s = "ข" + chr(0x0E49) + chr(0x0E49) + "อ"     # double mai tho
    assert _clean_thai(s) == "ข" + chr(0x0E49) + "อ"


def test_double_sara_e_becomes_sara_ae():
    assert _clean_thai(chr(0x0E40) + chr(0x0E40) + "บ") == chr(0x0E41) + "บ"  # เเบ -> แบ


def test_keeps_valid_vowel_plus_tone():
    s = "ท" + chr(0x0E35) + chr(0x0E48)            # ที่ — sara ii + mai ek (legit)
    assert _clean_thai(s) == s


def test_drops_second_of_two_different_tone_marks():
    # the dominant CLEANABLE long-chat garble form: นั้่น (mai tho + mai ek) -> นั้น
    bad = "น" + chr(0x0E31) + chr(0x0E49) + chr(0x0E48) + "น"
    good = "น" + chr(0x0E31) + chr(0x0E49) + "น"
    assert _clean_thai(bad) == good
    # เข้่า -> เข้า
    assert _clean_thai("เข" + chr(0x0E49) + chr(0x0E48) + "า") == "เข" + chr(0x0E49) + "า"


def test_drops_second_of_two_upper_vowels():
    bad = "ข" + chr(0x0E35) + chr(0x0E36) + "น"     # sara ii + sara ue stacked
    assert _clean_thai(bad) == "ข" + chr(0x0E35) + "น"


def test_keeps_tone_after_upper_vowel():
    # upper vowel THEN tone is the legit order (เกิ่ = ก + sara i + mai ek) — keep both
    s = "เก" + chr(0x0E34) + chr(0x0E48) + "น"
    assert _clean_thai(s) == s


def test_cannot_fix_substitution_or_dropped():
    # cleaning only removes invalid stacks; a wrong/dropped char is left as-is (honest)
    wrong = "ขี" + chr(0x0E49) + "น"               # ขี้น (wrong vowel ี for ึ) — unchanged
    assert _clean_thai(wrong) == wrong


def test_noop_on_plain_text():
    assert _clean_thai("D0001 CPU error 100%") == "D0001 CPU error 100%"
    assert _clean_thai("") == ""
