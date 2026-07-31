"""Breakdown history searchable BY ERROR CODE (asking "D0001" shows its history).

Uses a tiny temp SQLite with the real breakdowns schema (no 407k-row prod DB).
"""
import sqlite3
import pytest
from engines.data_sources import MirrorAdapter
from engines import source_sync as ss


@pytest.fixture
def bd(tmp_path, monkeypatch):
    db = tmp_path / "bd.db"
    con = sqlite3.connect(str(db))
    coldefs = ", ".join(f'"{c}" TEXT' for c in ss._BD_COLS)
    con.execute(f'CREATE TABLE breakdowns (mc_norm TEXT, {coldefs})')
    con.execute('INSERT INTO breakdowns (mc_norm,"MC_Code","Error_Code","Job_Description") VALUES (?,?,?,?)',
                ("A-0001", "A - 0001", "D0001", "servo board error"))
    con.execute('INSERT INTO breakdowns (mc_norm,"MC_Code","Error_Code","Job_Description") VALUES (?,?,?,?)',
                ("A-0002", "A - 0002", "", "พบ D0001 ใน log ตอนรัน"))   # code only in text
    con.execute('INSERT INTO breakdowns (mc_norm,"MC_Code","Error_Code","Job_Description") VALUES (?,?,?,?)',
                ("B-0009", "B - 0009", "E1038", "other issue"))
    con.commit(); con.close()
    a = MirrorAdapter.__new__(MirrorAdapter)
    monkeypatch.setattr(a, "_bd_connect", lambda: sqlite3.connect(f"file:{db}?mode=ro", uri=True))
    return a


def test_breakdowns_by_code_matches_column_and_text(bd):
    rows = bd.breakdowns_for(error_code="D0001")
    assert len(rows) == 2                              # the Error_Code row + the in-text row
    assert bd.breakdowns_for(error_code="d0001")       # case-insensitive
    assert bd.breakdowns_for(error_code="ZZZZ") == []  # unknown code → nothing


def test_breakdowns_by_machine_still_works(bd):
    rows = bd.breakdowns_for(mc_id="A-0001")
    assert len(rows) == 1 and rows[0]["MC_Code"] == "A - 0001"


def test_breakdowns_needs_machine_or_code(bd):
    assert bd.breakdowns_for() == []


# ── perf: exact Error_Code first (indexed), substring scan only as top-up ──────

def _mk_db(tmp_path, rows):
    db = tmp_path / "bd2.db"
    con = sqlite3.connect(str(db))
    coldefs = ", ".join(f'"{c}" TEXT' for c in ss._BD_COLS)
    con.execute(f'CREATE TABLE breakdowns (mc_norm TEXT, {coldefs})')
    for mc, code, desc in rows:
        con.execute('INSERT INTO breakdowns (mc_norm,"MC_Code","Error_Code","Job_Description") VALUES (?,?,?,?)',
                    (mc, mc, code, desc))
    con.commit(); con.close()
    return db


def _adapter_for(db, monkeypatch, trace):
    def _connect():
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        con.set_trace_callback(lambda sql: trace.append(sql))
        return con
    a = MirrorAdapter.__new__(MirrorAdapter)
    monkeypatch.setattr(a, "_bd_connect", _connect)
    return a


def test_full_exact_hits_skip_the_substring_scan(tmp_path, monkeypatch):
    # 25 exact matches → LIMIT 20 พอจาก index — ห้ามมี query LIKE (full scan) ตามมา
    db = _mk_db(tmp_path, [(f"M-{i:04d}", "D0001", "servo") for i in range(25)])
    trace = []
    a = _adapter_for(db, monkeypatch, trace)
    rows = a.breakdowns_for(error_code="D0001")
    assert len(rows) == 20
    assert not [s for s in trace if "LIKE" in s.upper() and "SELECT" in s.upper()]


def test_exact_column_hits_come_before_text_mentions(tmp_path, monkeypatch):
    # แถว text-mention ถูก insert ก่อน (rowid เล็กกว่า) แต่แถว Error_Code ตรงต้องมาก่อน
    db = _mk_db(tmp_path, [("A-0001", "", "พบ D0001 ใน log"),
                           ("B-0002", "D0001", "servo error")])
    rows = _adapter_for(db, monkeypatch, []).breakdowns_for(error_code="D0001")
    assert [r["MC_Code"] for r in rows] == ["B-0002", "A-0001"]


def test_row_matching_both_arms_not_duplicated(tmp_path, monkeypatch):
    db = _mk_db(tmp_path, [("A-0001", "D0001", "D0001 servo error")])   # ตรงทั้งคอลัมน์และข้อความ
    rows = _adapter_for(db, monkeypatch, []).breakdowns_for(error_code="D0001")
    assert len(rows) == 1


def test_sync_writer_creates_error_code_index(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "_BD_DB", str(tmp_path / "bd.db"))
    ss.write_breakdowns_db([{"MC_Code": "A-1", "Error_Code": "D0001"}])
    con = sqlite3.connect(str(tmp_path / "bd.db"))
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    con.close()
    assert "idx_err" in names


def test_legacy_db_gets_index_backfilled(tmp_path, monkeypatch):
    # DB จาก sync รุ่นเก่า (ไม่มี idx_err) → adapter เติม index ให้เองครั้งเดียว
    from engines.data_sources import mirror as m
    db = _mk_db(tmp_path, [("A-1", "D0001", "x")])
    monkeypatch.setattr(m, "_BD_DB", str(db))
    monkeypatch.setattr(m, "_bd_code_idx_done", False)
    m._ensure_bd_code_index()
    con = sqlite3.connect(str(db))
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    con.close()
    assert "idx_err" in names
