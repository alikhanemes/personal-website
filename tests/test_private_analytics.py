"""Private article metrics and the confirmed newsletter audience stay private."""

import json
from pathlib import Path
import re
import shutil
import unittest
from uuid import uuid4

from werkzeug.security import generate_password_hash

from app import create_app
import newsletter
import posts


PASSWORD = 'Isolated private analytics test password!'
PASSWORD_HASH = generate_password_hash(PASSWORD, method='scrypt')


class PrivateAnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(__file__).resolve().parents[1] / '.qa' / 'tests' / uuid4().hex
        self.directory.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.directory)
        self.app = create_app({
            'TESTING': True, 'DATA_DIR': str(self.directory), 'TELEGRAM_URL': '',
            'ADMIN_PASSWORD_HASH': PASSWORD_HASH, 'PRODUCTION': False, 'PUBLIC_ENABLED': True,
        })
        self.reader = self.app.test_client()
        self.admin = self.app.test_client()
        with self.app.app_context():
            posts.create_post('measured-article', 'Measured article', {'type': 'doc', 'content': []},
                              '2026-01-01T00:00:00Z')
            self.post_id = posts.published_by_slug('measured-article')['id']

    def login(self):
        gate = self.admin.get('/shygarma').get_data(as_text=True)
        csrf = re.search(r'name="csrf-token" content="([^"]+)"', gate).group(1)
        result = self.admin.post('/shygarma/login', json={'password': PASSWORD, 'tab_id': uuid4().hex},
                                 headers={'X-CSRF-Token': csrf})
        self.assertEqual(result.status_code, 200)
        data = result.get_json()
        return {'X-CSRF-Token': data['csrf'], 'X-Tab-Token': data['tabToken']}

    def test_active_confirmed_subscribers_only(self):
        with self.app.app_context():
            self.assertEqual(newsletter.subscriber_count(), 0)
            db = posts.get_db()
            db.executemany('INSERT INTO subscriptions(email,created_at,confirmed_at,unsubscribed_at) VALUES (?,?,?,?)', [
                ('pending@example.com', 1, None, None),
                ('active@example.com', 1, 2, None),
                ('left@example.com', 1, 2, 3),
            ])
            db.commit()
            self.assertEqual(newsletter.subscriber_count(), 1)
            db.execute("UPDATE subscriptions SET unsubscribed_at=4 WHERE email='active@example.com'")
            db.commit()
            self.assertEqual(newsletter.subscriber_count(), 0)

    def test_metrics_only_available_to_verified_editor_tab(self):
        self.reader.get('/')
        self.assertEqual(self.reader.put('/posts/measured-article/read', json={'completed': True}).status_code, 204)
        response = self.reader.put('/posts/measured-article/upvote', json={'upvoted': True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.get_json()), {'upvotes', 'upvoted', 'downvoted'})
        downvote = self.reader.put('/posts/measured-article/downvote', json={'downvoted': True})
        self.assertEqual(downvote.status_code, 200)
        self.assertEqual(downvote.get_json(), {'upvotes': 0, 'upvoted': False, 'downvoted': True})
        upvote_reader = self.app.test_client()
        self.assertEqual(upvote_reader.put('/posts/measured-article/upvote', json={'upvoted': True}).status_code, 200)
        other_reader = self.app.test_client()
        self.assertEqual(other_reader.put('/posts/measured-article/downvote', json={'downvoted': True}).status_code, 200)
        path = f'/shygarma/api/posts/{self.post_id}'
        self.assertEqual(self.reader.get(path).status_code, 401)
        headers = self.login()
        response = self.admin.get(path, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['view_count'], 1)
        self.assertEqual(response.get_json()['upvote_count'], 1)
        self.assertEqual(response.get_json()['downvote_count'], 2)
        self.assertEqual(self.admin.get(path).status_code, 401)
        workspace = self.admin.get('/shygarma/workspace', headers=headers)
        self.assertEqual(workspace.status_code, 200)
        markup = workspace.get_data(as_text=True)
        config = json.loads(re.search(r'window.EDITOR_CONFIG\s*=\s*(\{.*?\});', markup).group(1))
        self.assertEqual(config['subscriberCount'], 0)
        self.assertEqual(config['posts'][0]['view_count'], 1)
        self.assertEqual(config['posts'][0]['upvote_count'], 1)
        self.assertEqual(config['posts'][0]['downvote_count'], 2)
        self.assertIn('private', workspace.headers['Cache-Control'])
        for route in ('/', '/posts', '/posts/measured-article'):
            public = self.reader.get(route).get_data(as_text=True)
            for private_field in ('view_count', 'downvote_count', 'downvotes', '2 downvotes', 'subscriberCount', 'Newsletter subscribers'):
                self.assertNotIn(private_field, public)

    def test_drafts_start_at_zero_and_private_preview_does_not_count(self):
        headers = self.login()
        draft = self.admin.post('/shygarma/api/posts', json={'title': 'Private draft'}, headers=headers).get_json()
        self.assertEqual(draft['view_count'], 0)
        self.assertEqual(draft['upvote_count'], 0)
        self.assertEqual(draft['downvote_count'], 0)
        preview = self.admin.post(f'/shygarma/api/posts/{self.post_id}/preview',
                                  json={'version': 0}, headers=headers)
        self.assertEqual(preview.status_code, 200)
        self.assertNotIn('data-upvote', preview.get_json()['html'])
        with self.app.app_context():
            self.assertEqual(posts.get_edit(self.post_id)['view_count'], 0)


if __name__ == '__main__':
    unittest.main()
