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

store = AsyncMongoMockClient().recycle_ui
cols = {name: store[name.title()] for name in ('primary', 'cloud', 'archive', 'master')}
db.FILE_COLLECTIONS = cols
db.COLLECTIONS = {**cols, 'actors': store.Actors}
db.recycle_bin = store.RecycleBin
db.groups = store.QualityGroups


async def admin(_req):
    return 'admin', 1


recycle.get_auth = admin


async def seed(_app):
    await db.recycle_bin.create_index([('source_col', 1), ('file_id', 1)], unique=True)
    for fid, live in (('replace', True), ('purge', True), ('restore', False)):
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
        'bin_ids': sorted([d['file_id'] async for d in db.recycle_bin.find({})]),
    })


app = web.Application()
app.add_routes(recycle.recycle_routes)
app.router.add_get('/fixture/state', state)
app.on_startup.append(seed)
web.run_app(app, host='0.0.0.0', port=int(os.environ.get('ALL2_UI_PORT', '8779')), print=None)
