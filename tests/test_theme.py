import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

for key, value in {
    'API_ID': '1', 'API_HASH': 'test', 'BOT_TOKEN': '1:test', 'ADMINS': '1',
    'LOG_CHANNEL': '-1001', 'BIN_CHANNEL': '-1002',
    'DATABASE_URL': 'mongodb://localhost:27017', 'URL': 'https://example.com',
}.items():
    os.environ.setdefault(key, value)

from web import search_api, web_assets
from web.theme import MINI_SKIN, THEME_TOKENS, WATCH_SKIN, WEB_SKIN
from web.utils import render_template


class StreamingThemeTests(unittest.IsolatedAsyncioTestCase):
    def test_shared_web_pages_keep_dark_light_tokens_and_controls(self):
        html = web_assets.build_page('Test', '<main>Content</main>', role='admin').text
        self.assertIn(THEME_TOKENS, html)
        self.assertIn(WEB_SKIN, html)
        self.assertIn('html.light, body.light', html)
        self.assertIn("function toggleThemeFixed()", html)
        self.assertIn('id="sidebar"', html)
        self.assertIn('--accent:#e50914', html)

    async def test_miniapp_injects_theme_and_keeps_telegram_theme_updates(self):
        response = await search_api.miniapp_page(None)
        self.assertIn(THEME_TOKENS, response.text)
        self.assertIn(MINI_SKIN, response.text)
        self.assertNotIn('__THEME_TOKENS__', response.text)
        self.assertNotIn('__MINI_SKIN__', response.text)
        self.assertIn("tg.onEvent('themeChanged'", response.text)
        self.assertIn('id="results"', response.text)

    async def test_watch_player_receives_same_theme(self):
        info = SimpleNamespace(mime_type='video/mp4', file_name='Video.mp4')
        with patch.object(render_template, 'get_media_info', AsyncMock(return_value=info)):
            html = await render_template.media_watch(123)
        self.assertIn(THEME_TOKENS, html)
        self.assertIn(WATCH_SKIN, html)
        self.assertNotIn('__THEME_TOKENS__', html)
        self.assertNotIn('__WATCH_SKIN__', html)
        self.assertIn('id="inlinePlayerVideo"', html)
