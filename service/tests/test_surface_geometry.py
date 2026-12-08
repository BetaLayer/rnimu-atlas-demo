"""Check that the colored footprint actually touches the released model."""

import gzip
import hashlib
import json
from pathlib import Path
import unittest

import numpy as np
from shapely.geometry import Point, Polygon

from probability_geometry import visibility_index

ROOT = Path(__file__).resolve().parents[1]


class SurfaceGeometry(unittest.TestCase):
    def test_registered_points_lie_on_rendered_triangles(self):
        mesh_file = ROOT / "static" / "campus-3d.json.gz"
        mesh = json.loads(gzip.decompress(mesh_file.read_bytes()))
        registry = json.loads((ROOT / "geo/surface-patches.json").read_bytes())
        self.assertEqual(
            registry["model_sha256"], hashlib.sha256(mesh_file.read_bytes()).hexdigest()
        )
        self.assertEqual(len(registry["patches"]), 103)
        for level, scene in mesh["levels"].items():
            groups = []
            for group in scene["groups"]:
                p = np.asarray(group["p"], float).reshape(-1, 3) * mesh["step"]
                groups.append(p[np.asarray(group["i"]).reshape(-1, 3)])
            triangles = np.concatenate(groups)
            low, high = triangles.min(axis=1), triangles.max(axis=1)
            for key, patch in registry["patches"].items():
                if key.split("/")[0] != level:
                    continue
                quad = np.asarray(patch["vertices"])
                normal = np.cross(quad[1] - quad[0], quad[3] - quad[0])
                self.assertGreater(np.linalg.norm(normal), 0.04, key)
                normal /= np.linalg.norm(normal)
                coords = [i for i in range(3) if i != np.argmax(abs(normal))]
                region = (high >= quad.min(axis=0) - 0.07).all(axis=1) & (
                    low <= quad.max(axis=0) + 0.07
                ).all(axis=1)
                faces = triangles[region]
                coplanar = np.max(np.abs((faces - quad[0]) @ normal), axis=1) < 0.065
                planes = [Polygon(face[:, coords]) for face in faces[coplanar]]
                for s in (0.05, 0.5, 0.95):
                    for t in (0.05, 0.5, 0.95):
                        p = quad[0] + s * (quad[1] - quad[0]) + t * (quad[3] - quad[0])
                        self.assertTrue(
                            any(f.distance(Point(p[coords])) < 0.055 for f in planes),
                            key,
                        )
                if "/mural-" in key:
                    self.assertTrue(np.allclose(quad[:, 2], 10.94))
                    self.assertGreater(quad[:, 1].min(), 7.6)

    def test_wall_and_doorway_visibility_in_both_directions(self):
        layer = {
            "features": [
                {"kind": "wall", "outline": [[0, 0], [0, 2]]},
                {"kind": "wall", "outline": [[0, 3], [0, 8]]},
            ]
        }
        visible = visibility_index(layer)
        for a, b, expected in [
            ((-3, 1), (3, 1), False),
            ((-3, 2.5), (3, 2.5), True),
            ((-3, 1), (0, 1), True),
            ((-3, 1), (-1, 1), True),
        ]:
            self.assertEqual(visible(a, b), expected)
            self.assertEqual(visible(b, a), expected)
