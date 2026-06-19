"""Polls (command + gating) and FAQ matching."""

from sqlalchemy import select

from app.models import MaxChannelConnection, Poll, SyncProject, User
from app.schemas import MaxUpdate
from app.services import faq as faq_service
from app.services import onboarding
from app.services import polls as polls_service

OWNER_ID = 321


def parse(text):
    return polls_service.parse_poll_command(text)


def test_parse_poll_command():
    assert parse("/poll Кофе или чай? | Кофе | Чай") == (
        "Кофе или чай?",
        ["Кофе", "Чай"],
    )
    # fewer than two options is invalid
    assert parse("/poll Только вопрос | один") is None
    assert parse("/poll") is None


async def _setup_owner(session, *, polls_enabled: bool):
    user = User(max_user_id=OWNER_ID, first_name="Owner")
    session.add(user)
    await session.flush()
    conn = MaxChannelConnection(
        max_user_id=OWNER_ID, chat_id=-9001, title="MAX", status="connected"
    )
    session.add(conn)
    await session.flush()
    session.add(
        SyncProject(
            user_id=user.id,
            max_connection_id=conn.id,
            telegram_channel="durov",
            status="active",
            polls_enabled=polls_enabled,
        )
    )
    await session.commit()


def _poll_msg():
    return "/poll Вопрос | Вариант 1 | Вариант 2"


async def test_poll_published_when_enabled(session, max_spy):
    await _setup_owner(session, polls_enabled=True)
    await onboarding.handle_poll_command(session, OWNER_ID, _poll_msg())

    assert len(max_spy.channel_messages) == 1
    assert await session.scalar(select(Poll)) is not None
    assert "опубликован" in max_spy.last_user_text.lower()


async def test_poll_blocked_when_disabled(session, max_spy):
    await _setup_owner(session, polls_enabled=False)
    await onboarding.handle_poll_command(session, OWNER_ID, _poll_msg())

    assert max_spy.channel_messages == []
    assert await session.scalar(select(Poll)) is None
    assert max_spy.last_user_text == onboarding.POLLS_DISABLED_TEXT


async def test_faq_add_and_match(session):
    reply = await faq_service.handle_command(
        session, OWNER_ID, "/faq add доставка сроки | Доставка 1-3 дня"
    )
    assert "добавлен" in reply

    answer = await faq_service.find_answer(
        session, "А какие сроки доставки?", OWNER_ID
    )
    assert answer == "Доставка 1-3 дня"

    miss = await faq_service.find_answer(session, "погода завтра", OWNER_ID)
    assert miss is None
