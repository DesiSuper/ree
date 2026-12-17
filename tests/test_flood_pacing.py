import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

for key, value in {
    "API_ID": "1", "API_HASH": "test", "BOT_TOKEN": "1:test", "ADMINS": "1",
    "LOG_CHANNEL": "-1001", "BIN_CHANNEL": "-1002",
    "DATABASE_URL": "mongodb://localhost:27017", "URL": "https://example.com",
}.items():
    os.environ.setdefault(key, value)

from pyrogram import raw
from pyrogram.errors import FloodWait
from web.utils import custom_dl


class MediaFloodPacingTests(unittest.IsolatedAsyncioTestCase):
    async def test_flood_wait_pauses_concurrent_requests_and_retries_same_chunk(self):
        calls, flooded = [], asyncio.Event()
        async def invoke(query, **_kwargs):
            calls.append((query.offset, asyncio.get_running_loop().time()))
            if len(calls) == 1:
                flooded.set()
                raise FloodWait(0)
            return raw.types.upload.File(type=raw.types.storage.FileMp4(), mtime=0, bytes=b'ok')

        session = SimpleNamespace(invoke=AsyncMock(side_effect=invoke))
        location = raw.types.InputDocumentFileLocation(id=1, access_hash=1, file_reference=b'', thumb_size='')
        with patch.object(custom_dl, '_fetch_sem', asyncio.Semaphore(1)), \
             patch.object(custom_dl, '_fetch_cooldown_until', 0.0):
            first = asyncio.create_task(custom_dl.TGCustomYield()._get_chunk(session, location, 0, 1024))
            await flooded.wait()
            second = asyncio.create_task(custom_dl.TGCustomYield()._get_chunk(session, location, 1024, 1024))
            self.assertEqual(await asyncio.gather(first, second), [b'ok', b'ok'])
        self.assertEqual([item[0] for item in calls].count(0), 2)
        self.assertEqual([item[0] for item in calls].count(1024), 1)
        self.assertGreaterEqual(calls[1][1] - calls[0][1], 0.45)

    async def test_cancelling_during_shared_cooldown_does_not_send(self):
        session = SimpleNamespace(invoke=AsyncMock())
        location = raw.types.InputDocumentFileLocation(id=1, access_hash=1, file_reference=b'', thumb_size='')
        with patch.object(custom_dl, '_fetch_sem', asyncio.Semaphore(1)), \
             patch.object(custom_dl, '_fetch_cooldown_until', custom_dl.time.monotonic() + 10):
            task = asyncio.create_task(custom_dl.TGCustomYield()._get_chunk(session, location, 0, 1024))
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        session.invoke.assert_not_awaited()
