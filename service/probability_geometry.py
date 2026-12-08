"""Registered wall patches and a cheap line-of-sight index in campus X/Z metres."""

import json
import math
from pathlib import Path

_DATA = Path(__file__).parent / "geo/surface-patches.json"
_PATCHES = None
_INDEX = {}


def _segments(layer, *, include_bounds=True):
    for feature in layer.get("features", []):
        kind = feature.get("kind")
        if kind == "wall":
            rings = [feature["outline"]]
        elif include_bounds and kind in ("floor", "building"):
            rings = [feature["outline"], *feature.get("holes", [])]
        else:
            continue
        for ring in rings:
            if len(ring) < 2:
                continue
            end = ring[1:] if kind == "wall" else [*ring[1:], ring[0]]
            for a, b in zip(ring, end):
                if math.dist(a, b) > 0.015:
                    yield tuple(a), tuple(b)


def _boxes(a, b):
    x0, x1 = sorted((math.floor(a[0] / 8), math.floor(b[0] / 8)))
    z0, z1 = sorted((math.floor(a[1] / 8), math.floor(b[1] / 8)))
    for x in range(x0, x1 + 1):
        for z in range(z0, z1 + 1):
            yield x, z


def _cross(a, b):
    return a[0] * b[1] - a[1] * b[0]


def visibility_index(layer):
    """Return a two-point query; a wall at the target is expected, internal blockers are not."""
    key = id(layer)
    if key in _INDEX:
        return _INDEX[key][1]
    walls = list(dict.fromkeys(tuple(sorted(s)) for s in _segments(layer)))
    cells = {}
    for i, (a, b) in enumerate(walls):
        for box in _boxes(a, b):
            cells.setdefault(box, []).append(i)

    def visible(a, b):
        delta = (b[0] - a[0], b[1] - a[1])
        length = math.hypot(*delta)
        if length < 0.15:
            return True
        start = min(0.12 / length, 0.25)
        end = 1 - min(0.35 / length, 0.25)
        candidates = set()
        for box in _boxes(a, b):
            candidates.update(cells.get(box, ()))
        for i in candidates:
            first, second = walls[i]
            offset = (first[0] - a[0], first[1] - a[1])
            segment = (second[0] - first[0], second[1] - first[1])
            determinant = _cross(delta, segment)
            if abs(determinant) < 1e-8:
                if abs(_cross(offset, delta)) < 1.0e-7:
                    projections = [
                        ((p[0] - a[0]) * delta[0] + (p[1] - a[1]) * delta[1])
                        / (length * length)
                        for p in (first, second)
                    ]
                    if (
                        min(end, max(projections)) - max(start, min(projections))
                        > 0.01 / length
                    ):
                        return False
                continue
            t = _cross(offset, segment) / determinant
            u = _cross(offset, delta) / determinant
            if start < t < end and -0.000001 <= u <= 1.000001:
                return False
        return True

    if len(_INDEX) >= 24:
        _INDEX.pop(next(iter(_INDEX)))
    _INDEX[key] = (layer, visible)
    return visible


def nearest_segment(layer, target, camera):
    best = None
    for a, b in _segments(layer):
        dx, dz = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dz)
        tangent = (dx / length, dz / length)
        s = max(
            0.0,
            min(
                length,
                (target[0] - a[0]) * tangent[0] + (target[1] - a[1]) * tangent[1],
            ),
        )
        point = (a[0] + s * tangent[0], a[1] + s * tangent[1])
        distance = math.dist(point, target)
        if distance > 2.5:
            continue
        ray = (camera[0] - target[0], camera[1] - target[1])
        normal_alignment = abs(_cross(ray, tangent)) / max(0.001, math.hypot(*ray))
        rank = distance + 0.3 * (1 - normal_alignment)
        if best is None or rank < best[0]:
            best = (rank, point, tangent, s, length)
    return best


def make_patch(layer, view):
    """Cached registered footprint; independent synthetic maps use their own explicit wall geometry."""
    global _PATCHES
    if _PATCHES is None:
        _PATCHES = json.loads(_DATA.read_text())["patches"] if _DATA.exists() else {}
    target = (view["target_x"], view["target_z"])
    entry = _PATCHES.get(str(layer["id"]) + "/" + str(view["id"]))
    if entry and math.dist(entry["nominal_target"], target) < 0.02:
        return {k: v for k, v in entry.items() if k != "nominal_target"}
    reg = nearest_segment(layer, target, (view["x"], view["z"]))
    if not reg or reg[0] > 0.7:
        return None
    _, p, t, s, length = reg
    reach = 5 if layer["id"] == "outside" else 2
    seg = [
        [p[0] + k * t[0], p[1] + k * t[1]]
        for k in (-min(s, reach), min(length - s, reach))
    ]
    base = (int(layer["id"]) - 1) * 5 + 1 if str(layer["id"]).isdigit() else 0
    low, high = base + 0.12, base + 1.05
    vertices = [
        [x, y, z] for (x, z), y in zip([*seg, *reversed(seg)], (low, low, high, high))
    ]
    return dict(
        segment=seg,
        vertices=vertices,
        kind="wall",
        geometry_source="plan_segment",
        camera_y=base + 1.6,
        target_y=(low + high) / 2,
    )
