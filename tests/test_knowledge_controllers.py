"""Phase 2 API: multi-controller error-table endpoints (controllers list, per-
controller read, Excel upload). Handlers run end-to-end (auth + parsing); the
error_table service is monkeypatched so NO file is written and NO error_db touched.
"""
import pytest
from fastapi.testclient import TestClient

import run_web
from engines import error_table as et


@pytest.fixture
def client():
    return TestClient(run_web.app)


def _login_admin(client, monkeypatch):
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "adminpw")
    monkeypatch.setenv("MTNBOT_USER_PASSWORD", "userpw")
    monkeypatch.delenv("MTNBOT_ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("MTNBOT_USER_USERNAME", raising=False)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "adminpw"}).status_code == 200


def _login_user(client, monkeypatch):
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "adminpw")
    monkeypatch.setenv("MTNBOT_USER_PASSWORD", "userpw")
    assert client.post("/api/auth/login", json={"username": "user", "password": "userpw"}).status_code == 200


def test_list_controllers(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(et, "list_controllers", lambda with_counts=False: [
        {"scope_key": "robot_controller__kawasaki__t_controller", "doc_type": "Robot Controller",
         "brand": "Kawasaki", "model": "T Controller", "legacy": True, "has_file": True},
    ])
    r = client.get("/api/knowledge/controllers")
    assert r.status_code == 200
    cs = r.json()["controllers"]
    assert cs and cs[0]["scope_key"].startswith("robot_controller__kawasaki")


def test_controllers_counts_param(client, monkeypatch):
    _login_admin(client, monkeypatch)
    seen = {}
    def fake(with_counts=False):
        seen["wc"] = with_counts
        return [{"scope_key": "k", "doc_type": "T", "brand": "B", "model": "M",
                 "error_rows": 5, "part_ya_total": 3, "part_ya_unmapped": 1}]
    monkeypatch.setattr(et, "list_controllers", fake)
    r = client.get("/api/knowledge/controllers", params={"counts": "1"})
    assert r.status_code == 200 and seen["wc"] is True          # counts flag forwarded
    assert r.json()["controllers"][0]["error_rows"] == 5         # folder-label counts present


def test_error_row_edit_passes_controller_scope(client, monkeypatch):
    _login_admin(client, monkeypatch)
    captured = {}
    monkeypatch.setattr(et, "_scope_xlsx", lambda s: __file__)    # a path that exists → passes the guard
    def fake_update(code, updates, scope=None):
        captured.update(code=code, scope=scope)
        return True
    monkeypatch.setattr(et, "update_error_row", fake_update)
    monkeypatch.setattr(et, "reimport_scope", lambda s: {})
    r = client.put("/api/knowledge/error-table/row",
                   json={"code": "W1", "updates": {"x": "y"}, "controller": "plc__demoplc__pcs"})
    assert r.status_code == 200, r.text
    assert captured["scope"] == "plc__demoplc__pcs" and captured["code"] == "W1"


def test_error_table_by_controller(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(et, "ensure_registry", lambda: {"plc__demoplc__pcs": {"error_sheet": "PCS"}})
    monkeypatch.setattr(et, "load_error_rows_for", lambda k: [{"Code": "W0001", "Error_Message": "x"}])
    r = client.get("/api/knowledge/error-table", params={"controller": "plc__demoplc__pcs"})
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 1 and body["rows"][0]["Code"] == "W0001" and body["sheet"] == "PCS"


def test_error_table_unknown_controller_404(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(et, "ensure_registry", lambda: {})
    r = client.get("/api/knowledge/error-table", params={"controller": "nope"})
    assert r.status_code == 404


def test_upload_error_excel_default_kind(client, monkeypatch):
    _login_admin(client, monkeypatch)
    captured = {}

    def fake_register(doc_type, brand, model, data, mode="replace", source_pdf="", error_sheet=None):
        captured.update(doc_type=doc_type, brand=brand, model=model, mode=mode, nbytes=len(data))
        return {"scope_key": "plc__demoplc__pcs", "kind": "error", "rows": 3}

    monkeypatch.setattr(et, "register_error_excel", fake_register)
    r = client.post(
        "/api/knowledge/error-table/upload",
        files={"file": ("pcs.xlsx", b"PK\x03\x04 fake xlsx bytes",
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"doc_type": "PLC", "brand": "DemoPLC", "model": "PCS", "source_pdf": "pcs.pdf"},
    )
    assert r.status_code == 200, r.text                 # kind defaults to error
    assert r.json()["scope_key"] == "plc__demoplc__pcs"
    assert captured["doc_type"] == "PLC" and captured["mode"] == "replace" and captured["nbytes"] > 0


def test_upload_ya_excel_append(client, monkeypatch):
    _login_admin(client, monkeypatch)
    captured = {}

    def fake_ya(doc_type, brand, model, data, mode="replace", part_sheet=None):
        captured.update(model=model, mode=mode)
        return {"scope_key": "plc__demoplc__pcs", "kind": "ya", "part_ya": 7}

    monkeypatch.setattr(et, "register_ya_excel", fake_ya)
    r = client.post(
        "/api/knowledge/error-table/upload",
        files={"file": ("ya.xlsx", b"PK\x03\x04 fake", "application/octet-stream")},
        data={"doc_type": "PLC", "brand": "DemoPLC", "model": "PCS", "kind": "ya", "mode": "append"},
    )
    assert r.status_code == 200, r.text                 # routed to YA register, append mode forwarded
    assert r.json()["part_ya"] == 7 and captured["mode"] == "append"


def test_download_per_kind(client, monkeypatch, tmp_path):
    _login_admin(client, monkeypatch)
    f = tmp_path / "ya.xlsx"; f.write_bytes(b"PK\x03\x04 ya")
    monkeypatch.setattr(et, "_scope_ya_xlsx", lambda s: str(f))
    r = client.get("/api/knowledge/error-table/file", params={"controller": "k", "kind": "ya"})
    assert r.status_code == 200 and r.content == b"PK\x03\x04 ya"


def test_delete_controller_endpoint(client, monkeypatch):
    _login_admin(client, monkeypatch)
    captured = {}

    def fake_del(scope):
        captured["scope"] = scope
        return {"scope_key": scope, "files_removed": 2, "error_db_removed": 5}

    monkeypatch.setattr(et, "delete_controller", fake_del)
    r = client.delete("/api/knowledge/controllers", params={"controller": "plc__t__m"})
    assert r.status_code == 200, r.text
    assert captured["scope"] == "plc__t__m" and r.json()["files_removed"] == 2


def test_delete_controller_legacy_blocked(client, monkeypatch):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(et, "delete_controller",
                        lambda scope: (_ for _ in ()).throw(ValueError("ลบ Controller ค่าเริ่มต้น (T) ไม่ได้")))
    r = client.delete("/api/knowledge/controllers", params={"controller": "t"})
    assert r.status_code == 400 and "ค่าเริ่มต้น" in r.json()["detail"]


def test_delete_controller_rejected_for_user(client, monkeypatch):
    _login_user(client, monkeypatch)
    r = client.delete("/api/knowledge/controllers", params={"controller": "x"})
    assert r.status_code in (401, 403)


def test_upload_rejected_for_user(client, monkeypatch):
    _login_user(client, monkeypatch)
    monkeypatch.setattr(et, "register_excel", lambda *a, **k: {})
    r = client.post(
        "/api/knowledge/error-table/upload",
        files={"file": ("x.xlsx", b"x", "application/octet-stream")},
        data={"doc_type": "PLC", "brand": "DemoPLC", "model": "PCS"},
    )
    assert r.status_code in (401, 403)
