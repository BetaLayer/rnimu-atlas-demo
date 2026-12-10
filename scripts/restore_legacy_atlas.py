"""Restore a private atlas input snapshot to a fresh Linux or Windows data directory.

Run before starting the service. Supply the SHA-256 obtained from the archive owner.
The output contains private photos, pseudonyms and ownership mappings. Keep it outside
the checkout and web root. No working credentials or Telegram bindings are imported.
"""
import argparse
from contextlib import closing
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import uuid
from zipfile import BadZipFile, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "service"))
from store import Store

TABLES = ("observations", "events", "jobs", "connections", "assemblies")
METADATA = {"observations.sqlite3", "hosted-observations.json", "owner-map.json"}
DIGEST = re.compile(r"[0-9a-f]{64}")
MEDIA = re.compile(r"media/[0-9a-f]{32}/(?:original|frame-[0-9]+\.jpg)")
MARK = "legacy_input_archive_sha256"


class InvalidArchive(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise InvalidArchive(message)


def digest_file(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


def object_pairs(pairs):
    values = dict(pairs)
    require(len(values) == len(pairs), "Duplicate JSON key")
    return values


def read_json(path):
    return json.loads(path.read_bytes(), object_pairs_hook=object_pairs)


def unpack(source, scratch, new_data):
    with ZipFile(source) as bundle:
        infos = bundle.infolist()
        names = {i.filename for i in infos}
        require(len(infos) == len(names) and METADATA | {"sha256.json"} <= names,
                "Invalid snapshot file list")
        for info in infos:
            require(info.filename in METADATA | {"sha256.json"} or MEDIA.fullmatch(info.filename),
                    "Unexpected snapshot member")
            require(stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG),
                    "Snapshot member is not a regular file")
        require(bundle.getinfo("sha256.json").file_size <= 16 * 1024 * 1024, "Oversized manifest")
        manifest = json.loads(bundle.read("sha256.json"), object_pairs_hook=object_pairs)
        require(isinstance(manifest, dict) and set(manifest) == names - {"sha256.json"},
                "Manifest entries differ from snapshot")
        for name, checksum in manifest.items():
            require(isinstance(checksum, str) and DIGEST.fullmatch(checksum), "Invalid member digest")
            path = (scratch if name in METADATA else new_data) / name
            path.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
            with bundle.open(name) as src, path.open("xb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
            with path.open("rb") as src:
                require(digest_file(src) == checksum, "Member checksum mismatch")
    return manifest


def readonly(database):
    conn = sqlite3.connect(database.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA trusted_schema=OFF")
    return conn


def validate_snapshot(src, hosted, owners, manifest, data):
    require(src.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "Invalid input database")
    tables = {r[0] for r in src.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    require(set(TABLES) <= tables, "Missing input table")
    require(set(hosted) == {"intake", "artifact_source", "intake_artifact",
                            "intake_review", "rank_profile", "rank_award"}, "Unknown intake format")
    # This format exports input media only. Derived artifacts and awarded/reviewed
    # snapshots need their own exporter to preserve provenance and assigned points.
    require(not hosted["intake_review"] and not hosted["rank_award"], "Reviewed or awarded snapshot")
    require(not src.execute("SELECT 1 FROM assemblies LIMIT 1").fetchone(), "Assembly assets required")
    require(all(json.loads(r[0]) == {} for r in src.execute("SELECT artifacts_json FROM connections")),
            "Connection assets required")
    require(all(DIGEST.fullmatch(a) and DIGEST.fullmatch(b) for a, b in owners.items())
            and len(owners) == len(set(owners.values())), "Ambiguous owner mapping")
    receipts = {uuid.UUID(r["id"]).hex: r for r in hosted["intake"]}
    require(len(receipts) == len(hosted["intake"]), "Duplicate receipt")
    require(set(owners) == {r["actor"] for r in receipts.values()}, "Unknown submission owner")
    require(all(p["actor"] in owners for p in hosted["rank_profile"]), "Unknown ranking owner")
    for key in ("intake_artifact", "artifact_source"):
        expected_variants = {(i, "preview") for i in receipts}
        require({(uuid.UUID(r["submission"]).hex, r["variant"]) for r in hosted[key]} == expected_variants,
                "Incomplete hosted previews")
    obs_ids = set()
    media = set()
    for row in src.execute("SELECT * FROM observations"):
        ident = row["id"]
        require(ident in receipts, "Input without receipt")
        obs_ids.add(ident)
        receipt = receipts[ident]
        claim = json.loads(receipt["claim"])
        require(row["contributor_hash"] == owners[receipt["actor"]], "Owner mismatch")
        require(row["kind"] == receipt["kind"] and row["status"] == receipt["state"]
                and row["status"] == "unverified", "Unsupported or inconsistent moderation status")
        for key in ("level", "x", "z", "target_x", "target_z", "accuracy", "camera_y", "target_y"):
            require(row[key] == claim.get(key), "Placement mismatch")
        require((row["source"] or "") == (claim.get("source") or ""), "Placement source mismatch")
        consent = src.execute("""SELECT data FROM events WHERE observation_id=? AND action='model_consent'
                                 ORDER BY sequence DESC LIMIT 1""", (ident,)).fetchone()
        require(isinstance(claim.get("model_consent"), bool) and consent and
                json.loads(consent[0]).get("granted") is claim["model_consent"], "Consent mismatch")
        original = f"media/{ident}/original"
        require(manifest.get(original) == row["sha256"]
                and (data / original).stat().st_size == row["byte_size"] == receipt["bytes"],
                "Missing or inconsistent original")
        frames = [f["file"] for f in json.loads(row["frames_json"])]
        require(len(set(frames)) == len(frames) and row["representative"] in frames
                and all(re.fullmatch(r"frame-[0-9]+\.jpg", f) for f in frames), "Bad frame index")
        media.add(original)
        media.update(f"media/{ident}/{f}" for f in frames)
    require(obs_ids == set(receipts), "Missing input")
    require(media == set(manifest) - METADATA, "Missing or unreferenced media")
    require({r[0] for r in src.execute("SELECT observation_id FROM jobs WHERE status='done'")} == obs_ids,
            "Incomplete processing jobs")


def import_rows(src, dest, store, hosted, owners):
    # Fresh credentials key. Associate the historical contributor with a dormant
    # ordinary member; archived actor hashes are never accepted as login credentials.
    dest.execute("""CREATE TABLE legacy_atlas_owners (
        hosted_actor TEXT PRIMARY KEY, processor_hash TEXT UNIQUE NOT NULL,
        member_id TEXT UNIQUE NOT NULL REFERENCES members(id))""")
    members = {}
    new_hashes = {}
    for actor, old_hash in owners.items():
        member = uuid.uuid4().hex
        members[actor] = member
        new_hashes[old_hash] = store.mac("member/" + member)
        dest.execute("INSERT INTO members(id,label,role,created) VALUES(?,?,'member',?)",
                     (member, "Архивный участник", int(time.time())))
        dest.execute("INSERT INTO legacy_atlas_owners VALUES(?,?,?)", (actor, old_hash, member))
    for table in TABLES:
        cols = [r["name"] for r in dest.execute(f"PRAGMA table_info({table})")]
        require(set(cols) == {r["name"] for r in src.execute(f"PRAGMA table_info({table})")},
                "Unsupported input table schema")
        fields = ",".join(cols)
        marks = ",".join("?" for _ in cols)
        for row in src.execute(f"SELECT {fields} FROM {table}"):
            values = dict(row)
            if table == "observations":
                values["contributor_hash"] = new_hashes[row["contributor_hash"]]
            dest.execute(f"INSERT INTO {table}({fields}) VALUES({marks})", [values[c] for c in cols])
    for profile in hosted["rank_profile"]:
        dest.execute("INSERT INTO ranking_profiles VALUES(?,?,?)",
                     (members[profile["actor"]], profile["nickname"], profile["nickname_key"]))
    require(not dest.execute("PRAGMA foreign_key_check").fetchone(), "Broken references in restored data")
    require(dest.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "Invalid restored database")


def already_restored(target, digest):
    if not os.path.lexists(target):
        return False
    if not target.is_symlink() and target.is_dir():
        database = target / "crowd.sqlite3"
        if database.is_file() and not database.is_symlink():
            try:
                with closing(readonly(database)) as conn:
                    row = conn.execute("SELECT value FROM metadata WHERE key=?", (MARK,)).fetchone()
                    if row and row[0] == digest:
                        return True
            except sqlite3.Error:
                pass
    raise InvalidArchive("The destination already exists. Choose a new directory")


def install_new(staging, target):
    # Both paths are on the same filesystem. Windows rename refuses a destination
    # another process created since the preflight, including an empty directory.
    if os.name == "nt":
        os.rename(staging, target)
        return
    # POSIX rename may replace an empty directory, so request no-replace explicitly.
    libc = ctypes.CDLL(None, use_errno=True)
    require(hasattr(libc, "renameat2"), "Atomic no-replace installation requires Linux renameat2")
    if libc.renameat2(-100, os.fsencode(staging), -100, os.fsencode(target), 1) != 0:
        code = ctypes.get_errno()
        if code == errno.EEXIST:
            raise FileExistsError
        raise OSError(code, os.strerror(code))


def restore(archive, target, expected):
    require(DIGEST.fullmatch(expected), "Supply a trusted SHA-256 digest")
    require(not target.is_symlink() and target.name not in ("", ".", ".."), "Invalid destination")
    require(target.parent.is_dir(), "Create the destination parent directory first")
    with archive.open("rb") as source:
        require(digest_file(source) == expected, "Archive SHA-256 mismatch")
        if already_restored(target, expected):
            return "This snapshot was already restored. No changes were made."
        with tempfile.TemporaryDirectory(prefix=".atlas-restore-", dir=target.parent) as tmp:
            scratch = Path(tmp)
            data = scratch / "new-data"
            store = Store(data)
            manifest = unpack(source, scratch, data)
            hosted = read_json(scratch / "hosted-observations.json")
            owners = read_json(scratch / "owner-map.json")
            with closing(readonly(scratch / "observations.sqlite3")) as src, store.db() as dest:
                validate_snapshot(src, hosted, owners, manifest, data)
                import_rows(src, dest, store, hosted, owners)
                dest.execute("INSERT INTO metadata VALUES(?,?)", (MARK, expected))
            # Keep original receipt times, provenance and moderation text for an
            # operator migration audit. FastAPI serves only authorized media routes.
            (scratch / "hosted-observations.json").rename(data / ".legacy-receipts.json")
            with store.db() as dest:
                require(dest.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0,
                        "Could not checkpoint the new database")
            try:
                install_new(data, target)
            except FileExistsError:
                if already_restored(target, expected):
                    return "This snapshot was already restored. No changes were made."
                raise
            return (f"Restored {len(hosted['intake'])} submissions, "
                    f"{len(hosted['rank_profile'])} ranking profiles, and no active credentials.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--data", required=True, type=Path, help="New service directory outside the web root")
    parser.add_argument("--sha256", required=True, help="Archive digest supplied separately by its owner")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        print(restore(args.archive, args.data, args.sha256.lower()))
    except InvalidArchive as exc:
        parser.exit(1, f"Restore stopped: {exc}.\n")
    except (OSError, sqlite3.Error, BadZipFile, KeyError, TypeError, ValueError, RuntimeError):
        # Paths, private receipt data and internal identifiers are intentionally absent.
        parser.exit(1, "Restore stopped: incompatible archive or destination filesystem.\n")


if __name__ == "__main__":
    main()
