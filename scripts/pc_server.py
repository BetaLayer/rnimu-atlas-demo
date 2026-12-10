"""Serve the atlas on the PC's loopback address behind the owner's HTTPS tunnel."""

import argparse
import asyncio
import base64
from contextlib import suppress
import os
from pathlib import Path
import socket
import sys

ROOT = Path(__file__).resolve().parents[1]
# The Windows embeddable interpreter deliberately ignores PYTHONPATH.
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "service")]

import uvicorn
from pilot_app import create_app


def receive_listener(port):
    encoded = sys.stdin.buffer.readline(4097)
    if not encoded.endswith(b"\n") or len(encoded) > 4096:
        raise ValueError("Missing loopback socket")
    listener = socket.fromshare(base64.b64decode(encoded.rstrip(b"\r\n"), validate=True))
    if (listener.family != socket.AF_INET or listener.type != socket.SOCK_STREAM
            or listener.getsockname() != ("127.0.0.1", port)):
        listener.close()
        raise ValueError("Expected the loopback TCP socket reserved by the launcher")
    return listener


async def serve(port, stop_file, listener):
    app = create_app()
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, proxy_headers=False, access_log=False,
        workers=1, lifespan="on",
    ))

    async def watch_stop_file():
        while not stop_file.exists():
            await asyncio.sleep(0.25)
        server.should_exit = True

    watch = asyncio.create_task(watch_stop_file()) if stop_file else None
    try:
        await server.serve(sockets=[listener] if listener else None)
    finally:
        if watch:
            watch.cancel()
            with suppress(asyncio.CancelledError):
                await watch
    return 0 if server.started else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--stop-file", type=Path)
    parser.add_argument("--shared-socket", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port")
    if args.shared_socket and os.name != "nt":
        parser.error("Socket sharing is supported on Windows")
    if args.stop_file and args.stop_file.exists():
        parser.error("A fresh stop file path is required")
    data = os.environ.get("RNIMU_DATA", "")
    if not data or not Path(data).is_absolute():
        parser.error("An absolute private RNIMU_DATA directory is required")
    if not os.environ.get("RNIMU_PUBLIC_ORIGIN") or os.getenv("RNIMU_PUBLIC_ENROLLMENT") != "1":
        parser.error("Set the public HTTPS origin and enrollment mode")
    os.environ["RNIMU_PROJECT_ROOT"] = str(ROOT)
    os.environ["RNIMU_COOKIE_SECURE"] = "1"
    os.environ.setdefault("RNIMU_TELEGRAM_CLIENT_ID", "9124928572")
    listener = receive_listener(args.port) if args.shared_socket else None
    try:
        return asyncio.run(serve(args.port, args.stop_file, listener))
    finally:
        if listener is not None:
            listener.close()


if __name__ == "__main__":
    raise SystemExit(main())
