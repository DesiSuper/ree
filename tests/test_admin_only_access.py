"""Task 17: web is admin-only — sirf bot admin account bana sakta hai aur login kar sakta hai.

Premium system poora hata diya gaya hai; ye tests dono guarantees karte hain:
1. Non-admin register/login/forgot-password reject hota hai (koi OTP/session nahi banta).
2. get_auth non-admin session ko (None, None) lauta hai — poori app band.
"""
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
        # Attacker ke paas OTP bhi ho to bhi account nahi banega.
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
