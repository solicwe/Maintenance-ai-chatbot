"""Per-browser session id, shared by the chat handler and the feedback endpoints
(and anything else that scopes state to a browser). Kept neutral so route groups
in routers/* don't have to import run_web."""
from fastapi import Request

from utils.conversation_memory import DEFAULT_SESSION


def session_id(request: Request) -> str:
    """Stable per-browser id used to scope chat memory + troubleshooting."""
    return request.session.get("sid") or DEFAULT_SESSION
