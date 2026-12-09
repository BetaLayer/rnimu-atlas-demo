"""Browser regression for public entry points, offline drafts and the Telegram bridge.

Run from the checkout with a Playwright Chromium installation, or set CHROMIUM
to a local Chromium executable. This test handles no live accounts or uploads.
"""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
from threading import Thread
from zipfile import ZipFile

from PIL import Image
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SERVICE = "https://rnimu-photo-atlas-421.afootpause3.chatgpt.site/atlas"


class StaticPage(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


def check_page(browser, url, width):
    mobile = width < 650
    with browser.new_context(viewport={"width": width, "height": 850}, is_mobile=mobile,
                             has_touch=mobile, accept_downloads=True) as context:
        page = context.new_page()
        errors = []
        network = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda request: network.append(request.url))
        # An inert target records navigation. The production participant site is never contacted.
        context.route(SERVICE + "*", lambda route: route.fulfill(content_type="text/html", body="<main>Atlas</main>"))
        page.goto(url)
        page.wait_for_function("window.campusMap")
        expect(page.locator('[data-service="upload"]:visible')).to_have_count(1)
        expect(page.locator('[data-service="profile"]')).to_be_visible()
        if mobile:
            page.click("#mobile-search")
        page.fill("#search-input", "4008")
        page.locator(".search-hit").first.click()
        expect(page.locator("#current-floor")).to_have_text("Этаж 4")
        page.locator('[data-mode="plan"]').click()
        page.get_by_role("button", name="Черновик без сети").click()
        expect(page.locator("#flow-title")).to_have_text("Где вы стояли?")
        page.click("#flow-close")
        page.click("#recommend")
        page.click("#rec-use")
        expect(page.locator("#flow-title")).to_have_text("Черновик снимка")
        image = BytesIO()
        Image.new("RGB", (11, 11), "#315746").save(image, "JPEG")
        page.locator("#flow-file").set_input_files({"name": "test.jpg", "mimeType": "image/jpeg", "buffer": image.getvalue()})
        with page.expect_download() as result:
            page.click("#flow-save")
        with ZipFile(result.value.path()) as archive:
            pose = json.loads(archive.read("pose.json"))
            assert pose["level"] == "4"
            assert set(pose["target"]) == set(pose["camera"]) == {"x", "y", "z"}
            assert archive.read(pose["file"]) == image.getvalue()
        assert not any(req.startswith("https://") for req in network)
        for view in ("profile", "upload"):
            page.locator(f'[data-service="{view}"]:visible').click()
            expect(page).to_have_url(f"{SERVICE}?view={view}")
            page.go_back()
            page.wait_for_function("window.campusMap")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors, errors


def check_telegram(browser, url):
    with browser.new_context() as context:
        context.add_init_script("""window.sentEvents=[];
        window.TelegramWebviewProxy={postEvent:(type,data)=>window.sentEvents.push({type,data:JSON.parse(data)})};""")
        page = context.new_page()
        page.goto(url + "#tgWebAppVersion=8.5&tgWebAppData=local-fixture")
        page.wait_for_function("window.campusMap")
        page.locator('[data-service="upload"]:visible').click()
        event = page.evaluate("window.sentEvents.find(e=>e.type==='web_app_open_link')")
        assert event == {"type": "web_app_open_link", "data": {"url": SERVICE + "?view=upload"}}


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(StaticPage, directory=str(ROOT))) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            local = f"http://127.0.0.1:{server.server_port}/"
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM"),
                    args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
                check_page(browser, local, width=1280)
                check_page(browser, local, width=375)
                check_telegram(browser, local)
                browser.close()
            print("Passed public desktop, mobile, offline draft and Telegram checks")
        finally:
            server.shutdown()
