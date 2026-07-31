"""Machine hub: ตารางใหม่ (ติ้กผูกตัวควบคุมเร็ว ๆ) + bulk QR export เป็น PDF.

ครอบคลุม: filter shop/linked ใน list_mc · controllers ต่อแถว · shops() ·
bulk_set_controllers (add/replace) · resolve_mcs (เลือกเอง/ตามตัวกรอง + cap) ·
engines/qr_export.build_qr_pdf (grid 12 ช่อง/หน้า, ชื่อไทยไม่พัง) ·
HTTP: /api/machines/shops ไม่โดน route {mc_code} บัง · POST qr-pdf/bulk = admin เท่านั้น.
"""
import json

import pytest
from fastapi.testclient import TestClient

import run_web
from engines import machine_store as ms


def _mirror_rows():
    return [
        {"MC_Code": "A-0001", "MC_Name": "หุ่นเชื่อม #1", "MC_Shop": "Body Shop",
         "MC_PM_Std_MC_Family": "Robot", "MC_Maker": "KAWASAKI",
         "MC_Line": "LINE-1", "MC_Process": "Welding", "MC_PM_Std_Doc_Code": "S-MTN-01", "MC_Rank": "A"},
        {"MC_Code": "A-0002", "MC_Name": "หุ่นเชื่อม #2", "MC_Shop": "Body Shop",
         "MC_PM_Std_MC_Family": "Robot", "MC_Maker": "FANUC",
         "MC_Line": "LINE-2", "MC_Process": "Welding", "MC_PM_Std_Doc_Code": "S-MTN-02", "MC_Rank": "B"},
        {"MC_Code": "B-0100", "MC_Name": "เพรส", "MC_Shop": "Press Shop",
         "MC_PM_Std_MC_Family": "Press", "MC_Maker": "KOMATSU",
         "MC_Line": "LINE-9", "MC_Process": "Stamping", "MC_PM_Std_Doc_Code": "S-MTN-09", "MC_Rank": "A"},
    ]


@pytest.fixture
def store(tmp_path, monkeypatch):
    mirror = tmp_path / "machines_mirror.json"
    mirror.write_text(json.dumps(_mirror_rows()), encoding="utf-8")
    monkeypatch.setattr(ms, "MACHINES_FILE", str(tmp_path / "overlay.json"))
    monkeypatch.setattr(ms, "MIRROR_MACHINES_FILE", str(mirror))
    ms._mc_cache.update(mtime=None, rows=None, index=None)
    return ms


_CTRL = {"doc_type": "Robot Controller", "brand": "Kawasaki", "model": "T"}
_CTRL2 = {"doc_type": "PLC", "brand": "DemoPLC", "model": "PCS"}


# ── store: filters + per-row controllers ──────────────────────────────────────

def test_list_filters_by_shop_and_linked(store):
    store.set_controllers("A-0001", [_CTRL])
    assert store.list_mc(shop="body shop")["total"] == 2          # shop ไม่สน case
    assert [m["mc_code"] for m in store.list_mc(linked="1")["items"]] == ["A-0001"]
    assert store.list_mc(linked="0")["total"] == 2                # ยังไม่ผูก
    assert store.list_mc(shop="Press Shop", linked="1")["total"] == 0


def test_list_items_include_controllers(store):
    store.set_controllers("A-0001", [_CTRL])
    a = next(m for m in store.list_mc()["items"] if m["mc_code"] == "A-0001")
    assert a["controllers"] == [_CTRL]                            # ติ้กในแถวได้ทันที ไม่ต้อง fetch เพิ่ม


def test_shops_distinct_sorted(store):
    assert store.shops() == ["Body Shop", "Press Shop"]


