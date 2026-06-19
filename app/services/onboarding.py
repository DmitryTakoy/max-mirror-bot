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

# Backfill choice callbacks: "bf:10" | "bf:50" | "bf:100" | "bf:custom"
BACKFILL_PRESETS = (10, 50, 100)
MAX_BACKFILL = 1000

# Feature toggle callbacks: "ft:posts" | "ft:comments" | "ft:polls" | "ft:done"

WELCOME_TEXT = (
    "Привет! Я бот-зеркало Telegram → MAX.\n"
    "Я автоматически копирую публикации из вашего Telegram-канала в ваш канал "
    "в MAX и помогаю вести его.\n\n"
    "Что я умею:\n\n"
    "1. Зеркалирование постов. Всё новое, что выходит в Telegram-канале, "
    "автоматически появляется в MAX-канале: текст с форматированием (жирный, "
    "курсив, ссылки), фото, видео, аудио, файлы и альбомы из нескольких медиа.\n\n"
    "2. Перенос истории. При подключении я могу сразу перенести последние посты "
    "канала — вы сами выберете сколько (10, 50, 100 или своё число).\n\n"
    "3. Синхронизация изменений. Если вы отредактируете или удалите пост в "
    "Telegram, то же самое произойдёт и в MAX.\n\n"
    "4. Комментарии. Под каждым постом в MAX появляется кнопка «Комментарии» — "
    "у каждого поста свой отдельный тред, без общей свалки. Комментарии из "
    "обсуждений Telegram тоже подтягиваются в нужный пост.\n\n"
    "5. Опросы. Команда /poll создаёт опрос с кнопками прямо в MAX-канале, а "
    "опросы из Telegram переносятся автоматически.\n\n"
    "6. Защита от спама. Комментарии со ссылками, рекламой и флудом "
    "отклоняются, нарушителям выдаются предупреждения и временные блокировки.\n\n"
    "7. Автоответы (FAQ). Команда /faq позволяет завести ответы на частые "
    "вопросы — бот будет отвечать на них сам.\n\n"
    "Любую из этих функций можно включить или выключить при настройке.\n\n"
    "Нажмите «Синхронизировать канал», чтобы начать."
)

SYNC_INSTRUCTIONS_TEXT = (
    "Чтобы подключить MAX-канал:\n\n"
    "1. Создайте канал в MAX (или откройте существующий).\n"
    "2. Добавьте этого бота в канал как администратора.\n\n"
    "Как только бот станет администратором канала, я пришлю подтверждение."
)

CHANNEL_CONNECTED_TEXT = (
    "Канал MAX подключён. Теперь отправьте ссылку на Telegram-канал "
    "(например, https://t.me/durov или @durov)."
)

