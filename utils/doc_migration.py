"""ย้ายโครงเอกสารเก่า (manual/) ไปโครงใหม่ (Documents/) — ครั้งเดียวตอน boot.

โครงเก่า: manual/<doc_type>/<brand>/<model>/<category>/*.pdf
โครงใหม่: Documents/<brand>/<model>/<kind>/<category>/*.pdf  (kind = Manual/Knowledge)

โครงต่างกันที่ระดับ path (เพิ่ม kind, ตัด doc_type) จึง "พัก" ไฟล์เก่าไว้ใน manual_legacy/
ให้ผู้ใช้ย้าย/ลบเองแทนการเดา migrate อัตโนมัติ. ทำงานครั้งเดียว + idempotent.
"""
import os
from config import config
from utils.logger import logger


def migrate_documents_layout() -> None:
    """สลับ manual_dir -> 'Documents' และพัก manual/ เดิมไป manual_legacy/. idempotent."""
    manual_dir = config.get("manuals.manual_dir")

    # ทำเสร็จแล้ว / ติดตั้งใหม่ (ชี้ Documents อยู่แล้ว) — แค่ให้ dir มีอยู่
    if os.path.basename(os.path.normpath(manual_dir)) == "Documents":
        os.makedirs(manual_dir, exist_ok=True)
        return

    legacy = "manual_legacy"
    # พักไฟล์เก่าเฉพาะเมื่อ manual/ ยังอยู่ และยังไม่เคยพัก และยังไม่มี Documents/
    if os.path.isdir(manual_dir) and not os.path.isdir(legacy) and not os.path.isdir("Documents"):
        try:
            os.rename(manual_dir, legacy)
            logger.warning(f"Parked old '{manual_dir}/' -> '{legacy}/' (จัดการ/ลบเองได้)")
        except Exception as e:
            logger.error(f"Park old manual dir failed: {e}")

    os.makedirs("Documents", exist_ok=True)
    try:
        config.set("manuals.manual_dir", "Documents")
        logger.info("Switched manuals.manual_dir -> 'Documents'")
    except Exception as e:
        logger.error(f"Switch manual_dir failed: {e}")
