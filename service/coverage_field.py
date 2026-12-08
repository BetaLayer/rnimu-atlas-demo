"""Sparse, verified X/Z view coverage on the complete mapped footprint of each level."""

from collections import defaultdict
from functools import lru_cache
import json
import math
from pathlib import Path

from probabilistic_coverage import (
    angle,
    bearing,
    independent,
    probability,
    Support,
    verified,
)
from probability_geometry import visibility_index


@lru_cache(maxsize=1)
def grids():
    data = json.loads((Path(__file__).parent / "geo/coverage-grid.json").read_bytes())
    for grid in data.values():
        grid["valid"] = {
            (i, j) for j, first, last in grid.pop("runs") for i in range(first, last)
        }
    return data


def center(grid, i, j):
    x, z = grid["bounds"][:2]
    step = grid["step"]
    return x + (i + 0.5) * step, z + (j + 0.5) * step


def matches(grid, shot, visible, outdoor):
    """Require the whole tile to be near the verified aim and inside its visible cone.

    Runtime input contains independently checked plan coordinates. Contributor-supplied
    heights do not certify a particular floor or roof surface.
    """
    step = grid["step"]
    x, z = grid["bounds"][:2]
    i0 = math.floor((shot.aim[0] - x) / step)
    j0 = math.floor((shot.aim[1] - z) / step)
    heading = bearing(shot.pos, shot.aim)
    aim_depth = math.dist(shot.pos, shot.aim)
    reach = 95 if outdoor else 39
    if not 0.65 < aim_depth < reach or not visible(shot.pos, shot.aim):
        return []
    results = []
    radius = 6.4 if outdoor else 3.2
    band = math.ceil(radius / step)
    for i in range(i0 - band, i0 + band + 1):
        for j in range(j0 - band, j0 + band + 1):
            if (i, j) not in grid["valid"]:
                continue
            p = center(grid, i, j)
            offset = math.dist(p, shot.aim)
            depth = math.dist(p, shot.pos)
            if offset > radius or not step < depth < reach:
                continue
            if angle(heading, bearing(shot.pos, p)) > 26:
                continue
            margin = step * 0.49
            corners = [
                (p[0] + sx * margin, p[1] + sz * margin)
                for sx in (-1, 1)
                for sz in (-1, 1)
            ]
            if any(
                angle(heading, bearing(shot.pos, q)) > 31 or not visible(shot.pos, q)
                for q in [p, *corners]
            ):
                continue
            spatial = 0.95 * (1 - 0.20 * offset / radius) * (1 - 0.25 * depth / reach)
            spatial /= 1 + 4 * (shot.uncertainty / depth) ** 2
            results.append(((i, j), spatial, bearing(p, shot.pos)))
    return results


def field(layer, rows, allowed):
    level = str(layer["id"])
    grid = grids()[level]
    outdoor = level == "outside"
    visible = visibility_index(layer)
    votes = defaultdict(list)
    sightings = {}
    for row in rows:
        shot = verified(row, level, allowed, 2.5 if outdoor else 0.85)
        if not shot:
            continue
        signature = (shot.pos, shot.aim, shot.uncertainty)
        if signature not in sightings:
            sightings[signature] = matches(grid, shot, visible, outdoor)
        for key, weight, ray in sightings[signature]:
            q = weight * shot.quality
            if q >= 0.1:
                votes[key].append(Support(q, ray, shot))
    cells = []
    count = grid["scoped_cell_count"]
    states = {"unseen": count, "partial": 0, "covered": 0}
    for (i, j), pool in sorted(votes.items()):
        supports = independent(pool, outdoor)
        need = probability(supports, outdoor)
        state = "partial" if need >= 0.30 else "covered"
        states[state] += 1
        states["unseen"] -= 1
        cells.append(
            dict(
                ix=i,
                iz=j,
                state=state,
                independent_views=len(supports),
                p_need=round(need, 4),
            )
        )
    return dict(
        version=1,
        scope="outdoor_model" if outdoor else "floor_footprint",
        bounds=grid["bounds"],
        origin=grid["bounds"][:2],
        step_m=grid["step"],
        default_state="unseen",
        scoped_cell_count=count,
        area_m2=grid["area_m2"],
        state_counts=states,
        cells=cells,
    )


def diversify(layer, field, picks):
    """Include sightlines to missing areas between pre-existing wall stations.

    Alternate precise wall targets with region survey suggestions. Rank sparse survey
    locations by local deficit then distance from already suggested or observed zones.
    """
    level = str(layer["id"])
    grid = grids()[level]
    outdoor = level == "outside"
    known = {(c["ix"], c["iz"]): c for c in field["cells"]}
    options = []
    for i, j, cx, cz, label in grid["candidates"]:
        neighbors = [
            (i + di, j + dj)
            for di in (-1, 0, 1)
            for dj in (-1, 0, 1)
            if (i + di, j + dj) in grid["valid"]
        ]

        # Even after one observation, geometric depth may still be missing.
        def deficit(key):
            c = known.get(key)
            if not c:
                return 1.0
            return 0.5 * c["p_need"] if c["state"] == "partial" else 0.0

        if deficit((i, j)) == 0:
            continue
        demand = sum(map(deficit, neighbors)) / len(neighbors)
        options.append((demand, (i, j), (cx, cz), label))

    if not options:
        return picks
    selected = []
    detailed = iter(picks)
    for rank in range(1, 5):
        precise = next(detailed, None) if rank % 2 or not options else None
        if precise is not None:
            selected.append({**precise, "rank": rank})
            continue
        # Diversify unattended space relative to other stations, including those not in top three.
        control = [(v["x"], v["z"]) for v in layer["views"]] + [
            (v["x"], v["z"]) for v in selected
        ]

        def score(option):
            demand, cell, cam, _ = option
            distance = min((math.dist(cam, p) for p in control), default=0)
            return (
                demand
                * (1 + min(distance, 80 if outdoor else 40) / (80 if outdoor else 40)),
                distance,
                cell,
            )

        viable = [
            o
            for o in options
            if all(
                math.dist(o[2], (v["x"], v["z"])) >= (4 if outdoor else 1.6)
                for v in selected
            )
        ]
        if not viable:
            other = next(detailed, None)
            if other:
                selected.append({**other, "rank": rank})
            continue
        best = max(viable, key=score)
        demand, (i, j), (cx, cz), label = best
        ax, az = center(grid, i, j)
        observed = known.get((i, j))
        selected.append(
            dict(
                rank=rank,
                id=f"field-{level}-{i}-{j}",
                label=label,
                x=cx,
                z=cz,
                target_x=ax,
                target_z=az,
                surface_id=None,
                field_cell=[i, j],
                surface_ids=[],
                p_need=observed["p_need"] if observed else 1,
                state="partial" if observed else "needed",
                reason="Для участка нужен снимок с другой позиции."
                if observed
                else "В этой зоне пока нет подтверждённых фотографий. Отсюда виден выбранный участок.",
            )
        )
        options.remove(best)
    return selected
