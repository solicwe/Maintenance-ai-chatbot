"""Separate-file model: Error and YA each live in their OWN xlsx per controller,
uploadable with mode=replace or mode=append (merge). Isolated temp dirs — no error_db.
"""
import io
import os
import openpyxl
import pytest
from engines import error_table as et


@pytest.fixture
def iso(tmp_path, monkeypatch):
    d = tmp_path / "et"
    d.mkdir()
    # Patch on _base — where core.py + _base actually read these (via _base.X). The
    # package re-export `et.X` is NEVER read by the code, so patching it was a no-op
    # that leaked writes into the REAL data/errorandYa/ (the junk 'D/B/M' controller +
    # plc__t__m files). Other error_table tests correctly patch et._base too.
    monkeypatch.setattr(et._base, "ERROR_TABLES_DIR", str(d))
    monkeypatch.setattr(et._base, "REGISTRY_PATH", str(d / "registry.json"))
    monkeypatch.setattr(et._base, "PART_YA_PATH", str(tmp_path / "pya.json"))
    monkeypatch.setattr(et._base, "ERROR_TABLE_XLSX", str(d / "none.xlsx"))  # no legacy T auto-register
    et._save_registry({})
    return et


def _ya_bytes(rows):
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Part_List_Summary"
    ws.append(["Replacement_Parts_Candidate", "YA"])
    for r in rows:
        ws.append(r)
    b = io.BytesIO(); wb.save(b); return b.getvalue()


def _err_bytes(rows):
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Sheet"
    ws.append(["Code", "Error_Message"])
    for r in rows:
        ws.append(r)
    b = io.BytesIO(); wb.save(b); return b.getvalue()


def test_ya_is_its_own_file_replace_then_append(iso):
    iso.register_ya_excel("PLC", "T", "M", _ya_bytes([["A", "YA1"], ["B", ""]]), mode="replace")
    k = iso.scope_key("PLC", "T", "M")
    assert iso._scope_ya_xlsx(k).endswith("__ya.xlsx") and os.path.exists(iso._scope_ya_xlsx(k))
    assert {c: v["ya"] for c, v in iso.load_part_ya(k).items()} == {"A": "YA1", "B": ""}
    # append: fill B from the file, add C, and an EMPTY cell must NOT blank A's existing YA
    iso.register_ya_excel("PLC", "T", "M", _ya_bytes([["B", "YA2"], ["C", "YA3"], ["A", ""]]), mode="append")
    assert {c: v["ya"] for c, v in iso.load_part_ya(k).items()} == {"A": "YA1", "B": "YA2", "C": "YA3"}


def test_error_is_its_own_file(iso, monkeypatch):
    monkeypatch.setattr(iso, "import_scope", lambda k: {"added": 0, "updated": 0, "total_codes": 0})
    iso.register_error_excel("PLC", "T", "M", _err_bytes([["W1", "msg"]]), mode="replace", error_sheet="Sheet")
    k = iso.scope_key("PLC", "T", "M")
    assert iso._scope_xlsx(k).endswith("__error.xlsx") and os.path.exists(iso._scope_xlsx(k))
    rows = iso.load_error_rows_for(k)
    assert len(rows) == 1 and rows[0]["Code"] == "W1"
    # error file and ya file are DIFFERENT paths (separated)
    assert iso._scope_xlsx(k) != iso._scope_ya_xlsx(k)


def test_scope_resolvers_backcompat(iso):
    # legacy combined entry (only 'file') resolves for BOTH error and ya
    iso._save_registry({"x": {"doc_type": "D", "brand": "B", "model": "M", "file": "/combined.xlsx"}})
    assert iso._scope_xlsx("x") == "/combined.xlsx" and iso._scope_ya_xlsx("x") == "/combined.xlsx"
    # separate-file entry resolves each independently
    iso._save_registry({"y": {"doc_type": "D", "brand": "B", "model": "M",
                              "error_file": "/e.xlsx", "ya_xlsx": "/y.xlsx"}})
    assert iso._scope_xlsx("y") == "/e.xlsx" and iso._scope_ya_xlsx("y") == "/y.xlsx"
