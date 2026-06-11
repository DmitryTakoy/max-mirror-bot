import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.max_client import max_client
from app.models import MaxChannelConnection
from app.schemas import ChannelConnectionOut, TestPostRequest

router = APIRouter(prefix="/channels", tags=["channels"])


@router.get("", response_model=list[ChannelConnectionOut])
async def list_channels(
    session: AsyncSession = Depends(get_session),
) -> list[MaxChannelConnection]:
    result = await session.scalars(
        select(MaxChannelConnection).order_by(MaxChannelConnection.id)
    )
    return list(result)


@router.post("/{connection_id}/test-post")
async def send_test_post(
    connection_id: int,
    body: TestPostRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    connection = await session.get(MaxChannelConnection, connection_id)
    if connection is None:
        raise HTTPException(status_code=404, detail="Channel connection not found")
    if connection.status != "connected":
        raise HTTPException(status_code=409, detail="Channel is not connected")

    try:
        result = await max_client.send_message_to_channel(connection.chat_id, body.text)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"MAX API error {exc.response.status_code}: {exc.response.text}",
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"MAX API unreachable: {exc}") from exc

    return {"ok": True, "chat_id": connection.chat_id, "result": result}
