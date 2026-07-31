from engines.error_table import _split_parts, _compose_context


def test_split_parts():
    assert _split_parts("A ; B; C ") == ["A", "B", "C"]
    assert _split_parts("") == []
    assert _split_parts(None) == []


def test_compose_context_includes_fields():
    ctx = _compose_context({
        "Error_Message": "Encoder response error",
        "Category": "Encoder",
        "Main_Cause": "cable",
        "Countermeasure": "replace cable",
        "Replacement_Parts_Candidate": "YA123",
    })
    assert "Error message: Encoder response error" in ctx
    assert "Main cause: cable" in ctx
    assert "Countermeasure: replace cable" in ctx


def test_compose_context_skips_blanks():
    ctx = _compose_context({"Error_Message": "msg", "Category": "", "Main_Cause": None})
    assert "Error message: msg" in ctx
    assert "Category" not in ctx
