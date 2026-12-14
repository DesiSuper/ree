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

    async def test_old_handoff_link_redirects_to_local_signed_player(self):
        query = sign_params(123, 60)
        with patch.object(stream_routes, "media_watch", AsyncMock(return_value="VIDEO")) as media, \
             patch.object(stream_routes, "_touch_stream") as touch:
            response = await self.client.get('/open-watch/123?' + query + '&url=https://evil.example',
                                             allow_redirects=False)
            self.assertEqual(response.status, 302)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            self.assertEqual(response.headers['Referrer-Policy'], 'no-referrer')
            self.assertEqual(response.headers['Location'], '/watch/123?' + query)
            media.assert_not_awaited()
            touch.assert_not_called()
            watch = await self.client.get('/open-watch/123?' + query)
            self.assertEqual((watch.status, await watch.text()), (200, 'VIDEO'))
            self.assertEqual(watch.url.path, '/watch/123')
            media.assert_awaited_once()
            touch.assert_called_once_with(123)

    async def test_invalid_and_expired_signatures_are_rejected(self):
        query = sign_params(123, 60)
        for path in ('/open-watch/123', '/open-watch/124?' + query,
                     '/open-watch/123?e=1&s=bad', '/open-watch/123?' + query + 'x',
                     '/open-watch/123?' + sign_params(123, -60),
                     '/watch/123?e=1&s=bad'):
            resp = await self.client.get(path, allow_redirects=False)
            self.assertEqual(resp.status, 403, path)
        bad_id = await self.client.get('/open-watch/not-a-number?' + query)
        self.assertEqual(bad_id.status, 400)

    async def test_pm_stream_button_opens_signed_player_directly(self):
        q = sign_params(99, 60)
        pm = SimpleNamespace(id=5, type=enums.ChatType.PRIVATE)
        group = SimpleNamespace(id=-10055, type=enums.ChatType.GROUP)
        pm_stream = commands._watch_button('Stream', 99, q, pm)
        pm_link = commands._watch_button('Watch', 99, q, pm)
        group_stream = commands._watch_button('Stream', 99, q, group)
        self.assertTrue(pm_stream.web_app.url.startswith('https://'))
        parsed = urlsplit(pm_stream.web_app.url)
        self.assertEqual(parsed.path, '/watch/99')
        args = parse_qs(parsed.query)
        self.assertTrue(verify(99, args['e'][0], args['s'][0]))
        self.assertIn('/watch/99?', pm_link.web_app.url)
        self.assertIsNone(group_stream.web_app)
        self.assertIn('/watch/99?', group_stream.url)
