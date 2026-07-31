"""Unit tests for engines/source_sync.friendly_error — the admin-facing Thai
explanation of WHY a sync failed. The /api/sources/sync endpoint used to swallow
the real exception ("ซิงค์ไม่สำเร็จ" only), which made server-side failures
(DB unreachable / bad login / missing ODBC driver) undiagnosable from the UI."""
from engines import source_sync as ss


# Real pyodbc message shapes (trimmed) — matching is case-insensitive substring.
_NET_ERR = (
    "('08001', '[08001] [Microsoft][ODBC Driver 17 for SQL Server]Named Pipes "
    "Provider: Could not open a connection to SQL Server [64].  (64) "
    "(SQLDriverConnect); [08001] Login timeout expired (0); [08001] A "
    "network-related or instance-specific error has occurred while establishing "
    "a connection to SQL Server. Server is not found or not accessible.')"
)
_LOGIN_ERR = "('28000', \"[28000] [Microsoft][ODBC Driver 17 for SQL Server][SQL Server]Login failed for user 'mtnbot_ro'. (18456)\")"
_DRIVER_ERR = "('IM002', '[IM002] [Microsoft][ODBC Driver Manager] Data source name not found and no default driver specified (0) (SQLDriverConnect)')"
_PERM_ERR = "('42000', \"[42000] [Microsoft][ODBC Driver 17 for SQL Server][SQL Server]The SELECT permission was denied on the object 'TB_Jyobihin_Data'. (229)\")"


def test_network_unreachable_maps_to_thai_hint():
    msg = ss.friendly_error(Exception(_NET_ERR))
    assert "เชื่อมต่อ SQL Server ไม่ได้" in msg


def test_login_failed_points_at_credentials():
    msg = ss.friendly_error(Exception(_LOGIN_ERR))
    assert "MTNBOT_MSSQL_PASSWORD" in msg


def test_missing_odbc_driver_points_at_install():
    msg = ss.friendly_error(Exception(_DRIVER_ERR))
    assert "ODBC" in msg


def test_missing_pyodbc_module():
    msg = ss.friendly_error(ModuleNotFoundError("No module named 'pyodbc'"))
    assert "pyodbc" in msg


def test_select_permission_denied_points_at_grants():
    msg = ss.friendly_error(Exception(_PERM_ERR))
    assert "db_datareader" in msg


def test_generic_error_shows_original_message():
    assert "boom" in ss.friendly_error(RuntimeError("boom"))


def test_long_message_is_capped():
    msg = ss.friendly_error(RuntimeError("x" * 2000))
    assert len(msg) <= 260


# ── การ์ด read-only ของ _select (ห้ามมีทางยิงคำสั่งเขียนเข้า SQL Server) ────────

def test_select_guard_refuses_non_select_and_stacked():
    import pytest
    with pytest.raises(ValueError):
        ss._select(None, "DROP TABLE x")
    with pytest.raises(ValueError):
        ss._select(None, "UPDATE t SET a=1")
    with pytest.raises(ValueError):
        ss._select(None, "SELECT 1; DROP TABLE x")   # stacked statement
    with pytest.raises(ValueError):
        ss._select(None, "  delete from t")


def test_select_maps_rows_with_json_safe_cells():
    import datetime
    import decimal

    class _Cur:
        description = [("A",), ("B",), ("C",)]
        def execute(self, sql): pass
        def fetchall(self):
            return [(datetime.datetime(2026, 1, 2, 3, 4, 5), decimal.Decimal("1.5"), b"blob")]
        def close(self): pass

    class _Conn:
        def cursor(self): return _Cur()

    rows = ss._select(_Conn(), "SELECT * FROM t")
    assert rows == [{"A": "2026-01-02 03:04:05", "B": 1.5, "C": None}]


def test_json_safe_type_matrix():
    import datetime
    import decimal
    assert ss._json_safe(None) is None and ss._json_safe("x") == "x" and ss._json_safe(7) == 7
    assert ss._json_safe(datetime.date(2026, 1, 2)) == "2026-01-02"
    assert ss._json_safe(decimal.Decimal("2.25")) == 2.25
    assert ss._json_safe(b"\x00\x01") is None            # binary คอลัมน์ → ตัดทิ้ง
    class _Odd:
        def __str__(self): return "odd"
    assert ss._json_safe(_Odd()) == "odd"                # ชนิดแปลก → str fallback


def test_get_meta_missing_file_returns_default(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "MIRROR_DIR", str(tmp_path))
    assert ss.get_meta() == {"synced_at": None, "counts": {}}
