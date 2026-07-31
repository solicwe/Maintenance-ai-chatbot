"""Admin master-data taxonomy JSON API (/api/master-data/*).

Type / Brand / Model / Category lists, edited from the Documents upload form's
gear modals (static/js/documents.js). Stored in data/master_data.json.

The legacy /api/mc/* and /api/breakdown/* routes were removed (no front-end
caller). The mc_engine / breakdown_db modules remain for the local-provider chat
path (breakdown_engine.py was deleted — CHAT_FIELDS_SHORT inlined into breakdown_db).
"""
import os
import json

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from utils.atomic_io import write_json_atomic

router = APIRouter()


# ─── Master Data APIs (Type / Brand / Model / Category) ──────────────
#
# Four parallel taxonomies, all editable from the Documents upload form's gear
# modals. Categories seed with the manual/ sub-folder names so the dropdown is
# usable out of the box; models start empty (free-form per install).

MASTER_DATA_PATH = os.path.join("data", "master_data.json")

# manual/ category sub-folders (must match groupByCategory order in documents.js).
_DEFAULT_CATEGORIES = ["Diagram", "Knowledge", "Maintenance", "Manual", "Parameter", "Troubleshooting"]
# Editable fields → whether a fresh store seeds defaults for that field.
_MASTER_FIELDS = ("types", "brands", "models", "categories")


def _load_master():
    data = {}
    if os.path.exists(MASTER_DATA_PATH):
        with open(MASTER_DATA_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    data.setdefault("types", [])
    data.setdefault("brands", [])
    data.setdefault("models", [])
    data.setdefault("categories", list(_DEFAULT_CATEGORIES))
    return data


def _save_master(data):
    # master_data.json holds real user taxonomy — write atomically.
    write_json_atomic(MASTER_DATA_PATH, data)


def _add_master(field: str, value: str):
    v = (value or "").strip()
    if not v:
        raise HTTPException(status_code=400, detail="Value is required")
    data = _load_master()
    if v in data[field]:
        raise HTTPException(status_code=409, detail="รายการนี้มีอยู่แล้ว")
    data[field].append(v)
    data[field].sort()
    _save_master(data)
    return {"status": "success", field: data[field]}


def _del_master(field: str, value: str):
    data = _load_master()
    if value not in data[field]:
        raise HTTPException(status_code=404, detail="ไม่พบรายการ")
    data[field].remove(value)
    _save_master(data)
    return {"status": "success", field: data[field]}


@router.get("/api/master-data")
def get_master_data():
    return _load_master()


class MasterItem(BaseModel):
    value: str


@router.post("/api/master-data/types")
def add_type(item: MasterItem):
    return _add_master("types", item.value)

@router.delete("/api/master-data/types/{value}")
def delete_type(value: str):
    return _del_master("types", value)

@router.post("/api/master-data/brands")
def add_brand(item: MasterItem):
    return _add_master("brands", item.value)

@router.delete("/api/master-data/brands/{value}")
def delete_brand(value: str):
    return _del_master("brands", value)

@router.post("/api/master-data/models")
def add_model(item: MasterItem):
    return _add_master("models", item.value)

@router.delete("/api/master-data/models/{value}")
def delete_model(value: str):
    return _del_master("models", value)

@router.post("/api/master-data/categories")
def add_category(item: MasterItem):
    return _add_master("categories", item.value)

@router.delete("/api/master-data/categories/{value}")
def delete_category(value: str):
    return _del_master("categories", value)
