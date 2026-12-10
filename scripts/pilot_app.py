"""Run one atlas process and its hourly reconstruction task."""

import asyncio
from contextlib import asynccontextmanager, suppress
import logging
import os
from pathlib import Path
import signal
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))

from app import create_app as create_atlas
from telegram_auth import TelegramLogin

LOG = logging.getLogger("uvicorn.error")


async def build_once():
    command = [
        sys.executable, "-X", "utf8", str(Path(__file__).resolve()),
        "--data", os.environ["RNIMU_DATA"], "--scene", str(ROOT / "model/rnimu.forma"),
        "--forma", os.environ.get("RNIMU_FORMA", str(ROOT / "forma/forma")),
    ]
    process = await asyncio.create_subprocess_exec(*command, cwd=ROOT / "service", start_new_session=os.name != "nt")
    try:
        # Keep a slow export from overlapping the next hourly run.
        async with asyncio.timeout(55 * 60):
            if await process.wait():
                LOG.error("Hourly reconstruction failed; the next hourly run will retry")
    finally:
        if process.returncode is None and os.name == "nt":
            # Include the Forma/Node child so a stopped PC server leaves no exporter.
            taskkill = Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"
            killer = await asyncio.create_subprocess_exec(
                str(taskkill), "/PID", str(process.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
            await process.wait()
        elif process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(process.wait(), 5)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.wait()


async def hourly():
    clock = asyncio.get_running_loop()
    while True:
        started = clock.time()
        try:
            await build_once()
        except (OSError, TimeoutError):
            LOG.exception("Hourly reconstruction could not complete")
        await asyncio.sleep(max(0, 3600 - (clock.time() - started)))


def create_app():
    canonical = None
    if os.environ.get("CODESPACES") == "true" or os.environ.get("RNIMU_PUBLIC_ENROLLMENT") == "1":
        value = TelegramLogin.public_origin(os.environ.get("RNIMU_PUBLIC_ORIGIN", ""))
        if not value:
            raise RuntimeError("RNIMU_PUBLIC_ORIGIN должен содержать публичный HTTPS-адрес API")
        canonical = urlsplit(value)
        forbidden = ("chatgpt.site", "chatgpt.com", "openai.com")
        if any(canonical.hostname == name or canonical.hostname.endswith("." + name) for name in forbidden):
            raise RuntimeError("Укажите независимый домен API")

    app = create_atlas()
    existing_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(instance):
        async with existing_lifespan(instance):
            task = asyncio.create_task(hourly())
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app.router.lifespan_context = lifespan
    if canonical is None:
        return app

    # TLS terminates at the configured public proxy. Never derive return URLs
    # or HTTPS cookie settings from a client-supplied forwarding header.
    authority = canonical.netloc.encode("ascii")

    async def from_proxy(scope, receive, send):
        if scope["type"] == "http":
            headers = [(key, value) for key, value in scope["headers"] if key.lower() != b"host"]
            scope = {**scope, "scheme": "https", "server": (canonical.hostname, canonical.port or 443),
                     "headers": [*headers, (b"host", authority)]}
        await app(scope, receive, send)

    return from_proxy


if __name__ == "__main__":
    from reconstruction.hourly import main

    main()
