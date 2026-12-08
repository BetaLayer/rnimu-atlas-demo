"""Non-LLM image ingest and incremental matching. Coordinates in campus metres."""

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import shutil
import threading
import uuid

import numpy as np
from PIL import Image

from media import decode, digest


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def safe_json(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        default=lambda v: v.item() if isinstance(v, np.generic) else list(v),
    )


def record_event(conn, oid, actor, action, data):
    conn.execute(
        "INSERT INTO events(observation_id,created_at,actor,action,data) VALUES(?,?,?,?,?)",
        (oid, now(), actor, action, safe_json(data)),
    )


def scene_heights(values):
    """Optional heights in model metres, supplied by the contributor's 3D pick."""
    result = {}
    for key in ("camera_y", "target_y"):
        raw = values.get(key)
        if raw is None:
            result[key] = None
            continue
        try:
            if isinstance(raw, bool):
                raise ValueError
            value = float(raw)
            if not math.isfinite(value) or not -10 <= value <= 80:
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            raise ValueError(f"Введите высоту {key} числом от −10 до 80 метров.") from None
        result[key] = value
    return result


def look_at(claim):
    return (
        math.degrees(math.atan2(claim["target_x"] - claim["x"], claim["target_z"] - claim["z"]))
        % 360
    )


def cv_claim(claim):
    inside = claim["level"] != "outside"
    return {
        "x": claim["x"],
        "z": claim["z"],
        "heading": look_at(claim),
        "accuracy_m": claim["accuracy"],
        "zone": "inside" if inside else "outside",
        "floor": int(claim["level"]) if inside else None,
    }


def make_placement(claim, result, anchors):
    if result.get("status") != "verified" or not result.get("pose"):
        return (None,) * 5
    pose = result["pose"]
    x, z = float(pose["x"]), float(pose["z"])
    angle = math.radians(float(pose["heading"]))
    ray = np.array([math.sin(angle), math.cos(angle)])
    eye = np.array([x, z])
    supported = {m.get("anchor_id") for m in result.get("matches", ())}
    distances = []
    for anchor in anchors:
        if anchor["id"] not in supported:
            continue
        quad = np.asarray(anchor["quad_xyz"], float)
        # Intersect the horizontal optical axis with each actually matched upright surface.
        # An arbitrary target distance entered by the participant cannot create coverage.
        if np.max(np.abs(quad[[0, 1], :][:, [0, 2]] - quad[[3, 2], :][:, [0, 2]])) > 0.3:
            continue
        start = quad[0, [0, 2]]
        end = quad[1, [0, 2]]
        matrix = np.column_stack([ray, start - end])
        if abs(np.linalg.det(matrix)) < 1e-6:
            continue
        d, along = np.linalg.solve(matrix, start - eye)
        if 0.25 <= d < 300 and 0 <= along <= 1:
            distances.append(d)
    if not distances:
        return claim["level"], x, z, None, None
    aim = eye + min(distances) * ray
    return claim["level"], x, z, float(aim[0]), float(aim[1])


def same_looking(path1, path2):
    # A pHash collision by itself is insufficient to identify a repeated image.
    def thumb(path):
        with Image.open(path) as im:
            return np.asarray(im.convert("L").resize((48, 48)), dtype=float)

    a, b = thumb(path1), thumb(path2)
    if a.std() < 3 or b.std() < 3:
        return np.abs(a - b).mean() < 1.2
    return np.corrcoef(a.ravel(), b.ravel())[0, 1] > 0.986 and np.abs(a - b).mean() < 14


def rank_status(result):
    # A contradictory high-quality frame is retained for review, even if another frame agrees.
    return {
        "quarantine": 6,
        "ambiguous": 5,
        "verified": 4,
        "uncertain": 3,
        "low_texture": 2,
        "duplicate": 1,
    }.get(result.get("status"), 0)


