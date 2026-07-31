"""Response Feedback JSON API (/api/feedback*).

Extracted from run_web.py — pure move, identical behavior and routes.
The `/feedback` Jinja page route stays in run_web.py.
"""
from typing import Optional

from fastapi import APIRouter, Request, HTTPException
from pydantic import BaseModel

from utils.logger import logger
from utils.sessions import session_id
from engines import feedback_engine as fb_engine

router = APIRouter()

# ─── Response Feedback API ───────────────────────────────────────────
# Records a user's rating (thumbs up/down) and optional comment on an AI
# answer. The feedback is logged to data/feedback.json AND indexed into a
# vector store so future similar questions can learn from it (see
# engines/feedback_engine.py). Allowed for the user role (in auth.is_user_allowed).


class FeedbackEntry(BaseModel):
    message_id: Optional[str] = None
    rating: str = ""          # "up" | "down" | ""
    comment: str = ""
    question: str = ""
    answer: str = ""


@router.post("/api/feedback")
def submit_feedback(entry: FeedbackEntry, http_request: Request):
    """Record user feedback on an AI response (thumbs up/down + comment)."""
    rating = (entry.rating or "").strip().lower()
    comment = (entry.comment or "").strip()
    if rating not in ("up", "down") and not comment:
        raise HTTPException(status_code=400, detail="กรุณาให้คะแนนหรือเขียนความคิดเห็นอย่างน้อยหนึ่งอย่าง")

    try:
        fb_engine.save_feedback(
            question=entry.question,
            answer=entry.answer,
            rating=rating,
            comment=comment,
            session=session_id(http_request),
        )
    except Exception as e:
        logger.error(f"Failed to save feedback: {e}")
        raise HTTPException(status_code=500, detail="บันทึกความคิดเห็นไม่สำเร็จ กรุณาลองใหม่")

    return {"status": "success", "message": "ขอบคุณสำหรับความคิดเห็นครับ"}


# ── Feedback management (admin) — list / edit / delete, like the MC list ──
# Not in auth.is_user_allowed, so the middleware restricts these to admin.

@router.get("/api/feedback/list")
def feedback_list():
    """All feedback records (newest first) for the management page."""
    return {"items": fb_engine.list_feedback()}


class FeedbackEdit(BaseModel):
    rating: Optional[str] = None
    comment: Optional[str] = None


@router.put("/api/feedback/{fid}")
def feedback_update(fid: str, edit: FeedbackEdit):
    """Edit a feedback record's rating/comment (re-indexes the learning loop)."""
    try:
        rec = fb_engine.update_feedback(fid, rating=edit.rating, comment=edit.comment)
    except KeyError:
        raise HTTPException(status_code=404, detail="ไม่พบรายการ feedback นี้")
    return {"status": "success", "message": "แก้ไขเรียบร้อย", "item": rec}


@router.delete("/api/feedback/{fid}")
def feedback_delete(fid: str):
    """Delete a feedback record (JSON log + vector index)."""
    if not fb_engine.delete_feedback(fid):
        raise HTTPException(status_code=404, detail="ไม่พบรายการ feedback นี้")
    return {"status": "success", "message": "ลบเรียบร้อย"}
