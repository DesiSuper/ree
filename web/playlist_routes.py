"""Admin-only shared playlists of individually selected library files."""
import logging
import re
import time

from aiohttp import web
from bson import ObjectId
from web.web_assets import build_page, fast_json, get_auth, DEFAULT_MEDIA_MODE
from web import search_api
from web.playlist_page import playlist_page_body

logger = logging.getLogger(__name__)
playlist_routes = web.RouteTableDef()
playlists = search_api.filter_db['Playlists']
MAX_ITEMS = 500
PAGE_SIZE = 50


def _json(data, status=200):
    return web.json_response(data, status=status, dumps=fast_json, headers={'Cache-Control': 'no-store'})


def _oid(raw):
    try:
        return ObjectId(str(raw))
    except Exception:
        return None


def _name(value):
    if not isinstance(value, str):
        return ''
    value = value.strip()
    return value if value and len(value) <= 120 else ''


def _valid_file_id(value):
    return isinstance(value, str) and 0 < len(value) <= 512 and value == value.strip()


async def _file_docs(ids):
    """Read live library files, failing closed if a collection read fails."""
    remaining, docs = set(ids), {}
    columns = search_api.FILE_COLLECTIONS
    # Master is the authoritative visible library when present. Falling back to
    # source copies would resurrect files hidden from the library/recycle bin.
    names = ('master',) if 'master' in columns else tuple(columns)
    for name in names:
        if not remaining:
            break
        async for doc in columns[name].find({'_id': {'$in': list(remaining)}}, search_api.FILE_PROJECTION):
            doc['source_col'] = name
            docs[doc['_id']] = doc
            remaining.discard(doc['_id'])
    return docs


async def _playlist_covers(docs):
    """Return the first visible, thumbnail-capable video of each playlist.

    Most lists are resolved in one read. Missing/deleted members are inspected
    in bounded batches, so a page cannot create an unbounded MongoDB $in query.
    """
    pending = {str(doc['_id']): (doc.get('file_ids') or [], 0)
               for doc in docs if doc.get('file_ids')}
    covers = {}
    window = 1
    while pending:
        candidates = {key: ids[pos:pos + window] for key, (ids, pos) in pending.items()}
        ids = list({fid for values in candidates.values() for fid in values})
        found = await _file_docs(ids)
        rows = {row['file_id']: row for row in search_api._build_results_list(
            [doc for doc in found.values() if doc.get('thumb_url') != 'NO_THUMB'], 'tg')}
        remaining = {}
        for key, (file_ids, pos) in pending.items():
            cover = next((rows[fid]['tg_thumb'] for fid in candidates[key] if fid in rows), '')
            if cover:
                covers[key] = cover
            elif pos + window < len(file_ids):
                remaining[key] = (file_ids, pos + window)
        pending = remaining
        window = 20
    return covers


def _summary(doc):
    return {'id': str(doc['_id']), 'name': str(doc.get('name') or ''),
            'count': len(doc.get('file_ids') or []), 'version': doc['version']}


