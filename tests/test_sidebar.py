import os
import unittest

for key, value in {
    'API_ID': '1', 'API_HASH': 'test', 'BOT_TOKEN': '1:test', 'ADMINS': '1',
    'LOG_CHANNEL': '-1001', 'BIN_CHANNEL': '-1002',
    'DATABASE_URL': 'mongodb://localhost:27017', 'URL': 'https://example.com',
}.items():
    os.environ.setdefault(key, value)

from web.web_assets import build_page


class SidebarMarkupTests(unittest.TestCase):
    def test_admin_sidebar_has_accessible_collapsed_state(self):
        html = build_page('Test', '<main>Content</main>', role='admin').text
        self.assertIn('aria-controls="sidebar" aria-expanded="false"', html)
        self.assertIn('id="sidebar" aria-hidden="true" inert', html)
        self.assertIn('aria-label="Main navigation"', html)
        self.assertIn('prefers-reduced-motion:reduce', html)
        self.assertNotIn('id="sbOverlay"', html)
        self.assertNotIn('class="sb-header"', html)
        for name in ('Home', 'Posts', 'Playlists', 'Actors', 'Database Stats', 'Recycle Bin', 'Profile Settings'):
            self.assertIn(f'<span class="sb-label">{name}</span>', html)

    def test_guest_page_does_not_get_admin_sidebar(self):
        html = build_page('Test', '<main>Content</main>', role=None).text
        self.assertNotIn('id="sidebar"', html)
        self.assertNotIn('id="hamBtn"', html)
