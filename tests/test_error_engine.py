import engines.error_engine as ee

_DB = {
    "E9999": [
        {"doc_type": "Robot Controller", "brand": "Kawasaki", "model": "T Controller",
         "context": "T ctx", "detail_level": "full"},
        {"doc_type": "Robot Controller", "brand": "Kawasaki", "model": "C Controller",
         "context": "C ctx", "detail_level": "full"},
    ]
}


def test_search_error_scoped_to_controller(monkeypatch):
    monkeypatch.setattr(ee, "ERRORS", _DB)
    r = ee.search_error("E9999", "Robot Controller", "Kawasaki", "T Controller")
    assert r is not None and r["context"] == "T ctx"


def test_search_error_not_in_scope_is_none(monkeypatch):
    monkeypatch.setattr(ee, "ERRORS", _DB)
    assert ee.search_error("E9999", "Robot Controller", "Kawasaki", "X Controller") is None


def test_search_error_unknown_code(monkeypatch):
    monkeypatch.setattr(ee, "ERRORS", _DB)
    assert ee.search_error("ZZZZ") is None
    assert ee.search_error("") is None


def test_search_error_unscoped_returns_a_match(monkeypatch):
    monkeypatch.setattr(ee, "ERRORS", _DB)
    assert ee.search_error("E9999")["context"] in ("T ctx", "C ctx")
