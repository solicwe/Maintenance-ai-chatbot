"""Smart FAQ suggestions from manual content — extracted from run_web.py.

`build_faq()` is the body of the old GET /api/faq handler; run_web's route is now a
thin wrapper. error_db.json is parsed once and cached by mtime (it is multi-MB and
hit on every chat-page open / clear-history).
"""
import os
import re
import json
import random

from config import config


def _build_faq_pool(items: list) -> dict:
    """Categorize errors and build diverse question pools by topic."""
    # Topic detection keywords
    topic_map = {
        "servo_motor": {
            "keywords": ["servo", "motor", "amplifier", "overcurrent", "overload", "torque"],
            "templates": [
                ("Servo alarm แก้ยังไง", "Servo alarm ขึ้น error ต้องตรวจสอบอะไรบ้าง"),
                ("Motor ร้อนผิดปกติ", "Motor overheat หรือ overload สาเหตุและวิธีแก้ไข"),
                ("Servo drive ไม่ทำงาน", "Servo drive ไม่ทำงาน ตรวจสอบขั้นตอนอะไรบ้าง"),
            ],
        },
        "encoder": {
            "keywords": ["encoder", "misread", "position"],
            "templates": [
                ("Encoder error ตรวจสอบยังไง", "Encoder error สาเหตุและขั้นตอนการตรวจสอบ"),
                ("ตำแหน่ง robot คลาดเคลื่อน", "Robot position ผิดพลาด คลาดเคลื่อน สาเหตุอะไรได้บ้าง"),
            ],
        },
        "cpu_board": {
            "keywords": ["cpu", "bus error", "board", "1ra", "1sb", "1sp", "fpga"],
            "templates": [
                ("CPU error ต้องทำอย่างไร", "CPU error เกิดขึ้น ต้องตรวจสอบและแก้ไขอย่างไร"),
                ("Board เสีย เปลี่ยนตัวไหน", "Board ภายใน controller เสีย ต้องเปลี่ยนตัวไหนบ้าง"),
                ("BUS error สาเหตุ", "BUS error สาเหตุที่เป็นไปได้และวิธีแก้ไข"),
            ],
        },
        "power": {
            "keywords": ["power", "voltage", "battery", "regenerat"],
            "templates": [
                ("Battery ต้องเปลี่ยนตัวไหน", "Battery error ต้องเปลี่ยน battery ตัวไหน ยี่ห้ออะไร"),
                ("ไฟเลี้ยงผิดปกติ", "Power supply หรือ voltage ผิดปกติ ตรวจสอบยังไง"),
            ],
        },
        "communication": {
            "keywords": ["communication", "network", "ethernet", "i/o"],
            "templates": [
                ("Communication error", "Communication error ระหว่าง controller กับอุปกรณ์ แก้ยังไง"),
                ("I/O ไม่ทำงาน", "I/O module ไม่ทำงาน สาเหตุและวิธีตรวจสอบ"),
            ],
        },
        "safety": {
            "keywords": ["e-stop", "emergency", "collision", "limit", "brake", "safety"],
            "templates": [
                ("E-Stop ค้าง reset ไม่ได้", "Emergency stop ค้าง กด reset ไม่ได้ ทำยังไง"),
                ("Brake release ยังไง", "วิธี release brake ของ robot แต่ละแกน"),
                ("Robot ชนแล้วทำยังไง", "Robot เกิด collision ชนชิ้นงาน ขั้นตอนการแก้ไข"),
            ],
        },
        "teaching": {
            "keywords": ["teach", "program", "memory", "data", "calibrat"],
            "templates": [
                ("Teach data หาย", "Teach data หาย หรือเสีย ต้อง backup/restore ยังไง"),
                ("Calibration robot", "วิธี calibration robot ขั้นตอนละเอียด"),
            ],
        },
        "thermal": {
            "keywords": ["overheat", "temperature", "thermal", "cooling"],
            "templates": [
                ("ระบบร้อนเกิน", "Controller หรือ motor อุณหภูมิสูงเกิน สาเหตุและวิธีแก้"),
            ],
        },
    }

    # Classify items into topics
    topic_codes = {}  # topic -> list of (code, msg)
    for code, info in items:
        ctx = (info.get("context") or "").lower()  # context may be null in the DB
        m = re.search(r'error message\s*:\s*(.+?)(?:\n|error processing)', ctx)
        msg = m.group(1).strip() if m else ""
        matched = False
        for topic, cfg in topic_map.items():
            if any(kw in msg or kw in ctx[:300] for kw in cfg["keywords"]):
                topic_codes.setdefault(topic, []).append((code, msg))
                matched = True
                break
        if not matched:
            topic_codes.setdefault("_other", []).append((code, msg))

    return topic_codes, topic_map


