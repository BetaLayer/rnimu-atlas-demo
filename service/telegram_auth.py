"""Telegram OIDC and signed Mini App sign-in for the standalone atlas."""

import hmac
import ipaddress
import json
import os
import re
import secrets
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import jwt
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from access import new_session
from telegram_mini import verify as verify_mini

ISSUER = "https://oauth.telegram.org"
JWKS_URL = ISSUER + "/.well-known/jwks.json"
FLOW_COOKIE = "__Host-rnimu_tg_flow"
FLOW_SECONDS = 300
PUBLIC_PATHS = {
    "/api/auth/telegram/status",
    "/api/auth/telegram/miniapp",
    "/api/auth/telegram/start",
    "/auth/telegram/continue",
    "/auth/telegram/callback",
}
FLOW_ERROR = "Подтверждение истекло или открыто в другом браузере. Начните вход ещё раз."
TOKEN_ERROR = "Telegram не подтвердил этот вход. Начните его ещё раз."
OPAQUE = re.compile(r"[A-Za-z0-9_-]{43}\Z")


class TelegramSigningKeys(jwt.PyJWKClient):
    """Use HTTP content decoding for Telegram's public, sometimes gzipped key set."""

    def __init__(self):
        super().__init__(JWKS_URL, timeout=5)

    def fetch_data(self):
        try:
            response = httpx.get(JWKS_URL, timeout=self.timeout, follow_redirects=False)
            response.raise_for_status()
            document = response.json()
            if not isinstance(document, dict) or not isinstance(document.get("keys"), list):
                raise TypeError("missing keys")
            payload = {
                "keys": [
                    key
                    for key in document["keys"]
                    if isinstance(key, dict)
                    and key.get("kty") == "RSA"
                    and key.get("alg") == "RS256"
                    and key.get("use", "sig") == "sig"
                ]
            }
            jwt.PyJWKSet.from_dict(payload)
        except (httpx.HTTPError, jwt.PyJWTError, ValueError, TypeError, KeyError) as e:
            raise jwt.PyJWKClientConnectionError("Telegram public keys unavailable") from e
        if self.jwk_set_cache is not None:
            self.jwk_set_cache.put(payload)
        return payload


