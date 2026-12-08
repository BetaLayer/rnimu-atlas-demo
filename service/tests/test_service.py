"""Integration and privacy regression checks with temporary storage and real OpenCV/FFmpeg."""

from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
import subprocess

from fastapi.testclient import TestClient
import numpy as np
from PIL import Image, ImageDraw

from access import issue, redeem, resolve, revoke, SESSION_COOKIE
from app import create_app
from media import MAX_FILE
from store import Store
from pipeline import cv_claim


def photograph(seed=0, box=None):
    rng = np.random.default_rng(seed)
    im = Image.new("RGB", (800, 480), "#dbdfc8")
    draw = ImageDraw.Draw(im)
    for i in range(680):
        x, y = rng.integers([0, 0], [790, 470])
        color = tuple(int(x) for x in rng.integers(10, 205, size=3))
        draw.rectangle((int(x), int(y), int(x) + 9 + i % 9, int(y) + 8 + i % 6), fill=color)
    if box:
        im = im.crop(box)
    out = io.BytesIO()
    exif = Image.Exif()
    exif[270] = "private EXIF annotation"
    im.save(out, "JPEG", quality=95, exif=exif)
    return out.getvalue()


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = create_app(self.temp.name, anchors=[])
        self.store = self.app.state.store
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def enroll(self, c=None, role="member", member=None):
        c = c or self.client
        invite = issue(self.store, "Проверка", member_id=member, role=role)
        result = c.post("/join", data={"code": invite["token"]}, follow_redirects=False)
        self.assertEqual(result.status_code, 303, result.text)
        self.assertIn("HttpOnly", result.headers["set-cookie"])
        return invite

    def send(self, data=None, body=None, c=None):
        fields = {
            "level": "2",
            "x": "120",
            "z": "4",
            "target_x": "120",
            "target_z": "10.9",
            "accuracy": "1.4",
            "source": "Галерея",
            "consent": "true",
        }
        if data:
            fields.update(data)
        return (c or self.client).post(
            "/api/submissions",
            data=fields,
            files={
                "file": (
                    "кадр.jpg",
                    photograph() if body is None else body,
                    "application/octet-stream",
                )
            },
        )

    def test_scene_height_bounds_audit_duplicates_and_independent_geometry(self):
        self.enroll(role="curator")
        img = photograph(17)
        for field in ("camera_y", "target_y"):
            for invalid in (" ", "", "nan", "inf", "-10.01", "80.01", "семь"):
                with self.subTest(field=field, value=invalid):
                    self.assertEqual(self.send({field: invalid}, img).status_code, 422)
        shot = self.send({"camera_y": "-10", "target_y": "80"}, img).json()
        path = "/api/submissions/" + shot["id"]
        self.assertEqual(shot["status"], "unverified")
        self.assertIsNone(shot["visual_evidence"]["pose"])
        self.assertEqual(cv_claim(shot), cv_claim({**shot, "camera_y": 80, "target_y": -10}))
        self.assertTrue({"camera_y", "target_y", "y"}.isdisjoint(cv_claim(shot)))
        self.assertEqual((shot["camera_y"], shot["target_y"]), (-10, 80))
        self.assertEqual(self.client.get("/api/submissions?mine=true").json()["items"][0]["target_y"], 80)
        detail = self.client.get(path).json()
        claim = next(event["data"] for event in detail["events"] if event["action"] == "claim")
        self.assertEqual((claim["camera_y"], claim["target_y"]), (-10, 80))
        self.assertEqual(self.client.get("/api/coverage?level=2").json()["counts"]["verified"], 0)
        duplicate = self.send({"camera_y": "2.5", "target_y": "38.37"}, img).json()
        self.assertEqual((duplicate["status"], duplicate["camera_y"], duplicate["target_y"]),
                         ("duplicate", 2.5, 38.37))
        reply = self.client.post(path + "/review", json={"action": "verify", "reason": "Положение на плане подтверждено", "x": 120.5})
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual((reply.json()["verified_x"], reply.json()["camera_y"], reply.json()["target_y"]),
                         (120.5, -10.0, 80.0))
        self.assertIsNone(reply.json()["visual_evidence"]["pose"])

    def test_migrate_populated_pre_height_database_and_read_old_claim(self):
        self.enroll()
        old = self.send(body=photograph(5)).json()
        self.assertIsNone(old["camera_y"])
        self.assertIsNone(old["target_y"])
        # Reconstruct the prior schema with a real observation, identity, media and event journal.
        with self.store.db() as conn:
            conn.execute("ALTER TABLE observations DROP COLUMN camera_y")
            conn.execute("ALTER TABLE observations DROP COLUMN target_y")
            conn.execute("UPDATE events SET data=json_remove(data,'$.camera_y','$.target_y') WHERE action='claim'")
        Store(self.temp.name)
        Store(self.temp.name)  # Restart after migration.
        old_detail = self.client.get("/api/submissions/" + old["id"]).json()
        event = next(evt["data"] for evt in old_detail["events"] if evt["action"] == "claim")
        for scope in (old_detail, event):
            self.assertIsNone(scope["camera_y"])
            self.assertIsNone(scope["target_y"])
        newer = self.send({"target_y": "0"}, photograph(19)).json()
        self.assertIsNone(newer["camera_y"])
        self.assertEqual(newer["target_y"], 0.0)
        self.assertEqual(self.client.get("/api/submissions?mine=true").json()["total"], 2)

    def test_guest_and_token_reuse_expiry_revoke(self):
        for path in [
            "/api/map",
            "/api/submissions",
            "/api/coverage",
            "/api/export",
            "/api/docs",
            "/openapi.json",
            "/static/app.js",
            "/api/pairs/abs/mosaic",
        ]:
            self.assertEqual(self.client.get(path, follow_redirects=False).status_code, 401, path)
        self.assertEqual(self.client.get("/", follow_redirects=False).status_code, 303)
        self.assertEqual(self.client.get("/api/health").json(), {"ready": True})
        self.assertEqual(self.client.post("/join", data={"code": "invalid"}).status_code, 403)
        exp = issue(self.store)
        with self.store.db() as conn:
            conn.execute("UPDATE invitations SET expires=0 WHERE id=?", (exp["id"],))
        self.assertFalse(redeem(self.store, exp["token"]))
        inv = self.enroll()
        self.assertIsNone(redeem(self.store, inv["token"]))
        self.assertEqual(self.client.get("/api/map").status_code, 200)
        same = self.client.cookies.get(SESSION_COOKIE)
        self.assertTrue(revoke(self.store, "invite", inv["id"]))
        self.assertIsNone(resolve(self.store, same))
        self.assertEqual(self.client.get("/api/map").status_code, 401)

    def test_atomic_invite_multiple_devices_and_logout(self):
        inv = issue(self.store)
        with ThreadPoolExecutor(max_workers=5) as pool:
            outcomes = list(pool.map(lambda _: redeem(self.store, inv["token"]), range(5)))
        self.assertEqual(sum(v is not None for v in outcomes), 1)
        self.assertNotIn(inv["token"], str(self.store.database.read_bytes()))
        mid = inv["member_id"]
        self.enroll(member=mid)
        token = self.client.cookies.get(SESSION_COOKIE)
        self.assertEqual(resolve(self.store, token)["id"], mid)
        self.assertEqual(self.client.post("/api/logout").status_code, 200)
        self.assertIsNone(resolve(self.store, token))

    def test_validation_and_origin(self):
        self.enroll()
        self.assertEqual(self.send({"x": "NaN"}).status_code, 422)
        self.assertEqual(self.send({"consent": "false"}).status_code, 422)
        self.assertEqual(self.send({"target_x": "120", "target_z": "4"}).status_code, 422)
        self.assertEqual(self.send({"level": "outside"}).status_code, 422)
        self.assertEqual(self.send(body=b"empty image").status_code, 422)
        self.assertEqual(
            self.client.post(
                "/api/submissions", headers={"content-length": str(MAX_FILE + 999999)}
            ).status_code,
            413,
        )
        self.assertEqual(
            self.client.post(
                "/api/logout", headers={"origin": "https://elsewhere.invalid"}
            ).status_code,
            403,
        )
        self.assertEqual(self.client.get("/api/me").json()["role"], "member")
        self.assertEqual(self.client.get("/api/submissions").json()["total"], 0)

    def test_upload_privacy_duplicates_audit_persist_and_export(self):
        first = self.enroll()
        r = self.send()
        self.assertEqual(r.status_code, 201, r.text)
        shot = r.json()
        oid = shot["id"]
        self.assertEqual(shot["status"], "unverified")
        self.assertTrue(shot["is_own"])
        preview = self.client.get(shot["preview_url"])
        self.assertEqual(preview.headers["content-type"], "image/jpeg")
        self.assertFalse(Image.open(io.BytesIO(preview.content)).getexif())
        self.assertEqual(self.client.get("/api/export").json()["observations"], [])
        self.assertEqual(self.client.get("/api/submissions?mine=true").json()["total"], 1)
        visitor = TestClient(self.app)
        self.addCleanup(visitor.close)
        self.enroll(visitor)
        self.assertEqual(visitor.get("/api/submissions/" + oid).status_code, 404)
        self.assertEqual(visitor.get(shot["preview_url"]).status_code, 404)
        self.assertEqual(visitor.get("/api/submissions").json()["total"], 0)
        self.assertEqual(visitor.get("/moderate").status_code, 403)
        self.assertEqual(
            self.client.post(
                "/api/submissions/" + oid + "/review", json={"action": "verify", "reason": "test"}
            ).status_code,
            403,
        )
        other = self.send(c=visitor)
        self.assertEqual(other.json()["status"], "duplicate")
        mod = TestClient(self.app)
        self.addCleanup(mod.close)
        self.enroll(mod, role="curator")
        self.assertEqual(mod.get("/moderate").status_code, 200)
        url = "/api/submissions/" + oid + "/review"
        result = mod.post(
            url,
            json={
                "action": "verify",
                "reason": "Сверено по натурному плану",
                "x": 121.2,
                "revision": 0,
            },
        )
        self.assertEqual(result.status_code, 200, result.text)
        item = result.json()
        self.assertEqual((item["x"], item["verified_x"]), (120, 121.2))
        self.assertEqual([e["action"] for e in item["events"]], ["claim", "unverified", "verify"])
        self.assertEqual(self.client.get("/api/export").json()["observations"][0]["id"], oid)
        for obj in [item, self.client.get("/api/export").json()]:
            self.assertNotIn("contributor_hash", str(obj))
        self.assertEqual(
            mod.post(
                url, json={"action": "reject", "reason": "Версия проверена", "revision": 0}
            ).status_code,
            409,
        )
        du = "/api/submissions/" + other.json()["id"] + "/review"
        self.assertEqual(
            mod.post(du, json={"action": "verify", "reason": "Проверка"}).status_code, 409
        )
        mod.post(du, json={"action": "reject", "reason": "Повтор"})
        self.assertEqual(
            mod.post(du, json={"action": "verify", "reason": "Повтор"}).status_code, 409
        )
        self.assertEqual(self.client.get("/api/coverage?level=2").json()["counts"]["verified"], 1)
        self.assertEqual(
            mod.post(
                url, json={"action": "reject", "reason": "Новое свидетельство", "revision": 1}
            ).status_code,
            200,
        )
        self.assertEqual(visitor.get(shot["preview_url"]).status_code, 404)
        again = Store(self.temp.name)
        self.assertEqual(
            resolve(again, self.client.cookies.get(SESSION_COOKIE))["id"], first["member_id"]
        )
        with again.db() as conn:
            events = conn.execute(
                "SELECT action,data FROM events WHERE observation_id=? ORDER BY sequence", (oid,)
            ).fetchall()
            self.assertEqual([e["action"] for e in events if e["action"] != "model_consent"],
                             ["claim", "unverified", "verify", "reject"])
            self.assertEqual([json.loads(e["data"]) for e in events if e["action"] == "model_consent"],
                             [{"granted": True}])
        self.assertEqual(self.client.get("/api/export").json()["observations"], [])

    def test_planar_graph_and_mosaic(self):
        self.enroll()
        ids = []
        for box in [(0, 0, 585, 450), (90, 12, 685, 460), (170, 5, 765, 450)]:
            r = self.send(body=photograph(77, box))
            self.assertEqual(r.status_code, 201, r.text)
            ids.append(r.json()["id"])
        latest = self.client.get("/api/submissions/" + ids[-1]).json()
        self.assertEqual(latest["matching"]["status"], "done", latest["matching"])
        pairs = [p for p in latest["pairs"] if p["kind"] == "planar"]
        self.assertGreaterEqual(len(pairs), 2, latest["pairs"])
        a = latest["assembly"]
        self.assertIsNotNone(a)
        c = a["components"][0]
        self.assertEqual(c["status"], "cycle_checked", a)
        self.assertEqual(self.client.get(c["artifacts"]["mosaic"]).status_code, 200)
        self.assertEqual(self.client.get(pairs[0]["artifacts"]["mosaic"]).status_code, 200)
        self.assertEqual(self.client.get("/api/export").json()["connections"], [])

    def test_verified_target_is_derived_from_image_and_anchor(self):
        from pipeline import make_placement

        claim = {"x": 120, "z": 4, "level": "2", "target_x": 120, "target_z": 260}
        result = {
            "status": "verified",
            "pose": {"x": 120, "z": 4, "heading": 0},
            "matches": [{"anchor_id": "wall"}],
        }
        refs = [
            {"id": "wall", "quad_xyz": [[143, 14, 11], [98, 14, 11], [98, 8, 11], [143, 8, 11]]}
        ]
        self.assertEqual(make_placement(claim, result, refs), ("2", 120, 4, 120, 11))
        result["pose"]["heading"] = 180
        self.assertEqual(make_placement(claim, result, refs)[3:], (None, None))

    def test_redelivered_stable_submission_and_failed_job_retry(self):
        import uuid

        root = Path(self.temp.name)
        oid = uuid.uuid4().hex
        image = photograph(8)
        claim = {
            "level": "2",
            "x": 120.0,
            "z": 4.0,
            "target_x": 120.0,
            "target_z": 11.0,
            "accuracy": 1.0,
            "source": "same immutable evidence",
        }
        pipeline = self.app.state.pipeline

        def put(n):
            stage = root / ("retry-" + str(n))
            stage.mkdir()
            (stage / "original").write_bytes(image)
            return pipeline.ingest(stage, claim, "private-site-id", observation_id=oid)

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(put, [1, 2])), [oid, oid])
        self.assertEqual(put(3), oid)
        stage = root / "bad-retry"
        stage.mkdir()
        (stage / "original").write_bytes(photograph(9))
        with self.assertRaises(ValueError):
            pipeline.ingest(stage, claim, "private-site-id", observation_id=oid)
        with self.store.db() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 2)
            conn.execute("UPDATE jobs SET status='failed' WHERE observation_id=?", (oid,))
        pipeline.process_observation(oid)
        pipeline.process_observation(oid)
        with self.store.db() as conn:
            self.assertEqual(
                conn.execute("SELECT status FROM jobs WHERE observation_id=?", (oid,)).fetchone()[
                    0
                ],
                "done",
            )

    def test_video_ingest(self):
        self.enroll()
        p = Path(self.temp.name) / "sample.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=240x160:rate=5",
                "-t",
                "2",
                "-an",
                "-c:v",
                "mpeg4",
                "-threads",
                "1",
                str(p),
            ],
            check=True,
        )
        r = self.send(body=p.read_bytes())
        self.assertEqual(r.status_code, 201, r.text)
        d = self.client.get("/api/submissions/" + r.json()["id"]).json()
        self.assertEqual(d["kind"], "video")
        self.assertEqual(len(d["frames"]), 3)
        self.assertEqual(d["matching"]["status"], "done", d["matching"])
        self.assertEqual(self.client.get("/api/submissions").json()["total"], 1)
        self.assertEqual(self.client.get("/api/coverage?level=2").json()["counts"]["verified"], 0)


if __name__ == "__main__":
    unittest.main()
