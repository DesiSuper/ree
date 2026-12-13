"""Master collection: deduped mirror, index-time auto-fill, group/search source.

User rules under test:
- indexing into Primary/Cloud/Archive works exactly as before;
- every indexed file ALSO lands in Master at index time;
- Master never holds a second copy of a file (first copy wins);
- groups build from Master; default bot search comes from Master;
- deleting the last source copy removes the stale Master mirror;
- deleting from Master removes the file everywhere (recycle per source copy);
- restoring a file re-creates its Master mirror;
- per-file changes (thumbnail, caption, meta) apply to ALL collection copies.
"""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

for key, value in {
    "API_ID": "1", "API_HASH": "test", "BOT_TOKEN": "1:test", "ADMINS": "1",
    "LOG_CHANNEL": "-1001", "BIN_CHANNEL": "-1002",
    "DATABASE_URL": "mongodb://localhost:27017", "URL": "https://example.com",
    "UPI_ID": "test@upi", "UPI_NAME": "Test Merchant", "RECEIPT_SEND_USERNAME": "@admin",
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
            patch.object(db_layer, "_backup_before_delete", AsyncMock()),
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

    # ── index-time mirroring + dedup ──────────────────────────────────────
    async def test_batch_save_mirrors_into_master_without_duplicates(self):
        with patch.object(db_layer, "unpack_new_file_id", side_effect=lambda f: f"u_{f}"), \
             patch.object(db_layer, "media_true_type", return_value="video"), \
             patch.object(db_layer, "should_probe_media", return_value=False):
            saved, dup, errs = await db_layer.save_files_batch(
                [self._media("f1", "Alpha.mkv"), self._media("f1", "Alpha.mkv")],
                collection_type="primary")

        # Source behaviour is unchanged: one saved, one in-batch duplicate.
        self.assertEqual((saved, dup, errs), (1, 1, 0))
        # Master got the file exactly once.
        self.assertEqual(await self.cols["master"].count_documents({}), 1)
        self.assertEqual((await self.cols["master"].find_one({"_id": "u_f1"}))["file_name"], "Alpha mkv")

        # The same file indexed into Cloud stays out of Master (first copy wins).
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

    # ── one-time backfill ─────────────────────────────────────────────────
    async def test_sync_master_backfills_and_dedupes_cross_copies(self):
        await self._seed("primary", "a", "One.mkv")
        await self._seed("cloud", "a", "One.mkv")   # same file, second copy
        await self._seed("archive", "b", "Two.mkv")

        self.assertTrue(await db_layer.master_needs_backfill())
        stats = await db_layer.sync_master_collection()
        self.assertEqual(stats["scanned"], 3)
        self.assertEqual(stats["copied"], 2)         # deduped: 'a' once + 'b'
        self.assertEqual(stats["existing"], 1)
        self.assertEqual(await self.cols["master"].count_documents({}), 2)

        # Re-running heals nothing new and never duplicates.
        stats = await db_layer.sync_master_collection()
        self.assertEqual(stats["copied"], 0)
        self.assertEqual(await self.cols["master"].count_documents({}), 2)
        self.assertFalse(await db_layer.master_needs_backfill())

    # ── delete semantics ──────────────────────────────────────────────────
    async def test_source_delete_keeps_mirror_until_last_copy_is_gone(self):
        await self._seed("primary", "a")
        await self._seed("cloud", "a")
        await db_layer.sync_master_collection()
        self.assertEqual(await self.cols["master"].count_documents({}), 1)

        # First copy deleted → file still lives in Cloud → mirror stays.
        self.assertTrue(await db_layer.delete_single_file("a", "primary", deleted_by=1))
        self.assertEqual(await self.cols["master"].count_documents({}), 1)

        # Last copy deleted → stale mirror is pruned.
        self.assertTrue(await db_layer.delete_single_file("a", "cloud", deleted_by=1))
        self.assertEqual(await self.cols["master"].count_documents({}), 0)
        # Source copies were recycled (restorable), the mirror was not.
        self.assertEqual(await self.recycle.count_documents({}), 2)

    async def test_master_delete_cascades_to_all_source_collections(self):
        await self._seed("primary", "a")
        await self._seed("archive", "a")
        await db_layer.sync_master_collection()

        self.assertTrue(await db_layer.delete_single_file("a", "master", deleted_by=7))
        self.assertEqual(await self.cols["master"].count_documents({}), 0)
        self.assertEqual(await self.cols["primary"].count_documents({}), 0)
        self.assertEqual(await self.cols["archive"].count_documents({}), 0)
        # Each source copy is restorable from the Recycle Bin.
        self.assertEqual(await self.recycle.count_documents({}), 2)

    async def test_delete_files_prunes_master_orphans(self):
        await self._seed("primary", "a", "Alpha.mkv")
        await self._seed("primary", "b", "Beta.mkv")
        await self._seed("cloud", "b", "Beta.mkv")
        await db_layer.sync_master_collection()

        deleted = await db_layer.delete_files("Alpha", "primary", deleted_by=1)
        self.assertEqual(deleted, 1)
        self.assertIsNone(await self.cols["master"].find_one({"_id": "a"}))
        # 'b' still has a Cloud copy → its mirror survives.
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

    async def test_restore_with_live_mirror_only_counts_real_source_copies(self):
        # A stale mirror must not make restore claim "already live".
        await self._seed("master", "ghost")
        await self.recycle.insert_one({
            "source_col": "primary", "file_id": "ghost",
            "file_name": "Ghost.mkv", "deleted_at": 1,
            "original": {"_id": "ghost", "file_name": "Ghost.mkv", "file_ref": "ref-ghost"},
        })
        from bson import ObjectId
        rid = (await self.recycle.find_one({"file_id": "ghost"}))["_id"]
        result = await db_layer.restore_recycle_file(rid)
        self.assertTrue(result["ok"])
        self.assertNotIn("already", result)
        self.assertIsNotNone(await self.cols["primary"].find_one({"_id": "ghost"}))

    # ── search / group helpers honour Master ──────────────────────────────
    async def test_get_files_by_ids_prefers_master_and_falls_back_to_sources(self):
        await self._seed("master", "m1", "Master One.mkv")
        await self._seed("cloud", "s1", "Source One.mkv")
        docs = await db_layer.get_files_by_ids(["m1", "s1", "missing"])
        by_id = {d["_id"]: d for d in docs}
        self.assertEqual(set(by_id), {"m1", "s1"})
        self.assertEqual(by_id["m1"]["source_col"], "master")
        self.assertEqual(by_id["s1"]["source_col"], "cloud")

    async def test_get_file_details_falls_back_to_master(self):
        await self._seed("master", "only-mirror", "Mirror.mkv")
        doc = await db_layer.get_file_details("only-mirror")
        self.assertIsNotNone(doc)
        self.assertEqual(doc["file_id"], "only-mirror")

    async def test_find_phrase_files_scans_master_only_when_present(self):
        # All-stop-word phrase → pure regex path (mongomock has no $text).
        await self._seed("master", "m1", "The Of Everything.mkv")
        await self._seed("primary", "p1", "The Of Nothing.mkv")  # not backfilled
        found = await db_layer.find_phrase_files("the of")
        self.assertEqual([d["_id"] for d in found], ["m1"])

    # ── rename propagation keeps every copy in sync ───────────────────────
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
        # User model: "each file gets sources:[...] list; collections = tags".
        media = self._media("f1", "Film 720p.mkv")
        with patch.object(db_layer, "unpack_new_file_id", side_effect=lambda f: f"u_{f}"), \
             patch.object(db_layer, "media_true_type", return_value="video"), \
             patch.object(db_layer, "should_probe_media", return_value=False):
            self.assertEqual(await db_layer.save_files_batch([media], "primary"), (1, 0, 0))
            self.assertEqual(await db_layer.save_files_batch([media], "cloud"), (1, 0, 0))
        master = await self.cols["master"].find_one({"_id": "u_f1"})
        self.assertEqual(sorted(master.get("sources") or []), ["cloud", "primary"])
        # first-copy-wins: file fields overwrite nahi hue
        self.assertEqual(master.get("file_name"), "Film 720p mkv")  # normalized
        # Ek source copy delete = tag pull; last copy par mirror prune.
        await db_layer.delete_single_file("u_f1", "primary")
        master = await self.cols["master"].find_one({"_id": "u_f1"})
        self.assertEqual(master.get("sources"), ["cloud"])
        await db_layer.delete_single_file("u_f1", "cloud")
        self.assertIsNone(await self.cols["master"].find_one({"_id": "u_f1"}))

    async def test_sync_backfills_sources_from_real_copies(self):
        # Purane deploy ke Master rows jinme sources[] nahi — sync unhe asli
        # copies se bhar deta hai, aur startup un par dobara sync chalata hai.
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
    """/mode — bot admin chooses the search collection (default: master)."""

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
        self.assertEqual(temp.SEARCH_MODE, "primary")  # unchanged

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
        # User rename: "Master" ka naam ab "All" (usme saari files hain).
        self.assertNotIn("Master", labels)
        self.assertIn("All", labels)
        self.assertIn("Primary", labels)
        self.assertIn("Cloud", labels)
        self.assertIn("Archive", labels)
        self.assertIn("All", text)
        self.assertNotIn("Master", text)

class FileFieldSyncTests(unittest.IsolatedAsyncioTestCase):
    """Ek file ka thumbnail/caption/meta jahan bhi copy ho — sab jagah SAME.

    User rule: file ki koi bhi field (thumb, caption, meta) badlo to badlav
    SARI collections (Primary/Cloud/Archive/Master) par apply hona chahiye.
    """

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

        # Force (admin upload jaisa): har copy par lagta hai; skip wali copy chhoot-ti hai.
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

        # Guard (auto-fill jaisa): permanent thumbs chhoote hain, khali slots bharte hain.
        await self.cols["archive"].update_one({"_id": "f1"}, {"$set": {"thumb_url": ""}, "$unset": {"is_thumb_permanent": ""}})
        await db_layer.propagate_file_fields(
            "f1", set_fields={"thumb_url": "TG_ID:auto"},
            guard={"is_thumb_permanent": {"$ne": True}},
        )
        self.assertEqual((await self.cols["cloud"].find_one({"_id": "f1"}))["thumb_url"], "TG_ID:new")
        self.assertEqual((await self.cols["master"].find_one({"_id": "f1"}))["thumb_url"], "TG_ID:new")
        self.assertEqual((await self.cols["archive"].find_one({"_id": "f1"}))["thumb_url"], "TG_ID:auto")
        self.assertEqual((await self.cols["primary"].find_one({"_id": "f1"}))["thumb_url"], "TG_ID:auto")

        # Unset bhi propagate hota hai (quality_override clear jaisa).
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
        await self.groups.insert_one({"_id": "g1", "members": ["f1"],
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
        # Asli thumb mile to stale NO_THUMB copy bhi sahi hoti hai.
        archive = await self.cols["archive"].find_one({"_id": "f1"})
        self.assertEqual(archive["thumb_url"], "TG_ID:fresh")
        # Group cover revision bina thumb_col ke bhi bump hota hai.
        group = await self.groups.find_one({"_id": "g1"})
        self.assertEqual(group["thumb_revision"],
                         (await self.cols["primary"].find_one({"_id": "f1"}))["thumb_revision"])

        # NO_THUMB value kabhi kisi bhare hue thumb ko mitata nahi.
        await self.cols["primary"].update_one({"_id": "f1"}, {"$unset": {"thumb_url": "", "is_thumb_permanent": ""}})
        result = await repair._update_thumb(
            self.cols["primary"], {"_id": "f1"}, {"thumb_url": "NO_THUMB"}, run)
        self.assertTrue(result.modified_count)
        self.assertEqual((await self.cols["primary"].find_one({"_id": "f1"}))["thumb_url"], "NO_THUMB")
        self.assertEqual((await self.cols["cloud"].find_one({"_id": "f1"}))["thumb_url"], "TG_ID:fresh")

class DeleteScopeTests(unittest.IsolatedAsyncioTestCase):
    """Delete ka scope picker: sab jagah / sirf Master (hide) / ek source copy.

    User rule: delete karte samay poochho — sirf Master se, sab jagah se, ya
    kisi ek collection se. "Sirf Master" = catalog se gayab, copies mehfooz.
    """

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
            patch.object(db_layer, "_backup_before_delete", AsyncMock()),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    async def _seed(self, fid, name, keys=("primary", "cloud", "master")):
        for key in keys:
            await self.cols[key].insert_one({"_id": fid, "file_name": name,
                                             "file_ref": f"ref-{fid}", "file_size": 1024})

    async def test_hide_from_master_keeps_sources_and_blocks_remirror(self):
        await self._seed("a", "Alpha 1080p.mkv")
        self.assertTrue(await db_layer.hide_from_master("a", deleted_by=7))
        # Master gayab; sources safe with hidden flag.
        self.assertIsNone(await self.cols["master"].find_one({"_id": "a"}))
        for key in ("primary", "cloud"):
            doc = await self.cols[key].find_one({"_id": "a"})
            self.assertIsNotNone(doc, key)
            self.assertIs(doc.get("master_hidden"), True, key)
        # Undo record: Recycle Bin me Master entry.
        entry = await self.recycle.find_one({"source_col": "master", "file_id": "a"})
        self.assertIsNotNone(entry)
        self.assertEqual(entry["deleted_by"], 7)
        # Sync/backfill flagged copy ko dobara mirror nahi karta...
        flagged = dict(await self.cols["primary"].find_one({"_id": "a"}))
        self.assertEqual(await db_layer._insert_missing_into_master([flagged]), 0)
        self.assertIsNone(await self.cols["master"].find_one({"_id": "a"}))
        # ...par nayi (unflagged) copy aane par file wapas mirror hoti hai.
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
