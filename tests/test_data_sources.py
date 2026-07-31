"""Indexed parts lookups must return IDENTICAL results to the old linear scans.
Runs only when the real SQL mirror is present (provider=mssql); skipped in CI."""
import random
import pytest

from engines.data_sources import get_source, _alnum

_src = get_source()
_has_mirror = type(_src).__name__ == "MirrorAdapter" and bool(getattr(_src, "_m_bom", None))
pytestmark = pytest.mark.skipif(not _has_mirror, reason="needs the SQL mirror (data/mirror)")


def _old_parts_for(key):
    key = (key or "").strip().lower()
    if not key:
        return []
    stock = _src._stock_index()
    out = []
    for b in _src._m_bom:
        if str(b.get("MC_Code", "") or "").strip().lower() != key:
            continue
        ya = str(b.get("Part_YA", "") or "").strip()
        if not ya and not str(b.get("Part_Name", "") or "").strip():
            continue
        mt = stock.get(ya.lower())
        out.append({"PART_NO": ya, "PART_NAME": b.get("Part_Name"), "MODEL": b.get("Part_Model"),
                    "Part_Spec": b.get("Part_Spec"), "MC_Portion": b.get("MC_Portion"), "Maker": b.get("Maker"),
                    "STOCK_LOCATION": b.get("Part_Stock_Location") or "",
                    "LOGICAL_STOCK_QUANTITY": (mt.get("LOGICAL_STOCK_QUANTITY") if mt else None),
                    "UNIT_CODE": (mt.get("UNIT_CODE") if mt else ""),
                    "EQUIVALENT_PART_NO": (mt.get("EQUIVALENT_PART_NO") if mt else "")})
        if len(out) >= 200:
            break
    if not out:
        for pm in _src._m_parts_mc:
            if str(pm.get("MC_Code", "") or "").strip().lower() != key:
                continue
            pn = str(pm.get("PART_NO", "") or "").strip()
            mt = stock.get(pn.lower())
            out.append({"PART_NO": pn, "PART_NAME": (mt.get("PART_NAME") if mt else ""),
                        "MODEL": (mt.get("MODEL") if mt else ""), "STOCK_LOCATION": "",
                        "LOGICAL_STOCK_QUANTITY": (mt.get("LOGICAL_STOCK_QUANTITY") if mt else None),
                        "UNIT_CODE": (mt.get("UNIT_CODE") if mt else ""),
                        "EQUIVALENT_PART_NO": (mt.get("EQUIVALENT_PART_NO") if mt else "")})
            if len(out) >= 200:
                break
    return out


def _old_parts_by_number(part_no):
    q = _alnum(part_no)
    if len(q) < 4:
        return None
    detail = None
    for p in _src._m_parts:
        if q == _alnum(p.get("PART_NO")) or q == _alnum(p.get("MODEL")):
            detail = p
            break
    if detail is None:
        for p in _src._m_jyobihin:
            if q == _alnum(p.get("PART_NO")) or q == _alnum(p.get("MODEL")):
                detail = p
                break
    machines, bom_hit = {}, None
    for b in _src._m_bom:
        if q == _alnum(b.get("Part_YA")) or q == _alnum(b.get("Part_Model")):
            if bom_hit is None:
                bom_hit = b
            mc = str(b.get("MC_Code", "") or "").strip()
            if mc:
                machines.setdefault(mc, b.get("MC_Name") or "")
    for pm in _src._m_parts_mc:
        if q == _alnum(pm.get("PART_NO")):
            mc = str(pm.get("MC_Code", "") or "").strip()
            if mc:
                machines.setdefault(mc, "")
    if detail is None and bom_hit is None and not machines:
        return None
    return {"part_no": part_no, "name": (detail.get("PART_NAME") if detail else None) or (bom_hit.get("Part_Name") if bom_hit else ""),
            "model": (detail.get("MODEL") if detail else None) or (bom_hit.get("Part_Model") if bom_hit else ""),
            "stock": (detail.get("LOGICAL_STOCK_QUANTITY") if detail else None),
            "unit": (detail.get("UNIT_CODE") if detail else ""),
            "location": (bom_hit.get("Part_Stock_Location") if bom_hit else ""),
            "maker": (detail.get("MAKER_NAME") if detail else None) or (bom_hit.get("Maker") if bom_hit else ""),
            "equivalent": (detail.get("EQUIVALENT_PART_NO") if detail else ""),
            "machine_count": len(machines),
            "machines": [{"MC_Code": k, "MC_Name": v} for k, v in list(machines.items())[:30]]}


def test_parts_for_matches_old_scan():
    mcs = list({str(b.get("MC_Code", "")).strip() for b in _src._m_bom if b.get("MC_Code")})
    random.seed(3)
    random.shuffle(mcs)
    for k in mcs[:25]:
        assert _src.parts_for(k) == _old_parts_for(k), k


def test_parts_by_number_matches_old_scan():
    pns = []
    for lst, flds in ((_src._m_parts, ("PART_NO", "MODEL")), (_src._m_bom, ("Part_YA", "Part_Model")),
                      (_src._m_parts_mc, ("PART_NO",))):
        for r in lst[:30]:
            for f in flds:
                if r.get(f):
                    pns.append(str(r.get(f)))
    random.seed(3)
    random.shuffle(pns)
    for q in pns[:60] + ["NOPE9999", "zz"]:
        assert _src.parts_by_number(q) == _old_parts_by_number(q), q


def test_alnum():
    assert _alnum("50601-7") == _alnum("50601 - 7") == "506017"
    assert _alnum(None) == ""
