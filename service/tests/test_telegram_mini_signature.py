"""Independent keypair signing fixtures for Telegram's Mini App wire format."""

import base64
import json
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import HTTPException

import telegram_mini


class MiniSignatureTest(unittest.TestCase):
    now = 1800000000
    bot_id = "9124928572"

    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        clock = patch("telegram_mini.time.time", return_value=self.now)
        pinned = patch.object(telegram_mini, "TELEGRAM_KEY", self.key.public_key())
        clock.start()
        self.addCleanup(clock.stop)
        pinned.start()
        self.addCleanup(pinned.stop)

    def signed(self, user_id=789, date=None):
        fields = {
            "user": json.dumps({"id": user_id, "first_name": "А & Б"}, ensure_ascii=False),
            "auth_date": str(self.now if date is None else date),
            "chat_type": "private",
            "start_param": "atlas",
        }
        check = "\n".join(["auth_date=" + fields["auth_date"], "chat_type=private", "start_param=atlas", "user=" + fields["user"]])
        signature = self.key.sign((self.bot_id + ":WebAppData\n" + check).encode())
        fields["signature"] = base64.urlsafe_b64encode(signature).decode().rstrip("=")
        fields["hash"] = "unused-in-third-party-verification"
        return fields, signature

    def test_signed_wire_data(self):
        fields, sig = self.signed()
        for padding in ("", "=="):
            with self.subTest(padding=padding):
                query = urlencode({**fields, "signature": fields["signature"] + padding})
                result = telegram_mini.verify(query, self.bot_id)
                self.assertEqual(result, (789, sig.hex(), self.now + 331))

    def test_invalid_claims(self):
        for fields, client in [
            (self.signed()[0], "1"),
            ({**self.signed()[0], "chat_type": "group"}, self.bot_id),
            (self.signed(date=self.now - 301)[0], self.bot_id),
            (self.signed(date=self.now + 31)[0], self.bot_id),
            (self.signed(user_id=True)[0], self.bot_id),
            (self.signed(user_id=0)[0], self.bot_id),
        ]:
            with self.subTest(client=client, date=fields["auth_date"], user=fields["user"]):
                with self.assertRaises(HTTPException) as failure:
                    telegram_mini.verify(urlencode(fields), client)
                self.assertEqual(failure.exception.status_code, 401)

    def test_duplicate_fields_rejected(self):
        fields, _ = self.signed()
        query = urlencode(fields) + "&" + urlencode({"user": fields["user"]})
        with self.assertRaises(HTTPException):
            telegram_mini.verify(query, self.bot_id)
