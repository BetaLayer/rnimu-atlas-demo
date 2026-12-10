"""Planar mosaics and a scale-free sparse reconstruction when parallax is measurable."""

from pathlib import Path
import cv2
import numpy as np

from .features import apply_h, corners, correspond, decode, planar, same_view, support


def intrinsics(frame, focal=None):
    w, h = frame.size
    fx = max(w, h) * 0.9 if focal is None else float(focal) * w / frame.original_size[0]
    if not np.isfinite(fx) or not 0.1 * max(w, h) <= fx <= 10 * max(w, h):
        raise ValueError("Focal length outside supported pixel range")
    return np.array(
        [[fx, 0, (w - 1) / 2], [0, fx, (h - 1) / 2], [0, 0, 1.0]], np.float64
    )


def normalize(p, K):
    return cv2.undistortPoints(
        np.asarray(p, np.float64).reshape(-1, 1, 2), K, None
    ).reshape(-1, 2)


def sparse_geometry(a, b, pa, pb, focal_a, focal_b):
    if len(pa) < 25:
        return None
    K1, K2 = intrinsics(a, focal_a), intrinsics(b, focal_b)
    na, nb = normalize(pa, K1), normalize(pb, K2)
    I = np.eye(3)
    focal = (K1[0, 0] + K2[0, 0]) / 2
    E, mask = cv2.findEssentialMat(
        na, nb, I, method=cv2.RANSAC, prob=0.999, threshold=1.6 / focal
    )
    if E is None or E.shape != (3, 3) or mask is None:
        return None
    n, R, t, mask = cv2.recoverPose(E, na, nb, I, mask=mask)
    inliers = mask.ravel().astype(bool)
    if n < max(22, 0.45 * len(pa)):
        return None
    aa, bb = na[inliers], nb[inliers]
    P, Q = np.c_[I, np.zeros(3)], np.c_[R, t]
    homogeneous = cv2.triangulatePoints(P, Q, aa.T, bb.T)
    with np.errstate(divide="ignore", invalid="ignore"):
        X = (homogeneous[:3] / homogeneous[3]).T
        X2 = X @ R.T + t.ravel()
        error_a = np.linalg.norm(X[:, :2] / X[:, 2, None] - aa, axis=1) * K1[0, 0]
        error_b = np.linalg.norm(X2[:, :2] / X2[:, 2, None] - bb, axis=1) * K2[0, 0]
        center = (-R.T @ t).ravel()
        other = X - center
        cos = (X * other).sum(axis=1) / (
            np.linalg.norm(X, axis=1) * np.linalg.norm(other, axis=1)
        )
        angles = np.degrees(np.arccos(np.clip(cos, -1, 1)))
    ok = (
        (X[:, 2] > 0)
        & (X2[:, 2] > 0)
        & (error_a < 2.6)
        & (error_b < 2.6)
        & (angles > 1.3)
        & (angles < 65)
    )
    pixels = pa[inliers][ok]
    spread, bins = support(pixels, a.size)
    if ok.sum() < 22 or spread < 0.075 or bins < 6 or np.median(angles[ok]) < 1.6:
        return None
    return (
        X[ok],
        pixels,
        pb[inliers][ok],
        R,
        t,
        {
            "inliers": int(ok.sum()),
            "match_count": len(pa),
            "median_parallax_deg": round(float(np.median(angles[ok])), 2),
            "median_reprojection_error_px": round(
                float(np.median(np.maximum(error_a, error_b)[ok])), 3
            ),
            "focal_source": "provided" if focal_a and focal_b else "approximate",
            "occupied_bins_a": bins,
            "support_a": round(spread, 4),
        },
    )


