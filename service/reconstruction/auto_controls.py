"""Tie triangulated tracks from both cameras to the same curator reference in model metres."""

import json
from pathlib import Path

import numpy as np
from vision.features import correspond, decode, planar, reference
from vision.location import world_points
from vision.pairs import intrinsics

from .register_ply import FRAME


def project(points, frame):
    with np.errstate(divide="ignore", invalid="ignore"):
        projective = points @ intrinsics(frame).T
        return projective[:, :2] / projective[:, 2, None]


def shared_landmarks(ref, frame, projected):
    pa, pb = correspond(ref, frame)
    homography = planar(ref, frame, pa, pb, anchor=True)
    if homography is None:
        return {}
    result = {}
    for landmark, pixel in zip(pa[homography[1]], pb[homography[1]]):
        error = np.linalg.norm(projected - pixel, axis=1)
        candidates = np.flatnonzero(error <= 2.6)
        if len(candidates) == 1:
            result[tuple(landmark)] = int(candidates[0])
    return result


def split_controls(vertices, model, xyz):
    if len(vertices) < 10:
        raise ValueError("Too few independent three-view landmarks")
    if len(vertices) > 256:
        # Bound quadratic distance memory on a finely textured, near-full-frame reference.
        keep = np.linspace(0, len(vertices) - 1, 256, dtype=int)
        vertices = np.asarray(vertices)[keep]
        model = model[keep]
    # Widest measured span is reserved exclusively for a scale check. Select remaining
    # spatially dispersed landmarks by farthest-point sampling, ignoring coincident features.
    distances = np.linalg.norm(model[:, None] - model[None, :], axis=2)
    first, second = np.unravel_index(distances.argmax(), distances.shape)
    span = distances[first, second]
    relative = np.linalg.norm(xyz[vertices[first]] - xyz[vertices[second]])
    if span < 2 or relative < 1e-6:
        raise ValueError("Reference extent is too small to measure scale")
    tolerance = min(0.35, max(0.08, span * 0.012))
    nearest = np.minimum(distances[first], distances[second])
    take = []
    for _ in range(16):
        i = nearest.argmax()
        if nearest[i] <= 3.2 * tolerance:
            break
        take.append({"vertex": int(vertices[i]), "xyz_m": model[i].tolist()})
        nearest = np.minimum(nearest, distances[i])
    if len(take) < 8:
        raise ValueError("Insufficient spread for independent metric checks")
    scale = span / relative
    return {
        "frame": FRAME,
        "scale_range_m_per_unit": [scale * 0.85, scale * 1.15],
        "max_residual_m": tolerance,
        "fit": take[1:3] + take[4:],
        "check": [take[0], take[3]],
    }


def anchor_controls(xyz, left, right, relative_pose, anchor):
    rotation = np.asarray(relative_pose["R"], dtype=float)
    translation = np.asarray(relative_pose["t"], dtype=float)
    if (
        rotation.shape != (3, 3)
        or translation.shape != (3,)
        or not np.allclose(rotation @ rotation.T, np.eye(3), atol=0.005)
        or abs(np.linalg.det(rotation) - 1) > 0.005
        or not np.isclose(np.linalg.norm(translation), 1, atol=0.01)
    ):
        raise ValueError("Invalid stored relative camera pose")
    ref = reference(anchor["path"])
    second_xyz = xyz @ rotation.T + translation
    a = shared_landmarks(ref, left, project(xyz, left))
    b = shared_landmarks(ref, right, project(second_xyz, right))
    tied = {}
    for point, i in a.items():
        if b.get(point) == i and xyz[i, 2] > 0 and second_xyz[i, 2] > 0:
            tied[i] = point
    if len(tied) < 10:
        raise ValueError("Insufficient reference ties confirmed by both cameras")
    local, basis, origin = world_points(ref, anchor, np.asarray(list(tied.values())))
    return split_controls(list(tied), local @ basis.T + origin, xyz)


def frame_for(store, observation, index):
    frames = json.loads(observation["frames_json"])
    if not 0 <= index < len(frames):
        raise ValueError("Missing source frame")
    filename = frames[index]["file"]
    if Path(filename).name != filename:
        raise ValueError("Invalid source frame")
    return decode(store.media / observation["id"] / filename)
