"""Register a sparse ASCII PLY to surveyed campus metres. Export an isolated Forma scene."""

import argparse
import hashlib
from itertools import combinations
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

import numpy as np

FRAME = "campus_xyz_y_up_m"


def read_cloud(path):
    if path.stat().st_size > 64 * 1024**2:
        raise ValueError("PLY exceeds 64 MiB")
    with path.open(encoding="ascii") as stream:
        if [stream.readline().strip() for _ in range(2)] != ["ply", "format ascii 1.0"]:
            raise ValueError("Expected ASCII PLY 1.0")
        names = []
        count = None
        for _ in range(128):
            tokens = stream.readline().split()
            if not tokens:
                raise ValueError("Broken PLY header")
            if tokens[0] in ("comment", "obj_info"):
                continue
            if (
                tokens[0] == "element"
                and len(tokens) == 3
                and tokens[1] == "vertex"
                and count is None
            ):
                count = int(tokens[2])
                if not 4 <= count <= 500_000:
                    raise ValueError("Expected 4–500000 vertices")
            elif tokens[0] == "property" and len(tokens) == 3 and count and tokens[2] not in names:
                names.append(tokens[2])
            elif tokens == ["end_header"]:
                break
            else:
                raise ValueError("Expected a vertex-only PLY with scalar properties")
        else:
            raise ValueError("PLY header too long")
        if count is None or not {"x", "y", "z"}.issubset(names):
            raise ValueError("PLY is missing XYZ")
        values = np.loadtxt(stream, dtype="float64", comments=None, ndmin=2)
    if values.shape != (count, len(names)) or not np.isfinite(values).all():
        raise ValueError("Invalid PLY rows or nonfinite value")
    xyz = values[:, [names.index(k) for k in ("x", "y", "z")]]
    colors = ["red", "green", "blue"]
    if any(k in names for k in colors):
        if not all(k in names for k in colors):
            raise ValueError("Incomplete RGB channels")
        rgb = values[:, [names.index(k) for k in colors]]
        if np.any((rgb < 0) | (rgb > 255) | (rgb != np.rint(rgb))):
            raise ValueError("RGB channels must be integers in [0,255]")
        rgb = rgb.astype(np.uint8)
    else:
        rgb = np.full((count, 3), 160, dtype=np.uint8)
    return xyz, rgb


def controls(rows, n, minimum):
    if not isinstance(rows, list) or not minimum <= len(rows) <= 32:
        raise ValueError(f"Provide {minimum}–32 records per control set")
    ids, targets = [], []
    for row in rows:
        if not isinstance(row, dict) or type(row.get("vertex")) is not int:
            raise ValueError("Each control requires a zero-based integer vertex")
        ids.append(row["vertex"])
        targets.append(row.get("xyz_m"))
    if min(ids) < 0 or max(ids) >= n or len(set(ids)) != len(ids):
        raise ValueError("Reused or missing vertex in controls")
    coords = np.asarray(targets, dtype=float)
    if coords.shape != (len(rows), 3) or not np.isfinite(coords).all():
        raise ValueError("Supply finite survey coordinates [X,Y,Z] in metres")
    return np.array(ids), coords


def well_spread(coords):
    s = np.linalg.svd(coords - coords.mean(axis=0), compute_uv=False)
    return s[0] > 1e-10 and s[1] >= 0.06 * s[0]


def fit_similarity(src, dst):
    # Proper-rotation Umeyama fit. Column convention in the report: y = s R x + t.
    a, b = src - src.mean(axis=0), dst - dst.mean(axis=0)
    if not well_spread(src) or not well_spread(dst):
        raise ValueError("Collinear or strongly elongated controls")
    u, singular, vt = np.linalg.svd(b.T @ a)
    sign = np.array([1.0, 1.0, 1.0 if np.linalg.det(u @ vt) >= 0 else -1.0])
    rot = (u * sign) @ vt
    scale = np.dot(singular, sign) / np.sum(a * a)
    return scale, rot, dst.mean(axis=0) - scale * rot @ src.mean(axis=0)


def apply(points, pose):
    scale, rot, translation = pose
    return scale * points @ rot.T + translation


