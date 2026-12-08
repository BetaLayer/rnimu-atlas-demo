"""Conservative, explicit model of insufficient stereo coverage on mapped surface patches."""

from collections import OrderedDict
from dataclasses import dataclass
import math

from probability_geometry import make_patch, visibility_index
from wall_coverage import observed_walls, original_heights

MODEL = {
    "version": "surface-coverage-v2",
    "calibrated": False,
    "outside_mapped_geometry": "unknown",
    "description": "Модельная вероятность того, что участку недостаёт двух пригодных независимых точек съёмки для оценки глубины.",
    "assumptions": {
        "no_evidence": "Пока у участка нет подтверждённых наблюдений, он считается неснятым. Архивный вес, геометрия схемы и рекомендации не подтверждают съёмку.",
        "field": "Клетки отражают подтверждённые виды зоны в проекции на план. Для оценки проверяются стены, дальность, направление и независимость ракурсов.",
        "indoor_default_pose_radius_m": 0.85,
        "outdoor_default_pose_radius_m": 2.5,
        "heading_half_angle_deg": 31,
        "min_pair_angle_deg": 9,
        "max_pair_angle_deg": 115,
        "max_independent_views_per_patch": 8,
        "expected_new_photo_quality": 0.80,
        "plan_projection_reliability_multiplier": 0.50,
        "interpretation": "Приоритеты и вероятность пригодности заданы инженерными допущениями. Частота ошибок на кампусе эмпирически не измерена.",
        "visibility": "Видимость по непрозрачным препятствиям плана, трём точкам участка и пяти гипотезам положения и направления. Мебель и временные заграждения неизвестны.",
        "independence": "Разные авторы, семейства изображения и оптические центры. После отбора пригодность оставшихся ракурсов условно независима.",
        "ranking": "Равные веса для первого пригодного снимка и независимой стереопары. Следующие варианты учитывают предыдущие. Для серии нужна независимая съёмка с разных позиций.",
    },
    "thresholds": {"needed": 0.70, "partial": 0.30},
}
_CACHE = OrderedDict()


def clamp(value, lo=0.0, hi=1.0):
    return min(hi, max(lo, value))


def angle(a, b):
    return abs((a - b + 180) % 360 - 180)


def bearing(a, b):
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))


def finite_number(v):
    return isinstance(v, (int, float)) and math.isfinite(v)


@dataclass(frozen=True)
class Capture:
    id: str
    pos: tuple
    aim: tuple
    quality: float
    uncertainty: float
    actor: str
    family: str
    digest: str = ""


@dataclass(frozen=True)
class Support:
    q: float
    ray: float
    shot: Capture


def verified(row, level, allowed, default_sigma):
    if row.get("status") != "verified" or str(row.get("verified_level")) != level:
        return None
    coords = [row.get("verified_" + k) for k in ("x", "z", "target_x", "target_z")]
    q = row.get("quality", 0.75)
    actor = row.get("contributor_hash")
    family = row.get("family") or row.get("sha256")
    if (
        not actor
        or not family
        or not all(finite_number(v) for v in coords)
        or not finite_number(q)
        or q < 0.22
    ):
        return None
    pos = tuple(coords[:2])
    aim = tuple(coords[2:])
    sigma = row.get("pose_uncertainty_m")
    if math.dist(pos, aim) < 0.18 or (allowed is not None and not allowed(level, *pos)):
        return None
    # An untrustworthy claim must never reduce independently estimated pose uncertainty.
    sigma = max(default_sigma, float(sigma)) if finite_number(sigma) else default_sigma
    return Capture(
        str(row.get("id", "")),
        pos,
        aim,
        clamp(q),
        sigma,
        str(actor),
        str(family),
        str(row.get("sha256") or ""),
    )


