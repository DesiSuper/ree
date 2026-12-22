import asyncio
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode
import os
import unittest
from unittest.mock import AsyncMock, patch

for key, value in {
    'API_ID': '1', 'API_HASH': 'test', 'BOT_TOKEN': '1:test', 'ADMINS': '1 2',
    'LOG_CHANNEL': '-1001', 'BIN_CHANNEL': '-1002',
    'DATABASE_URL': 'mongodb://localhost:27017', 'URL': 'https://example.com',
}.items():
    os.environ.setdefault(key, value)

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from bson import ObjectId
from mongomock_motor import AsyncMongoMockClient
from web import playlist_routes as routes, search_api
from web.web_assets import build_page
real_get_user_role = search_api.get_user_role


class PlaylistTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mongo = AsyncMongoMockClient()
        self.db = self.mongo.test
        self.files = {'primary': self.db.Primary, 'cloud': self.db.Cloud, 'archive': self.db.Archive}
        self.patches = [patch.object(routes, 'playlists', self.db.Playlists),
                        patch.object(search_api, 'FILE_COLLECTIONS', self.files),
                        patch.object(routes, 'get_auth', AsyncMock(return_value=('admin', 1))),
                        patch.object(search_api, 'get_user_role', AsyncMock(return_value=('admin', 1)))]
        for p in self.patches:
            p.start()
        await self.files['primary'].insert_one({'_id': 'one', 'file_name': 'Movie 720p', 'meta': {'w': 1280, 'h': 720}})
        await self.files['cloud'].insert_one({'_id': 'two', 'file_name': 'Movie 1080p', 'meta': {'w': 1920, 'h': 1080}})
        app = web.Application()
        app.add_routes(routes.playlist_routes)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        for p in reversed(self.patches):
            p.stop()
        self.mongo.close()

    async def create(self, name='Cinema'):
        response = await self.client.post('/api/playlists', json={'name': name})
        self.assertEqual(response.status, 201)
        return (await response.json())['playlist']

    async def update(self, playlist, action, **fields):
        return await self.client.patch('/api/playlists/' + playlist['id'],
            json={'version': playlist['version'], 'action': action, **fields})

    async def test_admin_access_and_navigation(self):
        page = await self.client.get('/playlists')
        self.assertEqual(page.status, 200)
        self.assertIn('New playlist', await page.text())
        self.assertIn('/playlists', build_page('Admin', '', role='admin').text)
        self.assertNotIn('/playlists', build_page('User', '', role='user').text)
        for auth in ((None, None), ('user', 7)):
            with patch.object(routes, 'get_auth', AsyncMock(return_value=auth)), \
                 patch.object(search_api, 'get_user_role', AsyncMock(return_value=auth)):
                self.assertEqual((await self.client.get('/playlists', allow_redirects=False)).status, 302)
                for method, url in [('get', '/api/playlists'), ('post', '/api/playlists'),
                                    ('get', '/api/playlists/' + str(ObjectId())),
                                    ('patch', '/api/playlists/' + str(ObjectId())),
                                    ('delete', '/api/playlists/' + str(ObjectId()))]:
                    self.assertEqual((await getattr(self.client, method)(url)).status, 403)

    async def test_create_add_reorder_remove_delete(self):
        playlist = await self.create('<b>Cinema</b>')
        first = await self.update(playlist, 'add', file_id='one')
        self.assertEqual(first.status, 200)
        playlist['version'] = (await first.json())['version']
        second = await self.update(playlist, 'add', file_id='two')
        playlist['version'] = (await second.json())['version']
        duplicate = await self.update(playlist, 'add', file_id='two')
        self.assertEqual(duplicate.status, 409)
        self.assertEqual((await self.update(playlist, 'add', file_id='not-in-db')).status, 404)
        detail = await (await self.client.get('/api/playlists/' + playlist['id'])).json()
        self.assertEqual([x['file_id'] for x in detail['items']], ['one', 'two'])
        self.assertEqual([x['res'] for x in detail['items']], ['720p', '1080p'])
        self.assertEqual([x['raw_collection'] for x in detail['items']], ['primary', 'cloud'])
        self.assertIn('file_id=one&col=primary', detail['items'][0]['tg_thumb'])
        self.assertIn('file_id=two&col=cloud', detail['items'][1]['tg_thumb'])
        moved = await self.update(playlist, 'reorder', file_ids=['two', 'one'])
        playlist['version'] = (await moved.json())['version']
        self.assertEqual((await self.update(playlist, 'reorder', file_ids=['two', 'two'])).status, 400)
        deleted = await self.update(playlist, 'remove', file_id='one')
        playlist['version'] = (await deleted.json())['version']
        self.assertEqual((await self.update(playlist, 'rename', name='New name')).status, 400)
        detail = await (await self.client.get('/api/playlists/' + playlist['id'])).json()
        self.assertEqual(detail['playlist']['name'], '<b>Cinema</b>')
        self.assertEqual([x['file_id'] for x in detail['items']], ['two'])
        response = await self.client.delete('/api/playlists/' + playlist['id'], json={'version': playlist['version']})
        self.assertEqual(response.status, 200)
        self.assertEqual(await self.files['primary'].count_documents({}), 1)
        self.assertEqual(await self.files['cloud'].count_documents({}), 1)
        self.assertEqual((await self.client.get('/api/playlists/' + playlist['id'])).status, 404)

    async def test_create_with_video_is_atomic_and_validated(self):
        response = await self.client.post('/api/playlists', json={'name': 'New with video', 'file_id': 'one'})
        self.assertEqual(response.status, 201)
        created = (await response.json())['playlist']
        self.assertEqual(created['count'], 1)
        self.assertEqual(created['version'], 1)
        detail = await (await self.client.get('/api/playlists/' + created['id'])).json()
        self.assertEqual([item['file_id'] for item in detail['items']], ['one'])
        self.assertEqual(await self.files['primary'].count_documents({}), 1)
        for fid, expected in [(None, 400), ('', 400), ({'$ne': None}, 400), ('missing', 404)]:
            result = await self.client.post('/api/playlists', json={'name': 'Invalid', 'file_id': fid})
            self.assertEqual(result.status, expected)
        with patch.object(self.files['primary'], 'find', side_effect=RuntimeError('offline')), \
             self.assertLogs('web.playlist_routes', level='ERROR'):
            result = await self.client.post('/api/playlists', json={'name': 'Offline', 'file_id': 'one'})
        self.assertEqual(result.status, 503)
        self.assertEqual(await self.db.Playlists.count_documents({}), 1)

    async def test_deleted_file_is_marked_unavailable_and_removable(self):
        playlist = await self.create()
        result = await self.update(playlist, 'add', file_id='one')
        playlist['version'] = (await result.json())['version']
        await self.files['primary'].delete_one({'_id': 'one'})
        detail = await (await self.client.get('/api/playlists/' + playlist['id'])).json()
        self.assertFalse(detail['items'][0]['available'])
        self.assertNotIn('tg_thumb', detail['items'][0])
        self.assertEqual((await self.update(playlist, 'remove', file_id='one')).status, 200)

    async def test_admins_share_playlist_and_stale_changes_do_not_overwrite(self):
        playlist = await self.create()
        with patch.object(search_api, 'get_user_role', AsyncMock(return_value=('admin', 2))):
            self.assertEqual((await self.client.get('/api/playlists/' + playlist['id'])).status, 200)
            result = await self.update(playlist, 'add', file_id='one')
        self.assertEqual(result.status, 200)
        stale = await self.update(playlist, 'add', file_id='two')
        self.assertEqual(stale.status, 409)
        self.assertEqual((await self.client.delete('/api/playlists/' + playlist['id'], json={'version': playlist['version']})).status, 409)
        detail = await (await self.client.get('/api/playlists/' + playlist['id'])).json()
        self.assertEqual([x['file_id'] for x in detail['items']], ['one'])

    async def test_concurrent_adds_one_succeeds_other_conflicts(self):
        playlist = await self.create()
        responses = await asyncio.gather(self.update(playlist, 'add', file_id='one'),
                                         self.update(playlist, 'add', file_id='two'))
        self.assertEqual(sorted(r.status for r in responses), [200, 409])
        detail = await (await self.client.get('/api/playlists/' + playlist['id'])).json()
        self.assertEqual(len(detail['items']), 1)

    async def test_invalid_input_and_limits(self):
        for value in ('', ' ', 'a'*121, None, {}):
            self.assertEqual((await self.client.post('/api/playlists', json={'name': value})).status, 400)
        self.assertEqual((await self.client.get('/api/playlists?offset=-1')).status, 400)
        self.assertEqual((await self.client.get('/api/playlists/bad')).status, 400)
        playlist = await self.create()
        for payload in ({'version': True, 'action': 'rename', 'name': 'x'},
                        {'version': 1, 'action': 'add', 'file_id': {'$ne': None}},
                        {'version': 1, 'action': 'reorder', 'file_ids': ['one']},
                        {'version': 1, 'action': 'other'}):
            self.assertEqual((await self.client.patch('/api/playlists/' + playlist['id'], json=payload)).status, 400)
        self.assertEqual((await self.client.delete('/api/playlists/' + playlist['id'], data='invalid', headers={'Content-Type':'application/json'})).status, 400)
        await self.db.Playlists.update_one({'_id': ObjectId(playlist['id'])}, {'$set': {'file_ids': [f'f{i}' for i in range(routes.MAX_ITEMS)]}})
        self.assertEqual((await self.update(playlist, 'add', file_id='one')).status, 400)

    async def test_database_failures_do_not_look_like_missing_files(self):
        playlist = await self.create()
        with patch.object(self.files['primary'], 'find', side_effect=RuntimeError('offline')), \
             self.assertLogs('web.playlist_routes', level='ERROR'):
            result = await self.update(playlist, 'add', file_id='one')
        self.assertEqual(result.status, 503)
        self.assertEqual((await self.db.Playlists.find_one({'_id': ObjectId(playlist['id'])}))['file_ids'], [])

    async def test_playlist_pagination(self):
        await self.db.Playlists.insert_many([{'name': str(i), 'file_ids': [], 'version': 1,
                                               'updated_at': i} for i in range(53)])
        first = await (await self.client.get('/api/playlists')).json()
        second = await (await self.client.get('/api/playlists?offset=50')).json()
        self.assertEqual((len(first['playlists']), first['next_offset'], len(second['playlists']), second['next_offset']), (50, 50, 3, None))
        self.assertEqual(len({p['id'] for p in first['playlists'] + second['playlists']}), 53)

    async def test_search_names_literal_case_insensitive_and_paginated(self):
        await self.db.Playlists.insert_many([
            {'name': f'Film [HD] {i}', 'file_ids': [], 'version': 1, 'updated_at': i}
            for i in range(53)
        ] + [{'name': 'Film XHDX', 'file_ids': [], 'version': 1, 'updated_at': 100}])
        first = await (await self.client.get('/api/playlists', params={'q': ' [hd] '})).json()
        second = await (await self.client.get('/api/playlists', params={'q': '[HD]', 'offset': 50})).json()
        self.assertEqual((len(first['playlists']), first['next_offset'], len(second['playlists']), second['next_offset']), (50, 50, 3, None))
        self.assertTrue(all('[HD]' in item['name'] for item in first['playlists'] + second['playlists']))
        self.assertEqual(len({p['id'] for p in first['playlists'] + second['playlists']}), 53)
        empty = await (await self.client.get('/api/playlists', params={'q': 'absent'})).json()
        self.assertEqual(empty['playlists'], [])
        self.assertEqual((await self.client.get('/api/playlists', params={'q': 'x' * 121})).status, 400)
        self.assertEqual(len((await (await self.client.get('/api/playlists', params={'q': ' '})).json())['playlists']), 50)

    async def test_master_is_authoritative_for_hidden_or_removed_files(self):
        master = self.db.Master
        self.files['master'] = master
        playlist = await self.create()
        # A source copy alone must not bring back a file hidden from Master.
        self.assertEqual((await self.update(playlist, 'add', file_id='one')).status, 404)
        await master.insert_one({'_id': 'one', 'file_name': 'Visible'})
        added = await self.update(playlist, 'add', file_id='one')
        self.assertEqual(added.status, 200)
        visible = await (await self.client.get('/api/playlists/' + playlist['id'])).json()
        self.assertEqual(visible['items'][0]['raw_collection'], 'master')
        self.assertIn('col=master', visible['items'][0]['tg_thumb'])
        await master.delete_one({'_id': 'one'})
        detail = await (await self.client.get('/api/playlists/' + playlist['id'])).json()
        self.assertFalse(detail['items'][0]['available'])

    async def test_playlist_covers_follow_order_skip_missing_and_use_source(self):
        playlist = await self.create('Covers')
        for fid in ('one', 'two'):
            response = await self.update(playlist, 'add', file_id=fid)
            playlist['version'] = (await response.json())['version']
        empty = await self.create('Empty')
        listing = await (await self.client.get('/api/playlists')).json()
        cards = {item['id']: item for item in listing['playlists']}
        self.assertIn('file_id=one&col=primary', cards[playlist['id']]['cover'])
        self.assertEqual(cards[empty['id']]['cover'], '')
        moved = await self.update(playlist, 'reorder', file_ids=['two', 'one'])
        playlist['version'] = (await moved.json())['version']
        listing = await (await self.client.get('/api/playlists')).json()
        cards = {item['id']: item for item in listing['playlists']}
        self.assertIn('file_id=two&col=cloud', cards[playlist['id']]['cover'])
        await self.files['cloud'].delete_one({'_id': 'two'})
        listing = await (await self.client.get('/api/playlists')).json()
        cards = {item['id']: item for item in listing['playlists']}
        self.assertIn('file_id=one&col=primary', cards[playlist['id']]['cover'])
        await self.files['primary'].update_one({'_id': 'one'}, {'$set': {'thumb_url': 'NO_THUMB'}})
        listing = await (await self.client.get('/api/playlists')).json()
        cards = {item['id']: item for item in listing['playlists']}
        self.assertEqual(cards[playlist['id']]['cover'], '')

    async def test_cover_reads_are_batched_and_can_be_omitted(self):
        playlist = await self.create()
        missing = [f'missing-{i}' for i in range(22)]
        await self.db.Playlists.update_one({'_id': ObjectId(playlist['id'])}, {'$set': {'file_ids': missing + ['one']}})
        with patch.object(routes, '_file_docs', AsyncMock(wraps=routes._file_docs)) as read:
            listing = await (await self.client.get('/api/playlists')).json()
            self.assertIn('file_id=one', listing['playlists'][0]['cover'])
            self.assertEqual(read.await_count, 3)
            self.assertTrue(all(len(call.args[0]) <= 1000 for call in read.await_args_list))
        with patch.object(routes, '_file_docs', AsyncMock(side_effect=RuntimeError('offline'))) as read:
            response = await self.client.get('/api/playlists?covers=0')
            self.assertEqual(response.status, 200)
            self.assertEqual((await response.json())['playlists'][0]['cover'], '')
            read.assert_not_awaited()
        with patch.object(routes, '_file_docs', AsyncMock(side_effect=RuntimeError('offline'))), \
             self.assertLogs('web.playlist_routes', level='WARNING'):
            response = await self.client.get('/api/playlists')
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())['playlists'][0]['cover'], '')

    async def test_telegram_init_data_admin_auth_for_picker_apis(self):
        payload = {'auth_date': str(int(time.time())), 'user': json.dumps({'id': 1})}
        check = '\n'.join(f'{k}={v}' for k, v in sorted(payload.items()))
        secret = hmac.new(b'WebAppData', search_api.BOT_TOKEN.encode(), hashlib.sha256).digest()
        payload['hash'] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        signed = urlencode(payload)
        with patch.object(search_api, 'get_user_role', new=real_get_user_role), \
             patch.object(search_api, 'ADMINS', [1]):
            response = await self.client.get('/api/playlists', headers={'X-Telegram-Init-Data': signed})
            self.assertEqual(response.status, 200)
            response = await self.client.post('/api/playlists', headers={'X-Telegram-Init-Data': signed}, json={'name': 'Telegram', 'file_id': 'one'})
            self.assertEqual(response.status, 201)
            self.assertEqual((await response.json())['playlist']['count'], 1)
            payload['hash'] = '0' * 64
            response = await self.client.get('/api/playlists', headers={'X-Telegram-Init-Data': urlencode(payload)})
            self.assertEqual(response.status, 403)
            response = await self.client.post('/api/playlists', headers={'X-Telegram-Init-Data': urlencode(payload)}, json={'name': 'Denied', 'file_id': 'one'})
            self.assertEqual(response.status, 403)
