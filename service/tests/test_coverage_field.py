import math
import unittest

from coverage_field import field, grids, matches
from geo.build_coverage_grid import compile_level
from probabilistic_coverage import Capture
from probability_geometry import visibility_index
import site_map


def mark(pick, level, actor="a", **updates):
    return (
        dict(
            id=actor,
            status="verified",
            verified_level=level,
            contributor_hash=actor,
            family=actor,
            quality=1.0,
            **{"verified_" + k: pick[k] for k in ("x", "z", "target_x", "target_z")},
        )
        | updates
    )


class FieldCoverage(unittest.TestCase):
    def test_complete_empty_footprints_and_legacy_metadata(self):
        for level, layer in site_map._LAYERS.items():
            with self.subTest(level=level):
                doc = site_map.coverage(level, [])
                f = doc["field"]
                self.assertEqual(f["bounds"], layer["bounds"])
                self.assertEqual(f["cells"], [])
                self.assertEqual(f["default_state"], "unseen")
                self.assertGreater(f["scoped_cell_count"], 4000)
                self.assertEqual(
                    f["state_counts"],
                    dict(unseen=f["scoped_cell_count"], partial=0, covered=0),
                )
                for s in doc["surfaces"]:
                    self.assertEqual(
                        (s["p_unseen"], s["p_need"], s["evidence_state"]),
                        (1, 1, "unseen"),
                    )
                # Survey suggestions extend into areas outside the old catalogue of wall stations.
                p = doc["recommendations"][1]
                self.assertGreater(
                    min(
                        math.dist((p["x"], p["z"]), (v["x"], v["z"]))
                        for v in layer["views"]
                    ),
                    8,
                )
                key = tuple(p["field_cell"])
                self.assertIn(key, grids()[level]["valid"])
                photo = mark(p, level)
                update = field(layer, [photo], site_map.position_allowed)
                self.assertTrue(any((c["ix"], c["iz"]) == key for c in update["cells"]))
                self.assertLess(len(update["cells"]), 80)
                self.assertEqual(update["state_counts"]["covered"], 0)
                # Duplicate source and raw claim fields do not alter the verified projection.
                self.assertEqual(
                    update,
                    field(
                        layer,
                        [photo, {**photo, "id": "copy", "x": -999, "target_y": 999}],
                        site_map.position_allowed,
                    ),
                )
                for status in ("review", "unverified", "rejected", "duplicate"):
                    self.assertEqual(
                        f,
                        field(
                            layer,
                            [{**photo, "status": status}],
                            site_map.position_allowed,
                        ),
                    )

    def test_small_rooms_do_not_receive_a_neighbour_view(self):
        layer = {
            "id": "narrow",
            "bounds": [0, 0, 9, 5],
            "features": [
                {
                    "kind": "floor",
                    "outline": [[0, 0], [9, 0], [9, 5], [0, 5]],
                    "holes": [],
                },
                {"kind": "wall", "outline": [[0, 2.35], [9, 2.35]]},
            ],
        }
        g = compile_level(layer, [])
        g["valid"] = {(i, j) for j, a, b in g["runs"] for i in range(a, b)}
        shot = Capture("a", (1.0, 1.4), (6.4, 1.4), 1.0, 0.85, "a", "a")
        seen = matches(g, shot, visibility_index(layer), False)
        self.assertIn((6, 1), [k for k, _, _ in seen])
        self.assertTrue(all(j < 2 for (i, j), _, _ in seen))
        self.assertNotIn((6, 2), g["valid"])

    def test_archival_or_input_height_cannot_confirm_the_floor(self):
        level = "2"
        l = site_map._LAYERS[level]
        p = dict(x=120.5, z=4.0, target_x=120.5, target_z=10.94)
        shots = [
            mark(p, level, "a"),
            mark(p, level, "b", verified_x=118),
            mark(p, level, "c", verified_x=123.0),
        ]
        states = field(l, shots, site_map.position_allowed)
        self.assertGreater(states["state_counts"]["covered"], 0)
        self.assertTrue(
            all(
                c["independent_views"] >= 2
                for c in states["cells"]
                if c["state"] == "covered"
            )
        )
        for s in shots:
            s["camera_y"], s["target_y"] = 99, -99
        self.assertEqual(states, field(l, shots, site_map.position_allowed))
        other = site_map._LAYERS["3"]
        self.assertEqual(field(other, shots, site_map.position_allowed)["cells"], [])
