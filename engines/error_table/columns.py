"""Error-table (Excel) loader → error_db import + editable Part→YA map.

Single source of truth: ``data/error_table_list.xlsx``
  • sheet "Kawasaki T Series Controller" — per-code error table (T Controller)
  • sheet "Part_List_Summary"            — Replacement_Parts_Candidate → YA

What this module provides
  • seed/maintain ``data/part_ya_map.json`` (the editable Part→YA map the admin
    page edits by hand; YA links to MT_Part.PART_NO / BOM.Part_YA for stock),
  • import the error table into ``error_db.json`` (scoped to T Controller) so the
    Knowledge dashboard AND the AI use it — enriched with category / cause /
    countermeasure / replacement parts / manual page numbers.

All writes are atomic; the error_db import backs up first and only touches the
T Controller entry of each code (other controllers' entries are preserved).
"""





# ── Column resolution (robust against renamed / reordered headers) ─────────────
# The error sheet is read by header NAME (with common aliases) and the YA sheet by
# header NAME with a positional A/B fallback — so a sheet whose columns are renamed
# or reordered still maps correctly (or is flagged) instead of silently dropping
# data, which was the old behaviour (exact-header for error, positional for YA).
_ERROR_COL_ALIASES = {
    "code": ("Code", "Error_Code", "Error Code", "Alarm_Code"),
    "error_message": ("Error_Message", "Error Message", "Message", "Alarm_Message", "Alarm Message"),
    "main_cause": ("Main_Cause", "Main Cause", "Cause"),
    "countermeasure": ("Countermeasure", "Counter_Measure", "Counter Measure", "Remedy", "Solution", "Action"),
    "type": ("Type",),
    "category": ("Category",),
    "detail_page": ("Detail_PDF_Page", "Detail_Page", "Detail Page", "Page"),
    "appendix_page": ("Appendix_PDF_Page", "Appendix_Page", "Appendix Page"),
    "replacement_parts": ("Replacement_Parts_Candidate", "Replacement_Parts", "Replacement Parts", "Parts", "Candidate"),
}



def _header_index(hdr, *names, default=None):
    """0-based index of the FIRST header in `names` (case/space-insensitive), else default."""
    lower = {str(h).strip().lower(): i for i, h in enumerate(hdr) if h is not None}
    for n in names:
        i = lower.get(n.strip().lower())
        if i is not None:
            return i
    return default



def _pick_part_columns(hdr) -> tuple:
    """(candidate_idx, ya_idx) for the YA (Part_List_Summary) sheet — by header name,
    falling back to the legacy positional A=candidate / B=YA when unrecognized."""
    cand = _header_index(hdr, *_ERROR_COL_ALIASES["replacement_parts"], default=0)
    ya = _header_index(hdr, "YA", "Part_YA", "YA_No", "YA_Number", "Part YA", default=1)
    return cand, ya



def _alias_get(d: dict, field: str):
    """Value from a row dict by canonical `field`, tolerating aliased header spellings."""
    aliases = _ERROR_COL_ALIASES.get(field, (field,))
    lower = {str(k).strip().lower(): v for k, v in d.items() if k is not None}
    for name in aliases:
        v = lower.get(name.strip().lower())
        if v is not None:
            return v
    return None



def _missing_error_columns(hdr) -> list:
    """Expected CONTENT columns (beyond Code) absent from this header — for a warning
    so the admin knows the import will be thin instead of it failing silently."""
    present = {str(h).strip().lower() for h in hdr if h is not None}
    missing = []
    for field in ("error_message", "main_cause", "countermeasure"):
        if not any(a.strip().lower() in present for a in _ERROR_COL_ALIASES[field]):
            missing.append(field)
    return missing



def _parse_part_rows(rows) -> list:
    """[(candidate, ya)] from YA-sheet rows (rows[0] = header). Columns resolved by
    header name (positional A/B fallback); YA kept only when it looks like a YA code."""
    if not rows:
        return []
    ci, yi = _pick_part_columns(rows[0])
    out = []
    for r in rows[1:]:
        cand = str(r[ci]).strip() if r and ci is not None and ci < len(r) and r[ci] else ""
        ya = str(r[yi]).strip() if r and yi is not None and yi < len(r) and r[yi] else ""
        if cand:
            out.append((cand, ya if ya.upper().startswith("YA") else ""))
    return out



def _rows_from_xlsx(path: str, sheet: str) -> list:
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet] if sheet in wb.sheetnames else wb[wb.sheetnames[0]]
    hdr = [c.value for c in ws[1]]
    rows = []
    for r in ws.iter_rows(min_row=2, values_only=True):
        d = {hdr[i]: r[i] for i in range(len(hdr))}
        if d.get("Code"):
            rows.append(d)
    return rows



def _split_parts(s) -> list:
    return [p.strip() for p in str(s or "").split(";") if p.strip()]



def _compose_context(d: dict) -> str:
    parts = []
    for label, field in (("Error message", "error_message"), ("Category", "category"),
                         ("Main cause", "main_cause"), ("Countermeasure", "countermeasure"),
                         ("Replacement parts", "replacement_parts")):
        v = _alias_get(d, field)
        if v and str(v).strip():
            parts.append(f"{label}: {str(v).strip()}")
    return "\n".join(parts)
