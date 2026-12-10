"""Transactional SQLite store; media is private and addressed by generated identifiers."""

from contextlib import contextmanager
import hashlib
import hmac
from pathlib import Path
import secrets
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS members (
 id TEXT PRIMARY KEY, label TEXT NOT NULL, role TEXT NOT NULL, created INTEGER NOT NULL, revoked INTEGER
);
CREATE TABLE IF NOT EXISTS invitations (
 id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, member_id TEXT NOT NULL REFERENCES members(id),
 created INTEGER NOT NULL, expires INTEGER NOT NULL, claimed INTEGER, revoked INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
 id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, member_id TEXT NOT NULL REFERENCES members(id),
 created INTEGER NOT NULL, expires INTEGER NOT NULL, revoked INTEGER
);
CREATE TABLE IF NOT EXISTS ranking_profiles (
 member_id TEXT PRIMARY KEY REFERENCES members(id),
 nickname TEXT NOT NULL, nickname_key TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS profile_device_codes (
 member_id TEXT PRIMARY KEY REFERENCES ranking_profiles(member_id) ON DELETE CASCADE,
 token_hash TEXT NOT NULL UNIQUE, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_identities (
 member_id TEXT PRIMARY KEY REFERENCES members(id), subject_hash TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS telegram_mini_identities (
 member_id TEXT PRIMARY KEY REFERENCES members(id), user_hash TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS telegram_mini_proofs (
 proof_hash TEXT PRIMARY KEY, expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS telegram_mini_proof_expiry ON telegram_mini_proofs(expires);
CREATE TABLE IF NOT EXISTS telegram_challenges (
 state_hash TEXT PRIMARY KEY, browser_hash TEXT NOT NULL, session_id TEXT REFERENCES sessions(id),
 expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS telegram_challenge_expiry ON telegram_challenges(expires);
CREATE TABLE IF NOT EXISTS observations (
  id TEXT PRIMARY KEY, created_at TEXT NOT NULL, contributor_hash TEXT NOT NULL,
  level TEXT NOT NULL, x REAL NOT NULL, z REAL NOT NULL, target_x REAL NOT NULL, target_z REAL NOT NULL,
  camera_y REAL, target_y REAL,
  accuracy REAL NOT NULL, source TEXT NOT NULL, kind TEXT NOT NULL, sha256 TEXT NOT NULL,
  family TEXT NOT NULL, phash TEXT NOT NULL, features INTEGER NOT NULL, status TEXT NOT NULL,
  reason TEXT NOT NULL, quality REAL NOT NULL, evidence_json TEXT NOT NULL,
  frames_json TEXT NOT NULL, representative TEXT NOT NULL, byte_size INTEGER NOT NULL,
  verified_level TEXT, verified_x REAL, verified_z REAL, verified_target_x REAL, verified_target_z REAL,
  revision INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS obs_time ON observations(created_at DESC);
CREATE INDEX IF NOT EXISTS obs_sha ON observations(sha256);
CREATE INDEX IF NOT EXISTS obs_family ON observations(family);
CREATE TABLE IF NOT EXISTS events (
  sequence INTEGER PRIMARY KEY AUTOINCREMENT, observation_id TEXT NOT NULL REFERENCES observations(id),
  created_at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_model_consent ON events(observation_id, sequence DESC)
 WHERE action='model_consent';
CREATE TABLE IF NOT EXISTS connections (
  id TEXT PRIMARY KEY, a TEXT NOT NULL REFERENCES observations(id), b TEXT NOT NULL REFERENCES observations(id),
  frame_a INTEGER NOT NULL, frame_b INTEGER NOT NULL, kind TEXT NOT NULL, metrics_json TEXT NOT NULL,
  artifacts_json TEXT NOT NULL, created_at TEXT NOT NULL,
  UNIQUE(a, b, frame_a, frame_b)
);
CREATE TABLE IF NOT EXISTS assemblies (
 id TEXT PRIMARY KEY REFERENCES observations(id), inputs_json TEXT NOT NULL, results_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
  observation_id TEXT PRIMARY KEY REFERENCES observations(id), status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT ''
);
"""


class Store:
    def __init__(self, path):
        self.root = Path(path).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.media = self.root / "media"
        self.edges = self.root / "edges"
        self.staging = self.root / "staging"
        for directory in (self.media, self.edges, self.staging):
            directory.mkdir(exist_ok=True, mode=0o700)
        self.database = self.root / "crowd.sqlite3"
        with self.db() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            # Schema and existing rows may predate 3D ray placement. Serialise simultaneous upgrades.
            conn.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(observations)")}
            for field in ("camera_y", "target_y"):
                if field not in columns:
                    conn.execute(f"ALTER TABLE observations ADD COLUMN {field} REAL")
            conn.execute(
                "INSERT OR IGNORE INTO metadata VALUES (?,?)", ("cookie_key", secrets.token_hex(32))
            )
            self.secret = bytes.fromhex(
                conn.execute("SELECT value FROM metadata WHERE key='cookie_key'").fetchone()[0]
            )
        self.database.chmod(0o600)

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.database, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def mac(self, value):
        return hmac.new(self.secret, value.encode(), hashlib.sha256).hexdigest()
