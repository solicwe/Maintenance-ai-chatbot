"""Excel column robustness for the error/YA importers.

Before: the YA sheet was read by POSITION (col A=candidate, col B=YA), so a
reordered sheet silently mis-mapped; the error sheet was read by EXACT header
names, so "Cause" instead of "Main_Cause" silently dropped the field. These
helpers read by header NAME (with aliases + a positional fallback) and surface
which expected columns are missing.
"""
from engines.error_table import (
    _header_index, _pick_part_columns, _alias_get, _missing_error_columns,
    _parse_part_rows,
)


def test_header_index_is_case_and_space_insensitive():
    assert _header_index(["Code", "Main_Cause"], "main_cause") == 1
    assert _header_index([" Code ", "x"], "code") == 0
    assert _header_index(["a", "b"], "zzz", default=-1) == -1
    assert _header_index([None, "YA"], "ya") == 1   # tolerate blank header cells


def test_pick_part_columns_handles_reordered_headers():
    # canonical order → A=candidate, B=YA
    assert _pick_part_columns(["Replacement_Parts_Candidate", "YA"]) == (0, 1)
    # REORDERED: YA first, candidate second — must follow the headers, not positions
    assert _pick_part_columns(["YA", "Replacement_Parts_Candidate"]) == (1, 0)
    # unrecognized headers → positional A/B fallback (old behaviour preserved)
    assert _pick_part_columns(["foo", "bar"]) == (0, 1)
    # an extra column before the data still resolves by name
    assert _pick_part_columns(["note", "Replacement_Parts_Candidate", "Part_YA"]) == (1, 2)


def test_alias_get_tolerates_header_spellings():
    assert _alias_get({"Main_Cause": "y"}, "main_cause") == "y"   # canonical
    assert _alias_get({"Cause": "x"}, "main_cause") == "x"        # alias
    assert _alias_get({"Error Message": "m"}, "error_message") == "m"
    assert _alias_get({"Remedy": "r"}, "countermeasure") == "r"
    assert _alias_get({"unrelated": "z"}, "main_cause") is None


def test_missing_error_columns_flags_absent_content():
    assert set(_missing_error_columns(["Code"])) == {"error_message", "main_cause", "countermeasure"}
    # all present (via aliases) → nothing missing
    assert _missing_error_columns(["Code", "Cause", "Error Message", "Countermeasure"]) == []


def test_parse_part_rows_canonical_and_reordered():
    # canonical A=candidate, B=YA
    rows = [("Replacement_Parts_Candidate", "YA"),
            ("MOTOR-1", "YA12345"),
            ("BELT-2", "not-a-ya")]      # YA that isn't a YA code → dropped to ""
    assert _parse_part_rows(rows) == [("MOTOR-1", "YA12345"), ("BELT-2", "")]
    # REORDERED: YA in col A, candidate in col B — header-aware mapping fixes it
    rows2 = [("YA", "Replacement_Parts_Candidate"),
             ("YA999", "PUMP-3")]
    assert _parse_part_rows(rows2) == [("PUMP-3", "YA999")]


def test_parse_part_rows_skips_blank_candidate_and_empty_input():
    assert _parse_part_rows([]) == []
    rows = [("Replacement_Parts_Candidate", "YA"), (None, "YA1"), ("", "YA2"), ("OK", "YA3")]
    assert _parse_part_rows(rows) == [("OK", "YA3")]
