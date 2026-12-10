"""Delegate member-only access to the first-party GitHub Pages app via S256 PKCE."""

import base64
import hashlib
import json
import re
import secrets
import time
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from access import resolve

ORIGIN = "https://betalayer.github.io"
HOME = ORIGIN + "/rnimu-atlas-demo/"
CALLBACK = HOME + "auth/callback.html"
COOKIE = "__Host-rnimu-pages-flow"
TTL = 3600
OPAQUE = re.compile(r"[A-Za-z0-9_-]{43}\Z")
VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}\Z")
ROUTES = {
    "/api/health": {"GET"},
    "/api/coverage": {"GET"},
    "/api/me": {"GET"},
    "/api/model": {"GET"},
    "/api/model/scene.glb": {"GET"},
    "/api/map": {"GET"},
    "/api/landmarks": {"GET"},
    "/api/leaderboard": {"GET"},
    "/api/profile": {"PUT", "DELETE"},
    "/api/submissions": {"GET", "POST"},
    "/api/pages/exchange": {"POST"},
    "/api/pages/miniapp": {"POST"},
    "/api/pages/logout": {"POST"},
}
GUEST = {"/api/health", "/api/coverage", "/api/pages/exchange", "/api/pages/miniapp"}
CORS_HEADERS = {"accept", "authorization", "content-type", "if-none-match"}
BROWSER_PATHS = {"/pages/connect", "/pages/finish"}
MEMBER_FILES = re.compile(
    r"/api/(?:submissions/[0-9a-f]{32}(?:/preview)?"
    r"|pairs/[0-9a-f]{32}/(?:mosaic|points)"
    r"|assemblies/[0-9a-f]{32}/[0-9]+/mosaic)"
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS pages_flows (
 id TEXT PRIMARY KEY, challenge TEXT NOT NULL, state TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS pages_flow_expiry ON pages_flows(expires);
CREATE TABLE IF NOT EXISTS pages_grants (
 code TEXT PRIMARY KEY, sid TEXT NOT NULL REFERENCES sessions(id),
 challenge TEXT, state TEXT, bearer TEXT UNIQUE, expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS pages_grant_expiry ON pages_grants(expires);
CREATE TRIGGER IF NOT EXISTS pages_oidc_unlink AFTER DELETE ON telegram_identities
BEGIN
 DELETE FROM pages_grants WHERE sid IN (SELECT id FROM sessions WHERE member_id=OLD.member_id);
END;
CREATE TRIGGER IF NOT EXISTS pages_mini_unlink AFTER DELETE ON telegram_mini_identities
BEGIN
 DELETE FROM pages_grants WHERE sid IN (SELECT id FROM sessions WHERE member_id=OLD.member_id);
END;
"""
ACTIVE = """FROM pages_grants g JOIN sessions s ON s.id=g.sid JOIN members m ON m.id=s.member_id
            WHERE g.expires>? AND s.revoked IS NULL AND s.expires>? AND m.revoked IS NULL
            AND (EXISTS (SELECT 1 FROM telegram_identities WHERE member_id=m.id)
                 OR EXISTS (SELECT 1 FROM telegram_mini_identities WHERE member_id=m.id))"""


def json_error(status, detail):
    return JSONResponse({"detail": detail}, status_code=status)


def cors(response):
    response.headers["Access-Control-Allow-Origin"] = ORIGIN
    response.headers["Access-Control-Expose-Headers"] = "ETag, Content-Disposition"
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers.add_vary_header("Origin")
    return response


def token_response(token):
    return {"access_token": token, "token_type": "Bearer", "expires_in": TTL}


def purge(conn, now):
    conn.execute("DELETE FROM pages_flows WHERE expires<=?", (now,))
    conn.execute("DELETE FROM pages_grants WHERE expires<=?", (now,))


def public_coverage(snapshot):
    """Only derived quantities on the already-public plan are visible before login."""
    def fields(record, keys):
        return {key: record[key] for key in keys.split() if key in record}

    def rows(records, keys):
        return [fields(record, keys) for record in records]

    station = "id label x z target_x target_z camera_y target_y surface_id p_need state"
    result = {
        "level": snapshot.get("level"),
        "probability_pending": snapshot.get("probability_pending") is True,
        "cells": rows(snapshot.get("cells", []), station),
        "recommendations": rows(snapshot.get("recommendations", []), station),
        "surfaces": rows(snapshot.get("surfaces", []),
                         "id label vertices kind segment x z state evidence_state p_need"),
    }
    if snapshot.get("field"):
        field = snapshot["field"]
        result["field"] = fields(field, "version scope bounds origin step_m default_state scoped_cell_count area_m2 state_counts")
        result["field"]["cells"] = rows(field.get("cells", []), "ix iz state independent_views p_need")
    return result


async def json_body(req, keys, max_bytes=2048):
    if req.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise HTTPException(415, "Ожидается JSON.")
    raw = bytearray()
    async for chunk in req.stream():
        raw.extend(chunk)
        if len(raw) > max_bytes:
            raise HTTPException(413, "Слишком большой запрос.")
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise HTTPException(400, "Неверные данные входа.") from None
    if not isinstance(body, dict) or set(body) != keys or not all(isinstance(v, str) for v in body.values()):
        raise HTTPException(400, "Неверные поля запроса.")
    return body


class PagesGateway:
    def __init__(self, app, store, telegram, limits):
        self.store = store
        self.telegram = telegram
        self.limits = limits
        with store.db() as conn:
            conn.executescript(SCHEMA)
        app.add_api_route("/pages/connect", self.connect, methods=["GET"])
        app.add_api_route("/pages/finish", self.finish, methods=["GET"])
        app.add_api_route("/api/pages/exchange", self.exchange, methods=["POST"])
        app.add_api_route("/api/pages/miniapp", self.mini, methods=["POST"])
        app.add_api_route("/api/pages/logout", self.logout, methods=["POST"])

    def enabled(self, req):
        return self.telegram.public_enrollment and self.telegram.available(req)

    def limit(self, req, kind):
        peer = req.client.host if req.client else "unknown"
        if not self.limits.allow("pages/" + kind + "/" + self.store.mac(peer), 200):
            raise HTTPException(429, "Много запросов входа. Попробуйте позже.")

    def connect(self, request: Request):
        self.limit(request, "connect")
        q = request.query_params
        if any(len(q.getlist(k)) != 1 or not OPAQUE.fullmatch(q.get(k, "")) for k in ("state", "challenge")):
            raise HTTPException(400, "Откройте вход с карты GitHub Pages.")
        now = int(time.time())
        flow = secrets.token_urlsafe(32)
        with self.store.db() as conn:
            purge(conn, now)
            conn.execute("INSERT INTO pages_flows VALUES(?,?,?,?)",
                         (self.store.mac("pages/flow/" + flow), q["challenge"], q["state"], now + 600))
        dest = "/pages/finish" if self.telegram.status(request)["linked"] else "/join?next=pages"
        resp = RedirectResponse(dest, status_code=303)
        resp.set_cookie(COOKIE, flow, secure=True, httponly=True, samesite="lax", max_age=600)
        return resp

    def finish(self, request: Request):
        flow = request.cookies.get(COOKIE, "")
        if not OPAQUE.fullmatch(flow):
            raise HTTPException(400, "Подтверждение истекло. Начните вход с карты.")
        key = self.store.mac("pages/flow/" + flow)
        now = int(time.time())
        code = secrets.token_urlsafe(32)
        with self.store.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT state,challenge FROM pages_flows WHERE id=? AND expires>?", (key, now)).fetchone()
            if not row:
                raise HTTPException(400, "Подтверждение истекло. Начните вход с карты.")
            if not self.telegram.status(request)["linked"]:
                return RedirectResponse("/join?next=pages", status_code=303)
            conn.execute("DELETE FROM pages_flows WHERE id=?", (key,))
            conn.execute("INSERT INTO pages_grants(code,sid,challenge,state,expires) VALUES(?,?,?,?,?)",
                         (self.store.mac("pages/code/" + code), request.state.member["sid"],
                          row["challenge"], row["state"], now + 90))
        resp = RedirectResponse(CALLBACK + "#" + urlencode({"code": code, "state": row["state"]}), status_code=303)
        resp.delete_cookie(COOKIE, secure=True, httponly=True, samesite="lax")
        return resp

    def exchange_code(self, code, verifier, state):
        if not OPAQUE.fullmatch(code) or not VERIFIER.fullmatch(verifier) or not OPAQUE.fullmatch(state):
            raise HTTPException(400, "Неверное подтверждение входа.")
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.store.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            id_hash = self.store.mac("pages/code/" + code)
            grant = conn.execute("SELECT 1 " + ACTIVE + " AND g.code=? AND g.bearer IS NULL AND g.challenge=? AND g.state=?",
                                 (now, now, id_hash, challenge, state)).fetchone()
            if not grant:
                raise HTTPException(401, "Подтверждение истекло. Войдите снова.")
            conn.execute("UPDATE pages_grants SET bearer=?,expires=?,state=NULL,challenge=NULL WHERE code=?",
                         (self.store.mac("pages/token/" + token), now + TTL, id_hash))
        return token_response(token)

    async def exchange(self, request: Request):
        self.limit(request, "exchange")
        body = await json_body(request, {"code", "verifier", "state"})
        return await run_in_threadpool(self.exchange_code, **body)

    def mini_token(self, data):
        raw_session = self.telegram.login_mini(data)
        parent = resolve(self.store, raw_session)
        if not parent:
            raise HTTPException(403, "Вход через Архо отозван.")
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.store.db() as conn:
            purge(conn, now)
            conn.execute("INSERT INTO pages_grants(code,sid,bearer,expires) VALUES(?,?,?,?)",
                         (secrets.token_urlsafe(32), parent["sid"], self.store.mac("pages/token/" + token), now + TTL))
        return token_response(token)

    async def mini(self, request: Request):
        self.limit(request, "mini")
        body = await json_body(request, {"initData"}, max_bytes=22000)
        return await run_in_threadpool(self.mini_token, body["initData"])

    def resolve_bearer(self, token):
        now = int(time.time())
        with self.store.db() as conn:
            row = conn.execute("SELECT m.id,s.id AS sid " + ACTIVE + " AND g.bearer=?",
                               (now, now, self.store.mac("pages/token/" + token))).fetchone()
        return {"id": row["id"], "sid": row["sid"], "role": "member"} if row else None

    def logout(self, request: Request):
        token = request.headers["authorization"].removeprefix("Bearer ")
        with self.store.db() as conn:
            conn.execute("DELETE FROM pages_grants WHERE bearer=?", (self.store.mac("pages/token/" + token),))
        return {"ok": True}

    async def cross_origin(self, req, call_next):
        """For the registered Pages client ignore ambient cookies and cap permissions at contributor."""
        path = req.url.path
        if req.headers.get("origin") != ORIGIN or not self.enabled(req):
            return json_error(403, "Этот сайт не подключён к приёму заявок.")
        allowed = ROUTES.get(path, set())
        if MEMBER_FILES.fullmatch(path):
            allowed = {"GET"}
        if req.method == "OPTIONS":
            requested = {h.strip().lower() for h in req.headers.get("access-control-request-headers", "").split(",") if h.strip()}
            if req.headers.get("access-control-request-method") not in allowed or not requested <= CORS_HEADERS:
                return cors(json_error(403, "Этот метод недоступен."))
            return cors(Response(status_code=204, headers={
                "Access-Control-Allow-Methods": ", ".join(sorted(allowed)),
                "Access-Control-Allow-Headers": "Accept, Authorization, Content-Type, If-None-Match",
                "Access-Control-Max-Age": "300",
                "Vary": "Access-Control-Request-Method, Access-Control-Request-Headers",
            }))
        if req.method not in allowed:
            return cors(json_error(403, "Маршрут недоступен из Pages."))
        member = None
        header = req.headers.get("authorization")
        if header is not None:
            token = header.removeprefix("Bearer ")
            if header.startswith("Bearer ") and OPAQUE.fullmatch(token):
                member = await run_in_threadpool(self.resolve_bearer, token)
            if not member:
                return cors(json_error(401, "Время входа истекло. Войдите снова."))
        if not member and path not in GUEST:
            return cors(json_error(401, "Войдите через Архо."))
        req.state.pages = True
        req.state.member = member
        req.state.participant = self.store.mac("member/" + member["id"]) if member else None
        return cors(await call_next(req))