def surface_gate(shot, patch, visible, outdoor):
    start, end = patch["segment"]
    target = patch["center"]
    camera = shot.pos
    d = math.dist(camera, target)
    maximum = 95 if outdoor else 39
    if not 0.65 < d < maximum:
        return None
    nominal = patch["station"]
    dx = end[0] - start[0]
    dz = end[1] - start[1]
    length = math.hypot(dx, dz)
    if length < 0.1:
        return None
    signed = lambda p: (dx * (p[1] - start[1]) - dz * (p[0] - start[0])) / length
    if signed(nominal) * signed(camera) <= 0:
        return None
    incidence = abs(signed(camera)) / d
    if incidence < 0.17:
        return None
    heading = bearing(camera, shot.aim)
    if angle(heading, bearing(camera, target)) > 39 or not visible(camera, target):
        return None
    # Restrict the depth represented by a verified aim along a narrow optical cone.
    aim_depth = math.dist(camera, shot.aim)
    if abs(d - aim_depth) > max(4.0 if not outdoor else 10.0, 0.65 * aim_depth):
        return None
    sigma = shot.uncertainty
    lateral = (-dz / length, dx / length)
    tangent = (dx / length, dz / length)
    # The central hypothesis has double weight. The four others combine bounded position
    # deviations and yaw variation, preserving the dependence of rays from the same frame.
    poses = [(camera, heading, 2)]
    for vector, yaw in ((lateral, 6.0), (tangent, -6.0)):
        for sign in (-1, 1):
            poses.append(
                (
                    (
                        camera[0] + sign * sigma * vector[0],
                        camera[1] + sign * sigma * vector[1],
                    ),
                    heading + sign * yaw,
                    1,
                )
            )
    if not any(visible(camera, p) for p in (patch["samples"][0], patch["samples"][2])):
        return None
    total = 0.0
    for pos, direction, w in poses:
        if signed(nominal) * signed(pos) <= 0 or (
            pos != camera and not visible(camera, pos)
        ):
            continue
        for pt in patch["samples"]:
            error = angle(direction, bearing(pos, pt))
            if error < 31 and visible(pos, pt):
                total += w * clamp((31 - error) / 19)
    usable = total / 18 * math.sqrt(incidence) * (1 - 0.32 * (d / maximum) ** 1.5)
    usable *= 1 / (1 + (sigma / max(d, 1)) ** 2 * 5)
    if patch["kind"] == "plan_projection":
        usable *= 0.50
    q = clamp(0.96 * shot.quality * usable, 0.0, 0.96)
    return Support(q, bearing(target, camera), shot) if q >= 0.10 else None


def independent(pool, outdoor):
    used = []
    actors = set()
    families = set()
    digests = set()
    gap = 1.8 if outdoor else 0.8
    for s in sorted(pool, key=lambda item: (-item.q, item.shot.id)):
        if (
            s.shot.actor in actors
            or s.shot.family in families
            or (s.shot.digest and s.shot.digest in digests)
        ):
            continue
        if any(
            math.dist(s.shot.pos, k.shot.pos) < gap or angle(s.ray, k.ray) < 5
            for k in used
        ):
            continue
        used.append(s)
        actors.add(s.shot.actor)
        families.add(s.shot.family)
        digests.add(s.shot.digest)
        if len(used) >= 8:
            break
    return used


def probability(supports, outdoor):
    """Sum probabilities of usable-view subsets containing no adequate stereo pair."""
    if len(supports) < 2:
        return 1.0
    subsets = [(0, 1.0)]
    for i, current in enumerate(supports):
        near = 1.8 if outdoor else 0.8
        mates = sum(
            1 << j
            for j, s in enumerate(supports[:i])
            if 9 <= angle(current.ray, s.ray) <= 115
            and math.dist(s.shot.pos, current.shot.pos) >= near
        )
        subsets = [(mask, p * (1 - current.q)) for mask, p in subsets] + [
            (mask | (1 << i), p * current.q) for mask, p in subsets if not mask & mates
        ]
    return clamp(sum(p for _, p in subsets))


def unobserved(supports):
    return math.prod(1 - s.q for s in supports)


def area_share(p, patches):
    """Split overlapping portions equally among coplanar patches on the same side."""
    a, b = p["segment"]
    length = math.dist(a, b)
    if length < 0.1:
        return 0.0
    u = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)

    def cross(point):
        return (point[0] - a[0]) * u[1] - (point[1] - a[1]) * u[0]

    def along(point):
        return (point[0] - a[0]) * u[0] + (point[1] - a[1]) * u[1]

    y = [v[1] for v in p["vertices"]]
    cut = [(0.0, 0), (length, 0)]
    for other in patches:
        if other["id"] == p["id"] or other["kind"] != p["kind"]:
            continue
        h = [v[1] for v in other["vertices"]]
        if min(max(h), max(y)) + 0.05 < max(min(h), min(y)):
            continue
        lo, hi = other["segment"]
        if (
            max(abs(cross(lo)), abs(cross(hi))) > 0.15
            or cross(other["station"]) * cross(p["station"]) <= 0
        ):
            continue
        l, r = sorted((along(lo), along(hi)))
        l, r = max(0.0, l), min(length, r)
        if r > l:
            cut.extend(((l, 1), (r, -1)))
    last = 0.0
    active = 1
    total = 0.0
    for x, increment in sorted(cut):
        total += (x - last) / active
        last = x
        active += increment
    return clamp(total / length)


