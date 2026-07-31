"""Config schema validation: a malformed config.json (wrong value TYPE) silently
breaks search/limits today. Config.validate() surfaces it loudly at boot without
crashing (the file is gitignored live data, so validation warns — never raises).
"""
import json

from config import Config


def _cfg(tmp_path, data):
    p = tmp_path / "config.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return Config(str(p))


def test_validate_flags_wrong_type(tmp_path):
    cfg = _cfg(tmp_path, {"search": {"vector_search_k": "6"}})   # str, should be int
    problems = cfg.validate()
    assert any("vector_search_k" in p for p in problems), problems


def test_validate_clean_for_correct_types(tmp_path):
    cfg = _cfg(tmp_path, {"search": {"vector_search_k": 6, "relevance_threshold": 1.3}})
    assert cfg.validate() == []


def test_validate_skips_unset_keys(tmp_path):
    # An unset key falls back to the code default — not a problem to report.
    cfg = _cfg(tmp_path, {"search": {}})
    assert cfg.validate() == []


def test_validate_accepts_int_or_float_for_threshold(tmp_path):
    cfg = _cfg(tmp_path, {"search": {"relevance_threshold": 1}})   # int is fine for a float field
    assert cfg.validate() == []
