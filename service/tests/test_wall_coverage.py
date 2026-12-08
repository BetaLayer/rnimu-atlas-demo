"""Ordinary wall faces can gain coverage from verified, visible 3D picks."""

import unittest

import numpy as np

import site_map
from probabilistic_coverage import verified
from probability_geometry import visibility_index
from wall_coverage import Mesh, observed_walls, projected


def observation(index=0, x=4.68):
    row = dict(
        id=str(index),
        level="4",
        verified_level="4",
        status="verified",
        x=x,
        z=59.06,
        target_x=4.68,
        target_z=61.66,
        camera_y=17.6,
        target_y=16.76,
        quality=0.98,
        contributor_hash=str(index),
        family=str(index),
    )
    row.update({"verified_" + k: row[k] for k in ("x", "z", "target_x", "target_z")})
    return row


def estimate(rows, level="4"):
    layer = site_map._LAYERS[level]
    shots = [
        s
        for row in rows
        if (s := verified(row, level, site_map.position_allowed, 0.85))
    ]
    return observed_walls(layer, rows, shots, visibility_index(layer))


class WallEvidence(unittest.TestCase):
    def test_visible_scoped_triangle_and_independent_views_on_floor_four(self):
        rows = [observation(i, x) for i, x in enumerate((4.68, 3.48, 5.88))]
        first = estimate(rows[:1])
        multiple = estimate(rows)
        self.assertEqual(len(first), 1)
        self.assertEqual(len(multiple), 1)
        patch = multiple[0]
        self.assertTrue(patch["one_sided"])
        self.assertEqual(first[0]["id"], patch["id"])
        self.assertEqual(patch["independent_views"], 3)
        self.assertLess(patch["p_need"], first[0]["p_need"])
        self.assertEqual(first[0]["p_need"], 1.0)
        vertices = np.array(patch["vertices"])
        np.testing.assert_allclose(vertices[:, 2], 61.66)
        self.assertLessEqual(np.ptp(vertices[:, 0]), 1.001)
        self.assertLessEqual(np.ptp(vertices[:, 1]), 0.501)
        polygon_normal = np.cross(vertices[1] - vertices[0], vertices[2] - vertices[0])
        self.assertGreater(
            polygon_normal @ (np.array([4.68, 17.6, 59.06]) - vertices[0]), 0
        )
        for row in rows:
            row["family"] = "one-image"
        self.assertEqual(estimate(rows)[0]["independent_views"], 1)
        for row in rows:
            row["status"] = "rejected"
        self.assertEqual(estimate(rows), [])

    def test_missing_or_superseded_height_is_not_evidence_on_a_wall(self):
        for change in (
            {"camera_y": None},
            {"target_y": None},
            {"target_y": 16.01, "verified_target_x": 6},
            {"level": "3"},
            {"x": 8},
            {"status": "review"},
            {"target_y": 25},
        ):
            with self.subTest(change=change):
                self.assertFalse(estimate([{**observation(), **change}]))
        self.assertFalse(estimate([observation()], level="3"))
        row = observation()
        shot = verified(row, "4", site_map.position_allowed, 0.85)
        self.assertFalse(
            observed_walls(
                {"id": "4", "features": []}, [row], [shot], lambda a, b: True
            )
        )

    def test_api_exposes_patch_for_verified_wall_observation(self):
        from tempfile import TemporaryDirectory
        from fastapi.testclient import TestClient
        from access import issue
        from app import create_app
        from test_service import photograph

        claim = observation()
        form = {
            k: str(claim[k])
            for k in ("level", "x", "z", "target_x", "target_z", "camera_y", "target_y")
        }
        with TemporaryDirectory() as tmp:
            app = create_app(tmp, anchors=[])
            with TestClient(app) as client:
                token = issue(app.state.store, "Тест", role="curator")["token"]
                self.assertEqual(
                    client.post(
                        "/join", data={"code": token}, follow_redirects=False
                    ).status_code,
                    303,
                )
                response = client.post(
                    "/api/submissions",
                    data={**form, "consent": "true"},
                    files={"file": ("test.jpg", photograph(10), "image/jpeg")},
                )
                response.raise_for_status()
                url = "/api/submissions/" + response.json()["id"] + "/review"
                client.post(
                    url, json={"action": "verify", "reason": "Проверка ракурса"}
                ).raise_for_status()
                local = client.get("/api/coverage?level=4").json()
                self.assertTrue(any(p.get("one_sided") for p in local["surfaces"]))

    def test_occlusion_by_other_geometry_and_reverse_side(self):
        face = [[-5, 0, 0], [5, 0, 0], [0, 5, 0]]
        target = (0.2, 1.4, 0)
        eye = (0.2, 1.65, 4)
        front = projected(Mesh([face]), "1", eye, target)
        back = projected(Mesh([face]), "1", (0.2, 1.65, -4), target)
        self.assertIsNotNone(front)
        self.assertIsNotNone(back)
        self.assertNotEqual(front[0], back[0])
        blocker = [[-5, 0, 2], [5, 0, 2], [0, 5, 2]]
        self.assertIsNone(projected(Mesh([face, blocker]), "1", eye, target))

    def test_scoped_outside_facade(self):
        row = observation()
        row.update(
            level="outside",
            verified_level="outside",
            x=155.3333,
            z=-13,
            target_x=155.3333,
            target_z=-23,
            camera_y=1.6,
            target_y=2.0,
        )
        row.update(
            {"verified_" + k: row[k] for k in ("x", "z", "target_x", "target_z")}
        )
        (patch,) = estimate([row], "outside")
        self.assertEqual(patch["kind"], "facade")
        self.assertTrue(patch["one_sided"])
        self.assertLessEqual(np.ptp(np.array(patch["vertices"])[:, 1]), 1.001)
