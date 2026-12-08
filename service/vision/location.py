"""Estimate camera poses against curator anchors in model metres, independent of the claim."""

from itertools import combinations
import json
from pathlib import Path
import cv2
import numpy as np

from .features import apply_h, corners, correspond, decode, planar, reference, same_view
from .pairs import intrinsics


def campus_anchors(project_root=None):
    """Load only the two attributed, packaged reference descriptor sets."""
    here = Path(__file__).resolve().parents[1] / "anchors"
    anchors = json.loads((here / "campus-extra.json").read_text(encoding="utf-8"))
    for anchor in anchors:
        name = anchor["path"]
        if Path(name).name != name or Path(name).suffix != ".npz":
            raise ValueError("Invalid packaged reference")
        anchor["path"] = str(here / name)
    return anchors


def world_points(ref, anchor, keypoints):
    q = np.asarray(anchor["quad_xyz"], np.float64)
    if q.shape != (4, 3) or not np.isfinite(q).all():
        raise ValueError("Anchor needs four 3D corners in TL TR BR BL order")
    ex = q[1] - q[0]
    ex = ex / np.linalg.norm(ex)
    raw = q[3] - q[0]
    ey = raw - ex * np.dot(raw, ex)
    ey = ey / np.linalg.norm(ey)
    ez = np.cross(ex, ey)
    B = np.stack([ex, ey, ez], axis=1)
    local = (q - q[0]) @ B
    if np.max(np.abs(local[:, 2])) > 0.05:
        raise ValueError("Anchor vertices are not coplanar")
    H = cv2.getPerspectiveTransform(
        corners(ref.size).astype(np.float32), local[:, :2].astype(np.float32)
    )
    xy = apply_h(H, keypoints)
    return np.c_[xy, np.zeros(len(xy))], B, q[0]


def locate(ref, frame, anchor, pa, pb, calibration):
    obj, B, origin = world_points(ref, anchor, pa)
    if len(obj) > 160:
        take = np.linspace(0, len(obj) - 1, 160).astype(int)
        obj = obj[take]
        pb = pb[take]
    # The capture focal length is optional. Profile the uncalibrated focal length
    # instead of turning a guessed field of view into a metric observation.
    calibrated = calibration and calibration.get("focal_px") is not None
    if calibrated:
        focals = [float(calibration["focal_px"])]
    else:
        focals = max(frame.original_size) * np.geomspace(0.42, 2.1, 13)
    solutions = []
    for focal in focals:
        K = intrinsics(frame, focal)
        ok, rvs, tvs, _ = cv2.solvePnPGeneric(
            obj, np.asarray(pb, np.float64), K, None, flags=cv2.SOLVEPNP_IPPE
        )
        if not ok:
            continue
        for rv, tv in zip(rvs, tvs):
            if not np.isfinite(rv).all() or not np.isfinite(tv).all():
                continue
            rv, tv = cv2.solvePnPRefineLM(obj, pb, K, None, rv, tv)
            R = cv2.Rodrigues(rv)[0]
            positive = (obj @ R.T + tv.ravel())[:, 2]
            if np.min(positive) < 0.08:
                continue
            proj = cv2.projectPoints(obj, rv, tv, K, None)[0][:, 0, :]
            error = float(np.sqrt(np.mean(np.sum((proj - pb) ** 2, axis=1))))
            center = origin + B @ (-R.T @ tv.ravel())
            forward = B @ R.T @ np.array([0, 0, 1.0])
            # All references list visible corners clockwise in pixel space.
            # The physical front is the negative normal of that corner ordering.
            if np.dot(center - origin, B[:, 2]) > -0.03:
                continue
            solutions.append((error, center, forward, float(focal)))
    return summarize_pose(solutions, calibrated, anchor.get("model_uncertainty_m", 0.0))


def summarize_pose(solutions, calibrated, model_error):
    if not solutions:
        return None
    solutions.sort(key=lambda s: s[0])
    best, center, forward, focal = solutions[0]
    if best > 3.5:
        return None
    surviving = [v for v in solutions if v[0] <= best + 0.65]
    positions = np.array([v[1] for v in surviving])
    radius = max(0.65, float(np.max(np.linalg.norm(positions - center, axis=1))) + 0.4)
    radius += max(0.0, float(model_error))
    heading = float(np.degrees(np.arctan2(forward[0], forward[2])) % 360.0)
    return {
        "x": float(center[0]),
        "y": float(center[1]),
        "z": float(center[2]),
        "heading": heading,
        "uncertainty_m": round(radius, 3),
        "rms_px": round(best, 3),
        "focal_px": round(focal, 2),
        "focal_source": "calibrated" if calibrated else "profiled",
        "candidate_centers": positions.tolist(),
    }


