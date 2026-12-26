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

from mongomock_motor import AsyncMongoMockClient

from database import ia_filterdb as db_layer


class MasterCollectionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mongo = AsyncMongoMockClient()
        store = self.mongo.test
        self.cols = {
            "primary": store.Primary,
            "cloud": store.Cloud,
            "archive": store.Archive,
            "master": store.Master,
        }
        self.recycle = store.RecycleBin
        self.groups = store.QualityGroups
        self.patches = [
            patch.object(db_layer, "COLLECTIONS", {**self.cols, "actors": store.Actors}),
            patch.object(db_layer, "FILE_COLLECTIONS", dict(self.cols)),
            patch.object(db_layer, "primary", self.cols["primary"]),
            patch.object(db_layer, "cloud", self.cols["cloud"]),
            patch.object(db_layer, "archive", self.cols["archive"]),
            patch.object(db_layer, "master", self.cols["master"]),
            patch.object(db_layer, "recycle_bin", self.recycle),
            patch.object(db_layer, "groups", self.groups),
            patch.object(db_layer, "_send_permanent_delete_backup", AsyncMock()),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def _media(self, fid, name):
        return SimpleNamespace(file_id=fid, file_name=name, file_size=1024,
                               mime_type="video/mp4", width=1280, height=720,
                               duration=60, caption="")

    async def _seed(self, collection, fid, name="Film 1080p.mkv", **extra):
        doc = {"_id": fid, "file_name": name, "file_ref": f"ref-{fid}", "file_size": 1024}
        doc.update(extra)
        await self.cols[collection].insert_one(doc)
        return doc

    async def test_restore_replace_preserves_master_admin_thumbnail_independently(self):
        await self._seed('primary', 'f1', 'Old', thumb_url='TG_ID:old')
        await self._seed('master', 'f1', 'Old', thumb_url='TG_ID:old', sources=['primary'])
        self.assertTrue(await db_layer.delete_single_file('f1', 'primary'))
        entry = await self.recycle.find_one({'file_id': 'f1'})
        await self._seed('primary', 'f1', 'New', thumb_url='TG_ID:source-admin', thumb_source='web')
        await self._seed('master', 'f1', 'New', thumb_url='TG_ID:master-admin', thumb_source='web', sources=['primary'])
        conflict = await db_layer.restore_recycle_file(entry['_id'])
        result = await db_layer.restore_recycle_file(entry['_id'], replace=True, revision=conflict['revision'])
        self.assertTrue(result['ok'], result)
        source = await self.cols['primary'].find_one({'_id': 'f1'})
        master = await self.cols['master'].find_one({'_id': 'f1'})
        self.assertEqual(source['thumb_url'], 'TG_ID:source-admin')
        self.assertEqual(master['thumb_url'], 'TG_ID:master-admin')
        self.assertTrue(source['thumb_admin_set'])
        self.assertTrue(master['thumb_admin_set'])

    async def test_repair_cannot_overwrite_marked_or_legacy_web_thumbnail_slots(self):
        from plugins.temp import repair_library_TEMP as repair
        await self._seed('primary', 'f1')
        await self._seed('cloud', 'f1', thumb_url='', thumb_source='web')
        await self._seed('archive', 'f1', thumb_url='NO_THUMB', thumb_admin_set=True)
        await self._seed('master', 'f1')
        run = SimpleNamespace(errors=0, group_errors=0)
        with patch.object(repair, 'groups', self.groups), patch.object(repair, 'FILE_COLLECTIONS', self.cols):
            await repair._update_thumb(self.cols['primary'], {'_id': 'f1'}, {'thumb_url': 'TG_ID:auto'}, run)
        self.assertEqual((await self.cols['cloud'].find_one({'_id': 'f1'}))['thumb_url'], '')
        self.assertEqual((await self.cols['archive'].find_one({'_id': 'f1'}))['thumb_url'], 'NO_THUMB')
        self.assertEqual((await self.cols['master'].find_one({'_id': 'f1'}))['thumb_url'], 'TG_ID:auto')
        self.assertFalse(repair._needs_thumb({'thumb_admin_set': True}))
        self.assertFalse(repair._needs_thumb({'thumb_source': 'web'}))
        self.assertIsNone(await self.cols['cloud'].find_one(repair.THUMB_QUERY))

    async def test_batch_save_mirrors_into_master_without_duplicates(self):
        with patch.object(db_layer, "unpack_new_file_id", side_effect=lambda f: f"u_{f}"), \
             patch.object(db_layer, "media_true_type", return_value="video"), \
             patch.object(db_layer, "should_probe_media", return_value=False):
            saved, dup, errs = await db_layer.save_files_batch(
                [self._media("f1", "Alpha.mkv"), self._media("f1", "Alpha.mkv")],
                collection_type="primary")

        self.assertEqual((saved, dup, errs), (1, 1, 0))
        self.assertEqual(await self.cols["master"].count_documents({}), 1)
        self.assertEqual((await self.cols["master"].find_one({"_id": "u_f1"}))["file_name"], "Alpha mkv")

        with patch.object(db_layer, "unpack_new_file_id", side_effect=lambda f: f"u_{f}"), \
             patch.object(db_layer, "media_true_type", return_value="video"), \
             patch.object(db_layer, "should_probe_media", return_value=False):
            await db_layer.save_files_batch([self._media("f1", "Alpha.mkv")], collection_type="cloud")
        self.assertEqual(await self.cols["cloud"].count_documents({}), 1)
        self.assertEqual(await self.cols["master"].count_documents({}), 1)

    async def test_batch_save_into_master_target_does_not_double_insert(self):
        with patch.object(db_layer, "unpack_new_file_id", side_effect=lambda f: f"u_{f}"), \
             patch.object(db_layer, "media_true_type", return_value="video"), \
             patch.object(db_layer, "should_probe_media", return_value=False):
            saved, dup, errs = await db_layer.save_files_batch(
                [self._media("f9", "Solo.mkv")], collection_type="master")
        self.assertEqual((saved, dup, errs), (1, 0, 0))
        self.assertEqual(await self.cols["master"].count_documents({}), 1)

    async def test_sync_master_backfills_and_dedupes_cross_copies(self):
        await self._seed("primary", "a", "One.mkv")
        await self._seed("cloud", "a", "One.mkv")
        await self._seed("archive", "b", "Two.mkv")

        self.assertTrue(await db_layer.master_needs_backfill())
        stats = await db_layer.sync_master_collection()
        self.assertEqual(stats["scanned"], 3)
        self.assertEqual(stats["copied"], 2)
        self.assertEqual(stats["existing"], 1)
        self.assertEqual(await self.cols["master"].count_documents({}), 2)

        stats = await db_layer.sync_master_collection()
        self.assertEqual(stats["copied"], 0)
        self.assertEqual(await self.cols["master"].count_documents({}), 2)
        self.assertFalse(await db_layer.master_needs_backfill())

    async def test_source_delete_keeps_mirror_until_last_copy_is_gone(self):
        await self._seed("primary", "a")
        await self._seed("cloud", "a")
        await db_layer.sync_master_collection()
        self.assertEqual(await self.cols["master"].count_documents({}), 1)

        self.assertTrue(await db_layer.delete_single_file("a", "primary", deleted_by=1))
        self.assertEqual(await self.cols["master"].count_documents({}), 1)

        self.assertTrue(await db_layer.delete_single_file("a", "cloud", deleted_by=1))
        self.assertEqual(await self.cols["master"].count_documents({}), 0)
        self.assertEqual(await self.recycle.count_documents({}), 2)

    async def test_master_delete_cascades_to_all_source_collections(self):
        await self._seed("primary", "a")
        await self._seed("archive", "a")
        await db_layer.sync_master_collection()

        self.assertTrue(await db_layer.delete_single_file("a", "master", deleted_by=7))
        self.assertEqual(await self.cols["master"].count_documents({}), 0)
        self.assertEqual(await self.cols["primary"].count_documents({}), 0)
        self.assertEqual(await self.cols["archive"].count_documents({}), 0)
        self.assertEqual(await self.recycle.count_documents({}), 2)

    async def test_delete_files_prunes_master_orphans(self):
        await self._seed("primary", "a", "Alpha.mkv")
        await self._seed("primary", "b", "Beta.mkv")
        await self._seed("cloud", "b", "Beta.mkv")
        await db_layer.sync_master_collection()

        deleted = await db_layer.delete_files("Alpha", "primary", deleted_by=1)
        self.assertEqual(deleted, 1)
        self.assertIsNone(await self.cols["master"].find_one({"_id": "a"}))
        self.assertIsNotNone(await self.cols["master"].find_one({"_id": "b"}))

    async def test_restore_re_creates_master_mirror(self):
        await self._seed("primary", "a")
        await db_layer.sync_master_collection()
        self.assertTrue(await db_layer.delete_single_file("a", "primary", deleted_by=1))
        self.assertEqual(await self.cols["master"].count_documents({}), 0)

        total, docs = await db_layer.list_recycle_files()
        self.assertEqual(total, 1)
        result = await db_layer.restore_recycle_file(docs[0]["_id"])
        self.assertTrue(result["ok"])
        self.assertIsNotNone(await self.cols["primary"].find_one({"_id": "a"}))
        self.assertIsNotNone(await self.cols["master"].find_one({"_id": "a"}))

    async def test_restore_existing_other_copy_updates_master_source_tags(self):
        await self._seed("primary", "a")
        await self._seed("cloud", "a")
        await db_layer.sync_master_collection()
        self.assertTrue(await db_layer.delete_single_file("a", "cloud"))
        self.assertEqual((await self.cols["master"].find_one({"_id": "a"}))["sources"], ["primary"])
        entry = await self.recycle.find_one({"file_id": "a", "source_col": "cloud"})
        self.assertTrue((await db_layer.restore_recycle_file(entry["_id"]))["ok"])
        self.assertIsNotNone(await self.cols["cloud"].find_one({"_id": "a"}))
        self.assertEqual(set((await self.cols["master"].find_one({"_id": "a"}))["sources"]), {"primary", "cloud"})

    async def test_restore_copy_preserves_current_hidden_catalog_state(self):
        await self._seed("primary", "a")
        await self._seed("cloud", "a")
        await db_layer.sync_master_collection()
        self.assertTrue(await db_layer.delete_single_file("a", "primary"))
        entry = await self.recycle.find_one({"file_id": "a", "source_col": "primary"})
        self.assertTrue(await db_layer.hide_from_master("a"))
        self.assertTrue((await db_layer.restore_recycle_file(entry["_id"]))["ok"])
        self.assertTrue((await self.cols["primary"].find_one({"_id": "a"}))["master_hidden"])
        self.assertIsNone(await self.cols["master"].find_one({"_id": "a"}))

    async def test_restore_copy_uses_unhidden_state_of_live_copy(self):
        await self._seed("primary", "a", master_hidden=True)
        await self._seed("cloud", "a", master_hidden=True)
        self.assertTrue(await db_layer.delete_single_file("a", "primary"))
        entry = await self.recycle.find_one({"file_id": "a", "source_col": "primary"})
        await self.cols["cloud"].update_one({"_id": "a"}, {"$unset": {"master_hidden": ""}})
        self.assertTrue((await db_layer.restore_recycle_file(entry["_id"]))["ok"])
        self.assertNotIn("master_hidden", await self.cols["primary"].find_one({"_id": "a"}))
        self.assertEqual((await self.cols["master"].find_one({"_id": "a"}))["sources"], ["primary"])

    async def test_restore_with_live_mirror_only_counts_real_source_copies(self):
        await self._seed("master", "ghost")
        await self.recycle.insert_one({
            "source_col": "primary", "file_id": "ghost",
            "file_name": "Ghost.mkv", "deleted_at": 1,
            "original": {"_id": "ghost", "file_name": "Ghost.mkv", "file_ref": "ref-ghost"},
        })
        rid = (await self.recycle.find_one({"file_id": "ghost"}))["_id"]
        result = await db_layer.restore_recycle_file(rid)
        self.assertTrue(result["ok"])
        self.assertNotIn("already", result)
        self.assertIsNotNone(await self.cols["primary"].find_one({"_id": "ghost"}))

    async def test_restore_retains_bin_when_master_write_fails(self):
        await self._seed('primary', 'a')
        await db_layer.sync_master_collection()
        self.assertTrue(await db_layer.delete_single_file('a', 'primary'))
        entry = await self.recycle.find_one({'file_id': 'a'})
        with patch.object(self.cols['master'], 'insert_one', AsyncMock(side_effect=RuntimeError('offline'))):
            result = await db_layer.restore_recycle_file(entry['_id'])
        self.assertFalse(result['ok'])
        self.assertIsNotNone(await self.recycle.find_one({'_id': entry['_id']}))
        self.assertIsNotNone(await self.cols['primary'].find_one({'_id': 'a'}))
        self.assertIsNone(await self.cols['master'].find_one({'_id': 'a'}))

    async def test_partial_restore_retry_completes_mirror_and_clears_marker(self):
        await self._seed('primary', 'a')
        await db_layer.sync_master_collection()
        self.assertTrue(await db_layer.delete_single_file('a', 'primary'))
        entry = await self.recycle.find_one({'file_id': 'a'})
        with patch.object(self.cols['master'], 'insert_one', AsyncMock(side_effect=RuntimeError('offline'))):
            self.assertFalse((await db_layer.restore_recycle_file(entry['_id']))['ok'])
        self.assertTrue((await db_layer.restore_recycle_file(entry['_id']))['ok'])
        self.assertIsNotNone(await self.cols['master'].find_one({'_id': 'a'}))
        self.assertNotIn('_restore_pending', await self.cols['primary'].find_one({'_id': 'a'}))
        self.assertIsNone(await self.recycle.find_one({'_id': entry['_id']}))

    async def test_retry_of_confirmed_replace_does_not_overwrite_new_master_edit(self):
        await self._seed('primary', 'a', 'Old file')
        await db_layer.sync_master_collection()
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a'})
        await self._seed('primary', 'a', 'Reindexed')
        await db_layer.sync_master_collection()
        conflict = await db_layer.restore_recycle_file(entry['_id'])
        with patch.object(db_layer, '_restore_journal_mirror', AsyncMock(side_effect=RuntimeError('offline'))):
            result = await db_layer.restore_recycle_file(entry['_id'], replace=True, revision=conflict['revision'])
        self.assertFalse(result['ok'])
        await self.cols['master'].update_one({'_id': 'a'}, {'$set': {'file_name': 'Edited master'}})
        retry = await db_layer.restore_recycle_file(entry['_id'])
        self.assertFalse(retry['ok'])
        self.assertEqual((await self.cols['master'].find_one({'_id': 'a'}))['file_name'], 'Edited master')
        self.assertIsNotNone(await self.recycle.find_one({'_id': entry['_id']}))

    async def test_delete_reports_master_cleanup_failure_with_safe_bin_copy(self):
        await self._seed('primary', 'a')
        await db_layer.sync_master_collection()
        with patch.object(self.cols['master'], 'update_many', AsyncMock(side_effect=RuntimeError('offline'))):
            self.assertFalse(await db_layer.delete_single_file('a', 'primary'))
        self.assertIsNone(await self.cols['primary'].find_one({'_id': 'a'}))
        self.assertIsNotNone(await self.recycle.find_one({'file_id': 'a', 'source_col': 'primary'}))
        self.assertIsNotNone(await self.cols['master'].find_one({'_id': 'a'}))

    async def test_replace_updates_master_and_preserves_other_copy(self):
        await self._seed('primary', 'a', 'Old file')
        await self._seed('cloud', 'a', 'Cloud copy')
        await db_layer.sync_master_collection()
        await db_layer.delete_single_file('a', 'primary')
        entry = await self.recycle.find_one({'file_id': 'a', 'source_col': 'primary'})
        await self._seed('primary', 'a', 'Reindexed')
        conflict = await db_layer.restore_recycle_file(entry['_id'])
        result = await db_layer.restore_recycle_file(entry['_id'], replace=True, revision=conflict['revision'])
        self.assertTrue(result['ok'])
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'a'}))['file_name'], 'Old file')
        self.assertEqual((await self.cols['cloud'].find_one({'_id': 'a'}))['file_name'], 'Cloud copy')
        mirror = await self.cols['master'].find_one({'_id': 'a'})
        self.assertEqual(mirror['file_name'], 'Old file')
        self.assertEqual(set(mirror['sources']), {'primary', 'cloud'})

    async def test_all_delete_failure_keeps_master_for_unremoved_copy(self):
        await self._seed('primary', 'a')
        await self._seed('cloud', 'a')
        await db_layer.sync_master_collection()
        original = db_layer._move_to_recycle
        async def fail_cloud(name, *args, **kwargs):
            return [] if name == 'cloud' else await original(name, *args, **kwargs)
        with patch.object(db_layer, '_move_to_recycle', side_effect=fail_cloud):
            self.assertFalse(await db_layer.delete_single_file('a', 'master'))
        self.assertIsNone(await self.cols['primary'].find_one({'_id': 'a'}))
        self.assertIsNotNone(await self.cols['cloud'].find_one({'_id': 'a'}))
        self.assertIsNotNone(await self.cols['master'].find_one({'_id': 'a'}))
        self.assertIsNotNone(await self.recycle.find_one({'file_id': 'a', 'source_col': 'primary'}))

    async def test_get_files_by_ids_prefers_master_and_falls_back_to_sources(self):
        await self._seed("master", "m1", "Master One.mkv")
        await self._seed("cloud", "s1", "Source One.mkv")
        docs = await db_layer.get_files_by_ids(["m1", "s1", "missing"])
        by_id = {d["_id"]: d for d in docs}
        self.assertEqual(set(by_id), {"m1", "s1"})
        self.assertEqual(by_id["m1"]["source_col"], "master")
        self.assertEqual(by_id["s1"]["source_col"], "cloud")

    async def test_file_copy_presence_reads_overlap_and_keep_source_tags(self):
        await self._seed('master', 'a', 'Master name')
        ready = asyncio.Event()
        started = []
        class Source:
            def __init__(self, name, found):
                self.name, self.found = name, found
            def find(self, query, projection):
                async def cursor():
                    started.append(self.name)
                    if len(started) == 3:
                        ready.set()
                    await ready.wait()
                    if self.found:
                        yield {'_id': 'a'}
                return cursor()
        sources = {'primary': Source('primary', True), 'cloud': Source('cloud', True),
                   'archive': Source('archive', False)}
        with patch.object(db_layer, 'source_file_collections', return_value=sources):
            docs = await asyncio.wait_for(db_layer.get_files_by_ids(['a']), 1)
        self.assertEqual(set(started), set(sources))
        self.assertEqual(docs[0]['file_name'], 'Master name')
        self.assertEqual(docs[0]['copies'], ['cloud', 'master', 'primary'])

    async def test_file_copy_presence_failure_remains_isolated(self):
        await self._seed('master', 'a')
        await self._seed('primary', 'a')
        class Broken:
            name = 'Cloud'
            def find(self, *_args):
                raise RuntimeError('offline')
        sources = {'primary': self.cols['primary'], 'cloud': Broken(), 'archive': self.cols['archive']}
        with patch.object(db_layer, 'source_file_collections', return_value=sources):
            docs = await db_layer.get_files_by_ids(['a'])
        self.assertEqual(docs[0]['copies'], ['master', 'primary'])

    async def test_file_copy_presence_retains_partial_results_on_cursor_failure(self):
        await self._seed('master', 'a')
        class Partial:
            name = 'Cloud'
            def find(self, *_args):
                async def cursor():
                    yield {'_id': 'a'}
                    raise RuntimeError('cursor interrupted')
                return cursor()
        with patch.object(db_layer, 'source_file_collections', return_value={'cloud': Partial()}):
            docs = await db_layer.get_files_by_ids(['a'])
        self.assertEqual(docs[0]['copies'], ['cloud', 'master'])

    async def test_get_file_details_falls_back_to_master(self):
        await self._seed("master", "only-mirror", "Mirror.mkv")
        doc = await db_layer.get_file_details("only-mirror")
        self.assertIsNotNone(doc)
        self.assertEqual(doc["file_id"], "only-mirror")

    async def test_find_phrase_files_scans_master_only_when_present(self):
        await self._seed("master", "m1", "The Of Everything.mkv")
        await self._seed("primary", "p1", "The Of Nothing.mkv")
        found = await db_layer.find_phrase_files("the of")
        self.assertEqual([d["_id"] for d in found], ["m1"])

    async def test_propagate_file_edit_updates_all_copies(self):
        await self._seed("primary", "a", "Old Name.mkv")
        await self._seed("cloud", "a", "Old Name.mkv")
        await db_layer.sync_master_collection()
        await db_layer.propagate_file_edit("a", name="New Name", caption="Tag",
                                           quality="1080p")
        for name in ("primary", "cloud", "master"):
            doc = await self.cols[name].find_one({"_id": "a"})
            self.assertEqual(doc["file_name"], "New Name", name)
            self.assertEqual(doc["caption"], "Tag", name)
            self.assertEqual(doc["quality_override"], "1080p", name)
        await db_layer.propagate_file_edit("a", clear_quality=True)
        for name in ("primary", "cloud", "master"):
            self.assertNotIn("quality_override", await self.cols[name].find_one({"_id": "a"}))


    async def test_sources_tags_track_every_indexed_collection(self):
        media = self._media("f1", "Film 720p.mkv")
        with patch.object(db_layer, "unpack_new_file_id", side_effect=lambda f: f"u_{f}"), \
             patch.object(db_layer, "media_true_type", return_value="video"), \
             patch.object(db_layer, "should_probe_media", return_value=False):
            self.assertEqual(await db_layer.save_files_batch([media], "primary"), (1, 0, 0))
            self.assertEqual(await db_layer.save_files_batch([media], "cloud"), (1, 0, 0))
        master = await self.cols["master"].find_one({"_id": "u_f1"})
        self.assertEqual(sorted(master.get("sources") or []), ["cloud", "primary"])
        self.assertEqual(master.get("file_name"), "Film 720p mkv")
        await db_layer.delete_single_file("u_f1", "primary")
        master = await self.cols["master"].find_one({"_id": "u_f1"})
        self.assertEqual(master.get("sources"), ["cloud"])
        await db_layer.delete_single_file("u_f1", "cloud")
        self.assertIsNone(await self.cols["master"].find_one({"_id": "u_f1"}))

    async def test_sync_backfills_sources_from_real_copies(self):
        with patch.object(db_layer, "unpack_new_file_id", side_effect=lambda f: f"u_{f}"), \
             patch.object(db_layer, "media_true_type", return_value="video"), \
             patch.object(db_layer, "should_probe_media", return_value=False):
            await db_layer.save_files_batch([self._media("f1", "Film 720p.mkv")], "primary")
            await db_layer.save_files_batch([self._media("f2", "Other.mkv")], "cloud")
        await self.cols["master"].update_many({}, {"$unset": {"sources": ""}})
        self.assertTrue(await db_layer.master_needs_backfill())
        await db_layer.sync_master_collection()
        self.assertEqual((await self.cols["master"].find_one({"_id": "u_f1"})).get("sources"), ["primary"])
        self.assertEqual((await self.cols["master"].find_one({"_id": "u_f2"})).get("sources"), ["cloud"])
        self.assertFalse(await db_layer.master_needs_backfill())


