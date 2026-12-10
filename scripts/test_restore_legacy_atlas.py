"""Exercise the private snapshot installer using disposable artificial data only."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import uuid
from zipfile import ZipFile

from restore_legacy_atlas import InvalidArchive, Store, restore


def checksum(value):
    return hashlib.sha256(value).hexdigest()


def fixture(root):
    store = Store(root / "old")
    ident = uuid.uuid4()
    actor = checksum(b"example remote member")
    processor = checksum(b"example local member")
    blob = b"synthetic upload"
    staged = root / "synthetic.zip"
    claim = {"level": "outdoor", "x": 1.0, "z": 2.0, "target_x": 3.0, "target_z": 4.0,
             "accuracy": 5.0, "source": "model", "model_consent": True}
    receipt = {"id": str(ident), "actor": actor, "claim": json.dumps(claim),
               "bytes": len(blob), "state": "unverified", "kind": "image"}
    hosted = {"intake": [receipt], "intake_artifact": [{"submission": str(ident), "variant": "preview"}],
              "artifact_source": [{"submission": str(ident), "variant": "preview", "source": "test"}],
              "intake_review": [], "rank_profile": [{"actor": actor, "nickname": "Example",
              "nickname_key": "example"}], "rank_award": []}
    with store.db() as conn:
        conn.execute("""INSERT INTO observations
            (id,created_at,contributor_hash,level,x,z,target_x,target_z,accuracy,source,kind,
             sha256,family,phash,features,status,reason,quality,evidence_json,frames_json,
             representative,byte_size)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (ident.hex, "2000-01-01", processor, "outdoor", 1, 2, 3, 4, 5, "model",
                      "image", checksum(blob), "none", "none", 0, "unverified", "", 0, "{}",
                      '[{"file":"frame-0.jpg"}]', "frame-0.jpg", len(blob)))
        conn.execute("INSERT INTO jobs(observation_id,status) VALUES(?,'done')", (ident.hex,))
        conn.execute("""INSERT INTO events(observation_id,created_at,actor,action,data)
                     VALUES(?,'2000-01-01','submitter','model_consent','{"granted":true}')""", (ident.hex,))
    members = {"hosted-observations.json": json.dumps(hosted).encode(),
               "owner-map.json": json.dumps({actor: processor}).encode(),
               "observations.sqlite3": store.database.read_bytes(),
               f"media/{ident.hex}/original": blob, f"media/{ident.hex}/frame-0.jpg": b"synthetic preview"}
    with ZipFile(staged, "w") as archive:
        for name, value in members.items():
            archive.writestr(name, value)
        archive.writestr("sha256.json", json.dumps({k: checksum(v) for k, v in members.items()}))
    return staged, processor


class RestoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive, self.old_owner = fixture(self.root)
        self.pin = checksum(self.archive.read_bytes())
        self.target = self.root / "install"

    def test_owner_consent_credentials_and_retry(self):
        restore(self.archive, self.target, self.pin)
        store = Store(self.target)
        with store.db() as conn:
            member = conn.execute("SELECT id FROM members WHERE role='member'").fetchone()[0]
            owner, = conn.execute("SELECT contributor_hash FROM observations").fetchone()
            self.assertNotEqual(self.old_owner, owner)
            self.assertEqual(store.mac("member/" + member), owner)
            self.assertEqual(conn.execute("SELECT member_id FROM ranking_profiles").fetchone()[0], member)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM events WHERE action='model_consent'").fetchone()[0], 1)
            for table in ("sessions", "invitations", "telegram_identities", "telegram_mini_identities"):
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        before = store.database.read_bytes()
        self.assertIn("already", restore(self.archive, self.target, self.pin))
        self.assertEqual(before, store.database.read_bytes())

    def test_refuses_foreign_target_bad_pin_tampered_member_and_traversal(self):
        self.target.mkdir()
        (self.target / "sentinel").write_bytes(b"keep")
        with self.assertRaises(InvalidArchive):
            restore(self.archive, self.target, self.pin)
        self.assertEqual((self.target / "sentinel").read_bytes(), b"keep")
        target = self.root / "new"
        with self.assertRaises(InvalidArchive):
            restore(self.archive, target, "0" * 64)
        for attack in ("content", "extra-path"):
            broken = self.root / (attack + ".zip")
            with ZipFile(self.archive) as source, ZipFile(broken, "w") as dest:
                for name in source.namelist():
                    value = source.read(name)
                    dest.writestr(name, b"wrong" if attack == "content" and name == "owner-map.json" else value)
                if attack == "extra-path":
                    dest.writestr("../escaped", b"x")
            with self.assertRaises(InvalidArchive):
                restore(broken, target, checksum(broken.read_bytes()))
        self.assertFalse(target.exists())
        self.assertFalse((self.root / "escaped").exists())
        self.assertFalse(list(self.root.glob(".atlas-restore-*")))


if __name__ == "__main__":
    unittest.main()
