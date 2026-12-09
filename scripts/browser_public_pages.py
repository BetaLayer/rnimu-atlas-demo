"""Check the Pages UI in Chromium with isolated HTTPS origins.

CHROMIUM may point to an installed browser. PAGES_ROOT may point to a gh-pages
checkout. Set ATLAS_TEST_WORKER_URL to a loopback Worker fixture to exercise
the complete login/upload flow with its test-only identity provider. By
default this checks the guest UI and ZIP while the upload service is offline.
The browser is restricted to the local test server; no live accounts or files
are accessed.
"""
import base64
import hashlib
import http.client
import json
import mimetypes
import os
import secrets
import ssl
import subprocess
import tempfile
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from PIL import Image
from playwright.sync_api import expect, sync_playwright

ROOT = Path(os.environ.get("PAGES_ROOT", Path(__file__).resolve().parents[1])).resolve()
PAGES_HOST = "betalayer.github.io"
WORKER_HOST = "rnimu-photo-atlas-421.afootpause3.chatgpt.site"
PREFIX = "/rnimu-atlas-demo/"
HOME = f"https://{PAGES_HOST}{PREFIX}"


@contextmanager
def isolated_origins():
    upstream = urlsplit(os.environ.get("ATLAS_TEST_WORKER_URL", ""))
    if upstream.geturl() and (upstream.hostname != "127.0.0.1" or upstream.scheme != "http" or not upstream.port):
        raise ValueError("The test Worker must listen on HTTP loopback")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def answer(self, code, body=b"", headers=()):
            self.send_response(code)
            for key, value in headers:
                if key.lower() not in {"connection", "content-length", "transfer-encoding"}:
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def dispatch(self):
            host = self.headers["Host"].split(":")[0]
            path = urlsplit(self.path).path
            if host == PAGES_HOST and self.command == "GET" and path.startswith(PREFIX):
                rel = path[len(PREFIX):] or "index.html"
                target = (ROOT / rel).resolve()
                if not target.is_relative_to(ROOT) or not target.is_file():
                    self.answer(404)
                else:
                    self.answer(200, target.read_bytes(), [("Content-Type", mimetypes.guess_type(str(target))[0] or "application/octet-stream")])
                return
            if host != WORKER_HOST:
                self.answer(404)
                return
            if not upstream.geturl():
                self.answer(503, b'{"detail":"Offline test"}', [("Content-Type", "application/json"),
                           ("Access-Control-Allow-Origin", f"https://{PAGES_HOST}")])
                return
            if path == "/signin-with-chatgpt" and self.command == "GET":
                # Stand in only for the platform-owned identity provider. The
                # application still issues and checks its own real PKCE grants.
                target = parse_qs(urlsplit(self.path).query).get("return_to", [""])[0]
                if target != "/pages/finish":
                    self.answer(400)
                    return
                member = secrets.token_hex(12)
                self.answer(302, headers=[("Location", target),
                            ("Set-Cookie", f"qa-id={member}; Secure; HttpOnly; SameSite=Lax; Path=/")])
                return
            connection = http.client.HTTPConnection("127.0.0.1", upstream.port, timeout=15)
            try:
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                headers = {key: value for key, value in self.headers.items()
                           if key.lower() not in {"host", "content-length", "connection"}}
                connection.request(self.command, self.path, body or None, headers)
                response = connection.getresponse()
                self.answer(response.status, response.read(), response.getheaders())
            finally:
                connection.close()

        do_GET = do_POST = do_OPTIONS = do_PUT = do_DELETE = dispatch

    with tempfile.TemporaryDirectory() as directory:
        cert, key = Path(directory) / "cert.pem", Path(directory) / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", str(key), "-out", str(cert), "-days", "1",
                        "-subj", "/CN=RNIMU local browser test", "-addext",
                        f"subjectAltName=DNS:{PAGES_HOST},DNS:{WORKER_HOST}"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pub = subprocess.check_output(["openssl", "x509", "-in", str(cert), "-pubkey", "-noout"])
        der = subprocess.check_output(["openssl", "pkey", "-pubin", "-outform", "DER"], input=pub)
        pin = base64.b64encode(hashlib.sha256(der).digest()).decode()
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(cert, key)
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                yield server.server_port, pin, bool(upstream.geturl())
            finally:
                server.shutdown()


def image_file():
    out = BytesIO()
    image = Image.new("RGB", (320, 240))
    image.putdata([(x % 256, y % 256, (x * y) % 256) for y in range(240) for x in range(320)])
    image.save(out, format="JPEG")
    return {"name": "campus-test.jpg", "mimeType": "image/jpeg", "buffer": out.getvalue()}


