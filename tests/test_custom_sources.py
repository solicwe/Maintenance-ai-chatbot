"""Admin-defined custom SQL sources (/sources page): SELECT-only validation,
per-source AI matching (machine/error/browse), and the CRUD endpoints.
"""
import json
import os
import pytest
from fastapi.testclient import TestClient

import run_web
from engines import custom_sources as cs


@pytest.fixture
def client():
    return TestClient(run_web.app)


@pytest.fixture
def iso(tmp_path, monkeypatch):
    monkeypatch.setattr(cs, "CUSTOM_PATH", str(tmp_path / "custom_sources.json"))
    monkeypatch.setattr(cs, "MIRROR_DIR", str(tmp_path))
    return cs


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


# ── validation (security: read-only) ─────────────────────────────────────
def test_validate_accepts_select_and_with():
    assert cs.validate_select("  SELECT a FROM T ;").startswith("SELECT")
    assert cs.validate_select("WITH x AS (SELECT 1) SELECT * FROM x").upper().startswith("WITH")


@pytest.mark.parametrize("bad", [
    "UPDATE T SET a=1", "DELETE FROM T", "DROP TABLE T", "ALTER TABLE T ADD c int",
    "SELECT * INTO New FROM T", "SELECT * FROM T; DROP TABLE X", "EXEC sp_who",
    "TRUNCATE TABLE T", "SELECT * FROM T; DELETE FROM T",
])
def test_validate_rejects_non_readonly(bad):
    with pytest.raises(ValueError):
        cs.validate_select(bad)


# ── bare table name → SELECT * (the "just type the name" shorthand) ──────
def test_table_name_becomes_select_star():
    out = cs.normalize_sql("YOUR_DB.dbo.TB_Machine_List")
    assert out == f"SELECT TOP {cs.MAX_ROWS} * FROM [YOUR_DB].[dbo].[TB_Machine_List]"
    # already-bracketed parts are accepted too
    assert cs.normalize_sql("[YOUR_DB].[dbo].[TB_X]") == f"SELECT TOP {cs.MAX_ROWS} * FROM [YOUR_DB].[dbo].[TB_X]"
    # single-part table name works
    assert cs.normalize_sql("MyTable").endswith("FROM [MyTable]")


def test_full_select_passes_through_unchanged():
    q = "SELECT a, b FROM T WHERE x=1"
    assert cs.normalize_sql(q) == q


@pytest.mark.parametrize("junk", ["DROP TABLE T", "YOUR_DB.dbo.TB; DROP TABLE X", "free text here", "a.b.c.d.e"])
def test_table_name_rejects_junk(junk):
    with pytest.raises(ValueError):
        cs.normalize_sql(junk)


def test_add_with_table_name_stores_select(iso):
    res = iso.add("Machines", "YOUR_DB.dbo.TB_Machine_List", match_by="machine", key_column="MC_Code")
    assert res["sql"].startswith("SELECT TOP") and "[YOUR_DB].[dbo].[TB_Machine_List]" in res["sql"]


# ── "just type a table name" → AI picks the binding itself ───────────────
def test_add_defaults_to_auto_and_derives_name(iso):
    r = iso.add("", "YOUR_DB.dbo.TB_Machine_List")        # no name, no match_by
    assert r["name"] == "TB_Machine_List"            # name derived from the table
    assert r["match_by"] == "auto" and r["sql"].startswith("SELECT")


@pytest.mark.parametrize("cols,expect", [
    (["MC_Code", "Spec"], ("machine", "MC_Code")),
    (["Log_MC_Code", "x"], ("machine", "Log_MC_Code")),
    (["Error_Code", "Note"], ("error", "Error_Code")),
    (["Code", "Msg"], ("error", "Code")),
    (["Foo", "Bar"], ("browse", "")),
])
def test_detect_binding(cols, expect):
    assert cs.detect_binding(cols) == expect


def test_resolve_auto_on_sync_columns(iso):
    iso.add("Specs", "SELECT MC_Code, V FROM X")        # stored as auto
    assert iso.load()["Specs"]["match_by"] == "auto"
    iso.resolve_auto("Specs", ["MC_Code", "V"])         # sync feeds the real columns
    s = iso.load()["Specs"]
    assert s["match_by"] == "machine" and s["key_column"] == "MC_Code"
    # an unresolved 'auto' source is NOT fed to the AI yet
    iso.add("Pending", "SELECT a FROM Y")
    _write_mirror("Pending", [{"a": 1}])
    assert "Pending" not in iso.context_text(mc_code="A0001", error_code="E1")


# ── store + matching ─────────────────────────────────────────────────────
def _write_mirror(name, rows):
    json.dump(rows, open(cs.mirror_path(name), "w", encoding="utf-8"))


def test_machine_match_is_lenient(iso):
    iso.add("Specs", "SELECT MC_Code, S FROM X", match_by="machine", key_column="MC_Code")
    _write_mirror("Specs", [{"MC_Code": "A - 0001", "S": "hi"}, {"MC_Code": "B-0002", "S": "lo"}])
    for code in ("A - 0001", "A-0001", "a0001"):          # dash/space/case insensitive
        txt = iso.context_text(mc_code=code)
        assert "Specs (custom)" in txt and "S: hi" in txt and "lo" not in txt


def test_error_match_and_browse_excluded(iso):
    iso.add("ErrNotes", "SELECT Code, Note FROM X", match_by="error", key_column="Code")
    _write_mirror("ErrNotes", [{"Code": "E1038", "Note": "check fan"}])
    iso.add("Browsy", "SELECT 1 AS x", match_by="browse")
    _write_mirror("Browsy", [{"x": 1}])
    assert "check fan" in iso.context_text(error_code="e1038")
    assert "Browsy" not in iso.context_text(mc_code="A0001", error_code="E1038")  # browse never fed to AI


def test_add_requires_key_for_matching(iso):
    with pytest.raises(ValueError):
        iso.add("NoKey", "SELECT a FROM X", match_by="machine", key_column="")


def test_remove_deletes_mirror(iso):
    iso.add("Tmp", "SELECT a FROM X", match_by="browse")
    _write_mirror("Tmp", [{"a": 1}])
    p = iso.mirror_path("Tmp")
    assert os.path.exists(p)
    assert iso.remove("Tmp") is True and not os.path.exists(p) and iso.load() == {}


# ── endpoints ────────────────────────────────────────────────────────────
def test_endpoint_add_rejects_bad_sql(client, monkeypatch):
    _login_admin(client, monkeypatch)
    r = client.post("/api/sources/custom", json={"name": "X", "sql": "DROP TABLE T"})
    assert r.status_code == 400


def test_endpoint_crud(client, monkeypatch, tmp_path):
    _login_admin(client, monkeypatch)
    monkeypatch.setattr(cs, "CUSTOM_PATH", str(tmp_path / "c.json"))
    monkeypatch.setattr(cs, "MIRROR_DIR", str(tmp_path))
    r = client.post("/api/sources/custom", json={
        "name": "Calib", "sql": "SELECT MC_Code, V FROM [DB].[dbo].[Calib]",
        "match_by": "machine", "key_column": "MC_Code"})
    assert r.status_code == 200, r.text
    assert client.get("/api/sources/custom").json()["sources"][0]["name"] == "Calib"
    assert client.delete("/api/sources/custom", params={"name": "Calib"}).status_code == 200
    assert client.get("/api/sources/custom").json()["sources"] == []


def test_endpoint_admin_only(client, monkeypatch):
    _login_user(client, monkeypatch)
    assert client.get("/api/sources/custom").status_code in (401, 403)