TG_LINK_RE = re.compile(
    r"(?:https?://)?t\.me/([A-Za-z0-9_]{4,32})|^@([A-Za-z0-9_]{4,32})$"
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

POLL_USAGE_TEXT = "Формат: /poll Вопрос | Вариант 1 | Вариант 2 [| ещё варианты]"
POLLS_DISABLED_TEXT = "Опросы отключены в настройках этого канала."

BACKFILL_QUESTION_TEXT = (
    "Сколько последних постов из Telegram-канала перенести в MAX при подключении?\n"
    "Выберите вариант или введите своё число."
)

BACKFILL_CUSTOM_PROMPT = (
    f"Введите число от 0 до {MAX_BACKFILL} — сколько последних постов перенести.\n"
    "0 — не переносить историю, только новые посты."
)

FEATURES_INTRO_TEXT = (
    "Выберите, какие функции включить для этого канала. "
    "Нажимайте на пункты, чтобы переключать, затем нажмите «Готово»."
)


# ----- keyboards -----------------------------------------------------------


def _backfill_keyboard() -> list[list[dict]]:
    row = [
        {"type": "callback", "text": str(n), "payload": f"bf:{n}"}
        for n in BACKFILL_PRESETS
    ]
    return [row, [{"type": "callback", "text": "Ввести вручную", "payload": "bf:custom"}]]


def _features_text(project: SyncProject) -> str:
    def mark(flag: bool) -> str:
        return "включено" if flag else "выключено"

    return (
        FEATURES_INTRO_TEXT
        + "\n\n"
        + f"Перенос постов: {mark(project.mirror_posts)}\n"
        + f"Комментарии: {mark(project.comments_enabled)}\n"
        + f"Опросы: {mark(project.polls_enabled)}"
    )


def _features_keyboard(project: SyncProject) -> list[list[dict]]:
    def label(name: str, flag: bool) -> str:
        return f"{'✅' if flag else '⬜'} {name}"

    return [
        [
            {
                "type": "callback",
                "text": label("Перенос постов", project.mirror_posts),
                "payload": "ft:posts",
            }
        ],
        [
            {
                "type": "callback",
                "text": label("Комментарии", project.comments_enabled),
                "payload": "ft:comments",
            }
        ],
        [
            {
                "type": "callback",
                "text": label("Опросы", project.polls_enabled),
                "payload": "ft:polls",
            }
        ],
        [{"type": "callback", "text": "Готово", "payload": "ft:done"}],
    ]


def _enabled_summary(project: SyncProject) -> str:
    parts = []
    if project.mirror_posts:
        parts.append("перенос постов")
    if project.comments_enabled:
        parts.append("комментарии")
    if project.polls_enabled:
        parts.append("опросы")
    return ", ".join(parts) if parts else "ничего"


# ----- helpers -------------------------------------------------------------


def _callback_user_id(update: MaxUpdate) -> int | None:
    callback = update.callback or {}
    user = callback.get("user") or {}
    return user.get("user_id") or (update.user.user_id if update.user else None)


def _callback_message_id(update: MaxUpdate) -> str | None:
    message = update.message or {}
    return (message.get("body") or {}).get("mid")


async def _get_or_create_user(
    session: AsyncSession, max_user_id: int, first_name: str | None = None
) -> User:
    user = await session.scalar(select(User).where(User.max_user_id == max_user_id))
    if user is None:
        user = User(max_user_id=max_user_id, first_name=first_name)
        session.add(user)
        await session.flush()
    return user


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


async def _configuring_project(
    session: AsyncSession, max_user_id: int
) -> SyncProject | None:
    return await session.scalar(
        select(SyncProject)
        .join(User, SyncProject.user_id == User.id)
        .where(User.max_user_id == max_user_id, SyncProject.status == "configuring")
        .order_by(SyncProject.id.desc())
    )


async def _active_project(
    session: AsyncSession, max_user_id: int
) -> SyncProject | None:
    return await session.scalar(
        select(SyncProject)
        .join(User, SyncProject.user_id == User.id)
        .where(User.max_user_id == max_user_id, SyncProject.status == "active")
        .order_by(SyncProject.id.desc())
    )


# ----- bot lifecycle -------------------------------------------------------


async def handle_bot_started(session: AsyncSession, update: MaxUpdate) -> None:
    """User opened the bot: upsert the user and send a detailed welcome."""
    if update.user is None:
        logger.warning("bot_started update without user: %s", update)
        return

    user = await _get_or_create_user(session, update.user.user_id)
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
    user_id = _callback_user_id(update)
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


# ----- setup wizard --------------------------------------------------------


def _extract_tg_username(text: str) -> str | None:
    match = TG_LINK_RE.search(text.strip())
    if not match:
        return None
    return match.group(1) or match.group(2)


async def _start_wizard(
    session: AsyncSession, user_id: int, username: str
) -> None:
    """Create/refresh the project in "configuring" state and ask for backfill size."""
    connection = await _owned_connection(session, user_id)
    if connection is None:
        await max_client.send_message_to_user(user_id, NO_MAX_CHANNEL_TEXT)
        return

    user = await _get_or_create_user(session, user_id)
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
    project.status = "configuring"
    project.setup_step = "backfill"
    await session.commit()

    await max_client.send_message_to_user(
        user_id, BACKFILL_QUESTION_TEXT, buttons=_backfill_keyboard()
    )


async def _go_to_features(
    session: AsyncSession, user_id: int, project: SyncProject
) -> None:
    project.setup_step = "features"
    await session.commit()
    await max_client.send_message_to_user(
        user_id, _features_text(project), buttons=_features_keyboard(project)
    )


async def _finish_wizard(
    session: AsyncSession, user_id: int, project: SyncProject
) -> None:
    project.status = "active"
    project.setup_step = None

    # The same TG channel re-linked elsewhere replaces older active links.
    stale = await session.scalars(
        select(SyncProject).where(
            SyncProject.user_id == project.user_id,
            SyncProject.telegram_channel == project.telegram_channel,
            SyncProject.id != project.id,
            SyncProject.status == "active",
        )
    )
    for old in stale:
        old.status = "replaced"
    await session.commit()

    history = (
        f"перенесу последние {project.backfill_limit} постов"
        if project.mirror_posts and project.backfill_limit
        else "историю переносить не буду"
    )
    await max_client.send_message_to_user(
        user_id,
        f"Готово! Канал @{project.telegram_channel} подключён.\n"
        f"Включено: {_enabled_summary(project)}.\n"
        f"При запуске {history}, дальше всё новое будет переноситься автоматически.",
    )


async def handle_backfill_callback(
    session: AsyncSession, update: MaxUpdate, payload: str
) -> None:
    user_id = _callback_user_id(update)
    if user_id is None:
        return
    project = await _configuring_project(session, user_id)
    if project is None:
        return
    choice = payload.split(":", 1)[1]

    if choice == "custom":
        project.setup_step = "backfill_custom"
        await session.commit()
        await max_client.send_message_to_user(user_id, BACKFILL_CUSTOM_PROMPT)
        return

    try:
        project.backfill_limit = max(0, min(int(choice), MAX_BACKFILL))
    except ValueError:
        return
    await _go_to_features(session, user_id, project)


async def handle_backfill_custom_input(
    session: AsyncSession, user_id: int, text: str, project: SyncProject
) -> None:
    digits = re.sub(r"\D", "", text)
    if not digits:
        await max_client.send_message_to_user(user_id, BACKFILL_CUSTOM_PROMPT)
        return
    project.backfill_limit = max(0, min(int(digits), MAX_BACKFILL))
    await _go_to_features(session, user_id, project)


async def handle_features_callback(
    session: AsyncSession, update: MaxUpdate, payload: str
) -> None:
    user_id = _callback_user_id(update)
    if user_id is None:
        return
    project = await _configuring_project(session, user_id)
    if project is None:
        return
    choice = payload.split(":", 1)[1]

    if choice == "done":
        await _finish_wizard(session, user_id, project)
        return

    if choice == "posts":
        project.mirror_posts = not project.mirror_posts
    elif choice == "comments":
        project.comments_enabled = not project.comments_enabled
    elif choice == "polls":
        project.polls_enabled = not project.polls_enabled
    else:
        return
    await session.commit()

    message_id = _callback_message_id(update)
    if message_id:
        try:
            await max_client.edit_message_keyboard(
                message_id, _features_text(project), _features_keyboard(project)
            )
            return
        except Exception:
            logger.exception("Failed to edit features keyboard, resending")
    await max_client.send_message_to_user(
        user_id, _features_text(project), buttons=_features_keyboard(project)
    )


# ----- commands ------------------------------------------------------------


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
    project = await _active_project(session, user_id)
    if project is not None and not project.polls_enabled:
        await max_client.send_message_to_user(user_id, POLLS_DISABLED_TEXT)
        return
    question, options = parsed
    await polls_service.publish_poll(
        session, user_id, connection.chat_id, question, options
    )
    await max_client.send_message_to_user(
        user_id, f"Опрос опубликован в канале «{connection.title or 'MAX'}»."
    )


async def handle_message_created(session: AsyncSession, update: MaxUpdate) -> None:
    """Direct message: wizard input, a TG link, a /poll or /faq command, or a question."""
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

    # Mid-wizard: expecting a custom backfill number.
    project = await _configuring_project(session, user_id)
    if project is not None and project.setup_step == "backfill_custom":
        await handle_backfill_custom_input(session, user_id, text, project)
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

    await _start_wizard(session, user_id, username)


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
        elif payload.startswith("bf:"):
            await handle_backfill_callback(session, update, payload)
        elif payload.startswith("ft:"):
            await handle_features_callback(session, update, payload)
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
