"""ทดสอบ rename_path: เปลี่ยนชื่อไฟล์/โฟลเดอร์ใต้ Documents/ → สะท้อนดิสก์ + catalog.

isolate: ชี้ manual_dir ไป tmp, stub catalog ในหน่วยความจำ, ปิด error_db side-effect.
entry เป็น pending (chunks=0) → _delete_entry_vectors เป็น no-op (ไม่แตะ Chroma).
"""
import os

import pytest

from config import config
from engines.document_processor import ingest
from utils.exceptions import ProcessingError


@pytest.fixture
def docs_tree(tmp_path, monkeypatch):
    monkeypatch.setitem(config.config["manuals"], "manual_dir", str(tmp_path))
    store: list = []
    # _load_catalog ต้องคืน "สำเนา" ไม่ใช่ list ตัวจริง ไม่งั้น _save_catalog ที่ clear+extend
    # จะล้าง list เดียวกันที่ caller ถืออยู่ทิ้ง
    monkeypatch.setattr(ingest, "_load_catalog", lambda: [dict(e) for e in store])
    monkeypatch.setattr(ingest, "_save_catalog", lambda c: (store.clear(), store.extend(c)))
    monkeypatch.setattr(ingest, "_delete_errors_by_source", lambda *a, **k: None)
    return tmp_path, store


def _entry(fp, **kw):
    e = {"id": "1", "filename": os.path.basename(fp), "file_path": str(fp),
         "doc_type": "Robot Controller", "brand": "Kawasaki", "model": "T",
         "kind": "Manual", "category": "Electrical", "status": "uploaded",
         "chunks": 0, "embedded": {}}
    e.update(kw)
    return e


def test_rename_file_reflects_disk_and_catalog(docs_tree):
    root, store = docs_tree
    d = root / "Robot Controller" / "Kawasaki" / "T" / "Manual" / "Electrical"
    d.mkdir(parents=True)
    f = d / "old.pdf"
    f.write_bytes(b"%PDF-1.4")
    store.append(_entry(f))

    res = ingest.rename_path(str(f), "new.pdf")

    assert res["affected"] == 1 and res["is_dir"] is False
    assert not f.exists() and (d / "new.pdf").exists()
    e = store[0]
    assert e["filename"] == "new.pdf"
    assert os.path.basename(e["file_path"]) == "new.pdf"
    # ต้อง re-embed → กลับเป็น pending
    assert e["status"] == "uploaded" and e["chunks"] == 0 and e["embedded"] == {}


def test_rename_file_forces_pdf_suffix(docs_tree):
    root, store = docs_tree
    d = root / "Robot Controller" / "Kawasaki" / "T" / "Manual" / "Electrical"
    d.mkdir(parents=True)
    f = d / "old.pdf"
    f.write_bytes(b"%PDF-1.4")
    store.append(_entry(f))
    ingest.rename_path(str(f), "renamed")   # ไม่ใส่ .pdf
    assert (d / "renamed.pdf").exists()


def test_rename_folder_repaths_children(docs_tree):
    root, store = docs_tree
    d = root / "Robot Controller" / "Kawasaki" / "T" / "Manual" / "Electrical"
    d.mkdir(parents=True)
    f = d / "a.pdf"
    f.write_bytes(b"%PDF-1.4")
    store.append(_entry(f))

    res = ingest.rename_path(str(d), "Power")

    assert res["is_dir"] is True and res["affected"] == 1
    newf = root / "Robot Controller" / "Kawasaki" / "T" / "Manual" / "Power" / "a.pdf"
    assert newf.exists() and not f.exists()
    e = store[0]
    assert os.path.normpath(e["file_path"]) == os.path.normpath(str(newf))
    # category คำนวณใหม่จาก path; kind คงเดิม; collection คำนวณใหม่
    assert e["category"] == "Power" and e["kind"] == "Manual"
    assert e["status"] == "uploaded"
    # REGRESSION: doc_type/brand/model must stay correct after the path changes.
    # (off-by-one after doc_type was added to the path once set brand=doc_type,
    # model=brand — corrupting the scope + RAG collection.)
    assert e["doc_type"] == "Robot Controller" and e["brand"] == "Kawasaki" and e["model"] == "T"


def test_rename_brand_folder_updates_brand_and_collection(docs_tree):
    root, store = docs_tree
    d = root / "Robot Controller" / "Kawasaki" / "T" / "Manual" / "Electrical"
    d.mkdir(parents=True)
    (d / "a.pdf").write_bytes(b"%PDF-1.4")
    store.append(_entry(d / "a.pdf"))
    ingest.rename_path(str(root / "Robot Controller" / "Kawasaki"), "Kawa")  # rename the BRAND folder
    e = store[0]
    assert e["doc_type"] == "Robot Controller" and e["brand"] == "Kawa" and e["model"] == "T"
    assert "kawa" in e["collection"].lower() and "robot" in e["collection"].lower()


def test_rename_rejects_traversal_and_separators(docs_tree):
    root, store = docs_tree
    d = root / "Robot Controller" / "Kawasaki" / "T" / "Manual" / "Electrical"
    d.mkdir(parents=True)
    f = d / "x.pdf"
    f.write_bytes(b"%PDF-1.4")
    store.append(_entry(f))
    with pytest.raises(ProcessingError):
        ingest.rename_path(str(f), "../evil.pdf")
    with pytest.raises(ProcessingError):
        ingest.rename_path(str(f), "a/b.pdf")


def test_rename_accepts_catalog_relative_path(tmp_path, monkeypatch):
    # เคสจริง: catalog เก็บ file_path เป็น relative ที่ขึ้นต้นด้วย manual_dir ("Documents/..")
    # rename_path ต้องไม่ไป join manual_dir ซ้ำจนกลายเป็น "Documents/Documents/.."
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(config.config["manuals"], "manual_dir", "Documents")   # relative
    store: list = []
    monkeypatch.setattr(ingest, "_load_catalog", lambda: [dict(e) for e in store])
    monkeypatch.setattr(ingest, "_save_catalog", lambda c: (store.clear(), store.extend(c)))
    monkeypatch.setattr(ingest, "_delete_errors_by_source", lambda *a, **k: None)
    d = tmp_path / "Documents" / "Robot Controller" / "Kawasaki" / "T" / "Manual" / "Electrical"
    d.mkdir(parents=True)
    (d / "old.pdf").write_bytes(b"%PDF-1.4")
    fp_rel = os.path.join("Documents", "Robot Controller", "Kawasaki", "T", "Manual", "Electrical", "old.pdf")
    store.append(_entry(fp_rel, filename="old.pdf"))

    res = ingest.rename_path(fp_rel, "new.pdf")   # ส่ง file_path แบบที่ catalog เก็บ

    assert res["affected"] == 1
    assert (d / "new.pdf").exists() and not (d / "old.pdf").exists()


def test_rename_rejects_outside_root(docs_tree, tmp_path):
    with pytest.raises(ProcessingError):
        ingest.rename_path(str(tmp_path.parent / "outside.pdf"), "x.pdf")


def test_rename_rejects_existing_target(docs_tree):
    root, store = docs_tree
    d = root / "Robot Controller" / "Kawasaki" / "T" / "Manual" / "Electrical"
    d.mkdir(parents=True)
    (d / "a.pdf").write_bytes(b"%PDF-1.4")
    (d / "b.pdf").write_bytes(b"%PDF-1.4")
    store.append(_entry(d / "a.pdf"))
    with pytest.raises(ProcessingError):
        ingest.rename_path(str(d / "a.pdf"), "b.pdf")