def register(xyz, config):
    if not isinstance(config, dict) or config.get("frame") != FRAME:
        raise ValueError(f"Specify the survey coordinate frame {FRAME}")
    limits = np.asarray(config.get("scale_range_m_per_unit"), dtype=float)
    tol = float(config.get("max_residual_m", 0.15))
    if limits.shape != (2,) or not np.isfinite(limits).all() or not 0 < limits[0] < limits[1]:
        raise ValueError("An independent positive scale interval in m/unit is required")
    if not np.isfinite(tol) or not 0.001 <= tol <= 1:
        raise ValueError("Choose a survey residual limit between 0.001 and 1 metre")
    fit_ids, dst = controls(config.get("fit"), len(xyz), 4)
    check_ids, targets = controls(config.get("check"), len(xyz), 1)
    if set(fit_ids) & set(check_ids):
        raise ValueError("A held-out check cannot be used for fitting")
    src = xyz[fit_ids]
    needed = max(4, int(np.ceil(0.7 * len(fit_ids))))
    best_score, best_mask = None, None
    # Exhaustive 3-point samples make consensus deterministic at the small survey-control limit.
    for sample in combinations(range(len(src)), 3):
        choose = list(sample)
        try:
            pose = fit_similarity(src[choose], dst[choose])
        except ValueError:
            continue
        if not limits[0] <= pose[0] <= limits[1]:
            continue
        residual = np.linalg.norm(apply(src, pose) - dst, axis=1)
        mask = residual <= tol
        if mask.sum() < needed:
            continue
        score = (int(mask.sum()), -np.sum(np.square(np.minimum(residual, tol))))
        if best_score is None or score > best_score:
            best_score, best_mask = score, mask
    if best_mask is None:
        raise ValueError("No noncollinear consensus within the measured scale and residual bounds")
    mask = best_mask
    for _ in range(10):
        pose = fit_similarity(src[mask], dst[mask])
        residual = np.linalg.norm(apply(src, pose) - dst, axis=1)
        updated = residual <= tol
        if np.array_equal(mask, updated):
            break
        if updated.sum() < needed:
            raise ValueError("Insufficient consensus after refinement")
        mask = updated
    else:
        raise ValueError("Unstable consensus after refinement")
    scale, rot, translation = pose
    if not limits[0] <= scale <= limits[1]:
        raise ValueError("Refined scale is outside the independently measured interval")
    inliers = dst[mask]
    spread = np.linalg.svd(inliers - inliers.mean(axis=0), compute_uv=False)
    if spread[1] / np.sqrt(len(inliers)) < 2 * tol:
        raise ValueError("Second control dimension is too short for the declared survey precision")
    for arr in (inliers, targets):
        if len(arr) > 1:
            distance = np.linalg.norm(arr[:, None, :] - arr[None, :, :], axis=2)
            if np.min(distance[np.triu_indices(len(arr), k=1)]) < 2 * tol:
                raise ValueError("Coincident survey landmarks cannot supply independent evidence")
    if np.min(np.linalg.norm(targets[:, None, :] - inliers[None, :, :], axis=2)) < 3 * tol:
        raise ValueError("Held-out location is too close to a fit landmark")
    held = np.linalg.norm(apply(xyz[check_ids], pose) - targets, axis=1)
    if np.any(held > tol):
        raise ValueError("Held-out survey check exceeds the residual limit")
    registered = apply(xyz, pose)
    if not np.isfinite(registered).all() or np.max(np.abs(registered)) > 1e5:
        raise ValueError("Invalid or out-of-range campus coordinates")
    return registered, {
        "frame": FRAME,
        "scale_m_per_unit": float(scale),
        "rotation_rows": rot.tolist(),
        "translation_m": translation.tolist(),
        "max_residual_m": tol,
        "scale_interval_m_per_unit": limits.tolist(),
        "fit_vertices": fit_ids.tolist(),
        "fit_inlier_vertices": fit_ids[mask].tolist(),
        "fit_outlier_vertices": fit_ids[~mask].tolist(),
        "fit_residuals_m": residual.tolist(),
        "inlier_rms_m": float(np.sqrt(np.mean(residual[mask] ** 2))),
        "check_vertices": check_ids.tolist(),
        "check_residuals_m": held.tolist(),
        "control_bounds_xyz_m": [inliers.min(axis=0).tolist(), inliers.max(axis=0).tolist()],
        "cloud_bounds_xyz_m": [registered.min(axis=0).tolist(), registered.max(axis=0).tolist()],
    }


