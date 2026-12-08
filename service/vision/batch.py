"""Small-group planar registration. Local image geometry is independent of claims."""

from collections import defaultdict, deque
from itertools import combinations
from pathlib import Path
import numpy as np

from .features import apply_h, corners, correspond, decode, planar, same_view
from .pairs import render_mosaic


def propagate(nodes, edges, frame_sizes):
    """Build a maximum-inlier spanning tree, then check every remaining edge independently."""
    degree = {
        i: sum(e["inliers"] for e in edges if i in (e["a"], e["b"])) for i in nodes
    }
    root = max(sorted(nodes), key=degree.get)
    transforms = {root: np.eye(3)}
    used = set()
    ordered = sorted(edges, key=lambda e: -e["inliers"])
    while len(transforms) < len(nodes):
        add = next(
            (e for e in ordered if (e["a"] in transforms) != (e["b"] in transforms)),
            None,
        )
        if add is None:
            raise ValueError("Disconnected component")
        a, b, H = add["a"], add["b"], add["H"]
        if b in transforms:
            transforms[a] = transforms[b] @ H
        else:
            transforms[b] = transforms[a] @ np.linalg.inv(H)
        used.add((a, b))
    residuals = []
    for edge in ordered:
        a, b = edge["a"], edge["b"]
        if (a, b) in used:
            continue
        # Compare projections at measured correspondences rather than extrapolating beyond overlap.
        pred = apply_h(np.linalg.inv(transforms[b]) @ transforms[a], edge["points"])
        direct = apply_h(edge["H"], edge["points"])
        norm = np.linalg.norm(pred - direct, axis=1) / max(frame_sizes[b])
        if not np.isfinite(norm).all():
            raise ValueError("Unstable cycle projection")
        residuals.append(float(np.quantile(norm, 0.9)))
    return transforms, root, residuals


def assemble(image_paths, output_dir):
    """Return one bounded local mosaic per coherent component; never mix disconnected views.

    Positions in the result are indices in the caller's ordered image list.
    Two-view or chain-only solutions are explicitly labelled provisional.
    """
    if not 2 <= len(image_paths) <= 12:
        raise ValueError("A batch must contain between 2 and 12 images")
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    frames = [decode(p, 1100) for p in image_paths]
    indexed = range(len(frames))
    duplicates = {}
    edges = []
    for i, j in combinations(indexed, 2):
        if i in duplicates or j in duplicates:
            continue
        a, b = frames[i], frames[j]
        if a.digest == b.digest:
            duplicates[j] = i
            continue
        pa, pb = correspond(a, b)
        fit = planar(a, b, pa, pb)
        if fit is None:
            continue
        H, used, m = fit
        if same_view(a, b, H):
            duplicates[j] = i
            continue
        if m["inlier_ratio"] >= 0.76 and m["inliers"] >= 18:
            edges.append(
                {"a": i, "b": j, "H": H, "inliers": m["inliers"], "points": pa[used]}
            )
    edges = [e for e in edges if e["a"] not in duplicates and e["b"] not in duplicates]
    adj = defaultdict(set)
    for e in edges:
        adj[e["a"]].add(e["b"])
        adj[e["b"]].add(e["a"])
    remaining = set(indexed) - set(duplicates)
    result = {"duplicates": duplicates, "components": [], "unmatched": []}
    while remaining:
        first = min(remaining)
        nodes = {first}
        queue = deque([first])
        while queue:
            for n in sorted(adj[queue.popleft()] - nodes):
                nodes.add(n)
                queue.append(n)
        remaining -= nodes
        if len(nodes) == 1:
            result["unmatched"].append(first)
            continue
        local = [e for e in edges if e["a"] in nodes and e["b"] in nodes]
        transforms, root, cycles = propagate(nodes, local, [f.size for f in frames])
        part = {
            "images": sorted(nodes),
            "reference": root,
            "pairs": len(local),
            "cycle_checks": len(cycles),
            "max_cycle_disagreement_fraction": max(cycles, default=None),
            "artifacts": {},
        }
        if cycles and max(cycles) > 0.012:
            part["status"] = "inconsistent_cycle"
        else:
            name = f"mosaic-{first}.jpg"
            try:
                render_mosaic(
                    [frames[i] for i in sorted(nodes)],
                    [transforms[i] for i in sorted(nodes)],
                    out / name,
                )
                part["status"] = "cycle_checked" if cycles else "provisional_chain"
                part["artifacts"] = {"mosaic": name}
                part["homographies_to_reference"] = {
                    i: transforms[i].tolist() for i in sorted(nodes)
                }
            except ValueError:
                part["status"] = "unstable_canvas"
        result["components"].append(part)
    return result
