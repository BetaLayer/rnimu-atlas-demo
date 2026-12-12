"""Run a local HTTPS browser test with the real Pages UI and standalone upload service.

Install service/requirements-test.txt, the Python playwright package, Chromium, FFmpeg and OpenSSL.
Run python scripts/browser_public_pages.py (optionally set CHROMIUM or PAGES_ROOT).
Only the two deployment hostnames and Telegram's identity provider are simulated.
All credentials, publications and files exist only in the temporary test directory.
"""
import base64
import hashlib
import json
import mimetypes
import multiprocessing
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode, urlsplit
from zipfile import ZipFile

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa
from PIL import Image
from playwright.sync_api import expect, sync_playwright

from activate_backend import ASSETS, render

REPO = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get("PAGES_ROOT", REPO)).resolve()
PAGES_HOST = "betalayer.github.io"
API_HOST = "independent-atlas.example.test"
API = "https://" + API_HOST
PROVIDER = "oauth.telegram.org"
BOT_ID = "9124928572"
PREFIX = "/rnimu-atlas-demo/"
HOME = f"https://{PAGES_HOST}{PREFIX}"


def run_backend(directory, port, ed_public, jwks):
    # Replace only the *public* signing keys in this isolated child process.
    import uvicorn
    sys.path.insert(0, str(REPO / "service"))
    import telegram_mini
    import telegram_auth
    from app import create_app

    def offline_dns(host, *args, **kwargs):
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"Unexpected backend DNS request: {host}")
        return getaddrinfo(host, *args, **kwargs)

    getaddrinfo = socket.getaddrinfo
    socket.getaddrinfo = offline_dns
    telegram_mini.TELEGRAM_KEY = ed25519.Ed25519PublicKey.from_public_bytes(ed_public)
    telegram_auth.TelegramSigningKeys.fetch_data = lambda self: jwks
    os.environ.update(RNIMU_TELEGRAM_CLIENT_ID=BOT_ID, RNIMU_PUBLIC_ORIGIN=API,
                      RNIMU_PUBLIC_ENROLLMENT="1", RNIMU_COOKIE_SECURE="1")
    app = create_app(root=directory / "store", anchors=[])
    uvicorn.run(app, host="127.0.0.1", port=port, ssl_certfile=str(directory / "cert.pem"),
                ssl_keyfile=str(directory / "key.pem"), access_log=False, log_level="error")