def marker_scene(xyz, rgb, cell, *, instances=False):
    if not np.isfinite(cell) or not 0.02 <= cell <= 2:
        raise ValueError("Voxel width must be 0.02–2 m")
    voxels, inv, counts = np.unique(
        np.floor(xyz / cell).astype(np.int64), axis=0, return_inverse=True, return_counts=True
    )
    inv = inv.ravel()
    if len(voxels) > 16000:
        raise ValueError("More than 16000 preview cells. Increase --voxel-m or crop the source")
    centers = (voxels + 0.5) * cell
    # Match the campus conversion: native Forma X, Y, Z = GLB/world X, -Z, Y.
    pts = centers[:, [0, 2, 1]].copy()
    pts[:, 1] *= -1
    means = np.column_stack([np.bincount(inv, weights=rgb[:, i]) / counts for i in range(3)])
    groups = (means // 64).astype(int) @ np.array([16, 4, 1])
    edge = cell * 0.42
    lines = [
        "# Metric survey samples, editable marker boxes. Forma coordinate system is Z-up.",
        'units("m")',
    ]
    if instances:
        # Instancing keeps the complete editable survey in one Forma statement.
        # The campus itself already occupies 4080 of Forma 0.4.5's 4096 statements.
        lines.append("_atlas_photo_markers = [")
    batches = 0
    for material in np.unique(groups):
        selected = pts[groups == material]
        col = means[groups == material].mean(axis=0) / 255
        color = ",".join(f"{v:.5f}" for v in col)
        batch_size = len(selected) if instances else 125
        for start in range(0, len(selected), batch_size):
            pos = ",".join(
                "(" + ",".join(f"{v:.6f}" for v in pt) + ")" for pt in selected[start : start + batch_size]
            )
            if instances:
                lines.append(
                    f'  inst(mat(box({edge:.6f},{edge:.6f},{edge:.6f}),'
                    f'"survey_{material}",color=({color})),at=[{pos}],'
                    f'group="Registered_samples",name="atlas_metric_voxel_{material}"),'
                )
            else:
                lines.append(
                    f'samples_{material}_{start // 125} = box({edge:.6f},{edge:.6f},{edge:.6f},at=[{pos}]) | mat("survey_{material}",color=({color})) | group("Registered_samples")'
                )
            batches += 1
    if instances:
        lines[-1] = lines[-1].removesuffix(",")
        lines.append("]")
    return "\n".join(lines) + "\n", len(voxels), batches


def export(cloud, landmarks, out, forma, cell):
    if out.exists():
        raise ValueError("Choose a new output directory")
    xyz, rgb = read_cloud(cloud)
    source_hash = hashlib.sha256(cloud.read_bytes()).hexdigest()
    config = json.loads(landmarks.read_text())
    if isinstance(config, dict) and "ply_sha256" in config and config["ply_sha256"] != source_hash:
        raise ValueError("Survey references a different source PLY hash")
    registered, report = register(xyz, config)
    scene, voxels, parts = marker_scene(registered, rgb, cell)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        stage = Path(temp) / "result"
        stage.mkdir()
        (stage / "cloud.forma").write_text(scene)
        with (stage / "cloud-metric.ply").open("w", encoding="ascii") as stream:
            stream.write("ply\nformat ascii 1.0\ncomment campus XYZ, Y-up, metres\n")
            stream.write(
                f"element vertex {len(xyz)}\nproperty double x\nproperty double y\nproperty double z\n"
            )
            stream.write(
                "property uchar red\nproperty uchar green\nproperty uchar blue\nend_header\n"
            )
            np.savetxt(stream, np.column_stack([registered, rgb]), fmt="%.8f %.8f %.8f %d %d %d")
        result = subprocess.run(
            [
                str(forma),
                "eval",
                "--json",
                "--scene",
                "--strict",
                "--out",
                str(stage / "cloud.glb"),
                str(stage / "cloud.forma"),
            ],
            capture_output=True,
            text=True,
            timeout=180,
            check=True,
        )
        strict = json.loads(result.stdout)
        if not strict.get("ok") or strict.get("warnings") or len(strict["parts"]) != parts:
            raise ValueError("Forma did not confirm the entire point-marker layer")
        for detail in strict["parts"].values():
            if (
                not detail["watertight"]
                or not detail["consistent_winding"]
                or detail["degenerate_faces"]
            ):
                raise ValueError("Forma marker geometry failed the strict surface checks")
        report.update(
            {
                "output_points": len(xyz),
                "model_voxels": voxels,
                "voxel_m": cell,
                "forma_strict_parts": parts,
                "input_ply_sha256": source_hash,
                "control_file_sha256": hashlib.sha256(landmarks.read_bytes()).hexdigest(),
            }
        )
        (stage / "registration.json").write_text(
            json.dumps(report, indent=2, allow_nan=False) + "\n"
        )
        stage.rename(out)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cloud", type=Path)
    parser.add_argument("controls", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--voxel-m",
        type=float,
        default=0.15,
        help="Display grid spacing in metres; metric PLY keeps every observation",
    )
    parser.add_argument("--forma", default=shutil.which("forma") or "forma")
    args = parser.parse_args()
    try:
        report = export(args.cloud, args.controls, args.output, args.forma, args.voxel_m)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        parser.exit(2, f"Export declined: {error}\n")
    print(
        f"{args.output}: {report['output_points']} points, scale {report['scale_m_per_unit']:.6g} m/unit, {report['model_voxels']} editable marker cells"
    )


if __name__ == "__main__":
    main()
