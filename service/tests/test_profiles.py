"""Public ranking is opt-in; identity and device transfers stay within membership."""
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from access import SESSION_COOKIE, issue, issue_device_code, redeem, resolve, revoke
from app import create_app
from test_service import photograph


class ProfilesTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = create_app(tmp.name, anchors=[])
        self.store = self.app.state.store

    def client(self, role="member"):
        member = issue(self.store, role=role)
        client = TestClient(self.app)
        self.addCleanup(client.close)
        response = client.post("/join?next=atlas", data={"code": member["token"]}, follow_redirects=False)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/atlas"))
        return client, member["member_id"]

    def test_access_origin_and_invitation_redirect(self):
        outsider = TestClient(self.app)
        for endpoint in ("/api/leaderboard",):
            self.assertEqual(outsider.get(endpoint).status_code, 401)
        self.assertEqual(outsider.put("/api/profile", json={"nickname": "Сова"}).status_code, 401)
        self.assertEqual(outsider.delete("/api/profile").status_code, 401)
        self.assertEqual(outsider.post("/api/profile/device-code").status_code, 401)
        self.assertEqual(outsider.get("/atlas", follow_redirects=False).headers["location"], "/join?next=atlas")
        self.assertIn('action="/join?next=atlas"', outsider.get("/join?next=atlas").text)
        self.assertIn('action="/join"', outsider.get("/join?next=https://elsewhere.com").text)
        account, _ = self.client()
        self.assertEqual(account.get("/join?next=https://elsewhere.com", follow_redirects=False).headers["location"], "/")
        self.assertEqual(account.put("/api/profile", headers={"Origin":"https://elsewhere.com"}, json={"nickname":"Кит"}).status_code, 403)
        self.assertEqual(account.delete("/api/profile", headers={"Sec-Fetch-Site":"cross-site"}).status_code, 403)
        self.assertEqual(account.post("/api/profile/device-code").status_code, 403)

    def test_owned_pseudonym_validation_unicode_conflict_and_opt_out(self):
        one, _ = self.client()
        two, _ = self.client()
        def name(client, value):
            return client.put("/api/profile", json={"nickname": value})
        for value in (None, " ", "я", "x"*25, "<script>", "без\u202eправки", "___"):
            self.assertEqual(name(one, value).status_code, 422)
        self.assertEqual(one.put("/api/profile", content="[]").status_code, 415)
        self.assertEqual(one.put("/api/profile", json={"nickname":"Имя", "points":200}).status_code, 422)
        self.assertEqual(name(one, "  Сова  ").json(), {"nickname":"Сова"})
        self.assertEqual(name(two, "СОВА").status_code, 409)
        self.assertEqual(name(one, "Тихая сова").status_code, 200)
        self.assertEqual(name(two, "СОВА").status_code, 200)
        self.assertEqual(one.delete("/api/profile").json(), {"nickname":None})
        self.assertEqual(name(one, "сова").status_code, 409)

    def test_device_token_persists_member_and_is_single_use(self):
        first, member = self.client()
        first.put("/api/profile", json={"nickname":"Рысь"})
        old = first.post("/api/profile/device-code").json()["code"]
        fresh = first.post("/api/profile/device-code").json()["code"]
        self.assertIsNone(redeem(self.store, old))
        with self.store.db() as conn:
            stored = conn.execute("SELECT token_hash FROM profile_device_codes").fetchone()[0]
            self.assertNotEqual(stored, fresh)
        with ThreadPoolExecutor(max_workers=6) as threads:
            sessions = [s for s in threads.map(lambda _: redeem(self.store, fresh.lower()), range(8)) if s]
        self.assertEqual(len(sessions), 1)
        self.assertEqual(resolve(self.store, sessions[0])["id"], member)
        self.assertIsNotNone(resolve(self.store, first.cookies.get(SESSION_COOKIE)))
        last = first.post("/api/profile/device-code").json()["code"]
        first.delete("/api/profile")
        self.assertIsNone(redeem(self.store, last))
        first.put("/api/profile", json={"nickname":"Рысь"})
        with patch("access.stamp", return_value=10000):
            code = issue_device_code(self.store, member)
        with patch("access.stamp", return_value=10600):
            self.assertIsNone(redeem(self.store, code["code"]))
        code = first.post("/api/profile/device-code").json()
        revoke(self.store, "member", member)
        self.assertIsNone(redeem(self.store, code["code"]))
        self.assertIsNone(resolve(self.store, sessions[0]))

    def test_unpaired_browser_signs_in_to_same_profile_and_survives_first_logout(self):
        first, member = self.client()
        first.put("/api/profile", json={"nickname":"Дуб"})
        code = first.post("/api/profile/device-code").json()["code"]
        second = TestClient(self.app)
        self.addCleanup(second.close)
        entered = second.post("/join?next=/atlas", data={"code": code}, follow_redirects=False)
        self.assertEqual((entered.status_code, entered.headers["location"]), (303, "/atlas"))
        self.assertEqual(resolve(self.store, second.cookies.get(SESSION_COOKIE))["id"], member)
        self.assertEqual(second.get("/api/leaderboard").json()["profile"]["nickname"], "Дуб")
        self.assertEqual(first.post("/api/logout").status_code, 200)
        self.assertEqual(first.get("/api/leaderboard").status_code, 401)
        self.assertEqual(second.get("/api/leaderboard").json()["profile"]["nickname"], "Дуб")

    def test_verified_upload_ranking_retraction_and_profile_privacy(self):
        author, author_id = self.client()
        guest, other_id = self.client()
        curator, _ = self.client("curator")
        def board(client):
            response = client.get("/api/leaderboard")
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()
        self.assertEqual(board(author)["profile"], {"nickname":None, "points":0, "rank":None})
        photo = photograph()
        submission = author.post("/api/submissions", files={"file":("кадр.jpg", photo, "image/jpeg")}, data={
            "level":"2", "x":120.5, "z":4, "target_x":120.5, "target_z":10.94,
            "accuracy":1.2, "consent":"true",
        })
        self.assertEqual(submission.status_code, 201, submission.text)
        self.assertEqual(board(author)["profile"]["points"], 0)
        path = "/api/submissions/" + submission.json()["id"] + "/review"
        def review(action):
            r = curator.post(path, json={"action":action, "reason":"Независимая проверка"})
            self.assertEqual(r.status_code, 200, r.text)
        review("verify")
        self.assertEqual(board(author)["profile"], {"nickname":None, "points":80, "rank":None})
        self.assertEqual(board(guest)["entries"], [])
        author.put("/api/profile", json={"nickname":"Автор"})
        self.assertEqual(board(author)["entries"], [{"nickname":"Автор", "rank":1,"points":80,"is_me":True}])
        self.assertEqual(board(guest)["entries"][0]["is_me"], False)
        payload = guest.get("/api/leaderboard").text
        for secret in (author_id, other_id, author.cookies.get(SESSION_COOKIE), self.store.mac("member/" + author_id)):
            self.assertNotIn(secret, payload)
        author.delete("/api/profile")
        self.assertEqual(board(guest)["entries"], [])
        self.assertEqual(board(author)["profile"]["points"], 80)
        author.put("/api/profile", json={"nickname":"Новое имя"})
        self.assertEqual(board(author)["entries"][0]["nickname"], "Новое имя")
        review("reject")
        self.assertEqual(board(author)["entries"], [])
        self.assertEqual(board(author)["profile"]["points"], 0)
        review("verify")
        revoke(self.store, "member", author_id)
        self.assertEqual(board(guest)["entries"], [])
        self.assertEqual(author.get("/api/leaderboard").status_code, 401)


if __name__ == "__main__":
    unittest.main()
