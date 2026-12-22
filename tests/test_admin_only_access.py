import os
import time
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

from utils import temp
from web import login_routes, web_assets


class AdminOnlyAuthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.saved_pending = dict(temp.REG_PENDING)
        temp.REG_PENDING = {}
        self.saved_sessions = dict(temp.USER_SESSIONS)
        temp.USER_SESSIONS = {}
        self.bot_send = AsyncMock()
        app = web.Application()
        app.add_routes(login_routes.login_routes)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        temp.REG_PENDING = self.saved_pending
        temp.USER_SESSIONS = self.saved_sessions
        await self.client.close()

    async def test_register_step1_rejects_non_admin(self):
        fake_db = SimpleNamespace(col=SimpleNamespace(find_one=AsyncMock(return_value=None)))
        with patch.object(login_routes, 'ADMINS', [1]), \
                patch.object(login_routes, 'web_db', fake_db), \
                patch.object(temp, 'BOT', SimpleNamespace(send_message=self.bot_send)):
            resp = await self.client.post('/api/register_step1', data={
                'tg_id': '999', 'email': 'x@example.com', 'password': 'password'},
                allow_redirects=False)
        self.assertIn('Sirf+bot+admin', resp.headers['Location'])
        self.bot_send.assert_not_awaited()
        self.assertEqual(temp.REG_PENDING, {})

    async def test_register_step2_rejects_non_admin_even_with_pending_otp(self):
        temp.REG_PENDING[999] = {'email': 'x@example.com', 'password': 'password',
                                 'otp': '123456', 'expiry': time.time() + 300}
        create = AsyncMock(return_value=(True, 'created'))
        fake_db = SimpleNamespace(col=SimpleNamespace(find_one=AsyncMock(return_value=None)),
                                  create_user=create)
        with patch.object(login_routes, 'ADMINS', [1]), patch.object(login_routes, 'web_db', fake_db):
            resp = await self.client.post('/api/register_step2', data={
                'tg_id': '999', 'otp': '123456'}, allow_redirects=False)
        self.assertIn('Sirf+bot+admin', resp.headers['Location'])
        create.assert_not_awaited()

    async def test_login_rejects_non_admin(self):
        user = {'tg_id': 999, 'password': 'whatever'}
        fake_db = SimpleNamespace(verify_login=AsyncMock(return_value=user),
                                  col=SimpleNamespace(update_one=AsyncMock()))
        with patch.object(login_routes, 'ADMINS', [1]), patch.object(login_routes, 'web_db', fake_db):
            resp = await self.client.post('/api/login', data={
                'email': 'x@example.com', 'password': 'password'}, allow_redirects=False)
        self.assertIn('Sirf+bot+admin', resp.headers['Location'])
        self.assertNotIn('Set-Cookie', resp.headers)

    async def test_forgot_password_rejects_non_admin(self):
        gen = AsyncMock(return_value='123456')
        fake_db = SimpleNamespace(generate_otp=gen)
        with patch.object(login_routes, 'ADMINS', [1]), patch.object(login_routes, 'web_db', fake_db):
            resp = await self.client.post('/api/forgot_password', data={'tg_id': '999'},
                                          allow_redirects=False)
        self.assertIn('Sirf+bot+admin', resp.headers['Location'])
        gen.assert_not_awaited()

    async def test_admin_can_register_and_login(self):
        create = AsyncMock(return_value=(True, 'created'))
        fake_db = SimpleNamespace(col=SimpleNamespace(find_one=AsyncMock(return_value=None)),
                                  create_user=create)
        with patch.object(login_routes, 'ADMINS', [1]), \
                patch.object(login_routes, 'web_db', fake_db), \
                patch.object(temp, 'BOT', SimpleNamespace(send_message=self.bot_send)):
            resp = await self.client.post('/api/register_step1', data={
                'tg_id': '1', 'email': 'a@example.com', 'password': 'password'},
                allow_redirects=False)
        self.assertIn('/verify_registration?tg_id=1', resp.headers['Location'])
        self.bot_send.assert_awaited_once()
        otp = temp.REG_PENDING[1]['otp']

        with patch.object(login_routes, 'ADMINS', [1]), patch.object(login_routes, 'web_db', fake_db):
            resp = await self.client.post('/api/register_step2', data={'tg_id': '1', 'otp': otp},
                                          allow_redirects=False)
        self.assertIn('Account+created', resp.headers['Location'])
        create.assert_awaited_once()

        user = {'tg_id': 1, 'password': 'whatever'}
        fake_login = SimpleNamespace(verify_login=AsyncMock(return_value=user),
                                     create_session=AsyncMock(),
                                     col=SimpleNamespace(update_one=AsyncMock()))
        with patch.object(login_routes, 'ADMINS', [1]), patch.object(login_routes, 'web_db', fake_login):
            resp = await self.client.post('/api/login', data={
                'email': 'a@example.com', 'password': 'password'}, allow_redirects=False)
        self.assertNotIn('err=', resp.headers['Location'])
        self.assertIn('user_session', resp.headers.get('Set-Cookie', ''))

    async def test_get_auth_denies_non_admin_session(self):
        req = SimpleNamespace(cookies={'user_session': 'tok-nonadmin'})
        temp.USER_SESSIONS['tok-nonadmin'] = {'tg_id': 999, 'expiry': time.time() + 600}
        with patch.object(web_assets, 'ADMINS', [1]):
            self.assertEqual(await web_assets.get_auth(req), (None, None))
        temp.USER_SESSIONS['tok-admin'] = {'tg_id': 1, 'expiry': time.time() + 600}
        req = SimpleNamespace(cookies={'user_session': 'tok-admin'})
        with patch.object(web_assets, 'ADMINS', [1]):
            self.assertEqual(await web_assets.get_auth(req), ('admin', 1))


class AdminMediaAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from web import actor_routes, post_routes, search_api
        self.api = search_api
        app = web.Application()
        app.add_routes(search_api.search_routes)
        app.add_routes(actor_routes.actor_routes)
        app.add_routes(post_routes.post_routes)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.saved_sessions = dict(temp.USER_SESSIONS)
        temp.USER_SESSIONS['admin-test'] = {'tg_id': 1, 'expiry': time.time() + 600}
        temp.USER_SESSIONS['other-test'] = {'tg_id': 999, 'expiry': time.time() + 600}
        self.admins = [patch.object(search_api, 'ADMINS', [1]), patch.object(web_assets, 'ADMINS', [1])]
        for p in self.admins:
            p.start()

    async def asyncTearDown(self):
        for p in self.admins:
            p.stop()
        temp.USER_SESSIONS.clear()
        temp.USER_SESSIONS.update(self.saved_sessions)
        await self.client.close()

    def init_data(self, uid):
        import hashlib, hmac, json, urllib.parse
        data = {'auth_date': str(int(time.time())), 'user': json.dumps({'id': uid})}
        check = '\n'.join(f'{k}={v}' for k, v in sorted(data.items()))
        secret = hmac.new(b'WebAppData', self.api.BOT_TOKEN.encode(), hashlib.sha256).digest()
        data['hash'] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        return urllib.parse.urlencode(data)

    async def test_private_endpoints_reject_guests_and_nonadmins(self):
        paths = ['/api/search', '/api/thumb?file_id=one', '/api/group/thumb?gid=1',
                 '/api/actor_suggest?q=a', '/api/actor/photo?id=1', '/api/post/photo?id=x']
        for path in paths:
            for kw in ({}, {'cookies': {'user_session': 'other-test'}},
                       {'headers': {'X-Telegram-Init-Data': self.init_data(999)}}):
                response = await self.client.get(path, **kw)
                self.assertEqual(response.status, 403, (path, kw))

    async def test_admin_session_and_telegram_init_data_can_load_thumbnails(self):
        with patch.object(self.api, '_wait_for_telegram', AsyncMock(return_value=object())), \
                patch.object(self.api, '_get_or_fetch_thumb', AsyncMock(return_value=b'cover')), \
                patch.object(self.api, '_get_or_fetch_group_thumb', AsyncMock(return_value=b'group')):
            for credentials in ({'cookies': {'user_session': 'admin-test'}},
                                {'headers': {'X-Telegram-Init-Data': self.init_data(1)}}):
                for path, body in (('/api/thumb?file_id=one', b'cover'),
                                   ('/api/group/thumb?gid=1', b'group')):
                    response = await self.client.get(path, **credentials)
                    self.assertEqual(response.status, 200)
                    self.assertEqual(await response.read(), body)
                    self.assertIn('no-store', response.headers['Cache-Control'])
            self.assertEqual((await self.client.get('/api/actor_suggest',
                            cookies={'user_session': 'admin-test'})).status, 200)
            for path in ('/api/actor/photo', '/api/post/photo'):
                self.assertEqual((await self.client.get(path,
                                 cookies={'user_session': 'admin-test'})).status, 400)

    async def test_nonadmin_cannot_reset_password_with_old_otp(self):
        reset = AsyncMock()
        app = web.Application()
        app.add_routes(login_routes.login_routes)
        async with TestClient(TestServer(app)) as client:
            with patch.object(login_routes, 'ADMINS', [1]), \
                    patch.object(login_routes, 'web_db', SimpleNamespace(verify_otp_and_reset=reset)):
                response = await client.post('/api/reset_password', data={'tg_id': '999',
                    'otp': '123456', 'new_password': 'password'}, allow_redirects=False)
        self.assertIn('Sirf+bot+admin', response.headers['Location'])
        reset.assert_not_awaited()
