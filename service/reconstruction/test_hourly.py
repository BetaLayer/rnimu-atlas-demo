"""Consent, source withdrawal, metric registration and full Forma release boundary."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

CROWD = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CROWD))
from pipeline import record_event
from reconstruction import hourly
from store import Store
from tests.test_vision import project, sparse_views, texture, textured_surface
from vision import match_pair


class Hourly(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.forma = Path(
            os.environ.get("FORMA")
            or shutil.which("forma")
            or "forma"
        )
        self.scene = self.root / "master.forma"
        self.scene.write_bytes(b'units("m")\nhall = box(10,6,2)\n')
        self.store = Store(self.root / "private")
        self.a, self.b, self.edge = "1" * 32, "2" * 32, "a" * 32
        self.survey = self.store.root / "model-surveys" / (self.edge + ".json")
        self.pair = self.store.edges / self.edge
        self.pair.mkdir()
        self.survey.parent.mkdir()
        demo = CROWD / "reconstruction/demo-synthetic"
        shutil.copyfile(demo / "sparse.ply", self.pair / "sparse.ply")
        self.control = dict(
            json.loads((demo / "survey.json").read_bytes()),
            level="2",
            sources={self.a: 0, self.b: 0},
        )
        self.survey.write_bytes(hourly.encoded(self.control))
        rows = hourly.read_cloud(self.pair / "sparse.ply")[0]
        metrics = {
            "metrics": {
                "inliers": len(rows),
                "occupied_bins_a": 8,
                "support_a": 0.25,
                "median_parallax_deg": 2.8,
                "median_reprojection_error_px": 0.3,
            },
            "reason": "two_view_parallax",
        }
        with self.store.db() as db:
            for i, oid in enumerate((self.a, self.b)):
                db.execute(
                    """INSERT INTO observations (id, created_at, contributor_hash, level, x,z,target_x,target_z,
                     accuracy,source,kind,sha256,family,phash,features,status,reason,quality,evidence_json,frames_json,
                     representative,byte_size,verified_level) VALUES(?, '2025', ?, '2', 0,0,1,1, 1,'test','image',
                     ?,?,'0',150,'verified','test',1,'{}','[{"file":"test.png"}]','test.png',11,'2')""",
                    (oid, oid, oid, oid),
                )
                (self.store.media / oid).mkdir()
            db.execute(
                "INSERT INTO connections VALUES(?,?,?,0,0,?,?,?,?)",
                (
                    self.edge,
                    self.a,
                    self.b,
                    "sparse_3d",
                    json.dumps(metrics),
                    '{"points":"sparse.ply"}',
                    "2025",
                ),
            )

    def build(self):
        return hourly.build_model(self.store, self.scene, self.forma)

    def consent(self, oid, granted=True):
        with self.store.db() as db:
            record_event(db, oid, "submitter", "model_consent", {"granted": granted})

    def test_build_revoke_replay_and_strict_rollback(self):
        self.consent(self.a)
        initial = self.build()
        self.assertEqual(initial["source_count"], 0)
        self.assertEqual(
            json.loads(
                (hourly.load_current(self.store)[1] / "layer.json").read_bytes()
            )["levels"],
            {},
        )
        original = self.scene.read_bytes()
        self.consent(self.b)
        full = self.build()
        selected, files = hourly.load_current(self.store)
        self.assertEqual(full, selected)
        self.assertEqual((full["source_count"], full["pair_count"]), (2, 1))
        self.assertGreater(full["point_count"], 100)
        layer = json.loads((files / "layer.json").read_bytes())
        self.assertEqual(len(layer["levels"]["2"]), full["voxel_count"])
        self.assertTrue(all(len(p) == 6 for p in layer["levels"]["2"]))
        self.assertIn(b"Registered_samples", (files / "campus.forma").read_bytes())
        self.assertEqual(self.scene.read_bytes(), original)
        with patch.object(
            hourly,
            "export_full",
            side_effect=AssertionError("re-exported unchanged inputs"),
        ):
            self.assertEqual(self.build(), full)
        self.consent(self.a, False)
        self.assertIsNone(hourly.load_current(self.store))
        self.assertEqual(self.build(), initial)
        self.consent(self.a)
        self.assertEqual(self.build(), full)
        with self.store.db() as db:
            db.execute("UPDATE observations SET revision=1 WHERE id=?", (self.a,))
        self.assertIsNone(hourly.load_current(self.store))
        self.assertEqual(self.build(), initial)
        self.scene.write_text("broken = xyz_xyz()")
        with self.assertRaises((ValueError, subprocess.SubprocessError)):
            self.build()
        self.assertEqual(hourly.load_current(self.store)[0], initial)

    def test_inputs_do_not_create_geometry_without_verified_metric_evidence(self):
        self.consent(self.a)
        self.consent(self.b)
        configs = [
            dict(self.control, ply_sha256="0" * 64),
            dict(self.control, level="outside"),
            dict(self.control, check=self.control["fit"][:1]),
        ]
        for config in configs:
            self.survey.write_bytes(hourly.encoded(config))
            self.assertEqual(self.build()["point_count"], 0)
        self.survey.write_bytes(hourly.encoded(self.control))
        with self.store.db() as db:
            db.execute("UPDATE observations SET family='same'")
        self.assertEqual(self.build()["pair_count"], 0)
        with self.store.db() as db:
            db.execute("UPDATE observations SET family=id")
            db.execute("UPDATE observations SET status='review' WHERE id=?", (self.a,))
        self.assertEqual(self.build()["pair_count"], 0)
        with self.store.db() as db:
            db.execute("UPDATE observations SET status='verified'")
            db.execute("UPDATE connections SET kind='planar'")
        self.assertEqual(self.build()["pair_count"], 0)

    def test_real_three_view_auto_registration_without_manual_controls(self):
        self.survey.unlink()
        self.consent(self.a)
        self.consent(self.b)
        back = texture(478, 355, 580)
        reference = self.root / "curator.png"
        cv2.imwrite(str(reference), back)
        quad = [[4, 2.45, 7], [-4, 2.45, 7], [-4, -2.45, 7], [4, -2.45, 7]]
        anchor = {
            "id": "test-plane",
            "path": str(reference),
            "quad_xyz": quad,
            "model_uncertainty_m": 0.15,
            "camera_volume": {
                "zone": "inside",
                "floor": 2,
                "min": [-1, -1, -1],
                "max": [2, 1, 1],
            },
        }
        paths = []
        for i, image in enumerate(sparse_views()):
            background = np.full_like(image, 65)
            textured_surface(background, back, project(quad, [i * 0.62, 0, 0], fx=810))
            mask = np.any(image != 65, axis=2)
            background[mask] = image[mask]
            path = self.store.media / (self.a if i == 0 else self.b) / "test.png"
            cv2.imwrite(str(path), background)
            paths.append(path)
        result = match_pair(*paths, self.pair)
        self.assertEqual(result["kind"], "sparse_3d", result)
        with self.store.db() as db:
            db.execute("UPDATE connections SET metrics_json=?", (json.dumps(result),))
        with patch.object(hourly, "campus_anchors", return_value=[anchor]):
            full = self.build()
        self.assertEqual(full["pairs"], {self.edge: "reference:test-plane"})
        self.assertGreater(full["voxel_count"], 10)
        self.assertEqual(full["source_count"], 2)

    def test_withdrawal_while_forma_runs_cannot_publish_new_layer(self):
        baseline = self.build()
        self.consent(self.a)
        self.consent(self.b)
        export = hourly.export_full

        def finish_after_withdrawal(scene, forma, destination, expected_points):
            export(scene, forma, destination, expected_points)
            self.consent(self.a, False)

        with (
            patch.object(hourly, "export_full", side_effect=finish_after_withdrawal),
            self.assertRaisesRegex(ValueError, "Review state changed"),
        ):
            self.build()
        self.assertEqual(hourly.load_current(self.store)[0], baseline)

    def test_full_campus_with_16000_coloured_metric_samples(self):
        master = next((p for p in (CROWD.parent / "model/rnimu.forma",
                                   CROWD.parent / "rnimu/rnimu.forma") if p.is_file()), None)
        if master is None:
            self.skipTest("Full campus master is required for the release integration test")
        indices = np.arange(16000)
        xyz = np.column_stack((indices % 100, indices // 100 % 10, indices // 1000)) * .25
        rgb = np.random.default_rng(42).integers(0, 256, (len(xyz), 3))
        layer, addition, _, count = hourly.make_layer({"2": [(xyz, rgb)]})
        self.assertEqual(count, 16000)
        expected = {tuple(row[:3]) for row in layer["levels"]["2"]}
        self.scene.write_bytes(master.read_bytes() + b"\n" + addition.encode())
        hourly.export_full(self.scene, self.forma, self.root / "all.glb", expected)

    def test_dense_multifloor_preview_preserves_small_floor(self):
        line = np.arange(17000)
        points = np.column_stack((line * 4, line * 0, line * 0))
        colours = np.full((len(points), 3), 130)
        layers = {
            "1": [(points, colours)],
            "2": [(points[:1] + [0, 5, 0], colours[:1])],
        }
        preview, _, cell, count = hourly.make_layer(layers)
        self.assertEqual((cell, count), (2, 16000))
        self.assertEqual(len(preview["levels"]["1"]), 15999)
        self.assertEqual(len(preview["levels"]["2"]), 1)


if __name__ == "__main__":
    unittest.main()