def test_list_filters_by_facet_fields(store):
    assert [m["mc_code"] for m in store.list_mc(line="line-1")["items"]] == ["A-0001"]
    assert store.list_mc(process="Welding")["total"] == 2
    assert [m["mc_code"] for m in store.list_mc(family="Press")["items"]] == ["B-0100"]
    assert [m["mc_code"] for m in store.list_mc(doc_code="S-MTN-02")["items"]] == ["A-0002"]
    assert store.list_mc(rank="A")["total"] == 2
    assert store.list_mc(shop="Body Shop", rank="A")["total"] == 1   # กรองซ้อนกันได้
    row = store.list_mc(line="LINE-1")["items"][0]
    assert row["line"] == "LINE-1" and row["process"] == "Welding"   # field ใหม่ติดมากับแถว
    assert row["doc_code"] == "S-MTN-01" and row["rank"] == "A"


def test_facets_cascade_with_counts(store):
    f = store.facets()
    assert ("Body Shop", 2) in f["shop"] and ("Press Shop", 1) in f["shop"]
    assert ("Welding", 2) in f["process"]
    # เลือก shop แล้ว → line เหลือเฉพาะใน shop นั้น
    f = store.facets(shop="Body Shop")
    assert [v for v, _n in f["line"]] == ["LINE-1", "LINE-2"]
    # ตัวเลือกของ field ที่เลือกอยู่ "ไม่หาย" (นับจากตัวกรองอื่นเท่านั้น) — สลับค่าได้เสมอ
    f = store.facets(shop="Body Shop", line="LINE-1")
    assert [v for v, _n in f["line"]] == ["LINE-1", "LINE-2"]
    assert [v for v, _n in f["doc_code"]] == ["S-MTN-01"]            # field อื่นโดน line บีบตาม


# ── store: bulk assign ────────────────────────────────────────────────────────

def test_bulk_add_merges_and_replace_replaces(store):
    store.set_controllers("A-0001", [_CTRL])
    n = store.bulk_set_controllers(["A-0001", "A-0002", "NOPE"], [_CTRL2], mode="add")
    assert n == 2                                                 # NOPE ถูกข้าม
    assert store.get_mc("A-0001")["controllers"] == [_CTRL, _CTRL2]   # merge ไม่ทับของเดิม
    assert store.get_mc("A-0002")["controllers"] == [_CTRL2]
    store.bulk_set_controllers(["A-0001"], [_CTRL2], mode="replace")
    assert store.get_mc("A-0001")["controllers"] == [_CTRL2]      # replace ทับทั้งชุด


# ── store: export resolution ──────────────────────────────────────────────────

def test_resolve_mcs_explicit_filter_and_cap(store):
    store.set_controllers("B-0100", [_CTRL])
    got = store.resolve_mcs(mcs=["B-0100", "A-0001", "NOPE"])
    assert [m["mc_code"] for m in got] == ["B-0100", "A-0001"]    # ตามลำดับที่ขอ, ตัดที่ไม่รู้จัก
    got = store.resolve_mcs(shop="Body Shop")
    assert [m["mc_code"] for m in got] == ["A-0001", "A-0002"]
    assert [m["mc_code"] for m in store.resolve_mcs(linked="1")] == ["B-0100"]
    # linked ใช้กับ selection ที่ติ้กมาเองด้วย ("เฉพาะที่ผูกแล้ว" ต้องเช็คสถานะจริง)
    assert [m["mc_code"] for m in store.resolve_mcs(mcs=["A-0001", "B-0100"], linked="1")] == ["B-0100"]
    assert len(store.resolve_mcs(cap=2)) == 2                     # cap บังคับเพดาน


# ── PDF builder ───────────────────────────────────────────────────────────────

def test_qr_pdf_grid_pages_and_content(store):
    import fitz
    from engines import qr_export
    machines = [{"mc_code": f"M-{i:04d}", "name": "หุ่นเชื่อมตัวที่ " + str(i), "shop": "Body Shop"}
                for i in range(13)]                               # 13 ใบ → 2 หน้า (12/หน้า)
    pdf = qr_export.build_qr_pdf(machines, lambda code: "https://x.local/machines?mc=" + code)
    assert pdf[:5] == b"%PDF-"
    doc = fitz.open(stream=pdf, filetype="pdf")
    assert doc.page_count == 2
    assert "M-0000" in doc[0].get_text()                          # label อยู่ในหน้าแรก
    assert "M-0012" in doc[1].get_text()


