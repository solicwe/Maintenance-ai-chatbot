"""Multi-controller error-table registry (Phase 2) — pure/offline.

Verifies the additive registry layer: scope slugs, auto-migration of the legacy
T Excel, per-controller row loading, and the upload (register_excel) validation +
save + registration — WITHOUT booting the app or mutating the real error_db
(import_scope is stubbed where needed).
"""
import io
import os
import openpyxl
import pytest
from engines import error_table as et


def _make_xlsx(path, sheet, codes):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(["Code", "Type", "Category", "Error_Message", "Main_Cause",
               "Countermeasure", "Replacement_Parts_Candidate", "Detail_PDF_Page", "Appendix_PDF_Page"])
    for c in codes:
        ws.append([c, "AS", "cat", "msg", "cause", "fix", "PartA; PartB", 10, 200])
    ws2 = wb.create_sheet("Part_List_Summary")
    ws2.append(["Candidate", "YA"])
    ws2.append(["PartA", "YA123"])
    wb.save(path)


@pytest.fixture
def reg_env(tmp_path, monkeypatch):
    d = tmp_path / "error_tables"
    monkeypatch.setattr(et._base, "ERROR_TABLES_DIR", str(d))
    monkeypatch.setattr(et._base, "REGISTRY_PATH", str(d / "registry.json"))
    legacy = tmp_path / "error_table_list.xlsx"
    _make_xlsx(str(legacy), et._ERR_SHEET, ["D0001", "D0002"])
    monkeypatch.setattr(et._base, "ERROR_TABLE_XLSX", str(legacy))
    return tmp_path


def test_scope_key_slug():
    assert et.scope_key("Robot Controller", "Kawasaki", "T Controller") == "robot_controller__kawasaki__t_controller"
    assert et.scope_key("PLC", "DemoPLC", "PCS") == "plc__demoplc__pcs"


def test_migration_registers_legacy_T(reg_env):
    reg = et.ensure_registry()
    tkey = et.scope_key(et.T_SCOPE["doc_type"], et.T_SCOPE["brand"], et.T_SCOPE["model"])
    assert tkey in reg and reg[tkey]["legacy"] is True
    assert any(c["scope_key"] == tkey for c in et.list_controllers())


def test_load_error_rows_for_T(reg_env):
    et.ensure_registry()
    tkey = et.scope_key(et.T_SCOPE["doc_type"], et.T_SCOPE["brand"], et.T_SCOPE["model"])
    rows = et.load_error_rows_for(tkey)
    assert {r["Code"] for r in rows} == {"D0001", "D0002"}


def test_register_excel_rejects_non_xlsx(reg_env, monkeypatch):
    monkeypatch.setattr(et.core, "import_scope", lambda k: {"added": 0, "updated": 0, "total_codes": 0})
    with pytest.raises(ValueError):
        et.register_excel("PLC", "DemoPLC", "PCS", b"this is not an xlsx")


def test_register_excel_rejects_missing_code_column(reg_env, monkeypatch):
    monkeypatch.setattr(et.core, "import_scope", lambda k: {})
    wb = openpyxl.Workbook(); wb.active.append(["Foo", "Bar"])
    b = io.BytesIO(); wb.save(b)
    with pytest.raises(ValueError):
        et.register_excel("PLC", "DemoPLC", "PCS", b.getvalue())


def test_register_excel_saves_and_registers(reg_env, monkeypatch):
    monkeypatch.setattr(et.core, "import_scope", lambda k: {"added": 1, "updated": 0, "total_codes": 1})
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "PCS Sheet"
    ws.append(["Code", "Error_Message"]); ws.append(["W0001", "x"])
    b = io.BytesIO(); wb.save(b)
    res = et.register_excel("PLC", "DemoPLC", "PCS", b.getvalue(), error_sheet="PCS Sheet", source_pdf="pcs.pdf")
    key = et.scope_key("PLC", "DemoPLC", "PCS")
    assert res["scope_key"] == key
    assert os.path.exists(os.path.join(et._base.ERROR_TABLES_DIR, key + ".xlsx"))
    assert any(c["scope_key"] == key for c in et.list_controllers())
    assert {r["Code"] for r in et.load_error_rows_for(key)} == {"W0001"}


def test_stats_sum_across_registered_controllers(monkeypatch):
    # REGRESSION: the Data-tab cards read knowledge_manager.get_stats(), which used
    # to gate the count on the LEGACY single xlsx existing — so with the new
    # registry (multiple controllers, no legacy file) it always showed 0. Stats must
    # now sum error_rows / part_ya_unmapped across ALL registered controllers.
    from engines import knowledge_manager as km
    fake = [
        {"scope_key": "t", "error_rows": 268, "part_ya_unmapped": 5},
        {"scope_key": "f", "error_rows": 2996, "part_ya_unmapped": 0},
    ]
    monkeypatch.setattr(et, "list_controllers", lambda with_counts=False: fake)
    km._STATS_CACHE["key"] = None       # bust the mtime cache so our fake is read
    km._STATS_CACHE["value"] = None
    s = km.get_stats()
    assert s["error_table_rows"] == 268 + 2996
    assert s["part_ya_unmapped"] == 5
