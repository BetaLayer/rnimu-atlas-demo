import math
import unittest

import probabilistic_coverage as model
import site_map


def record(i, x, **extra):
    row = dict(
        id=str(i),
        status="verified",
        level="2",
        verified_level="2",
        family=f"f{i}",
        sha256=f"s{i}",
        contributor_hash=f"a{i}",
        quality=1.0,
        verified_x=x,
        verified_z=4.0,
        verified_target_x=120.5,
        verified_target_z=10.94,
    )
    row.update(extra)
    return row


def mural(rows):
    return next(
        s for s in site_map.coverage("2", rows)["surfaces"] if s["id"] == "mural-2"
    )


class ProbabilityCoverage(unittest.TestCase):
    def test_exact_two_bernoulli_pose_trials_and_no_baseline(self):
        a = model.Capture("a", (0, 0), (0, 10), 1, 0, "a", "a")
        b = model.Capture("b", (4, 0), (0, 10), 1, 0, "b", "b")
        left = model.Support(0.5, 0, a)
        right = model.Support(0.6, 25, b)
        zero = (1 - 0.5) * (1 - 0.6)
        neither_pair = 1 - 0.5 * 0.6
        expected = neither_pair
        self.assertAlmostEqual(model.probability([left, right], False), expected, 12)
        closer = model.Support(0.6, 2, b)
        self.assertGreater(model.probability([left, closer], False), expected)
        self.assertAlmostEqual(model.unobserved([left, right]), zero)

    def test_geotags_retraction_clones_and_pose_quality(self):
        baseline = mural([])
        shot = record(1, 120.5)
        one = mural([shot])
        pair = mural([shot, record(2, 118)])
        three = mural([shot, record(2, 118), record(3, 123)])
        self.assertEqual(baseline["p_need"], one["p_need"])
        self.assertGreater(baseline["p_unseen"], one["p_unseen"])
        self.assertEqual(one["evidence_state"], "partial")
        self.assertGreater(one["p_need"], pair["p_need"])
        self.assertGreater(pair["p_need"], three["p_need"])
        self.assertLess(three["p_need"], 0.30)
        for status in ("unverified", "review", "duplicate", "rejected"):
            self.assertEqual(mural([{**shot, "status": status}]), baseline)
        self.assertEqual(mural([{**shot, "verified_level": "1"}]), baseline)
        self.assertEqual(mural([{**shot, "verified_target_z": -11}]), baseline)
        self.assertEqual(mural([{**shot, "accuracy": 0.001, "x": 999, "z": 999}]), one)
        self.assertGreater(
            mural([{**shot, "pose_uncertainty_m": 5.0}])["p_unseen"], one["p_unseen"]
        )
        self.assertGreater(
            mural([{**shot, "quality": 0.4}])["p_unseen"], one["p_unseen"]
        )
        for override in (
            {"family": shot["family"]},
            {"sha256": shot["sha256"]},
            {"contributor_hash": shot["contributor_hash"]},
            {"verified_x": 120.5},
        ):
            c = mural([shot, record(2, 118, **override)])
            self.assertEqual(c["independent_views"], 1)

    def test_incompatible_elevation_does_not_confirm_a_named_wall(self):
        shot = record(
            1,
            120.5,
            z=4.0,
            target_x=120.5,
            target_z=10.94,
            camera_y=9.2,
            target_y=60.0,
        ) | {"x": 120.5}
        self.assertEqual(mural([shot])["independent_views"], 0)
        self.assertEqual(mural([{**shot, "target_y": 10.6}])["independent_views"], 1)
        # Original heights cannot be carried to a curator's corrected horizontal pose.
        self.assertEqual(mural([{**shot, "x": 120.8}])["independent_views"], 1)

    def test_real_surfaces_unknown_and_diversified_locations(self):
        total = 0
        for l in site_map._LAYERS.values():
            state = site_map.coverage(l["id"], [])
            total += len(state["surfaces"])
            picks = state["recommendations"]
            self.assertEqual(state["model"]["outside_mapped_geometry"], "unknown")
            self.assertFalse(state["model"]["calibrated"])
            self.assertEqual(len(picks), 4)
            self.assertEqual([x["rank"] for x in picks], [1, 2, 3, 4])
            ids = {s["id"] for s in state["surfaces"]}
            for i, r in enumerate(picks):
                self.assertTrue(site_map.position_allowed(l["id"], r["x"], r["z"]))
                if r["surface_id"] is None:
                    self.assertEqual(len(r["field_cell"]), 2)
                    self.assertEqual(r["p_need"], 1)
                else:
                    self.assertIn(r["surface_id"], ids)
                    self.assertGreaterEqual(r["expected_gain"], 0)
                    self.assertGreater(r["survey_gain"], 0)
                    self.assertAlmostEqual(
                        r["ranking_score"],
                        0.5 * (r["expected_gain"] + r["survey_gain"]),
                        4,
                    )
                for prev in picks[:i]:
                    self.assertGreaterEqual(
                        math.dist((r["x"], r["z"]), (prev["x"], prev["z"])), 1.6
                    )
            for s in state["surfaces"]:
                self.assertEqual(s["p_need"], s["p_need_prior"])
                self.assertTrue(0 < s["area_share"] <= 1)
            if l["id"] == "2":
                self.assertTrue(any(r["id"].startswith("mural") for r in picks))
                self.assertTrue(any(not r["id"].startswith("mural") for r in picks))
                self.assertLess(
                    next(
                        s["area_share"]
                        for s in state["surfaces"]
                        if s["id"] == "mural-2"
                    ),
                    0.7,
                )
        self.assertEqual(total, 103)

    def test_wall_blocks_ray_and_front_surface_stays_reachable(self):
        layer = {
            "id": "test-room",
            "features": [
                {"kind": "wall", "outline": [[-5, 8], [5, 8]]},
                {"kind": "wall", "outline": [[-5, 5], [5, 5]]},
            ],
            "views": [
                {
                    "id": "back",
                    "label": "rear",
                    "x": 0,
                    "z": 0,
                    "target_x": 0,
                    "target_z": 8,
                    "prior": 0,
                },
                {
                    "id": "front",
                    "label": "front",
                    "x": 0,
                    "z": 0,
                    "target_x": 0,
                    "target_z": 5,
                    "prior": 0,
                },
            ],
        }
        row = record(
            4,
            0,
            verified_level="test-room",
            verified_z=0,
            verified_target_x=0,
            verified_target_z=8,
        )
        out = model.evaluate(layer, [row], include_candidates=True)
        surf = {p["id"]: p for p in out["surfaces"]}
        self.assertEqual(surf["back"]["independent_views"], 0)
        self.assertEqual(surf["front"]["independent_views"], 1)
        self.assertTrue(out["candidates"])
        self.assertTrue(all(c["surface_id"] == "front" for c in out["candidates"]))

    def test_overlapping_registered_intervals_only_count_once(self):
        def patch(name, left, right, z=0):
            return dict(
                id=name,
                kind="wall",
                segment=((left, z), (right, z)),
                station=(left, 4),
                vertices=((left, 0, z), (right, 0, z), (right, 2, z), (left, 2, z)),
            )

        a, b, c = patch("a", 0, 10), patch("b", 4, 14), patch("c", 0, 10, 5)
        shares = [model.area_share(p, [a, b, c]) for p in [a, b, c]]
        self.assertAlmostEqual(shares[0], 0.7)
        self.assertAlmostEqual(shares[1], 0.7)
        self.assertEqual(shares[2], 1)
        self.assertAlmostEqual(10 * sum(shares), 24.0)


if __name__ == "__main__":
    unittest.main()
