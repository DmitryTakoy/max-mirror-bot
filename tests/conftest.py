"""Test fixtures: isolated Postgres test DB + mocked MAX API client.

The suite never touches the production database or the live MAX/Telegram
APIs. A throwaway database ``maxmirror_test`` is (re)created per test, and the
``max_client`` singleton is replaced with a spy that records outbound calls.
"""

import hashlib
import hmac
import json
from urllib.parse import urlencode

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  (register models on Base.metadata)
from app.config import get_settings
from app.db import Base

BASE_URL = get_settings().database_url
TEST_DB_NAME = "maxmirror_test"
TEST_URL = BASE_URL.rsplit("/", 1)[0] + "/" + TEST_DB_NAME


async def _ensure_test_database() -> None:
    admin = create_async_engine(BASE_URL, isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            exists = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :n"),
                {"n": TEST_DB_NAME},
            )
            if not exists:
                await conn.execute(text(f'CREATE DATABASE "{TEST_DB_NAME}"'))
    finally:
        await admin.dispose()


@pytest_asyncio.fixture
async def db():
    await _ensure_test_database()
    engine = create_async_engine(TEST_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    yield engine, maker
    await engine.dispose()


@pytest_asyncio.fixture
async def session(db):
    _, maker = db
    async with maker() as s:
        yield s


class MaxSpy:
    """Stand-in for app.max_client.max_client that records calls."""

    def __init__(self) -> None:
        self.user_messages: list[dict] = []
        self.channel_messages: list[dict] = []
        self.keyboard_edits: list[dict] = []
        self.attachment_edits: list[dict] = []
        self.answers: list[dict] = []

    async def send_message_to_user(self, user_id, text, buttons=None):
        self.user_messages.append(
            {"user_id": user_id, "text": text, "buttons": buttons}
        )
        return {"message": {"body": {"mid": "mid.user"}}}

    async def send_message_to_channel(self, chat_id, text, attachments=None, fmt=None):
        self.channel_messages.append(
            {"chat_id": chat_id, "text": text, "attachments": attachments, "fmt": fmt}
        )
        return {"message": {"body": {"mid": "mid.channel"}}}

    async def edit_message_keyboard(self, message_id, text, buttons):
        self.keyboard_edits.append(
            {"message_id": message_id, "text": text, "buttons": buttons}
        )
        return {}

    async def edit_message_attachments(self, message_id, attachments):
        self.attachment_edits.append(
            {"message_id": message_id, "attachments": attachments}
        )
        return {}

    async def answer_callback(self, callback_id, notification=None):
        self.answers.append(
            {"callback_id": callback_id, "notification": notification}
        )

    # convenience accessors -------------------------------------------------
    @property
    def last_user_text(self) -> str:
        return self.user_messages[-1]["text"] if self.user_messages else ""

    def user_texts(self) -> list[str]:
        return [m["text"] for m in self.user_messages]


@pytest.fixture(autouse=True)
def max_spy(monkeypatch):
    """Replace the MAX client singleton everywhere it is referenced."""
    spy = MaxSpy()
    import app.max_client as mc
    import app.services.onboarding as onboarding
    import app.services.polls as polls

    for module in (mc, onboarding, polls):
        for name in (
            "send_message_to_user",
            "send_message_to_channel",
            "edit_message_keyboard",
            "edit_message_attachments",
            "answer_callback",
        ):
            monkeypatch.setattr(module.max_client, name, getattr(spy, name))
    return spy


@pytest_asyncio.fixture
async def client(db):
    """HTTP client for the FastAPI app bound to the test database."""
    _, maker = db
    from app.db import get_session
    from app.main import app

    async def _override():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _override
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


def make_init_data(user: dict) -> str:
    """Build a correctly signed initData string for the test bot token."""
    params = {
        "auth_date": "1781200000",
        "query_id": "AAA",
        "user": json.dumps(user, ensure_ascii=False),
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret = hmac.new(
        b"WebAppData", get_settings().max_bot_token.encode(), hashlib.sha256
    ).digest()
    params["hash"] = hmac.new(
        secret, data_check_string.encode(), hashlib.sha256
    ).hexdigest()
    return urlencode(params)
