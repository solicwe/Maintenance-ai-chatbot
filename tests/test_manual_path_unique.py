"""ชื่อไฟล์คู่มือต้อง unique ทั้งต้นไม้ Documents/ — สัญญาของระบบอ้างอิงหน้า
(page-image/QR/chat sources) ใช้ "basename" เป็น key: ถ้าสองไฟล์ชื่อซ้ำกันคนละ
controller ระบบจะเสิร์ฟ/แคชหน้าไฟล์ผิดตัว. กันที่ต้นทาง (upload/rename) +
ตัว resolver ต้อง deterministic และเตือนเมื่อเจอต้นไม้เก่าที่ซ้ำอยู่แล้ว."""
import logging
import os

import pytest

from config import config
from engines import manual_images
from engines.document_processor import _base as dp_base
from engines.document_processor import ingest
from engines.error_table import context as et_context
from utils.exceptions import ProcessingError


@pytest.fixture
def docs_root(tmp_path, monkeypatch):
    monkeypatch.setitem(config.config["manuals"], "manual_dir", str(tmp_path))
    manual_images._invalidate_manual_paths()
    yield tmp_path
    manual_images._invalidate_manual_paths()


def _mk(root, rel):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"%PDF-1.4")
    return p


def test_resolver_is_deterministic_and_warns_on_duplicates(docs_root, caplog):
    # ต้นไม้เก่าที่มีชื่อซ้ำอยู่แล้ว: ต้องเลือกตัวเดิมเสมอ (เรียง path) + เตือน ops
    a = _mk(docs_root, "Robot Controller/Fanuc/A/Manual/Guide.pdf")
    _mk(docs_root, "Robot Controller/Kawasaki/T/Manual/Guide.pdf")
    with caplog.at_level(logging.WARNING):
        got = manual_images._find_manual_path("Guide.pdf")
    assert os.path.realpath(got) == os.path.realpath(str(a))   # sorted-first เสมอ
    assert any("Guide.pdf" in r.message and "Duplicate" in r.message for r in caplog.records)


def test_error_table_resolver_delegates_to_shared(docs_root, monkeypatch):
    # เดิมมี _find_manual_path สองก็อปปี้ (สอง cache, เสี่ยง diverge) — ต้องเหลือตัวเดียว
    monkeypatch.setattr(manual_images, "_find_manual_path", lambda b: "/SHARED/" + b)
    assert et_context._find_manual_path("x.pdf") == "/SHARED/x.pdf"


def test_upload_uniquifies_duplicate_basename_across_folders(docs_root):
    _mk(docs_root, "Robot Controller/Fanuc/A/Manual/Guide.pdf")
    # อัปโหลดชื่อเดียวกันไป "คนละรุ่น" → ต้องไม่ได้ basename ซ้ำ (เติม timestamp เหมือนเคสชนในโฟลเดอร์เดียวกัน)
    path = dp_base.save_uploaded_file(b"%PDF-1.4", "Guide.pdf",
                                      "Robot Controller", "Kawasaki", "T", "Manual")
    assert os.path.basename(path) != "Guide.pdf"
    assert os.path.basename(path).startswith("Guide_") and path.endswith(".pdf")


def test_rename_file_rejects_basename_taken_elsewhere(docs_root, monkeypatch):
    _mk(docs_root, "Robot Controller/Fanuc/A/Manual/Taken.pdf")
    f = _mk(docs_root, "Robot Controller/Kawasaki/T/Manual/Old.pdf")
    store = [{"id": "1", "filename": "Old.pdf", "file_path": str(f),
              "doc_type": "Robot Controller", "brand": "Kawasaki", "model": "T",
              "kind": "Manual", "category": "", "status": "uploaded", "chunks": 0, "embedded": {}}]
    monkeypatch.setattr(ingest, "_load_catalog", lambda: [dict(e) for e in store])
    monkeypatch.setattr(ingest, "_save_catalog", lambda c: (store.clear(), store.extend(c)))
    monkeypatch.setattr(ingest, "_delete_errors_by_source", lambda *a, **k: None)
    with pytest.raises(ProcessingError, match="มีไฟล์ชื่อนี้"):
        ingest.rename_path(str(f), "Taken.pdf")
    assert f.exists()                                          # ไม่มีอะไรถูกย้ายจริง
