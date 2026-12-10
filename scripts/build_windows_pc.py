"""Rebuild the Windows x64 participant ZIP on Linux with Python 3.12+ and Git."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import tarfile
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zipfile import ZipFile

import package_windows_pc as pack


LOCK = pack.REPO / "deploy/windows-pc/runtime-lock"
CLOUDFLARED_URL = (
    "https://github.com/cloudflare/cloudflared/releases/download/"
    "2026.12.0/cloudflared-windows-amd64.exe"
)
FORMA_NPM_URL = "https://registry.npmjs.org/forma-3d/-/forma-3d-0.4.5.tgz"
FORMA_NPM_INTEGRITY = (
    "K4qMpTNS9VO/uPjDF1jLlk/D22ru4sFW1v0Jpt5Zx3dLZ8TxLXSEtuqwOz7OWpZ67fKGBkjBdXXNDKC2BlyjIw=="
)


def download(request):
    url, path, algorithm, expected = request
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers={"User-Agent": "rnimu-atlas-release/1"}), timeout=120) as source:
                with path.open("wb") as dest:
                    shutil.copyfileobj(source, dest, length=1024 * 1024)
            break
        except (URLError, TimeoutError, ConnectionError) as exc:
            permanent = isinstance(exc, HTTPError) and exc.code not in {429, 500, 502, 503, 504}
            if permanent or attempt == 2:
                raise
            time.sleep(2 ** attempt)
    with path.open("rb") as data:
        checksum = hashlib.file_digest(data, algorithm).hexdigest()
    if checksum != expected:
        raise ValueError(f"Invalid upstream digest for {path.name}")


def install_member(root, allowed, name, source):
    if name not in allowed:
        return
    # Only exact file paths from the independently pinned inventory are accepted.
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as dest:
        shutil.copyfileobj(source, dest, length=1024 * 1024)


def install_tar(path, root, allowed, prefix=""):
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            name = prefix + member.name
            if member.isfile() and name in allowed:
                with archive.extractfile(member) as source:
                    install_member(root, allowed, name, source)


def install_zip(path, root, allowed):
    with ZipFile(path) as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue
            if path.suffix == ".whl":
                name = "python/Lib/site-packages/" + member.filename
            else:
                _, _, relative = member.filename.partition("/")
                if path.name == "ffmpeg.zip":
                    name = "ffmpeg/" + relative
                else:
                    relative = "LICENSE-Node.txt" if relative == "LICENSE" else relative
                    name = "forma/" + relative
            if name in allowed:
                with archive.open(member) as source:
                    install_member(root, allowed, name, source)


def build(output, revision):
    inventory = LOCK / "files.sha256"
    data = inventory.read_bytes()
    if hashlib.sha256(data).hexdigest() != pack.RUNTIME_INVENTORY_DIGEST:
        raise ValueError("Windows file inventory has changed")
    allowed = {line.split("  ", 1)[1].removeprefix("runtime/") for line in data.decode().splitlines()}
    distributions = json.loads((LOCK / "DISTRIBUTIONS.json").read_bytes())
    with tempfile.TemporaryDirectory(prefix="rnimu-windows-build-") as temp:
        work = Path(temp)
        runtime = work / "runtime"
        runtime.mkdir()
        requests = []
        for item in distributions:
            filename = item["archive"]
            if filename == "forma-0.4.5-source.tar.gz":
                # The repository includes the corresponding source for its shipped GPL binary.
                source = pack.REPO / "forma" / filename
                with source.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]:
                        raise ValueError("Unexpected Forma source archive")
                (runtime / "forma").mkdir()
                shutil.copyfile(source, runtime / "forma" / filename)
            else:
                requests.append((item["url"], work / filename, "sha256", item["sha256"]))
        requests.extend((
            (CLOUDFLARED_URL, runtime / "cloudflared.exe", "sha256", pack.CLOUDFLARED_DIGEST),
            (FORMA_NPM_URL, work / "forma.tgz", "sha512", base64.b64decode(FORMA_NPM_INTEGRITY).hex()),
        ))
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(download, requests))
        install_tar(work / "python.tar.gz", runtime, allowed)
        install_tar(work / "forma.tgz", runtime, allowed, prefix="forma/")
        for path in [work / "node.zip", work / "ffmpeg.zip", *sorted(work.glob("*.whl"))]:
            install_zip(path, runtime, allowed)
        for filename in ("DISTRIBUTIONS.json", "THIRD-PARTY.txt"):
            shutil.copyfile(LOCK / filename, runtime / filename)
        # Verifies every output file while writing the deterministic release archive.
        return pack.build(runtime, inventory, output, revision)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="Path for the participant ZIP")
    parser.add_argument("--source-ref", default="HEAD", help="Committed revision for the atlas source")
    args = parser.parse_args()
    print(build(args.output, args.source_ref))
