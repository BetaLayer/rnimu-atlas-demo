"""Telegram OIDC against local ephemeral signing keys; no real Telegram accounts."""

import gzip
import json
import os
import re
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from access import SESSION_COOKIE, issue, resolve, revoke
from app import create_app
from telegram_auth import FLOW_COOKIE, ISSUER, JWKS_URL, TelegramLogin, TelegramSigningKeys

ORIGIN = "https://atlas.example.org"
CLIENT_ID = "1234567"
START = "/api/auth/telegram/start"
STATUS = "/api/auth/telegram/status"
CALLBACK = "/auth/telegram/callback"


class TelegramTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.keys = {
            "keys": [
                dict(
                    json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.private_key.public_key())),
                    kid="fixture",
                    alg="RS256",
                )
            ]
        }

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        environ = patch.dict(
            os.environ, {"RNIMU_TELEGRAM_CLIENT_ID": CLIENT_ID, "RNIMU_PUBLIC_ORIGIN": ORIGIN, "RNIMU_PUBLIC_ENROLLMENT": "0"}
        )
        environ.start()
        self.addCleanup(environ.stop)
        self.app = create_app(tmp.name, anchors=[])
        self.store = self.app.state.store
        self.auth = self.app.state.telegram
        keys = patch.object(self.auth.keys, "fetch_data", return_value=self.keys)
        self.fetch_keys = keys.start()
        self.addCleanup(keys.stop)

    def client(self, invited=False, origin=ORIGIN):
        client = TestClient(self.app, base_url=origin)
        self.addCleanup(client.close)
        if invited:
            invitation = issue(self.store)
            self.assertEqual(
                client.post(
                    "/join", data={"code": invitation["token"]}, follow_redirects=False
                ).status_code,
                303,
            )
        return client

    def start(self, client, action):
        result = client.post(START, json={"action": action})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIn("HttpOnly", result.headers["set-cookie"])
        self.assertIn("Secure", result.headers["set-cookie"])
        url = result.json()["url"]
        state = parse_qs(urlsplit(url).query)["state"][0]
        confirm = client.get(url)
        self.assertEqual(confirm.status_code, 200)
        options = json.loads(re.search(r"Telegram.Login.auth\((\{[^}]+\}),", confirm.text)[1])
        self.assertEqual(
            {k: v for k, v in options.items() if k != "nonce"},
            {"scope": ["profile"] if self.auth.public_enrollment else [], "lang": "ru", "client_id": int(CLIENT_ID)},
        )
        self.assertEqual(confirm.headers["cross-origin-opener-policy"], "same-origin-allow-popups")
        self.assertEqual(confirm.headers["referrer-policy"], "origin")
        self.assertIn("https://oauth.telegram.org/js/telegram-login.js?6", confirm.text)
        return state, options["nonce"]

    def token(self, nonce, subject="fixture-subject-A", changes=None, key=None):
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "sub": subject,
            "nonce": nonce,
            "iat": now,
            "exp": now + 3600,
        }
        claims.update(changes or {})
        return jwt.encode(claims, key or self.private_key, algorithm="RS256", headers={"kid": "fixture"})

    def complete(self, client, action, subject="fixture-subject-A"):
        state, nonce = self.start(client, action)
        return client.post(CALLBACK, json={"state": state, "id_token": self.token(nonce, subject)})

    def enable_public(self):
        with patch.dict(os.environ, {"RNIMU_PUBLIC_ENROLLMENT": "1"}):
            self.auth.public_enrollment = TelegramLogin(self.store).public_enrollment
        self.assertTrue(self.auth.public_enrollment)

    def complete_oidc(self, browser, subject, user_id=None, action="login"):
        state, nonce = self.start(browser, action)
        signed = {"id": user_id} if user_id is not None else {}
        return browser.post(CALLBACK, json={"state": state, "id_token": self.token(nonce, subject, signed)})

    def open_mini(self, browser, user_id, proof):
        # The independent signature tests verify Telegram's canonical Ed25519 data format.
        with patch("telegram_auth.verify_mini", return_value=(user_id, proof, int(time.time())+330)):
            return browser.post("/api/auth/telegram/miniapp", json={"initData": "signed"})

    def test_public_oidc_registers_once_and_preserves_a_previous_link(self):
        legacy = self.client(True)
        self.assertEqual(self.complete(legacy, "link", "earlier-subject").status_code, 200)
        self.enable_public()
        again = self.client()
        self.assertEqual(self.complete_oidc(again, "earlier-subject", 123).status_code, 200)
        self.assertEqual(resolve(self.store, legacy.cookies.get(SESSION_COOKIE))["id"],
                         resolve(self.store, again.cookies.get(SESSION_COOKIE))["id"])
        first = self.client()
        first.cookies.set("__Host-rnimu-pages-flow", "x"*43, domain="atlas.example.org")
        self.assertEqual(self.complete_oidc(first, "new-subject", "333").json()["url"], "/pages/finish")
        self.assertEqual(resolve(self.store, first.cookies.get(SESSION_COOKIE))["role"], "member")
        with self.store.db() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM members").fetchone()[0], 2)

    def test_mini_first_and_oidc_share_signed_numeric_id_in_both_directions(self):
        self.enable_public()
        mini, website, mini_again = self.client(), self.client(), self.client()
        self.assertEqual(self.open_mini(mini, 333, "proofA").status_code, 200)
        self.assertEqual(self.open_mini(mini_again, 333, "proofA").status_code, 401)
        self.assertTrue(mini.get(STATUS).json()["linked"])
        self.assertEqual(self.complete_oidc(website, "arbitrary-oidc-sub-not-the-number", "333").status_code, 200)
        self.assertEqual(self.open_mini(mini_again, 333, "proofB").status_code, 200)
        identities = [resolve(self.store, b.cookies.get(SESSION_COOKIE)) for b in (mini,website,mini_again)]
        self.assertEqual(len({m["id"] for m in identities}), 1)
        self.assertEqual({m["role"] for m in identities}, {"member"})
        with self.store.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM members").fetchone()[0], 1)
        revoke(self.store, "member", identities[0]["id"])
        fresh = self.client()
        self.assertEqual(self.open_mini(fresh, 333, "proofC").status_code, 403)
        self.assertEqual(self.complete_oidc(fresh, "arbitrary-oidc-sub-not-the-number", "333").status_code, 403)

    def test_distinct_telegram_subject_and_unrelated_numeric_id_do_not_merge(self):
        self.enable_public()
        first, second = self.client(), self.client()
        self.assertEqual(self.complete_oidc(first, "333").status_code, 200)
        self.assertEqual(self.open_mini(second, 333, "proofA").status_code, 200)
        self.assertNotEqual(resolve(self.store, first.cookies.get(SESSION_COOKIE))["id"],
                            resolve(self.store, second.cookies.get(SESSION_COOKIE))["id"])
        self.assertEqual(self.complete_oidc(self.client(), "333", 333).status_code, 409)

    def test_private_mode_refuses_mini_enrollment(self):
        self.assertEqual(self.open_mini(self.client(), 111, "proofX").status_code, 403)
        with self.store.db() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM members").fetchone()[0], 0)

    def test_gzipped_jwks_caching_and_invalid_rotation(self):
        reader = TelegramSigningKeys()
        response = httpx.Response(
            200,
            headers={"Content-Encoding": "gzip"},
            content=gzip.compress(json.dumps(self.keys).encode()),
            request=httpx.Request("GET", JWKS_URL),
        )
        with patch("telegram_auth.httpx.get", return_value=response) as get:
            self.assertEqual(reader.get_signing_key("fixture").key.key_size, 2048)
            self.assertEqual(reader.get_signing_key("fixture").key_id, "fixture")
            get.assert_called_once_with(JWKS_URL, timeout=5, follow_redirects=False)
            get.return_value = httpx.Response(
                200, json={"keys": []}, request=httpx.Request("GET", JWKS_URL)
            )
            with self.assertRaises(jwt.PyJWKClientConnectionError):
                reader.fetch_data()
            self.assertEqual(reader.get_signing_key("fixture").key_id, "fixture")

    def test_gated_by_config_and_private_invitation(self):
        outsider = self.client()
        self.assertEqual(
            outsider.get(STATUS).json(), {"configured": True, "signed_in": False, "linked": False}
        )
        self.assertNotIn("section hidden", outsider.get("/join").text)
        local = self.client(origin="http://127.0.0.1")
        self.assertFalse(local.get(STATUS).json()["configured"])
        self.assertIn("<section hidden", local.get("/join").text)
        self.assertEqual(local.post(START, json={"action": "login"}).status_code, 503)
        self.assertEqual(outsider.post(START, json={"action": "link"}).status_code, 401)
        self.assertEqual(outsider.delete("/api/auth/telegram").status_code, 401)
        self.assertEqual(
            outsider.post(
                START, json={"action": "login"}, headers={"origin": "http://atlas.example.org"}
            ).status_code,
            403,
        )
        self.assertEqual(self.complete(outsider, "login").status_code, 403)
        self.assertEqual(outsider.get("/api/leaderboard").status_code, 401)
        self.assertIsNone(outsider.cookies.get(SESSION_COOKIE))
        self.assertEqual(self.fetch_keys.call_count, 1)
        for value in (
            ORIGIN + "/invalid",
            "https://login@atlas.example.org",
            "http://atlas.example.org",
            "https://[::1]",
        ):
            self.assertEqual(TelegramLogin.public_origin(value), "")
        self.assertEqual(self.auth.keys.uri, JWKS_URL)

    def test_link_returns_to_same_member_new_device_logout_and_unlink(self):
        one = self.client(True)
        member = resolve(self.store, one.cookies.get(SESSION_COOKIE))["id"]
        self.assertEqual(one.post(START, json={"action": "login"}).status_code, 409)
        self.assertEqual(self.complete(one, "link").json(), {"url": "/atlas"})
        self.assertEqual(one.get(STATUS).json(), {"configured": True, "signed_in": True, "linked": True})
        self.assertIsNone(one.get("/api/leaderboard").json()["profile"]["nickname"])
        one.put("/api/profile", json={"nickname": "Клён"})
        with self.store.db() as conn:
            subject = conn.execute("SELECT subject_hash FROM telegram_identities").fetchone()[0]
            self.assertNotIn("fixture-subject", subject)
        second = self.client()
        self.assertEqual(self.complete(second, "login").json(), {"url": "/atlas"})
        self.assertEqual(resolve(self.store, second.cookies.get(SESSION_COOKIE))["id"], member)
        self.assertNotEqual(one.cookies.get(SESSION_COOKIE), second.cookies.get(SESSION_COOKIE))
        self.assertEqual(second.get("/api/leaderboard").json()["profile"]["nickname"], "Клён")
        one.post("/api/logout")
        self.assertFalse(one.get(STATUS).json()["signed_in"])
        self.assertEqual(second.delete("/api/auth/telegram").json(), {"linked": False})
        self.assertEqual(self.complete(one, "login").status_code, 403)
        self.assertEqual(second.get("/api/leaderboard").status_code, 200)

    def test_challenge_browser_binding_unique_signed_nonce_and_parallel_consumption(self):
        invited = self.client(True)
        state, nonce = self.start(invited, "link")
        token = self.token(nonce)
        stolen = self.client()
        self.assertEqual(stolen.get("/auth/telegram/continue?state=" + state).status_code, 400)
        self.assertEqual(stolen.post(CALLBACK, json={"state": state, "id_token": token}).status_code, 400)
        membership = invited.cookies.get(SESSION_COOKIE)
        cookie = {FLOW_COOKIE: invited.cookies.get(FLOW_COOKIE), SESSION_COOKIE: membership}

        def finish(_):
            with TestClient(self.app, base_url=ORIGIN, cookies=cookie) as browser:
                return browser.post(CALLBACK, json={"state": state, "id_token": token}).status_code

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = sorted(pool.map(finish, range(4)))
        self.assertEqual(results, [200, 400, 400, 400])
        state2, _ = self.start(invited, "link")
        self.assertEqual(invited.post(CALLBACK, json={"state": state2, "id_token": token}).status_code, 403)

    def test_signature_time_issuer_audience_nonce_and_session_checks(self):
        invited = self.client(True)
        state, nonce = self.start(invited, "link")
        now = int(time.time())
        invalid = [
            self.token(nonce, changes=c)
            for c in (
                {"iss": "https://other.example"},
                {"aud": "another-bot"},
                {"aud": [CLIENT_ID, "other"]},
                {"nonce": "wrong-nonce"},
                {"iat": now + 300},
                {"exp": now - 1},
                {"iat": now - 400},
                {"sub": ""},
                {"iat": str(now)},
                {"nonce": None},
            )
        ]
        invalid += [self.token(nonce, key=self.other_key), "invalid"]
        for token in invalid:
            self.assertEqual(
                invited.post(CALLBACK, json={"state": state, "id_token": token}).status_code, 403
            )
        invalid_body = invited.post(CALLBACK, data={"state": state})
        self.assertEqual(invalid_body.status_code, 415)
        self.assertEqual(
            invited.post(CALLBACK, json={"state": state, "id_token": "a" * 14000}).status_code, 413
        )
        self.assertEqual(
            invited.post(
                CALLBACK,
                json={"state": state, "id_token": self.token(nonce)},
                headers={"origin": "https://other.example"},
            ).status_code,
            403,
        )
        self.assertFalse(invited.get(STATUS).json()["linked"])
        with self.store.db() as conn:
            conn.execute("UPDATE telegram_challenges SET expires=0")
        self.assertEqual(
            invited.post(CALLBACK, json={"state": state, "id_token": self.token(nonce)}).status_code, 400
        )
        state, nonce = self.start(invited, "link")
        invited.post("/api/logout")
        self.assertEqual(
            invited.post(CALLBACK, json={"state": state, "id_token": self.token(nonce)}).status_code, 400
        )

    def test_conflicts_revocation_and_provider_outage(self):
        one, two = self.client(True), self.client(True)
        self.assertEqual(self.complete(one, "link").status_code, 200)
        self.assertEqual(self.complete(one, "link", "another-subject").status_code, 409)
        self.assertEqual(self.complete(two, "link").status_code, 409)
        self.assertFalse(two.get(STATUS).json()["linked"])
        with patch.object(
            self.auth.keys, "get_signing_key", side_effect=jwt.PyJWKClientConnectionError("unavailable")
        ):
            self.assertEqual(self.complete(two, "link", "B").status_code, 503)
        revoke(self.store, "member", resolve(self.store, one.cookies.get(SESSION_COOKIE))["id"])
        outsider = self.client()
        self.assertEqual(self.complete(outsider, "login").status_code, 403)
        self.assertEqual(one.get("/api/leaderboard").status_code, 401)


if __name__ == "__main__":
    unittest.main()
