"""Bulk QR-label PDF for the machine hub (no AI, no new dependencies).

A4 grid of cut-out labels — 3×4 ต่อหน้า, แต่ละช่อง = QR (permalink เดียวกับ
โมดัล QR เดี่ยว) + MC Code + ชื่อเครื่อง + shop, มีเส้นประไว้ตัดตามรอย.

Thai text: embeds a Windows system font that has Thai glyphs (Leelawadee UI →
Tahoma — the app targets Windows dev/server). If neither exists (e.g. CI on
Linux), labels fall back to Helvetica and non-Latin characters are dropped so
the export still works (QR + MC Code are the essential parts).
"""
import io
import os

from utils.logger import logger

# Grid: 3×4 labels per A4 portrait page.
_PAGE_W, _PAGE_H = 595, 842
_MARGIN = 21
COLS, ROWS = 3, 4
PER_PAGE = COLS * ROWS

# เพดานต่อ "หนึ่งไฟล์/หนึ่ง request" — วัดจริง: 300 ใบ ≈ 4s/1MB, 500 ≈ 7s,
# 1000 ≈ 23s (โตไม่เชิงเส้น) → 300 คือจุดที่ request สั้นพอไม่บล็อก threadpool.
# เกินกว่านี้หน้าเว็บจะ "แบ่งเป็นหลายไฟล์" ให้อัตโนมัติ (chunk ละ MAX_PER_FILE).
# ถ้าแก้ค่านี้ ให้แก้ QR_PDF_CAP ใน templates/machines.html ให้ตรงกันด้วย.
MAX_PER_FILE = 300
_CELL_W = (_PAGE_W - 2 * _MARGIN) / COLS
_CELL_H = (_PAGE_H - 2 * _MARGIN) / ROWS
_QR_SIZE = 128

# Windows fonts with Thai coverage, best first (+ bold variants for the MC Code line).
_THAI_FONTS = (r"C:\Windows\Fonts\leelawui.ttf", r"C:\Windows\Fonts\tahoma.ttf")
_THAI_FONTS_BOLD = (r"C:\Windows\Fonts\leelauib.ttf", r"C:\Windows\Fonts\tahomabd.ttf")


def _first_existing(paths):
    for p in paths:
        if os.path.exists(p):
            return p
    return None


def _thai_fontfile():
    return _first_existing(_THAI_FONTS)


def _qr_png(data: str) -> bytes:
    import qrcode
    qr = qrcode.QRCode(box_size=6, border=2,
                       error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(data)
    qr.make(fit=True)
    buf = io.BytesIO()
    qr.make_image().save(buf, format="PNG")
    return buf.getvalue()


def build_qr_pdf(machines: list, link_for) -> bytes:
    """PDF bytes: one QR label per machine ({mc_code, name, shop}), 12 ต่อหน้า.
    `link_for(mc_code)` returns the permalink encoded in the QR."""
    import fitz

    fontfile = _thai_fontfile()
    font = fitz.Font(fontfile=fontfile) if fontfile else fitz.Font("helv")
    fontname = "thai" if fontfile else "helv"   # helv = built-in, no registration needed
    # MC Code line uses the BOLD face so it reads at a glance on the machine.
    boldfile = _first_existing(_THAI_FONTS_BOLD) if fontfile else None
    bold = fitz.Font(fontfile=boldfile) if boldfile else (fitz.Font("hebo") if not fontfile else font)
    boldname = "thaib" if boldfile else ("hebo" if not fontfile else fontname)

    def _fit(fnt, text: str, size: float, max_w: float) -> str:
        """Truncate text (with …) to fit max_w at the given font size."""
        text = str(text or "")
        if not fontfile:   # helv can't encode Thai — keep Latin-ish chars only
            text = "".join(ch for ch in text if ord(ch) < 0x0E00)
        if fnt.text_length(text, fontsize=size) <= max_w:
            return text
        while text and fnt.text_length(text + "…", fontsize=size) > max_w:
            text = text[:-1]
        return (text + "…") if text else ""

    def _center(page, y: float, text: str, size: float, cx: float, max_w: float, color,
                use_bold: bool = False):
        fnt, name = (bold, boldname) if use_bold else (font, fontname)
        text = _fit(fnt, text, size, max_w)
        if not text:
            return
        w = fnt.text_length(text, fontsize=size)
        page.insert_text((cx - w / 2, y), text, fontname=name, fontsize=size, color=color)

    doc = fitz.open()
    page = None
    for i, m in enumerate(machines):
        slot = i % PER_PAGE
        if slot == 0:
            page = doc.new_page(width=_PAGE_W, height=_PAGE_H)
            if fontfile:
                page.insert_font(fontname=fontname, fontfile=fontfile)
            if boldfile:
                page.insert_font(fontname=boldname, fontfile=boldfile)

        col, row = slot % COLS, slot // COLS
        x0 = _MARGIN + col * _CELL_W
        y0 = _MARGIN + row * _CELL_H
        cx = x0 + _CELL_W / 2

        # Cut guide (light dashed border).
        page.draw_rect(fitz.Rect(x0 + 2, y0 + 2, x0 + _CELL_W - 2, y0 + _CELL_H - 2),
                       color=(0.8, 0.8, 0.8), width=0.5, dashes="[2 2] 0")

        # QR centred near the top of the cell.
        qx0 = cx - _QR_SIZE / 2
        qy0 = y0 + 10
        try:
            page.insert_image(fitz.Rect(qx0, qy0, qx0 + _QR_SIZE, qy0 + _QR_SIZE),
                              stream=_qr_png(link_for(m.get("mc_code", ""))))
        except Exception as e:   # one bad code must not kill the whole sheet
            logger.warning(f"QR render failed for {m.get('mc_code')}: {e}")

        max_w = _CELL_W - 16
        # MC Code เด่นสุด: ตัวหนา ใหญ่ อ่านได้จากระยะไกล (คือเลขที่ช่างใช้ชี้เครื่อง)
        _center(page, qy0 + _QR_SIZE + 16, m.get("mc_code", ""), 14, cx, max_w, (0, 0, 0), use_bold=True)
        _center(page, qy0 + _QR_SIZE + 30, m.get("name", ""), 8.5, cx, max_w, (0.2, 0.2, 0.2))
        _center(page, qy0 + _QR_SIZE + 42, m.get("shop", ""), 7.5, cx, max_w, (0.45, 0.45, 0.45))

    if doc.page_count == 0:
        doc.new_page(width=_PAGE_W, height=_PAGE_H)
    try:
        doc.subset_fonts()          # embed only the glyphs actually used
    except Exception:
        pass
    return doc.tobytes(deflate=True, garbage=3)