@contextmanager
def isolated_origins(ed_public, jwks):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = urlsplit(self.path).path
            if self.headers.get("Host") != PAGES_HOST or not path.startswith(PREFIX):
                self.send_error(404)
                return
            rel = path[len(PREFIX):] or "index.html"
            base = published if rel in (*ASSETS, "backend-config.json") else ROOT
            target = (base / rel).resolve()
            if not target.is_relative_to(base) or not target.is_file():
                self.send_error(404)
                return
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(str(target))[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    with tempfile.TemporaryDirectory() as location:
        directory = Path(location)
        published = directory / "pages"
        published.mkdir()
        shutil.copyfile(ROOT / "index.html", published / "index.html")
        render(REPO, published, API)
        cert, key = directory / "cert.pem", directory / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", str(key), "-out", str(cert), "-days", "1",
                        "-subj", "/CN=RNIMU browser test", "-addext",
                        f"subjectAltName=DNS:{PAGES_HOST},DNS:{API_HOST}"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pub = subprocess.check_output(["openssl", "x509", "-in", str(cert), "-pubkey", "-noout"])
        der = subprocess.check_output(["openssl", "pkey", "-pubin", "-outform", "DER"], input=pub)
        pin = base64.b64encode(hashlib.sha256(der).digest()).decode()
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            api_port = reserve.getsockname()[1]
        process = None

        def stop():
            if process and process.is_alive():
                process.terminate()
                process.join(12)
                if process.is_alive():
                    process.kill()
                    process.join(5)

        def restart():
            nonlocal process
            stop()
            process = multiprocessing.get_context("spawn").Process(
                target=run_backend, args=(directory, api_port, ed_public, jwks))
            process.start()
            for attempt in range(250):
                if not process.is_alive():
                    raise RuntimeError(f"Backend exited: {process.exitcode}")
                try:
                    with socket.create_connection(("127.0.0.1", api_port), timeout=.2):
                        return
                except OSError:
                    time.sleep(.1)
            raise RuntimeError("Backend startup timed out")

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(cert, key)
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                restart()
                yield server.server_port, api_port, pin, restart
            finally:
                stop()
                server.shutdown()


def image_file(seed):
    out = BytesIO()
    image = Image.new("RGB", (480, 360))
    image.putdata([((x * seed) % 256, (y + seed) % 256, (x * y) % 256)
                   for y in range(360) for x in range(480)])
    image.save(out, format="JPEG")
    return {"name": "campus-test.jpg", "mimeType": "image/jpeg", "buffer": out.getvalue()}


def mini_launch(private, user_id):
    values = {"user": json.dumps({"id": user_id}), "auth_date": str(int(time.time())),
              "query_id": secrets.token_hex(12)}
    signed = BOT_ID + ":WebAppData\n" + "\n".join(f"{key}={values[key]}" for key in sorted(values))
    values["signature"] = base64.urlsafe_b64encode(private.sign(signed.encode())).decode().rstrip("=")
    return urlencode({"tgWebAppData": urlencode(values)})


def provider_token(key, user_id, options):
    now = int(time.time())
    assert str(options["client_id"]) == BOT_ID and options["nonce"]
    return jwt.encode({"iss": "https://" + PROVIDER, "aud": BOT_ID, "sub": str(user_id),
                       "id": user_id, "iat": now, "exp": now + 120, "nonce": options["nonce"]},
                      key, algorithm="RS256", headers={"kid": "browser-test"})


def check_guest(page, width):
    page.wait_for_function("window.campusMap")
    if width < 600:
        page.click("#mobile-search")
    page.fill("#search-input", "4008")
    page.locator(".search-hit").first.click()
    expect(page.locator("#current-floor")).to_have_text("Этаж 4")
    page.locator('[data-mode="plan"]').click()
    expect(page.locator('[data-draft]')).to_have_count(0)
    page.locator('[data-add]:visible').first.click()
    expect(page.locator("#flow-title")).to_have_text("Где вы стояли?")
    page.click("#flow-close")
    page.click("#recommend")
    page.click("#rec-use")
    expect(page.locator("#flow-signin")).to_be_visible()
    expect(page.locator("#flow-offline")).to_be_hidden()
    expect(page.locator("#flow-card")).not_to_contain_text("черновик")
    page.click("#flow-close")
    # The explicit device-only URL still works without sending an upload.
    page.goto(HOME + "?view=draft")
    expect(page.locator("#flow-title")).to_have_text("Где вы стояли?")
    page.evaluate("""() => {
        for (const x of [59, 57]) document.dispatchEvent(
          new CustomEvent('campus-pick', {detail:{x, y:16, z:9}}));
    }""")
    photo = image_file(width)
    page.locator("#flow-file").set_input_files(photo)
    # Guests may keep their work without contacting the upload API.
    with page.expect_download() as download:
        page.locator("#flow-save").click()
    with ZipFile(download.value.path()) as archive:
        pose = json.loads(archive.read("pose.json"))
        assert pose["level"] == "4"
        assert set(pose["camera"]) == set(pose["target"]) == {"x", "y", "z"}
        assert archive.read(pose["file"]) == photo["buffer"]
    return photo


def upload_signed_in(page, photo, width):
    page.click("#rank-profile-action")
    nickname = f"QA {width} {secrets.token_hex(3)}"
    page.fill("#rank-name", nickname)
    page.locator("#rank-form button[type=submit]").click()
    expect(page.locator("#rank-identity")).to_have_text(nickname)
    page.click("#rank-close")
    page.click("#recommend")
    page.click("#rec-use")
    expect(page.locator("#flow-offline")).to_be_hidden()
    expect(page.locator("#flow-save")).to_have_text("Отправить в атлас")
    page.locator("#flow-file").set_input_files(photo)
    expect(page.locator("#flow-save")).to_be_disabled()
    page.locator("#share-consent").check()
    with page.expect_response(lambda r: urlsplit(r.url).path == "/api/submissions" and r.request.method == "POST") as received:
        page.click("#flow-save")
    response = received.value
    assert response.status == 201, (response.status, response.text()[:200])
    saved = response.json()
    assert saved["id"] and saved["status"]
    page.click("#open-ranking")
    page.locator("#my-submissions summary").click()
    expect(page.locator("#my-list").locator(":scope > *").first).to_be_visible()
    return saved["id"], nickname


def check_persistence(page, submission_id, nickname):
    page.goto(HOME + "?view=profile")
    expect(page.locator("#rank-identity")).to_have_text(nickname)
    expect(page.locator("#rank-score")).to_contain_text("Очки · 0")
    result = page.evaluate("""async id => {
      const me = await AtlasSession.fetch('/api/me');
      const list = await (await AtlasSession.fetch('/api/submissions?mine=true')).json();
      const preview = await AtlasSession.fetch('/api/submissions/'+id+'/preview');
      const image = new Uint8Array(await preview.arrayBuffer());
      return [me.status,list.items.map(item => item.id),preview.status,
              preview.headers.get('content-type'),Array.from(image.slice(0,2))];
    }""", submission_id)
    assert result == [200, [submission_id], 200, "image/jpeg", [255, 216]], result
    page.click("#rank-logout")
    expect(page.locator("#rank-signin")).to_be_visible()
    anonymous = page.evaluate("""async id => [ (await AtlasSession.fetch('/api/me')).status,
      (await AtlasSession.fetch('/api/submissions/'+id+'/preview')).status ]""", submission_id)
    assert anonymous[0] == 401 and anonymous[1] in (401, 403, 404), anonymous


def run_ui(browser, width, private, signing_key, restart, other_submission=None):
    with browser.new_context(viewport={"width": width, "height": 860}, is_mobile=width < 600,
                             has_touch=width < 600, accept_downloads=True, service_workers="block") as ctx:
        unexpected, requests, errors = [], [], []
        user_id = 100000 + width
        ctx.expose_binding("qaTelegramToken", lambda source, opts: provider_token(signing_key, user_id, opts))

        def allow(route):
            request = route.request
            url = urlsplit(request.url)
            if url.scheme in ("blob", "data"):
                route.continue_()
            elif url.scheme == "https" and url.hostname in (PAGES_HOST, API_HOST):
                requests.append((url.hostname, request.method, url.path))
                route.continue_()
            elif url.scheme == "https" and url.hostname == PROVIDER and url.path == "/js/telegram-login.js":
                route.fulfill(content_type="text/javascript", body="""
                  window.Telegram={Login:{auth:(opts,callback) =>
                    window.qaTelegramToken(opts).then(id_token=>callback({id_token}))}};
                """)
            else:
                unexpected.append((url.hostname, url.path))
                route.abort()

        ctx.route("**/*", allow)
        page = ctx.new_page()
        page.set_default_timeout(18000)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(HOME)
        photo = check_guest(page, width)
        assert not any(path == "/api/submissions" and method == "POST" for _, method, path in requests)
        page.goto(HOME + "?view=profile" + ("#" + mini_launch(private, user_id) if width < 600 else ""))
        expect(page.locator("#ranking-dialog")).to_be_visible()
        page.click("#rank-signin")
        if width >= 600:
            page.get_by_role("button", name="Войти через Архо").click()
            page.get_by_role("button", name="Продолжить в Telegram").click()
        expect(page.locator("#ranking-member")).to_be_visible()
        assert urlsplit(page.url).hostname == PAGES_HOST and not urlsplit(page.url).fragment
        if other_submission:
            other = page.evaluate("""async id => [
              (await AtlasSession.fetch('/api/submissions/'+id)).status,
              (await AtlasSession.fetch('/api/submissions/'+id+'/preview')).status]""", other_submission)
            assert other == [404, 404], other
        saved, nickname = upload_signed_in(page, photo, width)
        restart()
        check_persistence(page, saved, nickname)
        required = {"/api/pages/miniapp"} if width < 600 else {
            "/auth/telegram/callback", "/pages/finish", "/api/pages/exchange"}
        assert required <= {path for host, _, path in requests if host == API_HOST}, requests
        assert not errors, errors
        assert not unexpected, unexpected
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        print(f"PASS {width}px {'Mini App' if width < 600 else 'OIDC + PKCE'} / upload / restart / logout", flush=True)
        return saved


if __name__ == "__main__":
    private = ed25519.Ed25519PrivateKey.generate()
    ed_public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key()))
    public.update(kid="browser-test", alg="RS256", use="sig")
    with isolated_origins(ed_public, {"keys": [public]}) as (pages, api, pin, restart), sync_playwright() as pw:
        rules = f"MAP {PAGES_HOST} 127.0.0.1:{pages}, MAP {API_HOST} 127.0.0.1:{api}, MAP * ~NOTFOUND"
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM"), args=[
            "--no-proxy-server", "--host-resolver-rules=" + rules, "--ignore-certificate-errors-spki-list=" + pin,
            "--disable-background-networking", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            desktop_submission = run_ui(browser, 1280, private, signing_key, restart)
            run_ui(browser, 390, private, signing_key, restart, other_submission=desktop_submission)
        finally:
            browser.close()
