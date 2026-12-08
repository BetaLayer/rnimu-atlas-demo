"""Replay verified observations into private per-submission awards for the group ranking.

Every contributor's verified evidence counts toward the baseline, even with no
public profile. Only the account layer decides which totals may be displayed.
"""
from collections import Counter, defaultdict
from functools import lru_cache
import math

import site_map
from coverage_field import grids, matches
from probabilistic_coverage import (
    Capture,
    Support,
    angle,
    bearing,
    elevation_compatible,
    geometry,
    independent,
    probability,
    surface_gate,
    verified,
)
from wall_coverage import observed_walls, original_heights


RULES = {"stereo_pair": 100, "first_view": 80, "improved": 20, "no_gain": 0}
# These are the server-owned inputs to replay. Quality and target/camera
# heights follow the same validity checks as the coverage layer.
_COLUMNS = (
    "id", "created_at", "contributor_hash", "family", "sha256", "quality",
    "level", "x", "z", "target_x", "target_z", "camera_y", "target_y",
    "verified_level", "verified_x", "verified_z", "verified_target_x", "verified_target_z",
)


@lru_cache(maxsize=4096)
def _footprint(level, pos, aim, quality, uncertainty, pose):
    """Independent of leaderboard membership; reuse the map's actual visibility tests."""
    layer = site_map._LAYERS[level]
    outdoor = level == "outside"
    if not .65 < math.dist(pos, aim) < (95 if outdoor else 39):
        return (), None
    visible, named, _ = geometry(layer, site_map.position_allowed)
    if not visible(pos, aim):
        return (), None
    # All tests below are single-camera geometry, independent of ownership.
    # Different images from the same position can therefore share a trace.
    shot = Capture("trace", pos, aim, quality, uncertainty, "trace", "trace")
    targets = []
    for cell, weight, ray in matches(grids()[level], shot, visible, outdoor):
        q = weight * shot.quality
        if q >= .10:
            targets.append((cell, q, ray))

    aimed = None
    nearest = 4.0 if outdoor else 2.0
    for key, patch in named.items():
        if not elevation_compatible(shot, pose, patch):
            continue
        support = surface_gate(shot, patch, visible, outdoor)
        if support is None:
            continue
        targets.append((key, support.q, support.ray))
        distance = math.dist(shot.aim, patch["center"])
        if distance < nearest:
            aimed, nearest = key, distance

    # A true 3D pick can hit surveyed wall geometry between the named targets.
    # Use the single-view result of the same sided, clipped mesh test as the map.
    if pose is not None:
        eye, target = pose
        row = dict(id=shot.id, level=level, x=eye[0], z=eye[2], camera_y=eye[1],
                   target_x=target[0], target_z=target[2], target_y=target[1])
        for patch in observed_walls(layer, [row], [shot], visible):
            key = patch["id"]
            targets.append((key, 1 - patch["p_unseen"], bearing((patch["x"], patch["z"]), shot.pos)))
            aimed = key
    return tuple(targets), aimed


def _add_view(history, support, outdoor):
    """Credit chronological additions; a higher quality repeat cannot displace its predecessor."""
    if len(history) >= 8:
        return "no_gain"
    previous = probability(history, outdoor)
    combined = independent([*history, support], outdoor)
    if len(combined) != len(history) + 1:
        return "no_gain"
    history.append(support)
    if len(history) == 1:
        return "first_view"
    current = probability(history, outdoor)
    gain = previous - current
    # First useful stereo support reaches 10% likelihood of a usable pair.
    if previous > .90 and current <= .90 and gain >= .06:
        return "stereo_pair"
    if previous >= .30 and gain >= .06:
        return "improved"
    return "no_gain"


def _repeated_pose(space, shot, outdoor):
    """Do not pay again for nearly the same pose aimed at an adjacent mesh tile."""
    separation = 1.8 if outdoor else .8
    ix, iz = (math.floor(v / separation) for v in shot.pos)
    heading = bearing(shot.pos, shot.aim)
    for x in range(ix - 1, ix + 2):
        for z in range(iz - 1, iz + 2):
            for pos, aim, yaw in space.get((x, z), ()):
                if (math.dist(pos, shot.pos) < separation and angle(heading, yaw) < 5
                        and math.dist(aim, shot.aim) <= 2 * separation):
                    return True
    space[ix, iz].append((shot.pos, shot.aim, heading))
    return False


def awards(rows):
    """Return fresh {id: {reason, points}} for currently verified observations.

    Server receipt time then ID resolves ties. Corrections, withdrawals and
    a delayed verification reassign credit by replaying the same order.
    """
    rows = (dict(row) for row in rows)
    ordered = sorted((row for row in rows if row.get("status") == "verified"),
                     key=lambda row: (row["created_at"], row["id"]))
    histories = defaultdict(lambda: defaultdict(list))
    positions = defaultdict(lambda: defaultdict(list))
    families, digests = set(), set()
    result = {}
    for row in ordered:
        oid, level = row["id"], str(row.get("verified_level"))
        result[oid] = {"reason": "no_gain", "points": 0}
        if level not in site_map._LAYERS:
            continue
        outdoor = level == "outside"
        shot = verified(row, level, site_map.position_allowed, 2.5 if outdoor else .85)
        if shot is None or shot.family in families or (shot.digest and shot.digest in digests):
            continue
        targets, aimed = _footprint(level, shot.pos, shot.aim, shot.quality, shot.uncertainty,
                                    original_heights(row, shot, level))
        # A weak observation can appear on the survey map but cannot reserve
        # the first usable view, its pose, or its image family for scoring.
        usable = [(key, q, ray) for key, q, ray in targets if q >= .22]
        if not usable:
            continue
        families.add(shot.family)
        if shot.digest:
            digests.add(shot.digest)
        repeat = _repeated_pose(positions[level], shot, outdoor)
        ground = Counter()
        reasons = {"no_gain"}
        for key, q, ray in usable:
            reason = _add_view(histories[level][key], Support(q, ray, shot), outdoor)
            if key == aimed:
                reasons.add(reason)
            elif isinstance(key, tuple):
                ground[reason] += q
        # On a plan, require the change on at least one quarter of the
        # quality-weighted visible area. A grazing cell cannot earn a full award.
        total = sum(ground.values())
        reasons.update(reason for reason, weight in ground.items() if weight >= .25 * total)
        if not repeat:
            best = max(reasons, key=RULES.__getitem__)
            result[oid] = {"reason": best, "points": RULES[best]}
    return result


@lru_cache(maxsize=2)
def _cached_scores(snapshot):
    records = (dict(zip(_COLUMNS, values), status="verified") for values in snapshot)
    return tuple((oid, entry["reason"], entry["points"]) for oid, entry in awards(records).items())


def read_awards(conn, *, receipt_times=None):
    """No writes; preserve the caller's transaction and never expose member hashes."""
    query = "SELECT " + ",".join(_COLUMNS) + " FROM observations WHERE status='verified' ORDER BY created_at,id"
    snapshot = tuple(tuple(row) for row in conn.execute(query))
    if receipt_times is not None:
        # The Sites edge received these submissions before the local worker decoded them.
        time_index, id_index = _COLUMNS.index("created_at"), _COLUMNS.index("id")
        snapshot = tuple(values[:time_index] + (receipt_times[values[id_index]],) + values[time_index + 1:]
                         for values in snapshot)
    return {oid: {"reason": reason, "points": points}
            for oid, reason, points in _cached_scores(snapshot)}
