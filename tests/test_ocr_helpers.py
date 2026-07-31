from engines.ocr_engine import _extract_codes


def test_extract_codes_dedupes_in_order():
    assert _extract_codes("Error E1035 then E1035 and D0005") == ["E1035", "D0005"]


def test_extract_codes_empty():
    assert _extract_codes("") == []
    assert _extract_codes("no codes here at all") == []
