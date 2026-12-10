"""Build and atomically select the current consented, metric campus model."""

import argparse
import hashlib
import json
import logging
import os
import re
import struct
import subprocess
import tempfile
from collections import defaultdict
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np
from store import Store
from vision.location import campus_anchors

from .auto_controls import anchor_controls, frame_for
from .register_ply import FRAME, marker_scene, read_cloud, register

LEVELS = {"outside", "1", "2", "3", "4"}
HEX = re.compile(r"[0-9a-f]{64}\Z")
ID = re.compile(r"[0-9a-f]{32}\Z")
INVALID_INPUT = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    cv2.error,
    np.linalg.LinAlgError,
)
LOG = logging.getLogger(__name__)


def encoded(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def eligible(conn, only=None):
    query = """SELECT o.id,o.revision,o.family,o.verified_level,o.frames_json,
        (SELECT e.data FROM events e WHERE e.observation_id=o.id AND e.action='model_consent'
         ORDER BY e.sequence DESC LIMIT 1) AS receipt FROM observations o WHERE o.status='verified'"""
    params = ()
    if only is not None:
        # A JSON array avoids SQLite's bound-variable limit on larger releases.
        query += " AND o.id IN (SELECT value FROM json_each(?))"
        params = (json.dumps(list(only)),)
    rows = conn.execute(query, params)
    result = {}
    for row in rows:
        if (
            ID.fullmatch(row["id"])
            and row["verified_level"] in LEVELS
            and row["receipt"]
        ):
            try:
                if json.loads(row["receipt"]).get("granted") is True:
                    result[row["id"]] = dict(row)
            except (ValueError, AttributeError):
                continue
    return result


def read_current(root):
    try:
        pointer = json.loads((root / "current.json").read_bytes())
        version = pointer["version"]
        if pointer["schema"] != 1 or not HEX.fullmatch(version):
            return None
        directory = root / "releases" / version
        manifest = json.loads((directory / "manifest.json").read_bytes())
        if (
            manifest["schema"] != 1
            or manifest["version"] != version
            or not isinstance(manifest["sources"], dict)
        ):
            return None
        return manifest, directory
    except (OSError, KeyError, TypeError, ValueError):
        return None


def load_current(store):
    with store.db() as conn:
        conn.execute("BEGIN")
        current = read_current(store.root / "model")
        if current:
            actual = (
                eligible(conn, current[0]["sources"]) if current[0]["sources"] else {}
            )
            if all(
                oid in actual and actual[oid]["revision"] == rev
                for oid, rev in current[0]["sources"].items()
            ):
                return current
    return None


@contextmanager
def exclusive(path):
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            if not handle.tell():
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def candidate_pairs(conn, sources):
    for edge in conn.execute(
        "SELECT * FROM connections WHERE kind='sparse_3d' ORDER BY id"
    ):
        a, b = sources.get(edge["a"]), sources.get(edge["b"])
        if not (
            a
            and b
            and ID.fullmatch(edge["id"])
            and a["verified_level"] == b["verified_level"]
        ):
            continue
        if a["id"] == b["id"]:
            if edge["frame_a"] == edge["frame_b"]:
                continue
        elif a["family"] == b["family"]:
            continue
        yield dict(edge)


def confirmed_geometry(edge, xyz):
    result = json.loads(edge["metrics_json"])
    metrics = result["metrics"]
    if not (
        result.get("reason") == "two_view_parallax"
        and 22 <= len(xyz) == metrics["inliers"] <= 6000
        and metrics["occupied_bins_a"] >= 6
        and metrics["support_a"] >= 0.075
        and 1.6 <= metrics["median_parallax_deg"] <= 65
        and 0 <= metrics["median_reprojection_error_px"] <= 2.6
    ):
        raise ValueError("Two-view triangulation failed geometric quality gates")
    return result


def register_pair(store, edge, a, b, anchors):
    if json.loads(edge["artifacts_json"]).get("points") != "sparse.ply":
        raise ValueError("Sparse artifact missing")
    cloud = store.edges / edge["id"] / "sparse.ply"
    xyz, rgb = read_cloud(cloud)
    geometry = confirmed_geometry(edge, xyz)
    level = a["verified_level"]
    survey = store.root / "model-surveys" / (edge["id"] + ".json")
    if survey.exists():
        if survey.stat().st_size > 65536:
            raise ValueError("Survey is too large")
        config = json.loads(survey.read_bytes())
        if (
            config["ply_sha256"] != digest(cloud.read_bytes())
            or config["level"] != level
            or config["sources"] != {o["id"]: o["revision"] for o in (a, b)}
        ):
            raise ValueError(
                "Survey does not match the PLY, floor or reviewed source revisions"
            )
        points, report = register(xyz, config)
        method = "survey"
    else:
        reference_list = []
        for anchor in anchors:
            volume = anchor["camera_volume"]
            floor = "outside" if volume["zone"] == "outside" else str(volume["floor"])
            if floor == level:
                reference_list.append(anchor)
        if (
            not reference_list
            or geometry["metrics"].get("focal_source") != "approximate"
        ):
            raise ValueError("No supported curator reference or camera intrinsics")
        left = frame_for(store, a, edge["frame_a"])
        right = frame_for(store, b, edge["frame_b"])
        fits = []
        for anchor in reference_list:
            try:
                control = anchor_controls(
                    xyz, left, right, geometry["relative_pose"], anchor
                )
                points, report = register(xyz, control)
                relative = geometry["relative_pose"]
                camera_b = -np.array(relative["R"]).T @ np.array(relative["t"])
                cameras = (
                    np.array([np.zeros(3), camera_b])
                    @ np.array(report["rotation_rows"]).T
                )
                cameras = report["scale_m_per_unit"] * cameras + report["translation_m"]
                volume = anchor["camera_volume"]
                tolerance = float(anchor["model_uncertainty_m"])
                if np.any(cameras < np.array(volume["min"]) - tolerance) or np.any(
                    cameras > np.array(volume["max"]) + tolerance
                ):
                    raise ValueError(
                        "Metric cameras lie outside the surveyed reference viewing area"
                    )
                fits.append((points, report, "reference:" + anchor["id"]))
            except INVALID_INPUT:
                continue
        if not fits:
            raise ValueError("Reference matches do not support metric registration")
        points, report, method = fits[0]
        if any(
            np.median(np.linalg.norm(points - p, axis=1)) > 0.5 for p, _, _ in fits[1:]
        ):
            raise ValueError("Conflicting metric registrations")
    # Triangulated points far beyond the footprint of the metric controls cannot be validated.
    low, high = np.array(report["control_bounds_xyz_m"])
    margin = min(5.0, max(1.0, 0.3 * np.linalg.norm(high - low)))
    mask = np.all((points >= low - margin) & (points <= high + margin), axis=1)
    if mask.sum() < 12:
        raise ValueError("Too few metric points around the reference")
    return points[mask], rgb[mask], method


def make_layer(groups):
    cell = 0.25
    while True:
        levels, centres, colors = {}, [], []
        for level, chunks in sorted(groups.items()):
            xyz = np.concatenate([p for p, _ in chunks])
            rgb = np.concatenate([c for _, c in chunks])
            voxels, inv, counts = np.unique(
                np.floor(xyz / cell).astype("int64"),
                axis=0,
                return_inverse=True,
                return_counts=True,
            )
            points = (voxels + 0.5) * cell
            colour = np.rint(
                np.column_stack(
                    [np.bincount(inv.ravel(), weights=c) / counts for c in rgb.T]
                )
            ).astype(int)
            levels[level] = [p + c for p, c in zip(points.tolist(), colour.tolist())]
            centres.append(points)
            colors.append(colour)
        count = sum(map(len, levels.values()))
        if count <= 16000:
            break
        if cell >= 2:
            # Keep all represented floors. The underlying observations and full sparse PLYs
            # remain available to the curator regardless of this preview budget.
            remaining = 16000
            total = count
            for i, level in enumerate(levels):
                length = len(levels[level])
                budget = max(1, round(remaining * length / total))
                budget = min(budget, length, remaining - len(levels) + i + 1)
                keep = np.linspace(0, length - 1, budget, dtype=int)
                levels[level] = [levels[level][j] for j in keep]
                centres[i], colors[i] = centres[i][keep], colors[i][keep]
                remaining -= budget
                total -= length
            count = 16000
            break
        cell *= 2
    preview = (
        marker_scene(np.concatenate(centres), np.concatenate(colors), cell, instances=True)[0]
        if centres
        else ""
    )
    return {"schema": 1, "frame": FRAME, "levels": levels}, preview, cell, count


def export_full(scene, executable, dest, expected_points=()):
    tool = Path(executable)
    # The Windows kit includes the official Forma JS/WASM CLI and a matching Node.
    # Pass both paths directly to the OS so spaces and non-ASCII names remain intact.
    command = [str(tool)]
    if tool.name == "forma.mjs":
        command = [str(tool.parents[2] / "node.exe"), str(tool)]
    result = subprocess.run(
        [
            *command,
            "eval",
            "--json",
            "--scene",
            "--strict",
            "--out",
            str(dest),
            str(scene),
        ],
        capture_output=True,
        timeout=360,
    )
    try:
        verification = json.loads(result.stdout)
    except (ValueError, TypeError):
        verification = {}
    if result.returncode:
        reason = verification.get("error") or result.stderr.decode(errors="replace")[:400]
        raise ValueError(f"Forma strict export failed ({result.returncode}): {reason}")
    parts = verification.get("parts")
    if (
        not verification.get("ok")
        or verification.get("warnings")
        or not parts
        or any(
            not p["watertight"] or not p["consistent_winding"] or p["degenerate_faces"]
            for p in parts.values()
        )
    ):
        raise ValueError("Full Forma scene failed strict validation")
    with dest.open("rb") as binary:
        magic, version, length = struct.unpack("<4sII", binary.read(12))
        if magic != b"glTF" or version != 2 or length != dest.stat().st_size:
            raise ValueError("Invalid GLB from Forma")
        if expected_points:
            chunk_size, chunk_type = struct.unpack("<I4s", binary.read(8))
            if chunk_type != b"JSON" or chunk_size > length - 20:
                raise ValueError("Invalid GLB scene description")
            nodes = json.loads(binary.read(chunk_size))["nodes"]
            markers = [
                tuple(node["translation"])
                for node in nodes
                if node.get("name", "").startswith("atlas_metric_voxel_") and "mesh" in node
            ]
            if len(markers) != len(expected_points) or set(markers) != expected_points:
                raise ValueError("Forma GLB is missing registered metric sample positions")


def select(store, root, manifest, temp):
    with store.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        actual = eligible(conn, manifest["sources"]) if manifest["sources"] else {}
        if any(
            oid not in actual or actual[oid]["revision"] != rev
            for oid, rev in manifest["sources"].items()
        ):
            raise ValueError(
                "Review state changed during build; rerun against current sources"
            )
        pointer = {"schema": 1, "version": manifest["version"]}
        if (
            read_current(root)
            and json.loads((root / "current.json").read_bytes()) == pointer
        ):
            return
        candidate = temp / "current.json"
        candidate.write_bytes(encoded(pointer))
        os.replace(candidate, root / "current.json")


def build_model(store, scene, forma):
    root = store.root / "model"
    releases = root / "releases"
    releases.mkdir(parents=True, exist_ok=True, mode=0o700)
    with exclusive(root / "build.lock"), tempfile.TemporaryDirectory(dir=root) as work:
        with store.db() as conn:
            conn.execute("BEGIN")
            observations = eligible(conn)
            pairs = list(candidate_pairs(conn, observations))
        anchors = (
            campus_anchors(os.environ.get("RNIMU_PROJECT_ROOT", "/workspace"))
            if pairs
            else []
        )
        groups, used, edges, points = defaultdict(list), {}, {}, 0
        for pair in pairs:
            a, b = observations[pair["a"]], observations[pair["b"]]
            try:
                xyz, rgb, method = register_pair(store, pair, a, b, anchors)
            except INVALID_INPUT as error:
                LOG.info("Skipping pair %s: %s", pair["id"], error)
                continue
            groups[a["verified_level"]].append((xyz, rgb))
            used.update({o["id"]: o["revision"] for o in (a, b)})
            edges[pair["id"]] = method
            points += len(xyz)
        layer, addition, cell, cells = make_layer(groups)
        master = Path(scene).read_bytes()
        layer_bytes = encoded(layer)
        provenance = {
            "schema": 1,
            "sources": used,
            "pairs": edges,
            "source_count": len(used),
            "pair_count": len(edges),
            "point_count": points,
            "voxel_count": cells,
            "voxel_m": cell,
            "levels": sorted(groups),
            "master_sha256": digest(master),
            "layer_sha256": digest(layer_bytes),
        }
        geometry = master + (b"\n" + addition.encode() if addition else b"")
        version = digest(encoded(provenance) + hashlib.sha256(geometry).digest())
        dest = releases / version
        temp = Path(work)
        if not dest.exists():
            stage = temp / "release"
            stage.mkdir(mode=0o700)
            (stage / "campus.forma").write_bytes(geometry)
            (stage / "layer.json").write_bytes(layer_bytes)
            expected_points = {
                tuple(row[:3]) for floor in layer["levels"].values() for row in floor
            }
            export_full(stage / "campus.forma", forma, stage / "campus.glb", expected_points)
            manifest = dict(
                provenance,
                version=version,
                glb_sha256=digest((stage / "campus.glb").read_bytes()),
                created_at=datetime.now(UTC).isoformat(),
            )
            (stage / "manifest.json").write_bytes(encoded(manifest))
            os.rename(stage, dest)
        else:
            manifest = json.loads((dest / "manifest.json").read_bytes())
            if (
                manifest.get("version") != version
                or any(manifest.get(k) != v for k, v in provenance.items())
                or not (dest / "campus.glb").is_file()
                or (dest / "campus.forma").read_bytes() != geometry
                or (
                    manifest.get("glb_sha256")
                    and digest((dest / "campus.glb").read_bytes())
                    != manifest["glb_sha256"]
                )
                or digest((dest / "layer.json").read_bytes())
                != provenance["layer_sha256"]
            ):
                raise ValueError("Immutable release failed integrity check")
        select(store, root, manifest, temp)
        return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--scene", required=True, type=Path)
    parser.add_argument("--forma", required=True, type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    manifest = build_model(Store(args.data), args.scene, args.forma)
    print(
        json.dumps(
            {
                key: manifest[key]
                for key in (
                    "version",
                    "source_count",
                    "pair_count",
                    "point_count",
                    "voxel_count",
                )
            }
        )
    )


if __name__ == "__main__":
    main()