@playlist_routes.get('/playlists')
async def playlists_page(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        raise web.HTTPFound('/dashboard')
    return build_page('Playlists', playlist_page_body(DEFAULT_MEDIA_MODE), '', 'playlists', role)


@playlist_routes.get('/api/playlists')
async def list_playlists(req):
    role, _ = await search_api.get_user_role(req)
    if role != 'admin':
        return _json({'error': 'Admin only.'}, 403)
    try:
        offset = int(req.query.get('offset', '0'))
        if offset < 0 or offset > 1_000_000:
            raise ValueError
    except ValueError:
        return _json({'error': 'Invalid offset.'}, 400)
    query = req.query.get('q', '').strip()
    if len(query) > 120:
        return _json({'error': 'Search is too long.'}, 400)
    name_filter = {'name': {'$regex': re.escape(query), '$options': 'i'}} if query else {}
    try:
        docs = await playlists.find(name_filter).sort([('updated_at', -1), ('_id', -1)]).skip(offset).limit(PAGE_SIZE + 1).to_list(length=PAGE_SIZE + 1)
        page = docs[:PAGE_SIZE]
        try:
            covers = await _playlist_covers(page) if req.query.get('covers') != '0' else {}
        except Exception:
            # Playlist management remains usable when the file library is offline.
            logger.warning('Could not load playlist covers', exc_info=True)
            covers = {}
        return _json({'playlists': [dict(_summary(p), cover=covers.get(str(p['_id']), '')) for p in page],
                      'next_offset': offset + PAGE_SIZE if len(docs) > PAGE_SIZE else None})
    except Exception:
        logger.exception('Could not list playlists')
        return _json({'error': 'Could not load playlists. Please retry.'}, 503)


@playlist_routes.post('/api/playlists')
async def create_playlist(req):
    role, uid = await search_api.get_user_role(req)
    if role != 'admin':
        return _json({'error': 'Admin only.'}, 403)
    try:
        data = await req.json()
    except Exception:
        return _json({'error': 'Invalid request.'}, 400)
    name = _name(data.get('name')) if isinstance(data, dict) else ''
    if not name:
        return _json({'error': 'Enter a playlist name (up to 120 characters).'}, 400)
    file_ids = []
    if 'file_id' in data:
        fid = data['file_id']
        if not _valid_file_id(fid):
            return _json({'error': 'Invalid video.'}, 400)
        try:
            if fid not in await _file_docs([fid]):
                return _json({'error': 'Video not found in the library.'}, 404)
        except Exception:
            logger.exception('Could not validate playlist video')
            return _json({'error': 'Could not validate video. Please retry.'}, 503)
        file_ids = [fid]
    now = time.time()
    doc = {'name': name, 'file_ids': file_ids, 'version': 1, 'created_at': now, 'updated_at': now, 'created_by': uid}
    try:
        result = await playlists.insert_one(doc)
        doc['_id'] = result.inserted_id
        return _json({'playlist': _summary(doc)}, 201)
    except Exception:
        logger.exception('Could not create playlist')
        return _json({'error': 'Could not create playlist. Check before retrying.'}, 503)


@playlist_routes.get('/api/playlists/{playlist_id}')
async def get_playlist(req):
    role, _ = await search_api.get_user_role(req)
    if role != 'admin':
        return _json({'error': 'Admin only.'}, 403)
    oid = _oid(req.match_info['playlist_id'])
    if not oid:
        return _json({'error': 'Invalid playlist.'}, 400)
    try:
        doc = await playlists.find_one({'_id': oid})
        if not doc:
            return _json({'error': 'Playlist not found.'}, 404)
        ids = doc.get('file_ids') or []
        docs = await _file_docs(ids)
        results = {row['file_id']: row for row in search_api._build_results_list(list(docs.values()), 'tg')}
        items = [{'file_id': fid, 'name': str(results[fid].get('name') or 'Untitled video'),
                  'size': results[fid].get('size', ''), 'duration': results[fid].get('duration', ''),
                  'res': results[fid].get('res', ''), 'raw_collection': results[fid].get('raw_collection', 'primary'),
                  'tg_thumb': results[fid].get('tg_thumb', ''), 'available': True}
                 if fid in results else {'file_id': fid, 'name': 'Unavailable video', 'available': False}
                 for fid in ids]
        return _json({'playlist': _summary(doc), 'items': items})
    except Exception:
        logger.exception('Could not load playlist')
        return _json({'error': 'Could not load playlist. Please retry.'}, 503)


@playlist_routes.patch('/api/playlists/{playlist_id}')
async def update_playlist(req):
    role, _ = await search_api.get_user_role(req)
    if role != 'admin':
        return _json({'error': 'Admin only.'}, 403)
    oid = _oid(req.match_info['playlist_id'])
    if not oid:
        return _json({'error': 'Invalid playlist.'}, 400)
    try:
        data = await req.json()
    except Exception:
        return _json({'error': 'Invalid request.'}, 400)
    if not isinstance(data, dict) or not isinstance(data.get('version'), int) or isinstance(data.get('version'), bool):
        return _json({'error': 'Invalid playlist version.'}, 400)
    try:
        doc = await playlists.find_one({'_id': oid})
        if not doc:
            return _json({'error': 'Playlist not found.'}, 404)
        if doc['version'] != data['version']:
            return _json({'error': 'Playlist changed. Reload and try again.'}, 409)
        ids = list(doc.get('file_ids') or [])
        action = data.get('action')
        if action == 'add':
            fid = data.get('file_id')
            if not _valid_file_id(fid):
                return _json({'error': 'Invalid video.'}, 400)
            if fid in ids:
                return _json({'error': 'This video is already in the playlist.'}, 409)
            if len(ids) >= MAX_ITEMS:
                return _json({'error': 'This playlist is full (500 videos).'}, 400)
            if fid not in await _file_docs([fid]):
                return _json({'error': 'Video not found in the library.'}, 404)
            fields = {'file_ids': ids + [fid]}
        elif action == 'remove':
            fid = data.get('file_id')
            if not _valid_file_id(fid) or fid not in ids:
                return _json({'error': 'Video not in this playlist.'}, 404)
            fields = {'file_ids': [value for value in ids if value != fid]}
        elif action == 'reorder':
            wanted = data.get('file_ids')
            if (not isinstance(wanted, list) or len(wanted) != len(ids)
                    or any(not _valid_file_id(fid) for fid in wanted)
                    or len(set(wanted)) != len(wanted) or set(wanted) != set(ids)):
                return _json({'error': 'Order must contain exactly the playlist videos.'}, 400)
            fields = {'file_ids': wanted}
        else:
            return _json({'error': 'Unknown playlist action.'}, 400)
        fields.update({'version': doc['version'] + 1, 'updated_at': time.time()})
        result = await playlists.update_one({'_id': oid, 'version': doc['version']}, {'$set': fields})
        if not result.matched_count:
            return _json({'error': 'Playlist changed. Reload and try again.'}, 409)
        return _json({'success': True, 'version': fields['version']})
    except Exception:
        logger.exception('Could not update playlist')
        return _json({'error': 'Could not update playlist. Refresh before retrying.'}, 503)


@playlist_routes.delete('/api/playlists/{playlist_id}')
async def delete_playlist(req):
    role, _ = await search_api.get_user_role(req)
    if role != 'admin':
        return _json({'error': 'Admin only.'}, 403)
    oid = _oid(req.match_info['playlist_id'])
    if not oid:
        return _json({'error': 'Invalid playlist.'}, 400)
    try:
        data = await req.json()
    except Exception:
        return _json({'error': 'Invalid request.'}, 400)
    version = data.get('version') if isinstance(data, dict) else None
    if not isinstance(version, int) or isinstance(version, bool):
        return _json({'error': 'Invalid playlist version.'}, 400)
    try:
        result = await playlists.delete_one({'_id': oid, 'version': version})
        if not result.deleted_count:
            return _json({'error': 'Playlist changed or no longer exists. Reload and try again.'}, 409)
        return _json({'success': True})
    except Exception:
        logger.exception('Could not delete playlist')
        return _json({'error': 'Could not delete playlist. Refresh before retrying.'}, 503)