_FAQ_DB_CACHE = {"mtime": None, "db": None}


def _faq_db() -> dict:
    """error_db.json parsed once and reused until the file changes. get_faq is hit
    on every chat-page open AND every clear-history, and the file is multi-MB — a
    fresh json.load each time was the dominant cost on the most common user action."""
    db_path = config.get("database.error_db_path")
    try:
        mt = os.path.getmtime(db_path)
    except OSError:
        return {}
    if _FAQ_DB_CACHE["mtime"] != mt:
        try:
            with open(db_path, "r", encoding="utf-8") as f:
                _FAQ_DB_CACHE["db"] = json.load(f)
            _FAQ_DB_CACHE["mtime"] = mt
        except Exception:
            return _FAQ_DB_CACHE["db"] or {}
    return _FAQ_DB_CACHE["db"] or {}


def build_faq(doc_type: str = "", brand: str = "", model: str = "", count: int = 6):
    """Return smart, diverse FAQ suggestions based on manual content."""
    db = _faq_db()
    if not db:
        return {"faq": []}

    # error_db is list-per-code ({code: [entry, ...]}); use the first entry as the
    # representative dict (older dict-per-code files still work).
    def _first(v):
        if isinstance(v, list):
            return v[0] if v else {}
        return v if isinstance(v, dict) else {}

    # Filter by scope
    items = [(k, _first(v)) for k, v in db.items()]
    if doc_type:
        items = [(k, v) for k, v in items if v.get("doc_type", "") == doc_type]
    if brand:
        items = [(k, v) for k, v in items if v.get("brand", "") == brand]
    if model:
        items = [(k, v) for k, v in items if v.get("model", "") == model]

    if not items:
        return {"faq": []}

    topic_codes, topic_map = _build_faq_pool(items)

    # Build diverse FAQ: pick from different topics
    faq_pool = []

    # 1) Topic-based questions (varied templates)
    for topic, _codes in topic_codes.items():
        if topic == "_other":
            continue
        templates = topic_map.get(topic, {}).get("templates", [])
        if templates:
            label, q = random.choice(templates)
            faq_pool.append({"label": label, "q": q, "_topic": topic})

    # 2) Random specific error codes (pick interesting ones with full context)
    specific_pool = []
    for code, info in items:
        ctx = info.get("context") or ""  # context may be null in the DB
        if len(ctx) > 200:  # Only errors with substantial documentation
            m = re.search(r'Error message\s*:\s*(.+?)(?:\n|Error processing)', ctx)
            if m:
                msg = m.group(1).strip()[:60]
                specific_pool.append({
                    "label": f"{code}: {msg}",
                    "q": f"Error {code} คืออะไร สาเหตุและวิธีแก้ไข"
                })

    # 3) General maintenance questions (always useful)
    general = [
        {"label": "PM Checklist", "q": "รายการตรวจสอบ Preventive Maintenance ที่ควรทำ"},
        {"label": "วิธี Reset Alarm", "q": "วิธี reset alarm ของ controller"},
        {"label": "Wiring ที่ต้องตรวจ", "q": "สายไฟและ harness ที่ควรตรวจสอบเป็นประจำ"},
        {"label": "ตรวจสอบเบื้องต้น", "q": "เครื่องจักรไม่ทำงาน ขั้นตอนตรวจสอบเบื้องต้น"},
        {"label": "อะไหล่สำรอง", "q": "อะไหล่ที่ควรมีสำรองไว้มีอะไรบ้าง"},
    ]

    # Compose final list: mix of topic + specific + general
    selected = []

    # Pick topic-based (up to 3, random from available)
    random.shuffle(faq_pool)
    selected.extend(faq_pool[:3])

    # Pick specific error codes (up to 2)
    if specific_pool:
        selected.extend(random.sample(specific_pool, min(2, len(specific_pool))))

    # Fill remaining with general
    remaining = count - len(selected)
    if remaining > 0 and general:
        selected.extend(random.sample(general, min(remaining, len(general))))

    # Shuffle final order and trim
    random.shuffle(selected)
    selected = selected[:count]

    # Remove internal _topic key
    for item in selected:
        item.pop("_topic", None)

    return {"faq": selected}
