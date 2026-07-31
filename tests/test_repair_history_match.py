"""Repair-history matching is robust to MC_Code formatting.

Regression: repairs_for() used a raw lowercased compare, so "A-0001" never
matched the mirror's "A - 0001" (spaces) → the chat showed no repair history.
It now normalizes both sides with bd_norm (upper + strip spaces), same as
breakdowns_for. No real mirror data / no DB needed — _m_repairs is stubbed.
"""
from engines.data_sources import MirrorAdapter


def _adapter(repairs):
    a = MirrorAdapter.__new__(MirrorAdapter)   # skip heavy __init__ (file loads)
    a._m_repairs = repairs
    return a


def test_repairs_for_matches_any_code_format():
    a = _adapter([
        {"Log_MC_Code": "A - 0001", "Log_PM_Record_Problem": "hyd hose แตก"},
        {"Log_MC_Code": "B - 0002", "Log_PM_Record_Problem": "อื่น ๆ"},
    ])
    for q in ["A - 0001", "A-0001", "a-0001", "A-0001 มีประวัติซ่อมไหม".split()[0]]:
        assert len(a.repairs_for(mc_id=q)) == 1, f"should match {q!r}"


def test_repairs_for_no_machine_or_no_match():
    a = _adapter([{"Log_MC_Code": "A - 0001", "Log_PM_Record_Problem": "x"}])
    assert a.repairs_for(mc_id="") == []          # no machine → nothing (avoids cross-machine)
    assert a.repairs_for(mc_id="Z-9999") == []    # unknown machine → nothing
