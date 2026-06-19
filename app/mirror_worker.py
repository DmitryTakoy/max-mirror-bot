"""Telethon worker: mirrors posts from Telegram channels to MAX channels.

Mirrors new posts (text, photos, videos, audio, files, albums), edits and
deletions. On (re)start it backfills recent posts and catches up on anything
missed while the worker was down.

Run as a separate process:
    python -m app.mirror_worker
"""

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from telethon import events, types, utils
from telethon.extensions import html as tl_html
from telethon.tl.custom.message import Message
from telethon.tl.functions.channels import JoinChannelRequest

from telethon.tl.functions.channels import GetFullChannelRequest

from app.config import get_settings
from app.db import async_session_factory
from app.max_client import max_client
from app.models import Comment, MaxChannelConnection, PostMapping, SyncProject
from app.services import faq as faq_service
from app.services import polls as polls_service
from app.services.moderation import check_text
from app.telegram_client import build_telegram_client

logger = logging.getLogger(__name__)

REFRESH_INTERVAL = 30  # seconds between SyncProject reloads
BACKFILL_LIMIT = 10  # posts to mirror when a channel is connected for the first time
CATCHUP_LIMIT = 50  # max missed posts to mirror after worker downtime
MEDIA_MAX_BYTES = 200 * 1024 * 1024

HEARTBEAT_FILE = Path("data/heartbeat")


def render_text(message: Message) -> tuple[str, str | None]:
    """Return (text, format) for MAX: HTML when TG entities are present."""
    raw = message.message or ""
    if message.entities:
        return tl_html.unparse(raw, message.entities), "html"
    return raw, None


def classify_media(message: Message) -> tuple[str, str] | None:
    """Return (max_media_type, filename) or None if not mirrorable."""
    if message.photo:
        return "image", "photo.jpg"
    if message.sticker:
        return None
    if message.video or message.video_note or message.gif:
        return "video", (message.file.name if message.file else None) or "video.mp4"
    if message.voice or message.audio:
        return "audio", (message.file.name if message.file else None) or "audio.mp3"
    if message.document:
        return "file", (message.file.name if message.file else None) or "document"
    return None


