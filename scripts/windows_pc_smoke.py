"""Exercise a disposable public Windows release after CI installs the local-only tunnel fixture."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from zipfile import ZIP_STORED, ZipFile

import httpx

REPO = Path(__file__).resolve().parents[1]
FAKE_ORIGIN = "https://atlas-ci-fixture.trycloudflare.com"


def ready(session, process):
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Launcher exited before readiness with code {process.returncode}.")
        if session.is_file():
            current = json.loads(session.read_bytes())
            if current.get("origin") == FAKE_ORIGIN and current.get("localPort"):
                return current
        time.sleep(.25)
    raise TimeoutError("The Windows launcher did not open a local API.")


def exercise(kit, work):
    tunnel = kit / "runtime/cloudflared.exe"
    version = subprocess.run([str(tunnel), "--version"], capture_output=True, check=True, timeout=10)
    if version.stdout.strip() != b"atlas-offline-ci-fixture-v1":
        raise SystemExit("This check requires the offline CI tunnel fixture. The launcher was not started.")
    # Import the *installed* service. The checkout only provides synthetic fixtures.
    sys.path[:0] = [str(kit / "server/service"), str(kit / "server/scripts"),
                    str(REPO / "scripts"), str(REPO / "service/tests")]
    from access import SESSION_COOKIE, issue
    from reconstruction.hourly import export_full
    from store import Store
    from test_restore_legacy_atlas import fixture
    from test_service import photograph

    archive, _ = fixture(work)
    owner = work / "Комплект владельца"
    owner.mkdir()
    for name in ("Start-Atlas.cmd", "Stop-Atlas.cmd", "install-and-start.ps1", "stop-installed.ps1"):
        shutil.copy2(REPO / "deploy/windows-owner" / name, owner / name)
    archive = Path(shutil.move(str(archive), str(owner / "private-inputs.zip")))
    # This bundle is consumed locally and is never uploaded as an Actions artifact.
    program = owner / "program.zip"
    with ZipFile(program, "w", compression=ZIP_STORED) as package:
        for path in sorted(kit.rglob("*")):
            if path.is_file():
                package.write(path, path.relative_to(kit))
    with program.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    scene = Path(shutil.copy2(kit / "server/model/rnimu.forma", owner / "campus.forma"))
    model_digest = hashlib.sha256(scene.read_bytes()).hexdigest()
    (owner / "kit.json").write_text(json.dumps({
        "runtimeSHA256": digest, "snapshotSHA256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "modelSHA256": model_digest}), encoding="utf-8")
    scratch = work / "Локальный профиль Windows"
    scratch.mkdir()
    home = scratch / "PirogovCraft/AtlasServer"
    session = home / "state/session.json"
    log = work / "disposable-launcher.log"
    env = {**os.environ, "LOCALAPPDATA": str(scratch),
           "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
           "ALL_PROXY": "http://127.0.0.1:1", "NO_PROXY": "127.0.0.1,localhost"}
    start = ["cmd.exe", "/d", "/c", "Start-Atlas.cmd"]
    stop = ["cmd.exe", "/d", "/c", "Stop-Atlas.cmd"]
    for name in ("ffmpeg", "ffprobe"):
        subprocess.run([str(kit / f"runtime/ffmpeg/bin/{name}.exe"), "-version"],
                       check=True, stdout=subprocess.DEVNULL, timeout=20)
    glb = work / "synthetic-run-campus.glb"
    export_full(kit / "server/model/rnimu.forma", kit / "runtime/forma/package/bin/forma.mjs", glb)
    with glb.open("rb") as output:
        assert output.read(4) == b"glTF"
    token = preview = receipt = None
    for attempt in range(2):
        with log.open("ab") as console:
            proc = subprocess.Popen(start, cwd=owner, env=env, stdin=subprocess.DEVNULL,
                                    stdout=console, stderr=subprocess.STDOUT)
        try:
            current = ready(session, proc)
            installed = home / "app" / (digest[:10] + "-" + model_digest[:10]) / "server/model/rnimu.forma"
            assert hashlib.sha256(installed.read_bytes()).hexdigest() == model_digest
            second = subprocess.run(start, cwd=kit, env=env, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=45)
            assert second.returncode == 0 and json.loads(session.read_bytes()) == current
            with httpx.Client(base_url=f"http://127.0.0.1:{current['localPort']}",
                              trust_env=False, timeout=40) as client:
                health = client.get("/api/health", headers={"Origin": "https://betalayer.github.io"})
                assert health.json().get("public_enrollment") is True and health.json().get("pages_protocol") == 1
                assert health.headers["access-control-allow-origin"] == "https://betalayer.github.io"
                assert client.get("/api/me").status_code == 401
                if attempt == 0:
                    store = Store(home / "data")
                    with store.db() as db:
                        assert db.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 1
                        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
                    invite = issue(store, "Local test participant")
                    login = client.post("/join", data={"code": invite["token"]})
                    assert login.status_code == 303 and "Secure" in login.headers["set-cookie"]
                    # TLS terminates at the tunnel. Use the secure cookie on this private loopback test.
                    token = login.cookies[SESSION_COOKIE]
                    client.headers["Cookie"] = f"{SESSION_COOKIE}={token}"
                    assert client.get("/api/submissions?mine=true").json()["total"] == 0
                    response = client.post("/api/submissions", files={"file": ("generated.jpg", photograph(19), "image/jpeg")},
                                           data={"level": "2", "x": "120", "z": "4", "target_x": "120",
                                                 "target_z": "10.9", "consent": "true"})
                    assert response.status_code == 201, response.text[:250]
                    receipt = response.json()["id"]
                    preview = response.json()["preview_url"]
                else:
                    client.headers["Cookie"] = f"{SESSION_COOKIE}={token}"
                    mine = client.get("/api/submissions?mine=true").json()
                    assert [s["id"] for s in mine["items"]] == [receipt]
                saved = client.get(preview)
                assert saved.status_code == 200 and saved.content.startswith(b"\xff\xd8")
            subprocess.run(stop, cwd=owner, env=env, stdin=subprocess.DEVNULL, check=True, timeout=40)
            assert proc.wait(timeout=40) == 0
            assert not session.exists()
        except BaseException:
            if proc.poll() is None:
                subprocess.run(stop, cwd=owner, env=env, stdin=subprocess.DEVNULL, timeout=40)
            for diagnostic in (log, home / "state/api.log"):
                if diagnostic.is_file():
                    # This temporary profile contains only locally generated participants and images.
                    print(diagnostic.read_bytes()[-4000:].decode("utf-8", "replace"), flush=True)
            raise

    # Run the installed gateway with Telegram's key replaced only inside the isolated unit test.
    case = "test_pages_gateway.PagesGatewayTest.test_upload_mine_preview_ranking_logout_and_restart"
    tests = unittest.defaultTestLoader.loadTestsFromName(case)
    assert unittest.TextTestRunner(verbosity=2).run(tests).wasSuccessful()


if __name__ == "__main__":
    if sys.platform != "win32" or len(sys.argv) != 2:
        raise SystemExit("Run on Windows with a disposable public kit whose cloudflared.exe is the CI fixture.")
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(sys.argv[1]).resolve(), Path(tmp))
    print("PASS: Windows launch/stop, synthetic snapshot restore, signed Telegram fixture and photo persistence.")
