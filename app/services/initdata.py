"""Validation of MAX mini-app launch params (window.WebApp.initData).

Algorithm (https://dev.max.ru/docs/webapps/validation):
1. initData is an url-encoded "key=value&..." string containing a `hash` param.
2. data_check_string = url-decoded "key=value" pairs (without hash), sorted
   alphabetically and joined with "\n".
3. secret_key = HMAC_SHA256(key="WebAppData", msg=bot_token)
4. valid if HMAC_SHA256(key=secret_key, msg=data_check_string).hex() == hash
"""

import hashlib
import hmac
import json
from typing import Any
from urllib.parse import parse_qsl

from app.config import get_settings


def validate_init_data(init_data: str) -> dict[str, Any] | None:
    """Return parsed params if the signature is valid, otherwise None."""
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True)
    except ValueError:
        return None
    params = dict(pairs)
    received_hash = params.pop("hash", None)
    if not received_hash:
        return None

    data_check_string = "\n".join(
        f"{key}={value}" for key, value in sorted(params.items())
    )
    secret_key = hmac.new(
        b"WebAppData",
        get_settings().max_bot_token.encode(),
        hashlib.sha256,
    ).digest()
    calculated = hmac.new(
        secret_key, data_check_string.encode(), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(calculated, received_hash):
        return None
    return params


def extract_user(params: dict[str, Any]) -> dict[str, Any] | None:
    raw = params.get("user")
    if not raw:
        return None
    try:
        user = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return user if isinstance(user, dict) else None
