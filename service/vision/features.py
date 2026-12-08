"""Bounded image preparation and mutually distinctive SIFT correspondences."""

from dataclasses import dataclass
from functools import lru_cache
import hashlib
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

# A web request handles a small image pair; avoid oversubscribing concurrent workers.
cv2.setNumThreads(1)
MAX_PIXELS = 36_000_000


@dataclass
class Frame:
    image: np.ndarray | None
    size: tuple
    points: np.ndarray
    desc: np.ndarray
    phash: str
    digest: str
    original_size: tuple


def image_hash(gray):
    tile = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    coeff = cv2.dct(tile)[:8, :8].ravel()
    bits = coeff > np.median(coeff[1:])
    return np.packbits(bits).tobytes().hex()


def decode(path, limit=1400):
    path = Path(path)
    if path.suffix.lower() == ".npz":
        with np.load(path, allow_pickle=False) as data:
            return Frame(
                None,
                tuple(data["size"]),
                data["points"],
                data["desc"],
                str(data["phash"]),
                str(data["digest"]),
                tuple(data["original_size"]),
            )
    with Image.open(path) as original:
        if original.width * original.height > MAX_PIXELS:
            raise ValueError("Image exceeds the decoded pixel limit")
        im = ImageOps.exif_transpose(original).convert("RGB")
        original_size = im.size
        im.thumbnail((limit, limit), Image.Resampling.LANCZOS)
        rgb = np.asarray(im)
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    sift = cv2.SIFT_create(nfeatures=3200, contrastThreshold=0.027)
    kp, desc = sift.detectAndCompute(gray, None)
    if not kp:
        desc = np.zeros((0, 128), np.float32)
    points = np.float32([key.pt for key in kp]).reshape(-1, 2)
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 128), b""):
            digest.update(chunk)
    return Frame(
        bgr,
        (gray.shape[1], gray.shape[0]),
        points,
        desc,
        image_hash(gray),
        digest.hexdigest(),
        original_size,
    )


@lru_cache(maxsize=12)
def _reference(path, size, version):
    return decode(path, 2400)


def reference(path):
    p = Path(path)
    stat = p.stat()
    return _reference(str(p.resolve()), stat.st_size, stat.st_mtime_ns)


def save_reference(path, out):
    ref = reference(path)
    np.savez_compressed(
        out,
        size=ref.size,
        points=ref.points,
        desc=ref.desc,
        original_size=ref.original_size,
        phash=ref.phash,
        digest=ref.digest,
    )


def fingerprint(path):
    frame = decode(path)
    return {"sha256": frame.digest, "phash": frame.phash, "features": len(frame.points)}


def near_duplicate(hash1, hash2):
    if not hash1 or not hash2 or len(hash1) != 16 or len(hash2) != 16:
        return False
    return (int(hash1, 16) ^ int(hash2, 16)).bit_count() <= 4


def correspond(a, b):
    if min(len(a.desc), len(b.desc)) < 10:
        return np.empty((0, 2), np.float32), np.empty((0, 2), np.float32)
    bf = cv2.BFMatcher(cv2.NORM_L2)

    def distinctive(src, dst):
        pairs = bf.knnMatch(src.desc, dst.desc, k=2)
        return {
            one.queryIdx: one.trainIdx
            for one, two in pairs
            if one.distance < 0.72 * two.distance
        }

    forward, reverse = distinctive(a, b), distinctive(b, a)
    pairs = [(i, j) for i, j in forward.items() if reverse.get(j) == i]
    if not pairs:
        return np.empty((0, 2), np.float32), np.empty((0, 2), np.float32)
    first, second = zip(*pairs)
    return a.points[list(first)], b.points[list(second)]


def support(points, size):
    if len(points) < 3:
        return 0.0, 0
    normalized = np.asarray(points, np.float32) / np.float32(size)
    area = cv2.contourArea(cv2.convexHull(normalized))
    grid = np.clip(np.floor(normalized * 4).astype(int), 0, 3)
    return float(area), len(set(map(tuple, grid)))


def apply_h(H, points):
    a = np.c_[points, np.ones(len(points))] @ H.T
    with np.errstate(divide="ignore", invalid="ignore"):
        return a[:, :2] / a[:, 2, None]


def corners(size):
    w, h = size
    return np.float64([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])


def planar(a, b, pa, pb, anchor=False):
    if len(pa) < 12:
        return None
    H, mask = cv2.findHomography(
        pa, pb, cv2.RANSAC, 3.0, maxIters=3000, confidence=0.999
    )
    if H is None or mask is None or abs(np.linalg.det(H)) < 1e-12:
        return None
    forward = np.linalg.norm(apply_h(H, pa) - pb, axis=1)
    reverse = np.linalg.norm(apply_h(np.linalg.inv(H), pb) - pa, axis=1)
    # Reverse error is in reference pixels. Size-normalise when a detailed reference
    # covers only a portion of the photograph.
    errors = 0.5 * (forward + reverse * max(b.size) / max(a.size))
    good = mask.ravel().astype(bool) & np.isfinite(errors) & (errors < 4.0)
    n = int(good.sum())
    if n < 12:
        return None
    spread_a, bins_a = support(pa[good], a.size)
    spread_b, bins_b = support(pb[good], b.size)
    # The anchor only needs to span the *visible* slice, e.g. one third of a mural.
    if (
        min(spread_a, spread_b) < (0.025 if anchor else 0.052)
        or min(bins_a, bins_b) < 4
    ):
        return None
    if n / len(pa) < (0.32 if anchor else 0.43):
        return None
    sample = pa[good].mean(axis=0)
    oriented = apply_h(H, np.array([sample, sample + [5, 0], sample + [0, 5]]))
    d, e = oriented[1] - oriented[0], oriented[2] - oriented[0]
    if d[0] * e[1] - d[1] * e[0] <= 0:
        return None
    return (
        H,
        good,
        {
            "inliers": n,
            "match_count": len(pa),
            "inlier_ratio": round(n / len(pa), 4),
            "median_symmetric_error_px": round(float(np.median(errors[good])), 3),
            "support_a": round(spread_a, 4),
            "support_b": round(spread_b, 4),
            "occupied_bins_a": bins_a,
            "occupied_bins_b": bins_b,
        },
    )


def same_view(a, b, H):
    if not near_duplicate(a.phash, b.phash):
        return False
    na, nb = corners(a.size), corners(b.size)
    fitted = apply_h(H, na)
    return bool(
        np.all(np.linalg.norm((fitted - nb) / np.float64(b.size), axis=1) < 0.035)
    )
