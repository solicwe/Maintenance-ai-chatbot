"""Cross-reference composer.

Joins the three structured sources (machine list, parts inventory, repair
history) into LLM context sections, so an error answer can also say which part
caused it, whether the spare is in stock, and what was already tried on THIS
machine (and whether it worked). The machine knows no parts; the manual/error
knows the parts — this layer brings in inventory + history to "cut" against them.

Output is plain text sections marked "=== ... ===" (the system prompt already
knows how to read those). All sections come from real data (mssql / local
providers); there is no sample-data tagging.
"""

import re

from utils.logger import logger
from engines.data_sources import get_source

# Bare part-number shapes a user might type (e.g. YA74301326, 50601-1146).
_PART_RE = re.compile(r"\b([A-Za-z]{1,3}\d{5,}|\d{4,}[-/]\d{2,}[-/A-Za-z0-9]*)\b")


def _is_zero(v):
    try:
        return float(v) <= 0
    except (TypeError, ValueError):
        return False


def _g(d, *keys, default="-"):
    """First non-empty value among keys — bridges real SQL columns (MC_*/PART_*)
    and the legacy lowercase shape."""
    for k in keys:
        v = d.get(k)
        if v not in (None, ""):
            return v
    return default


_MC_MODEL_KEYS = (
    "MC_Model_GW1_No1", "MC_Model_GW1_No2", "MC_Model_GW1_No3", "MC_Model_GW1_No4",
    "MC_Model_GW1_No5", "MC_Model_GW1_No6", "MC_Model_GW2_No1", "MC_Model_GW2_No2",
    "MC_Model_GW2_No3", "MC_Model_GW2_No4", "MC_Model_GW2_No5", "MC_Model_GW2_No6",
)
_MC_COMPONENTS = (
    ("Main Controller", "MC_Common_MC_Main_Controller"),
    ("Drive Controller", "MC_Common_MC_Drive_Controller"),
    ("Drive Unit", "MC_Common_MC_Drive_Unit"),
    ("Manipulator", "MC_Common_MC_Manipulator"),
    ("Tools", "MC_Common_MC_Tools"),
    ("Cooling System", "MC_Common_MC_Cooling_System"),
    ("Safety Device", "MC_Common_MC_Safaty_Device"),
)


def _machine_section(m, tag):
    """Full machine profile from the MC list — name, models, components, line,
    so the AI can describe the machine and use it to ground the diagnosis."""
    models = [m.get(k) for k in _MC_MODEL_KEYS if m.get(k) not in (None, "", "-")]
    if not models and m.get("model"):
        models = [m.get("model")]
    comps = [f"{label}: {m.get(key)}" for label, key in _MC_COMPONENTS
             if m.get(key) not in (None, "", "-")]

    lines = [
        f"=== Machine Info{tag} ===",
        f"MC ID: {_g(m, 'MC_ID', 'mc_id')} | Code: {_g(m, 'MC_Code', 'code')} | ชื่อ: {_g(m, 'MC_Name', 'name')}",
        f"ประเภท/กลุ่ม: {_g(m, 'MC_Type', 'type')} / {_g(m, 'MC_Group', 'group')} | "
        f"Maker: {_g(m, 'MC_Maker', 'maker')} | Line: {_g(m, 'MC_Line', 'line')} | Shop: {_g(m, 'MC_Shop', 'shop')}",
    ]
    if models:
        lines.append("รุ่น (Model): " + ", ".join(str(x) for x in models))
    if comps:
        lines.append("ส่วนประกอบหลัก: " + " | ".join(comps))
    proc = _g(m, "MC_Process", "process", default="")
    if proc not in ("", "-"):
        lines.append(f"กระบวนการ (Process): {proc}")
    spec = _g(m, "MC_Spec", "spec", default="")
    if spec not in ("", "-"):
        lines.append(f"Spec: {spec}")
    install = _g(m, "MC_Install_Date", "install_date", default="")
    if install not in ("", "-"):
        lines.append(f"ติดตั้งเมื่อ: {install}")
    return "\n".join(lines)


