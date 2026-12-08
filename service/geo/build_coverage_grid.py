"""Compile the clipped X/Z survey grid and feasible sightlines from the released map."""

from collections import defaultdict
import json
import math
from pathlib import Path
import sys

import numpy as np
import shapely
from shapely.geometry import LineString, Polygon, box

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from probability_geometry import visibility_index


def compile_level(layer, landmarks, outdoor_details=()):
    outdoor = layer["id"] == "outside"
    step = 2 if outdoor else 1
    x0, z0, x1, z1 = layer["bounds"]
    terrain, solids, walls = [], [], []
    for f in [*layer["features"], *(outdoor_details if outdoor else ())]:
        ring = f["outline"]
        holes = f.get("holes", [])
        if f["kind"] in {
            "floor",
            "paving",
            "lawn",
            "warm_paving",
            "gray_paving",
            "step",
        }:
            terrain.append(shapely.make_valid(Polygon(ring, holes)))
        elif f["kind"] == "wall":
            walls.append(LineString(ring))
        elif f["kind"] == "building":
            solids.append(shapely.make_valid(Polygon(ring, holes)))
            terrain.extend(shapely.make_valid(Polygon(h)) for h in holes)
    scope = (
        shapely.union_all(terrain)
        .difference(shapely.union_all(solids))
        .intersection(box(x0, z0, x1, z1))
    )
    width, height = math.ceil((x1 - x0) / step), math.ceil((z1 - z0) / step)
    iz, ix = np.indices((height, width))
    left, bottom = x0 + ix * step, z0 + iz * step
    boxes = shapely.box(left, bottom, left + step, bottom + step)
    mask = shapely.intersects(scope, boxes)
    # Touching an edge alone does not put a cell inside the mapped footprint.
    mask[mask] = shapely.area(shapely.intersection(scope, boxes[mask])) > 1e-7
    full = shapely.covers(scope, boxes)
    if walls:
        # Every point in an override tile must be in the same undivided room.
        wall_index = shapely.STRtree(walls)
        inset = shapely.box(
            left + 0.005, bottom + 0.005, left + step - 0.005, bottom + step - 0.005
        )
        crossing, _ = wall_index.query(inset.ravel(), predicate="intersects")
        full.flat[crossing] = False

    valid = {(int(i), int(j)) for j, i in np.argwhere(full)}
    center = lambda k: (x0 + (k[0] + 0.5) * step, z0 + (k[1] + 0.5) * step)
    visible = visibility_index(layer)
    # Sample across the full footprint, including areas with no named camera station.
    groups = defaultdict(list)
    stride = 12 if not outdoor else 10
    for k in sorted(valid):
        groups[k[0] // stride, k[1] // stride].append(k)
    candidates = []
    for (gx, gz), keys in sorted(groups.items()):
        ideal = ((gx + 0.5) * stride - 0.5, (gz + 0.5) * stride - 0.5)
        for k in sorted(keys, key=lambda k: (math.dist(k, ideal), k)):
            aim = center(k)
            # Require camera and target in the same mapped walkable area and a clear sightline.
            options = [
                (dx, dz)
                for d in (6, 4, 8, 3)
                for dx, dz in (
                    (d, 0),
                    (-d, 0),
                    (0, d),
                    (0, -d),
                    (d, d),
                    (-d, d),
                    (d, -d),
                    (-d, -d),
                )
            ]
            cameras = [
                center((k[0] + dx, k[1] + dz))
                for dx, dz in options
                if (k[0] + dx, k[1] + dz) in valid
            ]
            corner = step * 0.49
            samples = [
                aim,
                *(
                    (aim[0] + dx * corner, aim[1] + dz * corner)
                    for dx in (-1, 1)
                    for dz in (-1, 1)
                ),
            ]
            cam = next(
                (
                    c
                    for c in cameras
                    if scope.covers(LineString((c, aim)))
                    and all(visible(c, q) for q in samples)
                ),
                None,
            )
            if cam is None:
                continue
            number = len(candidates) + 1
            label = (
                f"Территория · участок {number}"
                if outdoor
                else f"Этаж {layer['id']} · зона {number}"
            )
            if landmarks:
                nearby = min(landmarks, key=lambda m: math.dist(aim, (m["x"], m["z"])))
                if math.dist(aim, (nearby["x"], nearby["z"])) < 12:
                    label = f"У ориентира «{nearby['label']}»"
            candidates.append([*k, *cam, label])
            break
    # Ranges keep the static lookup small and independent of contributor data.
    runs = []
    for j, row in enumerate(full):
        edges = np.flatnonzero(np.diff(np.r_[False, row, False]))
        runs.extend([j, int(a), int(b)] for a, b in zip(edges[::2], edges[1::2]))
    return dict(
        step=step,
        bounds=layer["bounds"],
        scoped_cell_count=int(mask.sum()),
        area_m2=round(scope.area, 2),
        runs=runs,
        candidates=candidates,
    )


if __name__ == "__main__":
    geo = ROOT / "geo"
    layers = json.loads((geo / "campus.json").read_bytes())["layers"]
    items = json.loads((geo / "landmarks.json").read_bytes())["items"]
    context = json.loads((ROOT / "static/context.json").read_bytes())["features"]
    result = {
        l["id"]: compile_level(
            l,
            [i for i in items if i["level"] == l["id"] and i["kind"] == "room"],
            context,
        )
        for l in layers
    }
    (geo / "coverage-grid.json").write_text(
        json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    print(
        {k: (v["scoped_cell_count"], len(v["candidates"])) for k, v in result.items()}
    )