class MirrorWorker:
    def __init__(self) -> None:
        self.client = build_telegram_client()
        # marked tg channel id -> list of {"project_id", "max_chat_id", "username"}
        self.watched: dict[int, list[dict]] = {}
        self._entities: dict[str, Any] = {}  # username -> resolved & joined entity
        self._backfilled: set[int] = set()  # project ids backfilled in this run
        self.bot_username: str | None = None  # for mini-app deeplinks
        # discussion group peer id -> same info list as in self.watched
        self.discussions: dict[int, list[dict]] = {}
        self._discussion_of: dict[str, int | None] = {}  # username -> peer id
        # (discussion peer, top msg id) -> channel post id
        self._top_cache: dict[tuple[int, int], int | None] = {}

    def comments_keyboard(self, thread_key: str) -> dict[str, Any] | None:
        if not self.bot_username:
            return None
        return {
            "type": "inline_keyboard",
            "payload": {
                "buttons": [
                    [
                        {
                            "type": "link",
                            "text": "Комментарии",
                            "url": (
                                f"https://max.ru/{self.bot_username}"
                                f"?startapp={thread_key}"
                            ),
                        }
                    ]
                ]
            },
        }

    # ----- mirroring -------------------------------------------------------

    async def build_attachments(self, messages: list[Message]) -> list[dict[str, Any]]:
        attachments: list[dict[str, Any]] = []
        for msg in messages:
            media = classify_media(msg)
            if media is None:
                continue
            media_type, filename = media
            size = msg.file.size if msg.file else 0
            if size and size > MEDIA_MAX_BYTES:
                logger.warning(
                    "Skipping media of post %s: %s bytes exceeds the limit",
                    msg.id,
                    size,
                )
                continue
            data = await self.client.download_media(msg, file=bytes)
            if not data:
                continue
            try:
                attachments.append(
                    await max_client.upload_media(media_type, filename, data)
                )
            except Exception:
                logger.exception(
                    "Failed to upload media of post %s to MAX", msg.id
                )
        return attachments

    async def mirror_tg_poll(self, info: dict, msg: Message) -> bool:
        """Convert a native TG poll into a button-based MAX poll."""
        poll_media = getattr(msg.media, "poll", None)
        if poll_media is None:
            return False
        question = getattr(poll_media.question, "text", None) or str(
            poll_media.question
        )
        options = [
            getattr(a.text, "text", None) or str(a.text) for a in poll_media.answers
        ]
        async with async_session_factory() as session:
            owner_max_id = await session.scalar(
                select(MaxChannelConnection.max_user_id)
                .join(
                    SyncProject,
                    SyncProject.max_connection_id == MaxChannelConnection.id,
                )
                .where(SyncProject.id == info["project_id"])
            )
            poll = await polls_service.publish_poll(
                session,
                owner_max_id or 0,
                info["max_chat_id"],
                question,
                options,
            )
            session.add(
                PostMapping(
                    sync_project_id=info["project_id"],
                    telegram_message_id=msg.id,
                    max_message_id=poll.max_message_id or "",
                )
            )
            await session.commit()
        logger.info(
            "Converted TG poll %s from @%s to MAX poll %s",
            msg.id,
            info["username"],
            poll.id,
        )
        return True

    async def mirror_group(self, info: dict, messages: list[Message]) -> None:
        """Mirror one TG post or one album as a single MAX message."""
        if len(messages) == 1 and messages[0].poll is not None:
            if not info.get("polls_enabled", True):
                logger.info(
                    "Skipping TG poll %s from @%s: polls disabled",
                    messages[0].id,
                    info["username"],
                )
                return
            if await self.mirror_tg_poll(info, messages[0]):
                return

        text, fmt = "", None
        for msg in messages:
            if (msg.message or "").strip():
                text, fmt = render_text(msg)
                break

        attachments = await self.build_attachments(messages)
        if not text.strip() and not attachments:
            logger.info(
                "Skipping post(s) %s from @%s: nothing to mirror",
                [m.id for m in messages],
                info["username"],
            )
            return

        thread_key = f"p{info['project_id']}-{messages[0].id}"
        if info.get("comments_enabled", True):
            keyboard = self.comments_keyboard(thread_key)
            if keyboard:
                attachments = attachments + [keyboard]

        try:
            result = await max_client.send_message_to_channel(
                info["max_chat_id"], text, attachments=attachments, fmt=fmt
            )
        except httpx.HTTPStatusError:
            if fmt is None:
                raise
            # HTML rendering may be rejected; resend as plain text
            logger.warning("Formatted send failed, retrying as plain text")
            plain = " ".join((m.message or "") for m in messages).strip()
            result = await max_client.send_message_to_channel(
                info["max_chat_id"], plain, attachments=attachments
            )

        max_message_id = str(
            ((result.get("message") or {}).get("body") or {}).get("mid") or ""
        )
        async with async_session_factory() as session:
            for msg in messages:
                session.add(
                    PostMapping(
                        sync_project_id=info["project_id"],
                        telegram_message_id=msg.id,
                        max_message_id=max_message_id,
                    )
                )
            await session.commit()
        logger.info(
            "Mirrored post(s) %s from @%s to MAX chat %s",
            [m.id for m in messages],
            info["username"],
            info["max_chat_id"],
        )

    # ----- event handlers --------------------------------------------------

    async def on_new_message(self, event: events.NewMessage.Event) -> None:
        if event.chat_id in self.discussions:
            try:
                await self.mirror_comment(event)
            except Exception:
                logger.exception("Failed to mirror comment %s", event.message.id)
            return
        infos = self.watched.get(event.chat_id, [])
        if not infos or event.message.grouped_id:
            return  # albums are handled by on_album
        for info in infos:
            try:
                await self.mirror_group(info, [event.message])
            except Exception:
                logger.exception("Failed to mirror post %s", event.message.id)

    async def resolve_channel_post(self, chat_id: int, top_id: int) -> int | None:
        """Map a discussion-group thread root to the original channel post id."""
        key = (chat_id, top_id)
        if key in self._top_cache:
            return self._top_cache[key]
        post_id: int | None = None
        try:
            top = await self.client.get_messages(chat_id, ids=top_id)
            if top is not None and top.fwd_from is not None:
                post_id = top.fwd_from.channel_post or getattr(
                    top.fwd_from, "saved_from_msg_id", None
                )
        except Exception:
            logger.exception("Cannot resolve discussion top message %s", top_id)
        self._top_cache[key] = post_id
        return post_id

    async def mirror_comment(self, event: events.NewMessage.Event) -> None:
        msg = event.message
        if msg.reply_to is None:
            return  # the auto-forwarded channel post itself, not a comment
        text = (msg.message or "").strip()
        if not text:
            return  # media-only comments are not mirrored for now

        top_id = msg.reply_to.reply_to_top_id or msg.reply_to.reply_to_msg_id
        if not top_id:
            return
        post_id = await self.resolve_channel_post(event.chat_id, top_id)
        if post_id is None:
            return

        sender = await msg.get_sender()
        if sender is None and msg.from_id is not None:
            # commenting "as channel": the entity may not be cached yet
            try:
                sender = await self.client.get_entity(msg.from_id)
            except Exception:
                sender = None
        name = None
        if sender is not None:
            name = (
                " ".join(
                    p
                    for p in [
                        getattr(sender, "first_name", None),
                        getattr(sender, "last_name", None),
                    ]
                    if p
                )
                or getattr(sender, "title", None)  # channel/group name
            )
        if not name:
            # last resort: the post was published on behalf of the channel
            chat = await event.get_chat()
            name = getattr(chat, "title", None) or "Аноним"

        spam_reason = check_text(text)
        if spam_reason is not None:
            logger.info(
                "Dropping TG comment %s as spam (%s)", msg.id, spam_reason
            )
            return

        async with async_session_factory() as session:
            for info in self.discussions.get(event.chat_id, []):
                thread_key = f"p{info['project_id']}-{post_id}"
                session.add(
                    Comment(
                        thread_key=thread_key,
                        max_user_id=0,
                        author_name=f"{name} · TG"[:255],
                        text=text,
                    )
                )
                await session.commit()
                await faq_service.maybe_reply_in_thread(session, thread_key, text)
        logger.info(
            "Mirrored TG comment %s for post %s", msg.id, post_id
        )

    async def on_album(self, event: events.Album.Event) -> None:
        for info in self.watched.get(event.chat_id, []):
            try:
                await self.mirror_group(info, list(event.messages))
            except Exception:
                logger.exception("Failed to mirror album %s", event.grouped_id)

    async def on_edited(self, event: events.MessageEdited.Event) -> None:
        for info in self.watched.get(event.chat_id, []):
            async with async_session_factory() as session:
                mapping = await session.scalar(
                    select(PostMapping).where(
                        PostMapping.sync_project_id == info["project_id"],
                        PostMapping.telegram_message_id == event.message.id,
                    )
                )
            if mapping is None or not mapping.max_message_id:
                continue
            text, fmt = render_text(event.message)
            if not text.strip():
                continue
            try:
                await max_client.edit_message(mapping.max_message_id, text, fmt=fmt)
                logger.info(
                    "Synced edit of post %s from @%s",
                    event.message.id,
                    info["username"],
                )
            except httpx.HTTPStatusError:
                logger.exception(
                    "Failed to edit MAX message %s", mapping.max_message_id
                )

    async def on_deleted(self, event: events.MessageDeleted.Event) -> None:
        if not event.chat_id:
            return
        for info in self.watched.get(event.chat_id, []):
            async with async_session_factory() as session:
                mappings = (
                    await session.scalars(
                        select(PostMapping).where(
                            PostMapping.sync_project_id == info["project_id"],
                            PostMapping.telegram_message_id.in_(event.deleted_ids),
                        )
                    )
                ).all()
                for mapping in mappings:
                    try:
                        await max_client.delete_message(mapping.max_message_id)
                        logger.info(
                            "Deleted MAX message %s (tg post %s)",
                            mapping.max_message_id,
                            mapping.telegram_message_id,
                        )
                    except httpx.HTTPStatusError:
                        logger.exception(
                            "Failed to delete MAX message %s", mapping.max_message_id
                        )
                if mappings:
                    await session.execute(
                        sa_delete(PostMapping).where(
                            PostMapping.id.in_([m.id for m in mappings])
                        )
                    )
                    await session.commit()

    # ----- backfill / catch-up ---------------------------------------------

    async def backfill(self, info: dict, entity: Any) -> None:
        """Mirror recent posts that are not in MAX yet.

        Fresh project: the newest BACKFILL_LIMIT posts. Existing project:
        everything not yet mapped among the newest CATCHUP_LIMIT posts
        (covers worker downtime).
        """
        async with async_session_factory() as session:
            mapped_ids = set(
                (
                    await session.scalars(
                        select(PostMapping.telegram_message_id).where(
                            PostMapping.sync_project_id == info["project_id"]
                        )
                    )
                ).all()
            )

        fresh = not mapped_ids
        # Fresh project: import the chosen number of latest posts. Existing
        # project: catch up on anything missed while the worker was down.
        fetch_limit = info.get("backfill_limit", BACKFILL_LIMIT) if fresh else CATCHUP_LIMIT
        if fetch_limit <= 0:
            return
        recent = [
            m async for m in self.client.iter_messages(entity, limit=fetch_limit)
        ]
        messages = [m for m in recent if m.id not in mapped_ids]
        if not messages:
            return
        messages.reverse()  # oldest first

        # group album items together
        groups: list[list[Message]] = []
        for msg in messages:
            if (
                msg.grouped_id
                and groups
                and groups[-1][0].grouped_id == msg.grouped_id
            ):
                groups[-1].append(msg)
            else:
                groups.append([msg])

        logger.info(
            "Backfilling %s post(s) from @%s", len(messages), info["username"]
        )
        for group in groups:
            try:
                await self.mirror_group(info, group)
            except Exception:
                logger.exception(
                    "Backfill failed for post(s) %s", [m.id for m in group]
                )

    # ----- main loop --------------------------------------------------------

    async def refresh_projects(self) -> None:
        async with async_session_factory() as session:
            rows = (
                await session.execute(
                    select(SyncProject, MaxChannelConnection)
                    .join(
                        MaxChannelConnection,
                        SyncProject.max_connection_id == MaxChannelConnection.id,
                    )
                    .where(
                        SyncProject.status == "active",
                        SyncProject.telegram_channel.is_not(None),
                    )
                )
            ).all()

        new_watched: dict[int, list[dict]] = {}
        new_discussions: dict[int, list[dict]] = {}
        for project, connection in rows:
            username = project.telegram_channel.lower()
            entity = self._entities.get(username)
            if entity is None:
                try:
                    entity = await self.client.get_entity(username)
                    await self.client(JoinChannelRequest(entity))
                except Exception:
                    logger.exception("Cannot resolve/join @%s", username)
                    continue
                self._entities[username] = entity
            peer_id = utils.get_peer_id(entity)
            info = {
                "project_id": project.id,
                "max_chat_id": connection.chat_id,
                "username": username,
                "mirror_posts": project.mirror_posts,
                "comments_enabled": project.comments_enabled,
                "polls_enabled": project.polls_enabled,
                "backfill_limit": project.backfill_limit,
            }

            if project.mirror_posts:
                new_watched.setdefault(peer_id, []).append(info)

            if project.comments_enabled:
                # No negative caching: the owner may link a discussion group later
                discussion_peer = self._discussion_of.get(username)
                if discussion_peer is None:
                    discussion_peer = await self.find_discussion(username, entity)
                    if discussion_peer is not None:
                        self._discussion_of[username] = discussion_peer
                if discussion_peer is not None:
                    new_discussions.setdefault(discussion_peer, []).append(info)

            if project.id not in self._backfilled:
                logger.info(
                    "Watching @%s (tg id %s) -> MAX chat %s (project %s, "
                    "posts=%s comments=%s polls=%s backfill=%s)",
                    username,
                    peer_id,
                    connection.chat_id,
                    project.id,
                    project.mirror_posts,
                    project.comments_enabled,
                    project.polls_enabled,
                    project.backfill_limit,
                )
                self._backfilled.add(project.id)
                if project.mirror_posts:
                    try:
                        await self.backfill(info, entity)
                    except Exception:
                        logger.exception("Backfill failed for @%s", username)
        self.watched = new_watched
        self.discussions = new_discussions

    async def find_discussion(self, username: str, entity: Any) -> int | None:
        """Find and join the discussion group linked to the channel."""
        try:
            full = await self.client(GetFullChannelRequest(entity))
            linked_id = full.full_chat.linked_chat_id
        except Exception:
            logger.exception("Cannot fetch full channel @%s", username)
            return None
        if not linked_id:
            logger.info("@%s has no linked discussion group", username)
            return None
        try:
            linked = await self.client.get_entity(
                utils.get_peer_id(types.PeerChannel(linked_id))
            )
            try:
                await self.client(JoinChannelRequest(linked))
            except Exception:
                pass  # may already be a member or the group auto-admits commenters
            peer = utils.get_peer_id(linked)
            logger.info(
                "Watching discussion group %s of @%s for comments", peer, username
            )
            return peer
        except Exception:
            logger.exception("Cannot access discussion group of @%s", username)
            return None

    def heartbeat(self) -> None:
        HEARTBEAT_FILE.parent.mkdir(parents=True, exist_ok=True)
        HEARTBEAT_FILE.write_text(str(int(time.time())))

    async def run(self) -> None:
        await self.client.start()
        me = await self.client.get_me()
        logger.info("Telegram connected as %s (id=%s)", me.first_name, me.id)

        try:
            self.bot_username = (await max_client.get_me()).get("username")
            logger.info("MAX bot username: %s", self.bot_username)
        except Exception:
            logger.exception("Cannot fetch MAX bot username, no comment buttons")

        self.client.add_event_handler(self.on_new_message, events.NewMessage())
        self.client.add_event_handler(self.on_album, events.Album())
        self.client.add_event_handler(self.on_edited, events.MessageEdited())
        self.client.add_event_handler(self.on_deleted, events.MessageDeleted())

        while True:
            try:
                await self.refresh_projects()
            except Exception:
                logger.exception("Failed to refresh sync projects")
            self.heartbeat()
            await asyncio.sleep(REFRESH_INTERVAL)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    asyncio.run(MirrorWorker().run())


if __name__ == "__main__":
    main()