# ── HTTP endpoints ────────────────────────────────────────────────────────────

@pytest.fixture
def client():
    return TestClient(run_web.app)


def _login(client, monkeypatch, role):
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "adminpw")
    monkeypatch.setenv("MTNBOT_USER_PASSWORD", "userpw")
    monkeypatch.delenv("MTNBOT_ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("MTNBOT_USER_USERNAME", raising=False)
    pw = "adminpw" if role == "admin" else "userpw"
    assert client.post("/api/auth/login", json={"username": role, "password": pw}).status_code == 200


def test_shops_route_not_shadowed_by_detail(store, client, monkeypatch):
    _login(client, monkeypatch, "user")
    r = client.get("/api/machines/shops")
    assert r.status_code == 200 and r.json()["shops"] == ["Body Shop", "Press Shop"]


def test_codes_endpoint_for_select_all(store, client, monkeypatch):
    # "เลือกทั้งหมดข้ามหน้า": ดึงทุก MC_Code ที่ตรงตัวกรองมา materialize เป็น selection
    _login(client, monkeypatch, "user")
    r = client.get("/api/machines/codes?shop=Body Shop")
    assert r.status_code == 200
    assert r.json() == {"codes": ["A-0001", "A-0002"], "count": 2}
    store.set_controllers("B-0100", [_CTRL])
    r = client.get("/api/machines/codes?linked=1")
    assert r.json()["codes"] == ["B-0100"]


def test_facets_endpoint_cascades(store, client, monkeypatch):
    _login(client, monkeypatch, "user")
    r = client.get("/api/machines/facets?shop=Body Shop")
    assert r.status_code == 200
    f = r.json()
    assert [v for v, _n in f["line"]] == ["LINE-1", "LINE-2"]
    assert f["shop"]                                   # dropdown shop ยังมีตัวเลือกครบ


def test_qr_pdf_respects_facet_filters(store, client, monkeypatch):
    _login(client, monkeypatch, "admin")
    r = client.post("/api/machines/qr-pdf",
                    json={"origin": "http://x", "line": "LINE-9"})
    assert r.status_code == 200 and r.content[:5] == b"%PDF-"
    import fitz
    doc = fitz.open(stream=r.content, filetype="pdf")
    text = doc[0].get_text()
    assert "B-0100" in text and "A-0001" not in text   # ได้เฉพาะเครื่องตามตัวกรอง


def test_qr_pdf_endpoint_admin_only(store, client, monkeypatch):
    _login(client, monkeypatch, "user")
    assert client.post("/api/machines/qr-pdf",
                       json={"origin": "http://x", "mcs": ["A-0001"]}).status_code == 403


def test_qr_pdf_endpoint_returns_pdf(store, client, monkeypatch):
    _login(client, monkeypatch, "admin")
    r = client.post("/api/machines/qr-pdf",
                    json={"origin": "http://192.168.1.50:8777", "mcs": ["A-0001", "B-0100"]})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/pdf")
    assert r.content[:5] == b"%PDF-"


def test_qr_pdf_rejects_bad_origin_and_empty(store, client, monkeypatch):
    _login(client, monkeypatch, "admin")
    assert client.post("/api/machines/qr-pdf",
                       json={"origin": "javascript:alert(1)", "mcs": ["A-0001"]}).status_code == 400
    assert client.post("/api/machines/qr-pdf",
                       json={"origin": "http://x", "mcs": ["NOPE"]}).status_code == 404


def test_bulk_controllers_endpoint(store, client, monkeypatch):
    _login(client, monkeypatch, "admin")
    r = client.post("/api/machines/bulk-controllers",
                    json={"mcs": ["A-0001", "A-0002"], "controllers": [_CTRL], "mode": "add"})
    assert r.status_code == 200 and r.json()["updated"] == 2
    assert ms.get_mc("A-0001")["controllers"] == [_CTRL]


def test_bulk_controllers_user_denied(store, client, monkeypatch):
    _login(client, monkeypatch, "user")
    assert client.post("/api/machines/bulk-controllers",
                       json={"mcs": ["A-0001"], "controllers": [_CTRL]}).status_code == 403
