"""Campus image collection, geometric verification and coverage API."""

import asyncio
from collections import defaultdict, deque
from contextlib import asynccontextmanager
import hmac
import json
import math
import os
import secrets
from pathlib import Path
import shutil
import tempfile
import threading
import time

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from access import SESSION_COOKIE, SESSION_LIFETIME, issue_device_code, redeem, resolve, revoke
from profiles import NicknameTaken, leaderboard, save_nickname
import telegram_auth
import model_view
import pages_gateway
from urllib.parse import urlparse
from media import MAX_FILE, MediaError
from pipeline import Pipeline, now, record_event, safe_json, scene_heights
from store import Store

BASE = Path(__file__).resolve().parent
LEVELS = {"outside", "1", "2", "3", "4"}
PUBLIC = (
    "id",
    "level",
    "x",
    "z",
    "target_x",
    "target_z",
    "camera_y",
    "target_y",
    "accuracy",
    "source",
    "kind",
    "status",
    "reason",
    "created_at",
    "verified_x",
    "verified_z",
    "verified_level",
    "verified_target_x",
    "verified_target_z",
    "revision",
    "quality",
)


def fail(code, text):
    raise HTTPException(code, text)


def level_of(v):
    if str(v) not in LEVELS:
        fail(422, "Выберите улицу или действительный этаж с 1 по 4.")
    return str(v)


def number(value, name, lower, upper):
    try:
        n = float(value)
    except (ValueError, TypeError):
        fail(422, "Введите число в поле «" + name + "».")
    if not math.isfinite(n) or not lower <= n <= upper:
        fail(422, "Значение вне допустимого диапазона: " + name + ".")
    return n


def get_claim(form, site):
    level = level_of(form.get("level"))
    try:
        claim = {"level": level, **scene_heights(form)}
    except ValueError as exc:
        fail(422, str(exc))
    for key in ("x", "z", "target_x", "target_z"):
        claim[key] = number(form.get(key), key, -500, 600)
    if not site.position_allowed(level, claim["x"], claim["z"]):
        fail(422, "Положение камеры находится вне выбранной области плана.")
    if math.hypot(claim["x"] - claim["target_x"], claim["z"] - claim["target_z"]) < 0.18:
        fail(422, "Выберите направление съёмки второй точкой на плане.")
    claim["accuracy"] = number(form.get("accuracy", 5), "погрешность", 0.05, 150)
    claim["source"] = str(form.get("source", "")).strip()
    if len(claim["source"]) > 500:
        fail(422, "Описание источника должно занимать до 500 символов.")
    return claim