def joint_pose(frame, anchors, correspondences, calibration):
    """Refine the multi-surface solution, requiring inliers from every selected surface."""
    objects, images, labels = [], [], []
    for index, anchor in enumerate(anchors):
        obj, pix = correspondences[anchor["id"]]
        subset = np.linspace(0, len(obj) - 1, min(70, len(obj)), dtype=int)
        objects.extend(obj[subset])
        images.extend(pix[subset])
        labels.extend([index] * len(subset))
    obj = np.asarray(objects, np.float64)
    pix = np.asarray(images, np.float64)
    labels = np.asarray(labels)
    origin = np.mean(obj, axis=0)
    obj -= origin
    known = calibration and calibration.get("focal_px") is not None
    focals = (
        [float(calibration["focal_px"])]
        if known
        else max(frame.original_size) * np.geomspace(0.42, 2.1, 29)
    )
    solutions = []
    for focal in focals:
        K = intrinsics(frame, focal)
        ok, rv, tv, inliers = cv2.solvePnPRansac(
            obj,
            pix,
            K,
            None,
            iterationsCount=160,
            reprojectionError=3.0,
            confidence=0.999,
            flags=cv2.SOLVEPNP_EPNP,
        )
        if not ok or inliers is None:
            continue
        ii = inliers.ravel()
        retained = np.bincount(labels[ii], minlength=len(anchors))
        if np.any(retained < np.maximum(10, 0.6 * np.bincount(labels))):
            continue
        rv, tv = cv2.solvePnPRefineLM(obj[ii], pix[ii], K, None, rv, tv)
        R = cv2.Rodrigues(rv)[0]
        if np.min((obj @ R.T + tv.ravel())[:, 2]) < 0.08:
            continue
        reproj = cv2.projectPoints(obj, rv, tv, K, None)[0][:, 0, :]
        errors = np.linalg.norm(reproj - pix, axis=1)
        # Re-evaluate the *same* observations at every focal value. Omitting hard
        # points separately for each hypothesis would bias focal selection.
        score = float(np.sqrt(np.mean(np.minimum(errors, 5.0) ** 2)))
        center = origin - R.T @ tv.ravel()
        solutions.append((score, center, R.T[:, 2], float(focal)))
    pose = summarize_pose(
        solutions, known, max(a.get("model_uncertainty_m", 0.0) for a in anchors)
    )
    if pose:
        pose["method"] = "joint_non_coplanar_pnp"
        pose["contributing_anchors"] = [a["id"] for a in anchors]
    return pose


def _verdict(parent, status, reason, pose=None):
    return {**parent, "status": status, "reason": reason, "pose": pose}


