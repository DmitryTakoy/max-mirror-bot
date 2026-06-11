"""Button-based polls for MAX channels (MAX has no native polls).

A poll is a channel message with one callback button per option
(payload "vote:<poll_id>:<idx>"). Votes are stored in the DB and the
button labels are updated with live counters.
"""

import json
import logging

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.max_client import max_client
from app.models import Poll, PollVote

logger = logging.getLogger(__name__)

MAX_OPTIONS = 10


def parse_poll_command(text: str) -> tuple[str, list[str]] | None:
    """Parse "/poll Question | Option 1 | Option 2 [| ...]"."""
    body = text[len("/poll"):].strip()
    parts = [p.strip() for p in body.split("|") if p.strip()]
    if len(parts) < 3:
        return None
    return parts[0], parts[1:MAX_OPTIONS + 1]


async def _counts(session: AsyncSession, poll_id: int) -> dict[int, int]:
    rows = await session.execute(
        select(PollVote.option_idx, func.count(PollVote.id))
        .where(PollVote.poll_id == poll_id)
        .group_by(PollVote.option_idx)
    )
    return dict(rows.all())


def _keyboard(poll: Poll, counts: dict[int, int]) -> dict:
    options = json.loads(poll.options)
    buttons = [
        [
            {
                "type": "callback",
                "text": f"{label} — {counts.get(idx, 0)}",
                "payload": f"vote:{poll.id}:{idx}",
            }
        ]
        for idx, label in enumerate(options)
    ]
    return {"type": "inline_keyboard", "payload": {"buttons": buttons}}


async def publish_poll(
    session: AsyncSession,
    owner_max_user_id: int,
    chat_id: int,
    question: str,
    options: list[str],
) -> Poll:
    poll = Poll(
        owner_max_user_id=owner_max_user_id,
        chat_id=chat_id,
        question=question,
        options=json.dumps(options, ensure_ascii=False),
    )
    session.add(poll)
    await session.flush()

    result = await max_client.send_message_to_channel(
        chat_id,
        f"Опрос: {question}",
        attachments=[_keyboard(poll, {})],
    )
    poll.max_message_id = str(
        ((result.get("message") or {}).get("body") or {}).get("mid") or ""
    )
    await session.commit()
    logger.info("Published poll %s to MAX chat %s", poll.id, chat_id)
    return poll


async def handle_vote(
    session: AsyncSession, payload: str, voter_max_user_id: int
) -> str | None:
    """Register a vote from a "vote:<poll>:<idx>" callback; returns feedback."""
    try:
        _, poll_id_s, idx_s = payload.split(":")
        poll_id, option_idx = int(poll_id_s), int(idx_s)
    except ValueError:
        return None

    poll = await session.get(Poll, poll_id)
    if poll is None:
        return None
    options = json.loads(poll.options)
    if not 0 <= option_idx < len(options):
        return None

    stmt = pg_insert(PollVote).values(
        poll_id=poll_id, max_user_id=voter_max_user_id, option_idx=option_idx
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["poll_id", "max_user_id"],
        set_={"option_idx": option_idx},
    )
    await session.execute(stmt)
    await session.commit()

    counts = await _counts(session, poll_id)
    if poll.max_message_id:
        try:
            await max_client.edit_message_attachments(
                poll.max_message_id, [_keyboard(poll, counts)]
            )
        except Exception:
            logger.exception("Failed to refresh poll %s buttons", poll_id)

    return f"Ваш голос за «{options[option_idx]}» учтён"