class UploadLimit:
    """Bound even chunked uploads before multipart parsing or disk spooling."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"] != "/api/submissions"
        ):
            return await self.app(scope, receive, send)
        limit = MAX_FILE + 128 * 1024
        headers = dict(scope["headers"])
        try:
            declared = int(headers.get(b"content-length", b"0"))
        except ValueError:
            declared = limit + 1

        async def reject():
            await send(
                {
                    "type": "http.response.start",
                    "status": 413,
                    "headers": [(b"content-type", b"application/json; charset=utf-8")],
                }
            )
            await send(
                {
                    "type": "http.response.body",
                    "body": '{"detail":"Максимальный размер файла — 48 МиБ."}'.encode(),
                }
            )

        if declared > limit:
            return await reject()
        # A spooled temporary file handles clients without Content-Length and keeps RAM bounded.
        # FastAPI reads the multipart stream only after its full byte count has been checked.
        total = 0
        with tempfile.SpooledTemporaryFile(max_size=512 * 1024) as buffered:
            while True:
                msg = await receive()
                if msg["type"] == "http.disconnect":
                    return
                chunk = msg.get("body", b"")
                total += len(chunk)
                if total > limit:
                    return await reject()
                buffered.write(chunk)
                if not msg.get("more_body", False):
                    break
            buffered.seek(0)
            exhausted = False

            async def replay():
                nonlocal exhausted
                if exhausted:
                    return await receive()
                data = buffered.read(128 * 1024)
                exhausted = buffered.tell() >= total
                return {"type": "http.request", "body": data, "more_body": not exhausted}

            return await self.app(scope, replay, send)


class Limits:
    def __init__(self):
        self.buckets = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key, maximum):
        timestamp = time.monotonic()
        with self.lock:
            if len(self.buckets) > 4000:
                self.buckets = defaultdict(
                    deque, {k: q for k, q in self.buckets.items() if q and q[-1] > timestamp - 3600}
                )
            q = self.buckets[key]
            while q and q[0] < timestamp - 3600:
                q.popleft()
            if len(q) >= maximum:
                return False
            q.append(timestamp)
            return True


def create_app(root=None, engine=None, anchors=None, site=None, review_token=None):
    if engine is None:
        import vision as engine
    if site is None:
        import site_map as site
    store = Store(root or os.environ.get("RNIMU_DATA", BASE / "var"))
    if anchors is None:
        anchors = engine.campus_anchors(os.environ.get("RNIMU_PROJECT_ROOT"))
    curator = review_token if review_token is not None else os.environ.get("RNIMU_REVIEW_TOKEN", "")
    pipe = Pipeline(store, engine, anchors)
    limits = Limits()
    slots = asyncio.Semaphore(2)

    @asynccontextmanager
    async def lifespan(app):
        # Retry failed deterministic jobs only on explicit request; pending work resumes on restart.
        stopping = asyncio.Event()

        async def recovery():
            while not stopping.is_set():
                await run_in_threadpool(pipe.process_pending)
                try:
                    await asyncio.wait_for(stopping.wait(), timeout=15)
                except asyncio.TimeoutError:
                    continue

        task = asyncio.create_task(recovery())
        try:
            yield
        finally:
            stopping.set()
            await task

    app = FastAPI(
        title="Атлас съёмок РНИМУ",
        version="1.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
    )
    app.state.store = store
    app.state.pipeline = pipe
    app.add_middleware(UploadLimit)

    def cookie_secure(req):
        return os.environ.get("RNIMU_COOKIE_SECURE") == "1" or req.url.scheme == "https"

    def set_session(response, request, token):
        response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax",
                            secure=cookie_secure(request), max_age=SESSION_LIFETIME)

    model_view.register(app, store, level_of)
    telegram = telegram_auth.register(app, store, limits, set_session)

    pages = pages_gateway.PagesGateway(app, store, telegram, limits)

    @app.middleware("http")
    async def user_session(req, call_next):
        path = req.url.path
        if path.startswith("/api/pages/") or (
            path.startswith("/api/") and req.headers.get("origin") == pages_gateway.ORIGIN
        ):
            return await pages.cross_origin(req, call_next)
        req.state.pages = False
        public_broker = path in pages_gateway.BROWSER_PATHS
        if public_broker and not pages.enabled(req):
            return JSONResponse({"detail": "Эта функция не подключена."}, status_code=404)
        member = await run_in_threadpool(resolve, store, req.cookies.get(SESSION_COOKIE))
        req.state.member = member
        req.state.participant = store.mac("member/" + member["id"]) if member else None
        if not member and not public_broker and path not in ("/join", "/api/health") and path not in telegram_auth.PUBLIC_PATHS:
            if path in ("/", "/atlas", "/atlas/") or (
                "text/html" in req.headers.get("accept", "") and not path.startswith("/api/")
            ):
                response = RedirectResponse("/join?next=atlas" if path.rstrip("/") == "/atlas" else "/join", status_code=303)
            else:
                response = JSONResponse(
                    {"detail": "Войдите по персональному приглашению."}, status_code=401
                )
        elif req.method not in ("GET", "HEAD", "OPTIONS") and not same_origin(req):
            response = JSONResponse(
                {"detail": "Заявка должна отправляться из этого атласа."}, status_code=403
            )
        else:
            response = await call_next(req)
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "origin" if path.startswith("/auth/telegram/") else ("no-referrer" if public_broker else "same-origin")
        return response

    def same_origin(req):
        origin = req.headers.get("origin")
        if not origin:
            return req.headers.get("sec-fetch-site", "") != "cross-site"
        parsed = urlparse(origin)
        configured = os.environ.get("RNIMU_PUBLIC_ORIGIN", "").rstrip("/")
        return (configured and origin.rstrip("/") == configured) or (
            parsed.scheme in ("http", "https") and parsed.netloc == req.url.netloc
        )

    public_join_template = (BASE / "pages_join.html").read_text(encoding="utf-8")
    join_template = (BASE / "join.html").read_text(encoding="utf-8")

    def join_destination(request):
        if pages.enabled(request) and request.query_params.get("next") == "pages":
            return "/pages/finish"
        return "/atlas" if request.query_params.get("next") in ("atlas", "/atlas") else "/"

    def join_redirect(request):
        return RedirectResponse(join_destination(request), status_code=303)

    def join_page(request, message="", status=200):
        if pages.enabled(request) and not message and request.query_params.get("invite") != "1":
            action = "link" if request.state.member else "login"
            nonce = secrets.token_urlsafe(24)
            html = public_join_template.replace("TELEGRAM_ACTION", action).replace("PAGE_NONCE", nonce)
            return HTMLResponse(html, headers={
                "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; "
                f"style-src 'nonce-{nonce}'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
            })
        return HTMLResponse(
            join_template.replace("TELEGRAM_HIDDEN", "" if telegram.available(request) else "hidden").replace(
                "JOIN_ACTION", "/join?next=atlas" if join_destination(request) == "/atlas" else "/join").replace(
                "ERROR_MESSAGE", '<p role="alert">' + message + "</p>" if message else ""
            ),
            status_code=status,
        )

    @app.get("/join")
    def join_form(request: Request):
        if join_destination(request) == "/pages/finish" and not telegram.status(request)["linked"]:
            return join_page(request)
        return join_redirect(request) if request.state.member else join_page(request)

    @app.post("/join")
    async def join(request: Request):
        if request.state.member:
            return join_redirect(request)
        peer = request.client.host if request.client else "unknown"
        if not limits.allow("join:" + store.mac(peer), 120):
            return join_page(request, "Слишком много попыток. Попробуйте позже.", 429)
        if (
            request.headers.get("content-type", "").split(";")[0]
            != "application/x-www-form-urlencoded"
        ):
            return join_page(request, "Используйте форму для ввода кода.", 415)
        body = bytearray()
        async for part in request.stream():
            body.extend(part)
            if len(body) > 512:
                return join_page(request, "Проверьте код приглашения.", 400)
        from urllib.parse import parse_qs

        try:
            values = parse_qs(body.decode("utf-8"), max_num_fields=3)
        except (ValueError, UnicodeDecodeError):
            return join_page(request, "Проверьте код приглашения.", 400)
        codes = values.get("code", [])
        session = (
            await run_in_threadpool(redeem, store, codes[0].strip()) if len(codes) == 1 else None
        )
        if not session:
            return join_page(request, "Код недействителен, уже использован или истёк.", 403)
        response = join_redirect(request)
        set_session(response, request, session)
        return response

    @app.post("/api/logout")
    def logout(request: Request):
        revoke(store, "session", request.state.member["sid"])
        response = JSONResponse({"signed_out": True})
        response.delete_cookie(SESSION_COOKIE)
        return response

    def is_curator(req):
        if req.state.pages:
            return False
        if req.state.member and req.state.member["role"] == "curator":
            return True
        value = req.headers.get("authorization", "").removeprefix("Bearer ")
        return bool(
            req.state.member
            and curator
            and req.headers.get("authorization", "").startswith("Bearer ")
            and hmac.compare_digest(str(value).encode(), str(curator).encode())
        )

    def observation(conn, oid):
        row = conn.execute("SELECT * FROM observations WHERE id=?", (oid,)).fetchone()
        if not row:
            fail(404, "Заявка не найдена.")
        return row

    def visible(req, row):
        return (
            row["status"] == "verified"
            or row["contributor_hash"] == req.state.participant
            or is_curator(req)
        )

    def format_obs(req, row, details=False, conn=None):
        value = {k: row[k] for k in PUBLIC}
        value["is_own"] = row["contributor_hash"] == req.state.participant
        value["preview_url"] = (
            f"/api/submissions/{row['id']}/preview" if visible(req, row) else None
        )
        if details:
            value["events"] = [
                {
                    "action": r["action"],
                    "actor": r["actor"],
                    "created_at": r["created_at"],
                    "data": (
                        {"camera_y": None, "target_y": None, **json.loads(r["data"])}
                        if r["action"] == "claim" else json.loads(r["data"])
                    ),
                }
                for r in conn.execute(
                    "SELECT * FROM events WHERE observation_id=? AND action != 'model_consent' "
                    "ORDER BY sequence", (row["id"],)
                )
            ]
            value["frames"] = [
                {"time": f["timestamp"], "size": f["size"]} for f in json.loads(row["frames_json"])
            ]
            job = conn.execute(
                "SELECT status,detail FROM jobs WHERE observation_id=?", (row["id"],)
            ).fetchone()
            value["matching"] = {"status": job["status"], "detail": job["detail"]} if job else None
            value["pairs"] = [
                format_pair(req, conn, r)
                for r in conn.execute(
                    "SELECT * FROM connections WHERE a=? OR b=?", (row["id"], row["id"])
                )
                if pair_visible(req, conn, r)
            ]
            value["assembly"] = visible_assembly(
                req,
                conn,
                conn.execute("SELECT * FROM assemblies WHERE id=?", (row["id"],)).fetchone(),
            )
            evidence = json.loads(row["evidence_json"])
            value["visual_evidence"] = evidence_summary(evidence)
        return value

    def evidence_summary(ev):
        checks = ev.get("checks") or []
        selected = ev.get("selected_frame", 0)
        r = checks[selected] if selected < len(checks) else {}
        pose = r.get("pose") or {}
        # Expose measured coordinates and summary diagnostics only; never internal asset paths.
        metrics = {k: pose[k] for k in ("x", "y", "z", "heading", "uncertainty_m") if k in pose}
        return {
            "result": ev.get("cv_status"),
            "frame": selected,
            "pose": metrics or None,
            "matched_references": len(r.get("matches") or []),
        }

    def visible_assembly(req, conn, record, verified_only=False):
        if not record:
            return None
        inputs = json.loads(record["inputs_json"])
        for oid in {item[0] for item in inputs}:
            row = observation(conn, oid)
            if (verified_only and row["status"] != "verified") or not visible(req, row):
                return None
        result = json.loads(record["results_json"])
        for i, part in enumerate(result["components"]):
            if "mosaic" in part["artifacts"]:
                part["artifacts"]["mosaic"] = f"/api/assemblies/{record['id']}/{i}/mosaic"
        return {"id": record["id"], "inputs": inputs, **result}

    def pair_visible(req, conn, row):
        return all(visible(req, observation(conn, key)) for key in {row["a"], row["b"]})

    def format_pair(req, conn, row):
        return {
            "id": row["id"],
            "left": row["a"],
            "right": row["b"],
            "kind": row["kind"],
            "left_frame": row["frame_a"],
            "right_frame": row["frame_b"],
            "metrics": json.loads(row["metrics_json"]),
            "artifacts": {
                k: f"/api/pairs/{row['id']}/{k}" for k in json.loads(row["artifacts_json"])
            },
        }

    @app.get("/api/health")
    def health(request: Request):
        with store.db() as conn:
            conn.execute("SELECT 1").fetchone()
        status = {"ready": True}
        if pages.enabled(request):
            status.update(pages_protocol=1, public_enrollment=True)
        if not request.state.member:
            return status
        return {
            **status,
            "anchors": len(anchors),
            "vision": "opencv",
            "site": "rnimu-campus-xz-v1",
        }

    @app.get("/api/me")
    def whoami(request: Request):
        return {"role": request.state.member["role"], "auth_mode": "pages" if request.state.pages else "invite"}

    @app.get("/atlas")
    @app.get("/atlas/")
    def participant_atlas():
        return FileResponse(BASE / "static" / "participant-atlas.html", media_type="text/html")

    @app.get("/api/leaderboard")
    def ranking(request: Request):
        return leaderboard(store, request.state.member["id"])

    @app.put("/api/profile")
    async def profile(request: Request):
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            fail(415, "Отправьте псевдоним в формате JSON.")
        body = bytearray()
        async for part in request.stream():
            body.extend(part)
            if len(body) > 1024:
                fail(413, "Сократите псевдоним.")
        try:
            value = json.loads(body)
        except (UnicodeDecodeError, ValueError) as error:
            raise HTTPException(422, "Введите псевдоним.") from error
        if not isinstance(value, dict) or set(value) != {"nickname"}:
            fail(422, "Укажите только поле nickname.")
        try:
            name = await run_in_threadpool(save_nickname, store, request.state.member["id"], value["nickname"])
        except NicknameTaken as error:
            raise HTTPException(409, str(error)) from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        return {"nickname": name}

    @app.delete("/api/profile")
    def hide_profile(request: Request):
        with store.db() as conn:
            conn.execute("DELETE FROM ranking_profiles WHERE member_id=?", (request.state.member["id"],))
        return {"nickname": None}

    @app.post("/api/profile/device-code")
    def device_code(request: Request):
        if not limits.allow("device:" + request.state.member["id"], 30):
            fail(429, "Слишком много запросов. Попробуйте позже.")
        result = issue_device_code(store, request.state.member["id"])
        if not result:
            fail(403, "Сначала укажите псевдоним для профиля.")
        return result

    @app.get("/moderate")
    def moderation(request: Request):
        if not is_curator(request):
            fail(403, "Требуется приглашение куратора.")
        return FileResponse(BASE / "moderate.html", media_type="text/html")

    @app.get("/api/map")
    def campus():
        return site.get_map()

    @app.get("/api/landmarks")
    def landmarks():
        return FileResponse(BASE / "geo" / "landmarks.json", media_type="application/json")

    @app.get("/api/coverage")
    def coverage(request: Request, level: str = "outside"):
        selected = level_of(level)
        with store.db() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT id,level,x,z,target_x,target_z,camera_y,target_y,status,verified_level,verified_x,verified_z,verified_target_x,verified_target_z,contributor_hash,family,quality,sha256,phash FROM observations"
                )
            ]
        result = site.coverage(selected, rows)
        stats = {
            k: 0 for k in ("total", "verified", "review", "unverified", "duplicate", "rejected")
        }
        for row in rows:
            if (row["verified_level"] if row["status"] == "verified" else row["level"]) == selected:
                stats["total"] += 1
                stats[row["status"]] += 1
        result.setdefault("level", selected)
        result.setdefault("counts", stats)
        if request.state.pages and not request.state.member:
            return pages_gateway.public_coverage(result)
        return result

    @app.get("/api/submissions")
    def submissions(
        request: Request,
        level: str | None = None,
        mine: bool = False,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ):
        terms = ["1"]
        params = []
        if level:
            terms.append("COALESCE(verified_level,level)=?")
            params.append(level_of(level))
        if status:
            if status not in ("verified", "rejected", "review", "duplicate", "unverified"):
                fail(422, "Неизвестный статус.")
            terms.append("status=?")
            params.append(status)
        if mine:
            terms.append("contributor_hash=?")
            params.append(request.state.participant)
        elif not is_curator(request):
            terms.append("(status='verified' OR contributor_hash=?)")
            params.append(request.state.participant)
        where = " WHERE " + " AND ".join(terms)
        with store.db() as conn:
            total = conn.execute("SELECT COUNT(*) FROM observations" + where, params).fetchone()[0]
            rows = conn.execute(
                "SELECT * FROM observations" + where + " ORDER BY created_at DESC LIMIT ? OFFSET ?",
                [*params, max(1, min(100, limit)), max(0, offset)],
            )
            return {"total": total, "items": [format_obs(request, r) for r in rows]}

    @app.post("/api/submissions", status_code=201)
    async def submit(request: Request, background: BackgroundTasks):
        participant = request.state.participant
        peer = request.client.host if request.client else "unknown"
        if not limits.allow("user:" + participant, 60) or not limits.allow(
            "peer:" + store.mac(peer), 720
        ):
            fail(429, "Лимит загрузок за час исчерпан. Попробуйте позже.")
        async with slots:
            async with request.form(max_files=1, max_fields=12, max_part_size=8192) as form:
                claim = get_claim(form, site)
                if str(form.get("consent", "")).lower() not in ("true", "1", "yes", "on"):
                    fail(
                        422,
                        "Подтвердите право передать файл и согласие с публикацией его проверенного превью.",
                    )
                upload = form.get("file")
                if not isinstance(upload, UploadFile):
                    fail(422, "Добавьте фото или видео.")
                if upload.size is not None and not 0 < upload.size <= MAX_FILE:
                    fail(413, "Выберите непустой файл размером до 48 МиБ.")
                stage = Path(tempfile.mkdtemp(dir=store.staging))
                try:
                    path = stage / "original"
                    with path.open("wb") as out:
                        while block := await upload.read(1024 * 1024):
                            out.write(block)
                    if path.stat().st_size > MAX_FILE:
                        fail(413, "Максимальный размер — 48 МиБ.")
                    try:
                        oid = await run_in_threadpool(pipe.ingest, stage, claim, participant, model_consent=True)
                    except MediaError as e:
                        fail(422, str(e))
                finally:
                    if stage.exists():
                        await run_in_threadpool(shutil.rmtree, stage, True)
        background.add_task(pipe.process_pending)
        with store.db() as conn:
            return format_obs(request, observation(conn, oid), True, conn)

    @app.get("/api/submissions/{oid}")
    def detail(oid: str, request: Request):
        with store.db() as conn:
            row = observation(conn, oid)
            if not visible(request, row):
                fail(404, "Заявка не найдена.")
            return format_obs(request, row, True, conn)

    @app.get("/api/submissions/{oid}/preview")
    def preview(oid: str, request: Request):
        with store.db() as conn:
            row = observation(conn, oid)
            if not visible(request, row):
                fail(404, "Заявка не найдена.")
        return FileResponse(
            store.media / row["id"] / row["representative"], media_type="image/jpeg"
        )

    @app.post("/api/submissions/{oid}/review")
    async def review(oid: str, request: Request):
        if not is_curator(request):
            fail(403, "Требуется ключ куратора.")
        data = await request.json()
        if not isinstance(data, dict):
            fail(422, "Требуется объект решения.")
        action = data.get("action")
        reason = data.get("reason")
        if (
            action not in ("verify", "reject")
            or not isinstance(reason, str)
            or not 1 <= len(reason.strip()) <= 500
        ):
            fail(422, "Укажите действие и причину до 500 символов.")
        with store.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = observation(conn, oid)
            if "revision" in data and row["revision"] != data["revision"]:
                fail(409, "Заявка уже изменена. Обновите её перед повторной проверкой.")
            if (
                action == "verify"
                and conn.execute(
                    "SELECT 1 FROM events WHERE observation_id=? AND action='duplicate'", (oid,)
                ).fetchone()
            ):
                fail(409, "Повторный кадр не является независимым источником.")
            if action == "verify":
                fields = {
                    k: row[k]
                    for k in ("level", "x", "z", "target_x", "target_z", "accuracy", "source")
                }
                fields.update(
                    {k: data[k] for k in ("level", "x", "z", "target_x", "target_z") if k in data}
                )
                corrected = get_claim(fields, site)
                coords = [corrected[k] for k in ("level", "x", "z", "target_x", "target_z")]
                clash = conn.execute(
                    "SELECT id FROM observations WHERE family=? AND status='verified' AND id!=?",
                    (row["family"], oid),
                ).fetchone()
                if clash:
                    fail(409, "Для этого изображения уже подтверждена другая запись.")
                status = "verified"
            else:
                coords = [None] * 5
                status = "rejected"
            conn.execute(
                "UPDATE observations SET status=?,reason=?,verified_level=?,verified_x=?,verified_z=?,verified_target_x=?,verified_target_z=?,revision=revision+1 WHERE id=?",
                [status, reason.strip(), *coords, oid],
            )
            record_event(
                conn,
                oid,
                "curator",
                action,
                {"reason": reason.strip(), "placement": coords, "revision": row["revision"] + 1},
            )
            return format_obs(request, observation(conn, oid), True, conn)

    @app.get("/api/pairs/{edge}/{artifact}")
    def artifact(edge: str, artifact: str, request: Request):
        with store.db() as conn:
            row = conn.execute("SELECT * FROM connections WHERE id=?", (edge,)).fetchone()
            if not row or not pair_visible(request, conn, row):
                fail(404, "Результат не найден.")
            names = json.loads(row["artifacts_json"])
            if artifact not in names:
                fail(404, "Результат не найден.")
            path = store.edges / row["id"] / Path(names[artifact]).name
            return FileResponse(
                path,
                media_type="image/jpeg" if path.suffix == ".jpg" else "application/octet-stream",
                filename=path.name if path.suffix == ".ply" else None,
            )

    @app.get("/api/assemblies/{ident}/{component}/mosaic")
    def mosaic(ident: str, component: int, request: Request):
        with store.db() as conn:
            record = conn.execute("SELECT * FROM assemblies WHERE id=?", (ident,)).fetchone()
            if not visible_assembly(request, conn, record):
                fail(404, "Мозаика не найдена.")
            parts = json.loads(record["results_json"])["components"]
            if not 0 <= component < len(parts) or "mosaic" not in parts[component]["artifacts"]:
                fail(404, "Мозаика не найдена.")
            filename = Path(parts[component]["artifacts"]["mosaic"]).name
            return FileResponse(
                store.edges / ("assembly-" + record["id"]) / filename, media_type="image/jpeg"
            )

    @app.get("/api/export")
    def export(request: Request):
        with store.db() as conn:
            rows = list(
                conn.execute(
                    "SELECT * FROM observations WHERE status='verified' ORDER BY created_at"
                )
            )
            edges = conn.execute(
                "SELECT e.* FROM connections e JOIN observations a ON a.id=e.a JOIN observations b ON b.id=e.b WHERE a.status='verified' AND b.status='verified' AND e.kind IN ('planar','sparse_3d') ORDER BY e.created_at"
            )
            return {
                "reference": "rnimu-campus-xz-v1",
                "units": "m",
                "observations": [format_obs(request, r) for r in rows],
                "connections": [format_pair(request, conn, r) for r in edges],
                "assemblies": [
                    g
                    for r in conn.execute("SELECT * FROM assemblies")
                    if (g := visible_assembly(request, conn, r, True))
                ],
            }

    app.mount("/static", StaticFiles(directory=BASE / "static"), name="assets")
    app.mount("/", StaticFiles(directory=BASE / "static", html=True), name="static")
    return app
