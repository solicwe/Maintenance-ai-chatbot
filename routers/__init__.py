"""Router package for the JSON APIs extracted out of run_web.py.

Each module owns one `/api/<group>/*` surface as a FastAPI APIRouter. run_web
keeps the chat pipeline, auth, health, and the Jinja page routes; everything
else is included here via `register(app)`.
"""
from fastapi import FastAPI

from routers.knowledge import router as knowledge_router
from routers.documents import router as documents_router
from routers.settings import router as settings_router
from routers.feedback import router as feedback_router
from routers.sources import router as sources_router
from routers.data_admin import router as data_admin_router
from routers.users import router as users_router
from routers.machines import router as machines_router

# Order is cosmetic (FastAPI matches by path, not include order), but kept in the
# same sequence the routers were extracted for an easy diff against git history.
_ROUTERS = (
    knowledge_router,    # /api/knowledge/*
    documents_router,    # /api/documents/*
    settings_router,     # /api/settings/*
    feedback_router,     # /api/feedback*
    sources_router,      # /api/sources*
    data_admin_router,   # /api/master-data*
    users_router,        # /api/admin/users/*
    machines_router,     # /api/machines* (machine hub CRUD)
)


def register(app: FastAPI) -> None:
    """Mount every extracted JSON-API router on the given app."""
    for r in _ROUTERS:
        app.include_router(r)
