import logging
import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.max_client import max_client
from app.models import MaxChannelConnection, SyncProject, User
from app.schemas import MaxUpdate
from app.services import faq as faq_service
from app.services import polls as polls_service

logger = logging.getLogger(__name__)

SYNC_CHANNEL_PAYLOAD = "sync_channel"

WELCOME_TEXT = (
    "Привет! Я MAX Mirror Bot — зеркалирую посты из Telegram-канала в MAX-канал.\n\n"
    "Нажмите «Синхронизировать канал», чтобы начать."
)

SYNC_INSTRUCTIONS_TEXT = (
    "Чтобы подключить MAX-канал:\n\n"
    "1. Создайте канал в MAX (или откройте существующий).\n"
    "2. Добавьте этого бота в канал как администратора.\n\n"
    "Как только бот станет администратором канала, я пришлю подтверждение."
)

CHANNEL_CONNECTED_TEXT = (
    "Канал MAX подключён. Теперь отправьте ссылку на Telegram-канал"
)

TG_LINK_RE = re.compile(
    r"(?:https?://)?t\.me/([A-Za-z0-9_]{4,32})|^@([A-Za-z0-9_]{4,32})$"
)

TG_LINKED_TEXT = (
    "Telegram-канал @{username} подключён к MAX-каналу «{title}».\n\n"
    "Новые посты из Telegram будут автоматически зеркалироваться в MAX."
)

NO_MAX_CHANNEL_TEXT = (
    "Сначала подключите MAX-канал: добавьте бота администратором в канал MAX, "
    "затем отправьте ссылку на Telegram-канал ещё раз."
)

TG_LINK_NOT_RECOGNIZED_TEXT = (
    "Не удалось распознать сообщение. Доступно:\n"
    "- ссылка на Telegram-канал (https://t.me/имя или @имя) — подключить зеркало\n"
    "- /poll Вопрос | Вариант 1 | Вариант 2 — опубликовать опрос в MAX-канал\n"
    "- /faq — управление автоответами"
)

POLL_USAGE_TEXT = (
    "Формат: /poll Вопрос | Вариант 1 | Вариант 2 [| ещё варианты]"
)


async def handle_bot_started(session: AsyncSession, update: MaxUpdate) -> None:
    """User opened the bot: upsert the user and send a welcome with the sync button."""
    if update.user is None:
        logger.warning("bot_started update without user: %s", update)
        return

    user = await session.scalar(
        select(User).where(User.max_user_id == update.user.user_id)
    )
    if user is None:
        user = User(max_user_id=update.user.user_id)
        session.add(user)
    user.first_name = update.user.first_name
    user.username = update.user.username
    await session.commit()

    await max_client.send_message_to_user(
        update.user.user_id,
        WELCOME_TEXT,
        buttons=[
            [
                {
                    "type": "callback",
                    "text": "Синхронизировать канал",
                    "payload": SYNC_CHANNEL_PAYLOAD,
                }
            ]
        ],
    )


async def handle_sync_channel_callback(update: MaxUpdate) -> None:
    """User pressed the sync button: explain how to add the bot to a channel."""
    callback = update.callback or {}
    callback_user = callback.get("user") or {}
    user_id = callback_user.get("user_id") or (
        update.user.user_id if update.user else None
    )
    if user_id is None:
        logger.warning("message_callback update without user: %s", update)
        return

    await max_client.send_message_to_user(user_id, SYNC_INSTRUCTIONS_TEXT)


async def handle_bot_added(session: AsyncSession, update: MaxUpdate) -> None:
    """Bot was added to a channel as admin: store chat_id and notify the user."""
    if not update.is_channel:
        logger.info("bot_added to a non-channel chat %s, ignoring", update.chat_id)
        return
    if update.chat_id is None or update.user is None:
        logger.warning("bot_added update missing chat_id or user: %s", update)
        return

    connection = await session.scalar(
        select(MaxChannelConnection).where(
            MaxChannelConnection.chat_id == update.chat_id
        )
    )
    if connection is None:
        connection = MaxChannelConnection(chat_id=update.chat_id)
        session.add(connection)
    connection.max_user_id = update.user.user_id
    connection.title = update.title
    connection.is_channel = True
    connection.status = "connected"
    await session.commit()

    await max_client.send_message_to_user(update.user.user_id, CHANNEL_CONNECTED_TEXT)