def _parts_section(parts, tag):
    lines = [
        f"=== Parts Inventory (MT_Part){tag} ===",
        "อะไหล่ของเครื่องนี้ (จาก spare-part list) พร้อมจำนวนคงเหลือในคลัง — "
        "ใช้บอกว่ามีของเปลี่ยนไหม/ควรเปลี่ยนตัวไหน:",
        "| Part No | ชื่อ | จุดติดตั้ง | คงเหลือ | ที่เก็บ | อะไหล่ทดแทน |",
        "|---------|------|-----------|---------|--------|------------|",
    ]
    for p in parts:
        qty = _g(p, "LOGICAL_STOCK_QUANTITY", "stock_qty", default=None)
        unit = _g(p, "UNIT_CODE", "unit", default="")
        if qty in (None, "-", ""):
            stock = "ไม่ทราบ (ไม่พบในคลัง MT_Part)"
        else:
            try:
                out_of_stock = float(qty) <= 0
            except (TypeError, ValueError):
                out_of_stock = False
            stock = f"{qty} {unit}".strip() + ("  (หมด)" if out_of_stock else "")
        portion = _g(p, "MC_Portion", default="")
        equiv = _g(p, "EQUIVALENT_PART_NO", default="")
        lines.append(
            f"| {_g(p, 'PART_NO', 'part_no')} | {_g(p, 'PART_NAME', 'name')} | "
            f"{portion if portion != '-' else ''} | {stock} | {_g(p, 'STOCK_LOCATION', 'location')} | "
            f"{equiv if equiv != '-' else ''} |"
        )
    return "\n".join(lines)


def _diagrams_section(diagrams, tag):
    lines = [
        f"=== Diagrams{tag} ===",
        "ไดอะแกรม/รูปที่เกี่ยวข้อง — ถ้าเหมาะสมกับคำตอบ ให้แทรกอ้างอิงในคำตอบด้วย token [Diagram: ชื่อไฟล์] (ระบบจะแสดงรูปให้):",
    ]
    for d in diagrams:
        lines.append(f"- [Diagram: {d.get('file','')}] — {d.get('title','')} (รุ่น {d.get('model','-')})")
    return "\n".join(lines)


def _pm_section(rows, tag):
    """PM standard (how to maintain) for this machine, from TB_PM_Std."""
    lines = [
        f"=== PM Standard (วิธีบำรุงรักษา){tag} ===",
        "มาตรฐานการ PM/ตรวจเช็คของเครื่องนี้ — บอกได้ว่าต้องตรวจ/ดูแลอะไร อย่างไร รอบเท่าไร:",
    ]
    for r in rows:
        portion = _g(r, "PM_Portion_Contents", default="")
        check = _g(r, "PM_Check_Items", default="")
        std = _g(r, "PM_Std_Detail", "PM_Std", default="")
        tool = _g(r, "PM_Tool", default="")
        period = _g(r, "PM_Period_Time", default="")
        seg = "-"
        if portion not in ("", "-"):
            seg += f" [{portion}]"
        if check not in ("", "-"):
            seg += f" ตรวจ: {check}"
        if std not in ("", "-"):
            seg += f" | เกณฑ์: {std}"
        if tool not in ("", "-"):
            seg += f" | เครื่องมือ: {tool}"
        if period not in ("", "-"):
            seg += f" | รอบ: {period}"
        lines.append(seg)
    return "\n".join(lines)


def _repairs_section(repairs, tag):
    """Repair history from TB_Log_Record (problem/rootcause/countermeasure) or the
    seed/Daily Report — reads all shapes via aliases."""
    lines = [
        f"=== Repair History (outcome){tag} ===",
        "ประวัติปัญหา/การซ่อมของเครื่องนี้ (ล่าสุดก่อน) — เคยเจออาการนี้ไหม เคยแก้ยังไง:",
    ]
    for r in repairs:
        date = _g(r, "Log_PM_Working_Date", "Report_Date", "date")
        problem = _g(r, "Log_PM_Record_Problem", "Problem", "symptom", default="")
        rootcause = _g(r, "Log_PM_Rootcause", default="")
        action = _g(r, "Log_PM_Countmeasure", "Action", "action", default="")
        part = _g(r, "Log_PM_Part", "parts_used", default="")
        seg = f"- {date}"
        if problem not in ("", "-"):
            seg += f" | อาการ: {problem}"
        if rootcause not in ("", "-"):
            seg += f" | สาเหตุ: {rootcause}"
        if action not in ("", "-"):
            seg += f" | แก้ไข: {action}"
        if part not in ("", "-"):
            seg += f" | อะไหล่: {part}"
        lines.append(seg)
    return "\n".join(lines)


