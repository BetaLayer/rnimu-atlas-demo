"""Private projection of the current immutable release on the participant API."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from access import issue
from app import create_app
from model_view import FRAME
from reconstruction.hourly import load_current
from test_service import photograph


class ModelView(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.app = create_app(self.directory / "service", anchors=[])
        self.member = TestClient(self.app)
        self.guest = TestClient(self.app)
        self.addCleanup(self.member.close)
        self.addCleanup(self.guest.close)
        token = issue(self.app.state.store)["token"]
        self.assertEqual(self.member.post("/join", data={"code": token}, follow_redirects=False).status_code, 303)
        self.version = "a" * 64
        self.manifest = {
            "version": self.version, "created_at": "2026-01-02T03:04:05Z",
            "source_count": 2, "voxel_count": 2, "voxel_m": 0.125,
            "sources": {"private-source-id": 8},
        }
        self.layer = {"schema": 1, "frame": FRAME, "levels": {
            "2": [[20.25, 4.2, 55, 55, 96, 182]],
            "outside": [[11.75, 0.2, 33, 99, 12, 144]]
        }}
        (self.directory / "layer.json").write_text(json.dumps(self.layer))
        (self.directory / "campus.glb").write_bytes(b"glTF fixture")
        gate = patch("model_view.current", return_value=(self.manifest, self.directory))
        self.current = gate.start()
        self.addCleanup(gate.stop)

    def test_guest_and_bad_levels(self):
        for url in ("/api/model", "/api/model?level=2", "/api/model/scene.glb?version=" + self.version):
            self.assertEqual(self.guest.get(url).status_code, 401)
        self.assertEqual(self.member.get("/api/model?level=basement").status_code, 422)
        self.current.assert_not_called()

    def test_floor_projection_and_current_download(self):
        metadata = self.member.get("/api/model").json()
        self.assertEqual(metadata, {"schema": 1, "frame": FRAME, "status": "ready", "version": self.version,
                                    "updated_at": self.manifest["created_at"], "source_count": 2, "voxel_m": 0.125})
        inside = self.member.get("/api/model?level=2")
        self.assertEqual(inside.json(), {**metadata, "level": "2", "voxels": self.layer["levels"]["2"]})
        self.assertEqual(self.member.get("/api/model?level=outside").json()["voxels"], self.layer["levels"]["outside"])
        self.assertEqual(self.member.get("/api/model?level=3").json()["voxels"], [])
        self.assertEqual(inside.headers["cache-control"], "private, no-store")
        self.assertEqual(self.member.get("/api/model?level=2",headers={"If-None-Match":inside.headers["etag"]}).status_code, 304)
        url = "/api/model/scene.glb?version="
        scene = self.member.get(url + self.version)
        self.assertEqual((scene.content, scene.headers["content-type"]), (b"glTF fixture", "model/gltf-binary"))
        self.assertEqual(self.member.get(url + "c"*64).status_code, 404)

        self.current.return_value = None
        expired = self.member.get("/api/model?level=2",headers={"If-None-Match":inside.headers["etag"]})
        self.assertEqual((expired.status_code, expired.json()["status"], expired.json()["voxels"]), (200, "baseline", []))
        self.assertIsNone(expired.json()["version"])
        self.assertEqual(self.member.get(url+self.version,headers={"If-None-Match":scene.headers["etag"]}).status_code, 404)

    def test_malformed_voxels_are_never_returned(self):
        self.layer["levels"]["2"] = [["private-source-id",0,0,0,0,0]]
        (self.directory / "layer.json").write_text(json.dumps(self.layer))
        reply = self.member.get("/api/model?level=2")
        self.assertEqual(reply.status_code, 503)
        self.assertNotIn("private-source-id", reply.text)

    def test_api_consent_and_real_source_gate(self):
        store = self.app.state.store
        self.current.side_effect = load_current
        self.assertEqual(self.member.get("/api/model?level=2").json()["status"], "baseline")
        form = {"level":"2", "x":"120", "z":"4", "target_x":"120", "target_z":"10.9"}
        files = {"file": ("sample.jpg", photograph(16), "image/jpeg")}
        self.assertEqual(self.member.post("/api/submissions",data=form,files=files).status_code, 422)
        receipt = self.member.post("/api/submissions",data={**form,"consent":"true"},files=files)
        self.assertEqual(receipt.status_code, 201, receipt.text)
        oid = receipt.json()["id"]
        curator = TestClient(self.app)
        self.addCleanup(curator.close)
        token = issue(store, role="curator")["token"]
        curator.post("/join",data={"code":token},follow_redirects=False)
        url = f"/api/submissions/{oid}/review"
        verified = curator.post(url, json={"action":"verify","reason":"Проверка положения на плане"})
        self.assertEqual(verified.status_code, 200, verified.text)
        with store.db() as conn:
            event = conn.execute("SELECT data FROM events WHERE observation_id=? AND action='model_consent'",(oid,)).fetchone()
            self.assertIs(json.loads(event["data"])["granted"], True)
        root = store.root / "model"
        release = root / "releases" / self.version
        release.mkdir(parents=True)
        (release / "manifest.json").write_text(json.dumps({**self.manifest, "schema":1,
            "source_count":1, "sources":{oid:verified.json()["revision"]}}))
        (release / "layer.json").write_text(json.dumps(self.layer))
        (release / "campus.glb").write_bytes(b"glTF fixture")
        (root / "current.json").write_text(json.dumps({"schema":1,"version":self.version}))
        first = self.member.get("/api/model?level=2")
        self.assertEqual(first.json()["status"], "ready")
        self.assertTrue(first.json()["voxels"])
        rejected = curator.post(url,json={"action":"reject","reason":"Отзыв ошибочной привязки"})
        self.assertEqual(rejected.status_code, 200, rejected.text)
        previous = self.member.get("/api/model?level=2", headers={"If-None-Match":first.headers["etag"]})
        self.assertEqual((previous.status_code, previous.json()["status"], previous.json()["voxels"]),
                         (200, "baseline", []))
        self.assertEqual(self.member.get("/api/model/scene.glb?version=" + self.version).status_code, 404)
