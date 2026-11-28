"""Anonymous vote durability, private view totals, and public request boundaries."""

from pathlib import Path
import shutil
import sqlite3
import unittest
from unittest.mock import patch
from uuid import uuid4

from flask import g, template_rendered

from app import create_app
import auth
import engagement
import posts


def document(text="An article for engagement tests."):
    return {"type": "doc", "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": text}]},
    ]}


class EngagementTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(__file__).resolve().parents[1] / ".qa" / "tests" / uuid4().hex
        self.directory.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.directory)
        self.app = self.application()
        self.client = self.app.test_client()
        with self.app.app_context():
            posts.create_post("older-article", "Older article", document(), "2026-01-01T00:00:00Z")
            posts.create_post("latest-article", "Latest article", document(), "2026-01-02T00:00:00Z")
            posts.create_post("private-draft", "Private draft", document())
            self.post_id = posts.published_by_slug("latest-article")["id"]

    def application(self, **config):
        return create_app({"TESTING": True, "DATA_DIR": str(self.directory),
                           "TELEGRAM_URL": "", "PUBLIC_ENABLED": True, **config})

    def totals(self, post_id=None):
        with self.app.app_context():
            return engagement.metrics(self.post_id if post_id is None else post_id)

    def vote(self, active=True, *, client=None, slug="latest-article", headers=None):
        return (client or self.client).put("/posts/" + slug + "/upvote", json={"upvoted": active},
                                          headers=headers or {"Origin": "http://localhost"})

    def downvote(self, active=True, *, client=None, slug="latest-article", headers=None):
        return (client or self.client).put("/posts/" + slug + "/downvote", json={"downvoted": active},
                                          headers=headers or {"Origin": "http://localhost"})

    def read(self, *, client=None, slug="latest-article"):
        return (client or self.client).put('/posts/' + slug + '/read', json={'completed': True},
                                          headers={'Origin': 'http://localhost'})

    def test_home_and_permalink_share_a_deduplicated_view_window(self):
        with patch("engagement.time.time", return_value=10000):
            self.assertEqual(self.client.get("/").status_code, 200)
            self.assertEqual(self.totals()['view_count'], 0)
            token = self.client.get_cookie(engagement.COOKIE).value
            self.assertEqual(self.read().status_code, 204)
            self.assertEqual(self.client.get_cookie(engagement.COOKIE).value, token)
            self.assertEqual(self.client.get("/posts/latest-article").status_code, 200)
            self.read()
            self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.totals(), {"view_count": 1, "upvote_count": 0, "downvote_count": 0})
        with patch("engagement.time.time", return_value=10000 + engagement.VIEW_WINDOW - 1):
            self.read()
        self.assertEqual(self.totals()["view_count"], 1)
        with patch("engagement.time.time", return_value=10000 + engagement.VIEW_WINDOW):
            self.read()
        self.assertEqual(self.totals()["view_count"], 2)
        with self.app.app_context():
            self.assertEqual(posts.get_db().execute("SELECT COUNT(*) FROM post_view_visits").fetchone()[0], 1)

    def test_visitors_and_articles_count_independently(self):
        self.read()
        self.read(client=self.app.test_client())
        self.read(slug='older-article')
        self.assertEqual(self.totals()["view_count"], 2)
        with self.app.app_context():
            older = posts.published_by_slug("older-article")
            self.assertEqual(engagement.metrics(older["id"])["view_count"], 1)

    def test_completion_boundary_rejects_invalid_or_cross_origin_requests(self):
        for payload in ({}, {'completed': False}, {'completed': 1}, {'completed': 'true'}, []):
            self.assertEqual(self.client.put('/posts/latest-article/read', json=payload).status_code, 400)
        self.assertEqual(self.client.put('/posts/latest-article/read', data='completed=true').status_code, 415)
        self.assertEqual(self.client.get('/posts/latest-article/read').status_code, 405)
        for headers in ({'Origin': 'https://example.net'}, {'Origin': 'null'}, {'Sec-Fetch-Site': 'same-site'}):
            self.assertEqual(self.client.put('/posts/latest-article/read', json={'completed': True}, headers=headers).status_code, 403)
        for slug in ('private-draft', 'missing'):
            self.assertEqual(self.read(slug=slug).status_code, 404)
        with self.app.app_context():
            post = posts.get_edit(self.post_id)
            posts.archive_post(self.post_id, post['version'])
        self.assertEqual(self.read().status_code, 404)
        self.assertEqual(self.totals()['view_count'], 0)

    def test_head_archive_draft_and_missing_requests_do_not_record_views(self):
        self.assertEqual(self.client.head("/").status_code, 200)
        self.assertEqual(self.client.head("/posts/latest-article").status_code, 200)
        self.assertEqual(self.client.get("/posts").status_code, 200)
        self.assertEqual(self.client.get("/posts/private-draft").status_code, 404)
        self.assertEqual(self.client.get("/posts/missing").status_code, 404)
        self.assertEqual(self.totals()["view_count"], 0)
        self.assertIsNone(self.client.get_cookie(engagement.COOKIE))

    def test_upvotes_are_anonymous_idempotent_reversible_and_separate_from_views(self):
        for _ in range(2):
            response = self.vote()
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json(), {"upvotes": 1, "upvoted": True, "downvoted": False})
        other = self.app.test_client()
        self.assertEqual(self.vote(client=other).get_json(), {"upvotes": 2, "upvoted": True, "downvoted": False})
        for _ in range(2):
            self.assertEqual(self.vote(False).get_json(), {"upvotes": 1, "upvoted": False, "downvoted": False})
        self.assertEqual(self.totals(), {"view_count": 0, "upvote_count": 1, "downvote_count": 0})
        self.assertEqual(self.vote().get_json(), {"upvotes": 2, "upvoted": True, "downvoted": False})

    def test_downvotes_are_anonymous_idempotent_reversible_and_separate_from_views(self):
        for _ in range(2):
            response = self.downvote()
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json(), {"upvotes": 0, "upvoted": False, "downvoted": True})
        self.assertEqual(self.totals(), {"view_count": 0, "upvote_count": 0, "downvote_count": 1})
        other = self.app.test_client()
        self.assertEqual(self.downvote(client=other).get_json(), {"upvotes": 0, "upvoted": False, "downvoted": True})
        self.assertEqual(self.totals()["downvote_count"], 2)
        for _ in range(2):
            self.assertEqual(self.downvote(False).get_json(), {"upvotes": 0, "upvoted": False, "downvoted": False})
        self.assertEqual(self.totals()["downvote_count"], 1)
        self.assertTrue(self.downvote(client=other).get_json()["downvoted"])
        self.assertEqual(self.totals()["downvote_count"], 1)

    def test_switching_vote_replaces_the_previous_direction_for_the_same_browser(self):
        other = self.app.test_client()
        self.vote(client=other)
        self.vote()
        for _ in range(2):
            self.assertEqual(self.downvote().get_json(), {"upvotes": 1, "upvoted": False, "downvoted": True})
            self.assertEqual(self.totals(), {"view_count": 0, "upvote_count": 1, "downvote_count": 1})
        # Removing an unselected direction must not clear the actual choice.
        self.assertEqual(self.vote(False).get_json(), {"upvotes": 1, "upvoted": False, "downvoted": True})
        for _ in range(2):
            self.assertEqual(self.vote().get_json(), {"upvotes": 2, "upvoted": True, "downvoted": False})
        self.assertEqual(self.downvote(False).get_json(), {"upvotes": 2, "upvoted": True, "downvoted": False})
        self.assertEqual(self.vote(False).get_json(), {"upvotes": 1, "upvoted": False, "downvoted": False})
        self.assertEqual(self.totals(), {"view_count": 0, "upvote_count": 1, "downvote_count": 0})

    def test_failed_vote_switch_keeps_the_previous_choice(self):
        self.downvote()
        with self.app.app_context():
            db = posts.get_db()
            db.execute("""CREATE TRIGGER reject_upvote BEFORE INSERT ON post_upvotes
                          BEGIN SELECT RAISE(ABORT, 'Simulated write failure'); END""")
            db.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.vote()
        self.assertEqual(self.totals(), {"view_count": 0, "upvote_count": 0, "downvote_count": 1})

    def test_upgrade_resolves_legacy_overlapping_votes_using_latest_selection(self):
        with self.app.app_context():
            db = posts.get_db()
            for visitor, up_time, down_time in (('latest-up', 20, 10), ('latest-down', 10, 20), ('tie', 20, 20)):
                db.execute('INSERT INTO post_upvotes VALUES (?,?,?)', (self.post_id, visitor, up_time))
                db.execute('INSERT INTO post_downvotes VALUES (?,?,?)', (self.post_id, visitor, down_time))
            db.commit()
            for _ in range(2):
                posts.init_db()
                self.assertEqual([row[0] for row in db.execute('SELECT visitor_hash FROM post_upvotes')], ['latest-up'])
                self.assertEqual({row[0] for row in db.execute('SELECT visitor_hash FROM post_downvotes')}, {'latest-down', 'tie'})

    def test_public_context_and_responses_expose_only_upvote_total_and_own_choices(self):
        captured = []

        def remember(sender, template, context, **extra):
            captured.append(context)

        template_rendered.connect(remember, self.app)
        self.addCleanup(template_rendered.disconnect, remember, self.app)
        self.vote()
        self.downvote()
        self.vote(client=self.app.test_client())
        self.downvote(client=self.app.test_client())
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured[-1]["engagement"], {"upvotes": 1, "upvoted": False, "downvoted": True})
        for private_field in ("views", "view_count", "downvotes", "downvote_count"):
            self.assertNotIn(private_field, captured[-1]["post"])
        for result in (self.vote(), self.downvote()):
            self.assertEqual(set(result.get_json()), {"upvotes", "upvoted", "downvoted"})
        markup = response.get_data(as_text=True).lower()
        for private_field in ("views", "view_count", "downvote_count", "data-downvote-count", '"downvotes"'):
            self.assertNotIn(private_field, markup)
        self.assertEqual(self.totals()["downvote_count"], 2)
        self.app.test_client().get("/")
        self.assertEqual(captured[-1]["engagement"], {"upvotes": 1, "upvoted": False, "downvoted": False})

    def test_vote_rejects_cross_origin_and_invalid_payloads_without_mutation(self):
        for headers in (
            {"Origin": "https://example.net"}, {"Origin": "null"},
            {"Origin": "http://localhost.evil.test"}, {"Origin": "http://localhost/path"},
            {"Origin": "http://localhost", "Sec-Fetch-Site": "cross-site"},
            {"Sec-Fetch-Site": "same-site"}, {"Referer": "http://evil.test/page"},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(self.vote(headers=headers).status_code, 403)
                self.assertEqual(self.downvote(headers=headers).status_code, 403)
        for payload in ({}, {"upvoted": 1}, {"upvoted": "true"}, {"upvoted": None}, [], True):
            with self.subTest(payload=payload):
                self.assertEqual(self.client.put("/posts/latest-article/upvote", json=payload).status_code, 400)
        for payload in ({}, {"downvoted": 1}, {"downvoted": "true"}, {"downvoted": None}, [], True):
            with self.subTest(payload=payload):
                self.assertEqual(self.client.put("/posts/latest-article/downvote", json=payload).status_code, 400)
        self.assertEqual(self.client.put("/posts/latest-article/upvote", data="upvoted=true").status_code, 415)
        self.assertEqual(self.client.put("/posts/latest-article/downvote", data="downvoted=true").status_code, 415)
        self.assertEqual(self.totals(), {"view_count": 0, "upvote_count": 0, "downvote_count": 0})
        self.assertIsNone(self.client.get_cookie(engagement.COOKIE))

    def test_unpublished_and_archived_articles_cannot_receive_votes(self):
        for slug in ("private-draft", "missing"):
            self.assertEqual(self.vote(slug=slug).status_code, 404)
            self.assertEqual(self.downvote(slug=slug).status_code, 404)
        self.vote()
        self.downvote()
        with self.app.app_context():
            edit = posts.get_edit(self.post_id)
            posts.archive_post(self.post_id, edit["version"])
        self.assertEqual(self.vote(False).status_code, 404)
        self.assertEqual(self.downvote(False).status_code, 404)
        self.assertEqual(self.client.get("/posts/latest-article").status_code, 404)
        self.assertEqual(self.totals(), {"view_count": 0, "upvote_count": 0, "downvote_count": 1})

    def test_private_preview_does_not_record_views_or_load_public_vote_controls(self):
        tab_id = uuid4().hex
        with self.app.test_request_context():
            session = auth.new_session(authenticated=True)
            token = g.new_session_cookie
            db = posts.get_db()
            db.execute("INSERT INTO tab_unlocks VALUES (?, ?)", (session["token_hash"], tab_id))
            db.commit()
            edit = posts.get_edit(self.post_id)
        self.client.set_cookie(auth.COOKIE, token)
        response = self.client.post(f"/shygarma/api/posts/{self.post_id}/preview",
                                    json={"version": edit["version"]},
                                    headers={"X-CSRF-Token": session["csrf"], "X-Tab-Token": tab_id})
        self.assertEqual(response.status_code, 200)
        markup = response.get_json()["html"]
        self.assertNotIn("data-upvote", markup)
        self.assertNotIn("data-downvote", markup)
        self.assertNotIn("engagement.js", markup)
        self.assertEqual(self.totals()["view_count"], 0)
        self.assertIsNone(self.client.get_cookie(engagement.COOKIE))

    def test_cookie_is_opaque_http_only_and_secure_in_production(self):
        app = self.application(PRODUCTION=True, COOKIE_SECURE=False)
        client = app.test_client()
        response = client.put("/posts/latest-article/read", json={'completed': True}, base_url="https://blog.example")
        cookie_header = response.headers.get("Set-Cookie", "")
        for value in ("Secure", "HttpOnly", "SameSite=Lax", "Path=/"):
            self.assertIn(value, cookie_header)
        token = client.get_cookie(engagement.COOKIE, domain="blog.example").value
        self.assertRegex(token, r"^[A-Za-z0-9_-]{43}$")
        with app.app_context():
            stored = posts.get_db().execute("SELECT visitor_hash FROM post_view_visits").fetchone()[0]
            self.assertNotEqual(stored, token)
            self.assertRegex(stored, r"^[0-9a-f]{64}$")

    def test_schema_reinitialization_and_application_restart_preserve_votes_and_views(self):
        self.read()
        self.vote()
        self.downvote()
        token = self.client.get_cookie(engagement.COOKIE).value
        with self.app.app_context():
            posts.init_db()
        restarted = self.application()
        client = restarted.test_client()
        client.set_cookie(engagement.COOKIE, token)
        self.assertEqual(self.totals(), {"view_count": 1, "upvote_count": 0, "downvote_count": 1})
        self.assertEqual(self.downvote(client=client).get_json(), {"upvotes": 0, "upvoted": False, "downvoted": True})
        self.assertEqual(self.vote(client=client).get_json(), {"upvotes": 1, "upvoted": True, "downvoted": False})
        client.get("/")
        self.assertEqual(self.totals(), {"view_count": 1, "upvote_count": 1, "downvote_count": 0})

    def test_permanent_deletion_cascades_engagement_records(self):
        self.read()
        self.vote()
        self.downvote()
        with self.app.app_context():
            edit = posts.get_edit(self.post_id)
            posts.permanently_delete_post(self.post_id, "DELETE", edit["version"])
            for table in ("post_engagement", "post_upvotes", "post_downvotes", "post_view_visits"):
                self.assertEqual(posts.get_db().execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual(self.client.get("/posts/latest-article").status_code, 404)
        self.assertEqual(self.vote().status_code, 404)
        self.assertEqual(self.downvote().status_code, 404)


if __name__ == "__main__":
    unittest.main()
