import hmac
import logging

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.schemas import MaxUpdate
from app.services import onboarding

logger = logging.getLogger(__name__)

router = APIRouter(tags=["max"])


@router.post("/webhooks/max")
async def max_webhook(
    update: MaxUpdate,
    session: AsyncSession = Depends(get_session),
    x_max_bot_api_secret: str | None = Header(default=None),
) -> dict[str, bool]:
    secret = get_settings().max_webhook_secret
    if secret and not (
        x_max_bot_api_secret
        and hmac.compare_digest(x_max_bot_api_secret, secret)
    ):
        raise HTTPException(status_code=403, detail="Invalid webhook secret")

    logger.info("MAX update received: %s", update.update_type)
    try:
        await onboarding.process_update(session, update)
    except Exception:
        # Always ack with 200 so MAX does not retry endlessly; errors go to logs.
        logger.exception("Failed to process MAX update %s", update.update_type)

    return {"ok": True}
