"""Verify Telegram Mini App initData using Telegram's third-party Ed25519 protocol."""

import base64
import json
import re
import time
from urllib.parse import parse_qsl

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import HTTPException


# https://core.telegram.org/bots/webapps#validating-data-for-third-party-use
TELEGRAM_KEY = Ed25519PublicKey.from_public_bytes(bytes.fromhex(
    "e7bf03a2fa4602af4580703d88dda5bb59f32ed8b02a56c187fe7d34caed242d"
))
MAX_AGE = 300
CLOCK_SKEW = 30


def verify(init_data: str, client_id: str) -> tuple[int, str, int]:
    """Return signed user ID, proof fingerprint and earliest safe replay-cache eviction."""
    error = HTTPException(401, "Telegram не подтвердил вход. Откройте Архо ещё раз.")
    if not isinstance(init_data, str) or len(init_data) > 16384:
        raise error
    if not isinstance(client_id, str) or not re.fullmatch(r"[1-9][0-9]{0,15}", client_id):
        raise error
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True,
                          errors="strict", max_num_fields=25)
        fields = dict(pairs)
        if len(pairs) != len(fields) or any(
            not re.fullmatch(r"[A-Za-z0-9_]{1,64}", key) or "\n" in value or "\r" in value
            for key, value in pairs
        ):
            raise error
        date = fields["auth_date"]
        if not re.fullmatch(r"[0-9]{10}", date):
            raise error
        timestamp = int(date)
        now = int(time.time())
        if not now - MAX_AGE <= timestamp <= now + CLOCK_SKEW:
            raise error
        encoded = fields.pop("signature")
        if not re.fullmatch(r"[A-Za-z0-9_-]{86}(?:==)?", encoded):
            raise error
        signature = base64.urlsafe_b64decode(encoded.rstrip("=") + "==")
        fields.pop("hash", None)
        message = client_id + ":WebAppData\n" + "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
        TELEGRAM_KEY.verify(signature, message.encode("utf-8"))
        user = json.loads(fields["user"])
        user_id = user.get("id") if isinstance(user, dict) else None
        if type(user_id) is not int or not 1 <= user_id <= 2**53 - 1:
            raise error
    except (InvalidSignature, KeyError, ValueError, RecursionError, UnicodeError) as exc:
        raise error from exc
    return user_id, signature.hex(), timestamp + MAX_AGE + CLOCK_SKEW + 1