REASONS = {
    "few_local_features": "Слишком мало различимых деталей для привязки.",
    "no_metric_pose": "Совпадение изображения найдено, но положение камеры определить не удалось.",
    "no_verified_reference_match": "Для этого ракурса пока нет совпадения с измеренным ориентиром.",
    "exact_reference_copy": "Загружена копия опорного изображения.",
    "near_reference_copy": "Загружена обработанная копия опорного изображения.",
    "trusted_anchor_poses_disagree": "Независимые ориентиры дают противоречивое положение камеры.",
    "claim_conflicts_with_visual_pose": "Указанное место противоречит положению, восстановленному по изображению.",
    "single_surface_or_unresolved_depth": "Совпала одна поверхность; для проверки положения камеры нужен ещё один ориентир.",
    "position_or_level_needs_review": "Этаж или положение камеры требуют проверки.",
    "heading_needs_review": "Направление съёмки расходится с визуальным ориентиром.",
    "independent_surface_poses_agree": "Положение камеры подтверждено несколькими независимыми ориентирами.",
}


class Pipeline:
    def __init__(self, store, engine, anchors):
        self.store = store
        self.engine = engine
        self.anchors = anchors
        self.job_lock = threading.Lock()

    def find_duplicate(self, conn, sha, fp, path):
        row = conn.execute(
            "SELECT * FROM observations WHERE sha256=? ORDER BY created_at LIMIT 1", (sha,)
        ).fetchone()
        if row:
            return row
        for row in conn.execute(
            "SELECT id,family,phash,representative FROM observations WHERE status!='duplicate'"
        ):
            if self.engine.near_duplicate(fp["phash"], row["phash"]):
                old = self.store.media / row["id"] / row["representative"]
                if old.is_file() and same_looking(path, old):
                    return row
        return None

    def ingest(self, stage, claim, actor, *, observation_id=None, model_consent=False):
        claim = {**claim, **scene_heights(claim)}
        raw = stage / "original"
        sha = digest(raw)
        byte_size = raw.stat().st_size
        kind, frames = decode(raw, stage)
        fingerprints = [self.engine.fingerprint(stage / f["file"]) for f in frames]
        index = max(range(len(frames)), key=lambda i: fingerprints[i]["features"])
        fp = fingerprints[index]
        rep = frames[index]["file"]
        with self.store.db() as conn:
            duplicate = self.find_duplicate(conn, sha, fp, stage / rep)
        checks = []
        if not duplicate:
            for i, frame in enumerate(frames):
                result = self.engine.analyze(
                    stage / frame["file"], cv_claim(claim), self.anchors, stage / f"analysis-{i}"
                )
                checks.append(result)
            index = max(
                range(len(checks)),
                key=lambda i: (rank_status(checks[i]), fingerprints[i]["features"]),
            )
            result = checks[index]
            rep = frames[index]["file"]
            fp = fingerprints[index]
        else:
            result = {"status": "duplicate", "reason": "Тот же кадр уже связан с наблюдением."}
        status = {
            "verified": "verified",
            "uncertain": "unverified",
            "low_texture": "unverified",
            "quarantine": "review",
            "ambiguous": "review",
            "duplicate": "duplicate",
        }.get(result["status"], "unverified")
        reason = REASONS.get(
            result.get("reason"),
            str(result.get("reason") or "Недостаточно данных для проверки положения камеры."),
        )
        oid = uuid.UUID(observation_id).hex if observation_id else uuid.uuid4().hex
        dest = self.store.media / oid
        # A second check in an IMMEDIATE transaction handles concurrent duplicate submissions.
        moved = False
        try:
            with self.store.db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if observation_id:
                    old = conn.execute("SELECT * FROM observations WHERE id=?", (oid,)).fetchone()
                    if old:
                        if (
                            old["sha256"] != sha
                            or old["contributor_hash"] != actor
                            or any(old[k] != claim[k] for k in claim)
                        ):
                            raise ValueError(
                                "Queued observation identity conflicts with persisted evidence"
                            )
                        # A redelivered lease may race another processor; the committed evidence wins.
                        return oid
                duplicate = self.find_duplicate(conn, sha, fp, stage / rep)
                family = sha
                if duplicate:
                    status = "duplicate"
                    reason = "Повтор того же изображения. В покрытии учтён один источник."
                    family = duplicate["family"]
                placement = (
                    make_placement(claim, result, self.anchors)
                    if status == "verified"
                    else (None,) * 5
                )
                confidence = result.get("confidence")
                quality = (
                    float(confidence)
                    if isinstance(confidence, (int, float)) and math.isfinite(confidence)
                    else min(1, max(0.15, int(fp["features"]) / 450))
                )
                evidence = {
                    "selected_frame": index,
                    "checks": checks,
                    "cv_status": result.get("status"),
                }
                fields = {
                    "id": oid,
                    "created_at": now(),
                    "contributor_hash": actor,
                    **claim,
                    "kind": kind,
                    "sha256": sha,
                    "family": family,
                    "phash": str(fp["phash"]),
                    "features": int(fp["features"]),
                    "status": status,
                    "reason": reason,
                    "quality": min(1, max(0, quality)),
                    "evidence_json": safe_json(evidence),
                    "frames_json": safe_json(frames),
                    "representative": rep,
                    "byte_size": byte_size,
                }
                fields.update(
                    zip(
                        [
                            "verified_level",
                            "verified_x",
                            "verified_z",
                            "verified_target_x",
                            "verified_target_z",
                        ],
                        placement,
                    )
                )
                names = ",".join(fields)
                params = ",".join("?" * len(fields))
                conn.execute(
                    f"INSERT INTO observations ({names}) VALUES ({params})", list(fields.values())
                )
                record_event(
                    conn,
                    oid,
                    "submitter",
                    "claim",
                    {
                        k: claim[k]
                        for k in (
                            "level", "x", "z", "target_x", "target_z", "camera_y", "target_y", "accuracy"
                        )
                    },
                )
                record_event(
                    conn,
                    oid,
                    "vision",
                    status,
                    {"reason": reason, "cv_status": result.get("status")},
                )
                if model_consent is True:
                    record_event(conn, oid, "submitter", "model_consent", {"granted": True})
                conn.execute(
                    "INSERT INTO jobs(observation_id,status) VALUES(?,?)",
                    (oid, "done" if status == "duplicate" else "pending"),
                )
                stage.replace(dest)
                moved = True
        except BaseException:
            if moved:
                shutil.rmtree(dest, ignore_errors=True)
            raise
        return oid

    def connect(self, conn, a, b, i, j):
        if (b["id"], j) < (a["id"], i):
            a, b, i, j = b, a, j, i
        if conn.execute(
            "SELECT 1 FROM connections WHERE a=? AND b=? AND frame_a=? AND frame_b=?",
            (a["id"], b["id"], i, j),
        ).fetchone():
            return
        left = self.store.media / a["id"] / json.loads(a["frames_json"])[i]["file"]
        right = self.store.media / b["id"] / json.loads(b["frames_json"])[j]["file"]
        edge_id = uuid.uuid5(uuid.NAMESPACE_URL, f"rnimu/{a['id']}/{i}/{b['id']}/{j}").hex
        output = self.store.edges / edge_id
        output.mkdir(exist_ok=True)
        result = self.engine.match_pair(left, right, output)
        paths = {
            k: Path(v).name
            for k, v in result.get("artifacts", {}).items()
            if (output / Path(v).name).is_file()
        }
        # The extrinsic pose and planar fit survive export alongside diagnostic metrics.
        geometry = {k: v for k, v in result.items() if k not in ("kind", "artifacts")}
        conn.execute(
            "INSERT OR IGNORE INTO connections VALUES(?,?,?,?,?,?,?,?,?)",
            (
                edge_id,
                a["id"],
                b["id"],
                i,
                j,
                result["kind"],
                safe_json(geometry),
                safe_json(paths),
                now(),
            ),
        )

    def process_observation(self, oid):
        """Finish a specifically leased observation, including a retry of its failed local job."""
        with self.job_lock:
            with self.store.db() as conn:
                job = conn.execute(
                    "SELECT status FROM jobs WHERE observation_id=?", (oid,)
                ).fetchone()
                if not job:
                    raise LookupError("Observation job was not found.")
                if job[0] == "failed":
                    conn.execute(
                        "UPDATE jobs SET status='pending',detail='' WHERE observation_id=?", (oid,)
                    )
            try:
                self._process_one(oid)
            except Exception as exc:
                with self.store.db() as conn:
                    conn.execute(
                        "UPDATE jobs SET status='failed',detail=? WHERE observation_id=?",
                        (type(exc).__name__, oid),
                    )
                raise

    def process_pending(self):
        # Each worker gets deterministic bounded work. Pending jobs survive restarts.
        # The service starts one ASGI worker. DB uniqueness also protects edges if a second process retries.
        with self.job_lock, self.store.db() as db:
            ids = [
                r[0]
                for r in db.execute(
                    "SELECT observation_id FROM jobs WHERE status='pending' ORDER BY rowid LIMIT 8"
                )
            ]
        for oid in ids:
            with self.job_lock:
                try:
                    self._process_one(oid)
                except Exception as exc:
                    with self.store.db() as conn:
                        conn.execute(
                            "UPDATE jobs SET status='failed',detail=? WHERE observation_id=?",
                            (type(exc).__name__, oid),
                        )

    def assemble_related(self, conn, row, frames):
        # A moving video is one contribution; its frames may still provide independent view geometry.
        members = [(row["id"], i) for i in range(len(frames))]
        for edge in conn.execute(
            "SELECT a,b,frame_a,frame_b FROM connections WHERE kind='planar' AND (a=? OR b=?) ORDER BY id",
            (row["id"], row["id"]),
        ):
            for oid, idx in ((edge["a"], edge["frame_a"]), (edge["b"], edge["frame_b"])):
                if (oid, idx) not in members and len(members) < 5:
                    members.append((oid, idx))
        if len(members) < 3:
            return
        paths = []
        for oid, idx in members:
            data = conn.execute(
                "SELECT frames_json FROM observations WHERE id=?", (oid,)
            ).fetchone()
            paths.append(self.store.media / oid / json.loads(data[0])[idx]["file"])
        result = self.engine.assemble(paths, self.store.edges / ("assembly-" + row["id"]))
        conn.execute(
            "INSERT OR REPLACE INTO assemblies VALUES(?,?,?)",
            (row["id"], safe_json(members), safe_json(result)),
        )

    def _process_one(self, oid):
        with self.store.db() as conn:
            job = conn.execute("SELECT status FROM jobs WHERE observation_id=?", (oid,)).fetchone()
            if not job or job[0] != "pending":
                return
            a = conn.execute("SELECT * FROM observations WHERE id=?", (oid,)).fetchone()
            frames = json.loads(a["frames_json"])
            main = next(i for i, f in enumerate(frames) if f["file"] == a["representative"])
            for i in range(len(frames) - 1):
                self.connect(conn, a, a, i, i + 1)
            # Find candidates even when the asserted floor is wrong. Include visual neighbours
            # and independently located spatial neighbours, then persist positive and negative checks.
            older = list(
                conn.execute(
                    "SELECT * FROM observations WHERE created_at<? AND family!=? AND status NOT IN('rejected','duplicate') ORDER BY created_at DESC LIMIT 200",
                    (a["created_at"], a["family"]),
                )
            )

            def visual(b):
                return (int(a["phash"], 16) ^ int(b["phash"], 16)).bit_count()

            def distance(b):
                return (
                    (0 if b["level"] == a["level"] else 1),
                    math.hypot(a["x"] - b["x"], a["z"] - b["z"]),
                )

            pool = sorted(older, key=visual)[:3] + sorted(older, key=distance)[:2]
            done = set()
            for b in pool:
                if b["id"] in done:
                    continue
                done.add(b["id"])
                other = json.loads(b["frames_json"])
                j = next(idx for idx, f in enumerate(other) if f["file"] == b["representative"])
                self.connect(conn, a, b, main, j)
            self.assemble_related(conn, a, frames)
            conn.execute("UPDATE jobs SET status='done',detail='' WHERE observation_id=?", (oid,))