def render_mosaic(frames, transforms, destination):
    projected = []
    for frame, H in zip(frames, transforms):
        cs = corners(frame.size)
        denom = np.c_[cs, np.ones(4)] @ H[2]
        if np.any(np.sign(denom) != np.sign(denom[0])) or np.min(np.abs(denom)) < 1e-8:
            raise ValueError("Projection crosses the vanishing line")
        pts = apply_h(H, cs)
        if not np.isfinite(pts).all() or np.max(np.abs(pts)) > 12000:
            raise ValueError("Unbounded projection")
        if not cv2.isContourConvex(pts.astype(np.float32)):
            raise ValueError("Invalid projection quadrilateral")
        projected.append(pts)
    coords = np.concatenate(projected)
    low = np.floor(coords.min(axis=0))
    high = np.ceil(coords.max(axis=0)) + 1
    width, height = (high - low).astype(int)
    if (
        min(width, height) < 8
        or max(width, height) > 9000
        or width * height > 12_000_000
    ):
        raise ValueError("Mosaic exceeds the image canvas limit")
    shift = np.eye(3)
    shift[:2, 2] = -low
    # Feather overlap while retaining source pixels where only one view exists.
    acc = np.zeros((height, width, 3), np.float32)
    weights = np.zeros((height, width), np.float32)
    for frame, H in zip(frames, transforms):
        h, w = frame.image.shape[:2]
        yy, xx = np.ogrid[:h, :w]
        edge = np.minimum(np.minimum(xx + 1, w - xx), np.minimum(yy + 1, h - yy))
        local = np.minimum(edge.astype(np.float32) / 32.0, 1.0)
        mat = shift @ H
        weight = cv2.warpPerspective(local, mat, (width, height))
        values = cv2.warpPerspective(
            frame.image.astype(np.float32) * local[:, :, None], mat, (width, height)
        )
        acc += values
        weights += weight
    rgb = np.uint8(np.clip(acc / np.maximum(weights[:, :, None], 1e-7), 0, 255))
    # Let Python open Unicode paths, including Windows user profile directories.
    ok, encoded = cv2.imencode(".jpg", rgb, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise OSError("Could not write mosaic")
    Path(destination).write_bytes(encoded.tobytes())
    return [int(width), int(height)]


def write_cloud(path, points, pixels, frame):
    ix = np.clip(np.rint(pixels[:, 0]).astype(int), 0, frame.size[0] - 1)
    iy = np.clip(np.rint(pixels[:, 1]).astype(int), 0, frame.size[1] - 1)
    rgb = frame.image[iy, ix, ::-1]
    with path.open("w", encoding="ascii") as f:
        f.write(
            "ply\nformat ascii 1.0\ncomment first camera frame, arbitrary baseline length 1\n"
        )
        f.write(
            f"element vertex {len(points)}\nproperty float x\nproperty float y\nproperty float z\n"
        )
        f.write(
            "property uchar red\nproperty uchar green\nproperty uchar blue\nend_header\n"
        )
        for xyz, color in zip(points, rgb):
            f.write(
                " ".join(f"{v:.6f}" for v in xyz)
                + " "
                + " ".join(str(v) for v in color)
                + "\n"
            )


def match_pair(path_a, path_b, output_dir, *, focal_a=None, focal_b=None):
    a, b = decode(path_a), decode(path_b)

    def result(kind, reason, metrics=None, artifacts=None, **extra):
        return dict(
            kind=kind,
            reason=reason,
            metrics=metrics or {},
            artifacts=artifacts or {},
            **extra,
        )

    if a.digest == b.digest:
        return result("duplicate", "identical_bytes")
    if min(len(a.points), len(b.points)) < 24:
        return result("low_texture", "few_local_features")
    pa, pb = correspond(a, b)
    fit = planar(a, b, pa, pb)
    if fit is not None and same_view(a, b, fit[0]):
        return result("duplicate", "same_pixels_and_view", fit[2])
    if fit is not None and fit[2]["inlier_ratio"] >= 0.90:
        use_plane = True
    else:
        sparse = sparse_geometry(a, b, pa, pb, focal_a, focal_b)
        if sparse is not None:
            X, pixels, pixels_b, R, t, metrics = sparse
            if fit is not None:
                residual = np.linalg.norm(apply_h(fit[0], pixels) - pixels_b, axis=1)
                # A high fraction of geometrically valid non-homographic tracks is evidence of parallax.
                enough_off_plane = np.count_nonzero(residual > 4.0) >= max(
                    10, 0.15 * len(X)
                )
            else:
                enough_off_plane = True
            if enough_off_plane:
                out = Path(output_dir)
                out.mkdir(parents=True, exist_ok=True)
                write_cloud(out / "sparse.ply", X, pixels, a)
                return result(
                    "sparse_3d",
                    "two_view_parallax",
                    metrics,
                    {"points": "sparse.ply"},
                    relative_pose={
                        "R": R.tolist(),
                        "t": t.ravel().tolist(),
                        "scale": "arbitrary",
                    },
                )
        use_plane = fit is not None and fit[2]["inlier_ratio"] >= 0.58
    if use_plane:
        H, mask, metrics = fit
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        try:
            metrics["mosaic_size_px"] = render_mosaic(
                [a, b], [H, np.eye(3)], out / "mosaic.jpg"
            )
        except ValueError:
            return result("ambiguous", "unstable_mosaic_projection", metrics)
        return result(
            "planar",
            "geometric_overlap",
            metrics,
            {"mosaic": "mosaic.jpg"},
            H_a_to_b=H.tolist(),
            frame_sizes=[list(a.size), list(b.size)],
        )
    return result(
        "ambiguous" if len(pa) >= 15 else "unmatched",
        "insufficient_consistent_geometry",
        {"mutual_matches": len(pa)},
    )
