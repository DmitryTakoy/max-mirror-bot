from typing import Any

from pydantic import BaseModel, ConfigDict


class MaxUser(BaseModel):
    model_config = ConfigDict(extra="ignore")

    user_id: int
    first_name: str | None = None
    last_name: str | None = None
    username: str | None = None
    is_bot: bool | None = None


class MaxUpdate(BaseModel):
    """Update object delivered by MAX webhook (https://dev.max.ru/docs-api/objects/Update)."""

    model_config = ConfigDict(extra="ignore")

    update_type: str
    timestamp: int | None = None
    user: MaxUser | None = None
    chat_id: int | None = None
    is_channel: bool | None = None
    title: str | None = None
    payload: str | None = None
    user_locale: str | None = None
    # message_callback updates carry callback/message objects
    callback: dict[str, Any] | None = None
    message: dict[str, Any] | None = None


class TestPostRequest(BaseModel):
    text: str = "Тестовый пост из MAX Mirror Bot"


class ChannelConnectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    max_user_id: int
    chat_id: int
    title: str | None
    is_channel: bool
    status: str
