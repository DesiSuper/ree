"""STREAM_SECRET ab DB mein random-generate hokar store hota hai.

Guarantees:
1. Pehli call par random secret generate hokar Settings collection mein save.
2. Har baad / restart / naye worker ko WOHI secret milta hai (signed links
   restart par bhi valid rehte hain).
3. init_secret() signing key set karta hai — sign/verify round-trip kaam karta.
"""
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

from mongomock_motor import AsyncMongoMockClient

import stream_security
from database.users_chats_db import db


class StreamSecretDbTests(unittest.IsolatedAsyncioTestCase):
    async def test_secret_generated_once_stored_and_stable_across_instances(self):
        mongo = AsyncMongoMockClient()
        with patch.object(db, 'settings', mongo.test.Settings):
            s1 = await db.get_stream_secret()
            s2 = await db.get_stream_secret()
            self.assertTrue(len(s1) >= 32)
            self.assertEqual(s1, s2)          # dobara generate nahi hota

            doc = await mongo.test.Settings.find_one({'id': 'stream_secret'})
            self.assertEqual(doc['value'], s1)  # DB mein persist

            # "Restart / naya worker": naya object, wahi DB — wahi secret
            other = SimpleNamespace(settings=mongo.test.Settings)
            s3 = await db.__class__.get_stream_secret(other)
            self.assertEqual(s3, s1)

    async def test_concurrent_first_call_agrees_on_one_secret(self):
        mongo = AsyncMongoMockClient()
        with patch.object(db, 'settings', mongo.test.Settings):
            import asyncio
            results = await asyncio.gather(
                db.get_stream_secret(), db.get_stream_secret(),
                db.get_stream_secret())
            self.assertEqual(len(set(results)), 1)


class StreamSecretSigningTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._saved_key = stream_security._KEY
        stream_security._KEY = stream_security._FALLBACK_KEY

    def tearDown(self):
        stream_security._KEY = self._saved_key

    async def test_init_secret_sign_verify_roundtrip(self):
        fake = SimpleNamespace(get_stream_secret=AsyncMock(return_value='unit-secret-123'))
        await stream_security.init_secret(fake)
        fake.get_stream_secret.assert_awaited_once()

        q = stream_security.sign_params(55, None)   # ttl=None => e=0 deterministic
        self.assertEqual(q.split('&')[0], 'e=0')
        sig = q.split('&')[1].split('=', 1)[1]
        self.assertTrue(stream_security.verify(55, 0, sig))
        self.assertFalse(stream_security.verify(56, 0, sig))   # galat message id
        self.assertFalse(stream_security.verify(55, 0, sig + 'x'))  # tampered

        # init_secret idempotent — dobara DB nahi padhta
        await stream_security.init_secret(fake)
        fake.get_stream_secret.assert_awaited_once()
        self.assertEqual(stream_security.sign_params(55, None), q)

    async def test_reinit_after_restart_reproduces_same_signature(self):
        fake = SimpleNamespace(get_stream_secret=AsyncMock(return_value='stable-secret'))
        await stream_security.init_secret(fake)
        before = stream_security.sign_params(77, None)

        # Process restart simulation: key memory se gaya, DB se dobara aaya
        stream_security._KEY = stream_security._FALLBACK_KEY
        await stream_security.init_secret(fake)
        self.assertEqual(stream_security.sign_params(77, None), before)
        sig = before.split('&')[1].split('=', 1)[1]
        self.assertTrue(stream_security.verify(77, 0, sig))
