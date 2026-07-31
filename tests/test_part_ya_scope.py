"""Part→YA is per-controller (each uploaded Excel keeps its own YA list).

Uses a tiny temp Excel + isolated registry — no prod data, no error_db import.
"""
import json
import openpyxl
import pytest
from engines import error_table as et


@pytest.fixture
def scoped(tmp_path, monkeypatch):
    d = tmp_path / "error_tables"
    d.mkdir()
    monkeypatch.setattr(et._base, "ERROR_TABLES_DIR", str(d))
    monkeypatch.setattr(et._base, "REGISTRY_PATH", str(d / "registry.json"))
    monkeypatch.setattr(et._base, "PART_YA_PATH", str(tmp_path / "part_ya_map.json"))
    # a scope Excel with a Part_List_Summary sheet (candidate, YA)
    xlsx = d / "scopeA.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Part_List_Summary"
    ws.append(["Replacement_Parts_Candidate", "YA"])
    ws.append(["Servo Motor", "YA12345"])
    ws.append(["Cable X", ""])            # candidate with no YA yet
    wb.save(str(xlsx))
    et._save_registry({"scopeA": {
        "doc_type": "RC", "brand": "B", "model": "M", "file": str(xlsx),
        "error_sheet": "S", "part_sheet": "Part_List_Summary",
        "part_ya_file": str(d / "scopeA__part_ya.json"), "legacy": False,
    }})
    return et


def test_seed_and_list_per_scope(scoped):
    scoped.seed_part_ya_for("scopeA")
    items = {it["candidate"]: it["ya"] for it in scoped.part_ya_list(scope="scopeA")["items"]}
    assert items.get("Servo Motor") == "YA12345"
    assert items.get("Cable X") == ""                  # seeded blank, fillable by the admin
    assert scoped.part_ya_list(scope=None)["total"] == 0   # global T map untouched


def test_set_writes_scope_json_and_excel(scoped):
    scoped.seed_part_ya_for("scopeA")
    scoped.part_ya_set("Cable X", "YA99999", "", scope="scopeA")
    m = json.load(open(scoped._part_ya_path("scopeA"), encoding="utf-8"))
    assert m["Cable X"]["ya"] == "YA99999"             # scope JSON updated
    wb = openpyxl.load_workbook(scoped._scope_xlsx("scopeA"))
    found = {r[0].value: r[1].value for r in wb["Part_List_Summary"].iter_rows(min_row=2)}
    assert found.get("Cable X") == "YA99999"           # mirrored into that scope's Excel
    assert scoped.part_ya_list(scope=None)["total"] == 0   # global still untouched


def test_delete_is_scoped(scoped):
    scoped.seed_part_ya_for("scopeA")
    assert scoped.part_ya_delete("Servo Motor", scope="scopeA") is True
    cands = [it["candidate"] for it in scoped.part_ya_list(scope="scopeA")["items"]]
    assert "Servo Motor" not in cands and "Cable X" in cands