def run_ui(browser, width, full):
    with browser.new_context(viewport={"width": width, "height": 860}, is_mobile=width < 600,
                             has_touch=width < 600, accept_downloads=True, service_workers="block") as ctx:
        page = ctx.new_page()
        page.set_default_timeout(12000)
        errors, post_targets = [], []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda req: post_targets.append(req.url) if req.method == "POST" else None)
        page.goto(HOME, wait_until="domcontentloaded")
        page.wait_for_function("window.campusMap")
        if width < 600:
            page.click("#mobile-search")
        page.fill("#search-input", "4008")
        page.locator(".search-hit").first.click()
        expect(page.locator("#current-floor")).to_have_text("Этаж 4")
        page.locator('[data-mode="plan"]').click()
        page.locator('[data-draft]:visible').first.click()
        expect(page.locator("#flow-title")).to_have_text("Где вы стояли?")
        page.click("#flow-close")
        page.click("#recommend")
        page.click("#rec-use")
        photo = image_file()
        page.locator("#flow-file").set_input_files(photo)
        # Guests may keep their work without contacting the upload API.
        with page.expect_download() as download:
            page.locator("#flow-offline:visible, #flow-save:visible:enabled").first.click()
        with ZipFile(download.value.path()) as archive:
            pose = json.loads(archive.read("pose.json"))
            assert pose["level"] == "4"
            assert set(pose["camera"]) == set(pose["target"]) == {"x", "y", "z"}
            assert archive.read(pose["file"]) == photo["buffer"]
        assert all(urlsplit(url).path != "/api/submissions" for url in post_targets)
        if not full:
            page.goto(HOME + "?view=profile")
            expect(page.locator("#ranking-dialog")).to_be_visible()
            assert urlsplit(page.url).hostname == PAGES_HOST
        else:
            exercise_authenticated(page, photo, width)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors, errors
        print(f"PASS {'real Worker' if full else 'offline'} {width}px", flush=True)


def exercise_authenticated(page, photo, width):
    page.goto(HOME + "?view=profile")
    expect(page.locator("#ranking-dialog")).to_be_visible()
    page.click("#rank-signin")
    page.wait_for_url(f"https://{WORKER_HOST}/join?view=pages")
    expect(page.get_by_role("button", name="Войти через Архо")).to_be_visible()
    page.get_by_role("link", name="Войти через ChatGPT").click()
    page.wait_for_url(lambda url: urlsplit(url).hostname == PAGES_HOST and urlsplit(url).path == PREFIX)
    expect(page.locator("#ranking-member")).to_be_visible()
    assert not urlsplit(page.url).fragment
    page.click("#rank-profile-action")
    nickname = f"QA {width} {secrets.token_hex(3)}"
    page.fill("#rank-name", nickname)
    page.locator("#rank-form button[type=submit]").click()
    expect(page.locator("#rank-identity")).to_have_text(nickname)
    page.click("#rank-close")
    page.click("#recommend")
    page.click("#rec-use")
    page.locator("#flow-file").set_input_files(photo)
    page.locator("#share-consent").check()
    with page.expect_response(lambda r: urlsplit(r.url).path == "/api/submissions" and r.request.method == "POST") as received:
        page.click("#flow-save")
    response = received.value
    assert response.status == 201, (response.status, response.text()[:200])
    saved = response.json()
    assert saved["status"] == "queued" and saved["id"]
    assert urlsplit(page.url).hostname == PAGES_HOST
    page.click("#open-ranking")
    page.locator("#my-submissions summary").click()
    expect(page.locator("#my-list")).to_contain_text("очеред", ignore_case=True)
    expect(page.locator("#rank-score")).to_contain_text("0")
    page.click("#rank-logout")
    expect(page.locator("#rank-signin")).to_be_visible()
    assert urlsplit(page.url).hostname == PAGES_HOST
    assert page.evaluate("async () => (await AtlasSession.fetch('/api/me')).status") == 401


def check_telegram(browser):
    # A Telegram client opens a new browser tab. PKCE must be initiated there,
    # and the link sent to the client must carry only the requested action.
    with browser.new_context() as ctx:
        ctx.add_init_script("""
            window.qaLinks=[];
            window.TelegramWebviewProxy={postEvent:(event,data)=>{
                if(event==='web_app_open_link') window.qaLinks.push(JSON.parse(data).url);
            }};
        """)
        page = ctx.new_page()
        page.goto(HOME + "?view=profile#tgWebAppVersion=8.5&tgWebAppData=local-synthetic")
        page.click("#rank-signin")
        expected = HOME + "auth/start.html?view=profile"
        page.wait_for_function("url => window.qaLinks.includes(url)", arg=expected)
        assert page.evaluate("window.qaLinks") == [expected]
        assert urlsplit(page.url).hostname == PAGES_HOST


if __name__ == "__main__":
    with isolated_origins() as (port, pin, full), sync_playwright() as pw:
        rules = f"MAP {PAGES_HOST} 127.0.0.1:{port}, MAP {WORKER_HOST} 127.0.0.1:{port}, MAP * ~NOTFOUND"
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM"), args=[
            "--no-proxy-server", "--host-resolver-rules=" + rules, "--ignore-certificate-errors-spki-list=" + pin,
            "--disable-background-networking", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        try:
            for width in [1280, 390]:
                run_ui(browser, width, full)
            check_telegram(browser)
            print("PASS Telegram browser handoff")
        finally:
            browser.close()
