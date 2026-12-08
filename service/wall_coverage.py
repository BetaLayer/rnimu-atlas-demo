"""Visible portions of mesh faces supported by verified, precisely aimed 3D photos."""

from collections import defaultdict
from functools import lru_cache
import gzip
import json
import math
from pathlib import Path

import numpy as np

_MODEL = Path(__file__).parent / "static/campus-3d.json.gz"


class Mesh:
    """All triangles participate in occlusion, including horizontal slabs and overhangs."""

    def __init__(self, triangles):
        self.faces = np.asarray(triangles, dtype=float)
        self.low = self.faces.min(axis=1)
        self.high = self.faces.max(axis=1)
        self.edge1 = self.faces[:, 1] - self.faces[:, 0]
        self.edge2 = self.faces[:, 2] - self.faces[:, 0]
        self.normals = np.cross(self.edge1, self.edge2)
        self.normals /= np.maximum(np.linalg.norm(self.normals, axis=1), 1e-12)[:, None]

    def first_hit(self, eye, target):
        ray = target - eye
        distance = np.linalg.norm(ray)
        if distance < 0.45:
            return None
        direction = ray / distance
        end = target + 0.08 * direction
        ids = np.flatnonzero(
            (self.low <= np.maximum(eye, end) + 0.001).all(axis=1)
            & (self.high >= np.minimum(eye, end) - 0.001).all(axis=1)
        )
        if not len(ids):
            return None
        e1, e2 = self.edge1[ids], self.edge2[ids]
        h = np.cross(direction, e2)
        det = np.einsum("ij,ij->i", e1, h)
        inv = np.divide(1.0, det, out=np.zeros_like(det), where=abs(det) > 1e-8)
        s = eye - self.faces[ids, 0]
        u = np.einsum("ij,ij->i", s, h) * inv
        q = np.cross(s, e1)
        v = (q @ direction) * inv
        along = np.einsum("ij,ij->i", q, e2) * inv
        ok = (
            (abs(det) > 1e-8)
            & (u >= -1e-7)
            & (v >= -1e-7)
            & (u + v <= 1.0000001)
            & (along > 0.025)
            & (along <= distance + 0.08)
        )
        if not ok.any():
            return None
        nearest = along[ok].min()
        # The diagonal of a quad belongs to two triangles. Break ties consistently.
        j = np.flatnonzero(ok & (along <= nearest + 1e-7))[0]
        return int(ids[j]), eye + direction * along[j]


@lru_cache(maxsize=1)
def _scene():
    with gzip.open(_MODEL, "rt", encoding="utf-8") as stream:
        return json.load(stream)


@lru_cache(maxsize=5)
def _mesh(level):
    source = _scene()
    pieces = []
    for group in source["levels"][level]["groups"]:
        vertices = np.array(group["p"], dtype=float).reshape(-1, 3) * source["step"]
        pieces.append(vertices[np.array(group["i"]).reshape(-1, 3)])
    return Mesh(np.concatenate(pieces))


def _clip(vertices, axis, offset, sign):
    """Clip a convex polygon in its own plane without moving it off the original face."""
    if not len(vertices):
        return []
    result = []
    last = vertices[-1]
    a = sign * (last @ axis - offset)
    for point in vertices:
        b = sign * (point @ axis - offset)
        if (a >= 0) != (b >= 0):
            result.append(last + (point - last) * (a / (a - b)))
        if b >= 0:
            result.append(point)
        a, last = b, point
    return result


