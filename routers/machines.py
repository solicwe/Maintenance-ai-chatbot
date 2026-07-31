"""Machine hub JSON API (/api/machines*).

Backs the /machines page. The machine LIST is the read-only SQL mirror (MC list),
so machines are never created/deleted here — only the CONTROLLERS assigned to a
machine are editable (admin). MC_Code is the stable key and the QR target.

  GET  /api/machines?q=&offset=&limit=&shop=&linked=   list (user) — filterable
  GET  /api/machines/shops                  distinct shops for the filter (user)
  GET  /api/machines/{mc_code}              one machine + its controllers (user)
  PUT  /api/machines/{mc_code}/controllers  set controllers (admin — by omission
                                            from auth.is_user_allowed)
  POST /api/machines/bulk-controllers       assign controllers to MANY machines (admin)
  POST /api/machines/qr-pdf                 bulk QR labels as a PDF (admin)
"""
import re
from typing import List

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel

from utils.logger import logger
from engines import machine_store

router = APIRouter()


class ControllerIn(BaseModel):
    doc_type: str = ""
    brand: str = ""
    model: str = ""


class ControllersIn(BaseModel):
    controllers: List[ControllerIn] = []


class BulkControllersIn(BaseModel):
    mcs: List[str] = []
    controllers: List[ControllerIn] = []
    mode: str = "add"          # add = ผูกเพิ่มจากของเดิม · replace = ทับทั้งชุด


class QrPdfIn(BaseModel):
    origin: str = ""           # e.g. "http://server:8777" (+ root path) จากเบราว์เซอร์
    mcs: List[str] = []        # explicit selection; empty → ใช้ตัวกรองด้านล่าง
    q: str = ""
    shop: str = ""
    line: str = ""
    process: str = ""
    family: str = ""
    doc_code: str = ""
    rank: str = ""
    linked: str = ""           # "1" เฉพาะที่ผูกแล้ว · "0" ยังไม่ผูก · "" ทั้งหมด


# http(s) origin only — no javascript:/data: and no whitespace/quotes in the QR link.
_ORIGIN_RX = re.compile(r"^https?://[^\s\"'<>\\]+$")


@router.get("/api/machines")
def machines_list(q: str = "", offset: int = 0, limit: int = 24, linked: str = "",
                  shop: str = "", line: str = "", process: str = "",
                  family: str = "", doc_code: str = "", rank: str = ""):
    """Machine list from the MC mirror — searchable + filterable + paginated (user)."""
    return machine_store.list_mc(q=q, offset=offset, limit=limit, linked=linked,
                                 shop=shop, line=line, process=process,
                                 family=family, doc_code=doc_code, rank=rank)


# NOTE: static paths declared BEFORE /api/machines/{mc_code} so they are not
# captured as an MC code.
@router.get("/api/machines/shops")
def machines_shops():
    """Distinct shop names (the table's shop filter). User-allowed (GET)."""
    return {"shops": machine_store.shops()}


@router.get("/api/machines/codes")
def machines_codes(q: str = "", linked: str = "",
                   shop: str = "", line: str = "", process: str = "",
                   family: str = "", doc_code: str = "", rank: str = ""):
    """Every MC_Code matching the filters (สำหรับ "เลือกทั้งหมดข้ามหน้า" และการแบ่ง
    chunk ของ QR export). Cap 20k = กันเผื่อเกินจำนวนเครื่องทั้งโรงงาน (~12.4k)."""
    rows = machine_store.resolve_mcs(q=q, linked=linked, shop=shop, line=line,
                                     process=process, family=family,
                                     doc_code=doc_code, rank=rank, cap=20000)
    return {"codes": [m["mc_code"] for m in rows], "count": len(rows)}


@router.get("/api/machines/facets")
def machines_facets(q: str = "", linked: str = "",
                    shop: str = "", line: str = "", process: str = "",
                    family: str = "", doc_code: str = "", rank: str = ""):
    """Cascading dropdown options ({field: [[value, count], ...]}) for the filter
    bar — each field's options reflect the OTHER active filters. User-allowed."""
    return machine_store.facets(q=q, linked=linked, shop=shop, line=line,
                                process=process, family=family,
                                doc_code=doc_code, rank=rank)


@router.post("/api/machines/bulk-controllers")
def machines_bulk_controllers(body: BulkControllersIn):
    """Assign the same controllers to many machines at once (admin) — the
    "ติ้กหลายเครื่องแล้วผูกทีเดียว" path of the machines table."""
    mode = body.mode if body.mode in ("add", "replace") else "add"
    updated = machine_store.bulk_set_controllers(
        body.mcs, [c.model_dump() for c in body.controllers], mode=mode)
    if updated == 0:
        raise HTTPException(status_code=404, detail="ไม่พบเครื่องที่เลือกใน MC list")
    return {"status": "success", "updated": updated,
            "message": f"ผูกตัวควบคุมให้ {updated} เครื่องแล้ว"}


@router.post("/api/machines/qr-pdf")
def machines_qr_pdf(body: QrPdfIn):
    """Bulk QR labels as one PDF (admin): explicit mcs, or every machine matching
    the filters. 12 ใบ/หน้า A4, ไฟล์ละไม่เกิน qr_export.MAX_PER_FILE — เกินกว่านั้น
    หน้าเว็บ chunk แล้วเรียกซ้ำเป็นหลายไฟล์เอง (ดู exportPdf ใน machines.html)."""
    from engines import qr_export
    origin = (body.origin or "").strip().rstrip("/")
    if not origin or len(origin) > 200 or not _ORIGIN_RX.match(origin):
        raise HTTPException(status_code=400, detail="origin ไม่ถูกต้อง")
    rows = machine_store.resolve_mcs(mcs=body.mcs or None, q=body.q, linked=body.linked,
                                     shop=body.shop, line=body.line, process=body.process,
                                     family=body.family, doc_code=body.doc_code,
                                     rank=body.rank, cap=qr_export.MAX_PER_FILE)
    if not rows:
        raise HTTPException(status_code=404, detail="ไม่มีเครื่องจักรตามเงื่อนไขที่เลือก")
    from urllib.parse import quote
    try:
        pdf = qr_export.build_qr_pdf(rows, lambda code: f"{origin}/machines?mc={quote(code)}")
    except Exception as e:
        logger.error(f"QR PDF export failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="สร้าง PDF ไม่สำเร็จ")
    logger.info(f"QR PDF exported: {len(rows)} machines")
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="qr-machines.pdf"'})


@router.get("/api/machines/{mc_code}")
def machine_detail(mc_code: str):
    """One machine (mirror fields + controllers). 404 if the MC_Code is unknown."""
    m = machine_store.get_mc(mc_code)
    if not m:
        raise HTTPException(status_code=404, detail="ไม่พบเครื่องจักรนี้")
    return m


@router.put("/api/machines/{mc_code}/controllers")
def machine_set_controllers(mc_code: str, body: ControllersIn):
    """Replace a machine's controllers (admin). The machine must exist in the mirror."""
    try:
        rec = machine_store.set_controllers(mc_code, [c.model_dump() for c in body.controllers])
    except KeyError:
        raise HTTPException(status_code=404, detail="ไม่พบเครื่องจักรนี้ใน MC list")
    except Exception as e:
        logger.error(f"Set controllers failed for {mc_code}: {e}")
        raise HTTPException(status_code=500, detail="บันทึกตัวควบคุมไม่สำเร็จ")
    return {"status": "success", "message": "บันทึกตัวควบคุมแล้ว", "item": rec}
