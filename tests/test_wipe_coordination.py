import asyncio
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
from pyrogram.errors import QueryIdInvalid
from database import ia_filterdb
import library_maintenance
from plugins import index
from plugins.temp import wipe_library_TEMP as wipe
from utils import temp
from web import search_api


def query(data='wipe_lib#1'):
    return SimpleNamespace(data=data, from_user=SimpleNamespace(id=1), answer=AsyncMock(),
                           message=SimpleNamespace(id=50, chat=SimpleNamespace(id=1),
                                                   edit_text=AsyncMock(), edit=AsyncMock()))


class WipeCoordinationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = AsyncMongoMockClient().test
        self.collections = {'archive': self.db.archive, 'master': self.db.master}
        self.patches = [
            patch.object(wipe, 'FILE_COLLECTIONS', self.collections),
            patch.object(wipe, 'recycle_bin', self.db.recycle),
            patch.object(wipe, 'groups', self.db.groups),
            patch.object(wipe, 'group_search_cursors', self.db.cursors),
            patch.object(wipe, 'ADMINS', [1]),
            patch.object(index, 'ADMINS', [1]),
            patch.object(index, 'LOG_CHANNEL', 0),
            patch.object(wipe, '_invalidate_search_caches'),
        ]
        for p in self.patches:
            p.start()
        library_maintenance.end_wipe()
        index._QUEUE_ACTIVE = False
        index._ACTIVE_MSG_KEY = index._ACTIVE_JOB_KEY = None
        index.INDEX_QUEUE.clear()
        temp.CANCEL = False
        self.saved_scan_running = search_api.SCAN_STATE.get('running')
        search_api.SCAN_STATE['running'] = False

    async def asyncTearDown(self):
        for p in reversed(self.patches):
            p.stop()
        library_maintenance.end_wipe()
        index._QUEUE_ACTIVE = False
        index._ACTIVE_MSG_KEY = index._ACTIVE_JOB_KEY = None
        index.INDEX_QUEUE.clear()
        temp.CANCEL = False
        search_api.SCAN_STATE['running'] = self.saved_scan_running

    async def test_active_index_rejects_wipe_then_allows_it_only_after_job_finishes(self):
        await self.db.archive.insert_one({'_id': 'one'})
        await self.db.master.insert_one({'_id': 'one'})
        entered, release = asyncio.Event(), asyncio.Event()
        async def iterate(*_args):
            entered.set()
            await release.wait()
            yield SimpleNamespace(empty=True, media=None)
        bot = SimpleNamespace(get_chat=AsyncMock(return_value=SimpleNamespace(id=-100, title='C')),
                              iter_messages=iterate, send_message=AsyncMock())
        start = query('index#start#chan#1#0#archive')
        task = asyncio.create_task(index.index_files(bot, start))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            request = query()
            await wipe.wipe_library_confirm(bot, request)
            self.assertIn('Indexing/queue is active', request.answer.await_args.args[0])
            self.assertTrue(request.answer.await_args.kwargs['show_alert'])
            self.assertEqual(await self.db.archive.count_documents({}), 1)
            self.assertEqual(await self.db.master.count_documents({}), 1)
        finally:
            release.set()
            await asyncio.wait_for(task, 2)
        request = query()
        await wipe.wipe_library_confirm(bot, request)
        self.assertEqual(await self.db.archive.count_documents({}), 0)
        self.assertEqual(await self.db.master.count_documents({}), 0)
        self.assertIn('Library wiped', request.message.edit_text.await_args.args[0])
        self.assertFalse(library_maintenance.is_wiping())

    async def test_wipe_reservation_blocks_new_index_scan_sync_and_duplicate_wipe(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def slow_delete(_filter):
            entered.set()
            await release.wait()
            return SimpleNamespace(deleted_count=1)
        slow = SimpleNamespace(delete_many=AsyncMock(side_effect=slow_delete))
        with patch.object(wipe, 'FILE_COLLECTIONS', {'archive': slow}):
            request = query()
            task = asyncio.create_task(wipe.wipe_library_confirm(None, request))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertTrue(library_maintenance.is_wiping())
                start = query('index#start#chan#1#0#primary')
                with patch.object(index, 'index_files_to_db', AsyncMock()) as runner:
                    await index.index_files(None, start)
                runner.assert_not_awaited()
                self.assertIn('wipe in progress', start.answer.await_args.args[0])
                self.assertFalse(index.is_indexing_active())
                self.assertIsNone(search_api.start_group_scan())
                self.assertFalse(search_api.SCAN_STATE['running'])
                self.assertEqual(await ia_filterdb.sync_master_collection(), {'error': 'library wipe in progress'})
                duplicate = query()
                await wipe.wipe_library_confirm(None, duplicate)
                self.assertIn('already in progress', duplicate.answer.await_args.args[0])
            finally:
                release.set()
                await asyncio.wait_for(task, 2)
        self.assertFalse(library_maintenance.is_wiping())

    async def test_interrupted_wipe_releases_maintenance_flag(self):
        entered = asyncio.Event()
        async def hang(_filter):
            entered.set()
            await asyncio.Event().wait()
        with patch.object(wipe, 'FILE_COLLECTIONS', {'archive': SimpleNamespace(delete_many=hang)}):
            task = asyncio.create_task(wipe.wipe_library_confirm(None, query()))
            await asyncio.wait_for(entered.wait(), 2)
            self.assertTrue(library_maintenance.is_wiping())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(library_maintenance.is_wiping())

    async def test_wipe_waits_for_inflight_group_write_before_deleting(self):
        await self.db.groups.insert_one({'_id': 'old'})
        request = query()
        await search_api._AUTO_GROUP_LOCK.acquire()
        task = asyncio.create_task(wipe.wipe_library_confirm(None, request))
        try:
            for _ in range(30):
                if library_maintenance.is_wiping() and request.message.edit_text.await_count:
                    break
                await asyncio.sleep(0)
            self.assertTrue(library_maintenance.is_wiping())
            self.assertEqual(await self.db.groups.count_documents({}), 1)
        finally:
            search_api._AUTO_GROUP_LOCK.release()
            await asyncio.wait_for(task, 2)
        self.assertEqual(await self.db.groups.count_documents({}), 0)

    async def test_group_scan_endpoint_reports_wipe_not_fake_running(self):
        self.assertTrue(library_maintenance.try_begin_wipe())
        with patch.object(search_api, 'get_user_role', AsyncMock(return_value=('admin', 1))):
            result = await search_api.api_group_scan_all(None)
        self.assertEqual(result.status, 409)
        self.assertIn(b'Library wipe in progress', result.body)

    async def test_unauthorized_confirmation_never_deletes(self):
        await self.db.archive.insert_one({'_id': 'one'})
        request = query('wipe_lib#2')
        await wipe.wipe_library_confirm(None, request)
        self.assertEqual(await self.db.archive.count_documents({}), 1)
        self.assertFalse(library_maintenance.is_wiping())
        self.assertTrue(request.answer.await_args.kwargs['show_alert'])

    async def test_existing_group_scan_or_master_sync_blocks_wipe(self):
        for scan, master in ((True, False), (False, True)):
            with self.subTest(scan=scan, master=master), patch.dict(search_api.SCAN_STATE, {'running': scan}), \
                 patch.object(wipe, 'is_master_sync_running', return_value=master):
                request = query()
                await wipe.wipe_library_confirm(None, request)
                self.assertIn('active', request.answer.await_args.args[0])
                self.assertFalse(library_maintenance.is_wiping())

    async def test_expired_confirmation_does_not_delete(self):
        await self.db.archive.insert_one({'_id': 'one'})
        request = query()
        request.answer.side_effect = QueryIdInvalid()
        with self.assertLogs('plugins.temp.wipe_library_TEMP', level='WARNING'):
            await wipe.wipe_library_confirm(None, request)
        self.assertEqual(await self.db.archive.count_documents({}), 1)
        self.assertIn('Nothing was deleted', request.message.edit_text.await_args.args[0])
        self.assertFalse(library_maintenance.is_wiping())

    async def test_partial_delete_does_not_report_full_success(self):
        bad = SimpleNamespace(delete_many=AsyncMock(side_effect=RuntimeError('offline')))
        with patch.object(wipe, 'FILE_COLLECTIONS', {'archive': bad}), \
             self.assertLogs('plugins.temp.wipe_library_TEMP', level='ERROR'):
            request = query()
            await wipe.wipe_library_confirm(None, request)
        self.assertIn('Wipe incomplete', request.message.edit_text.await_args.args[0])
        self.assertFalse(library_maintenance.is_wiping())

    async def test_estimate_explains_separate_master_count_and_busy_index(self):
        await self.db.archive.insert_one({'_id': 'one'})
        await self.db.master.insert_one({'_id': 'one'})
        message = SimpleNamespace(from_user=SimpleNamespace(id=1), reply=AsyncMock())
        with patch.object(index, 'is_indexing_active', return_value=True):
            await wipe.wipe_library_cmd(None, message)
        text = message.reply.await_args.args[0]
        self.assertIn('Estimated records: <b>2</b>', text)
        self.assertIn('counted separately', text)
        self.assertIn('Indexing/queue is active', text)
