import asyncio
import html
import io
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

for key, value in {
    "API_ID": "1", "API_HASH": "test", "BOT_TOKEN": "1:test", "ADMINS": "1",
    "LOG_CHANNEL": "-1001", "BIN_CHANNEL": "-1002",
    "DATABASE_URL": "mongodb://localhost:27017", "URL": "https://example.com",
}.items():
    os.environ.setdefault(key, value)

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer
from bson import ObjectId
from mongomock_motor import AsyncMongoMockClient
from database import ia_filterdb as db
from web import actor_routes as actor
from web import post_routes as post
from web import search_api as api
from web import stream_routes as stream
from web.post_editor import post_image_src
from web.web_assets import build_page


class FakeBot:
    def __init__(self):
        self.send_cached_media = AsyncMock(return_value=SimpleNamespace(id=123))
        self.send_photo = AsyncMock(return_value=SimpleNamespace(photo=SimpleNamespace(file_id="same-photo")))
        self.download_media = AsyncMock(return_value=io.BytesIO(b"image-bytes"))


class EditorPlayerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mongo = AsyncMongoMockClient()
        store = self.mongo["editor_test"]
        self.cols = {n: store[n.capitalize()] for n in ("primary", "cloud", "archive")}
        self.groups, self.actors, self.posts = store.QualityGroups, store.Actors, store.Posts
        self.bot = FakeBot()
        patches = [
            patch.object(db, "primary", self.cols["primary"]), patch.object(db, "cloud", self.cols["cloud"]),
            patch.object(db, "archive", self.cols["archive"]), patch.object(db, "groups", self.groups),
            patch.object(db, "FILE_COLLECTIONS", dict(self.cols)),
            patch.object(db, "actors", self.actors), patch.object(api, "groups", self.groups),
            patch.object(api, "FILE_COLLECTIONS", self.cols),
            patch.object(api, "COLLECTIONS", {**self.cols, "actors": self.actors}),
            patch.object(api, "get_user_role", AsyncMock(return_value=("admin", 1))),
            patch.object(actor, "actors", self.actors), patch.object(post, "posts_col", self.posts),
            patch.object(actor, "get_auth", AsyncMock(return_value=("admin", 1))),
            patch.object(post, "get_auth", AsyncMock(return_value=("admin", 1))),
            patch.object(api.temp, "BOT", self.bot),
            patch.object(api.db, "add_to_delete_queue", AsyncMock()),
            patch.object(api.db, "track_video_play", AsyncMock()),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        api.thumb_cache.clear()
        api._invalidate_search_caches()
        app = web.Application()
        app.add_routes(api.search_routes)
        app.add_routes(actor.actor_routes)
        app.add_routes(post.post_routes)
        app.add_routes(stream.routes)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.mongo.close()

    async def test_file_edits_and_thumbnail_do_not_clear_resolution_failure(self):
        marker = db.RESOLUTION_FAILURE_FIELD
        await self.cols['primary'].insert_one({'_id': 'failed', 'file_name': 'Old', 'caption': 'Old tag',
                                               'file_ref': 'ref', marker: True})
        response = await self.client.post('/api/edit_name', json={
            'file_id': 'failed', 'collection': 'primary', 'target_collection': 'primary',
            'new_name': 'New name', 'add_caption': 'New caption', 'quality_override': '4K'})
        self.assertEqual(response.status, 200, await response.text())
        form = FormData()
        form.add_field('file_id', 'failed')
        form.add_field('collection', 'primary')
        form.add_field('image', b'poster', filename='poster.jpg', content_type='image/jpeg')
        with patch.object(api, 'MEDIA_STORAGE_CHANNEL', -1003):
            response = await self.client.post('/api/upload_thumb', data=form)
        self.assertEqual(response.status, 200, await response.text())
        doc = await self.cols['primary'].find_one({'_id': 'failed'})
        self.assertEqual((doc['file_name'], doc['caption'], doc['quality_override']), ('New name', 'New caption', '4K'))
        self.assertEqual(doc['thumb_url'], 'TG_ID:same-photo')
        self.assertIs(doc[marker], True)
        self.assertNotIn('resolution_probe_v', doc.get('meta', {}))

    async def test_post_group_import_orders_series_and_preserves_custom_labels(self):
        await self.groups.insert_one({'_id': '23', 'name': 'Example Series', 'group_type': 'series',
            'file_ids': ['e2', 'e1', 'missing'], 'episode_order': ['e1', 'e2', 'missing'],
            'episode_labels': [{'id': 'e1', 'label': 'First episode'}], 'thumb_url': 'TG_ID:cover123'})
        await self.cols['archive'].insert_many([
            {'_id': 'e1', 'file_name': 'Example S01E01 720p.mp4', 'meta': {'w': 1280, 'h': 720}},
            {'_id': 'e2', 'file_name': 'Example S01E02 1080p.mp4', 'meta': {'w': 1920, 'h': 1080}},
        ])
        response = await self.client.get('/api/post/group?id=23')
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertEqual((data['group']['name'], data['group']['type'], data['group']['cover']), ('Example Series', 'series', 'TG_ID:cover123'))
        self.assertEqual(data['missing'], 1)
        self.assertEqual([(v['file_id'], v['heading'], v['label']) for v in data['videos']],
                         [('e1', 'First episode', '720p'), ('e2', 'S01E02', '1080p')])
        self.assertEqual(response.headers['Cache-Control'], 'no-store')

    async def test_post_group_series_variants_same_episode_keep_same_heading(self):
        await self.groups.insert_one({'_id': '28', 'name': 'Series', 'group_type': 'series',
            'file_ids': ['one-high', 'one-low', 'two'], 'episode_order': ['one-low', 'one-high', 'two']})
        await self.cols['primary'].insert_many([
            {'_id': 'one-low', 'file_name': 'Series S01E01 720p', 'meta': {'w': 1280, 'h': 720}},
            {'_id': 'one-high', 'file_name': 'Series S01E01 1080p', 'meta': {'w': 1920, 'h': 1080}},
            {'_id': 'two', 'file_name': 'Series S01E02 720p', 'meta': {'w': 1280, 'h': 720}},
        ])
        data = await (await self.client.get('/api/post/group?id=28')).json()
        self.assertEqual([(v['heading'], v['label']) for v in data['videos']],
                         [('S01E01', '720p'), ('S01E01', '1080p'), ('S01E02', '720p')])

    async def test_post_group_uses_saved_member_cover_when_no_custom_cover(self):
        await self.groups.insert_one({'_id': '29', 'name': 'Cover', 'group_type': 'quality',
                                      'file_ids': ['a'], 'thumb_fid': 'a'})
        await self.cols['primary'].insert_one({'_id': 'a', 'file_name': 'Cover 720p', 'thumb_url': 'TG_ID:poster'})
        data = await (await self.client.get('/api/post/group?id=29')).json()
        self.assertEqual(data['group']['cover'], 'TG_ID:poster')

    async def test_bulk_quality_post_uses_highest_quality_thumbnail_from_real_source(self):
        await self.groups.insert_one({'_id': '88', 'name': 'Film', 'group_type': 'quality',
                                      'file_ids': ['low', 'high', 'unknown']})
        await self.cols['primary'].insert_one({'_id': 'low', 'file_name': 'Film 480p', 'meta': {'w': 854, 'h': 480}})
        await self.cols['cloud'].insert_one({'_id': 'high', 'file_name': 'Film 1080p', 'meta': {'w': 1920, 'h': 1080}, 'thumb_revision': 'rev'})
        await self.cols['archive'].insert_one({'_id': 'unknown', 'file_name': 'Film unknown'})
        listing = await (await self.client.get('/api/post/bulk/groups')).json()
        item = {'id': '88', 'title': 'Film', 'signature': listing['groups'][0]['signature']}
        reply = await (await self.client.post('/api/post/bulk/publish', json={'groups': [item]})).json()
        saved = await self.posts.find_one({'_id': ObjectId(reply['results'][0]['post_id'])})
        cover = urlsplit(saved['cover_image'])
        self.assertEqual(cover.path, '/api/thumb')
        self.assertEqual(parse_qs(cover.query), {'file_id': ['high'], 'col': ['cloud'], 'v': ['rev']})
        page = await self.client.get('/post/' + str(saved['_id']))
        self.assertIn('file_id=high&amp;col=cloud', await page.text())
        with patch.object(api, '_wait_for_telegram', AsyncMock(return_value=self.bot)), \
             patch.object(api, '_get_or_fetch_thumb', AsyncMock(return_value=b'cover')) as fetch:
            response = await self.client.get(saved['cover_image'])
            self.assertEqual(await response.read(), b'cover')
            self.assertEqual(fetch.await_args.args[0], 'high')
            self.assertEqual(fetch.await_args.kwargs['col_name'], 'cloud')

    async def test_selected_group_cover_respects_collection_instead_of_master(self):
        master = self.mongo.editor_test.Master
        cols = {**self.cols, 'master': master}
        await self.groups.insert_one({'_id': '89', 'name': 'Series', 'group_type': 'series',
                                      'file_ids': ['one'], 'thumb_fid': 'one', 'thumb_col': 'cloud'})
        await master.insert_one({'_id': 'one', 'file_name': 'Episode 1', 'thumb_url': 'TG_ID:master'})
        await self.cols['cloud'].insert_one({'_id': 'one', 'file_name': 'Episode 1', 'thumb_url': 'TG_ID:chosen'})
        with patch.object(api, 'FILE_COLLECTIONS', cols):
            response = await self.client.get('/api/post/group?id=89')
        self.assertEqual((await response.json())['group']['cover'], 'TG_ID:chosen')

    async def test_group_series_uses_first_episode_thumb_and_known_no_thumb_skips(self):
        await self.groups.insert_one({'_id': '90', 'name': 'Series', 'group_type': 'series',
                                      'file_ids': ['e2', 'e1'], 'episode_order': ['e1', 'e2']})
        await self.cols['primary'].insert_many([
            {'_id': 'e1', 'file_name': 'Episode 1', 'thumb_url': 'NO_THUMB'},
            {'_id': 'e2', 'file_name': 'Episode 2', 'thumb_url': 'TG_ID:episode2'},
        ])
        response = await self.client.get('/api/post/group?id=90')
        self.assertEqual((await response.json())['group']['cover'], 'TG_ID:episode2')

    async def test_post_group_import_quality_and_unidentified_episode(self):
        await self.groups.insert_many([
            {'_id': '24', 'name': 'A movie', 'group_type': 'quality', 'file_ids': ['high', 'low']},
            {'_id': '25', 'name': 'A series', 'group_type': 'series', 'file_ids': ['mystery']},
        ])
        await self.cols['primary'].insert_many([
            {'_id': 'high', 'file_name': 'A movie 1080p mp4', 'meta': {'w': 1920, 'h': 1080}},
            {'_id': 'low', 'file_name': 'A movie 480p mp4', 'meta': {'w': 854, 'h': 480}, 'quality_override': 'Special'},
            {'_id': 'mystery', 'file_name': 'Special interview.mp4'},
        ])
        quality = await (await self.client.get('/api/post/group?id=24')).json()
        self.assertEqual([(v['file_id'], v['heading'], v['label']) for v in quality['videos']],
                         [('low', 'Download Links', 'Special'), ('high', 'Download Links', '1080p')])
        series = await (await self.client.get('/api/post/group?id=25')).json()
        self.assertEqual(series['videos'][0]['heading'], 'Special interview.mp4')
        self.assertEqual(series['videos'][0]['label'], 'Play')

    async def test_post_group_import_validates_and_is_admin_only(self):
        self.assertEqual((await self.client.get('/api/post/group?id=no')).status, 400)
        self.assertEqual((await self.client.get('/api/post/group?id=99')).status, 404)
        await self.groups.insert_one({'_id': '2', 'file_ids': [str(n) for n in range(1001)]})
        self.assertEqual((await self.client.get('/api/post/group?id=2')).status, 400)
        with patch.object(post, 'get_auth', AsyncMock(return_value=('user', 2))):
            self.assertEqual((await self.client.get('/api/post/group?id=2')).status, 403)

    async def test_post_group_import_database_failure_is_not_a_partial_success(self):
        await self.groups.insert_one({'_id': '26', 'name': 'Test', 'file_ids': ['one']})
        with patch.object(self.cols['primary'], 'find', side_effect=RuntimeError('offline')), \
             self.assertLogs('web.search_api', level='ERROR'):
            resp = await self.client.get('/api/post/group?id=26')
        self.assertEqual(resp.status, 503)
        self.assertNotIn('videos', await resp.json())

    async def test_post_group_snapshot_saves_and_renders_playable_buttons(self):
        await self.groups.insert_one({'_id': '27', 'name': 'Film', 'group_type': 'quality', 'file_ids': ['a', 'b']})
        await self.cols['primary'].insert_many([
            {'_id': 'a', 'file_name': 'Film 720p', 'meta': {'w': 1280, 'h': 720}},
            {'_id': 'b', 'file_name': 'Film 1080p', 'meta': {'w': 1920, 'h': 1080}},
        ])
        data = await (await self.client.get('/api/post/group?id=27')).json()
        form = FormData()
        for key, value in [('title', 'Film'), ('description', 'About this film'), ('category', 'Movies')]:
            form.add_field(key, value)
        for v in data['videos']:
            for key, value in [('video_id', v['file_id']), ('video_heading', v['heading']), ('video_name', v['label'])]:
                form.add_field(key, value)
        # Multipart is mandatory even without uploaded artwork.
        form.add_field('unused', b'1', filename='unused.txt')
        response = await self.client.post('/api/post/publish', data=form, headers={'Accept': 'application/json'})
        self.assertEqual(response.status, 200)
        saved = await self.posts.find_one({'title': 'Film'})
        self.assertEqual([v['custom_name'] for v in saved['videos']], ['720p', '1080p'])
        await self.groups.delete_one({'_id': '27'})
        page = await self.client.get('/post/' + str(saved['_id']))
        html_body = await page.text()
        self.assertIn('data-fid="a"', html_body)
        self.assertIn('data-fid="b"', html_body)
        self.assertIn('▶ 1080p', html_body)

    async def _bulk_fixture(self, group_id='31', missing=False):
        group = {'_id': group_id, 'name': 'Bulk Series', 'group_type': 'series',
                 'file_ids': ['bulk-e1', 'bulk-e2'], 'episode_order': ['bulk-e1', 'bulk-e2']}
        await self.groups.insert_one(group)
        docs = [{'_id': 'bulk-e1', 'file_name': 'Series S01E01 720p', 'meta': {'w': 1280, 'h': 720}}]
        if not missing:
            docs.append({'_id': 'bulk-e2', 'file_name': 'Series S01E02 1080p', 'meta': {'w': 1920, 'h': 1080}})
        await self.cols['primary'].insert_many(docs)
        response = await self.client.get('/api/post/bulk/groups')
        data = await response.json()
        info = next(g for g in data['groups'] if g['id'] == group_id)
        item = {'id': group_id, 'title': 'Reviewed title', 'category': 'Web Series',
                'description': 'Reviewed description', 'signature': info['signature']}
        return item

    async def test_bulk_groups_are_paginated_and_read_only(self):
        await self.groups.insert_many([{'_id': f'{i:03}', 'name': f'Group {i}', 'file_ids': ['a','b']}
                                       for i in range(101)])
        ids, cursor = [], ''
        while True:
            r = await self.client.get('/api/post/bulk/groups', params={'after': cursor})
            self.assertEqual(r.status, 200)
            data = await r.json()
            ids.extend(g['id'] for g in data['groups'])
            cursor = data['next']
            if not cursor: break
        self.assertEqual(len(ids), 101)
        self.assertEqual(len(set(ids)), 101)
        self.assertEqual(await self.posts.count_documents({}), 0)
        self.assertEqual((await self.client.get('/api/post/bulk/groups?after=wrong')).status, 400)

    async def test_bulk_large_library_pagination_batches_and_retries(self):
        groups, docs = [], []
        for i in range(73):
            gid = f'{i + 1:03}'
            fid = f'video-{i}'
            groups.append({'_id': gid, 'name': f'Group {i}', 'group_type': 'quality', 'file_ids': [fid]})
            docs.append({'_id': fid, 'file_name': f'Movie {i} 720p', 'thumb_url': 'NO_THUMB'})
        await self.groups.insert_many(groups)
        await self.cols['primary'].insert_many(docs)
        rows, cursor = [], ''
        while True:
            response = await self.client.get('/api/post/bulk/groups', params={'after': cursor})
            data = await response.json()
            rows.extend(data['groups'])
            cursor = data['next']
            if not cursor:
                break
        self.assertEqual(len(rows), 73)
        items = [{'id': row['id'], 'title': row['name'], 'signature': row['signature']} for row in rows]
        for start in range(0, len(items), 25):
            result = await self.client.post('/api/post/bulk/publish', json={'groups': items[start:start+25]})
            self.assertTrue(all(x['status'] == 'created' for x in (await result.json())['results']))
        self.assertEqual(await self.posts.count_documents({}), 73)
        retry = await self.client.post('/api/post/bulk/publish', json={'groups': items[:25]})
        self.assertTrue(all(x['status'] == 'exists' for x in (await retry.json())['results']))
        self.assertEqual(await self.posts.count_documents({}), 73)

    async def test_bulk_requires_auth_and_valid_identity_before_any_write(self):
        item = await self._bulk_fixture()
        with patch.object(post, 'get_auth', AsyncMock(return_value=('user', 5))):
            self.assertEqual((await self.client.get('/api/post/bulk/groups')).status, 403)
            self.assertEqual((await self.client.post('/api/post/bulk/publish', json={'groups': [item]})).status, 403)
            self.assertEqual((await self.client.get('/admin/bulk_posts', allow_redirects=False)).status, 302)
        for replacement in ({'title': ' '}, {'signature': 'bad'}, {'description': None}, {'category': None}):
            bad = dict(item, **replacement)
            result = await self.client.post('/api/post/bulk/publish', json={'groups': [bad]})
            self.assertEqual(result.status, 400)
        self.assertEqual(await self.posts.count_documents({}), 0)

    async def test_bulk_publish_creates_group_snapshot_and_retry_is_idempotent(self):
        item = await self._bulk_fixture()
        r = await self.client.post('/api/post/bulk/publish', json={'groups': [item]})
        self.assertEqual(r.status, 200)
        result = (await r.json())['results'][0]
        self.assertEqual(result['status'], 'created')
        doc = await self.posts.find_one({'_id': ObjectId(result['post_id'])})
        self.assertEqual((doc['title'], doc['description'], doc['category'], doc['source_group_id']),
                         ('Reviewed title', 'Reviewed description', 'Web Series', '31'))
        self.assertEqual([(v['heading'], v['custom_name']) for v in doc['videos']], [('S01E01', '720p'), ('S01E02', '1080p')])
        again = await self.client.post('/api/post/bulk/publish', json={'groups': [item]})
        self.assertEqual((await again.json())['results'][0]['status'], 'exists')
        self.assertEqual(await self.posts.count_documents({}), 1)
        listing = await (await self.client.get('/api/post/bulk/groups')).json()
        self.assertTrue(listing['groups'][0]['published'])
        page = await self.client.get('/post/' + result['post_id'])
        self.assertIn('data-fid="bulk-e1"', await page.text())

    async def test_bulk_posts_without_optional_details_can_be_edited_later(self):
        item = await self._bulk_fixture()
        del item['category'], item['description']
        response = await self.client.post('/api/post/bulk/publish', json={'groups': [item]})
        result = (await response.json())['results'][0]
        self.assertEqual(result['status'], 'created')
        pid = ObjectId(result['post_id'])
        saved = await self.posts.find_one({'_id': pid})
        self.assertEqual((saved['category'], saved['description']), ('', ''))
        page = await self.client.get('/post/' + str(pid))
        self.assertIn('data-fid="bulk-e1"', await page.text())
        editor = await self.client.get('/admin/edit_post/' + str(pid))
        html_body = await editor.text()
        self.assertIn('<option value="" selected>Not set</option>', html_body)
        self.assertNotIn('placeholder="Write a short description..." required', html_body)

        async def update(category, description):
            form = FormData()
            for key, value in [('post_id', str(pid)), ('title', 'Reviewed title'),
                               ('description', description), ('category', category)]:
                form.add_field(key, value)
            for video in saved['videos']:
                for key, value in [('video_id', video['file_id']), ('video_heading', video['heading']),
                                   ('video_name', video['custom_name'])]:
                    form.add_field(key, value)
            form.add_field('unused', b'x', filename='unused.txt')
            return await self.client.post('/api/post/update', data=form, headers={'Accept': 'application/json'})

        self.assertEqual((await update('', 'Added description')).status, 200)
        doc = await self.posts.find_one({'_id': pid})
        self.assertEqual((doc['category'], doc['description']), ('', 'Added description'))
        self.assertEqual((await update('Web Series', 'Added description')).status, 200)
        doc = await self.posts.find_one({'_id': pid})
        self.assertEqual((doc['category'], doc['description']), ('Web Series', 'Added description'))
        self.assertEqual(doc['source_group_id'], '31')
        again = await self.client.post('/api/post/bulk/publish', json={'groups': [item]})
        self.assertEqual((await again.json())['results'][0]['status'], 'exists')
        self.assertEqual((await self.posts.find_one({'_id': pid}))['category'], 'Web Series')

    async def test_normal_post_still_requires_description_when_updating(self):
        pid = ObjectId()
        await self.posts.insert_one({'_id': pid, 'title': 'Original', 'description': 'Kept', 'category': 'Movies'})
        form = FormData()
        for key, value in [('post_id', str(pid)), ('title', 'Original'), ('description', ''), ('category', 'Movies')]:
            form.add_field(key, value)
        form.add_field('unused', b'x', filename='unused.txt')
        response = await self.client.post('/api/post/update', data=form, headers={'Accept': 'application/json'})
        self.assertEqual(response.status, 400)
        self.assertEqual((await self.posts.find_one({'_id': pid}))['description'], 'Kept')

    async def test_bulk_accepts_blank_or_supplied_details_but_rejects_invalid_types(self):
        item = await self._bulk_fixture()
        for value in (None, [], {}):
            for field in ('category', 'description'):
                response = await self.client.post('/api/post/bulk/publish', json={'groups': [dict(item, **{field: value})]})
                self.assertEqual(response.status, 400)
        self.assertEqual(await self.posts.count_documents({}), 0)
        response = await self.client.post('/api/post/bulk/publish', json={'groups': [dict(item, category='', description='')]})
        self.assertEqual((await response.json())['results'][0]['status'], 'created')

    async def test_bulk_simultaneous_requests_do_not_duplicate(self):
        item = await self._bulk_fixture()
        calls = [self.client.post('/api/post/bulk/publish', json={'groups': [item]}) for _ in range(2)]
        replies = await asyncio.gather(*calls)
        statuses = [(await r.json())['results'][0]['status'] for r in replies]
        self.assertEqual(sorted(statuses), ['created', 'exists'])
        self.assertEqual(await self.posts.count_documents({}), 1)

    async def test_bulk_skips_missing_files_and_changed_groups(self):
        item = await self._bulk_fixture(missing=True)
        r = await self.client.post('/api/post/bulk/publish', json={'groups': [item]})
        result = (await r.json())['results'][0]
        self.assertEqual(result['status'], 'error')
        self.assertIn('missing files', result['error'])
        self.assertEqual(await self.posts.count_documents({}), 0)
        await self.groups.update_one({'_id': '31'}, {'$set': {'name': 'Changed'}})
        r = await self.client.post('/api/post/bulk/publish', json={'groups': [item]})
        self.assertIn('changed', (await r.json())['results'][0]['error'])
        self.assertEqual(await self.posts.count_documents({}), 0)

    async def test_bulk_partial_failure_does_not_hide_success(self):
        good = await self._bulk_fixture()
        await self.groups.insert_one({'_id': '32', 'name': 'Empty', 'file_ids': []})
        listing = await (await self.client.get('/api/post/bulk/groups')).json()
        sig = next(g['signature'] for g in listing['groups'] if g['id'] == '32')
        bad = dict(good, id='32', signature=sig)
        r = await self.client.post('/api/post/bulk/publish', json={'groups': [good, bad]})
        results = (await r.json())['results']
        self.assertEqual([x['status'] for x in results], ['created', 'error'])
        self.assertEqual(await self.posts.count_documents({}), 1)

    async def test_bulk_does_not_publish_if_group_changes_during_snapshot(self):
        item = await self._bulk_fixture()
        original = post._post_group_snapshot
        async def change_group(group):
            snapshot = await original(group)
            await self.groups.update_one({'_id': group['_id']}, {'$set': {'name': 'Changed during load'}})
            return snapshot
        with patch.object(post, '_post_group_snapshot', side_effect=change_group):
            response = await self.client.post('/api/post/bulk/publish', json={'groups': [item]})
        result = (await response.json())['results'][0]
        self.assertEqual(result['status'], 'error')
        self.assertIn('changed', result['error'])
        self.assertEqual(await self.posts.count_documents({}), 0)

    async def test_bulk_race_duplicate_key_is_reported_as_already_published(self):
        from pymongo.errors import DuplicateKeyError
        item = await self._bulk_fixture()
        original_insert = self.posts.insert_one
        async def concurrent_insert(doc):
            await original_insert(doc)
            raise DuplicateKeyError('simulated concurrent insert')
        with patch.object(self.posts, 'insert_one', side_effect=concurrent_insert):
            response = await self.client.post('/api/post/bulk/publish', json={'groups': [item]})
        self.assertEqual((await response.json())['results'][0]['status'], 'exists')
        self.assertEqual(await self.posts.count_documents({}), 1)

    async def test_bulk_rejects_invalid_batch_without_writing_any_posts(self):
        item = await self._bulk_fixture()
        cases = [[], [item]*26, [item, item], [dict(item, category='unknown')],
                 [dict(item, title='x'*251)], [dict(item, description='x'*4001)]]
        for groups in cases:
            response = await self.client.post('/api/post/bulk/publish', json={'groups': groups})
            self.assertEqual(response.status, 400)
        self.assertEqual(await self.posts.count_documents({}), 0)

    async def test_bulk_existing_unrelated_post_id_is_never_overwritten(self):
        item = await self._bulk_fixture()
        await self.posts.insert_one({'_id': post._group_post_id(item['id']), 'title': 'Existing unrelated'})
        listing = await (await self.client.get('/api/post/bulk/groups')).json()
        self.assertTrue(listing['groups'][0]['conflict'])
        r = await self.client.post('/api/post/bulk/publish', json={'groups': [item]})
        self.assertIn('conflict', (await r.json())['results'][0]['error'])
        self.assertEqual((await self.posts.find_one({}))['title'], 'Existing unrelated')

    async def test_selected_reference_tunnel_does_not_reresolve_another_collection(self):
        with patch.object(api, 'get_files_by_ids', AsyncMock(return_value=[{'file_ref': 'wrong-ref'}])) as lookup:
            url = await api._tunnel_stream('selected-ref', 'inline', resolve=False)
        lookup.assert_not_awaited()
        self.bot.send_cached_media.assert_awaited_once_with(chat_id=api.BIN_CHANNEL, file_id='selected-ref')
        self.assertEqual(urlsplit(url).path, '/download/123')
        self.assertEqual(parse_qs(urlsplit(url).query).get('inline'), ['1'])
        api.db.track_video_play.assert_awaited_once()
        api.db.add_to_delete_queue.assert_awaited_once()

    async def test_inline_setup_signed_ranges_and_normal_download(self):
        await self.cols["primary"].insert_one({"_id": "stored-id", "file_ref": "telegram-ref", "file_name": "movie.mp4"})
        response = await self.client.post('/setup_stream', json={"file_id": "stored-id", "mode": "inline"})
        self.assertEqual(response.status, 200)
        url = (await response.json())["url"]
        self.assertEqual(urlsplit(url).path, '/download/123')
        self.assertEqual(parse_qs(urlsplit(url).query).get('inline'), ['1'])
        self.bot.send_cached_media.assert_awaited_once_with(chat_id=api.BIN_CHANNEL, file_id='telegram-ref')
        api.db.track_video_play.assert_awaited_once()
        info = SimpleNamespace(file_size=1000, file_name='movie.mp4', mime_type='application/octet-stream', is_video=False)
        with patch.object(stream, 'get_media_info', AsyncMock(return_value=info)):
            r = await self.client.head(url, headers={'Range': 'bytes=10-19'})
            self.assertEqual(r.status, 206)
            self.assertEqual(r.headers['Content-Type'], 'video/mp4')
            self.assertTrue(r.headers['Content-Disposition'].startswith('inline;'))
            self.assertEqual(r.headers['Content-Range'], 'bytes 10-19/1000')
            self.assertEqual(r.headers['X-Content-Type-Options'], 'nosniff')
            r = await self.client.head(url.replace('&inline=1', ''))
            self.assertEqual(r.status, 200)
            self.assertTrue(r.headers['Content-Disposition'].startswith('attachment;'))
            info.mime_type = 'text/html'
            r = await self.client.head(url)
            self.assertTrue(r.headers['Content-Disposition'].startswith('attachment;'))
        invalid = await self.client.head('/download/123?e=0&s=bad&inline=1')
        self.assertEqual(invalid.status, 403)

    async def test_setup_still_requires_access(self):
        with patch.object(api, 'get_user_role', AsyncMock(return_value=(None, None))):
            response = await self.client.post('/setup_stream', json={'file_id': 'x', 'mode': 'inline'})
        self.assertEqual(response.status, 403)
        self.bot.send_cached_media.assert_not_awaited()

    async def test_upload_revisions_update_file_and_selected_group_cover(self):
        await self.cols['primary'].insert_one({'_id': 'f1', 'file_name': 'Film', 'thumb_url': 'TG_ID:same-photo'})
        await self.groups.insert_one({'_id': '5', 'file_ids': ['f1'], 'thumb_fid': 'f1', 'thumb_col': 'primary'})
        revisions = []
        for _ in range(2):
            fd = FormData()
            fd.add_field('file_id', 'f1')
            fd.add_field('collection', 'primary')
            fd.add_field('image', b'jpeg', filename='poster.jpg', content_type='image/jpeg')
            response = await self.client.post('/api/upload_thumb', data=fd)
            self.assertEqual(response.status, 200)
            data = await response.json()
            revisions.append(data['thumb_revision'])
            file_doc = await self.cols['primary'].find_one({'_id': 'f1'})
            group_doc = await self.groups.find_one({'_id': '5'})
            self.assertEqual(group_doc['thumb_revision'], file_doc['thumb_revision'])
            file_doc['source_col'] = 'primary'
            self.assertIn('v=' + data['thumb_revision'], api._build_results_list([file_doc], 'tg')[0]['tg_thumb'])
        self.assertNotEqual(revisions[0], revisions[1])

    async def test_upload_thumb_syncs_every_collection_copy_and_any_group_cover(self):
        store_cols = dict(self.cols)
        master = self.mongo["editor_test"]["Master"]
        store_cols["master"] = master
        for col in store_cols.values():
            await col.insert_one({'_id': 'f1', 'file_name': 'Film'})
        await self.groups.insert_one({'_id': '5', 'file_ids': ['f1'], 'thumb_fid': 'f1', 'thumb_col': 'master'})
        fd = FormData()
        fd.add_field('file_id', 'f1')
        fd.add_field('collection', 'primary')
        fd.add_field('image', b'jpeg', filename='poster.jpg', content_type='image/jpeg')
        with patch.object(api, 'FILE_COLLECTIONS', store_cols), \
                patch.object(db, 'FILE_COLLECTIONS', store_cols):
            response = await self.client.post('/api/upload_thumb', data=fd)
        self.assertEqual(response.status, 200)
        revision = (await response.json())['thumb_revision']
        for key, col in store_cols.items():
            doc = await col.find_one({'_id': 'f1'})
            self.assertEqual(doc.get('thumb_url'), 'TG_ID:same-photo', key)
            self.assertEqual(doc.get('thumb_revision'), revision, key)
            self.assertIs(doc.get('is_thumb_permanent'), True, key)
            self.assertIs(doc.get('thumb_admin_set'), True, key)
            self.assertEqual(doc.get('thumb_source'), 'web', key)
        group = await self.groups.find_one({'_id': '5'})
        self.assertEqual(group['thumb_revision'], revision)

    async def test_admin_thumbnail_reports_partial_when_copy_sync_fails(self):
        await self.cols['primary'].insert_one({'_id': 'f1', 'file_name': 'Film'})
        await self.cols['cloud'].insert_one({'_id': 'f1', 'file_name': 'Film'})
        fd = FormData()
        fd.add_field('file_id', 'f1')
        fd.add_field('collection', 'primary')
        fd.add_field('image', b'jpeg', filename='poster.jpg', content_type='image/jpeg')
        api.thumb_cache['primary:f1'] = b'old'
        with patch.object(self.cols['cloud'], 'update_one', AsyncMock(side_effect=RuntimeError('offline'))):
            response = await self.client.post('/api/upload_thumb', data=fd)
        self.assertEqual(response.status, 500)
        self.assertTrue((await response.json())['partial'])
        self.assertIs((await self.cols['primary'].find_one({'_id': 'f1'}))['thumb_admin_set'], True)
        self.assertNotIn('primary:f1', api.thumb_cache)

    async def test_direct_permanent_delete_only_selected_copy_preserves_bin(self):
        store_cols = dict(self.cols)
        master = self.mongo['editor_test']['Master']
        store_cols['master'] = master
        recycle = self.mongo['editor_test']['RecycleBin']
        for key, col in store_cols.items():
            await col.insert_one({'_id': 'direct', 'file_name': 'Current ' + key,
                                  **({'sources': ['primary', 'cloud']} if key == 'master' else {})})
        old = {'_id': 'old-entry', 'source_col': 'primary', 'file_id': 'direct',
               'original': {'_id': 'direct', 'file_name': 'Old'}}
        await recycle.insert_one(old)
        await self.groups.insert_one({'_id': 'g', 'file_ids': ['direct', 'other'],
                                      'thumb_fid': 'direct', 'thumb_col': 'primary'})
        with patch.object(api, 'FILE_COLLECTIONS', store_cols), \
             patch.object(db, 'FILE_COLLECTIONS', store_cols), \
             patch.object(db, 'recycle_bin', recycle), \
             patch.object(db, '_send_permanent_delete_backup', AsyncMock()) as backup:
            response = await self.client.post('/api/delete', json={
                'file_id': 'direct', 'scope': 'primary', 'permanent': True})
        self.assertEqual(response.status, 200)
        self.assertTrue((await response.json())['success'])
        self.assertIsNone(await store_cols['primary'].find_one({'_id': 'direct'}))
        self.assertIsNotNone(await store_cols['cloud'].find_one({'_id': 'direct'}))
        self.assertIsNotNone(await store_cols['archive'].find_one({'_id': 'direct'}))
        self.assertEqual((await master.find_one({'_id': 'direct'}))['sources'], ['cloud'])
        self.assertEqual(await recycle.find_one({'_id': 'old-entry'}), old)
        self.assertIn('direct', (await self.groups.find_one({'_id': 'g'}))['file_ids'])
        backup.assert_awaited_once()
        self.assertEqual(backup.await_args.args[0]['file_name'], 'Current primary')
        self.bot.send_cached_media.assert_not_awaited()

    async def test_direct_permanent_delete_rejects_unsafe_scopes_and_non_admin(self):
        await self.cols['primary'].insert_one({'_id': 'direct', 'file_name': 'Current'})
        for scope, permanent in [('all', True), ('master', True), ('actors', True), ('primary', 'true')]:
            response = await self.client.post('/api/delete', json={
                'file_id': 'direct', 'scope': scope, 'permanent': permanent})
            self.assertEqual(response.status, 400)
        response = await self.client.post('/api/delete', json={'file_id': 'direct', 'permanent': True})
        self.assertEqual(response.status, 400)
        with patch.object(api, 'get_user_role', AsyncMock(return_value=('user', 2))):
            response = await self.client.post('/api/delete', json={
                'file_id': 'direct', 'scope': 'primary', 'permanent': True})
            self.assertEqual(response.status, 403)
        self.assertIsNotNone(await self.cols['primary'].find_one({'_id': 'direct'}))

    async def test_permanent_delete_last_copy_removes_derived_group_reference(self):
        await self.cols['primary'].insert_one({'_id': 'direct', 'file_name': 'Current'})
        await self.cols['cloud'].insert_one({'_id': 'other', 'file_name': 'Other'})
        await self.groups.insert_one({'_id': 'g', 'file_ids': ['direct', 'other', 'third']})
        response = await self.client.post('/api/delete', json={
            'file_id': 'direct', 'scope': 'primary', 'permanent': True})
        self.assertEqual(response.status, 200)
        self.assertNotIn('direct', (await self.groups.find_one({'_id': 'g'}))['file_ids'])

    async def test_permanent_delete_refuses_concurrently_changed_document(self):
        col = self.cols['primary']
        await col.insert_one({'_id': 'direct', 'file_name': 'Original'})
        actual_delete = col.delete_one
        async def concurrent_edit(query):
            await col.update_one({'_id': 'direct'}, {'$set': {'file_name': 'Edited'}})
            return await actual_delete(query)
        with patch.object(col, 'delete_one', side_effect=concurrent_edit):
            self.assertFalse(await db.permanently_delete_source_file('direct', 'primary'))
        self.assertEqual((await col.find_one({'_id': 'direct'}))['file_name'], 'Edited')

    async def test_permanent_delete_partial_failure_is_reported(self):
        with patch.object(api, 'permanently_delete_source_file', AsyncMock(return_value=False)), \
             patch.object(api, '_invalidate_search_caches') as invalidate:
            response = await self.client.post('/api/delete', json={
                'file_id': 'direct', 'scope': 'primary', 'permanent': True})
        self.assertEqual(response.status, 409)
        self.assertIn('may already be deleted', (await response.json())['error'])
        invalidate.assert_called()

    async def test_api_delete_scope_pickers_master_hide_and_all(self):
        store_cols = dict(self.cols)
        master = self.mongo["editor_test"]["Master"]
        store_cols["master"] = master
        recycle = self.mongo["editor_test"]["RecycleBin"]
        for fid in ("f1", "f2", "f3"):
            for col in store_cols.values():
                await col.insert_one({'_id': fid, 'file_name': 'Film ' + fid})
        await self.groups.insert_one({'_id': '5', 'file_ids': ['f1'], 'thumb_fid': 'f1', 'thumb_col': 'primary'})
        with patch.object(api, 'FILE_COLLECTIONS', store_cols), \
                patch.object(db, 'FILE_COLLECTIONS', store_cols), \
                patch.object(db, 'COLLECTIONS', {**store_cols, 'actors': self.actors}), \
                patch.object(db, 'recycle_bin', recycle):
            r = await self.client.post('/api/delete', json={'file_id': 'f1', 'scope': 'master'})
            self.assertEqual(r.status, 200)
            self.assertTrue((await r.json())['success'])
            self.assertIsNone(await master.find_one({'_id': 'f1'}))
            for key in ('primary', 'cloud', 'archive'):
                doc = await store_cols[key].find_one({'_id': 'f1'})
                self.assertIsNotNone(doc, key)
                self.assertIs(doc.get('master_hidden'), True, key)
            self.assertIsNotNone(await recycle.find_one({'source_col': 'master', 'file_id': 'f1'}))
            group = await self.groups.find_one({'_id': '5'})
            self.assertTrue(group is None or 'f1' not in (group.get('file_ids') or []))

            r = await self.client.post('/api/delete', json={'file_id': 'f2', 'scope': 'all'})
            self.assertEqual(r.status, 200)
            self.assertTrue((await r.json())['success'])
            for key, col in store_cols.items():
                self.assertIsNone(await col.find_one({'_id': 'f2'}), key)
            self.assertEqual(await recycle.count_documents({'file_id': 'f2'}), 3)

            r = await self.client.post('/api/delete', json={'file_id': 'f3', 'scope': 'primary'})
            self.assertEqual(r.status, 200)
            self.assertTrue((await r.json())['success'])
            self.assertIsNone(await store_cols['primary'].find_one({'_id': 'f3'}))
            self.assertIsNotNone(await store_cols['cloud'].find_one({'_id': 'f3'}))
            self.assertIsNotNone(await master.find_one({'_id': 'f3'}))
            self.assertIsNone(await master.find_one({'_id': 'f3', 'master_hidden': True}))

            r = await self.client.get('/api/file_copies?file_id=f3')
            self.assertEqual(sorted((await r.json())['copies']), ['archive', 'cloud', 'master'])

    async def test_thumbnail_partial_failure_is_reported_and_cache_invalidated(self):
        await self.cols['primary'].insert_one({'_id': 'f1', 'file_name': 'Film', 'thumb_url': 'TG_ID:old'})
        api._GH_CACHE['stale'] = (9999999999, ['old'])
        fd = FormData()
        fd.add_field('file_id', 'f1')
        fd.add_field('collection', 'primary')
        fd.add_field('image', b'jpeg', filename='poster.jpg', content_type='image/jpeg')
        with patch.object(self.groups, 'update_many', AsyncMock(side_effect=RuntimeError('group unavailable'))):
            response = await self.client.post('/api/upload_thumb', data=fd)
        self.assertEqual(response.status, 500)
        self.assertTrue((await response.json())['partial'])
        saved = await self.cols['primary'].find_one({'_id': 'f1'})
        self.assertEqual(saved['thumb_url'], 'TG_ID:same-photo')
        self.assertEqual(len(api._GH_CACHE), 0)

    async def test_thumbnail_is_retryable_while_telegram_connects(self):
        with patch.object(api.temp, 'BOT', None), \
                patch.object(api, '_wait_for_telegram', AsyncMock(return_value=None)):
            response = await self.client.get('/api/thumb?file_id=f1')
        self.assertEqual(response.status, 503)
        self.assertEqual(response.headers['Retry-After'], '5')

    async def test_stream_reports_telegram_connecting_instead_of_none_type(self):
        with patch.object(api, '_wait_for_telegram', AsyncMock(return_value=None)):
            response = await self.client.post('/setup_stream',
                                              json={'file_id': 'stored-id', 'mode': 'inline'})
        self.assertEqual(response.status, 500)
        self.assertIn('still connecting', (await response.json())['error'])

    async def test_versioned_thumbnail_cache_cannot_reuse_an_old_revision(self):
        await self.cols['primary'].insert_one({'_id': 'f1', 'thumb_url': 'TG_ID:new'})
        api.thumb_cache['primary:f1:old-version'] = b'old'
        self.bot.download_media.return_value = io.BytesIO(b'new')
        response = await self.client.get('/api/thumb?file_id=f1&col=primary&v=new-version')
        self.assertEqual(await response.read(), b'new')
        self.bot.download_media.assert_awaited_once()

    async def test_legacy_admin_thumbnail_does_not_fallback_when_download_fails(self):
        await self.cols['primary'].insert_one({'_id': 'legacy', 'file_ref': 'ref',
                                               'thumb_url': 'TG_ID:admin', 'thumb_source': 'web'})
        self.bot.download_media.return_value = None
        result = await api._get_or_fetch_thumb('legacy', 'primary')
        self.assertIsNone(result)
        self.bot.send_cached_media.assert_not_awaited()
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'legacy'}))['thumb_url'], 'TG_ID:admin')

    async def test_auto_thumbnail_does_not_overwrite_legacy_admin_in_other_copy(self):
        await self.cols['primary'].insert_one({'_id': 'mixed', 'file_ref': 'ref'})
        await self.cols['cloud'].insert_one({'_id': 'mixed', 'thumb_url': 'TG_ID:admin', 'thumb_source': 'web'})
        self.bot.send_cached_media.return_value = SimpleNamespace(
            id=99, video=SimpleNamespace(thumbs=[SimpleNamespace(file_id='poster')]), document=None)
        with patch.object(api, '_backfill_duration', AsyncMock()), patch.object(api, '_backfill_media_meta', AsyncMock()):
            await api._get_or_fetch_thumb('mixed', 'primary')
        cloud = await self.cols['cloud'].find_one({'_id': 'mixed'})
        self.assertEqual(cloud['thumb_url'], 'TG_ID:admin')
        self.assertEqual(cloud['thumb_source'], 'web')

    async def test_slow_original_thumb_cannot_overwrite_admin_upload(self):
        await self.cols['primary'].insert_one({'_id': 'race', 'file_ref': 'ref-race', 'thumb_url': 'TG_ID:old'})
        entered, release = asyncio.Event(), asyncio.Event()

        async def send(*args, **kwargs):
            entered.set()
            await release.wait()
            return SimpleNamespace(id=99, video=SimpleNamespace(thumbs=[SimpleNamespace(file_id='original')]), document=None)

        async def download(fid, **kwargs):
            if fid == 'old':
                return None
            return io.BytesIO(b'original-bytes')

        self.bot.send_cached_media.side_effect = send
        self.bot.download_media.side_effect = download
        with patch.object(api, '_backfill_duration', AsyncMock()), patch.object(api, '_backfill_media_meta', AsyncMock()):
            task = asyncio.create_task(api._get_or_fetch_thumb('race', 'primary', version='old'))
            await asyncio.wait_for(entered.wait(), 2)
            await self.cols['primary'].update_one({'_id': 'race'}, {'$set': {
                'thumb_url': 'TG_ID:admin', 'thumb_revision': 'new', 'is_thumb_permanent': True}})
            release.set()
            await asyncio.wait_for(task, 2)
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'race'}))['thumb_url'], 'TG_ID:admin')

    async def test_poster_does_not_wait_for_slow_metadata_probe(self):
        await self.cols['primary'].insert_one({'_id': 'slow', 'file_ref': 'video', 'file_name': 'film.mp4'})
        self.bot.send_cached_media.return_value = SimpleNamespace(
            id=99, video=SimpleNamespace(thumbs=[SimpleNamespace(file_id='poster')]), document=None)
        started, release = asyncio.Event(), asyncio.Event()

        async def slow_probe(*_args):
            started.set()
            await release.wait()

        with patch.object(api, '_backfill_duration', AsyncMock()) as duration, \
             patch.object(api, '_backfill_media_meta', side_effect=slow_probe), \
             patch.object(api, '_THUMB_BACKFILL_SEMAPHORE', asyncio.Semaphore(2)):
            try:
                response = await asyncio.wait_for(self.client.get('/api/thumb?file_id=slow&v=0'), 2)
                self.assertEqual(await response.read(), b'image-bytes')
                await asyncio.wait_for(started.wait(), 2)
                self.assertTrue(api._THUMB_BACKFILL_TASKS)
                duration.assert_awaited_once()
                api.db.add_to_delete_queue.assert_awaited_once_with(api.BIN_CHANNEL, 99, 5)
                self.bot.send_photo.assert_awaited_once()
                self.assertEqual(self.bot.send_photo.await_args.kwargs['chat_id'], api.MEDIA_STORAGE_CHANNEL)
            finally:
                release.set()
                await asyncio.gather(*list(api._THUMB_BACKFILL_TASKS))
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'slow'}))['thumb_url'], 'TG_ID:same-photo')

    async def test_background_metadata_preserves_concurrent_updates(self):
        col = self.cols['primary']
        await col.insert_many([{'_id': 'race-meta', 'file_name': 'video.mp4'},
                               {'_id': 'ordinary', 'file_name': 'video.mp4'}])
        media = SimpleNamespace(file_id='ref', duration=120)
        started, release = asyncio.Event(), asyncio.Event()

        async def probe(*_args, **_kwargs):
            started.set()
            await release.wait()
            return {'w': 1280, 'h': 720, 'duration': 125}

        with patch.object(api, 'msg_media', return_value=media), \
             patch.object(api, 'should_probe_media', return_value=True), \
             patch.object(api, 'build_media_meta', return_value={'w': 1280, 'h': 720, 'mime': 'video/mp4', 'v': 1}), \
             patch.object(api, 'probe_telegram_file', side_effect=probe), \
             patch.object(api, '_THUMB_BACKFILL_SEMAPHORE', asyncio.Semaphore(2)):
            existing = await col.find_one({'_id': 'race-meta'})
            task = asyncio.create_task(api._run_thumb_backfill(col, 'race-meta', existing, object()))
            await asyncio.wait_for(started.wait(), 2)
            await col.update_one({'_id': 'race-meta'}, {'$set': {'meta': {'w': 1920, 'h': 1080}, 'duration': 999}})
            release.set()
            await asyncio.wait_for(task, 2)
            saved = await col.find_one({'_id': 'race-meta'})
            self.assertEqual((saved['meta']['w'], saved['duration']), (1920, 999))
            existing = await col.find_one({'_id': 'ordinary'})
            await api._run_thumb_backfill(col, 'ordinary', existing, object())
            saved = await col.find_one({'_id': 'ordinary'})
            self.assertEqual((saved['meta']['w'], saved['duration']), (1280, 125))

    async def test_duration_backfill_does_not_overwrite_a_concurrent_value(self):
        col = self.cols['primary']
        await col.insert_one({'_id': 'duration-race', 'duration': 999})
        with patch.object(api, 'msg_media', return_value=SimpleNamespace(duration=120)):
            await api._backfill_duration(col, 'duration-race', {'_id': 'duration-race'}, object())
        self.assertEqual((await col.find_one({'_id': 'duration-race'}))['duration'], 999)

    async def test_backfill_capacity_falls_back_to_inline_without_losing_work(self):
        with patch.object(api, '_THUMB_BACKFILL_LIMIT', 0), \
             patch.object(api, '_run_thumb_backfill', AsyncMock()) as backfill:
            await api._schedule_thumb_backfill(self.cols['primary'], 'id', {}, object())
            backfill.assert_awaited_once()
        self.assertFalse(api._THUMB_BACKFILL_TASKS)

    async def test_thumbnail_lock_keeps_waiters_serialized_and_cleans_up(self):
        first_ready, first_release = asyncio.Event(), asyncio.Event()
        second_ready, second_release = asyncio.Event(), asyncio.Event()
        third_ready = asyncio.Event()

        async def worker(ready, release):
            async with api._thumbnail_lock('lock-test'):
                ready.set()
                await release.wait()

        first = asyncio.create_task(worker(first_ready, first_release))
        await asyncio.wait_for(first_ready.wait(), 2)
        second = asyncio.create_task(worker(second_ready, second_release))
        await asyncio.sleep(0)
        first_release.set()
        await asyncio.wait_for(second_ready.wait(), 2)
        third = asyncio.create_task(worker(third_ready, second_release))
        await asyncio.sleep(0)
        self.assertFalse(third_ready.is_set(), 'new arrival must not bypass an existing waiter')
        third.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await third
        second_release.set()
        await asyncio.gather(first, second)
        self.assertNotIn('lock-test', api.thumb_locks)

    async def test_concurrent_file_thumbnails_share_download(self):
        await self.cols['primary'].insert_one({'_id': 'same', 'thumb_url': 'TG_ID:stored'})
        entered, release = asyncio.Event(), asyncio.Event()

        async def download(*_args, **_kwargs):
            entered.set()
            await release.wait()
            return io.BytesIO(b'file-cover')

        self.bot.download_media.side_effect = download
        with patch.object(api, 'thumb_semaphore', asyncio.Semaphore(2)):
            requests = [asyncio.create_task(self.client.get('/api/thumb?file_id=same&v=r1')) for _ in range(5)]
            await asyncio.wait_for(entered.wait(), 2)
            await asyncio.sleep(0.02)
            release.set()
            responses = await asyncio.gather(*requests)
        self.assertEqual([r.status for r in responses], [200] * 5)
        self.assertEqual([await r.read() for r in responses], [b'file-cover'] * 5)
        self.bot.download_media.assert_awaited_once()
        self.assertNotIn('primary:same:r1', api.thumb_locks)

    async def test_concurrent_group_cover_requests_share_download_and_cache(self):
        await self.groups.insert_one({'_id': '15', 'thumb_url': 'TG_ID:cover'})
        entered, release = asyncio.Event(), asyncio.Event()

        async def download(*_args, **_kwargs):
            entered.set()
            await release.wait()
            return io.BytesIO(b'group-cover')

        self.bot.download_media.side_effect = download
        with patch.object(api, 'thumb_semaphore', asyncio.Semaphore(2)):
            requests = [asyncio.create_task(self.client.get('/api/group/thumb?gid=15&v=r1')) for _ in range(5)]
            await asyncio.wait_for(entered.wait(), 2)
            await asyncio.sleep(0.02)
            release.set()
            responses = await asyncio.gather(*requests)
        self.assertEqual([r.status for r in responses], [200] * 5)
        self.assertEqual([await r.read() for r in responses], [b'group-cover'] * 5)
        self.bot.download_media.assert_awaited_once()
        self.assertNotIn('g:15:r1', api.thumb_locks)
        self.bot.download_media.side_effect = None
        self.bot.download_media.return_value = io.BytesIO(b'new-cover')
        response = await self.client.get('/api/group/thumb?gid=15&v=r2')
        self.assertEqual(await response.read(), b'new-cover')
        self.assertEqual(self.bot.download_media.await_count, 2)

    async def test_prefetch_in_flight_is_not_recached_after_edit(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def stale_page(*args, **kwargs):
            entered.set()
            await release.wait()
            return ([{'_id': 'f1', 'file_name': 'old'}], '')

        with patch.object(api, '_fetch_page', stale_page):
            task = asyncio.create_task(api.bg_prefetch_worker(1, 'film', 'all', 'none', 21, 21))
            await asyncio.wait_for(entered.wait(), 2)
            api._invalidate_search_caches()
            release.set()
            await asyncio.wait_for(task, 2)
        self.assertEqual(len(api.PREFETCH_CACHE), 0)

    async def test_metadata_edit_invalidates_all_search_caches(self):
        await self.cols['primary'].insert_one({'_id': 'f1', 'file_name': 'Old', 'caption': 'old'})
        api._GH_CACHE['x'] = (9999999999, ['old'])
        api._SIB_CACHE['x'] = (9999999999, ['old'])
        api.TRENDING_CACHE['x'] = {'results': ['old']}
        response = await self.client.post('/api/edit_name', json={
            'file_id': 'f1', 'collection': 'primary', 'target_collection': 'primary',
            'new_name': 'New', 'add_caption': 'updated tags'})
        self.assertTrue((await response.json())['success'])
        doc = await self.cols['primary'].find_one({'_id': 'f1'})
        self.assertEqual((doc['file_name'], doc['caption']), ('New', 'updated tags'))
        self.assertEqual((len(api._GH_CACHE), len(api._SIB_CACHE), len(api.TRENDING_CACHE)), (0, 0, 0))

    async def test_move_collision_keeps_both_copies_and_metadata_unchanged(self):
        original = {'_id': 'f1', 'file_name': 'Original', 'file_ref': 'ref-primary', 'caption': 'old'}
        destination = {'_id': 'f1', 'file_name': 'Cloud', 'file_ref': 'ref-cloud', 'caption': 'cloud tags'}
        await self.cols['primary'].insert_one(original)
        await self.cols['cloud'].insert_one(destination)
        response = await self.client.post('/api/edit_name', json={
            'file_id': 'f1', 'collection': 'primary', 'target_collection': 'cloud',
            'new_name': 'Edited', 'add_caption': 'new tags'})
        self.assertEqual(response.status, 409)
        self.assertIn('already exists', (await response.json())['error'])
        self.assertEqual(await self.cols['primary'].find_one({'_id': 'f1'}), original)
        self.assertEqual(await self.cols['cloud'].find_one({'_id': 'f1'}), destination)

    async def test_move_source_edit_race_keeps_both_copies(self):
        original = {'_id': 'f1', 'file_name': 'Original', 'file_ref': 'ref-primary'}
        await self.cols['primary'].insert_one(original)
        real_insert = self.cols['cloud'].insert_one
        async def concurrent_edit(doc):
            await real_insert(doc)
            await self.cols['primary'].update_one({'_id': 'f1'}, {'$set': {'file_name': 'Concurrent'}})
        with patch.object(self.cols['cloud'], 'insert_one', side_effect=concurrent_edit):
            response = await self.client.post('/api/edit_name', json={
                'file_id': 'f1', 'collection': 'primary', 'target_collection': 'cloud',
                'new_name': 'Edited', 'add_caption': ''})
        self.assertEqual(response.status, 409)
        self.assertIn('check both collections', (await response.json())['error'].lower())
        self.assertEqual((await self.cols['primary'].find_one({'_id': 'f1'}))['file_name'], 'Concurrent')
        self.assertEqual((await self.cols['cloud'].find_one({'_id': 'f1'}))['file_name'], 'Edited')

    async def test_move_source_delete_failure_preserves_destination_and_reports_partial(self):
        await self.cols['primary'].insert_one({'_id': 'f1', 'file_name': 'Original'})
        with patch.object(self.cols['primary'], 'delete_one', AsyncMock(side_effect=RuntimeError('offline'))):
            response = await self.client.post('/api/edit_name', json={
                'file_id': 'f1', 'collection': 'primary', 'target_collection': 'cloud',
                'new_name': 'Edited', 'add_caption': ''})
        self.assertEqual(response.status, 500)
        self.assertIn('both collections', (await response.json())['error'])
        self.assertIsNotNone(await self.cols['primary'].find_one({'_id': 'f1'}))
        self.assertIsNotNone(await self.cols['cloud'].find_one({'_id': 'f1'}))

    async def test_move_updates_master_source_tags(self):
        master = self.mongo['editor_test']['Master']
        cols = {**self.cols, 'master': master}
        await self.cols['primary'].insert_one({'_id': 'f1', 'file_name': 'Original'})
        await master.insert_one({'_id': 'f1', 'file_name': 'Original', 'sources': ['primary']})
        with patch.object(api, 'FILE_COLLECTIONS', cols), patch.object(db, 'FILE_COLLECTIONS', cols):
            response = await self.client.post('/api/edit_name', json={
                'file_id': 'f1', 'collection': 'primary', 'target_collection': 'cloud',
                'new_name': 'Edited', 'add_caption': ''})
        self.assertEqual(response.status, 200)
        self.assertEqual((await master.find_one({'_id': 'f1'}))['sources'], ['cloud'])

    async def test_file_editor_quality_and_authoritative_group(self):
        await self.cols['primary'].insert_one({'_id': 'f1', 'file_name': 'Old 480p.mkv', 'caption': 'old',
                                               'meta': {'w': 1280, 'h': 720}, 'group_id': 'stale'})
        await self.groups.insert_one({'_id': '7', 'num': 7, 'file_ids': ['f1', 'f2'], 'name': 'Group'})
        response = await self.client.get('/api/file/editor?file_id=f1&collection=primary')
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.json(), {'group_id': '7', 'quality_override': '', 'detected_quality': '1280×720'})
        payload = {'file_id': 'f1', 'collection': 'primary', 'target_collection': 'cloud',
                   'new_name': 'New 480p.mkv', 'add_caption': 'tags', 'quality_override': '1080p'}
        r = await self.client.post('/api/edit_name', json=payload)
        self.assertEqual(r.status, 200)
        doc = await self.cols['cloud'].find_one({'_id': 'f1'})
        self.assertEqual(doc['quality_override'], '1080p')
        self.assertEqual(doc['meta'], {'w': 1280, 'h': 720})
        self.assertIsNone(await self.cols['primary'].find_one({'_id': 'f1'}))
        rows = await db.get_files_by_ids(['f1'])
        self.assertEqual(api._build_results_list(rows, 'none')[0]['res'], '1080p')
        self.assertEqual(api._build_results_list(rows, 'none')[0]['quality_override'], '1080p')
        grouped = api.group_results([api._build_results_list(rows, 'none')[0],
                                     {'file_id': 'f2', 'name': 'Other', 'res': '640×360'}],
                                    manual={'f1': {'_id': '7', 'name': 'Group', 'file_ids': ['f1', 'f2']},
                                            'f2': {'_id': '7', 'name': 'Group', 'file_ids': ['f1', 'f2']}})
        self.assertEqual(next(v for v in grouped[0]['variants'] if v['file_id'] == 'f1')['ql'], '1080p')
        preview = await self.client.get('/api/group/preview?id=7')
        self.assertEqual((await preview.json())['group']['files'][0]['label'], '1080p')
        before = await self.cols['cloud'].find_one({'_id': 'f1'})
        payload.update(collection='cloud', target_collection='cloud', quality_override='x' * 41)
        r = await self.client.post('/api/edit_name', json=payload)
        self.assertEqual(r.status, 400)
        self.assertEqual(await self.cols['cloud'].find_one({'_id': 'f1'}), before)
        payload['quality_override'] = ''
        r = await self.client.post('/api/edit_name', json=payload)
        self.assertEqual(r.status, 200)
        self.assertNotIn('quality_override', await self.cols['cloud'].find_one({'_id': 'f1'}))
        self.assertEqual((await db.get_files_by_ids(['f1']))[0]['meta']['h'], 720)
        with patch.object(api, 'get_user_role', AsyncMock(return_value=('user', 2))):
            self.assertEqual((await self.client.get('/api/file/editor?file_id=f1&collection=cloud')).status, 403)
            self.assertEqual((await self.client.post('/api/edit_name', json=payload)).status, 403)

    async def test_profile_forms_and_avatar_revision(self):
        aid = ObjectId()
        await self.actors.insert_one({'_id': aid, 'name': 'A "Name"', 'bio': 'Biography', 'category': 'actor',
                                      'tags': ['Film'], 'photo_url': 'TG_ID:old', 'created_at': 1, 'gallery': []})
        create = await self.client.get('/admin/create_actor')
        self.assertEqual(create.status, 200)
        self.assertIn('Create a profile', await create.text())
        profile = await self.client.get(f'/actor/{aid}')
        body = await profile.text()
        self.assertEqual(profile.status, 200)
        self.assertIn('Edit profile', body)
        self.assertIn('name="name" value="A &quot;Name&quot;"', body)
        self.assertNotIn('Change Avatar', body)
        self.assertNotIn('avatarUpdateInput', body)
        self.assertIn('onchange="updateActorAvatar(', body)
        revisions = []
        for _ in range(2):
            fd = FormData()
            fd.add_field('actor_id', str(aid))
            fd.add_field('photo', b'jpeg', filename='portrait.jpg', content_type='image/jpeg')
            r = await self.client.post('/api/actor/update_avatar', data=fd)
            self.assertEqual(r.status, 200)
            revisions.append((await r.json())['photo_revision'])
        self.assertNotEqual(*revisions)
        self.assertEqual((await self.actors.find_one({'_id': aid}))['photo_revision'], revisions[-1])

    async def test_profile_links_create_edit_legacy_and_clear(self):
        aid = ObjectId()
        await self.actors.insert_one({'_id': aid, 'name': 'Original', 'bio': 'Biography', 'category': 'actor',
                                      'social_links': {'instagram': 'instagram.com/old', 'youtube': 'https://youtube.com/old',
                                                       'twitter': '', 'website': 'https://example.org/path'},
                                      'photo_url': 'TG_ID:old', 'gallery': []})
        profile = await self.client.get(f'/actor/{aid}')
        body = await profile.text()
        self.assertIn('value="https://instagram.com/old"', body)
        self.assertIn('value="https://example.org/path"', body)
        self.assertIn('>Instagram</a>', body)
        self.assertIn('>website</a>', body)

        response = await self.client.post('/api/actor/update_profile', data={
            'actor_id': str(aid), 'name': 'Still here', 'bio': 'Biography'}, headers={'Accept': 'application/json'})
        self.assertEqual(response.status, 200)
        self.assertEqual((await self.actors.find_one({'_id': aid}))['social_links']['website'], 'https://example.org/path')

        rows = [('Instagram', 'instagram.com/old'), ('Shop <official>', 'https://shop.example/a?x=1&y=2'),
                ('', 'news.example:8443/path'), ('Long', 'https://example.com/' + 'x' * 500)]
        rows += [(f'Extra {i}', f'https://example.net/{i}') for i in range(12)]
        form = FormData()
        for key, value in [('actor_id', str(aid)), ('name', 'Updated'), ('bio', 'Biography'), ('links_present', '1')]:
            form.add_field(key, value)
        for label, url in rows:
            form.add_field('link_label', label)
            form.add_field('link_url', url)
        response = await self.client.post('/api/actor/update_profile', data=form, headers={'Accept': 'application/json'})
        self.assertEqual(response.status, 200, await response.text())
        saved = await self.actors.find_one({'_id': aid})
        self.assertEqual(len(saved['profile_links']), len(rows))
        self.assertEqual(saved['profile_links'][0]['url'], 'https://instagram.com/old')
        self.assertEqual(saved['profile_links'][2], {'label': 'news.example', 'url': 'https://news.example:8443/path'})
        self.assertEqual(saved['profile_links'][3]['url'], rows[3][1])
        profile = await self.client.get(f'/actor/{aid}')
        body = await profile.text()
        self.assertIn('>Shop &lt;official&gt;</a>', body)
        self.assertIn('href="https://shop.example/a?x=1&amp;y=2"', body)
        self.assertIn('rel="noopener noreferrer"', body)
        self.assertNotIn('>website</a>', body)
        actor.get_auth.return_value = ('user', 9)
        public_body = await (await self.client.get(f'/actor/{aid}')).text()
        self.assertIn('>Shop &lt;official&gt;</a>', public_body)
        self.assertNotIn('id="actorEditModal"', public_body)
        actor.get_auth.return_value = ('admin', 1)
        response = await self.client.post('/api/actor/update_profile', data={
            'actor_id': str(aid), 'name': 'Updated', 'bio': 'Biography', 'insta': 'https://instagram.com/new'},
            headers={'Accept': 'application/json'})
        self.assertEqual(response.status, 200)
        updated = (await self.actors.find_one({'_id': aid}))['profile_links']
        self.assertEqual(len(updated), len(rows))
        self.assertIn({'label': 'Instagram', 'url': 'https://instagram.com/new'}, updated)
        self.assertIn({'label': 'Shop <official>', 'url': 'https://shop.example/a?x=1&y=2'}, updated)

        response = await self.client.post('/api/actor/update_profile', data={
            'actor_id': str(aid), 'name': 'Updated', 'bio': 'Biography', 'links_present': '1'},
            headers={'Accept': 'application/json'})
        self.assertEqual(response.status, 200)
        self.assertEqual((await self.actors.find_one({'_id': aid}))['profile_links'], [])
        body = await (await self.client.get(f'/actor/{aid}')).text()
        self.assertNotIn('>Instagram</a>', body)

    async def test_profile_links_validate_without_partial_writes_and_authorize(self):
        aid = ObjectId()
        old = [{'label': 'Safe', 'url': 'https://example.com/'}]
        await self.actors.insert_one({'_id': aid, 'name': 'Old', 'bio': 'Biography', 'profile_links': old})
        for bad in ('javascript:alert(1)', 'data:text/html,evil', 'https://', 'https://example.com/\\nevil', 'https://user@example.com'):
            form = FormData()
            for key, value in [('actor_id', str(aid)), ('name', 'Changed'), ('bio', 'Biography'),
                               ('links_present', '1'), ('link_label', 'Unsafe'), ('link_url', bad)]:
                form.add_field(key, value)
            response = await self.client.post('/api/actor/update_profile', data=form, headers={'Accept': 'application/json'})
            self.assertEqual(response.status, 400, bad)
            saved = await self.actors.find_one({'_id': aid})
            self.assertEqual((saved['name'], saved['profile_links']), ('Old', old))
        malformed = FormData()
        for key, value in [('actor_id', str(aid)), ('name', 'Changed'), ('bio', 'Biography'),
                           ('links_present', '1'), ('link_label', 'Missing URL')]:
            malformed.add_field(key, value)
        response = await self.client.post('/api/actor/update_profile', data=malformed, headers={'Accept': 'application/json'})
        self.assertEqual(response.status, 400)
        actor.get_auth.return_value = ('user', 9)
        response = await self.client.post('/api/actor/update_profile', data={'actor_id': str(aid)})
        self.assertEqual(response.status, 403)

    async def test_profile_create_rejects_invalid_links_before_photo_upload(self):
        form = FormData()
        for key, value in [('name', 'Profile'), ('bio', 'Biography'), ('links_present', '1'),
                           ('link_label', 'Bad'), ('link_url', 'javascript:alert(1)')]:
            form.add_field(key, value)
        form.add_field('photo', b'jpeg', filename='portrait.jpg', content_type='image/jpeg')
        response = await self.client.post('/api/create_actor', data=form, headers={'Accept': 'application/json'})
        self.assertEqual(response.status, 400)
        self.assertEqual(self.bot.send_photo.await_count, 0)
        self.assertEqual(await self.actors.count_documents({}), 0)

    async def test_profile_create_with_multiple_universal_links(self):
        form = FormData()
        for key, value in [('name', 'Profile'), ('bio', 'Biography'), ('category', 'website'), ('links_present', '1')]:
            form.add_field(key, value)
        for label, url in [('Shop', 'shop.example'), ('Blog', 'https://blog.example'), ('Social', 'https://x.com/user')]:
            form.add_field('link_label', label)
            form.add_field('link_url', url)
        form.add_field('photo', b'jpeg', filename='portrait.jpg', content_type='image/jpeg')
        response = await self.client.post('/api/create_actor', data=form, headers={'Accept': 'application/json'})
        self.assertEqual(response.status, 200, await response.text())
        saved = await self.actors.find_one({'name': 'Profile'})
        self.assertEqual(saved['profile_links'], [{'label': 'Shop', 'url': 'https://shop.example'},
                                                  {'label': 'Blog', 'url': 'https://blog.example'},
                                                  {'label': 'Social', 'url': 'https://x.com/user'}])

    async def test_profile_json_edit_and_upload_failure_are_reported(self):
        aid = ObjectId()
        await self.actors.insert_one({'_id': aid, 'name': 'Old', 'bio': 'Old bio', 'category': 'actor'})
        response = await self.client.post('/api/actor/update_profile', data={
            'actor_id': str(aid), 'name': 'Updated', 'bio': 'New bio', 'category': 'actor', 'tags': 'one, two'},
            headers={'Accept': 'application/json'})
        self.assertTrue((await response.json())['success'])
        saved = await self.actors.find_one({'_id': aid})
        self.assertEqual((saved['name'], saved['bio'], saved['tags']), ('Updated', 'New bio', ['one', 'two']))
        response = await self.client.post('/api/actor/update_profile', data={
            'actor_id': str(aid), 'name': '', 'bio': 'New bio'}, headers={'Accept': 'application/json'})
        self.assertEqual(response.status, 400)
        self.assertEqual((await self.actors.find_one({'_id': aid}))['name'], 'Updated')

        self.bot.send_photo.return_value = SimpleNamespace(photo=None)
        fd = FormData()
        for key, value in [('name', 'Another'), ('bio', 'Biography'), ('category', 'actor')]:
            fd.add_field(key, value)
        fd.add_field('photo', b'jpeg', filename='portrait.jpg', content_type='image/jpeg')
        response = await self.client.post('/api/create_actor', data=fd, headers={'Accept': 'application/json'})
        self.assertEqual(response.status, 500)
        self.assertIn('upload failed', (await response.json())['error'].lower())
        self.assertEqual(await self.actors.count_documents({}), 1)

    async def test_gallery_deletes_only_one_duplicate_and_always_changes_revision(self):
        aid = ObjectId()
        await self.actors.insert_one({'_id': aid, 'gallery': ['TG_ID:same', 'TG_ID:same', 'TG_ID:last']})
        first = await self.client.post('/api/actor/gallery_delete', json={'actor_id': str(aid), 'index': 0})
        self.assertTrue((await first.json())['success'])
        doc = await self.actors.find_one({'_id': aid})
        self.assertEqual(doc['gallery'], ['TG_ID:same', 'TG_ID:last'])
        revision = doc['gallery_revision']
        second = await self.client.post('/api/actor/gallery_delete', json={'actor_id': str(aid), 'index': 0})
        self.assertTrue((await second.json())['success'])
        doc = await self.actors.find_one({'_id': aid})
        self.assertEqual(doc['gallery'], ['TG_ID:last'])
        self.assertNotEqual(doc['gallery_revision'], revision)

    async def test_gallery_concurrent_change_is_not_overwritten(self):
        aid = ObjectId()
        await self.actors.insert_one({'_id': aid, 'gallery': ['a', 'b']})
        real_update = self.actors.update_one

        async def concurrent_update(query, update):
            await real_update({'_id': aid}, {'$push': {'gallery': 'new'}})
            return await real_update(query, update)

        with patch.object(self.actors, 'update_one', side_effect=concurrent_update):
            self.assertFalse(await db.delete_gallery_image_by_index(str(aid), 0))
        self.assertEqual((await self.actors.find_one({'_id': aid}))['gallery'], ['a', 'b', 'new'])

    async def test_post_edit_keeps_existing_media_and_escapes_values(self):
        pid = ObjectId()
        original = {'_id': pid, 'title': 'Old', 'description': 'old', 'category': 'Movies',
                    'cover_image': 'TG_ID:cover', 'screenshots': ['TG_ID:one', 'TG_ID:two'],
                    'videos': [{'file_id': 'first', 'heading': 'Episode 1', 'custom_name': '720p'},
                               {'file_id': 'second', 'heading': 'Episode 2', 'custom_name': '1080p'}], 'tags': ['one']}
        await self.posts.insert_one(original)
        response = await self.client.get(f'/admin/edit_post/{pid}')
        body = await response.text()
        self.assertEqual(response.status, 200)
        self.assertIn('value="TG_ID:cover"', body)
        self.assertIn('TG_ID:one\nTG_ID:two', body)
        self.assertIn('value="first"', body)
        self.assertIn('value="second"', body)

        fd = FormData()
        for key, value in [('post_id', str(pid)), ('title', 'Updated'), ('description', 'New description'),
                           ('category', 'Web Series'), ('tags', 'one, two'), ('cover_url', 'TG_ID:cover'),
                           ('screenshot_urls', 'TG_ID:one\nTG_ID:two'),
                           ('video_id', 'second'), ('video_heading', 'Episode 2'), ('video_name', '1080p'),
                           ('video_id', 'first'), ('video_heading', 'Episode 1'), ('video_name', '720p')]:
            fd.add_field(key, value)
        fd.add_field('cover_file', b'', filename='', content_type='application/octet-stream')
        response = await self.client.post('/api/post/update', data=fd, allow_redirects=False)
        self.assertEqual(response.status, 302)
        updated = await self.posts.find_one({'_id': pid})
        self.assertEqual(updated['cover_image'], 'TG_ID:cover')
        self.assertEqual(updated['screenshots'], ['TG_ID:one', 'TG_ID:two'])
        self.assertEqual([v['file_id'] for v in updated['videos']], ['second', 'first'])
        self.assertEqual(updated['title'], 'Updated')

        bad = '</textarea><script>window.injected=1</script>'
        await self.posts.update_one({'_id': pid}, {'$set': {'description': bad, 'cover_image': '" onerror="bad'}})
        body = await (await self.client.get(f'/admin/edit_post/{pid}')).text()
        self.assertIn(html.escape(bad), body)
        self.assertNotIn(bad, body)
        self.assertIn('value="&quot; onerror=&quot;bad"', body)

    async def test_post_upload_failure_returns_json_without_changing_existing_post(self):
        pid = ObjectId()
        await self.posts.insert_one({'_id': pid, 'title': 'Original', 'description': 'Original description',
                                     'cover_image': 'TG_ID:old', 'screenshots': ['TG_ID:old-shot'], 'videos': []})
        self.bot.send_photo.return_value = SimpleNamespace(photo=None)
        fd = FormData()
        for key, value in [('post_id', str(pid)), ('title', 'Changed'), ('description', 'Changed description'),
                           ('cover_url', 'TG_ID:old'), ('screenshot_urls', 'TG_ID:old-shot')]:
            fd.add_field(key, value)
        fd.add_field('cover_file', b'jpeg', filename='cover.jpg', content_type='image/jpeg')
        response = await self.client.post('/api/post/update', data=fd, headers={'Accept': 'application/json'})
        self.assertEqual(response.status, 500)
        self.assertIn('upload failed', (await response.json())['error'].lower())
        unchanged = await self.posts.find_one({'_id': pid})
        self.assertEqual(unchanged['title'], 'Original')
        self.assertEqual(unchanged['screenshots'], ['TG_ID:old-shot'])

    async def test_post_new_screenshots_append_after_existing(self):
        pid = ObjectId()
        await self.posts.insert_one({'_id': pid, 'title': 'Old', 'description': 'Old', 'cover_image': 'TG_ID:cover'})
        fd = FormData()
        for key, value in [('post_id', str(pid)), ('title', 'New'), ('description', 'New description'),
                           ('cover_url', 'TG_ID:cover'), ('screenshot_urls', 'TG_ID:first\nTG_ID:second')]:
            fd.add_field(key, value)
        fd.add_field('screenshot_files', b'jpeg', filename='new.jpg', content_type='image/jpeg')
        response = await self.client.post('/api/post/update', data=fd, headers={'Accept': 'application/json'})
        data = await response.json()
        self.assertTrue(data['success'])
        self.assertIn(str(pid), data['redirect'])
        saved = await self.posts.find_one({'_id': pid})
        self.assertEqual(saved['screenshots'], ['TG_ID:first', 'TG_ID:second', 'TG_ID:same-photo'])

    async def test_empty_posts_directory_has_grid_and_unsafe_images_are_rejected(self):
        response = await self.client.get('/posts')
        self.assertEqual(response.status, 200)
        self.assertIn('id="post_grid_container"', await response.text())
        self.assertEqual(post_image_src('javascript:alert(1)'), '')
        self.assertEqual(post_image_src('//evil.test/image'), '')
        self.assertEqual(post_image_src('TG_ID:abc+123'), '/api/post/photo?id=abc%2B123')

    def test_legacy_categories_stay_selected_in_editors(self):
        fields = actor.actor_form_fields(category='legacy & unusual')
        self.assertIn('<option value="legacy &amp; unusual" selected>', fields)
        self.assertIn('class="cat-cdd-opt selected" data-val="legacy &amp; unusual"', fields)
        body = post.build_post_editor({'category': 'Legacy & Other'}, post_id=str(ObjectId()))
        self.assertIn('<option value="Legacy &amp; Other" selected>', body)
        self.assertIn('class="cat-cdd-opt selected" data-val="Legacy &amp; Other"', body)

    def test_category_picker_buttons_in_profile_and_post_editors(self):
        actor_html = actor.actor_form_fields(category='app')
        self.assertIn('data-cat-picker', actor_html)
        self.assertIn('<button type="button" class="cat-cdd-btn"', actor_html)
        self.assertIn('<span class="cat-cdd-val">📱 App</span>', actor_html)
        self.assertIn('class="cat-cdd-opt selected" data-val="app"', actor_html)

        post_html = post.build_post_editor({'category': 'Web Series'})
        self.assertIn('data-cat-picker', post_html)
        self.assertIn('<button type="button" class="cat-cdd-btn"', post_html)
        self.assertIn('<span class="cat-cdd-val">📺 Web Series</span>', post_html)
        self.assertIn('class="cat-cdd-opt selected" data-val="Web Series"', post_html)

        from web import web_assets
        self.assertIn('.cat-cdd-btn{', web_assets.CSS)
        self.assertIn('.cat-cdd-menu{', web_assets.CSS)
        self.assertIn('function initCategoryPickers', web_assets.JS)

    async def test_shared_brand_renders_on_landing_and_watch_page(self):
        from web.utils import render_template
        info = SimpleNamespace(mime_type='video/mp4', file_name='Video.mp4')
        with patch.object(render_template, 'get_media_info', AsyncMock(return_value=info)):
            watch = await render_template.media_watch(123)
        self.assertIn('brand-mark', watch)
        from web.brand import BRAND_MARKUP
        self.assertIn(BRAND_MARKUP, watch)
        self.assertIn('class="brand-symbol"', watch)
        self.assertNotIn('__BRAND_', watch)
        self.assertIn('Video.mp4', watch)
        with patch.object(stream, 'get_auth', AsyncMock(return_value=(None, None))):
            response = await self.client.get('/')
            landing = await response.text()
        self.assertIn(BRAND_MARKUP, landing)
        self.assertNotIn('__BRAND_', landing)

    def test_navigation_icons_keep_admin_permissions_and_labels(self):
        admin = build_page('Home', '', active_tab='dash', role='admin').text
        user = build_page('Home', '', active_tab='dash', role='user').text
        for href, icon, label in (('/dashboard', '🏠', 'Home'), ('/posts', '📰', 'Posts'),
                                  ('/playlists', '🎬', 'Playlists'), ('/actors', '🎭', 'Actors'),
                                  ('/stats', '📊', 'Database Stats'), ('/admin/recycle', '🗑️', 'Recycle Bin'),
                                  ('/profile', '⚙️', 'Profile Settings')):
            self.assertIn(f'<a href="{href}" class="sb-link', admin)
            self.assertIn(f'<span class="sb-icon" aria-hidden="true">{icon}</span><span class="sb-label">{label}</span>', admin)
        self.assertIn('🚪', admin)
        self.assertNotIn('href="/playlists"', user)
        self.assertNotIn('href="/admin/recycle"', user)
        self.assertNotIn('href="/stats"', user)
        self.assertIn('href="/dashboard" class="sb-link active"', user)
        self.assertIn('aria-label="YourX home"', admin)

    def test_shared_page_title_is_escaped_and_player_only_for_authenticated_users(self):
        admin = build_page('<script>bad</script>', '', role='admin').text
        guest = build_page('Guest', '', role=None).text
        self.assertIn('&lt;script&gt;bad&lt;/script&gt;', admin)
        self.assertIn('id="inlinePlayer"', admin)
        self.assertNotIn('id="inlinePlayer"', guest)


if __name__ == '__main__':
    unittest.main()
