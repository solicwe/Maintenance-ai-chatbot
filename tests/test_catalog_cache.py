"""_load_catalog ต้องไม่อ่าน catalog.json จากดิสก์ซ้ำทุก call (ถูกเรียกแทบทุก
request ของ /documents) — cache ตาม (mtime,size) แต่ "ผลลัพธ์ต้องเป็น object สด"
ทุกครั้ง เพราะ caller เดิม mutate ผลลัพธ์แล้วค่อย save (ห้าม leak ข้าม caller)."""
import json
import os

import pytest

from config import config
from engines.document_processor import _base


@pytest.fixture
def cat_dir(tmp_path, monkeypatch):
    monkeypatch.setitem(config.config["manuals"], "manual_dir", str(tmp_path))
    p = tmp_path / "catalog.json"
    p.write_text(json.dumps([{"id": "1", "filename": "a.pdf", "embedded": {}}]), encoding="utf-8")
    return p


def test_second_load_hits_cache_not_disk(cat_dir, monkeypatch):
    assert _base._load_catalog()[0]["id"] == "1"
    real_open = open
    reads = []

    def spy_open(path, *a, **k):
        if str(path) == str(cat_dir):
            reads.append(path)
        return real_open(path, *a, **k)

    monkeypatch.setattr("builtins.open", spy_open)
    assert _base._load_catalog()[0]["id"] == "1"
    assert reads == []                     # ไฟล์ไม่เปลี่ยน → ไม่อ่านดิสก์ซ้ำ


def test_mutating_result_does_not_leak_into_next_load(cat_dir):
    first = _base._load_catalog()
    first[0]["status"] = "MUTATED"
    first[0]["embedded"]["local"] = {"chunks": 9}
    second = _base._load_catalog()
    assert "status" not in second[0] and second[0]["embedded"] == {}


def test_save_invalidates_cache(cat_dir):
    _base._load_catalog()
    _base._save_catalog([{"id": "2", "filename": "b.pdf"}])
    assert [e["id"] for e in _base._load_catalog()] == ["2"]


def test_external_write_detected(cat_dir):
    _base._load_catalog()
    cat_dir.write_text(json.dumps([{"id": "3"}]), encoding="utf-8")
    os.utime(cat_dir)                      # กันเคส mtime ละเอียดไม่พอ
    assert [e["id"] for e in _base._load_catalog()] == ["3"]


def test_missing_file_returns_empty(cat_dir):
    _base._load_catalog()
    os.remove(cat_dir)
    assert _base._load_catalog() == []
