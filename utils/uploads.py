"""Shared upload helpers used by the document, breakdown, and MC upload endpoints
(and by routers/documents). Kept here so no single route group owns them."""
import io
import os
import zipfile

# Max upload size for admin upload endpoints (bounds memory). Override via env (MB).
MAX_UPLOAD_BYTES = int(os.getenv("MTNBOT_MAX_UPLOAD_MB", "200")) * 1024 * 1024

# A small .xlsx that expands to gigabytes (zip bomb) would exhaust memory in
# openpyxl. Cap the TOTAL uncompressed size before parsing.
MAX_XLSX_UNCOMPRESSED = 300 * 1024 * 1024   # 300 MB


def is_excel_bytes(b: bytes) -> bool:
    """True if the bytes look like a real .xlsx (ZIP) or legacy .xls (OLE) file."""
    return b[:4] == b"PK\x03\x04" or b[:8].startswith(b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1")


def xlsx_uncompressed_ok(b: bytes, limit: int = MAX_XLSX_UNCOMPRESSED) -> bool:
    """False if an .xlsx's total UNCOMPRESSED size exceeds `limit` (zip-bomb guard).

    Legacy .xls / non-zip bytes return True (let the parser decide) — this only
    defends the zip-based .xlsx path.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(b)) as z:
            total = sum(i.file_size for i in z.infolist())
        return total <= limit
    except Exception:
        return True
