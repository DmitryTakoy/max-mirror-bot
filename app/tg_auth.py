"""Two-step non-interactive Telethon authorization.

Step 1 (request the login code):
    python -m app.tg_auth request

Step 2 (sign in with the received code, optionally with the 2FA password):
    python -m app.tg_auth confirm <code> [2fa-password]

The phone_code_hash from step 1 is kept next to the session file.
"""

import asyncio
import sys
from pathlib import Path

from telethon.errors import SessionPasswordNeededError

from app.config import get_settings
from app.telegram_client import build_telegram_client


def _hash_file() -> Path:
    path = Path(get_settings().tg_session_path + ".code_hash")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


async def request_code() -> None:
    settings = get_settings()
    client = build_telegram_client()
    await client.connect()
    if await client.is_user_authorized():
        print("Already authorized, nothing to do.")
        return
    sent = await client.send_code_request(settings.tg_phone)
    _hash_file().write_text(sent.phone_code_hash)
    print(f"Code sent to {settings.tg_phone}. Run step 2 with the code.")
    await client.disconnect()


async def confirm(code: str, password: str | None) -> None:
    settings = get_settings()
    client = build_telegram_client()
    await client.connect()
    phone_code_hash = _hash_file().read_text().strip()
    try:
        await client.sign_in(
            phone=settings.tg_phone, code=code, phone_code_hash=phone_code_hash
        )
    except SessionPasswordNeededError:
        if not password:
            print("2FA password required: rerun with the password as 2nd argument")
            sys.exit(2)
        await client.sign_in(password=password)
    me = await client.get_me()
    print(f"Authorized as {me.first_name} (id={me.id})")
    _hash_file().unlink(missing_ok=True)
    await client.disconnect()


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in {"request", "confirm"}:
        print(__doc__)
        sys.exit(1)
    if sys.argv[1] == "request":
        asyncio.run(request_code())
    else:
        if len(sys.argv) < 3:
            print("Usage: python -m app.tg_auth confirm <code> [2fa-password]")
            sys.exit(1)
        asyncio.run(confirm(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
