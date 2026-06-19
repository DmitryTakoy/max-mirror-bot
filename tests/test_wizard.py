"""End-to-end tests for the setup wizard driven via MAX webhook updates."""

from sqlalchemy import select

from app.models import MaxChannelConnection, SyncProject, User
from app.schemas import MaxUpdate, MaxUser
from app.services import onboarding

USER_ID = 555
CHAT_ID = -1001234


def started():
    return MaxUpdate(
        update_type="bot_started",
        user=MaxUser(user_id=USER_ID, first_name="Иван"),
    )


def added():
    return MaxUpdate(
        update_type="bot_added",
        chat_id=CHAT_ID,
        is_channel=True,
        title="Мой MAX-канал",
        user=MaxUser(user_id=USER_ID),
    )


def dialog_message(text: str):
    return MaxUpdate(
        update_type="message_created",
        message={
            "sender": {"user_id": USER_ID, "first_name": "Иван"},
            "recipient": {"chat_type": "dialog"},
            "body": {"text": text},
        },
    )


def callback(payload: str):
    return MaxUpdate(
        update_type="message_callback",
        callback={"user": {"user_id": USER_ID}, "payload": payload},
        message={"body": {"mid": "mid.features"}},
    )


def _payloads(buttons):
    return [b["payload"] for row in (buttons or []) for b in row]


async def _project(session) -> SyncProject:
    return await session.scalar(select(SyncProject))


async def test_welcome_describes_all_features(session, max_spy):
    await onboarding.process_update(session, started())

    assert len(max_spy.user_messages) == 1
    text = max_spy.last_user_text
    for keyword in ("Зеркалирование", "Комментарии", "Опросы", "FAQ", "выключить"):
        assert keyword in text
    assert _payloads(max_spy.user_messages[-1]["buttons"]) == [
        onboarding.SYNC_CHANNEL_PAYLOAD
    ]


async def test_full_wizard_preset_backfill_and_toggles(session, max_spy):
    await onboarding.process_update(session, started())
    await onboarding.process_update(session, added())

    connection = await session.scalar(select(MaxChannelConnection))
    assert connection is not None and connection.status == "connected"

    # link the Telegram channel -> wizard asks for the backfill size
    await onboarding.process_update(session, dialog_message("https://t.me/durov"))
    project = await _project(session)
    assert project.status == "configuring"
    assert project.setup_step == "backfill"
    assert project.telegram_channel == "durov"
    assert _payloads(max_spy.user_messages[-1]["buttons"]) == [
        "bf:10",
        "bf:50",
        "bf:100",
        "bf:custom",
    ]

    # choose 50 -> move to the feature toggles
    await onboarding.process_update(session, callback("bf:50"))
    await session.refresh(project)
    assert project.backfill_limit == 50
    assert project.setup_step == "features"
    assert _payloads(max_spy.user_messages[-1]["buttons"]) == [
        "ft:posts",
        "ft:comments",
        "ft:polls",
        "ft:done",
    ]

    # turn comments off (default on) -> keyboard is edited in place
    await onboarding.process_update(session, callback("ft:comments"))
    await session.refresh(project)
    assert project.comments_enabled is False
    assert project.mirror_posts is True
    assert project.polls_enabled is True
    assert max_spy.keyboard_edits, "toggle should edit the existing message"

    # finish -> project becomes active and the summary is sent
    await onboarding.process_update(session, callback("ft:done"))
    await session.refresh(project)
    assert project.status == "active"
    assert project.setup_step is None
    summary = max_spy.last_user_text
    assert "перенос постов" in summary
    assert "комментарии" not in summary  # was disabled
    assert "50" in summary


async def test_custom_backfill_input(session, max_spy):
    await onboarding.process_update(session, started())
    await onboarding.process_update(session, added())
    await onboarding.process_update(session, dialog_message("@durov"))

    await onboarding.process_update(session, callback("bf:custom"))
    project = await _project(session)
    await session.refresh(project)
    assert project.setup_step == "backfill_custom"

    # a free-text number is interpreted as the custom backfill size
    await onboarding.process_update(session, dialog_message("75 постов"))
    await session.refresh(project)
    assert project.backfill_limit == 75
    assert project.setup_step == "features"


async def test_backfill_limit_is_capped(session, max_spy):
    await onboarding.process_update(session, started())
    await onboarding.process_update(session, added())
    await onboarding.process_update(session, dialog_message("@durov"))
    await onboarding.process_update(session, callback("bf:custom"))
    await onboarding.process_update(session, dialog_message("999999"))

    project = await _project(session)
    await session.refresh(project)
    assert project.backfill_limit == onboarding.MAX_BACKFILL


async def test_link_without_max_channel_is_rejected(session, max_spy):
    # user opened the bot but never added it to a MAX channel
    await onboarding.process_update(session, started())
    await onboarding.process_update(session, dialog_message("@durov"))

    assert max_spy.last_user_text == onboarding.NO_MAX_CHANNEL_TEXT
    assert await session.scalar(select(SyncProject)) is None