def analyze(image_path, claim, anchors, output_dir=None, *, calibration=None):
    """Assess one camera claim. Only server-controlled calibration and anchors are used for estimation.

    An isolated plane can disprove a label but cannot authenticate a viewpoint
    against cropped printed copies/replayed murals. Verification requires two
    geometrically distinct surfaces, or a separately documented curator check.
    """
    frame = decode(image_path)
    base = {"matches": [], "artifacts": {}}
    if len(frame.points) < 24:
        return _verdict(base, "low_texture", "few_local_features")
    candidates = []
    correspondences = {}
    for anchor in anchors:
        ref = reference(anchor["path"])
        if ref.digest == frame.digest:
            return _verdict(base, "duplicate", "exact_reference_copy")
        pa, pb = correspond(ref, frame)
        fit = planar(ref, frame, pa, pb, anchor=True)
        if fit is None:
            continue
        H, used, metrics = fit
        if same_view(ref, frame, H):
            return _verdict(base, "duplicate", "near_reference_copy")
        metrics = {
            **metrics,
            "anchor_id": str(anchor["id"]),
            "surface_id": str(anchor.get("surface_id", anchor["id"])),
        }
        pose = locate(ref, frame, anchor, pa[used], pb[used], calibration)
        base["matches"].append(metrics)
        if pose is not None:
            candidates.append((anchor, pose))
            local, basis, origin = world_points(ref, anchor, pa[used])
            correspondences[anchor["id"]] = (origin + local @ basis.T, pb[used])
    if not candidates:
        return _verdict(
            base,
            "uncertain",
            "no_metric_pose" if base["matches"] else "no_verified_reference_match",
        )
    candidates.sort(key=lambda pair: (pair[1]["uncertainty_m"], pair[1]["rms_px"]))
    anchor, chosen = candidates[0]
    center = lambda p: np.array([p["x"], p["y"], p["z"]])

    def normal(a):
        q = np.array(a["quad_xyz"], float)
        n = np.cross(q[1] - q[0], q[3] - q[0])
        return n / max(np.linalg.norm(n), 1e-10)

    comparable = [(a, p) for a, p in candidates if p["uncertainty_m"] <= 5.0]
    conflicting = False
    for (a, p), (b, q) in combinations(comparable, 2):
        if np.linalg.norm(center(p) - center(q)) > max(
            4, p["uncertainty_m"] + q["uncertainty_m"]
        ):
            conflicting = True
    public = {k: v for k, v in chosen.items() if k != "candidate_centers"}
    if conflicting:
        return _verdict(base, "ambiguous", "trusted_anchor_poses_disagree", public)
    independent_pair = next(
        (
            (a, b)
            for (a, p), (b, q) in combinations(candidates, 2)
            if a.get("surface_id", a["id"]) != b.get("surface_id", b["id"])
            and a.get("reference_group", a["id"]) != b.get("reference_group", b["id"])
            and abs(normal(a) @ normal(b)) < 0.94
        ),
        None,
    )
    independent = False
    if independent_pair:
        fused = joint_pose(frame, independent_pair, correspondences, calibration)
        if fused is None:
            return _verdict(base, "ambiguous", "trusted_anchor_poses_disagree", public)
        if any(
            np.linalg.norm(center(fused) - center(candidate))
            > 2.0 + candidate["uncertainty_m"]
            for _, candidate in comparable
        ):
            return _verdict(base, "ambiguous", "trusted_anchor_poses_disagree", public)
        chosen = fused
        public = {k: v for k, v in chosen.items() if k != "candidate_centers"}
        independent = True
    # Scope is determined by the camera envelope, never by the floor label of the object.
    volume = anchor.get("camera_volume", {})
    coords = np.array(chosen["candidate_centers"])
    margin = min(0.8, max(0.0, float(anchor.get("model_uncertainty_m", 0.0)) * 0.5))
    inside_volume = bool(
        volume
        and np.all(coords >= np.array(volume["min"]) + margin)
        and np.all(coords <= np.array(volume["max"]) - margin)
    )
    if inside_volume:
        public.update({"zone": volume.get("zone"), "floor": volume.get("floor")})
    claim = claim or {}
    inconsistent_floor = (
        inside_volume
        and claim.get("floor") is not None
        and volume.get("floor") is not None
        and str(claim["floor"]) != str(volume["floor"])
    )
    inconsistent_zone = (
        inside_volume
        and claim.get("zone") is not None
        and claim["zone"] != volume.get("zone")
    )
    evidence_conflict = inconsistent_floor or inconsistent_zone
    if claim.get("x") is not None and claim.get("z") is not None:
        residual = np.linalg.norm(
            coords[:, [0, 2]] - np.array([float(claim["x"]), float(claim["z"])]), axis=1
        )
        public["claim_horizontal_error_m"] = round(
            float(
                np.linalg.norm(
                    center(chosen)[[0, 2]] - [float(claim["x"]), float(claim["z"])]
                )
            ),
            2,
        )
        tolerance = np.clip(float(claim.get("accuracy_m", 3.0)), 1, 8)
        model_error = max(0.0, float(anchor.get("model_uncertainty_m", 0.0)))
        if np.min(residual) > max(6.0, 2 * tolerance) + model_error:
            evidence_conflict = True
    else:
        residual = None
    bad_heading = False
    if claim.get("heading") is not None and chosen["uncertainty_m"] < 4.0:
        angle = abs((float(claim["heading"]) - chosen["heading"] + 180) % 360 - 180)
        public["claim_heading_error_deg"] = round(angle, 2)
        bad_heading = angle > 95.0
    if evidence_conflict or bad_heading:
        return _verdict(base, "quarantine", "claim_conflicts_with_visual_pose", public)
    # Distinct photo files or accounts showing the same flat wall are one surface.
    if not independent:
        return _verdict(base, "uncertain", "single_surface_or_unresolved_depth", public)
    if (
        not inside_volume
        or chosen["uncertainty_m"] > 3.5
        or residual is None
        or np.median(residual) > 4.0
    ):
        return _verdict(base, "uncertain", "position_or_level_needs_review", public)
    if public.get("claim_heading_error_deg", 0) > 35:
        return _verdict(base, "uncertain", "heading_needs_review", public)
    return _verdict(base, "verified", "independent_surface_poses_agree", public)
