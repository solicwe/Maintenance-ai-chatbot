"""ทดสอบ data model ใหม่: kind (Manual/Knowledge), category ต่อ kind, และ tag.

isolate catalog ด้วยการ stub _load_catalog/_save_catalog เป็น list ในหน่วยความจำ
เพื่อไม่แตะ catalog.json จริง.
"""
import os

import pytest

from config import config
from engines.document_processor import catalog
from engines.document_processor import (
    _collection_name, _kind_category_from_path, categories_for, KINDS, CATEGORIES, TAGS,
)


def _doc_path(*parts):
    # โครงใหม่มี doc_type เป็นชั้นนอกสุด: <manual_dir>/<doc_type>/<brand>/<model>/<kind>/<category>
    return os.path.join(config.get("manuals.manual_dir"), "Robot Controller", *parts)


@pytest.fixture
def mem_catalog(monkeypatch):
    store: list = []
    monkeypatch.setattr(catalog, "_load_catalog", lambda: [dict(e) for e in store])
    monkeypatch.setattr(catalog, "_save_catalog",
                        lambda c: (store.clear(), store.extend(dict(e) for e in c)))
    return store


def test_kinds_and_categories_are_per_kind():
    assert set(KINDS) == {"Manual", "Knowledge"}
    assert categories_for("Manual") == CATEGORIES["Manual"]
    assert categories_for("Knowledge") == ["EIS", "Best Practice"]
    assert categories_for("bogus") == []


def test_collection_name_separates_kinds():
    # Manual กับ Knowledge ของรุ่นเดียวกันต้องเป็นคนละ collection
    a = _collection_name("Robot Controller", "Kawasaki", "T", "Manual")
    b = _collection_name("Robot Controller", "Kawasaki", "T", "Knowledge")
    assert a != b


def test_kind_category_from_path():
    k, c = _kind_category_from_path(_doc_path("Kawasaki", "T", "Manual", "Electrical", "f.pdf"))
    assert (k, c) == ("Manual", "Electrical")
    k2, c2 = _kind_category_from_path(_doc_path("Kawasaki", "T", "Knowledge", "f.pdf"))
    assert (k2, c2) == ("Knowledge", "")


def test_add_derives_kind_category_and_tag(mem_catalog):
    e = catalog.add_to_catalog(
        _doc_path("Kawasaki", "T", "Manual", "Electrical", "f.pdf"),
        "Kawasaki", "T", "Manual", tag="Mechanism")
    assert e["kind"] == "Manual"
    assert e["category"] == "Electrical"
    assert e["tag"] == "Mechanism"
    assert "Manual" in e["collection"]


def test_set_tag_and_docs_by_tag(mem_catalog):
    e = catalog.add_to_catalog(
        _doc_path("Kawasaki", "T", "Manual", "Electrical", "f.pdf"),
        "Kawasaki", "T", "Manual")
    assert catalog.set_tag(e["id"], "Mechanism") is True

    hits = catalog.docs_by_tag("Mechanism")
    assert len(hits) == 1 and hits[0]["id"] == e["id"]
    # scope ตาม brand/model ของแชท
    assert catalog.docs_by_tag("Mechanism", brand="Kawasaki", model="T")
    assert catalog.docs_by_tag("Mechanism", brand="Fanuc") == []
    # ล้าง tag
    assert catalog.set_tag(e["id"], "") is True
    assert catalog.docs_by_tag("Mechanism") == []


def test_set_tag_rejects_unknown(mem_catalog):
    e = catalog.add_to_catalog(
        _doc_path("Kawasaki", "T", "Manual", "Electrical", "f.pdf"),
        "Kawasaki", "T", "Manual")
    with pytest.raises(ValueError):
        catalog.set_tag(e["id"], "NotARealTag")
    assert "Mechanism" in TAGS


def test_set_tag_missing_doc_returns_false(mem_catalog):
    assert catalog.set_tag("no-such-id", "Mechanism") is False
