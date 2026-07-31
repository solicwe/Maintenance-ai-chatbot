"""Unit tests for engines/cross_ref.py (the cross-reference context composer).

cross_ref.crossref_context() pulls all its data from engines.data_sources.get_source(),
which it imports into its own module namespace (`from engines.data_sources import
get_source`). We monkeypatch `cross_ref.get_source` to return a minimal FAKE adapter
exposing exactly the methods/attrs cross_ref calls:

    provider, machine(), parts_for(), repairs_for(), breakdowns_for(),
    diagrams_for(), pm_for(), parts_by_number()

so the tests are deterministic with no DB/network. We then assert the composed
context string contains the expected "=== ... ===" section headers and values,
and returns "" when there is nothing relevant.
"""

from engines import cross_ref


class FakeAdapter:
    """Minimal stand-in matching exactly what cross_ref calls. Each data method
    returns whatever rows the test injected (default empty)."""

    def __init__(self, provider="mssql", machine=None, parts=None, repairs=None,
                 breakdowns=None, diagrams=None, pm=None, by_number=None):
        self.provider = provider
        self._machine = machine
        self._parts = parts or []
        self._repairs = repairs or []
        self._breakdowns = breakdowns or []
        self._diagrams = diagrams or []
        self._pm = pm or []
        self._by_number = by_number or {}

    def machine(self, mc_id):
        return self._machine

    def parts_for(self, mc_id="", error_code="", model="", query=""):
        return self._parts

    def repairs_for(self, mc_id="", error_code="", query=""):
        return self._repairs

    def breakdowns_for(self, mc_id="", error_code="", query=""):
        return self._breakdowns

    def diagrams_for(self, error_code="", model="", query=""):
        return self._diagrams

    def pm_for(self, doc_code=""):
        return self._pm

    def parts_by_number(self, part_no):
        return self._by_number.get(part_no.strip().lower())


def _patch(monkeypatch, adapter):
    monkeypatch.setattr(cross_ref, "get_source", lambda: adapter)


# ── provider gating ────────────────────────────────────────────────────────

def test_provider_off_returns_empty(monkeypatch):
    _patch(monkeypatch, FakeAdapter(provider="off"))
    assert cross_ref.crossref_context(mc_hint="RB-204", error_code="E1234") == ""


def test_no_relevant_data_returns_empty(monkeypatch):
    # provider is on, but the machine isn't found and nothing else matches.
    _patch(monkeypatch, FakeAdapter(provider="mssql", machine=None))
    assert cross_ref.crossref_context() == ""


# ── machine section ────────────────────────────────────────────────────────

def test_machine_section_rendered(monkeypatch):
    machine = {
        "MC_ID": "M1", "MC_Code": "RB-204", "MC_Name": "Robot 204",
        "MC_Type": "Robot", "MC_Group": "Body", "MC_Maker": "Kawasaki",
        "MC_Line": "L1", "MC_Shop": "Shop A",
        "MC_Model_GW1_No1": "BX200",
        "MC_Common_MC_Main_Controller": "E70",
    }
    _patch(monkeypatch, FakeAdapter(machine=machine))
    out = cross_ref.crossref_context(mc_hint="RB-204")
    assert "=== Machine Info ===" in out
    assert "RB-204" in out
    assert "Robot 204" in out
    assert "BX200" in out                       # model line
    assert "Main Controller: E70" in out        # component line


# ── parts / repairs / breakdowns / diagrams / pm ───────────────────────────

def test_parts_section_rendered(monkeypatch):
    machine = {"MC_Code": "RB-204", "MC_Name": "Robot 204"}
    parts = [{
        "PART_NO": "YA74301326", "PART_NAME": "Servo board",
        "LOGICAL_STOCK_QUANTITY": "5", "UNIT_CODE": "pcs",
        "STOCK_LOCATION": "A-12",
    }]
    _patch(monkeypatch, FakeAdapter(machine=machine, parts=parts))
    out = cross_ref.crossref_context(mc_hint="RB-204", error_code="E1234")
    assert "=== Parts Inventory (MT_Part) ===" in out
    assert "YA74301326" in out
    assert "Servo board" in out


