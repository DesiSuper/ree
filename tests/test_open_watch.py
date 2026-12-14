import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

for key, value in {
    "API_ID": "1", "API_HASH": "test", "BOT_TOKEN": "1:test", "ADMINS": "1",
    "LOG_CHANNEL": "-1001", "BIN_CHANNEL": "-1002",
    "DATABASE_URL": "mongodb://localhost:27017", "URL": "https://example.com",
}.items():
    os.environ.setdefault(key, value)

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from pyrogram import enums

from plugins import commands
from stream_security import sign_params, verify
from web import stream_routes


class OpenWatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = web.Application()
        app.add_routes(stream_routes.routes)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_handoff_requires_valid_existing_stream_signature(self):
        query = sign_params(123, 60)
        with patch.object(stream_routes, "media_watch", AsyncMock()) as media, \
             patch.object(stream_routes, "_touch_stream") as touch:
            response = await self.client.get('/open-watch/123?' + query)
            page = await response.text()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            self.assertEqual(response.headers['Referrer-Policy'], 'no-referrer')
            self.assertIn('/watch/123?' + query.replace('&', '&amp;'), page)
            self.assertIn('tg.openLink(watchUrl())', page)
            self.assertIn('Copy watch link', page)
            self.assertNotIn('<video', page)
            media.assert_not_awaited()
            touch.assert_not_called()
        for path in ('/open-watch/123', '/open-watch/124?' + query,
                     '/open-watch/123?e=1&s=bad', '/open-watch/123?' + query + 'x',
                     '/open-watch/123?' + sign_params(123, -60)):
            resp = await self.client.get(path)
            self.assertEqual(resp.status, 403, path)
        bad_id = await self.client.get('/open-watch/not-a-number?' + query)
        self.assertEqual(bad_id.status, 400)

    async def test_only_signed_local_watch_link_is_constructed(self):
        query = sign_params(123, 60)
        response = await self.client.get('/open-watch/123?' + query + '&url=https://evil.example')
        page = await response.text()
        self.assertEqual(response.status, 200)
        self.assertNotIn('evil.example', page)
        self.assertIn('/watch/123?' + query.replace('&', '&amp;'), page)
        with patch.object(stream_routes, 'media_watch', AsyncMock(return_value='VIDEO')) as media:
            watch = await self.client.get('/watch/123?' + query)
            self.assertEqual((watch.status, await watch.text()), (200, 'VIDEO'))
            media.assert_awaited_once()

    async def test_pm_search_button_uses_handoff_but_group_and_link_are_unchanged(self):
        q = sign_params(99, 60)
        pm = SimpleNamespace(id=5, type=enums.ChatType.PRIVATE)
        group = SimpleNamespace(id=-10055, type=enums.ChatType.GROUP)
        pm_stream = commands._watch_button('Stream', 99, q, pm, external_pm=True)
        pm_link = commands._watch_button('Watch', 99, q, pm)
        group_stream = commands._watch_button('Stream', 99, q, group, external_pm=True)
        self.assertTrue(pm_stream.web_app.url.startswith('https://'))
        parsed = urlsplit(pm_stream.web_app.url)
        self.assertEqual(parsed.path, '/open-watch/99')
        args = parse_qs(parsed.query)
        self.assertTrue(verify(99, args['e'][0], args['s'][0]))
        self.assertIn('/watch/99?', pm_link.web_app.url)
        self.assertIsNone(group_stream.web_app)
        self.assertIn('/watch/99?', group_stream.url)
