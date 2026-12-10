"""Connect the public GitHub Pages atlas to an independently hosted participant API."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

ROOT = Path(__file__).resolve().parents[1]
PAGES_ORIGIN = "https://betalayer.github.io"
REPOSITORY = "https://github.com/BetaLayer/rnimu-atlas-demo.git"
TEMPLATE_ORIGIN = "https://atlas-backend.invalid"
DENIED_DOMAINS = ("chatgpt.site", "chatgpt.com", "chatgpt-team.site", "openai.com", "oaiusercontent.com")
ASSETS = ("index.html", "atlas-profile.js", "atlas-session.js", "auth/start.html", "auth/callback.html")
GROUP_SLOT = "<!-- optional:rnimu-invited-group -->"
GROUP_START = "<!-- start:rnimu-invited-group -->"
GROUP_END = "<!-- end:rnimu-invited-group -->"


def canonical_origin(value):
    parsed = urlsplit(value)
    hostname = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment
            or not re.fullmatch(r"[a-z0-9.-]+", hostname) or hostname.endswith(".")
            or "." not in hostname or hostname.startswith(".") or ".." in hostname
            or any(hostname == d or hostname.endswith("." + d) for d in DENIED_DOMAINS)):
        raise ValueError("Укажите независимый HTTPS-адрес API без пути или параметров.")
    port = parsed.port
    return "https://" + hostname + (f":{port}" if port and port != 443 else "")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def verify_backend(origin):
    client = build_opener(NoRedirect())
    def check(method, path, status, headers=None):
        opts = {"Accept":"application/json", "User-Agent":"RNIMU-Atlas-Deployment", **(headers or {})}
        try:
            resp = client.open(Request(origin + path, headers=opts, method=method), timeout=20)
        except HTTPError as exc:
            resp = exc
        with closing(resp):
            if resp.status != status:
                raise ValueError(f"{path.split('?')[0]}: HTTP {resp.status}; ожидался {status}.")
            return resp.headers, resp.read(64 * 1024)
    cross = {"Origin": PAGES_ORIGIN}
    headers, payload = check("GET", "/api/health", 200, cross)
    health = json.loads(payload)
    if not (headers.get("Access-Control-Allow-Origin") == PAGES_ORIGIN
            and health.get("ready") is True and health.get("public_enrollment") is True
            and health.get("pages_protocol") == 1):
        raise ValueError("Сервер пока не подтвердил готовность открытого атласа.")
    for path in ("/api/pages/exchange", "/api/pages/miniapp", "/api/submissions"):
        headers, _ = check("OPTIONS", path, 204, {**cross, "Access-Control-Request-Method":"POST",
                                                    "Access-Control-Request-Headers":"authorization,content-type"})
        if headers.get("Access-Control-Allow-Origin") != PAGES_ORIGIN or "POST" not in headers.get("Access-Control-Allow-Methods", ""):
            raise ValueError(f"{path} недоступен для запросов с GitHub Pages.")
    headers, _ = check("GET", "/api/me", 401, cross)
    if headers.get("Access-Control-Allow-Origin") != PAGES_ORIGIN:
        raise ValueError("Невозможно проверить доступ к профилю с GitHub Pages.")
    query = urlencode({"state": secrets.token_urlsafe(32), "challenge": secrets.token_urlsafe(32)})
    headers, _ = check("GET", "/pages/connect?" + query, 303)
    if headers.get("Location") != "/join?next=pages":
        raise ValueError("Новый сервер не вернул страницу входа для этой карты.")


def render(source, dest, origin):
    before = (dest / "index.html").read_text()
    groups = re.findall(re.escape(GROUP_START) + ".*?" + re.escape(GROUP_END), before, flags=re.S)
    if len(groups) > 1 or before.count(GROUP_START) != len(groups) or before.count(GROUP_END) != len(groups):
        raise ValueError("В опубликованной карте повреждена разметка закрытой группы.")
    for asset in ASSETS:
        path = dest / asset
        path.parent.mkdir(parents=True, exist_ok=True)
        if asset.startswith("auth/"):
            html = (source / asset).read_text()
            if html.count(TEMPLATE_ORIGIN) != 1:
                raise ValueError(f"Не найден шаблон политики доступа в {asset}.")
            path.write_text(html.replace(TEMPLATE_ORIGIN, origin))
        elif asset == "index.html" and groups:
            html = (source / asset).read_text()
            if html.count(GROUP_SLOT) != 1:
                raise ValueError("Не удалось сохранить ссылку закрытого пилота.")
            path.write_text(html.replace(GROUP_SLOT, GROUP_SLOT + groups[0]))
        else:
            shutil.copyfile(source / asset, path)
    (dest / "backend-config.json").write_text(json.dumps({"apiOrigin": origin}, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", nargs="?", help="Публичный HTTPS-адрес вашего API")
    parser.add_argument("--check-only", action="store_true", help="Проверить API без публикации")
    args = parser.parse_args()
    default = None
    if os.getenv("CODESPACE_NAME"):
        domain = os.getenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "app.github.dev")
        default = f"https://{os.environ['CODESPACE_NAME']}-3000.{domain}"
    if not args.origin and not default:
        parser.error("Нужен адрес вашего API.")
    try:
        origin = canonical_origin(args.origin or default)
        verify_backend(origin)
        print("Независимый API готов:", origin, flush=True)
        if args.check_only:
            return
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            subprocess.run(["git","clone","--quiet","--depth=1","--single-branch","--branch","gh-pages",REPOSITORY,work],check=True)
            render(ROOT, folder, origin)
            subprocess.run(["git","add","--",*ASSETS,"backend-config.json"],cwd=work,check=True)
            diff = subprocess.run(["git","diff","--cached","--quiet"],cwd=work)
            if diff.returncode == 0:
                print("Уже подключено.")
                return
            if diff.returncode != 1:
                diff.check_returncode()
            subprocess.run(["git","commit","-qm","Connect the independently hosted participant service"],cwd=work,check=True)
            subprocess.run(["git","push","origin","HEAD:gh-pages"],cwd=work,check=True)
        print("Подключение отправлено на GitHub Pages.")
    except (OSError, ValueError, URLError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Подключение не завершилось: {exc}\n")


if __name__ == "__main__":
    main()
