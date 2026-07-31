"""Machine hub store — MC list from the SQL mirror + local controller overlay (no AI).

The machine list is read-only (from data/mirror/machines.json); only the controllers
assigned to a machine (keyed by MC_Code) are editable.
"""
import json

import pytest

from engines import machine_store as ms


def _mirror_rows():
    return [
        {"MC_Code": "A-0001", "MC_Name": "หุ่นเชื่อม #1", "MC_Shop": "Body Shop",
         "MC_PM_Std_MC_Family": "Robot", "MC_Maker": "KAWASAKI"},
        {"MC_Code": "A-0002", "MC_Name": "หุ่นเชื่อม #2", "MC_Shop": "Body Shop",
         "MC_PM_Std_MC_Family": "Robot", "MC_Maker": "FANUC"},
        {"MC_Code": "B-0100", "MC_Name": "เพรส", "MC_Shop": "Press Shop",
         "MC_PM_Std_MC_Family": "Press", "MC_Maker": "KOMATSU"},
        {"MC_Code": "A-0001", "MC_Name": "DUP ignored", "MC_Shop": "x"},   # duplicate code
    ]


@pytest.fixture
def store(tmp_path, monkeypatch):
    mirror = tmp_path / "machines_mirror.json"
    mirror.write_text(json.dumps(_mirror_rows()), encoding="utf-8")
    monkeypatch.setattr(ms, "MACHINES_FILE", str(tmp_path / "overlay.json"))
    monkeypatch.setattr(ms, "MIRROR_MACHINES_FILE", str(mirror))
    ms._mc_cache.update(mtime=None, rows=None, index=None)   # bust the module cache
    return ms


def test_list_maps_and_dedupes(store):
    res = store.list_mc()
    assert res["total"] == 3                                  # duplicate A-0001 collapsed
    assert [m["mc_code"] for m in res["items"]] == ["A-0001", "A-0002", "B-0100"]  # sorted
    a = res["items"][0]
    assert a["name"] == "หุ่นเชื่อม #1" and a["shop"] == "Body Shop"
    assert a["family"] == "Robot" and a["maker"] == "KAWASAKI" and a["controller_count"] == 0


def test_search_and_pagination(store):
    assert [m["mc_code"] for m in store.list_mc(q="press")["items"]] == ["B-0100"]
    assert store.list_mc(q="body")["total"] == 2              # shop match
    p1 = store.list_mc(offset=0, limit=2)
    assert [m["mc_code"] for m in p1["items"]] == ["A-0001", "A-0002"] and p1["total"] == 3
    assert [m["mc_code"] for m in store.list_mc(offset=2, limit=2)["items"]] == ["B-0100"]


def test_get_mc_and_unknown(store):
    m = store.get_mc("A-0001")
    assert m["name"] == "หุ่นเชื่อม #1" and m["controllers"] == []
    assert store.get_mc("ZZZ") is None


def test_set_controllers_persists_dedupes_and_counts(store):
    rec = store.set_controllers("A-0001", [
        {"doc_type": "Robot Controller", "brand": "Kawasaki", "model": "T"},
        {"doc_type": "Robot Controller", "brand": "Kawasaki", "model": "T"},   # duplicate
        {"doc_type": "PLC", "brand": "DemoPLC", "model": ""},                  # half → dropped
    ])
    assert rec["controllers"] == [{"doc_type": "Robot Controller", "brand": "Kawasaki", "model": "T"}]
    a = next(m for m in store.list_mc()["items"] if m["mc_code"] == "A-0001")
    assert a["controller_count"] == 1
    assert store.get_mc("A-0001")["controllers"][0]["model"] == "T"   # persisted


def test_set_controllers_unknown_raises(store):
    with pytest.raises(KeyError):
        store.set_controllers("NOPE", [{"doc_type": "x", "brand": "y", "model": "z"}])


def test_set_empty_drops_entry(store):
    store.set_controllers("A-0001", [{"doc_type": "a", "brand": "b", "model": "c"}])
    store.set_controllers("A-0001", [])                       # remove all
    assert store.get_mc("A-0001")["controllers"] == []
    with open(ms.MACHINES_FILE, encoding="utf-8") as f:
        assert json.load(f) == {}                             # entry dropped


def test_dedupe_keeps_highest_revision(tmp_path, monkeypatch):
    # The mirror has one row per MC_Rev; keep the newest so displayed fields are current.
    rows = [
        {"MC_Code": "R-1", "MC_Name": "old", "MC_Rev": "2", "MC_Shop": "S"},
        {"MC_Code": "R-1", "MC_Name": "NEW", "MC_Rev": "5", "MC_Shop": "S"},
        {"MC_Code": "R-1", "MC_Name": "mid", "MC_Rev": "3", "MC_Shop": "S"},
    ]
    mirror = tmp_path / "m.json"
    mirror.write_text(json.dumps(rows), encoding="utf-8")
    monkeypatch.setattr(ms, "MACHINES_FILE", str(tmp_path / "o.json"))
    monkeypatch.setattr(ms, "MIRROR_MACHINES_FILE", str(mirror))
    ms._mc_cache.update(mtime=None, rows=None, index=None)
    items = ms.list_mc()["items"]
    assert len(items) == 1 and items[0]["name"] == "NEW"   # rev 5 wins


def test_legacy_overlay_migrates(store):
    legacy = [{"key": "abc", "mc_code": "A-0002", "name": "x",
               "controllers": [{"doc_type": "PLC", "brand": "DemoPLC", "model": "PCS"}]}]
    with open(ms.MACHINES_FILE, "w", encoding="utf-8") as f:
        json.dump(legacy, f)
    assert store.get_mc("A-0002")["controllers"] == [
        {"doc_type": "PLC", "brand": "DemoPLC", "model": "PCS"}]
