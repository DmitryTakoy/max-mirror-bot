"""Owner-managed FAQ with keyword auto-replies.

Commands in the bot dialog:
    /faq add ключевые слова | ответ
    /faq list
    /faq del <id>
"""

import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Comment, Faq, SyncProject, User

WORD_RE = re.compile(r"[а-яёa-z0-9]+", re.IGNORECASE)

FAQ_HELP = (
    "Команды FAQ:\n"
    "/faq add ключевые слова | ответ — добавить автоответ\n"
    "/faq list — список автоответов\n"
    "/faq del <номер> — удалить автоответ"
)


def _tokens(text: str) -> set[str]:
    return {w.lower() for w in WORD_RE.findall(text) if len(w) > 2}


async def handle_command(
    session: AsyncSession, owner_max_user_id: int, text: str
) -> str:
    """Process a "/faq ..." command, return the reply text."""
    body = text[len("/faq"):].strip()
    if body.startswith("add "):
        payload = body[4:]
        if "|" not in payload:
            return "Формат: /faq add ключевые слова | ответ"
        keywords, answer = (p.strip() for p in payload.split("|", 1))
        if not keywords or not answer:
            return "Формат: /faq add ключевые слова | ответ"
        faq = Faq(
            owner_max_user_id=owner_max_user_id,
            keywords=keywords[:500],
            answer=answer,
        )
        session.add(faq)
        await session.commit()
        return f"Автоответ #{faq.id} добавлен (триггеры: {keywords})"

    if body == "list" or body == "":
        faqs = (
            await session.scalars(
                select(Faq)
                .where(Faq.owner_max_user_id == owner_max_user_id)
                .order_by(Faq.id)
            )
        ).all()
        if not faqs:
            return "Автоответов пока нет.\n\n" + FAQ_HELP
        lines = [f"#{f.id}: [{f.keywords}] → {f.answer[:80]}" for f in faqs]
        return "Ваши автоответы:\n" + "\n".join(lines)

    if body.startswith("del "):
        try:
            faq_id = int(body[4:].strip())
        except ValueError:
            return "Формат: /faq del <номер>"
        faq = await session.get(Faq, faq_id)
        if faq is None or faq.owner_max_user_id != owner_max_user_id:
            return f"Автоответ #{faq_id} не найден"
        await session.delete(faq)
        await session.commit()
        return f"Автоответ #{faq_id} удалён"

    return FAQ_HELP


async def find_answer(
    session: AsyncSession, text: str, owner_max_user_id: int | None = None
) -> str | None:
    """Match the text against FAQ triggers; any trigger token hit wins."""
    query = select(Faq)
    if owner_max_user_id is not None:
        query = query.where(Faq.owner_max_user_id == owner_max_user_id)
    faqs = (await session.scalars(query)).all()

    text_tokens = _tokens(text)
    if not text_tokens:
        return None
    best: tuple[int, str] | None = None
    for faq in faqs:
        hits = len(_tokens(faq.keywords) & text_tokens)
        if hits and (best is None or hits > best[0]):
            best = (hits, faq.answer)
    return best[1] if best else None


async def maybe_reply_in_thread(
    session: AsyncSession, thread_key: str, text: str
) -> None:
    """Add an auto-reply comment when the text matches the project owner's FAQ."""
    try:
        project_id = int(thread_key.split("-")[0][1:])
    except ValueError:
        return
    owner_max_id = await session.scalar(
        select(User.max_user_id)
        .join(SyncProject, SyncProject.user_id == User.id)
        .where(SyncProject.id == project_id)
    )
    if owner_max_id is None:
        return
    answer = await find_answer(session, text, owner_max_id)
    if answer is None:
        return
    session.add(
        Comment(
            thread_key=thread_key,
            max_user_id=0,
            author_name="Автоответ",
            text=answer,
        )
    )
    await session.commit()
