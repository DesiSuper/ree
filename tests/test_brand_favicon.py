import os
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

for key, value in {
    'API_ID': '1', 'API_HASH': 'test', 'BOT_TOKEN': '1:test', 'ADMINS': '1',
    'LOG_CHANNEL': '-1001', 'BIN_CHANNEL': '-1002',
    'DATABASE_URL': 'mongodb://localhost:27017', 'URL': 'https://example.com',
}.items():
    os.environ.setdefault(key, value)

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from web import web_app, search_api, stream_routes
from web.brand import FAVICON_LINKS
from web.brand_routes import brand_routes
from web.utils import render_template
from web.web_assets import build_page


class BrandFaviconTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = web.Application()
        app.add_routes(brand_routes)
        app.add_routes(stream_routes.routes)
        app.add_routes(search_api.search_routes)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_public_icons_have_valid_formats_and_sizes(self):
        for name, size in [('brand-icon-32.png', 32), ('brand-icon-192.png', 192)]:
            response = await self.client.get('/' + name + '?v=1')
            self.assertEqual(response.status, 200)
            self.assertEqual(response.content_type, 'image/png')
            self.assertIn('public', response.headers['Cache-Control'])
            body = await response.read()
            self.assertEqual(body[:8], b'\x89PNG\r\n\x1a\n')
            self.assertEqual(struct.unpack('>II', body[16:24]), (size, size))
        response = await self.client.get('/favicon.ico')
        self.assertEqual(response.status, 200)
        self.assertTrue(response.content_type.startswith('image/'))
        icon = await response.read()
        self.assertEqual(icon[:4], b'\x00\x00\x01\x00')
        self.assertGreaterEqual(struct.unpack('<H', icon[4:6])[0], 3)
        head = await self.client.head('/brand-icon-32.png?v=1')
        self.assertEqual(head.status, 200)
        self.assertEqual(await head.read(), b'')

    async def test_brand_routes_are_registered_on_the_real_application(self):
        paths = {resource.canonical for resource in web_app.router.resources()}
        self.assertTrue({'/favicon.ico', '/brand-icon-32.png', '/brand-icon-192.png'} <= paths)

    async def test_all_page_templates_declare_the_same_versioned_icons(self):
        with patch.object(stream_routes, 'get_auth', AsyncMock(return_value=(None, None))):
            landing = await (await self.client.get('/')).text()
        mini = await (await self.client.get('/miniapp')).text()
        with patch.object(render_template, 'get_media_info', AsyncMock(return_value=SimpleNamespace(
                mime_type='video/mp4', file_name='Video.mp4'))):
            watch = await render_template.media_watch(123)
        dashboard = build_page('Home', '', role='admin').text
        guest = build_page('Login', '', role=None).text
        for html in (landing, mini, watch, dashboard, guest):
            self.assertIn(FAVICON_LINKS, html)
            self.assertNotIn('__FAVICON_LINKS__', html)
            self.assertIn('href="/favicon.ico?v=1"', html)
            self.assertIn('href="/brand-icon-32.png?v=1"', html)
            self.assertIn('href="/brand-icon-192.png?v=1"', html)
