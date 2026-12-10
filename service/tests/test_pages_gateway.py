"""GitHub Pages browser and Telegram Mini App against a real temporary atlas database."""
import base64
import hashlib
import json
import os
import secrets
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa
from fastapi.testclient import TestClient

from access import SESSION_COOKIE, issue, resolve, revoke
from app import create_app
from pages_gateway import CALLBACK, COOKIE, ORIGIN
from telegram_auth import ISSUER
from test_service import photograph

API = "https://atlas.example.org"
BOT = "9124928572"
FROM_PAGES = {"Origin": ORIGIN}


def b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class PagesGatewayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwks = {"keys": [dict(json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key())),
                                   kid="local-test", alg="RS256")]}
        cls.mini_key = ed25519.Ed25519PrivateKey.generate()

    def setUp(self):
        env = patch.dict(os.environ, {"RNIMU_PUBLIC_ORIGIN": API, "RNIMU_PUBLIC_ENROLLMENT": "1",
                                      "RNIMU_TELEGRAM_CLIENT_ID": BOT})
        env.start()
        self.addCleanup(env.stop)
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.app = create_app(self.directory.name, anchors=[])
        self.store = self.app.state.store
        self.client = TestClient(self.app, base_url=API)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        keys = patch.object(self.app.state.telegram.keys, "fetch_data", return_value=self.jwks)
        keys.start()
        self.addCleanup(keys.stop)

    def signed_mini(self, user_id):
        # The signed message has no identity fields outside initData.
        fields = {"user": json.dumps({"id": user_id}), "auth_date": str(int(time.time()))}
        message = BOT + ":WebAppData\n" + "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
        return urlencode({**fields, "signature": b64(self.mini_key.sign(message.encode()))})

    def mini_login(self, user_id):
        body = {"initData": self.signed_mini(user_id)}
        with patch("telegram_mini.TELEGRAM_KEY", self.mini_key.public_key()):
            result = self.client.post("/api/pages/miniapp", json=body, headers=FROM_PAGES)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(self.client.post("/api/pages/miniapp", json=body, headers=FROM_PAGES).status_code, 401)
        self.assertNotIn("set-cookie", result.headers)
        return {**FROM_PAGES, "Authorization": "Bearer " + result.json()["access_token"]}

    def browser_login(self):
        verifier, state = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        challenge = b64(hashlib.sha256(verifier.encode()).digest())
        landing = self.client.get("/pages/connect", params={"state": state, "challenge": challenge},
                                  follow_redirects=False)
        self.assertEqual((landing.status_code, landing.headers["location"]), (303, "/join?next=pages"))
        self.assertIn(COOKIE, landing.headers["set-cookie"])
        self.assertIn("HttpOnly", landing.headers["set-cookie"])
        login = self.client.get(landing.headers["location"])
        self.assertEqual(login.status_code, 200)
        action = "link" if self.client.cookies.get(SESSION_COOKIE) else "login"
        self.assertIn("action:'" + action + "'", login.text)
        start = self.client.post("/api/auth/telegram/start", json={"action": action}).json()
        telegram_state = parse_qs(urlsplit(start["url"]).query)["state"][0]
        now = int(time.time())
        token = jwt.encode({"iss": ISSUER, "aud": BOT, "sub": "local-oidc-subject", "id": 54321,
                            "nonce": self.app.state.telegram.nonce(telegram_state), "iat": now,
                            "exp": now + 300}, self.key, algorithm="RS256", headers={"kid": "local-test"})
        callback = self.client.post("/auth/telegram/callback", json={"state": telegram_state, "id_token": token})
        self.assertEqual(callback.json(), {"url": "/pages/finish"})
        result = self.client.get(callback.json()["url"], follow_redirects=False)
        self.assertEqual(result.status_code, 303)
        url, fragment = result.headers["location"].split("#")
        self.assertEqual(url, CALLBACK)
        params = parse_qs(fragment)
        self.assertEqual(params["state"], [state])
        self.assertNotIn("access_token", params)
        self.assertEqual(self.client.get("/pages/finish").status_code, 400)
        return {"code": params["code"][0], "verifier": verifier, "state": state}

    def test_browser_exchange_once_role_capped_and_revocation(self):
        token = issue(self.store, role="curator")["token"]
        self.assertEqual(self.client.post("/join", data={"code": token}, follow_redirects=False).status_code, 303)
        body = self.browser_login()
        self.assertEqual(self.client.get("/api/me", headers=FROM_PAGES).status_code, 401)
        self.assertEqual(self.client.get("/api/me").json()["role"], "curator")
        endpoint = "/api/pages/exchange"
        self.assertEqual(self.client.post(endpoint, json={**body, "verifier": secrets.token_urlsafe(32)},
                                          headers=FROM_PAGES).status_code, 401)
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(lambda _: self.client.post(endpoint, json=body, headers=FROM_PAGES), range(2)))
        self.assertEqual(sorted(r.status_code for r in responses), [200, 401])
        token = next(r.json()["access_token"] for r in responses if r.status_code == 200)
        headers = {**FROM_PAGES, "Authorization": "Bearer " + token}
        self.assertEqual(self.client.get("/api/me", headers=headers).json(), {"role": "member", "auth_mode": "pages"})
        self.assertEqual(self.client.get("/api/export", headers=headers).status_code, 403)
        self.assertEqual(self.client.post("/api/profile/device-code", headers=headers).status_code, 403)
        member = resolve(self.store, self.client.cookies.get(SESSION_COOKIE))
        revoke(self.store, "member", member["id"])
        self.assertEqual(self.client.get("/api/me", headers=headers).status_code, 401)

    def test_upload_mine_preview_ranking_logout_and_restart(self):
        headers = self.mini_login(77)
        fields = {"level": "2", "x": "120", "z": "4", "target_x": "120", "target_z": "10.9"}
        files = {"file": ("sample.jpg", photograph(16), "image/jpeg")}
        self.assertEqual(self.client.post("/api/submissions", files=files, data=fields, headers=headers).status_code, 422)
        receipt = self.client.post("/api/submissions", files=files, data={**fields, "consent": "true"}, headers=headers)
        self.assertEqual(receipt.status_code, 201, receipt.text)
        row = receipt.json()
        self.assertTrue(row["is_own"])
        oid = row["id"]
        self.assertEqual(self.client.put("/api/profile", json={"nickname": "Сирень"}, headers=headers).status_code, 200)
        other = self.mini_login(78)
        self.assertEqual(self.client.get("/api/submissions?mine=true", headers=other).json()["total"], 0)
        self.assertEqual(self.client.get(row["preview_url"], headers=other).status_code, 404)
        with TestClient(create_app(self.directory.name, anchors=[]), base_url=API) as restarted:
            listing = restarted.get("/api/submissions?mine=true", headers=headers)
            self.assertEqual([r["id"] for r in listing.json()["items"]], [oid])
            detail = restarted.get("/api/submissions/" + oid, headers=headers)
            self.assertIn("matching", detail.json())
            preview = restarted.get(row["preview_url"], headers=headers)
            self.assertEqual((preview.status_code, preview.headers["content-type"]), (200, "image/jpeg"))
            self.assertTrue(preview.content.startswith(b"\xff\xd8"))
            self.assertNotIn(b"private EXIF annotation", preview.content)
            self.assertEqual(restarted.get("/api/leaderboard", headers=headers).json()["profile"]["nickname"], "Сирень")
            self.assertEqual(restarted.get("/api/model?level=2", headers=headers).json()["status"], "baseline")
            self.assertEqual(restarted.post("/api/pages/logout", headers=headers).status_code, 200)
            self.assertEqual(restarted.get("/api/me", headers=headers).status_code, 401)
        self.assertEqual(self.client.get("/api/me", headers=other).status_code, 200)

    def test_expired_code_and_access_and_unlink(self):
        body = self.browser_login()
        with self.store.db() as conn:
            conn.execute("UPDATE pages_grants SET expires=0")
        self.assertEqual(self.client.post("/api/pages/exchange", headers=FROM_PAGES, json=body).status_code, 401)
        expired = self.mini_login(98)
        with self.store.db() as conn:
            conn.execute("UPDATE pages_grants SET expires=0 WHERE bearer IS NOT NULL")
        self.assertEqual(self.client.get("/api/me", headers=expired).status_code, 401)
        # OIDC and Mini App share a member through Telegram's signed numeric ID.
        same_member = self.mini_login(54321)
        self.assertEqual(self.client.delete("/api/auth/telegram").status_code, 200)
        self.assertEqual(self.client.get("/api/me", headers=same_member).status_code, 401)

    def test_origin_preflight_public_health_derived_coverage_and_private_mode(self):
        resp = self.client.get("/api/health", headers=FROM_PAGES)
        self.assertEqual(resp.json(), {"ready": True, "pages_protocol": 1, "public_enrollment": True})
        self.assertEqual(resp.headers["access-control-allow-origin"], ORIGIN)
        self.assertNotIn("access-control-allow-credentials", resp.headers)
        pre = {**FROM_PAGES, "Access-Control-Request-Method": "POST",
               "Access-Control-Request-Headers": "authorization,content-type"}
        self.assertEqual(self.client.options("/api/submissions", headers=pre).status_code, 204)
        self.assertEqual(self.client.options("/api/submissions", headers={**pre, "Origin": "https://example.org"}).headers.get("access-control-allow-origin"), None)
        self.assertEqual(self.client.options("/api/submissions", headers={**pre, "Access-Control-Request-Headers": "X-Review"}).status_code, 403)
        self.assertEqual(self.client.post("/api/pages/miniapp", json={}, headers={"Origin": "https://example.org"}).status_code, 403)
        coverage = self.client.get("/api/coverage?level=2", headers=FROM_PAGES)
        self.assertEqual(coverage.status_code, 200, coverage.text[:400])
        info = coverage.json()
        self.assertEqual(info["level"], "2")
        self.assertIn("recommendations", info)
        self.assertNotIn("counts", info)
        self.app.state.telegram.public_enrollment = False
        self.assertEqual(self.client.get("/api/health").json(), {"ready": True})
        self.assertEqual(self.client.get("/api/health", headers=FROM_PAGES).status_code, 403)
        self.assertEqual(self.client.get("/pages/connect").status_code, 404)
        self.assertEqual(self.client.post("/api/pages/miniapp", headers=FROM_PAGES, json={}).status_code, 403)