class SearchModeCommandTests(unittest.IsolatedAsyncioTestCase):

    async def test_mode_callback_switches_and_persists_for_admins_only(self):
        from plugins import commands as cmd
        from utils import temp

        saved = temp.SEARCH_MODE
        self.addCleanup(lambda: setattr(temp, "SEARCH_MODE", saved))

        message = SimpleNamespace(edit_text=AsyncMock())
        admin_q = SimpleNamespace(data="mode#primary", message=message,
                                  from_user=SimpleNamespace(id=1), answer=AsyncMock())
        with patch.object(cmd.db, "set_search_mode", AsyncMock()) as persist:
            await cmd.search_mode_cb(None, admin_q)
        persist.assert_awaited_once_with("primary")
        self.assertEqual(temp.SEARCH_MODE, "primary")
        self.assertIn("PRIMARY", admin_q.answer.await_args.args[0])

        user_q = SimpleNamespace(data="mode#archive", message=message,
                                 from_user=SimpleNamespace(id=9), answer=AsyncMock())
        await cmd.search_mode_cb(None, user_q)
        self.assertIn("Admin", user_q.answer.await_args.args[0])
        self.assertEqual(temp.SEARCH_MODE, "primary")

    async def test_mode_command_shows_all_choices_and_defaults_to_master(self):
        from plugins import commands as cmd
        from utils import temp

        self.assertEqual(temp.SEARCH_MODE, "master")
        message = SimpleNamespace(reply=AsyncMock())
        await cmd.search_mode_cmd(None, message)
        text = message.reply.await_args.args[0]
        markup = message.reply.await_args.kwargs["reply_markup"]
        buttons = [b for row in markup.inline_keyboard for b in row]
        labels = " ".join(b.text for b in buttons)
        self.assertNotIn("Master", labels)
        self.assertIn("All", labels)
        self.assertIn("Primary", labels)
        self.assertIn("Cloud", labels)
        self.assertIn("Archive", labels)
        self.assertIn("All", text)
        self.assertNotIn("Master", text)

class FileFieldSyncTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.mongo = AsyncMongoMockClient()
        store = self.mongo.test
        self.cols = {
            "primary": store.Primary,
            "cloud": store.Cloud,
            "archive": store.Archive,
            "master": store.Master,
        }
        self.groups = store.QualityGroups
        self.patches = [
            patch.object(db_layer, "FILE_COLLECTIONS", dict(self.cols)),
            patch.object(db_layer, "groups", self.groups),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    async def test_propagate_file_fields_force_guard_and_skip(self):
        for key in self.cols:
            await self.cols[key].insert_one({"_id": "f1", "file_name": "A"})

        await db_layer.propagate_file_fields(
            "f1",
            set_fields={"thumb_url": "TG_ID:new", "thumb_revision": "r1",
                        "is_thumb_permanent": True},
            skip_collections=["primary"],
        )
        primary = await self.cols["primary"].find_one({"_id": "f1"})
        self.assertNotIn("thumb_url", primary)
        for key in ("cloud", "archive", "master"):
            doc = await self.cols[key].find_one({"_id": "f1"})
            self.assertEqual(doc.get("thumb_url"), "TG_ID:new", key)
            self.assertEqual(doc.get("thumb_revision"), "r1", key)
            self.assertIs(doc.get("is_thumb_permanent"), True, key)

        await self.cols["archive"].update_one({"_id": "f1"}, {"$set": {"thumb_url": ""}, "$unset": {"is_thumb_permanent": ""}})
        await db_layer.propagate_file_fields(
            "f1", set_fields={"thumb_url": "TG_ID:auto"},
            guard={"is_thumb_permanent": {"$ne": True}},
        )
        self.assertEqual((await self.cols["cloud"].find_one({"_id": "f1"}))["thumb_url"], "TG_ID:new")
        self.assertEqual((await self.cols["master"].find_one({"_id": "f1"}))["thumb_url"], "TG_ID:new")
        self.assertEqual((await self.cols["archive"].find_one({"_id": "f1"}))["thumb_url"], "TG_ID:auto")
        self.assertEqual((await self.cols["primary"].find_one({"_id": "f1"}))["thumb_url"], "TG_ID:auto")

        await self.cols["cloud"].update_one({"_id": "f1"}, {"$set": {"quality_override": "4K"}})
        await db_layer.propagate_file_fields("f1", unset_fields=["quality_override"])
        self.assertNotIn("quality_override", (await self.cols["cloud"].find_one({"_id": "f1"})))

    async def test_apply_media_meta_update_propagates_to_copies(self):
        for key in self.cols:
            await self.cols[key].insert_one(
                {"_id": "f1", "file_type": "document", "duration": 12,
                 "meta": {"err": "bad", "v": 1, "w": 0, "h": 0, "mime": ""}})
        media = SimpleNamespace(width=1920, height=1080, mime_type="video/mp4", duration=125)
        with patch.object(db_layer, "media_true_type", return_value="video"):
            await db_layer.apply_media_meta_update(self.cols["primary"], "f1", media,
                                                   current_type="document")
        for key, col in self.cols.items():
            doc = await col.find_one({"_id": "f1"})
            self.assertEqual(doc["meta"]["w"], 1920, key)
            self.assertEqual(doc["meta"]["h"], 1080, key)
            self.assertEqual(doc["meta"]["mime"], "video/mp4", key)
            self.assertNotIn("err", doc["meta"], key)
            self.assertEqual(doc["duration"], 125, key)
            self.assertEqual(doc["file_type"], "video", key)

    async def test_repair_update_thumb_fills_all_copies_and_any_group_cover(self):
        from plugins.temp import repair_library_TEMP as repair
        for key in ("primary", "cloud", "master"):
            await self.cols[key].insert_one({"_id": "f1", "file_name": "A", "file_ref": "ref-f1"})
        await self.cols["archive"].insert_one({"_id": "f1", "thumb_url": "NO_THUMB"})
        await self.groups.insert_one({"_id": "g1", "file_ids": ["f1"],
                                      "thumb_fid": "f1", "thumb_col": "archive"})
        run = SimpleNamespace(errors=0, group_errors=0)
        with patch.object(repair, "groups", self.groups), \
             patch.object(repair, "FILE_COLLECTIONS", dict(self.cols)):
            result = await repair._update_thumb(
                self.cols["primary"], {"_id": "f1"},
                {"thumb_url": "TG_ID:fresh", "is_thumb_permanent": True}, run)
        self.assertTrue(result.modified_count)
        for key in ("primary", "cloud", "master"):
            doc = await self.cols[key].find_one({"_id": "f1"})
            self.assertEqual(doc.get("thumb_url"), "TG_ID:fresh", key)
            self.assertIs(doc.get("is_thumb_permanent"), True, key)
            self.assertIn("thumb_revision", doc, key)
        archive = await self.cols["archive"].find_one({"_id": "f1"})
        self.assertEqual(archive["thumb_url"], "TG_ID:fresh")
        group = await self.groups.find_one({"_id": "g1"})
        self.assertEqual(group["thumb_revision"],
                         (await self.cols["primary"].find_one({"_id": "f1"}))["thumb_revision"])

        await self.cols["primary"].update_one({"_id": "f1"}, {"$unset": {"thumb_url": "", "is_thumb_permanent": ""}})
        result = await repair._update_thumb(
            self.cols["primary"], {"_id": "f1"}, {"thumb_url": "NO_THUMB"}, run)
        self.assertTrue(result.modified_count)
        self.assertEqual((await self.cols["primary"].find_one({"_id": "f1"}))["thumb_url"], "NO_THUMB")
        self.assertEqual((await self.cols["cloud"].find_one({"_id": "f1"}))["thumb_url"], "TG_ID:fresh")

class DeleteScopeTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.mongo = AsyncMongoMockClient()
        store = self.mongo.test
        self.cols = {
            "primary": store.Primary,
            "cloud": store.Cloud,
            "archive": store.Archive,
            "master": store.Master,
        }
        self.recycle = store.RecycleBin
        self.groups = store.QualityGroups
        self.patches = [
            patch.object(db_layer, "COLLECTIONS", {**self.cols, "actors": store.Actors}),
            patch.object(db_layer, "FILE_COLLECTIONS", dict(self.cols)),
            patch.object(db_layer, "primary", self.cols["primary"]),
            patch.object(db_layer, "cloud", self.cols["cloud"]),
            patch.object(db_layer, "archive", self.cols["archive"]),
            patch.object(db_layer, "master", self.cols["master"]),
            patch.object(db_layer, "recycle_bin", self.recycle),
            patch.object(db_layer, "groups", self.groups),
            patch.object(db_layer, "_send_permanent_delete_backup", AsyncMock()),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    async def _seed(self, fid, name, keys=("primary", "cloud", "master")):
        for key in keys:
            await self.cols[key].insert_one({"_id": fid, "file_name": name,
                                             "file_ref": f"ref-{fid}", "file_size": 1024})

    async def test_hide_recycle_failure_does_not_hide_or_remove_master(self):
        await self._seed('a', 'Film')
        with patch.object(db_layer, '_move_to_recycle', AsyncMock(return_value=[])):
            self.assertFalse(await db_layer.hide_from_master('a'))
        self.assertIsNotNone(await self.cols['master'].find_one({'_id': 'a'}))
        self.assertNotIn('master_hidden', await self.cols['primary'].find_one({'_id': 'a'}))

    async def test_master_restore_failure_retains_bin(self):
        await self._seed('a', 'Film')
        self.assertTrue(await db_layer.hide_from_master('a'))
        entry = await self.recycle.find_one({'source_col': 'master', 'file_id': 'a'})
        with patch.object(self.cols['master'], 'insert_one', AsyncMock(side_effect=RuntimeError('offline'))):
            result = await db_layer.restore_recycle_file(entry['_id'])
        self.assertFalse(result['ok'])
        self.assertIsNotNone(await self.recycle.find_one({'_id': entry['_id']}))
        self.assertIsNone(await self.cols['master'].find_one({'_id': 'a'}))

    async def test_master_restore_conflict_requires_choice_and_preserves_real_sources(self):
        await self._seed('a', 'Old master')
        self.assertTrue(await db_layer.hide_from_master('a'))
        entry = await self.recycle.find_one({'source_col': 'master', 'file_id': 'a'})
        await self.cols['master'].insert_one({'_id': 'a', 'file_name': 'Reindexed master', 'sources': ['cloud']})
        conflict = await db_layer.restore_recycle_file(entry['_id'])
        self.assertTrue(conflict['conflict'])
        self.assertIsNotNone(await self.recycle.find_one({'_id': entry['_id']}))
        result = await db_layer.restore_recycle_file(entry['_id'], replace=True, revision=conflict['revision'])
        self.assertTrue(result['replaced'])
        master = await self.cols['master'].find_one({'_id': 'a'})
        self.assertEqual(master['file_name'], 'Old master')
        self.assertEqual(set(master['sources']), {'primary', 'cloud'})
        self.assertNotIn('master_hidden', await self.cols['primary'].find_one({'_id': 'a'}))
        self.assertIsNone(await self.recycle.find_one({'_id': entry['_id']}))

    async def test_hide_from_master_keeps_sources_and_blocks_remirror(self):
        await self._seed("a", "Alpha 1080p.mkv")
        self.assertTrue(await db_layer.hide_from_master("a", deleted_by=7))
        self.assertIsNone(await self.cols["master"].find_one({"_id": "a"}))
        for key in ("primary", "cloud"):
            doc = await self.cols[key].find_one({"_id": "a"})
            self.assertIsNotNone(doc, key)
            self.assertIs(doc.get("master_hidden"), True, key)
        entry = await self.recycle.find_one({"source_col": "master", "file_id": "a"})
        self.assertIsNotNone(entry)
        self.assertEqual(entry["deleted_by"], 7)
        flagged = dict(await self.cols["primary"].find_one({"_id": "a"}))
        self.assertEqual(await db_layer._insert_missing_into_master([flagged]), 0)
        self.assertIsNone(await self.cols["master"].find_one({"_id": "a"}))
        fresh = {"_id": "a", "file_name": "Alpha 1080p.mkv", "file_ref": "ref-a"}
        self.assertEqual(await db_layer._insert_missing_into_master([fresh]), 1)
        self.assertIsNotNone(await self.cols["master"].find_one({"_id": "a"}))

    async def test_restore_master_hide_entry_unhides(self):
        await self._seed("a", "Alpha 1080p.mkv")
        self.assertTrue(await db_layer.hide_from_master("a", deleted_by=1))
        entry = await self.recycle.find_one({"source_col": "master", "file_id": "a"})
        result = await db_layer.restore_recycle_file(str(entry["_id"]))
        self.assertTrue(result.get("ok"))
        self.assertEqual(result.get("collection"), "master")
        for key in ("primary", "cloud"):
            doc = await self.cols[key].find_one({"_id": "a"})
            self.assertNotIn("master_hidden", doc, key)
        self.assertIsNotNone(await self.cols["master"].find_one({"_id": "a"}))
        self.assertIsNone(await self.recycle.find_one({"source_col": "master", "file_id": "a"}))

    async def test_hide_from_master_without_mirror_still_flags_sources(self):
        await self._seed("a", "Alpha 1080p.mkv", keys=("primary", "cloud"))
        self.assertTrue(await db_layer.hide_from_master("a", deleted_by=1))
        for key in ("primary", "cloud"):
            self.assertIs((await self.cols[key].find_one({"_id": "a"})).get("master_hidden"), True, key)
        flagged = dict(await self.cols["primary"].find_one({"_id": "a"}))
        self.assertEqual(await db_layer._insert_missing_into_master([flagged]), 0)

    async def test_hide_matching_files_only_hides_matches(self):
        await self._seed("a", "Alpha 1080p.mkv", keys=("primary", "master"))
        await self._seed("b", "Beta 720p.mkv", keys=("primary", "master"))
        self.assertEqual(await db_layer.hide_matching_files("Alpha"), 1)
        self.assertIsNone(await self.cols["master"].find_one({"_id": "a"}))
        self.assertIs((await self.cols["primary"].find_one({"_id": "a"})).get("master_hidden"), True)
        self.assertIsNotNone(await self.cols["master"].find_one({"_id": "b"}))
        self.assertIsNone((await self.cols["primary"].find_one({"_id": "b"})).get("master_hidden"))
