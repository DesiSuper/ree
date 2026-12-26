"""Isolated in-memory fixture for the Recycle Bin conflict browser test."""
import os
import sys
from pathlib import Path

for key, value in {
    'API_ID': '1', 'API_HASH': 'test', 'BOT_TOKEN': '1:test', 'ADMINS': '1',
    'LOG_CHANNEL': '-1001', 'BIN_CHANNEL': '-1002',
    'DATABASE_URL': 'mongodb://localhost:27017', 'URL': 'https://example.com',
}.items():
    os.environ.setdefault(key, value)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aiohttp import web
from mongomock_motor import AsyncMongoMockClient
from database import ia_filterdb as db
from web import recycle_routes as recycle
from web import search_api

store = AsyncMongoMockClient().recycle_ui
cols = {name: store[name.title()] for name in ('primary', 'cloud', 'archive', 'master')}
db.FILE_COLLECTIONS = cols
db.COLLECTIONS = {**cols, 'actors': store.Actors}
db.recycle_bin = store.RecycleBin
db.groups = store.QualityGroups
search_api.FILE_COLLECTIONS = cols
search_api.COLLECTIONS = db.COLLECTIONS
search_api.groups = db.groups


async def admin(_req):
    return 'admin', 1


recycle.get_auth = admin
search_api.get_user_role = admin

if os.environ.get('ACTIVE_PLAY_FIXTURE') == '1':
    async def fixture_tunnel(_ref, _mode, **_kwargs):
        return '/download/123?e=1&s=fixture&inline=1'
    search_api._tunnel_stream = fixture_tunnel

# One transient failure exercises the browser's retry of a partially restored file.
_original_mirror = db._restore_source_mirror
_fail_partial_once = True


async def _fixture_mirror(restored, source_col, **kwargs):
    global _fail_partial_once
    if restored.get('_id') == 'partial' and _fail_partial_once:
        _fail_partial_once = False
        raise RuntimeError('Fixture transient mirror failure')
    return await _original_mirror(restored, source_col, **kwargs)


db._restore_source_mirror = _fixture_mirror


async def seed(_app):
    await db.recycle_bin.create_index([('source_col', 1), ('file_id', 1)], unique=True)
    if os.environ.get('ACTIVE_PLAY_FIXTURE') == '1':
        doc = {'_id': 'active', 'file_name': 'Active <film>', 'file_ref': 'primary-ref',
               'caption': 'caption', db.RESOLUTION_FAILURE_FIELD: True}
        await cols['primary'].insert_one(doc)
        await cols['master'].insert_one({**doc, 'sources': ['primary', 'cloud']})
        await cols['cloud'].insert_one({**doc, 'file_name': 'Cloud <film>', 'file_ref': 'cloud-ref'})
        await db.recycle_bin.insert_one({'source_col': 'primary', 'file_id': 'deleted', 'file_name': 'Deleted film',
                                        'original': {'_id': 'deleted', 'file_name': 'Deleted film', 'file_ref': 'bin-ref'},
                                        'deleted_at': 1})
        return
    if os.environ.get('RESOLUTION_FAILED_FIXTURE') == '1':
        for index in range(26):
            fid = 'failed%02d' % index
            doc = {'_id': fid, 'file_name': 'Failed <film> %02d' % index,
                   'caption': 'Tag & quote "yes"', 'file_ref': 'ref', 'file_type': 'video',
                   db.RESOLUTION_FAILURE_FIELD: True}
            await cols['primary'].insert_one(doc)
            await cols['master'].insert_one({**doc, 'sources': ['primary']})
        return
    if os.environ.get('ACTIVE_BULK_FIXTURE') == '1':
        for index in range(30):
            fid = 'active%02d' % index
            doc = {'_id': fid, 'file_name': 'Active test %02d' % index, 'file_ref': 'ref', 'caption': 'library search tag'}
            await cols['primary'].insert_one(doc)
            await cols['master'].insert_one({**doc, 'sources': ['primary']})
        doc = {'_id': 'active00', 'file_name': 'Cloud copy', 'file_ref': 'cloud-ref'}
        await cols['cloud'].insert_one(doc)
        await cols['master'].update_one({'_id': 'active00'}, {'$addToSet': {'sources': 'cloud'}})
        return
    if os.environ.get('RECYCLE_BULK_FIXTURE') == '1':
        for index in range(30):
            fid = 'bulk%02d' % index
            original = {'_id': fid, 'file_name': 'Bulk test %02d' % index, 'file_ref': 'ref'}
            await db.recycle_bin.insert_one({'source_col': 'primary', 'file_id': fid, 'file_name': original['file_name'],
                                             'original': original, 'deleted_at': index})
        await cols['primary'].insert_one({'_id': 'bulk00', 'file_name': 'Existing copy', 'file_ref': 'new'})
        return
    for fid, live in (('replace', True), ('purge', True), ('restore', False), ('discard', True), ('partial', False)):
        old = {'_id': fid, 'file_name': 'Old ' + fid, 'file_ref': 'old-ref', 'file_size': 1000}
        await db.recycle_bin.insert_one({'source_col': 'primary', 'file_id': fid, 'file_name': old['file_name'],
                                         'original': old, 'deleted_at': 1})
        if live:
            current = {'_id': fid, 'file_name': 'New <' + fid + '>', 'file_ref': 'new-ref', 'file_size': 2000}
            await cols['primary'].insert_one(current)
            await cols['master'].insert_one({**current, 'sources': ['primary']})
    await cols['cloud'].insert_one({'_id': 'replace', 'file_name': 'Other collection', 'file_ref': 'cloud-ref'})


async def state(_req):
    async def get(col, fid):
        doc = await col.find_one({'_id': fid})
        return None if not doc else {'name': doc.get('file_name'), 'ref': doc.get('file_ref')}
    return web.json_response({
        'primary_replace': await get(cols['primary'], 'replace'),
        'master_replace': await get(cols['master'], 'replace'),
        'cloud_replace': await get(cols['cloud'], 'replace'),
        'primary_purge': await get(cols['primary'], 'purge'),
        'primary_restore': await get(cols['primary'], 'restore'),
        'primary_partial': await get(cols['primary'], 'partial'),
        'bin_ids': sorted([d['file_id'] async for d in db.recycle_bin.find({})]),
        'active_primary': sorted([d['_id'] async for d in cols['primary'].find({})]),
        'active_cloud': sorted([d['_id'] async for d in cols['cloud'].find({})]),
        'active_master': sorted([d['_id'] async for d in cols['master'].find({})]),
    })


app = web.Application()
app.add_routes(recycle.recycle_routes)
app.add_routes(search_api.search_routes)
app.router.add_get('/fixture/state', state)
app.on_startup.append(seed)
web.run_app(app, host='0.0.0.0', port=int(os.environ.get('ALL2_UI_PORT', '8779')), print=None)
