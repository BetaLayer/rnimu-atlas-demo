"""Known-answer fixtures generated from independent pinhole cameras, with no network inputs."""

import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from vision import (
    assemble,
    analyze,
    fingerprint,
    match_pair,
    near_duplicate,
    save_reference,
)
from vision.features import corners


def texture(seed, h=500, w=700):
    rng = np.random.default_rng(seed)
    im = np.full((h, w, 3), 195, np.uint8)
    for k in range(max(170, h * w // 500)):
        x = int(rng.integers(0, w))
        y = int(rng.integers(0, h))
        color = tuple(map(int, rng.integers(12, 245, 3)))
        cv2.circle(im, (x, y), int(rng.integers(2, 12)), color, -1, cv2.LINE_AA)
        if k % 11 == 0:
            cv2.putText(
                im,
                str(k),
                (x, y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.45,
                color,
                1,
                cv2.LINE_AA,
            )
    return im


def textured_surface(dst, tex, uv):
    H = cv2.getPerspectiveTransform(
        corners((tex.shape[1], tex.shape[0])).astype(np.float32), np.float32(uv)
    )
    warped = cv2.warpPerspective(tex, H, (dst.shape[1], dst.shape[0]))
    mask = cv2.warpPerspective(
        np.full(tex.shape[:2], 255, np.uint8), H, (dst.shape[1], dst.shape[0])
    )
    dst[mask > 235] = warped[mask > 235]


def project(points, center, fx=630.0, cy=299.5, cx=449.5):
    D = np.float64(points) - np.float64(center)
    return np.c_[cx - fx * D[:, 0] / D[:, 2], cy - fx * D[:, 1] / D[:, 2]]


def sparse_views():
    rng = np.random.default_rng(16)
    frames = [np.full((600, 900, 3), 65, np.uint8) for _ in range(2)]
    centers = [[0.0, 0.0, 0.0], [0.62, 0.0, 0.0]]
    for k in range(80):
        z = float(rng.uniform(3.6, 10.0))
        px = rng.uniform(95, 860)
        py = rng.uniform(37, 570)
        x = (449.5 - px) * z / 630
        y = (299.5 - py) * z / 630
        s = 0.032 * z
        quad = [
            [x + s, y + s, z],
            [x - s, y + s, z],
            [x - s, y - s, z],
            [x + s, y - s, z],
        ]
        tex = texture(k + 50, 70, 70)
        for view, center in zip(frames, centers):
            textured_surface(view, tex, project(quad, center))
    return frames


class Vision(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def save(self, name, im):
        p = self.root / name
        self.assertTrue(cv2.imwrite(str(p), im))
        return p

    def test_partial_planar_mosaic(self):
        base = texture(7, 520, 950)
        a = self.save("a.png", base[:, :695])
        b_im = cv2.warpPerspective(
            base,
            np.array(
                [[0.97, 0.055, -174.0], [-0.045, 0.98, 20.0], [0.00004, -0.00002, 1.0]]
            ),
            (690, 500),
        )
        b = self.save("b.png", b_im)
        r = match_pair(a, b, self.root / "out")
        self.assertEqual(r["kind"], "planar", r)
        self.assertGreater(r["metrics"]["inliers"], 60)
        im = cv2.imread(str(self.root / "out" / r["artifacts"]["mosaic"]))
        self.assertGreater(im.shape[1], 700)
        H = np.array(r["H_a_to_b"])
        actual = cv2.perspectiveTransform(np.float32([[[300, 200]]]), H)[0, 0]
        self.assertLess(np.linalg.norm(actual - [125.49, 200.89]), 6)

    def test_three_views_close_loop_without_unrelated_or_duplicates(self):
        base = texture(91, 420, 980)
        paths = [
            self.save(f"batch{i}.png", base[:, start : start + 680])
            for i, start in enumerate([0, 105, 260])
        ]
        paths.extend([paths[1], self.save("unrelated.png", texture(512, 420, 680))])
        result = assemble(paths, self.root / "batch")
        part = result["components"][0]
        self.assertEqual(part["status"], "cycle_checked", result)
        self.assertEqual(part["images"], [0, 1, 2])
        self.assertEqual(result["unmatched"], [4])
        self.assertEqual(result["duplicates"], {3: 1})
        self.assertLess(part["max_cycle_disagreement_fraction"], 0.012)
        self.assertTrue((self.root / "batch" / part["artifacts"]["mosaic"]).is_file())

    def test_inconsistent_transform_cycle_is_measured(self):
        from vision.batch import propagate

        points = np.array([[15.0, 15.0], [80.0, 15.0], [80.0, 75.0], [20.0, 75.0]])
        shift = np.eye(3)
        shift[0, 2] = 70.0
        edges = [
            dict(a=a, b=b, H=h, points=points, inliers=n)
            for a, b, h, n in [
                (0, 1, np.eye(3), 70),
                (1, 2, np.eye(3), 70),
                (0, 2, shift, 21),
            ]
        ]
        trans, root, cycles = propagate({0, 1, 2}, edges, [(100, 100)] * 3)
        self.assertGreater(cycles[0], 0.012)

    def test_duplicates_mirror_and_blank(self):
        base = texture(2)
        original = self.save("original.png", base)
        same = self.save("same.jpg", base)
        flip = self.save("flip.png", base[:, ::-1])
        blank = self.save("blank.png", np.full((400, 600, 3), 127, np.uint8))
        self.assertEqual(match_pair(original, original, self.root)["kind"], "duplicate")
        self.assertEqual(match_pair(original, same, self.root)["kind"], "duplicate")
        self.assertNotIn(
            match_pair(original, flip, self.root)["kind"], ("planar", "sparse_3d")
        )
        self.assertEqual(match_pair(blank, original, self.root)["kind"], "low_texture")
        self.assertTrue(
            near_duplicate(fingerprint(same)["phash"], fingerprint(original)["phash"])
        )

    def test_repeated_units_are_not_enough(self):
        motif = texture(82, 60, 75)
        tiled = np.tile(motif, (7, 8, 1))
        a = self.save("tile.png", tiled)
        b = self.save("rolled.png", np.roll(tiled, 28, axis=1))
        self.assertNotIn(match_pair(a, b, self.root)["kind"], ("planar", "sparse_3d"))

    def mixed_scene(self):
        surfaces = [
            (
                [[2.55, 3.8, 6], [-0.85, 3.8, 6], [-0.85, 0.35, 6], [2.55, 0.35, 6]],
                texture(501),
            ),
            (
                [
                    [-1.02, 3.55, 6.1],
                    [-2.72, 3.55, 4.0],
                    [-2.72, 0.35, 4.0],
                    [-1.02, 0.35, 6.1],
                ],
                texture(137, h=500, w=360),
            ),
        ]
        anchors = []
        for i, (quad, tex) in enumerate(surfaces):
            p = self.save(f"texture{i}.jpg", tex)
            anchors.append(
                {
                    "id": f"a{i}",
                    "path": str(p),
                    "quad_xyz": quad,
                    "surface_id": f"s{i}",
                    "reference_group": f"design{i}",
                    "camera_volume": {
                        "min": [-1.2, 0, -1.7],
                        "max": [1.2, 3.5, 1.2],
                        "zone": "inside",
                        "floor": 2,
                    },
                }
            )
        im = np.full((600, 900, 3), 50, np.uint8)
        center = np.array([0.08, 1.9, -0.10])
        for quad, tex in surfaces:
            textured_surface(im, tex, project(quad, center))
        return self.save("room.jpg", im), anchors, center

    def test_two_planes_metric_pose_and_false_tags(self):
        photo, anchors, center = self.mixed_scene()
        claim = {"x": 0.08, "z": -0.1, "floor": 2, "zone": "inside", "heading": 0.0}
        calibration = {"focal_px": 630.0}
        r = analyze(photo, claim, anchors, calibration=calibration)
        self.assertEqual(r["status"], "verified", r)
        est = np.array([r["pose"][k] for k in ("x", "y", "z")])
        self.assertLess(np.linalg.norm(est - center), 0.55, r)
        for wrong in [
            {"floor": 3},
            {"x": 32, "accuracy_m": 9999},
            {"zone": "outside"},
            {"heading": 180},
        ]:
            other = analyze(photo, {**claim, **wrong}, anchors, calibration=calibration)
            self.assertEqual(other["status"], "quarantine", other)
        saved = self.root / "ref.npz"
        save_reference(anchors[0]["path"], saved)
        replay = analyze(
            photo,
            claim,
            [
                {**anchors[0], "path": str(saved)},
                dict(anchors[0], id="fresh-user", reference_group="new account"),
            ],
            calibration=calibration,
        )
        self.assertEqual(replay["status"], "uncertain", replay)
        moved = [
            *anchors[:1],
            dict(
                anchors[1],
                quad_xyz=(np.asarray(anchors[1]["quad_xyz"]) + [35, 0, 0]).tolist(),
            ),
        ]
        self.assertEqual(
            analyze(photo, claim, moved, calibration=calibration)["status"], "ambiguous"
        )
        self.assertEqual(
            analyze(anchors[0]["path"], claim, anchors, calibration=calibration)[
                "status"
            ],
            "duplicate",
        )

    def test_unknown_focal_recovered_across_distinct_planes(self):
        photo, anchors, center = self.mixed_scene()
        claim = {"x": 0.08, "z": -0.1, "floor": 2, "zone": "inside", "heading": 0.0}
        # A caller-supplied focal length is not used as trusted calibration.
        r = analyze(photo, {**claim, "focal_px": 20000}, anchors)
        self.assertEqual(r["status"], "verified", r)
        self.assertEqual(r["pose"]["method"], "joint_non_coplanar_pnp")
        self.assertEqual(r["pose"]["focal_source"], "profiled")
        self.assertAlmostEqual(r["pose"]["focal_px"], 630.0, delta=35.0)
        estimate = np.array([r["pose"][k] for k in ("x", "y", "z")])
        self.assertLess(np.linalg.norm(estimate - center), 0.55, r)

    def test_sparse_nonplanar_geometry(self):
        frames = sparse_views()
        a = self.save("p.png", frames[0])
        b = self.save("q.png", frames[1])
        r = match_pair(a, b, self.root / "cloud", focal_a=630.0, focal_b=630.0)
        self.assertEqual(r["kind"], "sparse_3d", r)
        self.assertGreater(r["metrics"]["inliers"], 30)
        self.assertGreater(r["metrics"]["median_parallax_deg"], 2.0)
        self.assertEqual(r["relative_pose"]["scale"], "arbitrary")
        self.assertTrue(
            (self.root / "cloud" / r["artifacts"]["points"])
            .read_text()
            .startswith("ply\n")
        )


if __name__ == "__main__":
    unittest.main()
