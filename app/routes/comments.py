import logging
import re
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.models import Comment, SyncProject
from app.services import faq as faq_service
from app.services.initdata import extract_user, validate_init_data
from app.services.moderation import ModerationError, moderate_comment

logger = logging.getLogger(__name__)

router = APIRouter(tags=["comments"])

THREAD_KEY_RE = re.compile(r"^p\d+-\d+$")

MINIAPP_HTML = Path(__file__).resolve().parent.parent / "static" / "miniapp.html"


class CommentIn(BaseModel):
    thread: str
    text: str = Field(min_length=1, max_length=2000)


class CommentOut(BaseModel):
    id: int
    author_name: str
    max_user_id: int
    text: str
    created_at: str


def _require_auth(x_init_data: str | None) -> dict:
    if not x_init_data:
        logger.warning("comments auth: X-Init-Data header is missing")
        raise HTTPException(status_code=401, detail="Missing init data")
    params = validate_init_data(x_init_data)
    if params is None:
        logger.warning(
            "comments auth: signature check failed, len=%s, head=%r",
            len(x_init_data),
            x_init_data[:120],
        )
        raise HTTPException(status_code=401, detail="Invalid init data signature")
    user = extract_user(params)
    # mini-app initData uses "id", webhook updates use "user_id"
    if user is not None and "id" in user and "user_id" not in user:
        user["user_id"] = user["id"]
    if user is None or "user_id" not in user:
        logger.warning("comments auth: no user in init data, keys=%s", list(params))
        raise HTTPException(status_code=401, detail="No user in init data")
    return user


def _check_thread(thread: str) -> str:
    if not THREAD_KEY_RE.match(thread):
        raise HTTPException(status_code=400, detail="Bad thread key")
    return thread


async def _ensure_comments_enabled(session: AsyncSession, thread: str) -> None:
    """403 if the project that owns this thread has comments disabled."""
    try:
        project_id = int(thread.split("-")[0][1:])
    except ValueError:
        return
    enabled = await session.scalar(
        select(SyncProject.comments_enabled).where(SyncProject.id == project_id)
    )
    if enabled is False:
        raise HTTPException(
            status_code=403, detail="Комментарии отключены для этого канала."
        )


def _to_out(comment: Comment) -> CommentOut:
    return CommentOut(
        id=comment.id,
        author_name=comment.author_name,
        max_user_id=comment.max_user_id,
        text=comment.text,
        created_at=comment.created_at.isoformat(),
    )


@router.get("/miniapp", response_class=HTMLResponse, include_in_schema=False)
async def miniapp_page() -> str:
    return MINIAPP_HTML.read_text(encoding="utf-8")


@router.get("/api/comments", response_model=list[CommentOut])
async def list_comments(
    thread: str,
    session: AsyncSession = Depends(get_session),
    x_init_data: str | None = Header(default=None),
) -> list[CommentOut]:
    _require_auth(x_init_data)
    _check_thread(thread)
    await _ensure_comments_enabled(session, thread)
    comments = await session.scalars(
        select(Comment).where(Comment.thread_key == thread).order_by(Comment.id)
    )
    return [_to_out(c) for c in comments]


@router.post("/api/comments", response_model=CommentOut)
async def create_comment(
    body: CommentIn,
    session: AsyncSession = Depends(get_session),
    x_init_data: str | None = Header(default=None),
) -> CommentOut:
    user = _require_auth(x_init_data)
    _check_thread(body.thread)
    await _ensure_comments_enabled(session, body.thread)

    max_user_id = int(user["user_id"])
    text = body.text.strip()
    try:
        await moderate_comment(session, max_user_id, text)
    except ModerationError as err:
        raise HTTPException(status_code=422, detail=err.user_message) from err

    name = " ".join(
        part
        for part in [user.get("first_name"), user.get("last_name")]
        if part
    ) or "Аноним"
    comment = Comment(
        thread_key=body.thread,
        max_user_id=max_user_id,
        author_name=name[:255],
        text=text,
    )
    session.add(comment)
    await session.commit()
    await session.refresh(comment)

    await faq_service.maybe_reply_in_thread(session, body.thread, text)
    return _to_out(comment)
