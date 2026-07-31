"""User management API (/api/admin/users/*) — admin-only.

Manages named per-user accounts stored in data/users.json (see utils/user_store).
The two legacy env accounts (MTNBOT_ADMIN_PASSWORD / MTNBOT_USER_PASSWORD) are
NOT managed here — they remain in .env / the environment.

All routes are admin-only by virtue of the auth_guard middleware in run_web.py
(these paths are not in auth.is_user_allowed, so user role gets 403 and
unauthenticated callers get 401).
"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from utils import user_store
from utils.logger import logger

router = APIRouter()


class _CreateBody(BaseModel):
    username: str
    password: str
    role: str = "user"
    display_name: str = ""


class _ChangePwBody(BaseModel):
    new_password: str


@router.get("/api/admin/users")
def list_users():
    """List all named accounts (no password hashes returned)."""
    return {"users": user_store.list_users()}


@router.post("/api/admin/users", status_code=201)
def create_user(body: _CreateBody):
    """Create a new named account. Username is lowercased and must be unique."""
    try:
        user = user_store.create_user(
            body.username, body.password, body.role, body.display_name
        )
        logger.info(f"User created: {user['username']} role={user['role']}")
        return user
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/api/admin/users/{username}")
def delete_user(username: str):
    """Delete a named account. The env-configured admin/user accounts are unaffected."""
    ok = user_store.delete_user(username)
    if not ok:
        raise HTTPException(status_code=404, detail=f"User '{username}' not found")
    logger.info(f"User deleted: {username}")
    return {"deleted": username}


@router.put("/api/admin/users/{username}/password")
def change_password(username: str, body: _ChangePwBody):
    """Change the password of a named account."""
    try:
        ok = user_store.change_password(username, body.new_password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not ok:
        raise HTTPException(status_code=404, detail=f"User '{username}' not found")
    logger.info(f"Password changed for: {username}")
    return {"updated": username}