def geometry(layer, allowed):
    key = (id(layer), id(allowed))
    item = _CACHE.get(key)
    if item is not None and item[0] is layer and item[1] is allowed:
        _CACHE.move_to_end(key)
        return item[2:]
    visible = visibility_index(layer)
    outdoor = str(layer["id"]) == "outside"
    level = str(layer["id"])
    sigma = 2.5 if outdoor else 0.85
    patches = {}
    candidates = {}
    for view in layer["views"]:
        g = make_patch(layer, view)
        if not g:
            continue
        a, b = g["segment"]
        c = tuple((a[i] + b[i]) / 2 for i in range(2))
        pos = (view["x"], view["z"])
        p = {
            **g,
            "id": view["id"],
            "label": view["label"],
            "center": c,
            "station": pos,
            "samples": [
                tuple(a[j] + (b[j] - a[j]) * t for j in range(2))
                for t in (0.15, 0.5, 0.85)
            ],
        }
        patches[p["id"]] = p
        dx = c[0] - pos[0]
        dz = c[1] - pos[1]
        d = math.hypot(dx, dz)
        if d < 0.65:
            continue
        shift = clamp(
            0.30 * d, 1.5 if not outdoor else 3.5, 4.0 if not outdoor else 8.0
        )
        for name, offset in (("", 0), ("-L", -shift), ("-R", shift)):
            cam = (
                round(pos[0] - offset * dz / d, 3),
                round(pos[1] + offset * dx / d, 3),
            )
            if (allowed and not allowed(level, *cam)) or (
                offset and not visible(pos, cam)
            ):
                continue
            cid = view["id"] + name
            shot = Capture(cid, cam, c, 0.80, sigma, "future-" + cid, "future-" + cid)
            candidates[cid] = (p, shot)
    for p in patches.values():
        p["area_share"] = area_share(p, patches.values())
    geometry_rows = []
    for cid, (p, shot) in candidates.items():
        impacts = {}
        for pid, surface in patches.items():
            s = surface_gate(shot, surface, visible, outdoor)
            if s:
                impacts[pid] = s
        if p["id"] in impacts:
            geometry_rows.append((cid, p, shot, impacts))
    _CACHE[key] = (layer, allowed, visible, patches, geometry_rows)
    if len(_CACHE) > 16:
        _CACHE.popitem(last=False)
    return visible, patches, geometry_rows


def elevation_compatible(shot, pose, patch):
    """Bound named patches by the vertical field of view if the original 3D pose still applies."""
    if pose is None:
        return True
    eye, target = pose
    pitch = math.degrees(math.atan2(target[1] - eye[1], math.dist(shot.pos, shot.aim)))
    elevation = [
        math.degrees(math.atan2(y - eye[1], math.dist(shot.pos, (x, z))))
        for x, y, z in patch["vertices"]
    ]
    return min(elevation) - 22 <= pitch <= max(elevation) + 22


