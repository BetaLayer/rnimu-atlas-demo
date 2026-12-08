"""Replay and geometry regressions for the contribution ranking."""
import sqlite3
import unittest

from rewards import RULES, awards, read_awards
from site_map import coverage


def mural(oid, x, **update):
    """A real sightline to the second-floor mural."""
    record = dict(id=oid, created_at="2026-12-08T10:00:00Z", level="2",
                  status="verified", quality=1.0, contributor_hash="member-" + oid,
                  family="family-" + oid, sha256="digest-" + oid, x=x, z=4.0,
                  target_x=120.5, target_z=10.94, camera_y=None, target_y=None,
                  verified_level="2", verified_x=x, verified_z=4.0,
                  verified_target_x=120.5, verified_target_z=10.94)
    return {**record, **update}


class ContributionRewards(unittest.TestCase):
    def test_marginal_stereo_wins_and_repeats_earn_nothing(self):
        rows = [mural("a", 120.5), mural("b", 118), mural("c", 123), mural("d", 118)]
        score = awards(rows)
        self.assertEqual([score[r["id"]]["points"] for r in rows], [80, 100, 20, 0])
        self.assertEqual([score[r["id"]]["reason"] for r in rows],
                         ["first_view", "stereo_pair", "improved", "no_gain"])
        self.assertEqual(awards(reversed(rows)), score)
        self.assertEqual(set(score["a"]), {"reason", "points"})

        # Server receipt time, not request order, wins when it predates an alphabetical ID.
        older = dict(rows[1], created_at="2026-12-08T09:00:00Z")
        swapped = awards([rows[0], older])
        self.assertEqual(swapped["b"]["points"], 80)
        self.assertEqual(swapped["a"]["points"], 100)

    def test_no_credit_from_copies_family_or_user_coordinates(self):
        a, b = mural("a", 120.5), mural("b", 118)
        for k in ("family", "sha256"):
            # Same image cannot become a new first view on a different floor.
            clone = dict(b, verified_level="4", **{k: a[k]})
            self.assertEqual(awards([a, clone])["b"]["points"], 0)
        for status in ("review", "unverified", "duplicate", "rejected"):
            self.assertEqual(awards([dict(a, status=status), b]),
                             {"b": {"points": 80, "reason": "first_view"}})
        for change in ({"verified_x": -40}, {"verified_x": float("nan")},
                       {"quality": 0.1}, {"verified_level": "99"},
                       {"verified_target_x": a["verified_x"], "verified_target_z": a["verified_z"]}):
            self.assertEqual(awards([{**a, **change}])["a"]["points"], 0)
        spoof = dict(a, x=-1000, z=-1000, quality=1.0, points=999999, level="1")
        self.assertEqual(awards([spoof]), awards([a]))

    def test_narrow_view_cannot_give_an_independent_pair_twice(self):
        a = mural("a", 120.5)
        for other in (mural("b", 120.6), mural("b", 118, contributor_hash=a["contributor_hash"])):
            self.assertNotEqual(awards([a, other])["b"]["reason"], "stereo_pair")
        # One video supplies only one credit despite any number of frames it contains.
        film = dict(a, kind="video", frames_json="[1,2,3,4]")
        self.assertEqual(awards([film]), awards([a]))

    def test_weak_support_cannot_reserve_a_camera_pose_or_claim_the_first_reward(self):
        weak = mural("a", 120.5, quality=.22)
        good = mural("b", 120.5, sha256=weak["sha256"], family=weak["family"])
        self.assertEqual(awards([weak, good]), {
            "a": {"points": 0, "reason": "no_gain"},
            "b": {"points": 80, "reason": "first_view"},
        })
        independent = mural("c", 118)
        self.assertEqual(awards([weak, independent])["c"]["reason"], "first_view")

    def test_unsurveyed_area_away_from_old_stations(self):
        pick = next(i for i in coverage("4", [])["recommendations"] if "field_cell" in i)
        row = mural("map", pick["x"], level="4", verified_level="4",
                    verified_z=pick["z"], verified_target_x=pick["target_x"],
                    verified_target_z=pick["target_z"])
        self.assertEqual(awards([row])["map"]["points"], RULES["first_view"])
        self.assertEqual(awards([row, dict(row, id="z", family="copy2", sha256="copy2",
                                           contributor_hash="other")])["z"]["points"], 0)

    def test_sql_snapshot_replays_withdrawals_corrections_and_reassignment(self):
        a, b = mural("a", 120.5), mural("b", 118)
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE observations(" + ",".join(a) + ")")
        db.executemany("INSERT INTO observations VALUES(" + ",".join(":" + k for k in a) + ")", [a,b])
        expected = awards([a,b])
        self.assertEqual(read_awards(db), expected)
        read_awards(db)["b"]["points"] = 9999
        self.assertEqual(read_awards(db), expected)
        db.execute("UPDATE observations SET status='rejected' WHERE id='a'")
        self.assertEqual(read_awards(db), {"b": {"points": 80, "reason": "first_view"}})
        db.execute("UPDATE observations SET status='verified' WHERE id='a'")
        self.assertEqual(read_awards(db), expected)
        db.execute("UPDATE observations SET verified_target_z=verified_z, verified_target_x=verified_x WHERE id='b'")
        self.assertEqual(read_awards(db)["b"]["points"], 0)


if __name__ == "__main__":
    unittest.main()
