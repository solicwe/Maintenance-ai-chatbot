"""ทดสอบ migrate_documents_layout: พัก manual/ เก่า -> manual_legacy/ แล้วสลับไป Documents/.

ใช้ config ชั่วคราวใน tmp + chdir เพื่อไม่แตะ singleton จริง/ไฟล์จริง.
"""
import json
import os

from config import Config
from utils import doc_migration


def _tmp_config(tmp_path, manual_dir):
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({"manuals": {"manual_dir": manual_dir}}), encoding="utf-8")
    return Config(config_file=str(cfg_file))


def test_migrate_parks_old_manual_and_switches(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # โครงเก่า: มี manual/ พร้อมไฟล์หนึ่ง
    (tmp_path / "manual" / "Kawasaki").mkdir(parents=True)
    (tmp_path / "manual" / "Kawasaki" / "x.pdf").write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(doc_migration, "config", _tmp_config(tmp_path, "manual"))

    doc_migration.migrate_documents_layout()

    assert os.path.isdir(tmp_path / "manual_legacy")          # ไฟล์เก่าถูกพัก
    assert (tmp_path / "manual_legacy" / "Kawasaki" / "x.pdf").exists()
    assert not os.path.isdir(tmp_path / "manual")             # ไม่เหลือ manual/
    assert os.path.isdir(tmp_path / "Documents")              # dir ใหม่ถูกสร้าง
    assert doc_migration.config.get("manuals.manual_dir") == "Documents"


def test_migrate_idempotent_when_already_documents(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(doc_migration, "config", _tmp_config(tmp_path, "Documents"))

    doc_migration.migrate_documents_layout()
    doc_migration.migrate_documents_layout()  # เรียกซ้ำต้องไม่พัง/ไม่สร้าง legacy

    assert os.path.isdir(tmp_path / "Documents")
    assert not os.path.isdir(tmp_path / "manual_legacy")


def test_migrate_no_clobber_when_documents_exists(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # ทั้ง manual/ (โครงเก่า) และ Documents/ มีอยู่แล้ว -> ห้ามพัก/ทับ แค่สลับ config
    (tmp_path / "manual").mkdir()
    (tmp_path / "Documents").mkdir()
    monkeypatch.setattr(doc_migration, "config", _tmp_config(tmp_path, "manual"))

    doc_migration.migrate_documents_layout()

    assert os.path.isdir(tmp_path / "manual")                 # คงไว้ (ไม่พัก)
    assert not os.path.isdir(tmp_path / "manual_legacy")
    assert doc_migration.config.get("manuals.manual_dir") == "Documents"
