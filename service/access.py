"""One-time invite redemption and revocable server-side sessions for a closed group."""

import base64
import secrets
import time
import uuid

SESSION_COOKIE = "rnimu_membership"
SESSION_LIFETIME = 45 * 86400


def stamp():
    return int(time.time())


def issue(store, label="", days=7, member_id=None, role="member"):
    if role not in ("member", "curator") or not 1 <= days <= 90 or len(label) > 100:
        raise ValueError("Неверные параметры приглашения.")
    token = secrets.token_urlsafe(32)
    iid = uuid.uuid4().hex
    now = stamp()
    with store.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if member_id is None:
            member_id = uuid.uuid4().hex
            conn.execute("INSERT INTO members VALUES(?,?,?,?,NULL)", (member_id, label, role, now))
        elif not conn.execute(
            "SELECT 1 FROM members WHERE id=? AND revoked IS NULL", (member_id,)
        ).fetchone():
            raise ValueError("Участник отсутствует или отозван.")
        conn.execute(
            "INSERT INTO invitations VALUES(?,?,?,?,?,NULL,NULL)",
            (iid, store.mac("invite/" + token), member_id, now, now + days * 86400),
        )
    return {"id": iid, "member_id": member_id, "expires": now + days * 86400, "token": token}


def issue_device_code(store, member_id):
    """A single-use transfer from an opted-in member to another browser."""
    digits = base64.b32encode(secrets.token_bytes(10)).decode("ascii")
    code = "D-" + "-".join(digits[i:i+4] for i in range(0, len(digits), 4))
    expires = stamp() + 600
    with store.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        active = conn.execute(
            """SELECT 1 FROM ranking_profiles p JOIN members m ON m.id=p.member_id
               WHERE p.member_id=? AND m.revoked IS NULL""", (member_id,)
        ).fetchone()
        if not active:
            return None
        conn.execute(
            """INSERT INTO profile_device_codes(member_id,token_hash,expires) VALUES(?,?,?)
               ON CONFLICT(member_id) DO UPDATE SET token_hash=excluded.token_hash,expires=excluded.expires""",
            (member_id, store.mac("device/" + code), expires),
        )
    return {"code": code, "expires": expires}


def redeem(store, token):
    if not isinstance(token, str) or not token.isascii() or len(token) > 96:
        return None
    device = len(token) == 21 and token[:2].upper() == "D-"
    if not device and len(token) < 32:
        return None
    now = stamp()
    with store.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if device:
            row = conn.execute(
                """SELECT c.member_id FROM profile_device_codes c JOIN members m ON m.id=c.member_id
                   WHERE c.token_hash=? AND c.expires>? AND m.revoked IS NULL""",
                (store.mac("device/" + token.upper()), now),
            ).fetchone()
            if not row:
                return None
            conn.execute("DELETE FROM profile_device_codes WHERE member_id=?", (row["member_id"],))
        else:
            row = conn.execute(
                """SELECT i.* FROM invitations i JOIN members m ON m.id=i.member_id
                   WHERE token_hash=? AND i.expires>? AND i.claimed IS NULL
                   AND i.revoked IS NULL AND m.revoked IS NULL""",
                (store.mac("invite/" + token), now),
            ).fetchone()
            if not row:
                return None
            conn.execute("UPDATE invitations SET claimed=? WHERE id=?", (now, row["id"]))
        token = new_session(conn, store, row["member_id"], now)
    return token


def new_session(conn, store, member_id, now):
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO sessions VALUES(?,?,?,?,?,NULL)",
        (uuid.uuid4().hex, store.mac("session/" + token), member_id, now, now + SESSION_LIFETIME),
    )
    return token


def resolve(store, token):
    if not token or len(token) > 96 or not token.isascii():
        return None
    with store.db() as conn:
        row = conn.execute(
            """SELECT m.id,m.role,s.id as sid FROM sessions s JOIN members m ON m.id=s.member_id
                            WHERE s.token_hash=? AND s.expires>? AND m.revoked IS NULL AND s.revoked IS NULL""",
            (store.mac("session/" + token), stamp()),
        ).fetchone()
    return dict(row) if row else None


def revoke(store, kind, ident):
    now = stamp()
    with store.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if kind == "invite":
            row = conn.execute("SELECT * FROM invitations WHERE id=?", (ident,)).fetchone()
            if not row:
                return False
            conn.execute("UPDATE invitations SET revoked=? WHERE id=?", (now, ident))
            # Revoking a used, individually assigned invitation also ends the membership it issued.
            if row["claimed"] is None:
                return True
            kind, ident = "member", row["member_id"]
        if kind == "session":
            return bool(
                conn.execute("UPDATE sessions SET revoked=? WHERE id=?", (now, ident)).rowcount
            )
        if kind == "member":
            changed = conn.execute("UPDATE members SET revoked=? WHERE id=?", (now, ident)).rowcount
            conn.execute("UPDATE sessions SET revoked=? WHERE member_id=?", (now, ident))
            conn.execute("UPDATE invitations SET revoked=? WHERE member_id=?", (now, ident))
            return bool(changed)
        raise ValueError("Неизвестный тип отзыва.")
