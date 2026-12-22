import asyncio
import os
import re
import unittest
from unittest.mock import patch

for key, value in {
    "API_ID": "1", "API_HASH": "test", "BOT_TOKEN": "1:test", "ADMINS": "1",
    "LOG_CHANNEL": "-1001", "BIN_CHANNEL": "-1002",
    "DATABASE_URL": "mongodb://localhost:27017", "URL": "https://example.com",
}.items():
    os.environ.setdefault(key, value)

from mongomock_motor import AsyncMongoMockClient

from database import ia_filterdb as db_layer


class GroupTagSearchTests(unittest.IsolatedAsyncioTestCase):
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
        self.actors = store.Actors
        self.seq = store.QualityGroupSeq
        self.patches = [
            patch.object(db_layer, "COLLECTIONS", {**self.cols, "actors": self.actors}),
            patch.object(db_layer, "FILE_COLLECTIONS", dict(self.cols)),
            patch.object(db_layer, "primary", self.cols["primary"]),
            patch.object(db_layer, "cloud", self.cols["cloud"]),
            patch.object(db_layer, "archive", self.cols["archive"]),
            patch.object(db_layer, "master", self.cols["master"]),
            patch.object(db_layer, "groups", self.groups),
            patch.object(db_layer, "actors", self.actors),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        db_layer.invalidate_group_tag_cache()

    async def _seed(self):
        for fid, name in (("f1", "Alpha 720p"), ("f2", "Alpha 1080p")):
            await self.cols["primary"].insert_one({
                "_id": fid, "file_name": name, "file_size": 1024,
                "mime_type": "video/mp4", "file_type": "video",
                "group_id": "101",
            })
        await self.groups.insert_one({
            "_id": "101", "num": 101, "name": "Alpha Pack",
            "file_ids": ["f1", "f2"],
            "files": [{"id": "f1", "name": "Alpha 720p"}, {"id": "f2", "name": "Alpha 1080p"}],
            "caption": "romantic 2019 dual audio",
            "actors": ["Rajpal Yadav"],
            "group_type": "quality",
        })

    async def test_direct_and_actor_tags_are_fetched_concurrently_in_stable_order(self):
        ready = asyncio.Event()
        started = []
        class Cursor:
            def __init__(self, name, result, gated):
                self.name, self.result, self.gated = name, result, gated
            async def to_list(self, length):
                if self.gated:
                    started.append(self.name)
                    if len(started) == 2:
                        ready.set()
                    await ready.wait()
                return self.result[:length]
        class GroupCollection:
            def find(self, query, projection):
                if '$or' in query:
                    return Cursor('direct', [{'_id': '1'}, {'_id': '2'}], True)
                return Cursor('expanded', [{'_id': '2'}, {'_id': '3'}], False)
        class ActorCollection:
            def find(self, query, projection):
                return Cursor('actors', [{'name': 'Actor'}], True)
        with patch.object(db_layer, 'groups', GroupCollection()), \
             patch.object(db_layer, 'actors', ActorCollection()):
            ids = await asyncio.wait_for(db_layer.group_tag_gids('Romantic'), 1)
        self.assertEqual(set(started), {'direct', 'actors'})
        self.assertEqual(ids, ['1', '2', '3'])

    async def test_actor_tag_failure_keeps_direct_matches(self):
        await self._seed()
        class Broken:
            def find(self, *_args):
                raise RuntimeError('offline')
        with patch.object(db_layer, 'actors', Broken()):
            self.assertEqual(await db_layer.group_tag_gids('romantic'), ['101'])

    async def test_group_caption_words_surface_whole_group(self):
        await self._seed()
        with patch.object(db_layer, "build_query_filter",
                          lambda raw, regex, lang=None: ({"file_name": regex}, False)):
            docs, _, _, _ = await db_layer.get_search_results(
                "romantic", 10, collection_type="primary")
        self.assertEqual({d["_id"] for d in docs}, {"f1", "f2"})

    async def test_group_actor_chips_match_by_name(self):
        await self._seed()
        with patch.object(db_layer, "build_query_filter",
                          lambda raw, regex, lang=None: ({"file_name": regex}, False)):
            docs, _, _, _ = await db_layer.get_search_results(
                "rajpal", 10, collection_type="primary")
        self.assertEqual({d["_id"] for d in docs}, {"f1", "f2"})

    async def test_actor_list_expansion_surfaces_group(self):
        await self._seed()
        await self.actors.insert_one({"name": "Rajpal Yadav", "tags": ["comedy", "90s"]})
        with patch.object(db_layer, "build_query_filter",
                          lambda raw, regex, lang=None: ({"file_name": regex}, False)):
            docs, _, _, _ = await db_layer.get_search_results(
                "comedy", 10, collection_type="primary")
        self.assertEqual({d["_id"] for d in docs}, {"f1", "f2"})

    async def test_no_tag_match_keeps_plain_file_search(self):
        await self._seed()
        with patch.object(db_layer, "build_query_filter",
                          lambda raw, regex, lang=None: ({"file_name": regex}, False)):
            docs, _, _, _ = await db_layer.get_search_results(
                "nomatchword", 10, collection_type="primary")
        self.assertEqual(list(docs), [])

    async def test_search_groups_includes_tag_matches(self):
        await self._seed()
        docs = await db_layer.search_groups("romantic")
        self.assertIsNotNone(docs)
        self.assertEqual({d["_id"] for d in docs}, {"101"})
        docs = await db_layer.search_groups("rajpal")
        self.assertEqual({d["_id"] for d in docs}, {"101"})

    async def test_hash_id_search_surfaces_whole_group(self):
        await self._seed()
        with patch.object(db_layer, "build_query_filter",
                          lambda raw, regex, lang=None: ({"file_name": regex}, False)):
            docs, _, _, _ = await db_layer.get_search_results(
                "#101", 10, collection_type="primary")
        self.assertEqual({d["_id"] for d in docs}, {"f1", "f2"})
        gdocs = await db_layer.search_groups("#101")
        self.assertEqual({d["_id"] for d in gdocs}, {"101"})
        self.assertEqual(await db_layer.group_tag_gids("#101, #999"), ["101"])
        self.assertEqual(await db_layer.group_tag_gids("#999"), [])

    async def test_hash_id_is_pure_group_lookup(self):
        for fid, name, gid in (("f1", "Alpha 720p", "101"), ("f2", "Alpha 1080p", "101"),
                               ("f3", "Movie 101", None)):
            doc = {"_id": fid, "file_name": name, "file_size": 1,
                   "mime_type": "video/mp4", "file_type": "video"}
            if gid:
                doc["group_id"] = gid
            await self.cols["primary"].insert_one(doc)
        await self.groups.insert_one({
            "_id": "101", "num": 101, "name": "Alpha Pack", "file_ids": ["f1", "f2"],
            "files": [{"id": "f1", "name": "Alpha 720p"}, {"id": "f2", "name": "Alpha 1080p"}],
            "caption": "", "actors": [], "group_type": "quality"})
        await self.groups.insert_one({
            "_id": "202", "num": 202, "name": "Movie #101 Special", "file_ids": ["f3"],
            "files": [{"id": "f3", "name": "Movie 101"}],
            "caption": "", "actors": [], "group_type": "quality"})
        with patch.object(db_layer, "build_query_filter",
                          lambda raw, regex, lang=None: ({"file_name": re.compile("101", re.I)}, False)):
            docs, _, _, _ = await db_layer.get_search_results(
                "#101", 10, collection_type="primary")
        self.assertEqual({d["_id"] for d in docs}, {"f1", "f2"})
        gdocs = await db_layer.search_groups("#101")
        self.assertEqual({d["_id"] for d in gdocs}, {"101"})

    async def test_dashboard_group_lookup_sees_id_and_tags(self):
        from web import search_api as api
        await self._seed()
        await self.groups.insert_one({
            "_id": "202", "num": 202, "name": "Movie #101 Special",
            "file_ids": [], "files": [], "caption": "", "actors": [], "group_type": "quality"})
        with patch.object(api, "groups", self.groups):
            q, proj, _sort = await api._group_records_query("#101")
            docs = await self.groups.find(q, proj).to_list(length=50)
            self.assertEqual({d["_id"] for d in docs}, {"101"})
            q2, proj2, _s2 = await api._group_records_query("romantic")
            docs2 = await self.groups.find(q2, proj2).to_list(length=50)
            self.assertEqual({d["_id"] for d in docs2}, {"101"})

    async def test_group_records_query_never_mixes_text_under_or(self):
        from web import search_api as api
        await self._seed()
        await self.groups.insert_one({
            "_id": "202", "num": 202, "name": "Movie #101 Special",
            "file_ids": [], "files": [], "caption": "", "actors": [], "group_type": "quality"})

        def text_under_or(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    if k == "$or" and isinstance(v, list):
                        for branch in v:
                            if "$text" in repr(branch):
                                return True
                    if text_under_or(v):
                        return True
            elif isinstance(node, list):
                return any(text_under_or(x) for x in node)
            return False

        with patch.object(api, "groups", self.groups):
            for q in ("Fliz", "romantic", "avengers endgame", "#101", "xy", "a", "Movie"):
                plan, _proj, _sort = await api._group_records_query(q)
                if plan is None:
                    continue
                self.assertFalse(text_under_or(plan),
                                 f"{q!r} plan mixes $text under $or: {plan}")

        with patch.object(api, "groups", self.groups):
            q2, proj2, _s2 = await api._group_records_query("romantic")
            docs2 = await self.groups.find(q2, proj2).to_list(length=50)
            self.assertEqual({d["_id"] for d in docs2}, {"101"})

    async def test_group_tag_cache_speeds_repeat_searches(self):
        await self._seed()
        self.assertEqual(await db_layer.group_tag_gids("romantic"), ["101"])
        await self.groups.delete_many({})
        self.assertEqual(await db_layer.group_tag_gids("romantic"), ["101"])
        db_layer.invalidate_group_tag_cache()
        self.assertEqual(await db_layer.group_tag_gids("romantic"), [])

    async def test_next_group_num_fills_gaps(self):
        from web import search_api as api
        with patch.object(api, "groups", self.groups), patch.object(api, "group_seq", self.seq):
            made = []
            for _ in range(3):
                n = await api._next_group_num()
                made.append(n)
                await self.groups.insert_one({"_id": str(n), "num": n, "name": f"G{n}",
                                              "file_ids": [], "files": [], "group_type": "quality"})
            self.assertEqual(made, [1, 2, 3])
            await self.groups.delete_one({"_id": "2"})
            self.assertEqual(await api._next_group_num(), 2)
            await self.groups.insert_one({"_id": "2", "num": 2, "name": "G2b",
                                          "file_ids": [], "files": [], "group_type": "quality"})
            self.assertEqual(await api._next_group_num(), 4)

    async def test_group_tag_gids_shape(self):
        await self._seed()
        gids = await db_layer.group_tag_gids("romantic")
        self.assertEqual(gids, ["101"])
        clause = await db_layer.group_tag_or_clause("romantic")
        self.assertEqual(clause, {"group_id": {"$in": ["101"]}})
        self.assertIsNone(await db_layer.group_tag_or_clause("kuchbhinahi999"))


class GroupTagUiLockTests(unittest.TestCase):

    def test_editor_has_actor_chips_and_caption_fields(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "web", "dashboard_routes.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("gmActorInput", src)
        self.assertIn("gmChipsHtml", src)
        self.assertIn("gmActorSuggestRun", src)
        self.assertIn("SEARCH TAGS / CAPTION", src)
        self.assertIn("upd.actors=GM.actors.slice()", src)

    def test_search_api_persists_tags_and_suggests_actors(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "web", "search_api.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("/api/actor_suggest", src)
        self.assertIn("_clean_group_tags", src)
        self.assertIn('"actors": clean_actors or []', src)
        self.assertIn('upd["actors"] = clean_actors', src)