class TelegramLogin:
    def __init__(self, store):
        self.store = store
        client_id = os.environ.get("RNIMU_TELEGRAM_CLIENT_ID", "").strip()
        self.client_id = (
            client_id
            if re.fullmatch(r"[1-9][0-9]{0,15}", client_id) and int(client_id) <= 2**53 - 1
            else ""
        )
        self.origin = self.public_origin(os.environ.get("RNIMU_PUBLIC_ORIGIN", ""))
        self.public_enrollment = bool(
            os.environ.get("RNIMU_PUBLIC_ENROLLMENT") == "1" and self.client_id and self.origin
        )
        self.keys = TelegramSigningKeys()

    @staticmethod
    def public_origin(value):
        try:
            url = urlsplit(value.strip())
            if (
                url.scheme != "https"
                or not url.hostname
                or url.username is not None
                or url.password is not None
                or url.query
                or url.fragment
                or url.path not in ("", "/")
                or url.hostname == "localhost"
                or url.hostname.endswith(".localhost")
            ):
                return ""
            host = url.hostname
            port = url.port
            try:
                if ipaddress.ip_address(host).is_loopback:
                    return ""
            except ValueError:
                pass
            return (
                "https://"
                + (f"[{host}]" if ":" in host else host)
                + (f":{port}" if port and port != 443 else "")
            )
        except ValueError:
            return ""

    def available(self, request):
        return bool(
            self.client_id and self.origin and self.public_origin(str(request.base_url)) == self.origin
        )

    def status(self, request):
        member = request.state.member
        linked = False
        if member:
            with self.store.db() as conn:
                linked = (
                    conn.execute(
                        """SELECT 1 FROM telegram_identities WHERE member_id=?
                           UNION SELECT 1 FROM telegram_mini_identities WHERE member_id=?""", (member["id"], member["id"])
                    ).fetchone()
                    is not None
                )
        return {"configured": self.available(request), "signed_in": bool(member), "linked": linked}

    def start(self, action, member):
        if action == "link" and not member:
            raise HTTPException(401, "Сначала войдите по приглашению.")
        if action == "login" and member:
            raise HTTPException(409, "В этом браузере уже открыт профиль.")
        state = secrets.token_urlsafe(32)
        browser = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.store.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM telegram_challenges WHERE expires<=?", (now,))
            conn.execute(
                "INSERT INTO telegram_challenges VALUES(?,?,?,?)",
                (
                    self.store.mac("tg/state/" + state),
                    self.store.mac("tg/browser/" + browser),
                    member["sid"] if member else None,
                    now + FLOW_SECONDS,
                ),
            )
        return state, browser

    def challenge(self, conn, state, browser, member):
        if (
            not isinstance(state, str)
            or not OPAQUE.fullmatch(state)
            or not isinstance(browser, str)
            or not OPAQUE.fullmatch(browser)
        ):
            raise HTTPException(400, FLOW_ERROR)
        now = int(time.time())
        row = conn.execute(
            """SELECT * FROM telegram_challenges WHERE state_hash=? AND browser_hash=? AND expires>?""",
            (self.store.mac("tg/state/" + state), self.store.mac("tg/browser/" + browser), now),
        ).fetchone()
        if not row or row["session_id"] != (member["sid"] if member else None):
            raise HTTPException(400, FLOW_ERROR)
        if (
            member
            and not conn.execute(
                """SELECT 1 FROM sessions s JOIN members m ON m.id=s.member_id
               WHERE s.id=? AND m.id=? AND s.revoked IS NULL AND s.expires>? AND m.revoked IS NULL""",
                (member["sid"], member["id"], now),
            ).fetchone()
        ):
            raise HTTPException(403, "Доступ к атласу отозван.")
        return row

    def nonce(self, state):
        return self.store.mac("tg/nonce/" + state)

    def verify(self, token, state):
        if not isinstance(token, str) or not token.isascii() or not (1 <= len(token) <= 12000):
            raise HTTPException(400, TOKEN_ERROR)
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            if header.get("alg") != "RS256" or not isinstance(kid, str) or len(kid) > 200 or not kid:
                raise jwt.InvalidTokenError()
            key = self.keys.get_signing_key(kid)
            if key.algorithm_name != "RS256":
                raise jwt.InvalidTokenError()
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                issuer=ISSUER,
                audience=self.client_id,
                options={"require": ["iss", "sub", "aud", "exp", "iat", "nonce"], "strict_aud": True},
            )
            now = time.time()
            if (
                type(claims["iat"]) is not int
                or type(claims["exp"]) is not int
                or claims["iat"] < now - FLOW_SECONDS
                or claims["iat"] >= claims["exp"]
                or not isinstance(claims["sub"], str)
                or not (1 <= len(claims["sub"]) <= 255)
                or not isinstance(claims["nonce"], str)
                or not claims["nonce"].isascii()
                or not hmac.compare_digest(claims["nonce"], self.nonce(state))
            ):
                raise jwt.InvalidTokenError()
        except jwt.PyJWKClientConnectionError:
            raise HTTPException(
                503, "Сейчас не удалось проверить ответ Telegram. Попробуйте позже."
            ) from None
        except (jwt.PyJWTError, TypeError, ValueError, OverflowError):
            raise HTTPException(403, TOKEN_ERROR) from None
        subject = self.store.mac("tg/subject/" + ISSUER + "/" + self.client_id + "/" + claims["sub"])
        user_id = claims.get("id")
        if isinstance(user_id, str) and re.fullmatch(r"[1-9][0-9]{0,15}", user_id):
            user_id = int(user_id)
        mini = self.mini_key(user_id) if type(user_id) is int and 0 < user_id < 2**53 else None
        return subject, mini

    def mini_key(self, user_id):
        return self.store.mac("tg/mini/" + self.client_id + "/" + str(user_id))

    def identity_member(self, conn, subject, mini, member, now):
        """Resolve only signed identities, refusing conflicting bindings and revoked members."""
        identities = [
            ("telegram_identities", "subject_hash", subject),
            ("telegram_mini_identities", "user_hash", mini),
        ]
        member_id = member["id"] if member else None
        for table, field, key in identities:
            if key is None:
                continue
            row = conn.execute(f"SELECT member_id FROM {table} WHERE {field}=?", (key,)).fetchone()
            if row:
                if member_id and member_id != row["member_id"]:
                    raise HTTPException(409, "Для этого входа уже есть другая привязка.")
                member_id = row["member_id"]
        if member_id:
            active = conn.execute(
                "SELECT 1 FROM members WHERE id=? AND revoked IS NULL", (member_id,)
            ).fetchone()
            if not active:
                raise HTTPException(403, "Доступ к атласу отозван.")
            for table, field, key in identities:
                if key is None:
                    continue
                row = conn.execute(f"SELECT {field} FROM {table} WHERE member_id=?", (member_id,)).fetchone()
                if row and row[field] != key:
                    raise HTTPException(409, "Для этого входа уже есть другая привязка.")
        elif self.public_enrollment:
            member_id = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO members(id,label,role,created) VALUES(?,'','member',?)", (member_id, now)
            )
        else:
            raise HTTPException(403, "Сначала войдите по приглашению и привяжите Telegram в профиле.")
        for table, field, key in identities:
            if key is not None:
                conn.execute(f"INSERT OR IGNORE INTO {table}(member_id,{field}) VALUES(?,?)", (member_id, key))
        return member_id

    def login_mini(self, init_data, member=None):
        """Return a revocable server session after consuming Telegram's signed launch proof."""
        if not self.public_enrollment:
            raise HTTPException(403, "Открытый вход через Архо выключен.")
        if member is not None:
            raise HTTPException(409, "В этом браузере уже открыт профиль.")
        user_id, proof, expires = verify_mini(init_data, self.client_id)
        now = int(time.time())
        with self.store.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM telegram_mini_proofs WHERE expires<=?", (now,))
            inserted = conn.execute(
                "INSERT OR IGNORE INTO telegram_mini_proofs(proof_hash,expires) VALUES(?,?)",
                (self.store.mac("tg/proof/" + proof), expires),
            ).rowcount
            if not inserted:
                raise HTTPException(401, "Это подтверждение использовано. Откройте атлас через Архо ещё раз.")
            member_id = self.identity_member(conn, None, self.mini_key(user_id), None, now)
            return new_session(conn, self.store, member_id, now)

    def finish(self, state, browser, member, token):
        with self.store.db() as conn:
            self.challenge(conn, state, browser, member)
        subject, mini = self.verify(token, state)
        if not self.public_enrollment:
            mini = None
        error = None
        session = None
        with self.store.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            challenge = self.challenge(conn, state, browser, member)
            conn.execute("DELETE FROM telegram_challenges WHERE state_hash=?", (challenge["state_hash"],))
            now = int(time.time())
            try:
                member_id = self.identity_member(conn, subject, mini, member, now)
            except HTTPException as exc:
                # The verified challenge is single-use even if the account is unavailable.
                error = exc
            else:
                if member is None:
                    session = new_session(conn, self.store, member_id, now)
        if error:
            raise error
        return session


