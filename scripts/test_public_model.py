"""Offline acceptance using fictional public record metadata, synthetic points and real Forma."""
from itertools import product
import json
import os
from pathlib import Path
import tempfile
import unittest

import build_public_model as pub


class PublicModel(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.forma = Path(os.environ.get("TEST_FORMA") or Path(__file__).resolve().parents[1] / "forma/forma")
        self.scene = self.root / "master.forma"
        self.scene.write_text('units("m")\nhall = box(7,7,3)\n')
        (self.root/"ATTRIBUTION.txt").write_text("Baseline credits for the synthetic fixture.")
        self.rows = list(product(range(3), repeat=3))
        self.raw = ("ply\nformat ascii 1.0\nelement vertex 27\nproperty float x\nproperty float y\n"
                    "property float z\nend_header\n" + "".join(f"{x} {y} {z}\n" for x,y,z in self.rows)).encode()

        def controls(ids):
            return [{"vertex":i, "xyz_m":[10+self.rows[i][0], 4+self.rows[i][1], 20+self.rows[i][2]]} for i in ids]

        self.item = {"record":12345, "file":"survey.ply", "level":"2", "reference":"https://example.org/survey",
            "license":"CC-BY-4.0", "sha256":pub.sha(self.raw),
            "survey":{"frame":"campus_xyz_y_up_m", "max_residual_m":0.05, "scale_range_m_per_unit":[0.9,1.1],
                      "ply_sha256":pub.sha(self.raw), "fit":controls([0,2,6,18,26]), "check":controls([13,15])}}
        self.upstream = {"id":12345, "is_published": True, "access":{"files":"public","record":"public","status":"open"},
            "metadata":{"title":"Synthetic survey", "rights":[{"id":"cc-by-4.0"}],
                        "creators":[{"person_or_org":{"name":"Fixture team"}}]},
            "files":{"entries":{"survey.ply":{"key":"survey.ply","size":len(self.raw),"checksum":"sha256:"+pub.sha(self.raw)}}}}
        self.catalog = self.root / "catalog.json"

    def run_catalog(self, sources, name="artifact"):
        self.catalog.write_text(json.dumps({"schema":1,"sources":sources}))

        def fetch_fixture(url, limit):
            api = "https://zenodo.org/api/records/12345"
            self.assertIn(url, [api, api+"/files/survey.ply/content"])
            return json.dumps(self.upstream).encode() if url == api else self.raw
        return pub.build(self.catalog,self.scene,self.forma,self.root/name,fetch_fixture)

    def test_strict_baseline_and_registered_public_points(self):
        empty = self.run_catalog([], "base")
        self.assertEqual((empty["status"],empty["source_count"],empty["voxel_count"]), ("baseline",0,0))
        result = self.run_catalog([self.item])
        self.assertEqual((result["status"],result["source_count"],result["point_count"]), ("ready",1,27))
        out = self.root / "artifact"
        self.assertEqual({p.name for p in out.iterdir()}, {"layer.json","campus.glb","report.json","ATTRIBUTION.txt"})
        cells = json.loads((out/"layer.json").read_bytes())["levels"]["2"]
        self.assertEqual(len(cells), result["voxel_count"])
        self.assertGreater(len(cells), 15)
        self.assertEqual((out/"campus.glb").read_bytes()[:4], b"glTF")
        self.assertNotEqual(result["glb_sha256"], empty["glb_sha256"])
        self.assertEqual(result["version"], self.run_catalog([self.item],"repeat")["version"])
        self.assertIn("Baseline credits", (out/"ATTRIBUTION.txt").read_text())
        self.assertIn("Fixture team", (out/"ATTRIBUTION.txt").read_text())
        self.assertIn("https://creativecommons.org/licenses/by/4.0/", (out/"ATTRIBUTION.txt").read_text())

    def test_bad_held_out_cannot_add_geometry(self):
        self.item["survey"]["check"][0]["xyz_m"][0] += 5
        result = self.run_catalog([self.item])
        self.assertEqual((result["status"], result["source_count"], len(result["excluded"])), ("baseline",0,1))

    def test_integrity_license_access_and_origins_fail_closed(self):
        for mutate in ("pin", "checksum", "license", "access", "record", "path", "filekey"):
            with self.subTest(mutate=mutate):
                item = json.loads(json.dumps(self.item))
                record = json.loads(json.dumps(self.upstream))
                if mutate == "pin": item["sha256"] = item["survey"]["ply_sha256"] = "0"*64
                if mutate == "checksum": self.upstream["files"]["entries"]["survey.ply"]["checksum"] = "md5:" + "f"*32
                if mutate == "license": self.upstream["metadata"]["rights"] = [{"id":"cc-by-nc-4.0"}]
                if mutate == "access": self.upstream["access"]["files"] = "restricted"
                if mutate == "record": self.upstream["id"] = 23456
                if mutate == "path": item["file"] = "../private/photos.jpg"
                if mutate == "filekey": self.upstream["files"]["entries"]["survey.ply"]["key"] = "private.jpg"
                with self.assertRaises(ValueError):
                    self.run_catalog([item])
                self.assertFalse((self.root/"artifact").exists())
                self.upstream = record

    def test_unpinned_executable_does_not_run(self):
        self.forma = self.root / "badforma"
        self.forma.write_bytes(b"fixture")
        with self.assertRaisesRegex(ValueError, "executable"):
            self.run_catalog([])
        self.assertFalse((self.root/"artifact").exists())


if __name__ == "__main__":
    unittest.main()