def _breakdowns_section(rows, tag, by_code=""):
    """Breakdown/problem history from TB_Job_Assign_Daily_Report — the BROAD source
    (problem → cause → countermeasure for thousands of machines), newest first.
    `by_code` set → this is history for an ERROR CODE (across machines), not one machine."""
    intro = (f"ประวัติการเสีย/ปัญหาที่เกี่ยวกับรหัส {by_code} (จากหลายเครื่อง, ล่าสุดก่อน) — "
             f"เคยเจอโค้ดนี้ไหม สาเหตุคืออะไร เคยแก้ยังไง:") if by_code else \
            "ประวัติการเสีย/ปัญหาของเครื่องนี้จาก daily report (ล่าสุดก่อน) — เคยเจออาการนี้ไหม สาเหตุคืออะไร เคยแก้ยังไง:"
    lines = [
        f"=== Breakdown History (problem → cause → fix){tag} ===",
        intro,
    ]
    for r in rows:
        date = _g(r, "Job_Assign_Date", "date", default="")
        desc = _g(r, "Job_Description", "Event", default="")
        cause = _g(r, "Cause", default="")
        fix = _g(r, "Job_Countermeasure", default="")
        ec = _g(r, "Error_Code", default="")
        mins = _g(r, "Breakdown_Minute", default="")
        seg = f"- {date}" if date not in ("", "-") else "-"
        if ec not in ("", "-"):
            seg += f" | Error: {ec}"
        if desc not in ("", "-"):
            seg += f" | อาการ/งาน: {desc}"
        if cause not in ("", "-"):
            seg += f" | สาเหตุ: {cause}"
        if fix not in ("", "-"):
            seg += f" | แก้ไข: {fix}"
        if mins not in ("", "-", None, 0, "0"):
            seg += f" | เวลาเสีย: {mins} นาที"
        lines.append(seg)
    return "\n".join(lines)


def _part_lookup_section(parts, tag):
    """Direct part-number lookup (user typed a bare part number) — name, stock,
    location, alternative part, and which machines use it."""
    lines = [
        f"=== Part Lookup{tag} ===",
        "ข้อมูลอะไหล่จากเลข part ที่ผู้ใช้ถาม (ค้นจาก MT_Part / Jyobihin / BOM):",
    ]
    for p in parts:
        lines.append(f"\n**{p['part_no']}** — {p.get('name') or '(ไม่พบชื่อในระบบ)'}")
        det = []
        if p.get("model"):
            det.append(f"รุ่น/Model: {p['model']}")
        st = p.get("stock")
        if st is not None:
            det.append(f"คงเหลือ: {st} {p.get('unit') or ''}".strip() + ("  (หมด)" if _is_zero(st) else ""))
        else:
            det.append("คงเหลือ: ไม่ทราบ (ไม่พบในคลัง)")
        if p.get("location"):
            det.append(f"ที่เก็บ: {p['location']}")
        if p.get("maker"):
            det.append(f"ผู้ผลิต: {p['maker']}")
        if p.get("equivalent"):
            det.append(f"อะไหล่ทดแทน: {p['equivalent']}")
        lines.append(" · ".join(det))
        mc = p.get("machines") or []
        if mc:
            names = ", ".join(m["MC_Code"] + (f" ({m['MC_Name']})" if m.get("MC_Name") else "") for m in mc[:10])
            more = f" และอีก {p['machine_count'] - 10} เครื่อง" if p["machine_count"] > 10 else ""
            lines.append(f"ใช้กับเครื่อง ({p['machine_count']}): {names}{more}")
        else:
            lines.append("ใช้กับเครื่อง: ไม่พบใน BOM/Parts_MC")
    return "\n".join(lines)


