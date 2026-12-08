"""Opt-in pseudonyms and private, per-member ranking in an invited atlas."""
from collections import Counter
import sqlite3
import unicodedata


class NicknameTaken(ValueError):
    pass


def save_nickname(store, member_id, raw):
    if not isinstance(raw, str):
        raise ValueError("Введите псевдоним.")
    name = unicodedata.normalize("NFKC", raw).strip()
    if not 2 <= len(name) <= 24 or not any(c.isalnum() for c in name):
        raise ValueError("Введите от 2 до 24 символов, включая букву или цифру.")
    if any(not (c.isalnum() or c in " ._-") for c in name):
        raise ValueError("Допустимы буквы, цифры, пробел, точка, дефис и подчёркивание.")
    try:
        with store.db() as conn:
            conn.execute(
                """INSERT INTO ranking_profiles(member_id,nickname,nickname_key)
                   VALUES(?,?,?) ON CONFLICT(member_id) DO UPDATE SET
                   nickname=excluded.nickname, nickname_key=excluded.nickname_key""",
                (member_id, name, name.casefold()),
            )
    except sqlite3.IntegrityError as error:
        if error.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
            raise NicknameTaken("Этот псевдоним уже занят.") from error
        raise
    return name


def leaderboard(store, member_id):
    from rewards import RULES, read_awards

    with store.db() as conn:
        # Moderation, nicknames, and award attribution must reflect the same snapshot.
        conn.execute("BEGIN")
        awards = read_awards(conn)
        totals = Counter()
        for row in conn.execute("SELECT id,contributor_hash FROM observations WHERE status='verified'"):
            award = awards.get(row["id"])
            if award:
                totals[row["contributor_hash"]] += award["points"]
        profiles = conn.execute(
            """SELECT p.* FROM ranking_profiles p JOIN members m ON m.id=p.member_id
               WHERE m.revoked IS NULL ORDER BY p.nickname_key"""
        ).fetchall()

    mine = {"nickname": None, "points": totals[store.mac("member/" + member_id)], "rank": None}
    ranked = []
    for person in profiles:
        own = person["member_id"] == member_id
        points = totals[store.mac("member/" + person["member_id"])]
        if own:
            mine["nickname"] = person["nickname"]
        if points > 0:
            ranked.append({"nickname": person["nickname"], "points": points, "is_me": own})

    ranked.sort(key=lambda participant: -participant["points"])
    last_points, rank = None, 0
    for index, entry in enumerate(ranked, start=1):
        if entry["points"] != last_points:
            last_points, rank = entry["points"], index
        entry["rank"] = rank
        if entry["is_me"]:
            mine["rank"] = rank
    return {"profile": mine, "entries": ranked[:100], "total": len(ranked), "rules": dict(RULES)}
