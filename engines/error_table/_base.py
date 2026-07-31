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

import os
import time
import threading
from utils.atomic_io import write_json_atomic, read_json



ERROR_TABLE_XLSX = os.path.join("data", "error_table_list.xlsx")

PART_YA_PATH = os.path.join("data", "part_ya_map.json")

# Records the xlsx mtime of the last import so startup re-imports ONLY when the
# Excel actually changed (idempotent boot).
_IMPORT_MARKER = os.path.join("data", ".error_table_imported")

# Serializes the read-modify-write of part_ya_map.json (admin edits via the page).
_PART_YA_LOCK = threading.RLock()

# Serializes ALL writes to error_table_list.xlsx (error-row edits + Part→YA
# write-back), so two admin saves can't lose each other's update (openpyxl loads
# and saves the WHOLE workbook).
_XLSX_LOCK = threading.RLock()


_ERR_SHEET = "Kawasaki T Series Controller"

_PART_SHEET = "Part_List_Summary"


# (doc_type, brand, model) scope this Excel maps to — the "type" chosen on the
# main page. error_db is scoped by these so a shared code (e.g. W1012, which also
# exists for the S+ controller) doesn't collide.
T_SCOPE = {"doc_type": "Robot Controller", "brand": "Kawasaki", "model": "T Controller"}

# Actual manual PDF present in manual/ (catalog name) so the page-image renderer
# can find it. (The page NUMBER is unreliable — the image is located by searching
# the PDF for the literal code — so this just points at the right file.)
T_SOURCE_PDF = "T Troubleshooting Manual(90206-1049DE).pdf"



# ── Multi-controller registry (several controllers, each its own Excel) ─────
# Additive layer on top of the legacy single-T path above. The T controller is
# auto-registered to point at the existing data/error_table_list.xlsx, so nothing
# about the current behavior changes; new controllers get their own files under
# data/errorandYa/ (separate Error + YA xlsx per controller) and import to error_db.
# (Folder renamed from data/error_tables → data/errorandYa now that it holds both.)
ERROR_TABLES_DIR = os.path.join("data", "errorandYa")

REGISTRY_PATH = os.path.join(ERROR_TABLES_DIR, "registry.json")

_REGISTRY_LOCK = threading.RLock()



def scope_key(doc_type, brand, model) -> str:
    """Stable slug for a (doc_type, brand, model) scope, e.g. robot_controller__kawasaki__t_controller.
    Each field is slugged separately and joined with '__' so distinct scopes can't collide."""
    import re
    def _s(x):
        return re.sub(r"[^a-z0-9]+", "_", str(x or "").strip().lower()).strip("_")
    return "__".join(_s(x) for x in (doc_type, brand, model))



def _load_registry() -> dict:
    return read_json(REGISTRY_PATH, default={}) or {}



def _save_registry(reg: dict):
    os.makedirs(ERROR_TABLES_DIR, exist_ok=True)
    write_json_atomic(REGISTRY_PATH, reg)



def ensure_registry() -> dict:
    """Create the registry dir and auto-register the legacy T Excel as the first
    controller (idempotent). Returns the registry dict."""
    with _REGISTRY_LOCK:
        os.makedirs(ERROR_TABLES_DIR, exist_ok=True)
        reg = _load_registry()
        tkey = scope_key(T_SCOPE["doc_type"], T_SCOPE["brand"], T_SCOPE["model"])
        if tkey not in reg and os.path.exists(ERROR_TABLE_XLSX):
            reg[tkey] = {
                **T_SCOPE, "file": ERROR_TABLE_XLSX, "error_sheet": _ERR_SHEET,
                "part_sheet": _PART_SHEET, "source_pdf": T_SOURCE_PDF,
                "part_ya_file": PART_YA_PATH, "legacy": True,
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "imported_mtime": "",
            }
            _save_registry(reg)
        return reg



# ── Separate-file model: Error and YA each live in their OWN xlsx per controller ──
# (newer than register_excel's single combined file). A controller's registry entry
# carries error_file (+error_sheet) and ya_xlsx (+part_sheet); _scope_xlsx / _scope_ya_xlsx
# resolve them, falling back to the legacy combined 'file'. Upload supports mode=replace
# (overwrite) or mode=append (merge new rows into the existing file, new wins on key).

def _registry_upsert(key, **fields):
    """Create-or-update a controller registry entry, preserving existing fields."""
    with _REGISTRY_LOCK:
        reg = ensure_registry()
        e = dict(reg.get(key) or {})
        e.update(fields)
        e.setdefault("legacy", False)
        e["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        reg[key] = e
        _save_registry(reg)
        return e



# ── Part → YA map (editable store) ─────────────────────────────────────
def _part_ya_path(scope: str | None = None) -> str:
    """Resolve the Part→YA JSON file for a controller scope_key.
    None / the legacy T scope → the global data/part_ya_map.json (unchanged behavior);
    any other registered controller → its own data/errorandYa/<key>__part_ya.json."""
    if not scope:
        return PART_YA_PATH
    e = ensure_registry().get(scope) or {}
    return e.get("part_ya_file") or PART_YA_PATH



def _scope_xlsx(scope: str | None = None) -> str:
    """The ERROR Excel file for a scope (None/legacy → the global error_table_list.xlsx).
    Prefers the separate 'error_file'; falls back to the combined 'file' (back-compat)."""
    if not scope:
        return ERROR_TABLE_XLSX
    e = ensure_registry().get(scope) or {}
    return e.get("error_file") or e.get("file") or ERROR_TABLE_XLSX



def _scope_ya_xlsx(scope: str | None = None) -> str:
    """The YA Excel file for a scope (None/legacy → the global error_table_list.xlsx).
    Prefers the separate 'ya_xlsx'; falls back to the combined 'file' (back-compat)."""
    if not scope:
        return ERROR_TABLE_XLSX
    e = ensure_registry().get(scope) or {}
    return e.get("ya_xlsx") or e.get("file") or ERROR_TABLE_XLSX



def _scope_part_sheet(scope: str | None = None) -> str:
    if not scope:
        return _PART_SHEET
    e = ensure_registry().get(scope) or {}
    return e.get("part_sheet") or _PART_SHEET



def _scope_error_sheet(scope: str | None = None) -> str:
    if not scope:
        return _ERR_SHEET
    e = ensure_registry().get(scope) or {}
    return e.get("error_sheet") or _ERR_SHEET