def _extract_tg_username(text: str) -> str | None:
    match = TG_LINK_RE.search(text.strip())
    if not match:
        return None
    return match.group(1) or match.group(2)


async def _owned_connection(
    session: AsyncSession, user_id: int
) -> MaxChannelConnection | None:
    return await session.scalar(
        select(MaxChannelConnection)
        .where(
            MaxChannelConnection.max_user_id == user_id,
            MaxChannelConnection.status == "connected",
        )
        .order_by(MaxChannelConnection.id.desc())
    )


async def handle_poll_command(
    session: AsyncSession, user_id: int, text: str
) -> None:
    parsed = polls_service.parse_poll_command(text)
    if parsed is None:
        await max_client.send_message_to_user(user_id, POLL_USAGE_TEXT)
        return
    connection = await _owned_connection(session, user_id)
    if connection is None:
        await max_client.send_message_to_user(user_id, NO_MAX_CHANNEL_TEXT)
        return
    question, options = parsed
    await polls_service.publish_poll(
        session, user_id, connection.chat_id, question, options
    )
    await max_client.send_message_to_user(
        user_id, f"Опрос опубликован в канале «{connection.title or 'MAX'}»."
    )


async def handle_message_created(session: AsyncSession, update: MaxUpdate) -> None:
    """Direct message: a TG channel link, a /poll or /faq command, or a question."""
    message = update.message or {}
    sender = message.get("sender") or {}
    user_id = sender.get("user_id")
    text = (message.get("body") or {}).get("text") or ""
    recipient = message.get("recipient") or {}
    # Ignore messages posted in chats/channels: onboarding works in dialogs only.
    if recipient.get("chat_type") not in (None, "dialog"):
        return
    if user_id is None or not text:
        return

    if text.startswith("/poll"):
        await handle_poll_command(session, user_id, text)
        return
    if text.startswith("/faq"):
        reply = await faq_service.handle_command(session, user_id, text)
        await max_client.send_message_to_user(user_id, reply)
        return

    username = _extract_tg_username(text)
    if username is None:
        # not a link or command: try the FAQ before giving up
        answer = await faq_service.find_answer(session, text)
        await max_client.send_message_to_user(
            user_id, answer or TG_LINK_NOT_RECOGNIZED_TEXT
        )
        return

    connection = await _owned_connection(session, user_id)
    if connection is None:
        await max_client.send_message_to_user(user_id, NO_MAX_CHANNEL_TEXT)
        return

    user = await session.scalar(select(User).where(User.max_user_id == user_id))
    if user is None:
        user = User(max_user_id=user_id, first_name=sender.get("first_name"))
        session.add(user)
        await session.flush()

    project = await session.scalar(
        select(SyncProject).where(
            SyncProject.user_id == user.id,
            SyncProject.max_connection_id == connection.id,
        )
    )
    if project is None:
        project = SyncProject(user_id=user.id, max_connection_id=connection.id)
        session.add(project)
        await session.flush()
    project.telegram_channel = username
    project.status = "active"

    # The same TG channel re-linked to another MAX channel replaces the old link,
    # otherwise posts would mirror to both.
    stale_projects = await session.scalars(
        select(SyncProject).where(
            SyncProject.user_id == user.id,
            SyncProject.telegram_channel == username,
            SyncProject.id != project.id,
            SyncProject.status == "active",
        )
    )
    for stale in stale_projects:
        stale.status = "replaced"
    await session.commit()

    await max_client.send_message_to_user(
        user_id,
        TG_LINKED_TEXT.format(username=username, title=connection.title or "MAX"),
    )


async def process_update(session: AsyncSession, update: MaxUpdate) -> None:
    if update.update_type == "bot_started":
        await handle_bot_started(session, update)
    elif update.update_type == "bot_added":
        await handle_bot_added(session, update)
    elif update.update_type == "message_callback":
        callback = update.callback or {}
        payload = callback.get("payload") or ""
        if payload == SYNC_CHANNEL_PAYLOAD:
            await handle_sync_channel_callback(update)
        elif payload.startswith("vote:"):
            voter = (callback.get("user") or {}).get("user_id")
            if voter is not None:
                feedback = await polls_service.handle_vote(session, payload, voter)
                callback_id = callback.get("callback_id")
                if callback_id:
                    await max_client.answer_callback(callback_id, feedback)
    elif update.update_type == "message_created":
        await handle_message_created(session, update)
    else:
        logger.debug("Unhandled update_type: %s", update.update_type)
