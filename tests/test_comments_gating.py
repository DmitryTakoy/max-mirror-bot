"""Comment API: auth, moderation and the per-project comments toggle."""

from app.models import MaxChannelConnection, SyncProject, User
from tests.conftest import make_init_data

OWNER_ID = 100
COMMENTER = {"id": 200, "first_name": "Пётр"}


async def _make_project(session, *, comments_enabled: bool) -> SyncProject:
    user = User(max_user_id=OWNER_ID, first_name="Owner")
    session.add(user)
    await session.flush()
    conn = MaxChannelConnection(
        max_user_id=OWNER_ID, chat_id=-100500, title="C", status="connected"
    )
    session.add(conn)
    await session.flush()
    project = SyncProject(
        user_id=user.id,
        max_connection_id=conn.id,
        telegram_channel="durov",
        status="active",
        comments_enabled=comments_enabled,
    )
    session.add(project)
    await session.commit()
    return project


def _headers(user: dict) -> dict:
    return {"X-Init-Data": make_init_data(user)}


async def test_missing_init_data_is_unauthorized(client):
    resp = await client.post(
        "/api/comments", json={"thread": "p1-1", "text": "hi"}
    )
    assert resp.status_code == 401


async def test_comment_created_when_enabled(client, db):
    _, maker = db
    async with maker() as s:
        project = await _make_project(s, comments_enabled=True)
    thread = f"p{project.id}-7"

    resp = await client.post(
        "/api/comments",
        json={"thread": thread, "text": "Отличный пост!"},
        headers=_headers(COMMENTER),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["text"] == "Отличный пост!"
    assert body["author_name"] == "Пётр"

    listed = await client.get(
        "/api/comments", params={"thread": thread}, headers=_headers(COMMENTER)
    )
    assert listed.status_code == 200
    assert len(listed.json()) == 1


async def test_comment_blocked_when_disabled(client, db):
    _, maker = db
    async with maker() as s:
        project = await _make_project(s, comments_enabled=False)
    thread = f"p{project.id}-7"

    resp = await client.post(
        "/api/comments",
        json={"thread": thread, "text": "Привет"},
        headers=_headers(COMMENTER),
    )
    assert resp.status_code == 403

    listed = await client.get(
        "/api/comments", params={"thread": thread}, headers=_headers(COMMENTER)
    )
    assert listed.status_code == 403


async def test_spam_link_is_moderated(client, db):
    _, maker = db
    async with maker() as s:
        project = await _make_project(s, comments_enabled=True)
    thread = f"p{project.id}-7"

    resp = await client.post(
        "/api/comments",
        json={"thread": thread, "text": "Купи тут http://spam.example.com"},
        headers=_headers(COMMENTER),
    )
    assert resp.status_code == 422