async def read_json(request, fields, maximum):
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise HTTPException(415, "Требуется JSON.")
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > maximum:
            raise HTTPException(413, "Запрос слишком большой.")
        body.extend(part)
    try:
        data = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        raise HTTPException(400, "Проверьте данные входа.") from None
    if (
        not isinstance(data, dict)
        or set(data) != set(fields)
        or not all(isinstance(v, str) for v in data.values())
    ):
        raise HTTPException(400, "Проверьте данные входа.")
    return data


def register(app, store, limits, set_session):
    auth = TelegramLogin(store)
    app.state.telegram = auth
    template = Path(__file__).with_name("telegram_login.html").read_text(encoding="utf-8")

    def require_config(request):
        if not auth.available(request):
            raise HTTPException(503, "Вход через Архо для этого адреса ещё не подключён.")

        origin = request.headers.get("origin")
        if request.method == "POST" and origin is not None and origin != auth.origin:
            raise HTTPException(403, "Откройте вход на сайте атласа.")

    def check_rate(request, name):
        peer = request.client.host if request.client else "unknown"
        if not limits.allow("telegram/" + name + "/" + store.mac(peer), 120):
            raise HTTPException(429, "Слишком много попыток. Попробуйте позже.")

    @app.post("/api/auth/telegram/miniapp")
    async def miniapp(request: Request):
        require_config(request)
        check_rate(request, "mini")
        data = await read_json(request, ("initData",), 22000)
        token = await run_in_threadpool(auth.login_mini, data["initData"], request.state.member)
        response = JSONResponse({"url": "/atlas"})
        set_session(response, request, token)
        return response

    @app.get("/api/auth/telegram/status")
    def telegram_status(request: Request):
        return auth.status(request)

    @app.post("/api/auth/telegram/start")
    async def telegram_start(request: Request):
        require_config(request)
        data = await read_json(request, ("action",), 128)
        if data["action"] not in ("link", "login"):
            raise HTTPException(400, "Выберите вход или привязку аккаунта.")
        check_rate(request, "start")
        state, browser = await run_in_threadpool(auth.start, data["action"], request.state.member)
        response = JSONResponse({"url": "/auth/telegram/continue?state=" + state})
        response.set_cookie(
            FLOW_COOKIE, browser, httponly=True, secure=True, samesite="lax", max_age=FLOW_SECONDS
        )
        return response

    @app.get("/auth/telegram/continue")
    def telegram_continue(request: Request):
        require_config(request)
        state = request.query_params.get("state")
        try:
            with store.db() as conn:
                auth.challenge(conn, state, request.cookies.get(FLOW_COOKIE), request.state.member)
        except HTTPException:
            return HTMLResponse(
                '<html lang="ru"><meta charset="utf-8"><p>'
                + FLOW_ERROR
                + '</p><a href="/join?next=atlas">Вернуться в атлас</a></html>',
                status_code=400,
            )
        script_nonce = secrets.token_urlsafe(24)
        options = {"client_id": int(auth.client_id), "nonce": auth.nonce(state), "scope": ["profile"] if auth.public_enrollment else [], "lang": "ru"}
        html = (
            template.replace("SCRIPT_NONCE", script_nonce)
            .replace("STATE_VALUE", state)
            .replace("SDK_OPTIONS", json.dumps(options, separators=(",", ":")))
            .replace("RETURN_TO_MAP", "https://betalayer.github.io/rnimu-atlas-demo/" if request.cookies.get("__Host-rnimu-pages-flow") else "/join?next=atlas")
            .replace("ACTION_LABEL", "Привязать Telegram" if request.state.member else "Войти через Архо")
        )
        return HTMLResponse(
            html,
            headers={
                "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{script_nonce}' https://oauth.telegram.org; style-src 'unsafe-inline'; connect-src 'self' https://oauth.telegram.org; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
                "Cross-Origin-Opener-Policy": "same-origin-allow-popups",
            },
        )

    @app.post("/auth/telegram/callback")
    async def telegram_callback(request: Request):
        require_config(request)
        data = await read_json(request, ("state", "id_token"), 13000)
        check_rate(request, "finish")
        token = await run_in_threadpool(
            auth.finish,
            data["state"],
            request.cookies.get(FLOW_COOKIE),
            request.state.member,
            data["id_token"],
        )
        destination = "/pages/finish" if request.cookies.get("__Host-rnimu-pages-flow") else "/atlas"
        response = JSONResponse({"url": destination})
        if token:
            set_session(response, request, token)
        response.delete_cookie(FLOW_COOKIE, httponly=True, secure=True, samesite="lax")
        return response

    @app.delete("/api/auth/telegram")
    def unlink_telegram(request: Request):
        with store.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            member = request.state.member["id"]
            conn.execute("DELETE FROM telegram_identities WHERE member_id=?", (member,))
            conn.execute("DELETE FROM telegram_mini_identities WHERE member_id=?", (member,))
            conn.execute(
                "DELETE FROM telegram_challenges WHERE session_id IN (SELECT id FROM sessions WHERE member_id=?)",
                (member,),
            )
        return {"linked": False}

    return auth