def crossref_context(mc_hint="", error_code="", model="", query=""):
    """Build cross-reference context sections, or '' if nothing relevant.

    mc_hint     — machine id or name from the chat scope (e.g. ?equipment=RB-204)
    error_code  — detected error code (drives parts + history lookup)
    model       — manual scope model (fallback for parts lookup)
    """
    src = get_source()
    provider = getattr(src, "provider", "off")
    if provider == "off":
        return ""
    tag = ""  # real data (mssql/local); no sample tag

    machine = src.machine(mc_hint) if mc_hint else None
    eff_model = model
    eff_mc = mc_hint or ""
    if machine:
        # Works for both the real SQL row (MC_*) and the legacy shape.
        # MC_Code is the BOM + repair-history key, so prefer it.
        eff_model = machine.get("model") or machine.get("MC_Model_GW1_No1") or model
        eff_mc = machine.get("MC_Code") or machine.get("mc_id") or machine.get("MC_ID") or mc_hint or ""

    sections = []
    if machine:
        sections.append(_machine_section(machine, tag))

    # Parts: from this machine's BOM (needs MC_Code).
    if error_code or eff_mc:
        parts = src.parts_for(mc_id=eff_mc, error_code=error_code, model=eff_model)
        if parts:
            sections.append(_parts_section(parts, tag))

    # Repair history is machine-specific: show it whenever we resolved THIS
    # machine (newest repairs first). No machine → skip (avoids cross-machine).
    if machine and eff_mc:
        repairs = src.repairs_for(mc_id=eff_mc, error_code=error_code)
        if repairs:
            sections.append(_repairs_section(repairs, tag))

        # Broad breakdown/problem history from the daily reports (covers far more
        # machines than TB_Log_Record). Same machine gate to avoid cross-machine.
        breakdowns = src.breakdowns_for(mc_id=eff_mc, error_code=error_code)
        if breakdowns:
            sections.append(_breakdowns_section(breakdowns, tag))
    elif error_code:
        # No specific machine, but the user asked about an error code (e.g. "D0001")
        # → show past breakdowns that mention that code, across machines. (Repairs in
        # TB_Log_Record carry no codes, so only daily-report breakdowns are searchable.)
        code_bds = src.breakdowns_for(error_code=error_code)
        if code_bds:
            sections.append(_breakdowns_section(code_bds, tag, by_code=error_code))

    # Diagrams relate to the error/model, so they show whenever either is known.
    if error_code or eff_model:
        diagrams = src.diagrams_for(error_code=error_code, model=eff_model)
        if diagrams:
            sections.append(_diagrams_section(diagrams, tag))

    # PM standard (how to maintain) — joined by the machine's PM doc code.
    if machine:
        doc = machine.get("MC_PM_Std_Doc_Code")
        if doc:
            pm = src.pm_for(doc)
            if pm:
                sections.append(_pm_section(pm, tag))

    # Direct part-number lookup: if the question contains a bare part number,
    # resolve it across the parts masters + BOM (works without any machine).
    text = query or mc_hint or ""
    seen, part_hits = set(), []
    for tok in _PART_RE.findall(text):
        key = tok.strip().lower()
        if key in seen:
            continue
        seen.add(key)
        info = src.parts_by_number(tok)
        if info:
            part_hits.append(info)
        if len(part_hits) >= 3:
            break
    if part_hits:
        sections.append(_part_lookup_section(part_hits, tag))

    # Admin-defined custom SQL sources (added in /sources). Each whose match_by is
    # machine/error and whose key_column matches the asked code contributes a block.
    try:
        from engines import custom_sources
        custom_txt = custom_sources.context_text(mc_code=eff_mc, error_code=error_code)
        if custom_txt:
            sections.append(custom_txt)
    except Exception as e:
        logger.warning(f"custom-source context failed: {e}")

    return "\n\n".join(sections)
