"""Layered comment anti-spam: rate limit -> links -> stop words -> flood.

Escalation: violations 1-2 -> warning, 3+ within a month -> 24h posting ban.
"""

import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Comment, CommentViolation

RATE_LIMIT = 5  # comments per RATE_WINDOW per user
RATE_WINDOW = timedelta(minutes=1)
BAN_AFTER_VIOLATIONS = 3
VIOLATIONS_WINDOW = timedelta(days=30)
BAN_DURATION = timedelta(hours=24)

LINK_RE = re.compile(
    r"(https?://|www\.|t\.me/|max\.ru/|@[a-zA-Z]\w{3,})", re.IGNORECASE
)

STOP_WORDS = [
    "казино",
    "ставки на спорт",
    "букмекер",
    "заработок в интернете",
    "пассивный доход",
    "крипта",
    "криптовалют",
    "инвестиции под",
    "схема заработка",
    "пиши в лс",
    "напиши мне в личку",
    "интим",
    "porn",
    "viagra",
]


class ModerationError(Exception):
    def __init__(self, reason: str, user_message: str, banned: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.user_message = user_message
        self.banned = banned


def _now() -> datetime:
    return datetime.now(timezone.utc)


def check_text(text: str) -> str | None:
    """Return violation reason or None if the text is clean."""
    lowered = text.lower()
    if LINK_RE.search(text):
        return "ссылки и упоминания запрещены"
    for word in STOP_WORDS:
        if word in lowered:
            return "запрещённая тематика"
    letters = [c for c in text if c.isalpha()]
    if len(letters) > 20:
        upper_ratio = sum(c.isupper() for c in letters) / len(letters)
        if upper_ratio > 0.7:
            return "слишком много капса"
    return None


async def _violations_count(session: AsyncSession, max_user_id: int) -> int:
    return (
        await session.scalar(
            select(func.count(CommentViolation.id)).where(
                CommentViolation.max_user_id == max_user_id,
                CommentViolation.created_at > _now() - VIOLATIONS_WINDOW,
            )
        )
    ) or 0


async def _is_banned(session: AsyncSession, max_user_id: int) -> bool:
    recent = await _violations_count(session, max_user_id)
    if recent < BAN_AFTER_VIOLATIONS:
        return False
    last = await session.scalar(
        select(func.max(CommentViolation.created_at)).where(
            CommentViolation.max_user_id == max_user_id
        )
    )
    return last is not None and last > _now() - BAN_DURATION


async def _record_violation(
    session: AsyncSession, max_user_id: int, reason: str
) -> ModerationError:
    session.add(CommentViolation(max_user_id=max_user_id, reason=reason))
    await session.commit()
    count = await _violations_count(session, max_user_id)
    if count >= BAN_AFTER_VIOLATIONS:
        return ModerationError(
            reason,
            f"Комментарий отклонён: {reason}. Вы нарушили правила {count} раз(а) — "
            f"возможность комментировать заблокирована на 24 часа.",
            banned=True,
        )
    return ModerationError(
        reason,
        f"Комментарий отклонён: {reason}. "
        f"Предупреждение {count}/{BAN_AFTER_VIOLATIONS - 1}: при повторных "
        f"нарушениях комментирование будет заблокировано.",
    )


async def moderate_comment(
    session: AsyncSession, max_user_id: int, text: str
) -> None:
    """Raise ModerationError if the comment must be rejected."""
    if await _is_banned(session, max_user_id):
        raise ModerationError(
            "ban",
            "Вы временно не можете комментировать из-за нарушений правил канала.",
            banned=True,
        )

    recent_comments = (
        await session.scalar(
            select(func.count(Comment.id)).where(
                Comment.max_user_id == max_user_id,
                Comment.created_at > _now() - RATE_WINDOW,
            )
        )
    ) or 0
    if max_user_id and recent_comments >= RATE_LIMIT:
        raise ModerationError(
            "rate", "Слишком много комментариев подряд — подождите минуту."
        )

    reason = check_text(text)
    if reason is not None:
        raise await _record_violation(session, max_user_id, reason)
