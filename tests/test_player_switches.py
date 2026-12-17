import os
import unittest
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
from database import ia_filterdb as db
from web import search_api as api
from web.player_assets import PLAYER_UI

MINI_APP = os.path.join(os.path.dirname(__file__), "..", "web", "miniapp.html")


class SwitchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mongo = AsyncMongoMockClient()
        store = self.mongo["switch_test"]
        self.cols = {name: store[name.capitalize()] for name in ("primary", "cloud", "archive")}
        self.groups = store.QualityGroups
        self.role = ("user", 7)
        patches = [
            patch.object(db, "primary", self.cols["primary"]),
            patch.object(db, "cloud", self.cols["cloud"]),
            patch.object(db, "archive", self.cols["archive"]),
            patch.object(db, "groups", self.groups),
            patch.object(db, "FILE_COLLECTIONS", dict(self.cols)),
            patch.object(api, "groups", self.groups),
            patch.object(api, "FILE_COLLECTIONS", self.cols),
            patch.object(api, "get_user_role", AsyncMock(side_effect=lambda _req: self.role)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        app = web.Application()
        app.add_routes(api.search_routes)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.mongo.close()

    async def add(self, collection, fid, name, height=None, **extra):
        doc = {"_id": fid, "file_ref": "ref-" + fid, "file_name": name, "file_type": "video",
               "file_size": 1000, "duration": 95, **extra}
        if height:
            doc["meta"] = {"w": int(height * 16 / 9), "h": height}
        await self.cols[collection].insert_one(doc)

    async def get(self, fid):
        response = await self.client.get("/api/file/switches", params={"file_id": fid})
        return response, await response.json()

    async def test_quality_versions_are_sorted_and_flagged(self):
        await self.add("primary", "q480", "Aurora Rising 480p.mkv", 480, file_size=700 * 1024 * 1024)
        await self.add("cloud", "q720", "Aurora Rising 720p.mkv", 720, file_size=1400 * 1024 * 1024)
        await self.add("archive", "q1080", "Aurora Rising 1080p.mkv", 1080, file_size=3 * 1024 * 1024 * 1024)
        await self.groups.insert_one({"_id": "11", "num": 11, "name": "Aurora Rising", "group_type": "quality",
                                      "file_ids": ["q1080", "q480", "q720"]})
        response, data = await self.get("q720")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(data["group"]["id"], "11")
        self.assertEqual((data["group"]["type"], data["group"]["count"]), ("quality", 3))
        self.assertEqual([item["file_id"] for item in data["items"]], ["q480", "q720", "q1080"])
        self.assertEqual([item["label"] for item in data["items"]], ["480p", "720p", "1080p"])
        self.assertEqual([item["current"] for item in data["items"]], [False, True, False])
        self.assertTrue(data["items"][0]["duration"])
        self.assertEqual([item["size"] for item in data["items"]],
                         ["700.00 MB", "1.37 GB", "3.00 GB"])

    async def test_series_uses_saved_episode_order_and_labels(self):
        for fid, episode in (("s1", "Episode 1"), ("s2", "S01E02"), ("s3", "Episode 3")):
            await self.add("primary", fid, f"The Long Way Home {episode}.mp4", 1080)
        await self.groups.insert_one({
            "_id": "12", "num": 12, "name": "The Long Way Home <b>", "group_type": "series",
            "file_ids": ["s1", "s2", "s3"], "episode_order": ["s3", "s1", "s2"],
            "episode_labels": [{"id": "s1", "label": "S01E01"}, {"id": "s3", "label": "Finale"}]})
        _, data = await self.get("s1")
        self.assertEqual(data["group"]["type"], "series")
        self.assertEqual([episode["label"] for episode in data["episodes"]],
                         ["Finale", "S01E01", "S01E02"])
        self.assertEqual([episode["items"][0]["file_id"] for episode in data["episodes"]],
                         ["s3", "s1", "s2"])
        self.assertEqual([episode["current"] for episode in data["episodes"]], [False, True, False])
        self.assertEqual(data["current_episode"], data["episodes"][1]["key"])
        self.assertNotIn("items", data)
        self.assertEqual(data["group"]["name"], "The Long Way Home <b>")

    async def test_series_nests_quality_versions_under_each_episode(self):
        members = []
        for episode in (1, 2, 3):
            for suffix, height in (("480", 480), ("720", 720), ("1080", 1080)):
                fid = f"e{episode}-{suffix}"
                members.append(fid)
                await self.add("cloud", fid, f"Show S01E0{episode} {suffix}p.mkv", height)
        await self.groups.insert_one({"_id": "70", "name": "Show", "group_type": "series",
                                      "file_ids": members})
        _, data = await self.get("e2-720")
        self.assertEqual([episode["label"] for episode in data["episodes"]],
                         ["S01E01", "S01E02", "S01E03"])
        self.assertEqual([len(episode["items"]) for episode in data["episodes"]], [3, 3, 3])
        self.assertEqual([item["label"] for item in data["episodes"][1]["items"]],
                         ["480p", "720p", "1080p"])
        self.assertEqual([item["current"] for item in data["episodes"][1]["items"]],
                         [False, True, False])
        self.assertEqual([episode["current"] for episode in data["episodes"]], [False, True, False])
        self.assertEqual(data["current_episode"], data["episodes"][1]["key"])
        self.assertEqual((data["group"]["episode_count"], data["group"]["count"]), (3, 9))
        self.assertTrue(all(item["duration"] and item["size"] for episode in data["episodes"]
                            for item in episode["items"]))

    async def test_unlabelled_series_files_are_not_hidden_or_merged(self):
        await self.add("primary", "u1", "Show Extras.mkv", 720)
        await self.add("primary", "u2", "Show Behind the Scenes.mkv", 720)
        await self.add("primary", "e1a", "Show S01E01 720p.mkv", 720)
        await self.add("primary", "e1b", "Show S01E01 1080p.mkv", 1080)
        await self.groups.insert_one({"_id": "71", "name": "Show", "group_type": "series",
                                      "file_ids": ["u1", "u2", "e1a", "e1b"]})
        _, data = await self.get("u1")
        self.assertEqual(len(data["episodes"]), 3)
        self.assertEqual(sum(len(episode["items"]) for episode in data["episodes"]), 4)
        self.assertEqual(sorted(len(episode["items"]) for episode in data["episodes"]), [1, 1, 2])

    async def test_admin_episode_label_covers_all_qualities_of_that_episode(self):
        await self.add("primary", "l1", "Show S01E01 720p.mkv", 720)
        await self.add("primary", "l2", "Show S01E01 1080p.mkv", 1080)
        await self.add("primary", "l3", "Show S01E02 720p.mkv", 720)
        await self.groups.insert_one({"_id": "72", "name": "Show", "group_type": "series",
                                      "file_ids": ["l1", "l2", "l3"],
                                      "episode_labels": [{"id": "l2", "label": "Pilot"}]})
        _, data = await self.get("l1")
        self.assertEqual(data["episodes"][0]["label"], "Pilot")
        self.assertEqual([item["file_id"] for item in data["episodes"][0]["items"]], ["l1", "l2"])

    async def test_quality_override_wins_over_resolution_label(self):
        await self.add("primary", "o1", "Movie.mkv", 480)
        await self.add("primary", "o2", "Movie.mkv", 480, quality_override="4K HDR")
        await self.groups.insert_one({"_id": "20", "name": "Movie", "group_type": "quality",
                                      "file_ids": ["o1", "o2"]})
        _, data = await self.get("o1")
        labels = {item["file_id"]: item["label"] for item in data["items"]}
        self.assertEqual(labels["o2"], "4K HDR")

    async def test_override_controls_sort_and_unknown_override_uses_video_metadata(self):
        await self.add("primary", "low", "Movie 720p.mkv", 720)
        await self.add("primary", "high", "Movie 360p.mkv", 360, quality_override="4K HDR")
        await self.add("primary", "mid", "Movie 480p.mkv", 1080, quality_override="WEB-DL")
        await self.groups.insert_one({"_id": "21", "group_type": "quality", "file_ids": ["high", "low", "mid"]})
        _, data = await self.get("low")
        self.assertEqual([item["file_id"] for item in data["items"]], ["low", "mid", "high"])
        self.assertEqual([item["label"] for item in data["items"]], ["720p", "WEB-DL", "4K HDR"])

    async def test_combined_episode_does_not_get_merged_into_single_episode(self):
        for fid, name in (("one", "Show S01E01 720p.mkv"),
                          ("two", "Show S01E02 720p.mkv"),
                          ("both", "Show S01E01-E02 1080p.mkv")):
            await self.add("primary", fid, name, 720)
        await self.groups.insert_one({"_id": "22", "group_type": "series", "file_ids": ["one", "two", "both"]})
        _, data = await self.get("both")
        self.assertEqual(data["group"]["episode_count"], 3)
        self.assertEqual(sorted(len(ep["items"]) for ep in data["episodes"]), [1, 1, 1])
        current = next(ep for ep in data["episodes"] if ep["current"])
        self.assertEqual(current["items"][0]["file_id"], "both")

    async def test_filename_release_labels_are_visible_without_inventing_resolution(self):
        await self.add("primary", "sky", "Iron Man l RandomSource", None)
        await self.add("cloud", "untuch", "Iron Man l UnTuch", 720)
        await self.add("archive", "hd", "360p l Iron Man", None)
        await self.groups.insert_one({"_id": "23", "group_type": "quality", "file_ids": ["sky", "untuch", "hd"]})
        _, data = await self.get("sky")
        labels = {item["file_id"]: item["label"] for item in data["items"]}
        self.assertEqual(labels, {"sky": "", "untuch": "720p", "hd": "360p"})
        self.assertEqual([item["file_id"] for item in data["items"]], ["hd", "untuch", "sky"])

    async def test_switch_items_expose_quality_identity_separate_from_display_label(self):
        await self.add("primary", "a", "Show S01E01 l 720p l SourceA", 720)
        await self.add("cloud", "b", "Show S01E02 l 720p l SourceB", 720)
        await self.add("cloud", "c", "Show S01E02 l Unknown", None)
        await self.add("cloud", "d", "Show S01E02 l SomeLabel", 720, quality_override="4K HDR")
        await self.groups.insert_one({"_id": "25", "group_type": "series", "file_ids": ["a", "b", "c", "d"]})
        _, data = await self.get("a")
        items = {i["file_id"]: i for e in data["episodes"] for i in e["items"]}
        self.assertEqual((items["a"]["label"], items["a"]["quality_key"]), ("720p", "720p"))
        self.assertEqual((items["b"]["label"], items["b"]["quality_key"]), ("720p", "720p"))
        self.assertEqual(items["c"]["quality_key"], "")
        self.assertEqual((items["d"]["label"], items["d"]["quality_key"]), ("4K HDR", "2160p"))

    async def test_multiple_l_segments_show_resolution_and_source(self):
        await self.add("primary", "a", "Iron Man l 720p l ullu", 720)
        await self.add("cloud", "b", "Iron Man l 1080p l Other l.mkv", 1080)
        await self.groups.insert_one({"_id": "24", "group_type": "quality", "file_ids": ["a", "b"]})
        _, data = await self.get("a")
        self.assertEqual([(item["file_id"], item["label"]) for item in data["items"]],
                         [("a", "720p"), ("b", "1080p")])

    async def test_stale_group_mark_cannot_expose_another_group(self):
        await self.add("primary", "mine", "Mine.mkv", 720, group_id="999")
        await self.add("primary", "other", "Other.mkv", 1080)
        await self.add("primary", "sibling", "Mine 480p.mkv", 480)
        await self.groups.insert_one({"_id": "30", "name": "Mine", "group_type": "quality",
                                      "file_ids": ["mine", "sibling"]})
        await self.groups.insert_one({"_id": "999", "name": "Other", "group_type": "quality",
                                      "file_ids": ["other"]})
        _, data = await self.get("mine")
        self.assertEqual(data["group"]["id"], "30")
        self.assertEqual([item["file_id"] for item in data["items"]], ["sibling", "mine"])

    async def test_series_wins_if_legacy_data_has_two_containers(self):
        await self.add("primary", "both", "Show S01E01.mp4", 720)
        await self.add("primary", "ep2", "Show S01E02.mp4", 720)
        await self.add("primary", "quality-dup", "Show S01E01 1080p.mp4", 1080)
        await self.groups.insert_one({"_id": "60", "name": "Show", "group_type": "quality",
                                      "file_ids": ["both", "quality-dup"]})
        await self.groups.insert_one({"_id": "61", "name": "Show", "group_type": "series",
                                      "file_ids": ["both", "ep2"], "episode_order": ["both", "ep2"]})
        _, data = await self.get("both")
        self.assertEqual((data["group"]["id"], data["group"]["type"]), ("61", "series"))

    async def test_unowned_or_dissolved_groups_return_no_switcher(self):
        await self.add("primary", "alone", "Alone.mkv", 720)
        _, data = await self.get("alone")
        self.assertEqual(data, {"group": None, "items": []})
        await self.add("primary", "ghost", "Ghost.mkv", 720, group_id="40")
        await self.groups.insert_one({"_id": "40", "name": "Ghost", "group_type": "quality",
                                      "file_ids": ["ghost", "deleted-file"]})
        _, data = await self.get("ghost")
        self.assertEqual(data, {"group": None, "items": []})

    async def test_huge_series_is_bounded_and_keeps_the_current_episode(self):
        members = [f"e{index:03d}" for index in range(api.SWITCH_EPISODE_LIMIT + 2)]
        for index, fid in enumerate(members):
            await self.add("primary", fid, f"Daily Show Episode {index + 1}.mp4", 720)
        await self.groups.insert_one({"_id": "50", "name": "Daily Show", "group_type": "series",
                                      "file_ids": members})
        _, data = await self.get(members[-1])
        self.assertTrue(data["group"]["truncated"])
        self.assertEqual(data["group"]["episode_count"], api.SWITCH_EPISODE_LIMIT + 2)
        self.assertEqual(len(data["episodes"]), api.SWITCH_EPISODE_LIMIT)
        self.assertTrue(data["episodes"][-1]["current"])
        self.assertEqual([item["file_id"] for item in data["episodes"][-1]["items"]], [members[-1]])

    async def test_access_and_error_responses(self):
        self.role = (None, None)
        response, data = await self.get("anything")
        self.assertEqual((response.status, data["error"]), (403, "Unauthorized Web Access!"))
        self.role = ("user", 7)
        response = await self.client.get("/api/file/switches")
        self.assertEqual(response.status, 400)
        response, data = await self.get("unknown")
        self.assertEqual((response.status, data), (200, {"group": None, "items": []}))
        with patch.object(self.groups, "find", side_effect=RuntimeError("offline")), \
             self.assertLogs("web.search_api", level="WARNING"):
            response, data = await self.get("unknown")
        self.assertEqual(response.status, 503)
        self.assertIn("try again", data["error"])

    async def test_players_render_the_switcher_below_the_video(self):
        self.assertIn('id="inlinePlayerSwitcher"', PLAYER_UI)
        self.assertIn('/api/file/switches?file_id=', PLAYER_UI)
        self.assertIn("switchInlinePlayer", PLAYER_UI)
        self.assertIn("inlinePlayerPickEpisode", PLAYER_UI)
        self.assertIn("inlinePlayerQualityItem", PLAYER_UI)
        self.assertIn("inlinePlayerItemMeta", PLAYER_UI)
        self.assertIn("loadedmetadata", PLAYER_UI)
        self.assertIn(".inline-player-status:empty{display:none}", PLAYER_UI)
        self.assertIn("grid-template-columns:repeat(2,minmax(0,1fr))", PLAYER_UI)
        self.assertIn("episodes-row", PLAYER_UI)
        self.assertIn("Episodes & qualities", PLAYER_UI)
        self.assertIn("inlinePlayerCopyLink", PLAYER_UI)
        self.assertIn("inlinePlayerOpenExternal", PLAYER_UI)
        self.assertIn("inlinePlayerAdaptCopyButton", PLAYER_UI)
        self.assertIn("Open in browser", PLAYER_UI)
        self.assertIn("tg.openLink", PLAYER_UI)
        self.assertIn("inline-player-open-btn", PLAYER_UI)
        self.assertIn("inlinePlayerStreamUrl", PLAYER_UI)
        self.assertIn("inline-player-btn-row", PLAYER_UI)
        self.assertIn("inline-player-chip-top", PLAYER_UI)
        video = PLAYER_UI.index('<video id="inlinePlayerVideo"')
        self.assertGreater(PLAYER_UI.index('id="inlinePlayerSwitcher"'), video)
        self.assertIn("inlinePlayerInitWatch", PLAYER_UI)
        self.assertIn("/api/watch/switch", PLAYER_UI)

        with open(MINI_APP, encoding="utf-8") as handle:
            mini = handle.read()
        self.assertIn("__PLAYER_UI__", mini)
        self.assertIn("openInlinePlayer(f.file_id,f.name)", mini)
        self.assertNotIn("plyr", mini.lower())

        mini_res = await self.client.get("/miniapp")
        self.assertEqual(mini_res.status, 200)
        mini_html = await mini_res.text()
        self.assertIn('id="inlinePlayer"', mini_html)
        self.assertIn('id="inlinePlayerSwitcher"', mini_html)
        self.assertIn("Episodes & qualities", mini_html)
        self.assertIn('<video id="inlinePlayerVideo" controls playsinline preload="metadata">', mini_html)
        self.assertNotIn("plyr", mini_html.lower())

        from types import SimpleNamespace
        from web.utils import render_template
        with patch.object(render_template, "get_media_info", AsyncMock(return_value=SimpleNamespace(mime_type="video/mp4", file_name="Test.mp4"))):
            watch_html = await render_template.media_watch(123, "e=1&s=abc")
        self.assertIn("inline-player-card watch-card", watch_html)
        self.assertIn("inline-player-head watch-head", watch_html)
        self.assertIn("https://telegram.org/js/telegram-web-app.js", watch_html)
        self.assertIn('id="inlinePlayerSwitcher"', watch_html)
        self.assertIn("Episodes & qualities", watch_html)
        self.assertIn("/api/watch/switch", watch_html)
        self.assertIn('<video id="inlinePlayerVideo" controls playsinline preload="metadata">', watch_html)
        self.assertIn('onclick="closeInlinePlayer()">Close</button>', watch_html)
        self.assertNotIn('&#8592; Home', watch_html)
        self.assertNotIn("plyr", watch_html.lower())
        self.assertIn("grid-template-columns:repeat(3,minmax(0,1fr))", watch_html)

    async def test_watch_page_embeds_and_switches_group_versions(self):
        from types import SimpleNamespace
        from bson import ObjectId
        from stream_security import sign_params
        from web.utils import render_template

        await self.cols["primary"].insert_many([
            {"_id": "f720", "file_name": "3 idiots 2009 720p mkv", "file_size": 850 * 1024 * 1024, "duration": 10267},
            {"_id": "f1080", "file_name": "3 idiots 2009 1080p mkv", "file_size": 1400 * 1024 * 1024, "duration": 10807},
            {"_id": "other", "file_name": "Other movie mkv", "file_size": 500 * 1024 * 1024, "duration": 5000},
        ])
        await self.groups.insert_one({
            "_id": ObjectId(), "num": 1, "name": "3 idiots 2009", "group_type": "quality",
            "file_ids": ["f720", "f1080"],
        })
        signed = sign_params(555)
        qs = dict(part.split("=", 1) for part in signed.split("&"))
        info = SimpleNamespace(file_id="raw_tg_720", mime_type="video/mp4", file_name="3 idiots 2009 720p .mkv")

        with patch.object(render_template, "get_media_info", AsyncMock(return_value=info)), \
             patch.object(db, "unpack_new_file_id", return_value="f720"):
            html_out = await render_template.media_watch(555, signed)
        self.assertIn("3 idiots 2009 720p mkv", html_out)
        self.assertIn('"fileId": "f720"', html_out)
        self.assertIn('"file_id": "f1080"', html_out)
        self.assertIn("Episodes & qualities", html_out)

        with patch.object(api, "get_media_info", AsyncMock(return_value=info)), \
             patch.object(api, "unpack_new_file_id", return_value="f720"), \
             patch.object(api, "_tunnel_stream", AsyncMock(return_value="/download/777?e=1&s=sig&inline=1")) as tunnel:
            bad_sig = await self.client.post("/api/watch/switch", json={
                "mid": 555, "e": qs["e"], "s": "bad", "file_id": "f1080",
            })
            self.assertEqual(bad_sig.status, 403)
            outside = await self.client.post("/api/watch/switch", json={
                "mid": 555, "e": qs["e"], "s": qs["s"], "file_id": "other",
            })
            self.assertEqual(outside.status, 403)
            ok = await self.client.post("/api/watch/switch", json={
                "mid": 555, "e": qs["e"], "s": qs["s"], "file_id": "f1080",
            })
            self.assertEqual(ok.status, 200)
            self.assertEqual(await ok.json(), {"url": "/download/777?e=1&s=sig&inline=1"})
            tunnel.assert_awaited_once_with("f1080", "inline")

    async def test_stream_priming_and_instant_close(self):
        import subprocess
        from types import SimpleNamespace
        from pyrogram import enums
        from pyrogram.file_id import FileId
        from web.utils import media_info
        from web.player_assets import PLAYER_JS
        from plugins import commands

        self.assertIn("setTimeout(function(){try{video.load();}catch(_){}},0)", PLAYER_JS)
        self.assertIn("sameOriginRef&&window.history.length>1", PLAYER_JS)
        self.assertIn("tgApp.initData.length>0", PLAYER_JS)

        node_script = r"""
const vm = require('node:vm');
const assert = require('node:assert/strict');
const playerJs = process.argv[1];

function runScenario(opts) {
    const calls = [];
    const listeners = {};
    const timers = [];
    let nextTimer = 1;
    const card = { innerHTML: 'ORIGINAL' };
    const video = {
        innerHTML: '<source>',
        pause() { calls.push('video.pause'); },
        removeAttribute(a) { calls.push('video.remove:' + a); },
        load() { calls.push('video.load'); },
    };
    const modal = { hidden: false };
    const doc = {
        referrer: opts.referrer || '',
        visibilityState: opts.visibilityState || 'visible',
        getElementById(id) {
            if (id === 'inlinePlayer') return modal;
            if (id === 'inlinePlayerVideo') return video;
            if (id === 'inlinePlayerSwitcher') return { hidden: false, textContent: 'x' };
            return null;
        },
        querySelector(sel) {
            return sel === '.inline-player-card.watch-card' ? card : null;
        },
        body: { style: { overflow: 'hidden' } },
        addEventListener(ev, fn) { (listeners['doc:' + ev] ||= []).push(fn); },
    };
    const win = {
        location: { origin: 'https://bot.example' },
        history: { length: opts.historyLength || 1, back() { calls.push('history.back'); } },
        close() { calls.push('window.close'); },
        addEventListener(ev, fn) { (listeners['win:' + ev] ||= []).push(fn); },
        Telegram: opts.telegram,
    };
    const ctx = {
        window: win,
        document: doc,
        setTimeout(fn, ms) {
            if (ms === 0) { fn(); return 0; }
            const id = nextTimer++;
            timers.push({ id, fn, ms, cleared: false });
            calls.push('setTimeout:' + ms);
            return id;
        },
        clearTimeout(id) {
            const t = timers.find(x => x.id === id);
            if (t) t.cleared = true;
        },
        AbortController: class { abort() {} },
    };
    ctx.globalThis = ctx;
    vm.runInNewContext(playerJs, ctx);
    ctx.inlinePlayerWatch = opts.watch === false ? null : { mid: 1, e: '1', s: 'sig' };
    ctx.closeInlinePlayer();
    return { calls, card, modal, timers, listeners, doc };
}

// 1) Inside real Telegram WebApp (initData non-empty): only Telegram.WebApp.close()
const tgCalls = [];
const s1 = runScenario({
    telegram: { WebApp: { initData: 'user=1&hash=abc', close() { tgCalls.push('tg.close'); } } },
    referrer: 'https://bot.example/dashboard',
    historyLength: 4,
});
assert.deepEqual(tgCalls, ['tg.close']);
assert.ok(!s1.calls.includes('window.close'));
assert.ok(!s1.calls.includes('history.back'));
assert.equal(s1.card.innerHTML, 'ORIGINAL');

// 2) Same-origin navigation outside WebApp: only history.back()
const s2Tg = [];
const s2 = runScenario({
    telegram: { WebApp: { initData: '', close() { s2Tg.push('tg.close'); } } },
    referrer: 'https://bot.example/dashboard',
    historyLength: 2,
});
assert.deepEqual(s2Tg, []);
assert.ok(s2.calls.includes('history.back'));
assert.ok(!s2.calls.includes('window.close'));
assert.equal(s2.card.innerHTML, 'ORIGINAL');

// 3) In-app / external browser: only window.close(), delayed fallback cancels on pagehide, fires if still visible
const s3 = runScenario({
    telegram: { WebApp: { initData: '', close() { throw new Error('must not run'); } } },
    referrer: '',
    historyLength: 1,
});
assert.ok(s3.calls.includes('window.close'));
assert.ok(!s3.calls.includes('history.back'));
assert.equal(s3.card.innerHTML, 'ORIGINAL');
assert.equal(s3.timers.length, 1);
assert.equal(s3.timers[0].cleared, false);
s3.timers[0].fn();
assert.ok(s3.card.innerHTML.includes('Player closed'));

const s4 = runScenario({ telegram: undefined, referrer: '', historyLength: 1 });
s4.listeners['win:pagehide'].forEach(fn => fn());
assert.equal(s4.timers[0].cleared, true);

// 4) Non-watch inline modal branch stays unchanged
const s5 = runScenario({ watch: false, telegram: undefined });
assert.equal(s5.modal.hidden, true);
assert.ok(s5.calls.includes('video.pause'));
"""
        proc = subprocess.run(["node", "-e", node_script, PLAYER_JS], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

        pm_client = SimpleNamespace(send_cached_media=AsyncMock(return_value=SimpleNamespace(id=99)))
        pm_msg = SimpleNamespace(chat=SimpleNamespace(id=5, type=enums.ChatType.PRIVATE), edit_reply_markup=AsyncMock())
        pm_query = SimpleNamespace(data="stream#a", from_user=SimpleNamespace(id=5), message=pm_msg, answer=AsyncMock())
        with patch.object(commands, "get_file_details", AsyncMock(return_value={"_id": "a", "file_name": "Film.mkv", "file_ref": "ref-a"})), \
                patch.object(commands, "db", SimpleNamespace(add_to_delete_queue=AsyncMock())), \
                patch.object(commands, "STREAM_TTL", 10):
            await commands.stream_cb(pm_client, pm_query)
        pm_btn = pm_msg.edit_reply_markup.await_args.args[0].inline_keyboard[0][0]
        self.assertIsNotNone(pm_btn.web_app)
        self.assertIn("/watch/99?", pm_btn.web_app.url)
        self.assertTrue(pm_btn.web_app.url.startswith("https://"))

        grp_status = SimpleNamespace(edit_text=AsyncMock())
        grp_msg = SimpleNamespace(
            chat=SimpleNamespace(id=-10055, type=enums.ChatType.GROUP),
            from_user=SimpleNamespace(id=5),
            command=["link"],
            reply_to_message=SimpleNamespace(
                document=SimpleNamespace(file_id="doc1"),
                copy=AsyncMock(return_value=SimpleNamespace(id=101, media=None)),
            ),
            reply=AsyncMock(return_value=grp_status),
        )
        with \
                patch.object(commands, "db", SimpleNamespace(add_to_delete_queue=AsyncMock())):
            await commands.link_generator(SimpleNamespace(), grp_msg)
        grp_btn = grp_status.edit_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertIsNone(grp_btn.web_app)
        self.assertIn("/watch/101?", grp_btn.url)

        msg = SimpleNamespace(
            id=9901,
            media=SimpleNamespace(value="video"),
            video=SimpleNamespace(file_id="raw_id", file_size=1234, file_name="Fast.mp4", mime_type="video/mp4"),
        )
        decoded = SimpleNamespace(dc_id=2)
        media_info._CACHE.pop(9901, None)
        with patch.object(FileId, "decode", return_value=decoded), \
             patch.object(media_info.temp, "BOT", SimpleNamespace(get_messages=AsyncMock())) as bot:
            primed = media_info.prime_media_info(msg)
            self.assertIsNotNone(primed)
            cached = await media_info.get_media_info(9901)
            self.assertIs(cached, primed)
            bot.get_messages.assert_not_awaited()
        media_info._CACHE.pop(9901, None)


if __name__ == "__main__":
    unittest.main()