def test_repairs_and_breakdowns_sections(monkeypatch):
    machine = {"MC_Code": "RB-204", "MC_Name": "Robot 204"}
    repairs = [{
        "Log_PM_Working_Date": "2025-01-02",
        "Log_PM_Record_Problem": "no power",
        "Log_PM_Countmeasure": "replaced fuse",
    }]
    breakdowns = [{
        "Job_Assign_Date": "2025-02-03",
        "Job_Description": "stops mid cycle",
        "Cause": "overheat",
        "Job_Countermeasure": "cleaned fan",
        "Error_Code": "E1234",
    }]
    _patch(monkeypatch, FakeAdapter(machine=machine, repairs=repairs, breakdowns=breakdowns))
    out = cross_ref.crossref_context(mc_hint="RB-204")
    assert "=== Repair History (outcome) ===" in out
    assert "no power" in out
    assert "replaced fuse" in out
    assert "=== Breakdown History (problem → cause → fix) ===" in out
    assert "overheat" in out
    assert "E1234" in out


def test_diagrams_section(monkeypatch):
    diagrams = [{"file": "diagram1.png", "title": "Wiring", "model": "BX200"}]
    _patch(monkeypatch, FakeAdapter(machine=None, diagrams=diagrams))
    out = cross_ref.crossref_context(error_code="E1234")
    assert "=== Diagrams ===" in out
    assert "[Diagram: diagram1.png]" in out
    assert "Wiring" in out


def test_pm_section(monkeypatch):
    machine = {"MC_Code": "RB-204", "MC_Name": "Robot 204", "MC_PM_Std_Doc_Code": "PM-99"}
    pm = [{
        "PM_Portion_Contents": "Gearbox",
        "PM_Check_Items": "oil level",
        "PM_Std_Detail": "min 50%",
        "PM_Period_Time": "monthly",
    }]
    _patch(monkeypatch, FakeAdapter(machine=machine, pm=pm))
    out = cross_ref.crossref_context(mc_hint="RB-204")
    assert "=== PM Standard (วิธีบำรุงรักษา) ===" in out
    assert "oil level" in out
    assert "monthly" in out


# ── direct part-number lookup (works without a machine) ────────────────────

def test_part_lookup_from_query(monkeypatch):
    info = {
        "part_no": "YA74301326", "name": "Servo board",
        "stock": 3, "unit": "pcs", "location": "A-12",
        "machines": [{"MC_Code": "RB-204", "MC_Name": "Robot 204"}],
        "machine_count": 1,
    }
    adapter = FakeAdapter(machine=None, by_number={"ya74301326": info})
    _patch(monkeypatch, adapter)
    out = cross_ref.crossref_context(query="ขอข้อมูล part YA74301326 หน่อย")
    assert "=== Part Lookup ===" in out
    assert "YA74301326" in out
    assert "Servo board" in out
    assert "RB-204" in out


def test_part_lookup_miss_returns_empty(monkeypatch):
    # A bare part number in the text but the adapter resolves nothing → "".
    adapter = FakeAdapter(machine=None, by_number={})
    _patch(monkeypatch, adapter)
    assert cross_ref.crossref_context(query="part YA74301326") == ""


# ── pure helpers ───────────────────────────────────────────────────────────

def test_is_zero_helper():
    assert cross_ref._is_zero(0) is True
    assert cross_ref._is_zero("0") is True
    assert cross_ref._is_zero(-1) is True
    assert cross_ref._is_zero(5) is False
    assert cross_ref._is_zero("abc") is False
    assert cross_ref._is_zero(None) is False


def test_g_helper_first_non_empty():
    d = {"a": "", "b": None, "c": "found"}
    assert cross_ref._g(d, "a", "b", "c") == "found"
    assert cross_ref._g(d, "a", "b", default="dash") == "dash"


def test_part_re_matches_shapes():
    assert cross_ref._PART_RE.findall("YA74301326") == ["YA74301326"]
    assert cross_ref._PART_RE.findall("50601-1146") == ["50601-1146"]
    assert cross_ref._PART_RE.findall("just words") == []