def projected(mesh, level, eye, target):
    """Intersect the optical axis; clip the hit triangle to one small metre-based tile."""
    eye, target = np.asarray(eye), np.asarray(target)
    ray = eye - target
    distance = np.linalg.norm(ray)
    if not 0.85 < distance < (65 if level == "outside" else 30):
        return None
    hit = mesh.first_hit(eye, target)
    if hit is None or np.linalg.norm(hit[1] - target) > 0.08:
        return None
    face_id, point = hit
    normal = mesh.normals[face_id]
    incidence = float(normal @ ray / distance)
    if abs(normal[1]) > 0.05 or abs(incidence) < 0.30:
        return None
    sign = 1 if incidence > 0 else -1
    across = np.array([-normal[2], 0, normal[0]])
    across /= np.linalg.norm(across)
    up = np.array([0, 1, 0])
    width = 2 if level == "outside" else 1
    height = width / 2
    col = math.floor(round(float(point @ across / width), 7))
    row = math.floor(round(float(point[1] / height), 7))
    vertices = mesh.faces[face_id]
    for axis, lower, size in ((across, col * width, width), (up, row * height, height)):
        vertices = _clip(vertices, axis, lower, 1)
        vertices = _clip(vertices, axis, lower + size, -1)
    if len(vertices) < 3:
        return None
    verts = np.asarray(vertices)
    center = verts.mean(axis=0)
    area = (
        np.linalg.norm(
            np.cross(verts - center, np.roll(verts, -1, axis=0) - center).sum(axis=0)
        )
        / 2
    )
    if area < 0.035 or np.max(np.linalg.norm(verts - point, axis=1)) > distance * 0.45:
        return None
    # A visible centre is insufficient when an object obscures the edge of the wall.
    # Samples are inset away from shared mesh edges to avoid coincident triangles.
    for sample in 0.92 * verts + 0.08 * center:
        edge_hit = mesh.first_hit(eye, sample)
        if edge_hit is None or np.linalg.norm(edge_hit[1] - sample) > 0.035:
            return None
    if sign < 0:
        verts = verts[::-1]
    extent = verts @ across
    ends = verts[[extent.argmin(), extent.argmax()]][:, [0, 2]]
    patch_id = f"wall-{level}-{face_id}-{col}-{row}-{sign}"
    return (
        patch_id,
        verts.round(4).tolist(),
        ends.round(4).tolist(),
        center.tolist(),
        abs(incidence),
    )


@lru_cache(maxsize=4096)
def _registered_hit(level, eye, target):
    return projected(_mesh(level), level, eye, target)


def original_heights(row, shot, level):
    """A corrected horizontal position cannot inherit heights from the original pick."""
    if str(row.get("level")) != level:
        return None
    keys = ("x", "z", "target_x", "target_z", "camera_y", "target_y")
    values = [row.get(k) for k in keys]
    if any(
        isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
        for v in values
    ):
        return None
    if any(abs(a - b) > 0.025 for a, b in zip(values, (*shot.pos, *shot.aim))):
        return None
    return (shot.pos[0], values[4], shot.pos[1]), (shot.aim[0], values[5], shot.aim[1])


def observed_walls(layer, rows, shots, visible):
    """Return only mesh tiles with a verified, first-surface hit and valid original heights."""
    from probabilistic_coverage import (
        Support,
        angle,
        bearing,
        independent,
        probability,
        unobserved,
    )

    level = str(layer["id"])
    if level not in ("outside", "1", "2", "3", "4") or not shots:
        return []
    from site_map import get_map

    # A synthetic benchmark can reuse a campus floor ID with different room geometry.
    mapped = next((item for item in get_map()["layers"] if item["id"] == level), None)
    if mapped is None or layer.get("features") != mapped["features"]:
        return []
    by_id = {str(r.get("id", "")): r for r in rows}
    outdoor = level == "outside"
    groups = defaultdict(list)
    geometry = {}
    for shot in shots:
        row = by_id.get(shot.id, {})
        pose = original_heights(row, shot, level)
        if not pose or not visible(shot.pos, shot.aim):
            continue
        hit = _registered_hit(level, *pose)
        if hit is None:
            continue
        key, vertices, segment, center, incidence = hit
        ray = bearing((center[0], center[2]), shot.pos)
        distance = math.dist(*pose)
        q = min(
            0.96,
            0.96
            * shot.quality
            * math.sqrt(incidence)
            / (1 + (shot.uncertainty / distance) ** 2 * 5),
        )
        if q < 0.22:
            continue
        geometry[key] = (vertices, segment, center)
        groups[key].append(Support(q, ray, shot))

    patches = []
    for key in sorted(groups):
        supports = independent(groups[key], outdoor)
        need = probability(supports, outdoor)
        vertices, segment, center = geometry[key]
        patches.append(
            {
                "id": key,
                "label": "Участок фасада" if outdoor else "Участок стены",
                "kind": "facade" if outdoor else "partition",
                "geometry_source": "verified_mesh_hit",
                "one_sided": True,
                "vertices": vertices,
                "segment": segment,
                "x": round(center[0], 3),
                "z": round(center[2], 3),
                "target_y": round(center[1], 3),
                "p_need": round(need, 4),
                "p_unseen": round(unobserved(supports), 4),
                "independent_views": len(supports),
                "state": "partial" if need >= 0.30 else "covered",
                "angular_spread_deg": round(
                    max(
                        (angle(a.ray, b.ray) for a in supports for b in supports),
                        default=0,
                    ),
                    1,
                ),
            }
        )
    return patches
