import asyncio
import importlib.util
import io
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

from pyrogram.errors import BadRequest, FloodWait
from mongomock_motor import AsyncMongoMockClient
from database import ia_filterdb
import library_maintenance

HAS_PLUGIN = importlib.util.find_spec('plugins.temp.repair_library_TEMP') is not None
if HAS_PLUGIN:
    from plugins.temp import repair_library_TEMP as repair


class Video:
    file_id = 'freshfile'
    width = 1280
    height = 720
    duration = 90
    mime_type = 'video/mp4'
    thumbs = [SimpleNamespace(file_id='t' * 30)]


def cached(id=50, media=None):
    media = media or Video()
    return SimpleNamespace(id=id, media=SimpleNamespace(value='video'), video=media, document=None)


@unittest.skipUnless(HAS_PLUGIN, 'optional repair plugin has been removed')
class CombinedRepairTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mongo = AsyncMongoMockClient()
        self.col = self.mongo.test.Primary
        self.status = SimpleNamespace(id=9, chat=SimpleNamespace(id=77), edit=AsyncMock())
        self.run = repair.RepairRun(status=self.status)
        self.photo = SimpleNamespace(photo=SimpleNamespace(file_id='new_photo_id'))
        self.client = SimpleNamespace(send_cached_media=AsyncMock(side_effect=lambda **kw: cached(id=50 + self.client.send_cached_media.await_count)),
                                      download_media=AsyncMock(side_effect=lambda *a, **kw: io.BytesIO(b'thumb')),
                                      send_photo=AsyncMock(return_value=self.photo), delete_messages=AsyncMock(), send_message=AsyncMock())
        self.groups = self.mongo.test.QualityGroups
        self.patches = [patch.object(repair, 'groups', self.groups),
                        patch.object(repair, '_invalidate_search_caches'),
                        patch.object(repair, 'FILE_COLLECTIONS', {'primary': self.col}),
                        patch.object(ia_filterdb, 'FILE_COLLECTIONS', {'primary': self.col}),
                        patch.object(repair, '_pause', AsyncMock()),
                        patch.object(repair, 'should_probe_media', return_value=True),
                        patch.object(repair, 'probe_telegram_file', AsyncMock(return_value={'w': 1920, 'h': 1080, 'duration': 95}))]
        for p in self.patches: p.start()

    async def asyncTearDown(self):
        for p in reversed(self.patches): p.stop()
        self.mongo.close()
        repair._active_run = None
        library_maintenance.end_repair()

    async def add(self, ident, **fields):
        await self.col.insert_one({'_id': ident, 'file_ref': f'file-{ident}', 'file_name': 'Movie.mp4',
                                   'file_size': 1000, 'file_type': 'document', **fields})

    async def test_one_scan_repairs_both_and_preserves_web_posters(self):
        await self.add('both')
        await self.add('only_thumb', meta={'v': 2, 'mime': 'video/mp4', 'resolution_probe_v': 1})
        await self.add('only_meta', thumb_url='TG_ID:existing')
        await self.add('web', thumb_url='https://example.com/image.jpg', thumb_source='web')
        await self.add('done', thumb_url='NO_THUMB', meta={'v': 2, 'resolution_probe_v': 1})
        await self.col.update_one({'_id': 'only_thumb'}, {'$set': {'file_type': 'video'}})
        await self.col.update_one({'_id': 'done'}, {'$set': {'file_type': 'video'}})
        await repair.run_repair(self.client, self.run)
        self.assertEqual(self.run.total, 4)
        self.assertEqual(self.run.scanned, 4)
        self.assertEqual(self.run.meta, 3)
        self.assertEqual(self.run.probed, 3)
        self.assertEqual(self.run.thumbs, 2)
        self.assertEqual(self.client.send_cached_media.await_count, 4)
        both = await self.col.find_one({'_id': 'both'})
        self.assertEqual((both['meta']['w'], both['meta']['h'], both['duration']), (1920, 1080, 95))
        self.assertEqual(both['file_type'], 'video')
        self.assertEqual(both['thumb_url'], 'TG_ID:new_photo_id')
        self.assertEqual((await self.col.find_one({'_id': 'web'}))['thumb_url'], 'https://example.com/image.jpg')
        self.assertEqual((await self.col.find_one({'_id': 'only_meta'}))['thumb_url'], 'TG_ID:existing')
        self.client.delete_messages.assert_awaited_once()
        self.assertEqual(len(self.client.delete_messages.await_args.args[1]), 4)
        self.assertIn('repair complete', self.status.edit.await_args.args[0])

    async def test_random_gap_after_each_record_is_between_eight_and_fourteen_seconds(self):
        await self.add('first')
        await self.add('second')
        with patch.object(repair.random, 'uniform', return_value=11.0) as random_gap:
            await repair.run_repair(self.client, self.run)
        self.assertEqual(random_gap.call_count, 2)
        self.assertTrue(all(call.args == (8.0, 14.0) for call in random_gap.call_args_list))
        self.assertEqual([call.args for call in repair._pause.await_args_list],
                         [(self.run, 11.0), (self.run, 11.0)])

    async def test_paged_scan_closes_cursors_before_processing_and_visits_each_record_once(self):
        for i in range(7):
            await self.add(f'file-{i}')
        original_find = self.col.find
        open_cursors = []
        calls = []

        class TrackedCursor:
            def __init__(self, cursor):
                self.cursor = cursor
                open_cursors.append(self)

            def sort(self, *args):
                self.cursor = self.cursor.sort(*args)
                return self

            def limit(self, *args):
                self.cursor = self.cursor.limit(*args)
                return self

            async def to_list(self, *args, **kwargs):
                return await self.cursor.to_list(*args, **kwargs)

            async def close(self):
                await self.cursor.close()
                open_cursors.remove(self)

        async def process(_client, _col, doc, _run, _pending):
            self.assertFalse(open_cursors, 'cursor remained open during slow Telegram work')
            calls.append(doc['_id'])
            return True

        with patch.object(repair, 'REPAIR_PAGE_SIZE', 2), \
             patch.object(self.col, 'find', side_effect=lambda *a, **kw: TrackedCursor(original_find(*a, **kw))), \
             patch.object(repair, '_repair_file', side_effect=process):
            await repair.run_repair(self.client, self.run)
        self.assertEqual(calls, [f'file-{i}' for i in range(7)])
        self.assertEqual(self.run.scanned, 7)
        self.assertFalse(open_cursors)

    async def test_failed_next_page_restarts_after_last_processed_record(self):
        from pymongo.errors import CursorNotFound
        for i in range(5):
            await self.add(f'file-{i}')
        original_find = self.col.find
        fetches, seen = [], []

        class PageCursor:
            def __init__(self, cursor, fail):
                self.cursor, self.fail = cursor, fail
            def sort(self, *args):
                self.cursor = self.cursor.sort(*args)
                return self
            def limit(self, *args):
                self.cursor = self.cursor.limit(*args)
                return self
            async def to_list(self, *args, **kwargs):
                if self.fail:
                    raise CursorNotFound('cursor not found', 43)
                return await self.cursor.to_list(*args, **kwargs)
            async def close(self):
                await self.cursor.close()

        def find(*args, **kwargs):
            fetches.append(args[0])
            return PageCursor(original_find(*args, **kwargs), fail=len(fetches) == 2)

        async def process(_client, _col, doc, _run, _pending):
            seen.append(doc['_id'])
            return True

        with patch.object(repair, 'REPAIR_PAGE_SIZE', 2), \
             patch.object(self.col, 'find', side_effect=find), \
             patch.object(repair, '_repair_file', side_effect=process), \
             self.assertLogs('plugins.temp.repair_library_TEMP', level='WARNING'):
            await repair.run_repair(self.client, self.run)
        self.assertEqual(seen, [f'file-{i}' for i in range(5)])
        self.assertEqual(fetches[1], fetches[2])
        self.assertEqual(self.run.scanned, 5)
        self.assertIn('repair complete', self.status.edit.await_args.args[0])

    async def test_mixed_bson_id_types_are_not_skipped_between_pages(self):
        for fid in (1, 2, 'a', 'b'):
            await self.add(fid)
        seen = []
        async def process(_client, _col, doc, _run, _pending):
            seen.append(doc['_id'])
            return True
        with patch.object(repair, 'REPAIR_PAGE_SIZE', 1), \
             patch.object(repair, '_repair_file', side_effect=process):
            await repair.run_repair(self.client, self.run)
        self.assertEqual(seen, [1, 2, 'a', 'b'])
        self.assertEqual(self.run.scanned, 4)

    async def test_page_entries_are_rechecked_when_claimed(self):
        await self.add('a')
        await self.add('b')
        seen = []
        async def process(_client, col, doc, _run, _pending):
            seen.append(doc['_id'])
            if doc['_id'] == 'a':
                await col.update_one({'_id': 'b'}, {'$set': {
                    'file_type': 'video', 'thumb_url': 'NO_THUMB',
                    'meta': {'v': 2, 'resolution_probe_v': 1},
                }})
            return True
        with patch.object(repair, '_repair_file', side_effect=process):
            await repair.run_repair(self.client, self.run)
        self.assertEqual(seen, ['a'])
        self.assertNotIn(repair._RETRY_FIELD, await self.col.find_one({'_id': 'b'}))

    async def test_pymongo_cursor_not_found_during_page_read_restarts_same_page(self):
        from bson import Int64
        from mockupdb import MockupDB
        from pymongo import AsyncMongoClient

        server = MockupDB(auto_ismaster=True, max_wire_version=25)
        server.run()
        finds, getmores = [], []

        def respond(request):
            if request.command_name.lower() in ('hello', 'ismaster'):
                request.ok(ismaster=True, isWritablePrimary=True, minWireVersion=0, maxWireVersion=25)
            elif request.command_name == 'find':
                finds.append(request.doc)
                if len(finds) == 1:
                    request.ok(cursor={'id': Int64(123), 'ns': 'test.Files', 'firstBatch': [{'_id': 'b'}]})
                else:
                    request.ok(cursor={'id': Int64(0), 'ns': 'test.Files',
                                       'firstBatch': [{'_id': 'b'}, {'_id': 'c'}]})
            elif request.command_name == 'getMore':
                getmores.append(request.doc)
                request.command_err(code=43, errmsg='cursor not found')
            else:
                request.ok()
            return True

        server.autoresponds(respond)
        mongo = AsyncMongoClient(server.uri, serverSelectionTimeoutMS=5000)
        try:
            with self.assertLogs('plugins.temp.repair_library_TEMP', level='WARNING'):
                docs = await repair._read_repair_page(mongo.test.Files, {'pending': True}, self.run,
                                                      last_id='a', has_last=True)
            self.assertEqual([d['_id'] for d in docs], ['b', 'c'])
            self.assertEqual(len(finds), 2)
            self.assertEqual(len(getmores), 1)
            self.assertEqual(finds[0]['filter'], finds[1]['filter'])
            self.assertEqual(finds[0]['limit'], repair.REPAIR_PAGE_SIZE)
            self.assertEqual(finds[0]['sort'], {'_id': 1})
            repair._pause.assert_awaited_once_with(self.run, 1)
        finally:
            await mongo.close()
            server.stop()

    async def test_page_read_retry_exhaustion_stops_without_processing(self):
        from pymongo.errors import CursorNotFound
        await self.add('a')
        class BrokenCursor:
            def sort(self, *_args):
                return self
            def limit(self, *_args):
                return self
            async def to_list(self, **_kwargs):
                raise CursorNotFound('cursor not found', 43)
            async def close(self):
                pass
        with patch.object(self.col, 'find', side_effect=lambda *_a, **_kw: BrokenCursor()) as find, \
             self.assertLogs('plugins.temp.repair_library_TEMP', level='WARNING'):
            await repair.run_repair(self.client, self.run)
        self.assertEqual(find.call_count, repair.REPAIR_PAGE_ATTEMPTS)
        self.assertEqual(self.run.scanned, 0)
        self.client.send_cached_media.assert_not_awaited()
        self.assertIn('repair interrupted', self.status.edit.await_args.args[0])

    async def test_thumbnail_update_refreshes_group_cover_revision_and_cache(self):
        await self.add('covered')
        await self.groups.insert_one({'_id': 1, 'thumb_fid': 'covered', 'thumb_col': 'primary', 'thumb_revision': 'old'})
        await repair.run_repair(self.client, self.run)
        doc = await self.col.find_one({'_id': 'covered'})
        group = await self.groups.find_one({'_id': 1})
        self.assertNotEqual(doc['thumb_revision'], 'old')
        self.assertEqual(group['thumb_revision'], doc['thumb_revision'])
        self.assertGreaterEqual(repair._invalidate_search_caches.call_count, 1)

    async def test_group_revision_failure_is_reported_as_partial(self):
        await self.add('covered')
        with patch.object(self.groups, 'update_many', AsyncMock(side_effect=RuntimeError('offline'))), \
             self.assertLogs('plugins.temp.repair_library_TEMP', level='WARNING'):
            await repair.run_repair(self.client, self.run)
        self.assertEqual((await self.col.find_one({'_id': 'covered'}))['thumb_url'], 'TG_ID:new_photo_id')
        self.assertEqual((self.run.errors, self.run.group_errors), (1, 1))
        self.assertIn('group covers: <code>1</code>', self.status.edit.await_args.args[0])
        self.assertIn('finished with errors', self.status.edit.await_args.args[0])

    async def test_rerun_processes_no_completed_files(self):
        await self.add('one')
        await repair.run_repair(self.client, self.run)
        again = repair.RepairRun(status=self.status)
        await repair.run_repair(self.client, again)
        self.assertEqual(again.total, 0)
        self.assertEqual(self.client.send_cached_media.await_count, 1)

    async def test_failed_probe_preserves_dimensions_and_retries_until_success(self):
        await self.add('retry', file_name='Movie 1080p mp4', file_type='video',
                       meta={'v': 2, 'w': 640, 'h': 360, 'mime': 'video/mp4'},
                       quality_override='custom', thumb_url='NO_THUMB')
        with patch.object(repair, 'probe_telegram_file', AsyncMock(return_value={})), \
             self.assertLogs('plugins.temp.repair_library_TEMP', level='WARNING'):
            await repair.run_repair(self.client, self.run)
        doc = await self.col.find_one({'_id': 'retry'})
        self.assertEqual((doc['meta']['w'], doc['meta']['h']), (640, 360))
        self.assertNotIn('resolution_probe_v', doc['meta'])
        self.assertEqual((self.run.meta, self.run.probe_failed), (0, 1))
        self.assertEqual(doc[repair._RETRY_FIELD], self.run.token)
        self.assertIs(doc[repair.RESOLUTION_FAILURE_FIELD], True)
        # An editor override or a name change is not a successful probe.
        await self.col.update_one({'_id': 'retry'}, {'$set': {'file_name': 'renamed', 'file_type': 'document', 'meta.mime': 'application/octet-stream', 'quality_override': '4K'}})
        self.assertTrue(repair._needs_resolution(await self.col.find_one({'_id': 'retry'})))
        self.assertIn('Resolution probe failed (retry): <code>1</code>', self.status.edit.await_args.args[0])
        self.assertIn('finished with errors', self.status.edit.await_args.args[0])
        again = repair.RepairRun(status=self.status)
        await repair.run_repair(self.client, again)
        doc = await self.col.find_one({'_id': 'retry'})
        self.assertEqual((doc['meta']['w'], doc['meta']['h']), (1920, 1080))
        self.assertEqual(doc['meta']['resolution_probe_v'], 1)
        self.assertNotIn(repair._RETRY_FIELD, doc)
        self.assertEqual(doc['quality_override'], '4K')
        self.assertNotIn(repair.RESOLUTION_FAILURE_FIELD, doc)
        self.assertEqual((again.meta, again.probed, again.probe_failed), (1, 1, 0))
        final = repair.RepairRun(status=self.status)
        await repair.run_repair(self.client, final)
        self.assertEqual(final.total, 0)

    async def test_resolution_failure_propagates_to_copies_but_not_verified_records(self):
        cloud, master = self.mongo.test.Cloud, self.mongo.test.Master
        await self.add('f', thumb_url='NO_THUMB')
        await cloud.insert_one({'_id': 'f', 'meta': {'resolution_probe_v': 1}})
        await master.insert_one({'_id': 'f', 'file_type': 'document', 'thumb_url': 'NO_THUMB'})
        copies = {'primary': self.col, 'cloud': cloud, 'master': master}
        with patch.object(repair, 'FILE_COLLECTIONS', copies), \
             patch.object(ia_filterdb, 'FILE_COLLECTIONS', copies), \
             patch.object(repair, 'probe_telegram_file', AsyncMock(return_value={})), \
             self.assertLogs('plugins.temp.repair_library_TEMP', level='WARNING'):
            await repair._repair_file(self.client, self.col, await self.col.find_one({'_id': 'f'}), self.run, [])
        self.assertTrue((await self.col.find_one({'_id': 'f'}))[repair.RESOLUTION_FAILURE_FIELD])
        self.assertTrue((await master.find_one({'_id': 'f'}))[repair.RESOLUTION_FAILURE_FIELD])
        self.assertNotIn(repair.RESOLUTION_FAILURE_FIELD, await cloud.find_one({'_id': 'f'}))
        with patch.object(repair, 'FILE_COLLECTIONS', copies), patch.object(ia_filterdb, 'FILE_COLLECTIONS', copies):
            await repair._repair_file(self.client, self.col, await self.col.find_one({'_id': 'f'}), self.run, [])
        for col in copies.values():
            doc = await col.find_one({'_id': 'f'})
            self.assertNotIn(repair.RESOLUTION_FAILURE_FIELD, doc)
            self.assertEqual(doc['meta']['resolution_probe_v'], 1)

    async def test_new_records_across_collections_precede_previous_failures(self):
        cloud = self.mongo.test.Cloud
        await self.add('a-old')
        self.client.send_cached_media.side_effect = BadRequest('unavailable')
        with self.assertLogs('plugins.temp.repair_library_TEMP', level='WARNING'):
            await repair.run_repair(self.client, self.run)
        self.assertEqual((await self.col.find_one({'_id': 'a-old'}))[repair._RETRY_FIELD], self.run.token)

        await self.add('z-new')
        await cloud.insert_many([
            {'_id': 'a-failed-cloud', 'file_ref': 'file-a-failed-cloud', 'file_name': 'Movie.mp4',
             'file_type': 'document', repair._RETRY_FIELD: 'previous-run'},
            {'_id': 'z-new-cloud', 'file_ref': 'file-z-new-cloud', 'file_name': 'Movie.mp4',
             'file_type': 'document'},
        ])
        again = repair.RepairRun(status=self.status)
        sent = []
        async def send(**kwargs):
            sent.append(kwargs['file_id'])
            return cached(id=100 + len(sent))
        self.client.send_cached_media.side_effect = send
        cols = {'primary': self.col, 'cloud': cloud}
        with patch.object(repair, 'FILE_COLLECTIONS', cols), patch.object(ia_filterdb, 'FILE_COLLECTIONS', cols):
            await repair.run_repair(self.client, again)
        self.assertEqual(sent, ['file-z-new', 'file-z-new-cloud', 'file-a-old', 'file-a-failed-cloud'])
        for col, fid in ((self.col, 'z-new'), (self.col, 'a-old'), (cloud, 'z-new-cloud'), (cloud, 'a-failed-cloud')):
            self.assertNotIn(repair._RETRY_FIELD, await col.find_one({'_id': fid}))

    async def test_new_failures_are_deferred_to_next_run_not_retried_in_same_run(self):
        await self.add('a-fails')
        await self.add('z-new')
        await self.add('old-retry', **{repair._RETRY_FIELD: 'previous-run'})
        sent = []
        async def send(**kwargs):
            sent.append(kwargs['file_id'])
            if kwargs['file_id'] == 'file-a-fails':
                raise BadRequest('unavailable')
            return cached(id=100 + len(sent))
        self.client.send_cached_media.side_effect = send
        with self.assertLogs('plugins.temp.repair_library_TEMP', level='WARNING'):
            await repair.run_repair(self.client, self.run)
        self.assertEqual(sent, ['file-a-fails', 'file-z-new', 'file-old-retry'])
        self.assertEqual((await self.col.find_one({'_id': 'a-fails'}))[repair._RETRY_FIELD], self.run.token)
        self.assertNotIn(repair._RETRY_FIELD, await self.col.find_one({'_id': 'old-retry'}))

    async def test_failed_retry_remains_deferred_for_later_runs(self):
        await self.add('old-retry', **{repair._RETRY_FIELD: 'previous-run'})
        self.client.send_cached_media.side_effect = BadRequest('unavailable')
        with self.assertLogs('plugins.temp.repair_library_TEMP', level='WARNING'):
            await repair.run_repair(self.client, self.run)
        self.assertEqual(self.client.send_cached_media.await_count, 1)
        self.assertEqual((await self.col.find_one({'_id': 'old-retry'}))[repair._RETRY_FIELD], self.run.token)

    async def test_already_repaired_retry_marker_is_cleared_without_sending_media(self):
        await self.add('repaired', file_type='video', thumb_url='NO_THUMB',
                       meta={'v': 2, 'resolution_probe_v': 1}, **{repair._RETRY_FIELD: 'previous-run'})
        await repair.run_repair(self.client, self.run)
        self.client.send_cached_media.assert_not_awaited()
        self.assertNotIn(repair._RETRY_FIELD, await self.col.find_one({'_id': 'repaired'}))

    async def test_interrupted_record_is_durable_and_retried_after_new_work(self):
        await self.add('a-interrupted')
        self.client.send_cached_media.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await repair.run_repair(self.client, self.run)
        self.assertEqual((await self.col.find_one({'_id': 'a-interrupted'}))[repair._RETRY_FIELD], self.run.token)
        await self.add('z-new')
        sent = []
        async def send(**kwargs):
            sent.append(kwargs['file_id'])
            return cached(id=100 + len(sent))
        self.client.send_cached_media.side_effect = send
        await repair.run_repair(self.client, repair.RepairRun(status=self.status))
        self.assertEqual(sent, ['file-z-new', 'file-a-interrupted'])
        self.assertNotIn(repair._RETRY_FIELD, await self.col.find_one({'_id': 'a-interrupted'}))

    async def test_retry_marker_write_failure_interrupts_before_telegram_send(self):
        await self.add('unmarked')
        with patch.object(self.col, 'find_one_and_update', AsyncMock(side_effect=RuntimeError('database offline'))), \
             self.assertLogs('plugins.temp.repair_library_TEMP', level='ERROR'):
            await repair.run_repair(self.client, self.run)
        self.client.send_cached_media.assert_not_awaited()
        self.assertIn('repair interrupted', self.status.edit.await_args.args[0])

    async def test_real_mp4_bytes_change_wrong_360p_chip_to_probed_1080p(self):
        import media_probe
        from web import search_api
        def box(kind, payload):
            return (len(payload) + 8).to_bytes(4, 'big') + kind + payload
        tkhd = bytearray(84)
        tkhd[76:80] = (1920 * 65536).to_bytes(4, 'big')
        tkhd[80:84] = (1080 * 65536).to_bytes(4, 'big')
        hdlr = bytearray(12)
        hdlr[8:12] = b'vide'
        mp4 = box(b'ftyp', b'isom' + b'\0' * 4) + box(b'moov', box(b'trak', box(b'tkhd', tkhd) + box(b'mdia', box(b'hdlr', hdlr))))
        await self.add('clip', file_name='Movie 1080p mp4', file_type='video',
                       meta={'v': 1, 'w': 640, 'h': 360}, thumb_url='NO_THUMB')
        before = await self.col.find_one({'_id': 'clip'})
        self.assertEqual(search_api._build_results_list([before], 'none')[0]['res'], '360p')
        with patch.object(repair, 'probe_telegram_file', media_probe.probe_telegram_file), \
             patch.object(media_probe, 'fetch_file_range', AsyncMock(return_value=mp4)):
            await repair.run_repair(self.client, self.run)
        after = await self.col.find_one({'_id': 'clip'})
        self.assertEqual(search_api._build_results_list([after], 'none')[0]['res'], '1080p')
        self.assertEqual((self.run.probed, self.run.probe_failed), (1, 0))

    async def test_video_filename_with_normalized_extension_is_selected(self):
        await self.add('normalized', file_name='Some Video 1440p MP4', file_type='document',
                       meta={'v': 2, 'w': 640, 'h': 360}, thumb_url='NO_THUMB')
        await repair.run_repair(self.client, self.run)
        doc = await self.col.find_one({'_id': 'normalized'})
        self.assertEqual((doc['meta']['w'], doc['meta']['h']), (1920, 1080))
        self.assertEqual(self.run.probed, 1)

    async def test_failed_probe_with_old_metadata_keeps_old_version_and_repairs_thumbnail(self):
        await self.add('old', meta={'v': 1, 'w': 640, 'h': 360})
        with patch.object(repair, 'probe_telegram_file', AsyncMock(return_value={'w': 0, 'h': 1080})), \
             self.assertLogs('plugins.temp.repair_library_TEMP', level='WARNING'):
            await repair.run_repair(self.client, self.run)
        doc = await self.col.find_one({'_id': 'old'})
        self.assertEqual(doc['meta'], {'v': 1, 'w': 640, 'h': 360})
        self.assertTrue(doc['thumb_url'].startswith('TG_ID:'))
        self.assertEqual((self.run.probe_failed, self.run.thumbs), (1, 1))

    async def test_source_and_master_copies_receive_successful_probe(self):
        master = self.mongo.test.Master
        await self.add('shared', file_type='video', meta={'v': 2, 'w': 640, 'h': 360}, thumb_url='NO_THUMB')
        await master.insert_one(await self.col.find_one({'_id': 'shared'}))
        cols = {'primary': self.col, 'master': master}
        with patch.object(repair, 'FILE_COLLECTIONS', cols), patch.object(ia_filterdb, 'FILE_COLLECTIONS', cols):
            await repair.run_repair(self.client, self.run)
        for col in cols.values():
            doc = await col.find_one({'_id': 'shared'})
            self.assertEqual((doc['meta']['w'], doc['meta']['h'], doc['meta']['resolution_probe_v']), (1920, 1080, 1))
        self.assertEqual(self.client.send_cached_media.await_count, 1)

    async def test_failed_probe_still_retryable_if_thumbnail_floodwaits(self):
        await self.add('flood-probe', meta={'v': 1, 'w': 640, 'h': 360})
        self.client.send_photo.side_effect = [FloodWait(1), self.photo]
        with patch.object(repair, 'probe_telegram_file', AsyncMock(return_value={})) as probe, \
             self.assertLogs('plugins.temp.repair_library_TEMP', level='WARNING'):
            await repair.run_repair(self.client, self.run)
        self.assertEqual(probe.await_count, 1)
        self.assertEqual(self.run.probe_failed, 1)
        self.assertEqual((await self.col.find_one({'_id': 'flood-probe'}))['meta']['v'], 1)
        self.assertEqual(self.run.thumbs, 1)

    async def test_repair_reservation_blocks_another_repair(self):
        self.assertTrue(library_maintenance.try_begin_repair())
        self.assertFalse(library_maintenance.try_begin_repair())
        msg = SimpleNamespace(from_user=SimpleNamespace(id=1), reply=AsyncMock())
        with patch.object(repair, 'run_repair', AsyncMock()) as runner:
            await repair.repair_library_cmd(self.client, msg)
        runner.assert_not_awaited()
        self.assertIn('repair is already running', msg.reply.await_args.args[0])

    async def test_interrupted_repair_releases_reservation(self):
        entered = asyncio.Event()
        async def hang(*args):
            entered.set()
            await asyncio.Event().wait()
        msg = SimpleNamespace(from_user=SimpleNamespace(id=1), reply=AsyncMock(return_value=self.status))
        with patch.object(repair, 'run_repair', side_effect=hang):
            task = asyncio.create_task(repair.repair_library_cmd(self.client, msg))
            await asyncio.wait_for(entered.wait(), 2)
            self.assertTrue(library_maintenance.is_repairing())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(library_maintenance.is_repairing())

    async def test_missing_media_is_not_marked_as_no_thumbnail(self):
        await self.add('missing-media')
        self.client.send_cached_media.side_effect = None
        self.client.send_cached_media.return_value = SimpleNamespace(id=51, media=None)
        with self.assertLogs('plugins.temp.repair_library_TEMP', level='WARNING'):
            await repair.run_repair(self.client, self.run)
        doc = await self.col.find_one({'_id': 'missing-media'})
        self.assertNotIn('thumb_url', doc)
        self.assertNotIn('meta', doc)
        self.assertEqual(self.run.errors, 1)
        self.client.delete_messages.assert_awaited_once()

    async def test_no_thumbnail_is_marked_and_metadata_still_filled(self):
        await self.add('no-thumb')
        media = Video()
        media.thumbs = []
        self.client.send_cached_media.side_effect = lambda **kw: cached(media=media)
        await repair.run_repair(self.client, self.run)
        doc = await self.col.find_one({'_id': 'no-thumb'})
        self.assertEqual(doc['thumb_url'], 'NO_THUMB')
        self.assertEqual(doc['meta']['v'], 2)
        self.assertEqual((self.run.meta, self.run.no_thumb), (1, 1))
        self.client.send_photo.assert_not_awaited()

    async def test_other_collections_processed_but_actors_excluded(self):
        cloud = self.mongo.test.Cloud
        archive = self.mongo.test.Archive
        actors = self.mongo.test.Actors
        for col in (cloud, archive, actors):
            await col.insert_one({'_id': col.name, 'file_ref': col.name, 'file_name': 'Movie.mp4',
                                  'file_type': 'document', 'file_size': 100})
        with patch.object(repair, 'FILE_COLLECTIONS', {'primary': self.col, 'cloud': cloud, 'archive': archive}):
            await repair.run_repair(self.client, self.run)
        self.assertEqual(self.run.scanned, 2)
        self.assertEqual((await cloud.find_one({'_id': 'Cloud'}))['thumb_url'], 'TG_ID:new_photo_id')
        self.assertEqual((await archive.find_one({'_id': 'Archive'}))['meta']['v'], 2)
        self.assertNotIn('meta', await actors.find_one({'_id': 'Actors'}))

    async def test_web_poster_changed_during_upload_is_not_overwritten(self):
        await self.add('race', meta={'v': 2, 'resolution_probe_v': 1}, thumb_url='old')
        await self.col.update_one({'_id': 'race'}, {'$set': {'file_type': 'video'}})
        async def upload(**kwargs):
            await self.col.update_one({'_id': 'race'}, {'$set': {'thumb_source': 'web', 'thumb_url': 'web-new'}})
            return self.photo
        self.client.send_photo.side_effect = upload
        await repair.run_repair(self.client, self.run)
        self.assertEqual((await self.col.find_one({'_id': 'race'}))['thumb_url'], 'web-new')
        self.assertEqual(self.run.thumbs, 0)

    async def test_bad_requests_do_not_permanently_mark_files(self):
        await self.add('broken')
        self.client.send_cached_media.side_effect = BadRequest('bad request')
        with self.assertLogs('plugins.temp.repair_library_TEMP', level='WARNING'):
            await repair.run_repair(self.client, self.run)
        doc = await self.col.find_one({'_id': 'broken'})
        self.assertNotIn('thumb_url', doc)
        self.assertNotIn('meta', doc)
        self.assertEqual(self.run.errors, 1)
        self.assertIn('finished with errors', self.status.edit.await_args.args[0])

    async def test_upload_error_preserves_completed_meta_and_remains_retryable(self):
        await self.add('upload')
        self.client.send_photo.side_effect = BadRequest('forbidden')
        with self.assertLogs('plugins.temp.repair_library_TEMP', level='WARNING'):
            await repair.run_repair(self.client, self.run)
        doc = await self.col.find_one({'_id': 'upload'})
        self.assertEqual(doc['meta']['v'], 2)
        self.assertNotIn('thumb_url', doc)
        self.assertEqual(self.run.errors, 1)
        self.client.delete_messages.assert_awaited_once()

    async def test_floodwait_retries_same_file_and_cleans_both_messages(self):
        await self.add('flood')
        self.client.send_photo.side_effect = [FloodWait(1), self.photo]
        await repair.run_repair(self.client, self.run)
        self.assertEqual(self.client.send_cached_media.await_count, 2)
        self.assertEqual((self.run.meta, self.run.thumbs, self.run.errors), (1, 1, 0))
        self.assertEqual(len(self.client.delete_messages.await_args.args[1]), 2)

    async def test_stop_signal_skips_remaining_records_and_cleanup_runs(self):
        await self.add('first')
        await self.add('second')
        async def stop_after_first(*args, **kwargs):
            self.run.stop.set()
            return cached()
        self.client.send_cached_media.side_effect = stop_after_first
        await repair.run_repair(self.client, self.run)
        self.assertEqual(self.client.send_cached_media.await_count, 1)
        self.assertEqual(self.run.scanned, 1)
        self.assertEqual((await self.col.find_one({'_id': 'first'}))[repair._RETRY_FIELD], self.run.token)
        self.assertNotIn(repair._RETRY_FIELD, await self.col.find_one({'_id': 'second'}))
        self.assertIn('cancelled', self.status.edit.await_args.args[0])
        self.client.delete_messages.assert_awaited_once()

    async def test_failure_to_count_is_reported_as_interrupted(self):
        with patch.object(self.col, 'count_documents', AsyncMock(side_effect=RuntimeError('offline'))), \
             self.assertLogs('plugins.temp.repair_library_TEMP', level='ERROR'):
            await repair.run_repair(self.client, self.run)
        self.assertEqual(self.run.errors, 1)
        self.assertIn('interrupted', self.status.edit.await_args.args[0])

    async def test_cancel_button_is_admin_and_run_scoped(self):
        repair._active_run = self.run
        query = SimpleNamespace(data=f'repair_cancel:{self.run.token}', from_user=SimpleNamespace(id=2),
                                message=self.status, answer=AsyncMock())
        await repair.repair_cancel(None, query)
        self.assertFalse(self.run.stop.is_set())
        query.from_user.id = 1
        query.data = 'repair_cancel:other'
        await repair.repair_cancel(None, query)
        self.assertFalse(self.run.stop.is_set())
        query.data = f'repair_cancel:{self.run.token}'
        await repair.repair_cancel(None, query)
        self.assertTrue(self.run.stop.is_set())

    async def test_only_one_run_and_admin_guard(self):
        gate, entered = asyncio.Event(), asyncio.Event()
        async def work(*args):
            entered.set()
            await gate.wait()
        message = SimpleNamespace(from_user=SimpleNamespace(id=1), reply=AsyncMock(return_value=self.status))
        with patch.object(repair, 'run_repair', side_effect=work):
            task = asyncio.create_task(repair.repair_library_cmd(self.client, message))
            await entered.wait()
            duplicate = SimpleNamespace(from_user=SimpleNamespace(id=1), reply=AsyncMock())
            await repair.repair_library_cmd(self.client, duplicate)
            self.assertIn('already running', duplicate.reply.await_args.args[0])
            outsider = SimpleNamespace(from_user=SimpleNamespace(id=2), reply=AsyncMock())
            await repair.repair_library_cmd(self.client, outsider)
            outsider.reply.assert_not_awaited()
            gate.set()
            await task
        self.assertIsNone(repair._active_run)
