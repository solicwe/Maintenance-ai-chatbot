import os
from config import config
from engines.document_processor import (
    _collection_name, _category_from_path, _is_embedded_for, _mark_embedded,
)


def test_collection_name_basic():
    assert _collection_name("Robot Controller", "Kawasaki", "T Controller") == \
        "Robot_Controller_Kawasaki_T_Controller"


def test_collection_name_sanitizes_and_bounds():
    name = _collection_name("a/b", "x", "y")          # path separators stripped
    assert "/" not in name and len(name) >= 3
    long = _collection_name("X" * 80, "Y" * 80, "Z" * 80)
    assert len(long) <= 63                             # Chroma's limit


def test_category_from_path():
    # โครง: <manual_dir>/<doc_type>/<brand>/<model>/<kind>/<category>/<file>
    md = config.get("manuals.manual_dir", "manual")
    with_cat = os.path.join(md, "Robot Controller", "Kawasaki", "T Controller", "Manual", "Electrical", "f.pdf")
    assert _category_from_path(with_cat) == "Electrical"
    no_cat = os.path.join(md, "Robot Controller", "Kawasaki", "T Controller", "Manual", "f.pdf")
    assert _category_from_path(no_cat) == ""


def test_embedded_per_provider_independent():
    # Bookkeeping stays generic per store name (only "local" exists now).
    e = {"status": "uploaded", "embedded": {}}
    _mark_embedded(e, "local", chunks=8, collection="C")
    assert _is_embedded_for(e, "local") is True
    assert _is_embedded_for(e, "other") is False
    assert e["embedded"]["local"]["chunks"] == 8


def test_legacy_processed_entry_no_longer_counts_as_embedded():
    # The cloud era is gone: an old global status='processed' WITHOUT the embedded
    # dict must read as NOT embedded (it will re-embed on the next Process) — the
    # legacy "counts as cloud" special-case was removed with the cloud provider.
    legacy = {"status": "processed", "chunks": 5, "collection": "C"}
    assert _is_embedded_for(legacy, "local") is False
    assert _is_embedded_for(legacy, "cloud") is False
    # Processing it on local just records local — no phantom cloud slot appears.
    _mark_embedded(legacy, "local", chunks=7, collection="C")
    assert set(legacy["embedded"]) == {"local"}
    assert legacy["embedded"]["local"]["chunks"] == 7
