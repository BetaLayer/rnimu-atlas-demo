"""Run the temporary atlas on its owner's PC. Only the tunnel can reach the API."""
import argparse
import base64
import ctypes
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import socket
import subprocess
import sys
from threading import Thread
import time
from urllib.error import URLError
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request
import uuid

KIT = Path(__file__).resolve().parent
PAGES = "https://betalayer.github.io"
ORIGIN = re.compile(r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.trycloudflare\.com")
INSTANCE = re.compile(r"[0-9a-f]{32}")


class StartupError(Exception):
    pass


class StopRequested(Exception):
    pass


class SessionLock:
    def __init__(self, state):
        self.file = (state / "server.lock").open("a+b")
        if self.file.seek(0, os.SEEK_END) == 0:
            self.file.write(b"0")
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            self.acquired = False
        else:
            self.acquired = True

    def close(self):
        self.file.close()  # The kernel releases the lock, also on abnormal exit.


class ChildJob:
    """A closed console on Windows stops both the tunnel and the API's descendants."""
    def __init__(self):
        self.handle = None
        if os.name != "nt":
            return
        from ctypes import wintypes

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("per_process", ctypes.c_int64), ("per_job", ctypes.c_int64),
                ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t),
                ("max_working_set", ctypes.c_size_t), ("active_processes", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                ("scheduling", wintypes.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("basic", BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
                ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
            ]

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        api.CreateJobObjectW.restype = wintypes.HANDLE
        api.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        api.SetInformationJobObject.restype = wintypes.BOOL
        api.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        api.AssignProcessToJobObject.restype = wintypes.BOOL
        api.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.api = api
        self.handle = api.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not api.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            code = ctypes.get_last_error()
            self.close()
            raise ctypes.WinError(code)

    def spawn(self, args, **options):
        if os.name == "nt":
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        child = subprocess.Popen(args, **options)
        if self.handle and not self.api.AssignProcessToJobObject(self.handle, int(child._handle)):
            error = ctypes.get_last_error()
            child.kill()
            child.wait()
            raise ctypes.WinError(error)
        return child

    def close(self):
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None


def tunnel_log(stream, origins):
    """Quick Tunnel prints its URL as a whitespace-delimited token in a box."""
    found = False
    with stream:
        for line in stream:
            if found:
                continue
            for word in line.decode("utf-8", errors="replace").split():
                if ORIGIN.fullmatch(word):
                    origins.put(word)
                    found = True
                    break


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def health(origin, local=False):
    handlers = [NoRedirect()]
    if local:
        handlers.append(ProxyHandler({}))
    request = Request(origin + "/api/health", headers={"Origin": PAGES})
    try:
        with build_opener(*handlers).open(request, timeout=3) as response:
            result = json.loads(response.read(4096))
            return (isinstance(result, dict) and result.get("ready") is True
                    and result.get("public_enrollment") is True and result.get("pages_protocol") == 1
                    and response.headers.get("Access-Control-Allow-Origin") == PAGES)
    except (URLError, OSError, ValueError):
        return False


def read_session(state):
    try:
        data = json.loads((state / "session.json").read_text(encoding="utf-8"))
        if isinstance(data, dict) and INSTANCE.fullmatch(str(data.get("instance", ""))):
            return data
    except (OSError, ValueError):
        pass
    return {}


def write_session(state, instance, **fields):
    temp = state / (instance + ".tmp")
    temp.write_text(json.dumps({"instance": instance, **fields}), encoding="utf-8")
    temp.replace(state / "session.json")


def stop(state):
    lock = SessionLock(state)
    try:
        if lock.acquired:
            print("Сервер уже остановлен.")
            return
    finally:
        lock.close()
    for _ in range(20):
        instance = read_session(state).get("instance")
        if instance:
            break
        time.sleep(.1)
    else:
        raise StartupError("Сервер ещё запускается. Повторите остановку через секунду.")
    (state / (instance + ".stop")).touch()
    for _ in range(120):
        if read_session(state).get("instance") != instance:
            print("Сервер остановлен. Снимки сохранены на этом компьютере.")
            return
        lock = SessionLock(state)
        try:
            if lock.acquired:
                print("Сервер остановлен.")
                return
        finally:
            lock.close()
        time.sleep(.25)
    raise StartupError("Сервер ещё завершает работу. Оставьте его окно открытым.")


def ensure_running(marker, tunnel, api=None):
    if marker.exists():
        raise StopRequested
    if tunnel.poll() is not None:
        raise StartupError("Туннель завершился. Проверьте интернет и запустите атлас ещё раз.")
    if api is not None and api.poll() is not None:
        raise StartupError("Служба атласа завершилась. Подробности в файле state/api.log.")


def run_server(home, state, instance):
    runtime = KIT / "runtime"
    repo = KIT / "server"
    marker = state / (instance + ".stop")
    config = state / (instance + ".yaml")
    log = state / "api.log"
    origins = Queue()
    job = ChildJob()
    api, tunnel = None, None
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if os.name == "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            addr = f"http://127.0.0.1:{port}"
            print("Получаю временный HTTPS-адрес…", flush=True)
            # An existing cloudflared install may already forward unrelated local services.
            # Start this quick tunnel with its own configuration and provider options.
            config.write_text("{}\n", encoding="ascii")
            tunnel_env = {k: v for k, v in os.environ.items()
                          if not k.upper().startswith(("TUNNEL_", "CLOUDFLARED_", "RNIMU_"))}
            tunnel = job.spawn([str(runtime / "cloudflared.exe"), "tunnel", "--no-autoupdate",
                                "--protocol", "http2", "--url", addr, "--config", str(config)],
                               env=tunnel_env, cwd=state, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL)
            Thread(target=tunnel_log, args=(tunnel.stdout, origins), daemon=True).start()
            deadline = time.monotonic() + 90
            while True:
                ensure_running(marker, tunnel)
                try:
                    origin = origins.get(timeout=.25)
                    break
                except Empty:
                    if time.monotonic() >= deadline:
                        raise StartupError("Не удалось получить адрес Cloudflare. Проверьте доступ к сети.")
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RNIMU_")}
            env.update(RNIMU_PUBLIC_ENROLLMENT="1", RNIMU_PUBLIC_ORIGIN=origin,
                       RNIMU_TELEGRAM_CLIENT_ID="9124928572", RNIMU_COOKIE_SECURE="1",
                       RNIMU_PROJECT_ROOT=str(repo), RNIMU_DATA=str(home / "data"),
                       RNIMU_FORMA=str(runtime / "forma/package/bin/forma.mjs"), PYTHONUTF8="1")
            env["PATH"] = os.pathsep.join([str(runtime / "ffmpeg/bin"), str(runtime / "forma"), env.get("PATH", "")])
            args = [str(runtime / "python/python.exe"), "-X", "utf8", str(repo / "scripts/pc_server.py"),
                    "--port", str(port), "--stop-file", str(marker)]
            if os.name == "nt":
                args.append("--shared-socket")
            else:
                sock.close()
            with log.open("wb") as output:
                api = job.spawn(args, env=env, cwd=repo, stdout=output, stderr=subprocess.STDOUT,
                                stdin=subprocess.PIPE if os.name == "nt" else subprocess.DEVNULL)
            if os.name == "nt":
                with api.stdin:
                    api.stdin.write(base64.b64encode(sock.share(api.pid)) + b"\n")
        deadline = time.monotonic() + 90
        while not health(addr, local=True):
            ensure_running(marker, tunnel, api)
            if time.monotonic() >= deadline:
                raise StartupError(f"Сервер не подтвердил готовность. Журнал: {log}")
            time.sleep(.3)
        write_session(state, instance, origin=origin, localPort=port)
        print(f"Сервер работает на этом компьютере. Данные: {home / 'data'}", flush=True)
        print(f"Временный адрес: {origin}", flush=True)
        print("Оставьте окно открытым. Для остановки нажмите Ctrl+C или откройте Stop-Atlas.cmd.", flush=True)
        # Public DNS/TLS can take longer than local startup. Leave the server running
        # if the owner's ISP cannot reach the public relay.
        next_probe = time.monotonic()
        checked = False
        while True:
            ensure_running(marker, tunnel, api)
            if not checked and time.monotonic() >= next_probe:
                if health(origin):
                    print("Внешний HTTPS-доступ подтверждён.", flush=True)
                    checked = True
                else:
                    print("Внешний адрес пока не подтвердил доступность. Повторю проверку через минуту.", flush=True)
                    next_probe = time.monotonic() + 60
            time.sleep(.4)
    finally:
        try:
            if tunnel is not None and tunnel.poll() is None:
                tunnel.terminate()
            if api is not None and api.poll() is None:
                marker.touch()
                try:
                    api.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    api.kill()
                    api.wait(timeout=5)
        finally:
            job.close()
            if tunnel is not None:
                try:
                    tunnel.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    tunnel.kill()
                    tunnel.wait()
            marker.unlink(missing_ok=True)
            config.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop"))
    args = parser.parse_args()
    home = Path(os.environ["LOCALAPPDATA"]) / "PirogovCraft/AtlasServer"
    state = home / "state"
    state.mkdir(parents=True, exist_ok=True)
    if args.action == "stop":
        stop(state)
        return
    lock = SessionLock(state)
    try:
        if not lock.acquired:
            origin = read_session(state).get("origin", "")
            print("Сервер уже запущен или запускается.", origin if ORIGIN.fullmatch(str(origin)) else "")
            return
        instance = uuid.uuid4().hex
        write_session(state, instance)
        try:
            run_server(home, state, instance)
        except (KeyboardInterrupt, StopRequested):
            print("Сервер остановлен. Фото остаются на диске.")
        finally:
            (state / "session.json").unlink(missing_ok=True)
    finally:
        lock.close()


if __name__ == "__main__":
    try:
        main()
    except (OSError, StartupError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