def evaluate(layer, rows, position_allowed=None, *, include_candidates=False):
    rows = list(rows)
    level = str(layer["id"])
    outdoor = level == "outside"
    sigma = 2.5 if outdoor else 0.85
    visible, patches, options = geometry(layer, position_allowed)
    poses = [
        (s, original_heights(r, s, level))
        for r in rows
        if (s := verified(r, level, position_allowed, sigma))
    ]
    shots = [s for s, _ in poses]
    selected = {}
    current = {}
    surfaces = []
    for pid, p in patches.items():
        seen = [
            s
            for shot, pose in poses
            if elevation_compatible(shot, pose, p)
            and (s := surface_gate(shot, p, visible, outdoor))
        ]
        observed = independent(seen, outdoor)
        selected[pid] = observed
        current[pid] = probability(observed, outdoor)
        need = current[pid]
        surfaces.append(
            {
                k: p[k]
                for k in (
                    "id",
                    "label",
                    "segment",
                    "vertices",
                    "kind",
                    "geometry_source",
                )
            }
            | {
                "x": round(p["center"][0], 3),
                "z": round(p["center"][1], 3),
                "p_need": round(need, 4),
                "p_unseen": round(unobserved(observed), 4),
                "area_share": round(p["area_share"], 4),
                "camera_y": p.get("camera_y"),
                "target_y": p.get("target_y"),
                "p_need_prior": 1.0,
                "independent_views": len(observed),
                "angular_spread_deg": round(
                    max(
                        (angle(a.ray, b.ray) for a in observed for b in observed),
                        default=0,
                    ),
                    1,
                ),
                "state": "needed"
                if not observed
                else "partial"
                if need >= 0.30
                else "covered",
                "evidence_state": "unseen"
                if not observed
                else "partial"
                if need >= 0.30
                else "covered",
            }
        )
    # Keep the existing observation set monotone. A hypothetical capture cannot displace
    # a real one; it contributes only when distinct from every accepted optical centre.
    projected = dict(selected)
    levels = dict(current)
    picks = []
    scores = {}
    remaining = options[:]
    for rank in range(1, 5):
        best = None
        for cid, p, shot, impacts in remaining:
            if any(
                math.dist(shot.pos, prior["camera"]) < (4.0 if outdoor else 1.6)
                for prior in picks
            ):
                continue
            updates = {}
            gain = survey_gain = 0.0
            for pid, s in impacts.items():
                existing = projected[pid]
                if len(existing) >= 8 or any(
                    math.dist(shot.pos, k.shot.pos) < (1.8 if outdoor else 0.8)
                    or angle(s.ray, k.ray) < 5
                    for k in existing
                ):
                    continue
                newer = probability([*existing, s], outdoor)
                delta = levels[pid] - newer
                if delta > 1e-8 or unobserved(existing) * s.q > 1e-8:
                    updates[pid] = (s, newer)
                    weight = patches[pid]["area_share"]
                    gain += weight * delta
                    survey_gain += weight * unobserved(existing) * s.q
            value = 0.5 * (gain + survey_gain)
            if rank == 1:
                scores[cid] = (gain, survey_gain, value)
            if p["id"] not in updates:
                continue
            if best is None or (-round(value, 10), cid) < (
                -round(best[0], 10),
                best[1],
            ):
                best = (value, cid, p, shot, updates, gain, survey_gain)
        if best is None:
            break
        value, cid, p, shot, updates, gain, survey_gain = best
        pid = p["id"]
        picks.append(
            {
                "rank": rank,
                "id": cid,
                "label": p["label"],
                "camera": shot.pos,
                "x": shot.pos[0],
                "z": shot.pos[1],
                "target_x": round(shot.aim[0], 3),
                "target_z": round(shot.aim[1], 3),
                "camera_y": p.get("camera_y"),
                "target_y": p.get("target_y"),
                "surface_id": pid,
                "p_need": round(current[pid], 4),
                "expected_gain": round(gain, 5),
                "survey_gain": round(survey_gain, 5),
                "ranking_score": round(value, 5),
                "surface_ids": sorted(updates),
                "reason": (
                    "Добавляет боковой ракурс к уже подтверждённым."
                    if selected[pid]
                    else "Даёт новый вид участка с нехваткой подтверждённых снимков."
                ),
            }
        )
        for pid, (s, newer) in updates.items():
            projected[pid] = [*projected[pid], s]
            levels[pid] = newer
        remaining = [v for v in remaining if v[0] != cid]
    for pick in picks:
        del pick["camera"]
    surfaces.extend(observed_walls(layer, rows, shots, visible))
    out = {"model": MODEL, "surfaces": surfaces, "recommendations": picks}
    if include_candidates:
        out["candidates"] = [
            {
                "id": cid,
                "x": s.pos[0],
                "z": s.pos[1],
                "target_x": s.aim[0],
                "target_z": s.aim[1],
                "surface_id": p["id"],
                "expected_gain": round(scores[cid][0], 6),
                "survey_gain": round(scores[cid][1], 6),
                "ranking_score": round(scores[cid][2], 6),
            }
            for cid, p, s, _ in options
        ]
    return out
