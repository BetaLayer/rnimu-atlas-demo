"""One private atlas process with an hourly build for as long as its Codespace is running."""

import asyncio
from contextlib import asynccontextmanager, suppress
import logging
import os
from pathlib import Path
import signal
import sys
from urllib.parse import urlsplit

from app import create_app as create_atlas

ROOT = Path(__file__).resolve().parents[1]
LOG = logging.getLogger("uvicorn.error")


async def build_once():
    command = [
        sys.executable, "-m", "reconstruction.hourly",
        "--data", os.environ["RNIMU_DATA"], "--scene", str(ROOT / "model/rnimu.forma"),
        "--forma", str(ROOT / "forma/forma"),
    ]
    process = await asyncio.create_subprocess_exec(*command, cwd=ROOT / "service", start_new_session=True)
    try:
        # Keep a slow export from overlapping the next hourly run.
        async with asyncio.timeout(55 * 60):
            if await process.wait():
                LOG.error("Hourly reconstruction failed; the next hourly run will retry")
    finally:
        if process.returncode is None:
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
    if os.environ.get("CODESPACES") != "true":
        return app

    # Codespaces terminates TLS and can replace Host on the loopback connection.
    # Only the canonical origin determined by the launcher supplies scheme/authority.
    origin = urlsplit(os.environ["RNIMU_PUBLIC_ORIGIN"])
    authority = origin.netloc.encode("ascii")

    async def from_codespace(scope, receive, send):
        if scope["type"] == "http":
            headers = [(key, value) for key, value in scope["headers"] if key.lower() != b"host"]
            scope = {**scope, "scheme": "https", "server": (origin.hostname, 443),
                     "headers": [*headers, (b"host", authority)]}
        await app(scope, receive, send)

    return from_codespace
