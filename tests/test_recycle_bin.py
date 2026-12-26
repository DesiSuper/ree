import os
import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

for key, value in {
    "API_ID": "1", "API_HASH": "test", "BOT_TOKEN": "1:test", "ADMINS": "1",
    "LOG_CHANNEL": "-1001", "BIN_CHANNEL": "-1002",
    "DATABASE_URL": "mongodb://localhost:27017", "URL": "https://example.com",
}.items():
    os.environ.setdefault(key, value)

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from mongomock_motor import AsyncMongoMockClient
from pymongo.errors import DuplicateKeyError

from database import ia_filterdb as db_layer
from web import recycle_routes as recycle_web


class RecycleBinTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mongo = AsyncMongoMockClient()
        self.cols = {
            "primary": self.mongo.test.Primary,
            "cloud": self.mongo.test.Cloud,
            "archive": self.mongo.test.Archive,
        }
        self.recycle = self.mongo.test.RecycleBin
        self.groups = self.mongo.test.QualityGroups
        await self.recycle.create_index([("source_col", 1), ("file_id", 1)], unique=True)
        self.patches = [
            patch.object(db_layer, "COLLECTIONS", {**self.cols, "actors": self.mongo.test.Actors}),
            patch.object(db_layer, "FILE_COLLECTIONS", self.cols),
            patch.object(db_layer, "primary", self.cols["primary"]),
            patch.object(db_layer, "cloud", self.cols["cloud"]),
            patch.object(db_layer, "archive", self.cols["archive"]),
            patch.object(db_layer, "recycle_bin", self.recycle),
            patch.object(db_layer, "groups", self.groups),
            patch.object(db_layer, "_send_permanent_delete_backup", AsyncMock()),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    async def _file(self, collection="primary", fid="a", name="Film 1080p.mkv", **extra):
        doc = {"_id": fid, "file_name": name, "file_ref": f"ref-{fid}", "file_size": 1024}
        doc.update(extra)
        await self.cols[collection].insert_one(doc)
        return doc

    async def test_single_delete_moves_document_and_hides_it(self):
        await self._file(group_id="7")
        self.assertTrue(await db_layer.delete_single_file("a", "primary", deleted_by=42))
        self.assertIsNone(await self.cols["primary"].find_one({"_id": "a"}))
        self.assertIsNone(await db_layer.get_file_details("a"))
        total, docs = await db_layer.list_recycle_files()
        self.assertEqual(total, 1)
        self.assertEqual(docs[0]["deleted_by"], 42)
        stored = await self.recycle.find_one({})
        self.assertEqual(stored["original"]["file_ref"], "ref-a")

    async def test_restore_puts_file_back_and_rejoins_surviving_group(self):
        await self._file(group_id="7")
        await self.groups.insert_one({"_id": "7", "instance_id": "original", "file_ids": ["a", "b"], "files": [{"id": "a", "name": "Film 1080p.mkv"}], "group_type": "quality"})
        await db_layer.delete_single_file("a", "primary", deleted_by=1)
        await self.groups.update_one({"_id": "7"}, {"$pull": {"file_ids": "a", "files": {"id": "a"}}})
        _, docs = await db_layer.list_recycle_files()
        result = await db_layer.restore_recycle_file(str(docs[0]["_id"]))
        self.assertTrue(result["ok"])
        restored = await self.cols["primary"].find_one({"_id": "a"})
        self.assertEqual(restored["file_name"], "Film 1080p.mkv")
        group = await self.groups.find_one({"_id": "7"})
        self.assertIn("a", group["file_ids"])
        self.assertIn({"id": "a", "name": "Film 1080p.mkv"}, group["files"])
        self.assertEqual(await self.recycle.count_documents({}), 0)

    async def test_restore_rebuilds_a_dissolved_two_member_group(self):
        await self._file(group_id="7")
        await self._file(fid="b", name="Film 1080p.mkv", group_id="7")
        await self.groups.insert_one({"_id": "7", "instance_id": "original", "num": 7, "name": "Film",
                                      "file_ids": ["a", "b"],
                                      "files": [{"id": "a", "name": "Film 720p.mkv"},
                                                {"id": "b", "name": "Film 1080p.mkv"}],
                                      "group_type": "quality"})
        await db_layer.delete_single_file("a", "primary", deleted_by=1)
        await self.groups.delete_one({"_id": "7"})
        await self.cols["primary"].update_one({"_id": "b"}, {"$unset": {"group_id": ""}})
        _, docs = await db_layer.list_recycle_files()
        result = await db_layer.restore_recycle_file(str(docs[0]["_id"]))
        self.assertTrue(result["ok"])
        group = await self.groups.find_one({"_id": "7"})
        self.assertIsNotNone(group)
        self.assertEqual(set(group["file_ids"]), {"a", "b"})
        survivor = await self.cols["primary"].find_one({"_id": "b"})
        self.assertEqual(survivor["group_id"], "7")

    async def test_restore_does_not_join_a_reused_group_number(self):
        await self._file(group_id="7")
        await self.groups.insert_one({"_id": "7", "instance_id": "original", "file_ids": ["a", "b"]})
        await db_layer.delete_single_file("a", "primary")
        await self.groups.delete_one({"_id": "7"})
        await self.groups.insert_one({"_id": "7", "instance_id": "different", "file_ids": ["x", "y"]})
        entry = await self.recycle.find_one({"file_id": "a"})
        result = await db_layer.restore_recycle_file(entry["_id"])
        self.assertTrue(result["ok"])
        self.assertEqual((await self.groups.find_one({"_id": "7"}))["file_ids"], ["x", "y"])
        self.assertNotIn("group_id", await self.cols["primary"].find_one({"_id": "a"}))

    async def test_restore_does_not_rebuild_group_after_survivor_moves(self):
        await self._file(group_id="7")
        await self._file(fid="b", group_id="7")
        await self.groups.insert_one({"_id": "7", "instance_id": "original", "file_ids": ["a", "b"]})
        await db_layer.delete_single_file("a", "primary")
        await self.groups.delete_one({"_id": "7"})
        await self.groups.insert_one({"_id": "8", "instance_id": "different", "file_ids": ["b", "c"]})
        await self.cols["primary"].update_one({"_id": "b"}, {"$set": {"group_id": "8"}})
        entry = await self.recycle.find_one({"file_id": "a"})
        self.assertTrue((await db_layer.restore_recycle_file(entry["_id"]))["ok"])
        self.assertIsNone(await self.groups.find_one({"_id": "7"}))
        self.assertEqual((await self.cols["primary"].find_one({"_id": "b"}))["group_id"], "8")
        self.assertNotIn("group_id", await self.cols["primary"].find_one({"_id": "a"}))

    async def test_restore_respects_explicit_ungroup(self):
        await self._file(group_id="7")
        await self._file(fid="b", group_id="7")
        await self.groups.insert_one({"_id": "7", "instance_id": "original", "file_ids": ["a", "b"]})
        await db_layer.delete_single_file("a", "primary")
        await self.groups.delete_one({"_id": "7"})
        await self.cols["primary"].update_one({"_id": "b"}, {"$set": {"group_auto_excluded": True}, "$unset": {"group_id": ""}})
        entry = await self.recycle.find_one({"file_id": "a"})
        self.assertTrue((await db_layer.restore_recycle_file(entry["_id"]))["ok"])
        self.assertIsNone(await self.groups.find_one({"_id": "7"}))
        self.assertNotIn("group_id", await self.cols["primary"].find_one({"_id": "a"}))

    async def test_restore_does_not_rebuild_when_any_survivor_copy_is_excluded(self):
        await self._file(group_id="7")
        await self._file(fid="b", group_id="7")
        await self._file("cloud", fid="b", group_auto_excluded=True)
        await self.groups.insert_one({"_id": "7", "instance_id": "original", "file_ids": ["a", "b"]})
        await db_layer.delete_single_file("a", "primary")
        await self.groups.delete_one({"_id": "7"})
        entry = await self.recycle.find_one({"file_id": "a"})
        self.assertTrue((await db_layer.restore_recycle_file(entry["_id"]))["ok"])
        self.assertIsNone(await self.groups.find_one({"_id": "7"}))
        self.assertNotIn("group_id", await self.cols["primary"].find_one({"_id": "a"}))

    async def test_restore_returns_to_original_collection_with_other_copies(self):
        for target, other in (("primary", "cloud"), ("cloud", "archive"), ("archive", "primary")):
            with self.subTest(target=target, other=other):
                fid = "file-" + target
                original = await self._file(target, fid=fid, name="Original " + target)
                await self._file(other, fid=fid, name="Other " + other)
                self.assertTrue(await db_layer.delete_single_file(fid, target, deleted_by=1))
                entry = await self.recycle.find_one({"file_id": fid, "source_col": target})
                result = await db_layer.restore_recycle_file(entry["_id"])
                self.assertEqual(result, {"ok": True, "collection": target})
                self.assertEqual(await self.cols[target].find_one({"_id": fid}), original)
                self.assertEqual((await self.cols[other].find_one({"_id": fid}))["file_name"], "Other " + other)
                self.assertIsNone(await self.recycle.find_one({"_id": entry["_id"]}))

    async def test_restore_does_not_replace_a_copy_already_in_original_collection(self):
        await self._file("primary")
        await self._file("cloud")
        await db_layer.delete_single_file("a", "primary", deleted_by=1)
        entry = await self.recycle.find_one({"file_id": "a"})
        await self._file("primary", name="Newly indexed copy")
        result = await db_layer.restore_recycle_file(entry["_id"])
        self.assertFalse(result['ok'])
        self.assertTrue(result['conflict'])
        self.assertEqual(result['collection'], 'primary')
        self.assertEqual((await self.cols["primary"].find_one({"_id": "a"}))["file_name"], "Newly indexed copy")
        self.assertEqual(await self.cols["primary"].count_documents({"_id": "a"}), 1)
        self.assertEqual(await self.cols["cloud"].count_documents({"_id": "a"}), 1)
        self.assertIsNotNone(await self.recycle.find_one({"_id": entry["_id"]}))

    async def test_restore_handles_concurrent_insert_into_original_collection(self):
        await self._file("primary")
        await self._file("cloud")
        await db_layer.delete_single_file("a", "primary")
        entry = await self.recycle.find_one({"file_id": "a"})
        real_insert = self.cols["primary"].insert_one

        async def competing_insert(_doc):
            await real_insert({"_id": "a", "file_name": "Concurrent copy"})
            raise DuplicateKeyError("duplicate _id")

        with patch.object(self.cols["primary"], "insert_one", side_effect=competing_insert):
            result = await db_layer.restore_recycle_file(entry["_id"])
        self.assertTrue(result['conflict'])
        self.assertEqual(result['collection'], 'primary')
        self.assertEqual((await self.cols["primary"].find_one({"_id": "a"}))["file_name"], "Concurrent copy")
        self.assertIsNotNone(await self.recycle.find_one({"_id": entry["_id"]}))

    async def test_conflict_replace_is_explicit_and_keeps_other_collection(self):
        original = await self._file('primary', name='Old copy')
        other = await self._file('cloud', name='Other collection')
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a'})
        await self._file('primary', name='New indexed copy', group_id='9', group_auto_excluded=True)
        conflict = await db_layer.restore_recycle_file(entry['_id'])
        self.assertTrue(conflict['conflict'])
        result = await db_layer.restore_recycle_file(entry['_id'], replace=True, revision=conflict['revision'])
        self.assertEqual(result, {'ok': True, 'collection': 'primary', 'replaced': True})
        restored = await self.cols['primary'].find_one({'_id': 'a'})
        self.assertEqual(restored['file_name'], original['file_name'])
        self.assertEqual(restored['group_id'], '9')
        self.assertTrue(restored['group_auto_excluded'])
        self.assertEqual(await self.cols['cloud'].find_one({'_id': 'a'}), other)
        self.assertIsNone(await self.recycle.find_one({'_id': entry['_id']}))

    async def test_replace_old_snapshot_keeps_legacy_web_thumbnail(self):
        await self._file('primary', name='Old copy', thumb_url='TG_ID:old')
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a'})
        await self._file('primary', name='New copy', thumb_url='TG_ID:admin', thumb_source='web', thumb_revision='r1')
        conflict = await db_layer.restore_recycle_file(entry['_id'])
        result = await db_layer.restore_recycle_file(entry['_id'], replace=True, revision=conflict['revision'])
        self.assertTrue(result['ok'])
        doc = await self.cols['primary'].find_one({'_id': 'a'})
        self.assertEqual(doc['file_name'], 'Old copy')
        self.assertEqual(doc['thumb_url'], 'TG_ID:admin')
        self.assertEqual(doc['thumb_revision'], 'r1')
        self.assertIs(doc['thumb_admin_set'], True)
        self.assertIs(doc['is_thumb_permanent'], True)

    async def test_stale_confirmation_never_replaces_newer_record(self):
        await self._file('primary', name='Old copy')
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a'})
        await self._file('primary', name='New copy')
        conflict = await db_layer.restore_recycle_file(entry['_id'])
        await self.cols['primary'].update_one({'_id': 'a'}, {'$set': {'file_name': 'Edited again'}})
        result = await db_layer.restore_recycle_file(entry['_id'], replace=True, revision=conflict['revision'])
        self.assertTrue(result['conflict'])
        self.assertNotEqual(result['revision'], conflict['revision'])
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'a'}))['file_name'], 'Edited again')
        self.assertIsNotNone(await self.recycle.find_one({'_id': entry['_id']}))

    async def test_compare_and_replace_rejects_change_after_revision_check(self):
        await self._file('primary', name='Old copy')
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a'})
        await self._file('primary', name='New copy')
        conflict = await db_layer.restore_recycle_file(entry['_id'])
        actual = db_layer._replace_if_unchanged
        async def concurrent_edit(col, current, restored):
            await col.update_one({'_id': 'a'}, {'$set': {'file_name': 'Concurrent edit'}})
            return await actual(col, current, restored)
        with patch.object(db_layer, '_replace_if_unchanged', side_effect=concurrent_edit):
            result = await db_layer.restore_recycle_file(entry['_id'], replace=True, revision=conflict['revision'])
        self.assertTrue(result['changed'])
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'a'}))['file_name'], 'Concurrent edit')
        self.assertIsNotNone(await self.recycle.find_one({'_id': entry['_id']}))

    async def test_purge_conflicting_entry_leaves_live_file(self):
        await self._file('primary', name='Old copy')
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a'})
        live = await self._file('primary', name='New copy')
        self.assertTrue((await db_layer.restore_recycle_file(entry['_id']))['conflict'])
        self.assertTrue(await db_layer.purge_recycle_file(entry['_id']))
        self.assertEqual(await self.cols['primary'].find_one({'_id': 'a'}), live)
        self.assertIsNone(await self.recycle.find_one({'_id': entry['_id']}))

    async def test_second_delete_does_not_replace_existing_bin_entry(self):
        await self._file('primary', name='First copy')
        self.assertTrue(await db_layer.delete_single_file('a', 'primary'))
        entry = await self.recycle.find_one({'file_id': 'a'})
        live = await self._file('primary', name='Reindexed copy')
        self.assertFalse(await db_layer.delete_single_file('a', 'primary'))
        self.assertEqual(await self.recycle.find_one({'_id': entry['_id']}), entry)
        self.assertEqual(await self.cols['primary'].find_one({'_id': 'a'}), live)

    async def test_bulk_delete_reports_conflict_without_overwriting_bin(self):
        await self._file('primary', name='Film old')
        self.assertTrue(await db_layer.delete_single_file('a', 'primary'))
        old = await self.recycle.find_one({'file_id': 'a'})
        await self._file('primary', name='Film new')
        await self._file('primary', fid='b', name='Film other')
        moved, failed = await db_layer.delete_files('Film', 'primary', detailed=True)
        self.assertEqual((moved, failed), (1, 1))
        self.assertEqual(await self.recycle.find_one({'_id': old['_id']}), old)
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'a'}))['file_name'], 'Film new')
        self.assertIsNone(await self.cols['primary'].find_one({'_id': 'b'}))
        self.assertIsNotNone(await self.recycle.find_one({'file_id': 'b'}))

    async def test_bulk_delete_does_not_remove_file_edited_after_snapshot(self):
        await self._file('primary', name='Film old')
        actual = db_layer._move_to_recycle
        async def concurrent_edit(*args, **kwargs):
            saved = await actual(*args, **kwargs)
            await self.cols['primary'].update_one({'_id': 'a'}, {'$set': {'file_name': 'Edited during delete'}})
            return saved
        with patch.object(db_layer, '_move_to_recycle', side_effect=concurrent_edit):
            moved, failed = await db_layer.delete_files('Film', 'primary', detailed=True)
        self.assertEqual((moved, failed), (0, 1))
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'a'}))['file_name'], 'Edited during delete')
        self.assertEqual((await self.recycle.find_one({'file_id': 'a'}))['original']['file_name'], 'Film old')

    async def test_single_delete_does_not_remove_file_edited_after_snapshot(self):
        await self._file('primary', name='Film old')
        actual = db_layer._move_to_recycle
        async def concurrent_edit(*args, **kwargs):
            saved = await actual(*args, **kwargs)
            await self.cols['primary'].update_one({'_id': 'a'}, {'$set': {'file_name': 'Edited during delete'}})
            return saved
        with patch.object(db_layer, '_move_to_recycle', side_effect=concurrent_edit):
            self.assertFalse(await db_layer.delete_single_file('a', 'primary'))
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'a'}))['file_name'], 'Edited during delete')
        self.assertEqual((await self.recycle.find_one({'file_id': 'a'}))['original']['file_name'], 'Film old')

    async def test_purge_and_second_restore_are_blocked_during_restore(self):
        await self._file('primary', name='Old copy')
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a'})
        started, release = asyncio.Event(), asyncio.Event()
        async def wait_in_mirror(*args, **kwargs):
            started.set()
            await release.wait()
        with patch.object(db_layer, '_restore_source_mirror', side_effect=wait_in_mirror):
            task = asyncio.create_task(db_layer.restore_recycle_file(entry['_id']))
            try:
                await asyncio.wait_for(started.wait(), 3)
                self.assertFalse(await db_layer.purge_recycle_file(entry['_id']))
                self.assertTrue((await db_layer.restore_recycle_file(entry['_id']))['changed'])
            finally:
                release.set()
            self.assertTrue((await task)['ok'])
        self.assertIsNone(await self.recycle.find_one({'_id': entry['_id']}))

    async def test_expired_restore_claim_allows_recovery(self):
        await self._file('primary')
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a'})
        await self.recycle.update_one({'_id': entry['_id']}, {'$set': {'restore_lock': {'token': 'old', 'expires': time.time() - 1}}})
        self.assertTrue((await db_layer.restore_recycle_file(entry['_id']))['ok'])
        self.assertIsNone(await self.recycle.find_one({'_id': entry['_id']}))

    async def test_bulk_delete_saves_group_snapshot_for_later_restore(self):
        await self._file(name='Target video', group_id='7')
        await self._file(fid='b', name='Other video', group_id='7')
        await self.groups.insert_one({'_id': '7', 'instance_id': 'unique-group', 'file_ids': ['a', 'b']})
        self.assertEqual(await db_layer.delete_files('Target video', 'primary'), 1)
        entry = await self.recycle.find_one({'file_id': 'a'})
        self.assertEqual(entry['group_snapshot']['instance_id'], 'unique-group')
        await self.groups.delete_one({'_id': '7'})
        self.assertTrue((await db_layer.restore_recycle_file(entry['_id']))['ok'])
        self.assertEqual(set((await self.groups.find_one({'_id': '7'}))['file_ids']), {'a', 'b'})

    async def test_partial_restore_retries_without_mistaking_own_copy_for_conflict(self):
        original = await self._file('primary', name='Saved file')
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a'})
        with patch.object(db_layer, '_restore_source_mirror', AsyncMock(side_effect=RuntimeError('offline'))):
            result = await db_layer.restore_recycle_file(entry['_id'])
        self.assertFalse(result['ok'])
        self.assertIsNotNone(await self.recycle.find_one({'_id': entry['_id']}))
        self.assertIn('_restore_pending', await self.cols['primary'].find_one({'_id': 'a'}))
        result = await db_layer.restore_recycle_file(entry['_id'])
        self.assertTrue(result['ok'])
        self.assertEqual(await self.cols['primary'].find_one({'_id': 'a'}), original)
        self.assertIsNone(await self.recycle.find_one({'_id': entry['_id']}))

    async def test_partial_restore_never_overwrites_new_edits_or_reindexed_copy(self):
        await self._file('primary', name='Saved file')
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a'})
        with patch.object(db_layer, '_restore_source_mirror', AsyncMock(side_effect=RuntimeError('offline'))):
            self.assertFalse((await db_layer.restore_recycle_file(entry['_id']))['ok'])
        await self.cols['primary'].update_one({'_id': 'a'}, {'$set': {'file_name': 'Edited after failure'}})
        conflict = await db_layer.restore_recycle_file(entry['_id'])
        self.assertTrue(conflict['conflict'])
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'a'}))['file_name'], 'Edited after failure')
        self.assertIsNotNone(await self.recycle.find_one({'_id': entry['_id']}))
        await self.cols['primary'].replace_one({'_id': 'a'}, {'_id': 'a', 'file_name': 'Reindexed'})
        conflict = await db_layer.restore_recycle_file(entry['_id'])
        self.assertTrue(conflict['conflict'])
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'a'}))['file_name'], 'Reindexed')

    async def test_partial_restore_can_be_purged_without_deleting_live_copy(self):
        await self._file('primary', name='Saved file')
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a'})
        with patch.object(db_layer, '_restore_source_mirror', AsyncMock(side_effect=RuntimeError('offline'))):
            await db_layer.restore_recycle_file(entry['_id'])
        self.assertTrue(await db_layer.purge_recycle_file(entry['_id']))
        live = await self.cols['primary'].find_one({'_id': 'a'})
        self.assertEqual(live['file_name'], 'Saved file')
        self.assertNotIn('_restore_pending', live)
        self.assertIsNone(await self.recycle.find_one({'_id': entry['_id']}))

    async def test_partial_restore_after_group_write_failure_retries(self):
        await self._file('primary', name='Saved file')
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a'})
        with patch.object(db_layer, '_restore_group_membership', AsyncMock(side_effect=RuntimeError('offline'))):
            self.assertFalse((await db_layer.restore_recycle_file(entry['_id']))['ok'])
        self.assertTrue((await db_layer.restore_recycle_file(entry['_id']))['ok'])
        self.assertNotIn('_restore_pending', await self.cols['primary'].find_one({'_id': 'a'}))

    async def test_partial_group_mutation_can_be_retried_without_new_conflict(self):
        await self._file('primary', 'a', 'Saved file', group_id='7')
        await self._file('primary', 'b', 'Other', group_id='7')
        await self.groups.insert_one({'_id': '7', 'instance_id': 'g1', 'file_ids': ['a', 'b']})
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a'})
        async def partial_group_write(*_args):
            await self.cols['primary'].update_one({'_id': 'a'}, {'$set': {'group_id': '7'}})
            raise RuntimeError('Group mark failed')
        with patch.object(db_layer, '_restore_group_membership', side_effect=partial_group_write):
            self.assertFalse((await db_layer.restore_recycle_file(entry['_id']))['ok'])
        self.assertTrue((await db_layer.restore_recycle_file(entry['_id']))['ok'])
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'a'}))['group_id'], '7')
        self.assertIsNone(await self.recycle.find_one({'_id': entry['_id']}))

    async def test_restore_keeps_recycle_entry_if_original_collection_write_fails(self):
        await self._file("primary")
        await self._file("cloud")
        await db_layer.delete_single_file("a", "primary")
        entry = await self.recycle.find_one({"file_id": "a"})
        with patch.object(self.cols["primary"], "insert_one", AsyncMock(side_effect=RuntimeError("write failed"))):
            result = await db_layer.restore_recycle_file(entry["_id"])
        self.assertFalse(result["ok"])
        self.assertIsNotNone(await self.recycle.find_one({"_id": entry["_id"]}))
        self.assertIsNone(await self.cols["primary"].find_one({"_id": "a"}))
        self.assertIsNotNone(await self.cols["cloud"].find_one({"_id": "a"}))

    async def test_preview_caption_delete_only_archived_and_only_unchanged_matches(self):
        await self._file('archive', 'tag', 'opaque.mp4', caption='Downloaded By')
        await self._file('archive', 'name', 'Downloaded film.mp4', caption='other')
        await self._file('archive', 'changed', 'opaque2.mp4', caption='Downloaded')
        await self._file('archive', 'unrelated', 'other.mp4', caption='different')
        await self._file('primary', 'tag', 'opaque.mp4', caption='Downloaded By')
        preview = await db_layer.preview_source_delete('Downloaded', 'archive')
        self.assertEqual({d['_id'] for d in preview['archive']}, {'tag', 'name', 'changed'})
        self.assertEqual(await self.recycle.count_documents({}), 0)
        await self.cols['archive'].update_one({'_id': 'changed'}, {'$set': {'caption': 'different'}})
        await self._file('archive', 'new', 'late.mp4', caption='Downloaded')
        moved, failed = await db_layer.execute_source_delete_preview(preview, deleted_by=7)
        self.assertEqual((moved, failed), (2, 1))
        self.assertEqual({d['file_id'] async for d in self.recycle.find({})}, {'tag', 'name'})
        for fid in ('changed', 'unrelated', 'new'):
            self.assertIsNotNone(await self.cols['archive'].find_one({'_id': fid}))
        self.assertIsNotNone(await self.cols['primary'].find_one({'_id': 'tag'}))

    async def test_bot_archive_caption_command_confirms_end_to_end(self):
        from plugins import commands
        commands._DELETE_PREVIEWS.clear()
        self.addCleanup(commands._DELETE_PREVIEWS.clear)
        await self._file('archive', 'tag', 'opaque.mp4', caption='Downloaded By')
        await self._file('primary', 'tag', 'opaque.mp4', caption='Downloaded By')
        status = SimpleNamespace(edit=AsyncMock())
        message = SimpleNamespace(command=['delete', 'archive', 'Downloaded'], from_user=SimpleNamespace(id=1),
                                  reply=AsyncMock(return_value=status))
        from web import search_api
        with patch.object(commands, 'ADMINS', [1]), patch.object(commands, '_clear_web_search_cache'), \
             patch.object(search_api, 'groups', self.groups), patch.object(search_api, 'FILE_COLLECTIONS', self.cols):
            await commands.delete_file_cmd(None, message)
            self.assertIsNotNone(await self.cols['archive'].find_one({'_id': 'tag'}))
            self.assertEqual(await self.recycle.count_documents({}), 0)
            token = next(iter(commands._DELETE_PREVIEWS))
            query = SimpleNamespace(from_user=SimpleNamespace(id=1), data=f'delpreview#yes#{token}',
                                    answer=AsyncMock(), message=status)
            await commands.delete_preview_callback(None, query)
        self.assertIsNone(await self.cols['archive'].find_one({'_id': 'tag'}))
        self.assertIsNotNone(await self.cols['primary'].find_one({'_id': 'tag'}))
        self.assertIsNotNone(await self.recycle.find_one({'source_col': 'archive', 'file_id': 'tag'}))
        self.assertIn('Moved `1`', status.edit.await_args.args[0])

    async def test_confirmed_bot_delete_cleans_group_and_preserves_snapshot_for_restore(self):
        from plugins import commands
        from web import search_api
        commands._DELETE_PREVIEWS.clear()
        self.addCleanup(commands._DELETE_PREVIEWS.clear)
        await self._file('primary', 'a', 'Target', caption='Downloaded', group_id='7')
        await self._file('primary', 'b', 'Other', group_id='7')
        await self.groups.insert_one({'_id': '7', 'instance_id': 'g1', 'file_ids': ['a', 'b'],
                                      'files': [{'id': 'a', 'name': 'Target'}, {'id': 'b', 'name': 'Other'}]})
        status = SimpleNamespace(edit=AsyncMock())
        message = SimpleNamespace(command=['delete', 'primary', 'Downloaded'], from_user=SimpleNamespace(id=1),
                                  reply=AsyncMock(return_value=status))
        with patch.object(commands, 'ADMINS', [1]), patch.object(commands, '_clear_web_search_cache'), \
             patch.object(search_api, 'groups', self.groups), patch.object(search_api, 'FILE_COLLECTIONS', self.cols):
            await commands.delete_file_cmd(None, message)
            token = next(iter(commands._DELETE_PREVIEWS))
            query = SimpleNamespace(from_user=SimpleNamespace(id=1), data=f'delpreview#yes#{token}',
                                    answer=AsyncMock(), message=status)
            await commands.delete_preview_callback(None, query)
        self.assertIsNone(await self.groups.find_one({'_id': '7'}))
        self.assertNotIn('group_id', await self.cols['primary'].find_one({'_id': 'b'}))
        entry = await self.recycle.find_one({'file_id': 'a'})
        self.assertEqual(entry['group_snapshot']['instance_id'], 'g1')
        self.assertTrue((await db_layer.restore_recycle_file(entry['_id']))['ok'])
        self.assertEqual(set((await self.groups.find_one({'_id': '7'}))['file_ids']), {'a', 'b'})

    async def test_bot_delete_all_cleans_group_metadata(self):
        from plugins import commands
        from web import search_api
        await self._file('primary', 'a', 'Target', group_id='7')
        await self._file('cloud', 'b', 'Other', group_id='7')
        await self.groups.insert_one({'_id': '7', 'instance_id': 'g1', 'file_ids': ['a', 'b']})
        status = SimpleNamespace(edit=AsyncMock())
        query = SimpleNamespace(from_user=SimpleNamespace(id=1), data='confirm_del#primary',
                                answer=AsyncMock(), message=status)
        with patch.object(commands, 'ADMINS', [1]), patch.object(commands, '_clear_web_search_cache'), \
             patch.object(search_api, 'groups', self.groups), patch.object(search_api, 'FILE_COLLECTIONS', self.cols):
            await commands.confirm_del(None, query)
        self.assertIsNone(await self.groups.find_one({'_id': '7'}))
        self.assertNotIn('group_id', await self.cols['cloud'].find_one({'_id': 'b'}))
        self.assertIsNotNone(await self.recycle.find_one({'file_id': 'a'}))
        self.assertIn('Moved `1`', status.edit.await_args.args[0])

    async def test_changed_copy_is_not_reported_as_deleted_for_bot_group_cleanup(self):
        from web import search_api
        await self._file('primary', 'a', 'Primary', group_id='7')
        await self._file('cloud', 'a', 'Cloud', group_id='7')
        await self._file('cloud', 'c', 'Cloud extra')
        await self._file('primary', 'b', 'Other', group_id='7')
        await self.groups.insert_one({'_id': '7', 'file_ids': ['a', 'b'],
                                      'files': [{'id': 'a', 'name': 'Cloud'}, {'id': 'b', 'name': 'Other'}],
                                      'thumb_fid': 'a', 'thumb_col': 'cloud'})
        snapshot = await db_layer.preview_source_delete('Cloud', 'cloud')
        original_move = db_layer._move_to_recycle

        async def change_after_snapshot(*args, **kwargs):
            ids = await original_move(*args, **kwargs)
            await self.cols['cloud'].update_one({'_id': 'a'}, {'$set': {'caption': 'concurrent edit'}})
            return ids

        affected = []
        with patch.object(db_layer, '_move_to_recycle', side_effect=change_after_snapshot):
            self.assertEqual(await db_layer.execute_source_delete_preview(snapshot, cleanup_results=affected), (1, 1))
        self.assertEqual(affected, [('cloud', 'c')])
        self.assertIsNone(await self.cols['cloud'].find_one({'_id': 'c'}))
        with patch.object(search_api, 'groups', self.groups), patch.object(search_api, 'FILE_COLLECTIONS', self.cols):
            await search_api.cleanup_bot_delete_results(affected)
            # The same live copy can appear as a candidate after an uncertain
            # partial bulk write; reconciliation must still leave it alone.
            await search_api.cleanup_bot_delete_results([('cloud', 'a')])
        self.assertEqual((await self.groups.find_one({'_id': '7'}))['thumb_col'], 'cloud')
        self.assertEqual((await self.cols['cloud'].find_one({'_id': 'a'}))['caption'], 'concurrent edit')

    async def test_bot_cleanup_keeps_group_if_another_source_copy_is_live(self):
        from web import search_api
        await self._file('primary', 'a', 'Primary', group_id='7')
        await self._file('cloud', 'a', 'Cloud', group_id='7')
        await self._file('primary', 'b', 'Other', group_id='7')
        await self.groups.insert_one({'_id': '7', 'instance_id': 'g1', 'file_ids': ['a', 'b'],
                                      'files': [{'id': 'a', 'name': 'Primary'}, {'id': 'b', 'name': 'Other'}],
                                      'thumb_fid': 'a', 'thumb_col': 'primary'})
        affected = []
        snapshot = await db_layer.preview_source_delete('Primary', 'primary')
        self.assertEqual(await db_layer.execute_source_delete_preview(snapshot, cleanup_results=affected), (1, 0))
        with patch.object(search_api, 'groups', self.groups), patch.object(search_api, 'FILE_COLLECTIONS', self.cols):
            await search_api.cleanup_bot_delete_results(affected)
        group = await self.groups.find_one({'_id': '7'})
        self.assertEqual(set(group['file_ids']), {'a', 'b'})
        self.assertEqual(group['thumb_col'], 'cloud')
        self.assertIsNotNone(await self.cols['cloud'].find_one({'_id': 'a'}))

    async def test_preview_delete_all_counts_each_copy_and_respects_boundaries(self):
        await self._file('primary', 'same', 'one', caption='Downloaded By')
        await self._file('archive', 'same', 'two', caption='Downloaded')
        await self._file('archive', 'other', 'three', caption='Undownloaded')
        preview = await db_layer.preview_source_delete('downloaded', 'all')
        self.assertEqual({k: len(v) for k, v in preview.items()}, {'primary': 1, 'archive': 1})
        self.assertEqual(await db_layer.execute_source_delete_preview(preview, deleted_by=7), (2, 0))
        self.assertIsNotNone(await self.cols['archive'].find_one({'_id': 'other'}))
        self.assertEqual(await self.recycle.count_documents({'file_id': 'same'}), 2)

    async def test_preview_delete_rejects_overflow_and_invalid_scope_without_writes(self):
        await self._file('archive', 'a', 'first', caption='Downloaded')
        await self._file('archive', 'b', 'second', caption='Downloaded')
        for query, col, opts in [('Downloaded', 'archive', {'max_records': 1}),
                                 ('Downloaded', 'archive', {'max_bytes': 1}),
                                 ('*', 'archive', {}), ('Downloaded', 'master', {})]:
            with self.assertRaises(ValueError):
                await db_layer.preview_source_delete(query, col, **opts)
        self.assertEqual(await self.cols['archive'].count_documents({}), 2)
        self.assertEqual(await self.recycle.count_documents({}), 0)

    async def test_bulk_delete_and_permanent_purge(self):
        await self._file(name="Alpha One")
        await self._file(fid="b", name="Alpha Two")
        self.assertEqual(await db_layer.delete_files("Alpha", "primary", deleted_by=7), 2)
        self.assertEqual(await self.cols["primary"].count_documents({}), 0)
        total, docs = await db_layer.list_recycle_files("Alpha")
        self.assertEqual(total, 2)
        self.assertTrue(await db_layer.purge_recycle_file(str(docs[0]["_id"])))
        self.assertEqual(await db_layer.recycle_file_count(), 1)

    async def test_restore_rejects_invalid_or_missing_records(self):
        self.assertFalse((await db_layer.restore_recycle_file("not-an-id"))["ok"])
        self.assertFalse((await db_layer.restore_recycle_file("64b000000000000000000000"))["ok"])

    async def test_server_side_stream_lookup_returns_original_file_ref(self):
        await self._file()
        await db_layer.delete_single_file("a", "primary", deleted_by=1)
        _, docs = await db_layer.list_recycle_files()
        original = await db_layer.get_recycle_original(str(docs[0]["_id"]))
        self.assertEqual(original["file_ref"], "ref-a")
        self.assertIsNone(await db_layer.get_recycle_original("not-an-id"))
        self.assertIsNone(await db_layer.get_recycle_original("64b000000000000000000000"))

    async def test_recycle_list_is_searchable_and_paginated(self):
        await self._file(name="Bravo")
        await self._file(fid="b", name="Charlie")
        await self._file("cloud", fid="c", name="Cloud Only")
        await db_layer.delete_single_file("a", "primary")
        await db_layer.delete_single_file("b", "primary")
        await db_layer.delete_single_file("c", "cloud")
        total, docs = await db_layer.list_recycle_files("brav")
        self.assertEqual(total, 1)
        self.assertEqual(docs[0]["file_name"], "Bravo")
        total, docs = await db_layer.list_recycle_files("", offset=0, limit=1)
        self.assertEqual(total, 3)
        self.assertEqual(len(docs), 1)
        total, docs = await db_layer.list_recycle_files("", collection="cloud")
        self.assertEqual(total, 1)
        self.assertEqual(docs[0]["file_name"], "Cloud Only")
        total, _ = await db_layer.list_recycle_files("", collection="all")
        self.assertEqual(total, 3)


class PermanentDeleteChannelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from utils import temp
        store = AsyncMongoMockClient().delete_channel
        self.cols = {name: store[name] for name in ('primary', 'cloud', 'archive', 'master')}
        self.recycle = store.recycle
        self.groups = store.groups
        await self.recycle.create_index([('source_col', 1), ('file_id', 1)], unique=True)
        self.bot = SimpleNamespace(send_cached_media=AsyncMock())
        for p in (patch.object(db_layer, 'FILE_COLLECTIONS', self.cols),
                  patch.object(db_layer, 'COLLECTIONS', self.cols),
                  patch.object(db_layer, 'recycle_bin', self.recycle),
                  patch.object(db_layer, 'groups', self.groups),
                  patch.object(db_layer, 'DELETE_CHANNEL', -100123),
                  patch.object(recycle_web, 'get_auth', AsyncMock(return_value=('admin', 1))),
                  patch.object(temp, 'BOT', self.bot)):
            p.start()
            self.addCleanup(p.stop)
        app = web.Application()
        app.add_routes(recycle_web.recycle_routes)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addCleanup(self.client.close)

    async def _file(self, fid, *, name='Alpha film', file_ref=None):
        doc = {'_id': fid, 'file_name': name, 'file_ref': file_ref or 'ref-' + fid, 'caption': 'Saved caption'}
        await self.cols['primary'].insert_one(doc)
        return doc

    async def test_recycle_single_bulk_preview_and_restore_do_not_send(self):
        await self._file('single')
        await self._file('bulk')
        await self._file('preview', name='Preview file')
        self.assertTrue(await db_layer.delete_single_file('single', 'primary'))
        self.assertEqual(await db_layer.delete_files('Alpha', 'primary'), 1)
        preview = await db_layer.preview_source_delete('Preview', 'primary')
        self.assertEqual(await db_layer.execute_source_delete_preview(preview), (1, 0))
        entry = await self.recycle.find_one({'file_id': 'single'})
        self.assertTrue((await db_layer.restore_recycle_file(str(entry['_id'])))['ok'])
        self.assertEqual(await db_layer.delete_files('*', 'primary'), 1)
        self.bot.send_cached_media.assert_not_awaited()

    async def test_recycle_purge_sends_only_deleted_snapshot_after_removal(self):
        old = await self._file('same', file_ref='old-reference')
        self.assertTrue(await db_layer.delete_single_file('same', 'primary'))
        entry = await self.recycle.find_one({'file_id': 'same'})
        await self.cols['primary'].insert_one({**old, 'file_ref': 'new-reference'})
        async def check_after_delete(**kwargs):
            self.assertIsNone(await self.recycle.find_one({'_id': entry['_id']}))
            self.assertEqual(kwargs, {'chat_id': -100123, 'file_id': 'old-reference', 'caption': 'Saved caption'})
        self.bot.send_cached_media.side_effect = check_after_delete
        self.assertTrue(await db_layer.purge_recycle_file(str(entry['_id'])))
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'same'}))['file_ref'], 'new-reference')
        self.bot.send_cached_media.assert_awaited_once()
        self.assertFalse(await db_layer.purge_recycle_file(str(entry['_id'])))
        self.bot.send_cached_media.assert_awaited_once()

    async def test_direct_permanent_delete_sends_only_selected_copy_after_removal(self):
        doc = await self._file('same', file_ref='primary-reference')
        await self.cols['cloud'].insert_one({**doc, 'file_ref': 'cloud-reference'})
        old_entry = {'source_col': 'primary', 'file_id': 'same', 'original': {**doc, 'file_ref': 'bin-reference'}}
        await self.recycle.insert_one(old_entry)
        async def check_after_delete(**kwargs):
            self.assertIsNone(await self.cols['primary'].find_one({'_id': 'same'}))
            self.assertEqual(kwargs['file_id'], 'primary-reference')
        self.bot.send_cached_media.side_effect = check_after_delete
        self.assertTrue(await db_layer.permanently_delete_source_file('same', 'primary'))
        self.assertEqual((await self.cols['cloud'].find_one({'_id': 'same'}))['file_ref'], 'cloud-reference')
        self.assertEqual((await self.recycle.find_one({'file_id': 'same'}))['original']['file_ref'], 'bin-reference')
        self.bot.send_cached_media.assert_awaited_once()
        self.assertFalse(await db_layer.permanently_delete_source_file('same', 'primary'))
        self.bot.send_cached_media.assert_awaited_once()

    async def test_failed_or_locked_delete_does_not_send(self):
        await self._file('source')
        with patch.object(self.cols['primary'], 'delete_one', AsyncMock(return_value=SimpleNamespace(deleted_count=0))):
            self.assertFalse(await db_layer.permanently_delete_source_file('source', 'primary'))
        self.assertIsNotNone(await self.cols['primary'].find_one({'_id': 'source'}))
        await self._file('locked')
        self.assertTrue(await db_layer.delete_single_file('locked', 'primary'))
        entry = await self.recycle.find_one({'file_id': 'locked'})
        await self.recycle.update_one({'_id': entry['_id']}, {'$set': {'restore_lock': {'token': 'busy', 'expires': time.time()+60}}})
        self.assertFalse(await db_layer.purge_recycle_file(str(entry['_id'])))
        self.assertIsNotNone(await self.recycle.find_one({'_id': entry['_id']}))
        self.bot.send_cached_media.assert_not_awaited()

    async def test_direct_delete_still_sends_if_catalogue_cleanup_fails(self):
        await self._file('a')
        with patch.object(db_layer, '_pull_master_tags', AsyncMock(side_effect=RuntimeError('offline'))):
            self.assertFalse(await db_layer.permanently_delete_source_file('a', 'primary'))
        self.assertIsNone(await self.cols['primary'].find_one({'_id': 'a'}))
        self.bot.send_cached_media.assert_awaited_once()

    async def test_bulk_purge_never_sends_even_for_a_single_selected_item(self):
        for fid in ('one', 'two'):
            await self._file(fid)
            self.assertTrue(await db_layer.delete_single_file(fid, 'primary'))
        self.bot.send_cached_media.assert_not_awaited()
        entries = [doc async for doc in self.recycle.find({})]
        for entry in entries:
            self.assertTrue(await db_layer.purge_recycle_file(str(entry['_id']), send_to_channel=False))
        self.assertEqual(await self.recycle.count_documents({}), 0)
        self.bot.send_cached_media.assert_not_awaited()

    async def test_purge_api_distinguishes_bulk_and_single_actions(self):
        for fid in ('bulk-one', 'bulk-two', 'single'):
            await self._file(fid)
            self.assertTrue(await db_layer.delete_single_file(fid, 'primary'))
        entries = {doc['file_id']: str(doc['_id']) async for doc in self.recycle.find({})}
        for invalid in ('true', 1, None):
            response = await self.client.post('/api/recycle/purge', json={'id': entries['bulk-one'], 'bulk': invalid})
            self.assertEqual(response.status, 400)
        self.assertIsNotNone(await self.recycle.find_one({'file_id': 'bulk-one'}))
        for fid in ('bulk-one', 'bulk-two'):
            response = await self.client.post('/api/recycle/purge', json={'id': entries[fid], 'bulk': True})
            self.assertEqual(response.status, 200)
        self.bot.send_cached_media.assert_not_awaited()
        response = await self.client.post('/api/recycle/purge', json={'id': entries['single']})
        self.assertEqual(response.status, 200)
        self.assertEqual(self.bot.send_cached_media.await_args.kwargs['file_id'], 'ref-single')
        self.bot.send_cached_media.assert_awaited_once()

    async def test_channel_failure_does_not_claim_the_database_delete_failed(self):
        await self._file('a')
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a'})
        self.bot.send_cached_media.side_effect = RuntimeError('telegram unavailable')
        self.assertTrue(await db_layer.purge_recycle_file(str(entry['_id'])))
        self.assertIsNone(await self.recycle.find_one({'_id': entry['_id']}))
        self.bot.send_cached_media.assert_awaited_once()


class RecycleCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_delete_command_preview_confirm_cancel_and_owner(self):
        from plugins import commands
        commands._DELETE_PREVIEWS.clear()
        self.addCleanup(commands._DELETE_PREVIEWS.clear)
        status = SimpleNamespace(edit=AsyncMock())
        message = SimpleNamespace(command=['delete', 'archive', 'Downloaded'], from_user=SimpleNamespace(id=1),
                                  reply=AsyncMock(return_value=status))
        snapshot = {'archive': [{'_id': 'a', 'file_name': '<file>', 'caption': 'Downloaded By'}]}
        with patch.object(commands, 'ADMINS', [1, 2]), \
             patch.object(commands, 'preview_source_delete', AsyncMock(return_value=snapshot)) as preview, \
             patch.object(commands, 'execute_source_delete_preview', AsyncMock(return_value=(1, 1))) as execute, \
             patch.object(commands, '_clear_web_search_cache'):
            await commands.delete_file_cmd(None, message)
            preview.assert_awaited_once_with('Downloaded', 'archive')
            execute.assert_not_awaited()
            self.assertIn('&lt;file&gt;', status.edit.await_args.args[0])
            token = next(iter(commands._DELETE_PREVIEWS))
            foreign = SimpleNamespace(from_user=SimpleNamespace(id=2), data=f'delpreview#yes#{token}',
                                      answer=AsyncMock(), message=status)
            await commands.delete_preview_callback(None, foreign)
            execute.assert_not_awaited()
            self.assertIn(token, commands._DELETE_PREVIEWS)
            query = SimpleNamespace(from_user=SimpleNamespace(id=1), data=f'delpreview#yes#{token}',
                                    answer=AsyncMock(), message=status)
            await commands.delete_preview_callback(None, query)
            execute.assert_awaited_once_with(snapshot, deleted_by=1, cleanup_results=[])
            self.assertIn('could not be processed', status.edit.await_args.args[0])
            await commands.delete_preview_callback(None, query)
            execute.assert_awaited_once()
            await commands.delete_file_cmd(None, message)
            token = next(iter(commands._DELETE_PREVIEWS))
            query.data = f'delpreview#no#{token}'
            await commands.delete_preview_callback(None, query)
            self.assertIn('Nothing was deleted', status.edit.await_args.args[0])
            execute.assert_awaited_once()

    async def test_no_matches_or_lookup_failure_never_create_confirmation(self):
        from plugins import commands
        commands._DELETE_PREVIEWS.clear()
        self.addCleanup(commands._DELETE_PREVIEWS.clear)
        status = SimpleNamespace(edit=AsyncMock())
        message = SimpleNamespace(command=['delete', 'archive', 'Downloaded'], from_user=SimpleNamespace(id=1),
                                  reply=AsyncMock(return_value=status))
        with patch.object(commands, 'preview_source_delete', AsyncMock(return_value={})):
            await commands.delete_file_cmd(None, message)
        self.assertIn('Nothing was deleted', status.edit.await_args.args[0])
        self.assertFalse(commands._DELETE_PREVIEWS)
        with patch.object(commands, 'preview_source_delete', AsyncMock(side_effect=RuntimeError('offline'))):
            await commands.delete_file_cmd(None, message)
        self.assertIn('Nothing was deleted', status.edit.await_args.args[0])
        self.assertFalse(commands._DELETE_PREVIEWS)

    async def test_bot_reports_group_cleanup_failure(self):
        from plugins import commands
        commands._DELETE_PREVIEWS.clear()
        self.addCleanup(commands._DELETE_PREVIEWS.clear)
        commands._DELETE_PREVIEWS['token'] = {'owner': 1, 'expires': time.time() + 60,
                                              'snapshot': {}, 'storage': 'archive'}
        query = SimpleNamespace(from_user=SimpleNamespace(id=1), data='delpreview#yes#token',
                                answer=AsyncMock(), message=SimpleNamespace(edit=AsyncMock()))
        with patch.object(commands, 'ADMINS', [1]), \
             patch.object(commands, 'execute_source_delete_preview', AsyncMock(return_value=(1, 0))), \
             patch.object(commands, '_cleanup_bot_deleted_files', AsyncMock(return_value=False)), \
             patch.object(commands, '_clear_web_search_cache'):
            await commands.delete_preview_callback(None, query)
        self.assertIn('groups', query.message.edit.await_args.args[0])
        self.assertIn('could not be processed', query.message.edit.await_args.args[0])

    async def test_expired_delete_preview_never_executes(self):
        from plugins import commands
        commands._DELETE_PREVIEWS.clear()
        self.addCleanup(commands._DELETE_PREVIEWS.clear)
        commands._DELETE_PREVIEWS['old'] = {'owner': 1, 'expires': 0, 'snapshot': {}, 'storage': 'archive'}
        query = SimpleNamespace(from_user=SimpleNamespace(id=1), data='delpreview#yes#old',
                                answer=AsyncMock(), message=SimpleNamespace(edit=AsyncMock()))
        with patch.object(commands, 'ADMINS', [1]), \
             patch.object(commands, 'execute_source_delete_preview', AsyncMock()) as execute:
            await commands.delete_preview_callback(None, query)
            execute.assert_not_awaited()
            self.assertIn('expired', query.answer.await_args.args[0])

    async def test_delete_all_reports_partial_failure(self):
        from plugins import commands
        status = SimpleNamespace(edit=AsyncMock())
        query = SimpleNamespace(from_user=SimpleNamespace(id=1), data='confirm_del#all',
                                answer=AsyncMock(), message=status)
        with patch.object(commands, 'ADMINS', [1]), \
             patch.object(commands, 'delete_files', AsyncMock(return_value=(2, 1))), \
             patch.object(commands, '_clear_web_search_cache'):
            await commands.confirm_del(None, query)
        self.assertIn('operations failed', status.edit.await_args.args[0])


class RecycleActiveBulkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from web import search_api
        self.cols = {name: AsyncMongoMockClient().test[name] for name in ('primary', 'cloud', 'archive', 'master')}
        self.store = AsyncMongoMockClient().test
        self.bin = self.store.bin
        self.groups = self.store.groups
        await self.bin.create_index([('source_col', 1), ('file_id', 1)], unique=True)
        self.auth = AsyncMock(return_value=('admin', 1))
        patches = [patch.object(recycle_web, 'get_auth', self.auth),
                   patch.object(db_layer, 'FILE_COLLECTIONS', self.cols),
                   patch.object(db_layer, 'COLLECTIONS', self.cols),
                   patch.object(db_layer, 'recycle_bin', self.bin),
                   patch.object(db_layer, 'groups', self.groups),
                   patch.object(db_layer, '_send_permanent_delete_backup', AsyncMock()),
                   patch.object(search_api, 'FILE_COLLECTIONS', self.cols),
                   patch.object(search_api, 'groups', self.groups)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        recycle_web._ACTIVE_PREVIEWS.clear()
        self.addCleanup(recycle_web._ACTIVE_PREVIEWS.clear)
        app = web.Application()
        app.add_routes(recycle_web.recycle_routes)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addCleanup(self.client.close)

    async def _seed(self, fid='a'):
        doc = {'_id': fid, 'file_name': 'Movie ' + fid, 'caption': 'Special tag', 'file_ref': 'ref'}
        await self.cols['primary'].insert_one(doc)
        await self.cols['cloud'].insert_one({**doc, 'file_name': 'Cloud copy'})
        await self.cols['master'].insert_one({**doc, 'sources': ['primary', 'cloud']})
        return doc

    async def _select(self, query='tag', collection='all'):
        r = await self.client.get('/api/recycle/active-select-all', params={'q': query, 'col': collection})
        self.assertEqual(r.status, 200)
        return (await r.json())['items']

    async def _preview(self, items, view='all', scope='all'):
        return await self.client.post('/api/recycle/active-preview', json={'view': view, 'scope': scope, 'items': items})

    async def test_scoped_selection_preview_and_source_only_move_preserves_other_copies(self):
        await self._seed()
        items = await self._select('movie', 'primary')
        self.assertEqual(len(items), 1)
        preview = await self._preview(items, 'primary', 'primary')
        self.assertEqual(preview.status, 200)
        p = await preview.json()
        self.assertEqual((p['files'], p['copies']), (1, 1))
        r = await self.client.post('/api/recycle/active-execute', json={'token': p['token'], 'id': 'a'})
        self.assertEqual(r.status, 200, await r.text())
        self.assertIsNone(await self.cols['primary'].find_one({'_id': 'a'}))
        self.assertIsNotNone(await self.cols['cloud'].find_one({'_id': 'a'}))
        self.assertIsNotNone(await self.cols['master'].find_one({'_id': 'a'}))
        self.assertEqual((await self.bin.find_one({'file_id': 'a'}))['source_col'], 'primary')
        replay = await self.client.post('/api/recycle/active-execute', json={'token': p['token'], 'id': 'a'})
        self.assertEqual(replay.status, 409)

    async def test_changed_after_selection_or_preview_never_deletes_changed_copy(self):
        await self._seed()
        items = await self._select('movie', 'primary')
        await self.cols['primary'].update_one({'_id': 'a'}, {'$set': {'caption': 'changed'}})
        r = await self._preview(items, 'primary', 'primary')
        self.assertEqual(r.status, 409)
        self.assertEqual(await self.bin.count_documents({}), 0)
        items = await self._select('movie', 'primary')
        p = await (await self._preview(items, 'primary', 'primary')).json()
        await self.cols['primary'].update_one({'_id': 'a'}, {'$set': {'caption': 'changed again'}})
        r = await self.client.post('/api/recycle/active-execute', json={'token': p['token'], 'id': 'a'})
        self.assertEqual(r.status, 409)
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'a'}))['caption'], 'changed again')
        self.assertEqual(await self.bin.count_documents({}), 0)

    async def test_old_bin_entry_not_overwritten_and_other_source_can_be_moved(self):
        await self._seed()
        await self.bin.insert_one({'source_col': 'primary', 'file_id': 'a', 'original': {'_id': 'a', 'file_ref': 'old'}})
        items = await self._select()
        p = await (await self._preview(items)).json()
        r = await self.client.post('/api/recycle/active-execute', json={'token': p['token'], 'id': 'a'})
        self.assertEqual(r.status, 409)
        self.assertIsNotNone(await self.cols['primary'].find_one({'_id': 'a'}))
        self.assertIsNone(await self.cols['cloud'].find_one({'_id': 'a'}))
        self.assertEqual((await self.bin.find_one({'source_col': 'primary'}))['original']['file_ref'], 'old')
        self.assertIsNotNone(await self.bin.find_one({'source_col': 'cloud'}))

    async def test_all_scope_moves_both_captured_copies(self):
        await self._seed()
        items = await self._select()
        p = await (await self._preview(items)).json()
        self.assertEqual((p['files'], p['copies']), (1, 2))
        r = await self.client.post('/api/recycle/active-execute', json={'token': p['token'], 'id': 'a'})
        self.assertEqual(r.status, 200, await r.text())
        self.assertEqual(await self.bin.count_documents({'file_id': 'a'}), 2)
        for name in ('primary', 'cloud', 'master'):
            self.assertIsNone(await self.cols[name].find_one({'_id': 'a'}))

    async def test_new_source_copy_after_preview_is_not_deleted_and_reports_partial(self):
        await self._seed()
        items = await self._select()
        p = await (await self._preview(items)).json()
        await self.cols['archive'].insert_one({'_id': 'a', 'file_name': 'Newly indexed', 'file_ref': 'new'})
        r = await self.client.post('/api/recycle/active-execute', json={'token': p['token'], 'id': 'a'})
        self.assertEqual(r.status, 409)
        self.assertIsNotNone(await self.cols['archive'].find_one({'_id': 'a'}))
        self.assertEqual(await self.bin.count_documents({'file_id': 'a'}), 2)

    async def test_expired_preview_cannot_modify_anything(self):
        await self._seed()
        items = await self._select()
        p = await (await self._preview(items)).json()
        recycle_web._ACTIVE_PREVIEWS[p['token']]['expires'] = 0
        r = await self.client.post('/api/recycle/active-execute', json={'token': p['token'], 'id': 'a'})
        self.assertEqual(r.status, 409)
        self.assertIsNotNone(await self.cols['primary'].find_one({'_id': 'a'}))
        self.assertEqual(await self.bin.count_documents({}), 0)

    async def test_all_hide_preserves_both_sources_and_admin_owner(self):
        await self._seed()
        items = await self._select()
        p = await (await self._preview(items, 'all', 'master')).json()
        self.auth.return_value = ('admin', 2)
        denied = await self.client.post('/api/recycle/active-execute', json={'token': p['token'], 'id': 'a'})
        self.assertEqual(denied.status, 409)
        self.auth.return_value = ('admin', 1)
        r = await self.client.post('/api/recycle/active-execute', json={'token': p['token'], 'id': 'a'})
        self.assertEqual(r.status, 200, await r.text())
        self.assertIsNone(await self.cols['master'].find_one({'_id': 'a'}))
        self.assertTrue((await self.cols['primary'].find_one({'_id': 'a'}))['master_hidden'])
        self.assertTrue((await self.cols['cloud'].find_one({'_id': 'a'}))['master_hidden'])
        self.assertIsNotNone(await self.bin.find_one({'source_col': 'master'}))

    async def test_resolution_failed_list_search_pagination_and_collection(self):
        marker = db_layer.RESOLUTION_FAILURE_FIELD
        for i in range(3):
            await self.cols['primary'].insert_one({'_id': str(i), 'file_name': 'Film ' + str(i), 'caption': 'Find me', marker: True})
        await self.cols['primary'].insert_one({'_id': 'ok', 'file_name': 'Film ok', 'caption': 'Find me'})
        await self.cols['cloud'].insert_one({'_id': 'cloud', 'file_name': 'Other', marker: True})
        await self.cols['master'].insert_one({'_id': '1', 'file_name': 'Master', marker: True})
        response = await self.client.get('/api/recycle/resolution-failed', params={'col': 'primary', 'q': 'find me', 'limit': 2, 'offset': 1})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        data = await response.json()
        self.assertEqual(data['total'], 3)
        self.assertEqual([x['id'] for x in data['items']], ['1', '0'])
        self.assertEqual(data['items'][0]['caption'], 'Find me')
        all_data = await (await self.client.get('/api/recycle/resolution-failed')).json()
        self.assertEqual([x['id'] for x in all_data['items']], ['1'])
        cloud = await (await self.client.get('/api/recycle/resolution-failed', params={'col': 'cloud'})).json()
        self.assertEqual([x['id'] for x in cloud['items']], ['cloud'])
        self.assertEqual((await self.client.get('/api/recycle/resolution-failed', params={'col': 'bad'})).status, 400)

    async def test_active_stream_uses_selected_live_collection_and_never_bin_snapshot(self):
        await self._seed()
        await self.cols['primary'].update_one({'_id': 'a'}, {'$set': {'file_ref': 'primary-ref'}})
        await self.cols['cloud'].update_one({'_id': 'a'}, {'$set': {'file_ref': 'cloud-ref'}})
        await self.bin.insert_one({'source_col': 'cloud', 'file_id': 'a', 'original': {'file_ref': 'bin-ref'}})
        with patch('web.search_api._tunnel_stream', AsyncMock(return_value='/download/123?e=1&s=sig&inline=1')) as stream:
            response = await self.client.post('/api/recycle/active-stream', json={'id': 'a', 'collection': 'cloud'})
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            self.assertIn('/download/123', (await response.json())['url'])
            stream.assert_awaited_once_with('cloud-ref', 'inline', resolve=False)
        self.assertEqual((await self.bin.find_one({'file_id': 'a'}))['original']['file_ref'], 'bin-ref')
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'a'}))['file_ref'], 'primary-ref')

    async def test_active_stream_validation_and_unavailable_file(self):
        for data in ({'id': 'a', 'collection': 'all'}, {'id': '', 'collection': 'primary'},
                     {'id': 'a', 'collection': ['primary']}, {'id': 'x' * 513, 'collection': 'primary'}):
            self.assertEqual((await self.client.post('/api/recycle/active-stream', json=data)).status, 400)
        self.assertEqual((await self.client.post('/api/recycle/active-stream', json={'id': 'missing', 'collection': 'primary'})).status, 404)
        await self.cols['primary'].insert_one({'_id': 'fallback'})
        with patch('web.search_api._tunnel_stream', AsyncMock(return_value='/download/1?e=1&s=sig&inline=1')) as stream:
            self.assertEqual((await self.client.post('/api/recycle/active-stream', json={'id': 'fallback', 'collection': 'primary'})).status, 200)
            stream.assert_awaited_once_with('fallback', 'inline', resolve=False)
        with patch('web.search_api._tunnel_stream', AsyncMock(side_effect=RuntimeError('secret internal detail'))):
            response = await self.client.post('/api/recycle/active-stream', json={'id': 'fallback', 'collection': 'primary'})
            self.assertEqual(response.status, 502)
            self.assertNotIn('secret', await response.text())

    async def test_non_admin_cannot_select_preview_or_execute(self):
        self.auth.return_value = ('user', 2)
        self.assertEqual((await self.client.post('/api/recycle/active-stream', json={'id': 'a', 'collection': 'primary'})).status, 403)
        self.assertEqual((await self.client.get('/api/recycle/resolution-failed')).status, 403)
        self.assertEqual((await self.client.get('/api/recycle/active-list')).status, 403)
        self.assertEqual((await self.client.get('/api/recycle/active-select-all')).status, 403)
        self.assertEqual((await self._preview([])).status, 403)
        self.assertEqual((await self.client.post('/api/recycle/active-execute', json={})).status, 403)


class RecyclePageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = web.Application()
        app.add_routes(recycle_web.recycle_routes)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addCleanup(self.client.close)

    def test_admin_nav_has_recycle_link_and_users_do_not(self):
        from web.web_assets import build_page
        admin = build_page("Home", "", role="admin").text
        user = build_page("Home", "", role="user").text
        self.assertIn('href="/admin/recycle"', admin)
        self.assertIn("Recycle Bin", admin)
        self.assertNotIn('href="/admin/recycle"', user)

    async def test_page_and_api_are_admin_only(self):
        with patch.object(recycle_web, "get_auth", AsyncMock(return_value=("user", 5))):
            page = await self.client.get("/admin/recycle", allow_redirects=False)
            self.assertEqual(page.status, 302)
            self.assertTrue(page.headers["Location"].endswith("/dashboard"))
            denied = await self.client.get("/api/recycle/list")
            self.assertEqual(denied.status, 403)
            self.assertIn("Admin", (await denied.json())["error"])

    def test_page_has_auto_search_and_both_filters(self):
        body = recycle_web._page_body()
        self.assertIn('id="rbSearch"', body)
        self.assertNotIn('id="rbSearchBtn"', body)
        self.assertNotIn('id="rbClear"', body)
        self.assertIn('data-filter="col"', body)
        self.assertIn('data-filter="mode"', body)
        self.assertIn('id="rbColMenu"', body)
        self.assertIn('id="rbModeMenu"', body)
        self.assertIn('rb-grid mode-poster', body)
        self.assertIn('.rb-grid.mode-poster .rb-thumb-wrap', body)
        self.assertIn('padding-top:56.25%', body)
        self.assertIn('data-play', body)
        self.assertIn('data-action="restore"', body)

    async def test_admin_page_renders_filters_and_inline_player(self):
        with patch.object(recycle_web, "get_auth", AsyncMock(return_value=("admin", 1))):
            response = await self.client.get("/admin/recycle")
        self.assertEqual(response.status, 200)
        page = await response.text()
        self.assertIn('id="rbSearch"', page)
        self.assertIn('id="rbColMenu"', page)
        self.assertIn('id="rbModeMenu"', page)
        self.assertIn('id="inlinePlayer"', page)
        self.assertNotIn('id="rbSearchBtn"', page)

    async def test_restore_conflict_and_explicit_replace_api(self):
        conflict = {'ok': False, 'conflict': True, 'collection': 'primary',
                    'current_name': 'Indexed copy', 'revision': 'a' * 64, 'error': 'Already exists'}
        with patch.object(recycle_web, 'get_auth', AsyncMock(return_value=('user', 5))), \
             patch.object(recycle_web, 'restore_recycle_file', AsyncMock()) as restore:
            denied = await self.client.post('/api/recycle/restore', json={'id': 'a', 'replace': True, 'revision': 'a' * 64})
            self.assertEqual(denied.status, 403)
            restore.assert_not_awaited()
        with patch.object(recycle_web, 'get_auth', AsyncMock(return_value=('admin', 1))), \
             patch.object(recycle_web, 'get_recycle_original', AsyncMock(return_value={'_id': 'file'})), \
             patch.object(recycle_web, 'restore_recycle_file', AsyncMock(return_value=conflict)) as restore:
            response = await self.client.post('/api/recycle/restore', json={'id': 'a'})
            self.assertEqual(response.status, 409)
            self.assertTrue((await response.json())['conflict'])
            restore.assert_awaited_once_with('a', replace=False, revision=None)
            invalid = await self.client.post('/api/recycle/restore', json={'id': 'a', 'replace': True})
            self.assertEqual(invalid.status, 400)
        with patch.object(recycle_web, 'get_auth', AsyncMock(return_value=('admin', 1))), \
             patch.object(recycle_web, 'get_recycle_original', AsyncMock(return_value={'_id': 'file'})), \
             patch.object(recycle_web, 'restore_recycle_file', AsyncMock(return_value={'ok': True, 'replaced': True, 'collection': 'primary'})) as restore:
            response = await self.client.post('/api/recycle/restore', json={'id': 'a', 'replace': True, 'revision': 'a' * 64})
            self.assertEqual(response.status, 200)
            self.assertTrue((await response.json())['replaced'])
            restore.assert_awaited_once_with('a', replace=True, revision='a' * 64)

    async def test_restore_clears_versioned_thumbnail_cache(self):
        from web import search_api
        search_api.thumb_cache['primary:file:old'] = b'old'
        search_api.thumb_cache['master:file:old'] = b'old'
        search_api.thumb_cache['primary:other:old'] = b'other'
        try:
            with patch.object(recycle_web, 'get_auth', AsyncMock(return_value=('admin', 1))), \
                 patch.object(recycle_web, 'get_recycle_original', AsyncMock(return_value={'_id': 'file'})), \
                 patch.object(recycle_web, 'restore_recycle_file', AsyncMock(return_value={'ok': True, 'collection': 'primary'})):
                response = await self.client.post('/api/recycle/restore', json={'id': 'a'})
                self.assertEqual(response.status, 200)
            self.assertNotIn('primary:file:old', search_api.thumb_cache)
            self.assertNotIn('master:file:old', search_api.thumb_cache)
            self.assertIn('primary:other:old', search_api.thumb_cache)
        finally:
            search_api.thumb_cache.pop('primary:other:old', None)

    async def test_stream_requires_admin_and_uses_server_side_file_ref(self):
        with patch.object(recycle_web, "get_auth", AsyncMock(return_value=("user", 5))):
            denied = await self.client.post("/api/recycle/stream", json={"id": "a"})
            self.assertEqual(denied.status, 403)
        with patch.object(recycle_web, "get_auth", AsyncMock(return_value=("admin", 1))), \
                patch.object(recycle_web, "get_recycle_original",
                             AsyncMock(return_value={"file_ref": "ref-a", "file_name": "Film.mkv"})), \
                patch("web.search_api._tunnel_stream",
                      AsyncMock(return_value="/download/9?sig&inline=1")):
            response = await self.client.post("/api/recycle/stream",
                                              json={"id": "64b000000000000000000001"})
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["url"], "/download/9?sig&inline=1")

    async def test_stream_rejects_record_without_telegram_reference(self):
        with patch.object(recycle_web, "get_auth", AsyncMock(return_value=("admin", 1))), \
                patch.object(recycle_web, "get_recycle_original",
                             AsyncMock(return_value={"file_name": "Only metadata"})):
            response = await self.client.post("/api/recycle/stream",
                                              json={"id": "64b000000000000000000001"})
        self.assertEqual(response.status, 400)
        self.assertIn("media reference", (await response.json())["error"])

    async def test_select_all_requires_admin_and_respects_search_and_collection(self):
        store = AsyncMongoMockClient().test.bin
        await store.insert_many([
            {'file_name': 'Movie One', 'source_col': 'primary'},
            {'file_name': 'movie Two', 'source_col': 'primary'},
            {'file_name': 'Movie Cloud', 'source_col': 'cloud'},
            {'file_name': 'Other', 'source_col': 'primary'},
        ])
        with patch.object(recycle_web, 'get_auth', AsyncMock(return_value=('user', 1))):
            self.assertEqual((await self.client.get('/api/recycle/select-all')).status, 403)
        with patch.object(recycle_web, 'get_auth', AsyncMock(return_value=('admin', 1))), \
             patch.object(db_layer, 'recycle_bin', store):
            response = await self.client.get('/api/recycle/select-all?q=movie&col=primary')
            self.assertEqual(response.status, 200)
            ids = (await response.json())['ids']
            self.assertEqual(len(ids), 2)
            self.assertEqual((await self.client.get('/api/recycle/select-all?col=bad')).status, 400)
            self.assertEqual(await store.count_documents({}), 4)

    async def test_select_all_refuses_to_silently_truncate(self):
        store = AsyncMongoMockClient().test.bin
        await store.insert_many([{'file_name': 'match', 'source_col': 'primary'} for _ in range(5001)])
        with patch.object(recycle_web, 'get_auth', AsyncMock(return_value=('admin', 1))), \
             patch.object(db_layer, 'recycle_bin', store):
            response = await self.client.get('/api/recycle/select-all?q=match')
            self.assertEqual(response.status, 400)
            self.assertIn('5,000', (await response.json())['error'])
            self.assertEqual(await store.count_documents({}), 5001)

    async def test_database_failure_is_not_reported_as_an_empty_bin(self):
        store = AsyncMongoMockClient().test.bin
        await store.insert_one({'file_name': 'Still present', 'source_col': 'primary'})
        with patch.object(recycle_web, 'get_auth', AsyncMock(return_value=('admin', 1))), \
             patch.object(db_layer, 'recycle_bin', store), \
             patch.object(store, 'count_documents', AsyncMock(side_effect=RuntimeError('database unavailable'))):
            for path in ('/api/recycle/list', '/api/recycle/count'):
                with self.subTest(path=path):
                    response = await self.client.get(path)
                    self.assertEqual(response.status, 503)
                    data = await response.json()
                    self.assertIn('error', data)
                    self.assertNotIn('total', data)
                    self.assertNotIn('count', data)
                    self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(await store.count_documents({}), 1)

    async def test_list_cursor_failure_is_not_reported_as_an_empty_bin(self):
        store = AsyncMongoMockClient().test.bin
        await store.insert_one({'file_name': 'Still present', 'source_col': 'primary'})
        with patch.object(recycle_web, 'get_auth', AsyncMock(return_value=('admin', 1))), \
             patch.object(db_layer, 'recycle_bin', store), \
             patch.object(store, 'find', side_effect=RuntimeError('cursor unavailable')):
            response = await self.client.get('/api/recycle/list')
            self.assertEqual(response.status, 503)
            self.assertIn('error', await response.json())
        self.assertEqual(await store.count_documents({}), 1)

    async def test_admin_list_returns_only_safe_metadata(self):
        doc = {
            "_id": "64b000000000000000000001", "source_col": "primary",
            "file_id": "a", "file_name": "Film.mkv", "deleted_at": 1700000000,
            "deleted_by": 42,
            "original": {"file_name": "Film.mkv", "file_size": 2048,
                         "thumb_url": "https://example.com/t.jpg", "group_id": "7",
                         "file_ref": "tg-ref"},
        }
        with patch.object(recycle_web, "get_auth", AsyncMock(return_value=("admin", 1))), \
                patch.object(recycle_web, "list_recycle_files",
                             AsyncMock(return_value=(1, [doc]))):
            response = await self.client.get("/api/recycle/list")
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["file_name"], "Film.mkv")
        self.assertEqual(data["items"][0]["group_id"], "7")
        self.assertIn("2.00 KB", data["items"][0]["file_size"])
        self.assertTrue(data["items"][0]["playable"])
        self.assertNotIn("original", data["items"][0])
        self.assertNotIn("file_ref", data["items"][0])


if __name__ == "__main__":
    unittest.main()
