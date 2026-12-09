"""Publish or remove the link from GitHub Pages to this Codespace's invited group."""

import argparse
from html import escape
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, build_opener

REPOSITORY = "https://github.com/BetaLayer/rnimu-atlas-demo.git"
START = "<!-- start:rnimu-invited-group -->"
END = "<!-- end:rnimu-invited-group -->"
OPTIONAL_SLOT = "<!-- optional:rnimu-invited-group -->"
LEGACY_FOOTER = "Демоверсия · Поэтажный план РНИМУ"
CARD = '<p id="flow-sub"></p>'


def patch_page(page, origin=None):
    if page.count(START) != page.count(END):
        raise ValueError("Разметка ссылки повреждена.")
    page = re.sub(re.escape(START) + ".*?" + re.escape(END), "", page, flags=re.S)
    if origin is None:
        return page
    if not re.fullmatch(r"https://[a-z0-9][a-z0-9-]*-3000\.app\.github\.dev", origin):
        raise ValueError("Ожидался адрес порта 3000 в GitHub Codespaces.")
    link = f'<a href="{escape(origin)}/atlas" target="_blank" rel="noopener noreferrer">Войти в закрытую группу</a>'
    if OPTIONAL_SLOT in page:
        if page.count(OPTIONAL_SLOT) != 1:
            raise ValueError("На карте должна быть одна дополнительная ссылка группы.")
        return page.replace(OPTIONAL_SLOT, OPTIONAL_SLOT + START + link + END)
    for marker, prefix in ((LEGACY_FOOTER, " · "), (CARD, "")):
        if page.count(marker) != 1:
            raise ValueError("Не удалось определить место ссылки в демоверсии.")
        page = page.replace(marker, marker + START + prefix + link + END)
    return page


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def verify_group(origin):
    opener = build_opener(NoRedirects())
    try:
        opener.open(origin + "/api/me", timeout=12).close()
    except HTTPError as exc:
        if exc.code != 401 or "персональному приглашению" not in json.load(exc).get("detail", ""):
            raise RuntimeError("Внешний запрос не получил ответ закрытого атласа.") from exc
    else:
        raise RuntimeError("API доступен без приглашения.")
    with opener.open(origin + "/join", timeout=12) as result:
        if "Введите код приглашения" not in result.read(50000).decode():
            raise RuntimeError("Страница приглашения недоступна снаружи.")


def git(*args, cwd=None):
    subprocess.run(["git", *args], cwd=cwd, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--remove", action="store_true", help="Убрать дополнительную ссылку на закрытую группу")
    args = parser.parse_args()
    origin = None
    if not args.remove:
        name = os.environ.get("CODESPACE_NAME", "")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name):
            parser.error("Выполните команду в Codespace проекта.")
        origin = f"https://{name}-3000.app.github.dev"
        verify_group(origin)
    with tempfile.TemporaryDirectory() as work:
        git("clone", "--quiet", "--depth=1", "--single-branch", "--branch", "gh-pages", REPOSITORY, work)
        path = Path(work) / "index.html"
        previous = path.read_text(encoding="utf-8")
        page = patch_page(previous, origin)
        if page == previous:
            print("GitHub Pages уже содержит выбранную версию.")
            return
        path.write_text(page, encoding="utf-8")
        git("add", "index.html", cwd=work)
        git("commit", "-m", "Update the invited group link on the atlas", cwd=work)
        git("push", "origin", "HEAD:gh-pages", cwd=work)
    print("Ссылка обновлена. GitHub Pages применит изменение после публикации.")


if __name__ == "__main__":
    main()
