import asyncio
import logging
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

# buttons: list of rows, each row is a list of button dicts, e.g.
# [[{"type": "callback", "text": "Синхронизировать канал", "payload": "sync_channel"}]]
Buttons = list[list[dict[str, Any]]]

# MAX needs time to process uploaded media before it can be attached
ATTACHMENT_RETRIES = 6
ATTACHMENT_RETRY_BASE_DELAY = 2.0  # seconds, doubles on every retry


class MaxClient:
    """Async client for the MAX Bot API (https://dev.max.ru/docs-api)."""

    def __init__(self, token: str | None = None, base_url: str | None = None) -> None:
        settings = get_settings()
        self._client = httpx.AsyncClient(
            base_url=base_url or settings.max_api_base_url,
            headers={"Authorization": token or settings.max_bot_token},
            timeout=httpx.Timeout(60.0),
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def get_me(self) -> dict[str, Any]:
        response = await self._client.get("/me")
        response.raise_for_status()
        return response.json()

    @staticmethod
    def _is_attachment_not_ready(response: httpx.Response) -> bool:
        if response.status_code != 400:
            return False
        try:
            return response.json().get("code") == "attachment.not.ready"
        except Exception:
            return False

    async def _send_message(
        self,
        params: dict[str, Any],
        text: str,
        buttons: Buttons | None = None,
        attachments: list[dict[str, Any]] | None = None,
        fmt: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"text": text}
        if fmt:
            body["format"] = fmt
        if buttons:
            attachments = (attachments or []) + [
                {"type": "inline_keyboard", "payload": {"buttons": buttons}}
            ]
        if attachments:
            body["attachments"] = attachments

        delay = ATTACHMENT_RETRY_BASE_DELAY
        for attempt in range(ATTACHMENT_RETRIES):
            response = await self._client.post("/messages", params=params, json=body)
            if self._is_attachment_not_ready(response) and attempt < ATTACHMENT_RETRIES - 1:
                logger.info("Attachment not ready, retrying in %.0fs", delay)
                await asyncio.sleep(delay)
                delay *= 2
                continue
            break

        if response.is_error:
            logger.error(
                "MAX API /messages failed (%s): %s",
                response.status_code,
                response.text,
            )
        response.raise_for_status()
        return response.json()

    async def send_message_to_user(
        self, user_id: int, text: str, buttons: Buttons | None = None
    ) -> dict[str, Any]:
        return await self._send_message({"user_id": user_id}, text, buttons)

    async def send_message_to_channel(
        self,
        chat_id: int,
        text: str,
        attachments: list[dict[str, Any]] | None = None,
        fmt: str | None = None,
    ) -> dict[str, Any]:
        return await self._send_message(
            {"chat_id": chat_id}, text, attachments=attachments, fmt=fmt
        )

    async def edit_message(
        self, message_id: str, text: str, fmt: str | None = None
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"text": text}
        if fmt:
            body["format"] = fmt
        response = await self._client.put(
            "/messages", params={"message_id": message_id}, json=body
        )
        if response.is_error:
            logger.error(
                "MAX API PUT /messages failed (%s): %s",
                response.status_code,
                response.text,
            )
        response.raise_for_status()
        return response.json()

    async def edit_message_keyboard(
        self, message_id: str, text: str, buttons: Buttons
    ) -> dict[str, Any]:
        """Edit a message's text and inline keyboard in one call."""
        body: dict[str, Any] = {
            "text": text,
            "attachments": [
                {"type": "inline_keyboard", "payload": {"buttons": buttons}}
            ],
        }
        response = await self._client.put(
            "/messages", params={"message_id": message_id}, json=body
        )
        if response.is_error:
            logger.error(
                "MAX API PUT /messages (keyboard) failed (%s): %s",
                response.status_code,
                response.text,
            )
        response.raise_for_status()
        return response.json()

    async def edit_message_attachments(
        self, message_id: str, attachments: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Replace message attachments only (text stays unchanged)."""
        response = await self._client.put(
            "/messages",
            params={"message_id": message_id},
            json={"attachments": attachments},
        )
        if response.is_error:
            logger.error(
                "MAX API PUT /messages (attachments) failed (%s): %s",
                response.status_code,
                response.text,
            )
        response.raise_for_status()
        return response.json()

    async def answer_callback(
        self, callback_id: str, notification: str | None = None
    ) -> None:
        body: dict[str, Any] = {}
        if notification:
            body["notification"] = notification
        response = await self._client.post(
            "/answers", params={"callback_id": callback_id}, json=body
        )
        if response.is_error:
            logger.warning(
                "MAX API POST /answers failed (%s): %s",
                response.status_code,
                response.text,
            )

    async def delete_message(self, message_id: str) -> dict[str, Any]:
        response = await self._client.delete(
            "/messages", params={"message_id": message_id}
        )
        if response.is_error:
            logger.error(
                "MAX API DELETE /messages failed (%s): %s",
                response.status_code,
                response.text,
            )
        response.raise_for_status()
        return response.json()

    async def upload_media(
        self, media_type: str, filename: str, data: bytes
    ) -> dict[str, Any]:
        """Upload a file to MAX and return a ready-to-send attachment dict.

        media_type: "image" | "video" | "audio" | "file"
        """
        response = await self._client.post("/uploads", params={"type": media_type})
        response.raise_for_status()
        upload_info = response.json()
        upload_url = upload_info["url"]

        async with httpx.AsyncClient(timeout=httpx.Timeout(300.0)) as uploader:
            upload_response = await uploader.post(
                upload_url, files={"data": (filename, data)}
            )
            upload_response.raise_for_status()

        payload: dict[str, Any] | None = None
        try:
            result = upload_response.json()
            if isinstance(result, dict) and ("token" in result or "photos" in result):
                payload = result
        except Exception:
            pass
        if payload is None:
            # video/audio: the token comes with the upload URL response
            token = upload_info.get("token")
            if not token:
                raise RuntimeError(
                    f"No attachment token in MAX upload response: {upload_response.text!r}"
                )
            payload = {"token": token}

        return {"type": media_type, "payload": payload}


max_client = MaxClient()
