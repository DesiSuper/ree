import io, time, html, re, hashlib
from urllib.parse import urlencode, urlsplit
import asyncio
import aiohttp
from aiohttp import web
from bson.objectid import ObjectId
from pymongo.errors import DuplicateKeyError
from utils import temp
from info import MEDIA_STORAGE_CHANNEL
from database.ia_filterdb import posts as posts_col
from web.web_assets import build_page, get_auth, fast_json, DIRECTORY_CSS, DEFAULT_CATALOG_MODE
from web.post_editor import build_post_editor, post_image_src
from web.catalog_cards import render_catalog_card
from web.catalog_search import CATALOG_PAGE_SIZE, catalog_page
from web import search_api
from web.grouping import group_type, order_series

post_routes = web.RouteTableDef()

async def fetch_direct_ibb_url(session, url):
    url = url.strip()
    if not url: return None
    try:
        parsed = urlsplit(url)
        is_ibb_page = (parsed.scheme.lower() == "https" and
                       parsed.hostname in ("ibb.co", "www.ibb.co") and
                       parsed.username is None and parsed.password is None and
                       parsed.port in (None, 443))
    except ValueError:
        is_ibb_page = False
    if is_ibb_page:
        try:
            async with session.get(url, timeout=10, allow_redirects=False) as resp:
                if resp.status == 200:
                    html_content = await resp.text()
                    match = re.search(r'<meta property="og:image" content="([^"]+)"', html_content)
                    if match: return match.group(1)
        except Exception: pass
    return url

async def convert_all_ibb_links(urls):
    async with aiohttp.ClientSession() as session:
        tasks = [fetch_direct_ibb_url(session, u) for u in urls if u.strip()]
        results = await asyncio.gather(*tasks)
        return [r for r in results if r]

@post_routes.get('/admin/create_post')
async def create_post_page(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.HTTPFound('/dashboard')
    body = build_post_editor(err=req.query.get('err', ''), msg=req.query.get('msg', ''))
    return build_page("Create Post", body, "", "posts", role)


async def _post_group_snapshot(group):
    """Build the same editable snapshot for single and bulk post creation."""
    gid = str(group['_id'])
    ids = list(dict.fromkeys(str(fid) for fid in (group.get('file_ids') or []) if fid))
    if len(ids) > 1000:
        raise ValueError('This group has more than 1000 files; add files manually instead.')
    remaining, docs, doc_sources = set(ids), {}, {}
    columns = search_api.FILE_COLLECTIONS
    # Prefer the canonical Master record, then find any missing source copies.
    for name in sorted(columns, key=lambda value: value != 'master'):
        if not remaining:
            break
        async for doc in columns[name].find({'_id': {'$in': list(remaining)}}, search_api.FILE_PROJECTION):
            docs[doc['_id']] = doc
            doc_sources[doc['_id']] = name
            remaining.discard(doc['_id'])
    live = [{'file_id': fid, 'name': str(docs[fid].get('file_name') or 'Untitled file')}
            for fid in ids if fid in docs]
    kind = group_type(group)
    if kind == 'series':
        live = order_series(live, group)
    else:
        live.sort(key=lambda row: (search_api._switch_quality(docs[row['file_id']])[0], row['name'].casefold()))
    files = []
    for row in live:
        _, quality = search_api._switch_quality(docs[row['file_id']])
        heading = (row.get('episode_label') or row['name']) if kind == 'series' else 'Download Links'
        files.append({'file_id': row['file_id'], 'name': row['name'], 'heading': heading,
                      'label': quality or ('Play' if kind == 'series' else row['name'])})
    cover = str(group.get('thumb_url') or '')
    if not post_image_src(cover):
        cover = ''
        selected_fid, selected_col = group.get('thumb_fid'), group.get('thumb_col')
        if selected_fid in docs and selected_col in columns:
            # Respect the selected collection: its poster can differ from Master.
            selected_doc = await columns[selected_col].find_one(
                {'_id': selected_fid}, search_api.FILE_PROJECTION)
            if selected_doc:
                cover = str(selected_doc.get('thumb_url') or '')
                if not post_image_src(cover):
                    params = urlencode({'file_id': selected_fid, 'col': selected_col,
                                        'v': search_api._thumb_version(selected_doc)})
                    cover = '/api/thumb?' + params
        if not cover and live:
            # Match the dashboard's representative: first series item or
            # highest-quality version. The thumbnail endpoint can warm it later.
            if kind == 'series':
                choices = live
            else:
                known = [row for row in live if search_api._switch_quality(docs[row['file_id']])[0] < 10 ** 9]
                unknown = [row for row in live if search_api._switch_quality(docs[row['file_id']])[0] >= 10 ** 9]
                choices = list(reversed(known)) + unknown
            for row in choices:
                fid = row['file_id']
                doc = docs[fid]
                thumb = str(doc.get('thumb_url') or '')
                if post_image_src(thumb):
                    cover = thumb
                    break
                if thumb != 'NO_THUMB':
                    params = urlencode({'file_id': fid, 'col': doc_sources[fid],
                                        'v': search_api._thumb_version(doc)})
                    cover = '/api/thumb?' + params
                    break
    return {'group': {'id': gid, 'name': search_api._display_group_name(group, docs.values()),
                      'type': kind, 'cover': cover}, 'videos': files, 'missing': len(remaining)}


@post_routes.get('/api/post/group')
async def api_post_group(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.json_response({'error': 'Admin only.'}, status=403, dumps=fast_json)
    gid = str(req.query.get('id') or '').strip().lstrip('#')
    if not re.fullmatch(r'[0-9]{1,64}', gid):
        return web.json_response({'error': 'Invalid group number.'}, status=400, dumps=fast_json)
    try:
        group = await search_api.groups.find_one({'_id': gid})
        if not group:
            return web.json_response({'error': 'Group not found. Search again.'}, status=404, dumps=fast_json)
        data = await _post_group_snapshot(group)
        return web.json_response(data, dumps=fast_json, headers={'Cache-Control': 'no-store'})
    except ValueError as exc:
        return web.json_response({'error': str(exc)}, status=400, dumps=fast_json)
    except Exception:
        search_api.logger.exception('Could not prepare post group')
        return web.json_response({'error': 'Could not load the group. Please retry.'}, status=503, dumps=fast_json)

BULK_POST_PAGE_SIZE = 50
BULK_POST_LIMIT = 25
POST_CATEGORIES = {'Movies', 'Web Series', 'App Video', 'Porn'}


def _group_post_id(gid):
    # The Mongo _id unique index makes simultaneous attempts and retries safe,
    # without depending on a separately-created index or a process-local lock.
    return ObjectId(hashlib.sha256(('group-post-v1:' + gid).encode()).digest()[:12])


@post_routes.get('/admin/bulk_posts')
async def bulk_posts_page(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.HTTPFound('/dashboard')
    from web.bulk_post_editor import build_bulk_post_editor
    return build_page('Group posts', build_bulk_post_editor(), '', 'posts', role)


@post_routes.get('/api/post/bulk/groups')
async def api_bulk_post_groups(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.json_response({'error': 'Admin only.'}, status=403, dumps=fast_json)
    after = str(req.query.get('after') or '')
    if after and not re.fullmatch(r'[0-9]{1,64}', after):
        return web.json_response({'error': 'Invalid cursor.'}, status=400, dumps=fast_json)
    try:
        flt = {'_id': {'$gt': after}} if after else {}
        groups = await search_api.groups.find(flt).sort('_id', 1).limit(BULK_POST_PAGE_SIZE + 1).to_list(length=BULK_POST_PAGE_SIZE + 1)
        page = groups[:BULK_POST_PAGE_SIZE]
        ids = [_group_post_id(str(group['_id'])) for group in page]
        existing = {p['_id']: p async for p in posts_col.find({'_id': {'$in': ids}}, {'source_group_id': 1})}
        rows = []
        for group in page:
            gid = str(group['_id'])
            prior = existing.get(_group_post_id(gid))
            rows.append({'id': gid, 'name': search_api._display_group_name(group), 'type': group_type(group),
                         'count': len(set(group.get('file_ids') or [])),
                         'signature': search_api._group_preview_signature(group),
                         'published': bool(prior and prior.get('source_group_id') == gid),
                         'conflict': bool(prior and prior.get('source_group_id') != gid)})
        return web.json_response({'groups': rows, 'next': str(page[-1]['_id']) if len(groups) > BULK_POST_PAGE_SIZE and page else ''},
                                 dumps=fast_json, headers={'Cache-Control': 'no-store'})
    except Exception:
        search_api.logger.exception('Could not list groups for bulk posts')
        return web.json_response({'error': 'Could not load groups. Please retry.'}, status=503, dumps=fast_json)


@post_routes.post('/api/post/bulk/publish')
async def api_bulk_post_publish(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.json_response({'error': 'Admin only.'}, status=403, dumps=fast_json)
    try:
        data = await req.json()
        items = data.get('groups') if isinstance(data, dict) else None
        if not isinstance(items, list) or not 1 <= len(items) <= BULK_POST_LIMIT:
            raise ValueError('Select 1 to 25 groups per request.')
        seen = set()
        for item in items:
            if not isinstance(item, dict):
                raise ValueError('Invalid group details.')
            gid, title, signature = (item.get(k) for k in ('id', 'title', 'signature'))
            category, description = item.get('category', ''), item.get('description', '')
            if not isinstance(gid, str) or not re.fullmatch(r'[0-9]{1,64}', gid) or gid in seen:
                raise ValueError('Invalid or duplicate group number.')
            if not isinstance(title, str) or not title.strip() or len(title) > 250:
                raise ValueError('Every group needs a title (up to 250 characters).')
            if not isinstance(category, str) or (category and category not in POST_CATEGORIES):
                raise ValueError('Invalid category.')
            if not isinstance(description, str) or len(description) > 4000:
                raise ValueError('Invalid description.')
            if not isinstance(signature, str) or not re.fullmatch(r'[0-9a-f]{64}', signature):
                raise ValueError('Group review expired. Reload and review the group again.')
            seen.add(gid)
    except (ValueError, TypeError):
        return web.json_response({'error': 'Invalid selection. Check the selected groups and titles.'}, status=400, dumps=fast_json)
    except Exception:
        return web.json_response({'error': 'Invalid request.'}, status=400, dumps=fast_json)

    results = []
    for item in items:
        gid = item['id']
        oid = _group_post_id(gid)
        try:
            prior = await posts_col.find_one({'_id': oid}, {'source_group_id': 1})
            if prior:
                if prior.get('source_group_id') != gid:
                    raise ValueError('Post ID conflict. Create this post manually.')
                results.append({'id': gid, 'status': 'exists', 'post_id': str(oid)})
                continue
            group = await search_api.groups.find_one({'_id': gid})
            if not group or search_api._group_preview_signature(group) != item['signature']:
                raise ValueError('Group changed or was deleted. Reload and review it again.')
            snapshot = await _post_group_snapshot(group)
            if snapshot['missing'] or not snapshot['videos']:
                raise ValueError('Group has missing files or no available videos. Review it manually.')
            # Re-read before writing so a group edited during file lookup is not silently used.
            fresh = await search_api.groups.find_one({'_id': gid})
            if not fresh or search_api._group_preview_signature(fresh) != item['signature']:
                raise ValueError('Group changed while loading. Reload and review it again.')
            post_data = {'_id': oid, 'source_group_id': gid, 'title': item['title'].strip(),
                         'description': item.get('description', '').strip(), 'category': item.get('category', ''),
                         'cover_image': snapshot['group']['cover'], 'screenshots': [], 'tags': [],
                         'videos': [{'file_id': v['file_id'], 'heading': v['heading'], 'custom_name': v['label']}
                                    for v in snapshot['videos']], 'created_at': int(time.time())}
            try:
                await posts_col.insert_one(post_data)
            except DuplicateKeyError:
                prior = await posts_col.find_one({'_id': oid}, {'source_group_id': 1})
                if not prior or prior.get('source_group_id') != gid:
                    raise ValueError('Post ID conflict. Create this post manually.')
                results.append({'id': gid, 'status': 'exists', 'post_id': str(oid)})
            else:
                results.append({'id': gid, 'status': 'created', 'post_id': str(oid)})
        except ValueError as exc:
            results.append({'id': gid, 'status': 'error', 'error': str(exc)})
        except Exception:
            search_api.logger.exception('Could not create post for group %s', gid)
            results.append({'id': gid, 'status': 'error', 'error': 'Could not create post. Retry this group.'})
    return web.json_response({'results': results}, dumps=fast_json, headers={'Cache-Control': 'no-store'})


@post_routes.get('/admin/edit_post/{id}')
async def edit_post_page(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        return web.HTTPFound('/dashboard')
    post_id = req.match_info['id']
    try:
        post = await posts_col.find_one({"_id": ObjectId(post_id)})
    except Exception:
        return web.HTTPFound('/posts?err=Invalid+post+ID')
    if not post:
        return web.HTTPFound('/posts?err=Post+not+found')
    body = build_post_editor(post, post_id, req.query.get('err', ''), req.query.get('msg', ''))
    return build_page("Edit Post", body, "", "posts", role)


async def process_multipart_post(req, action="publish"):
    reader = await req.multipart()
    post_data = {"title": "", "description": "", "cover_image": "", "category": "Movies", "screenshots": [], "videos": [], "tags": []}
    if action == "publish": post_data["created_at"] = int(time.time())

    screenshot_urls_raw = ""
    uploaded_screenshots = []
    temp_v_ids, temp_v_headings, temp_v_names = [], [], []
    post_id = None

    while True:
        part = await reader.next()
        if part is None: break
        p_name = part.name

        if p_name == 'post_id': post_id = (await part.read()).decode().strip()
        elif p_name == 'title': post_data["title"] = (await part.read()).decode().strip()
        elif p_name == 'description': post_data["description"] = (await part.read()).decode().strip()
        elif p_name == 'category': post_data["category"] = (await part.read()).decode().strip()
        elif p_name == 'tags': post_data["tags"] = [t.strip() for t in (await part.read()).decode().strip().split(",") if t.strip()]

        elif p_name == 'video_id': temp_v_ids.append((await part.read()).decode().strip())
        elif p_name == 'video_heading': temp_v_headings.append((await part.read()).decode().strip())
        elif p_name == 'video_name': temp_v_names.append((await part.read()).decode().strip())

        elif p_name == 'cover_url':
            url = (await part.read()).decode().strip()
            if url: post_data["cover_image"] = url
        elif p_name == 'cover_file' and part.filename:
            img_bytes = await part.read()
            if not img_bytes:
                raise ValueError('The selected cover image is empty.')
            with io.BytesIO(img_bytes) as img_buf:
                img_buf.name = "cover.jpg"
                msg = await temp.BOT.send_photo(chat_id=MEDIA_STORAGE_CHANNEL, photo=img_buf)
            if not msg or not msg.photo:
                raise RuntimeError('Cover image upload failed. Please retry.')
            tg_id = msg.photo.sizes[-1].file_id if hasattr(msg.photo, "sizes") and msg.photo.sizes else msg.photo.file_id
            post_data["cover_image"] = f"TG_ID:{tg_id}"
        elif p_name == 'screenshot_urls': screenshot_urls_raw = (await part.read()).decode().strip()
        elif p_name == 'screenshot_files' and part.filename:
            img_bytes = await part.read()
            if not img_bytes:
                raise ValueError('A selected screenshot is empty.')
            with io.BytesIO(img_bytes) as img_buf:
                img_buf.name = f"ss_{int(time.time())}.jpg"
                msg = await temp.BOT.send_photo(chat_id=MEDIA_STORAGE_CHANNEL, photo=img_buf)
            if not msg or not msg.photo:
                raise RuntimeError('Screenshot upload failed. Please retry.')
            tg_id = msg.photo.sizes[-1].file_id if hasattr(msg.photo, "sizes") and msg.photo.sizes else msg.photo.file_id
            uploaded_screenshots.append(f"TG_ID:{tg_id}")

    tasks = []
    if post_data["cover_image"] and "ibb.co" in post_data["cover_image"]:
        tasks.append(convert_all_ibb_links([post_data["cover_image"]]))

    raw_urls = []
    if screenshot_urls_raw:
        raw_urls = [u.strip() for u in screenshot_urls_raw.split('\n') if u.strip()]
        tasks.append(convert_all_ibb_links(raw_urls))

    if tasks:
        all_results = await asyncio.gather(*tasks)
        if len(tasks) == 1 and screenshot_urls_raw:
             post_data["screenshots"].extend(all_results[0])
        elif len(tasks) == 2:
             if all_results[0]: post_data["cover_image"] = all_results[0][0]
             post_data["screenshots"].extend(all_results[1])
        elif len(tasks) == 1 and not screenshot_urls_raw:
             if all_results[0]: post_data["cover_image"] = all_results[0][0]

    post_data["screenshots"].extend(uploaded_screenshots)
    if not post_data["title"] or (action == 'publish' and not post_data["description"]):
        raise ValueError('Title and description are required.')
    if not (len(temp_v_ids) == len(temp_v_headings) == len(temp_v_names)):
        raise ValueError('A selected video is incomplete. Check its episode and label.')
    for vid, vheading, vname in zip(temp_v_ids, temp_v_headings, temp_v_names):
        if not vid or not vname:
            raise ValueError('Each selected video needs a file and button label.')
        post_data["videos"].append({"file_id": vid, "heading": vheading or "Download Links", "custom_name": vname})

    return post_data, post_id

def _post_result(req, destination, error=None, status=400):
    if 'application/json' in req.headers.get('Accept', ''):
        return web.json_response({'error': error} if error else {'success': True, 'redirect': destination},
                                 status=status if error else 200, dumps=fast_json)
    if error:
        return web.HTTPFound(destination + '?' + urlencode({'err': error}))
    return web.HTTPFound(destination)


@post_routes.post('/api/post/publish')
async def api_publish_post(req):
    role, _ = await get_auth(req)
    if role != 'admin': return web.json_response({"error": "Unauthorized"}, status=403, dumps=fast_json)
    try:
        post_data, _ = await process_multipart_post(req, "publish")
        await posts_col.insert_one(post_data)
        return _post_result(req, '/posts?msg=Post+published+successfully!')
    except Exception as e:
        return _post_result(req, '/admin/create_post', str(e) or 'Could not publish the post.', 500)


@post_routes.post('/api/post/update')
async def api_update_post(req):
    role, _ = await get_auth(req)
    if role != 'admin':
        if 'application/json' in req.headers.get('Accept', ''):
            return _post_result(req, '/dashboard', 'Unauthorized', 403)
        return web.HTTPFound('/dashboard')
    try:
        post_data, post_id = await process_multipart_post(req, "update")
        if not post_id: return _post_result(req, '/posts', 'Missing post ID.')
        oid = ObjectId(post_id)
        old_post = await posts_col.find_one({"_id": oid})
        if not old_post: return _post_result(req, '/posts', 'Post not found.', 404)
        if not old_post.get('source_group_id') and not post_data.get('description'):
            return _post_result(req, '/posts', 'Title and description are required.')
        if not post_data.get("cover_image") and old_post.get("cover_image"):
            post_data["cover_image"] = old_post["cover_image"]
        result = await posts_col.update_one({"_id": oid}, {"$set": post_data})
        if not result.matched_count:
            return _post_result(req, '/posts', 'Post not found.', 404)
        return _post_result(req, f'/post/{post_id}?msg=Post+updated+successfully!')
    except Exception as e:
        return _post_result(req, '/posts', str(e) or 'Could not update the post.', 500)

@post_routes.post('/api/post/delete')
async def api_delete_post(req):
    role, _ = await get_auth(req)
    if role != 'admin': return web.json_response({"success": False})
    try:
        data = await req.json()
        await posts_col.delete_one({"_id": ObjectId(data.get('post_id'))})
        return web.json_response({"success": True})
    except: return web.json_response({"success": False})

@post_routes.get('/api/post/photo')
async def get_post_photo(req):
    role, _ = await get_auth(req)
    if role != "admin":
        return web.Response(status=403, headers={"Cache-Control": "no-store"})
    tg_id = req.query.get("id")
    if not tg_id: return web.Response(status=400)
    try:
        file_data = await temp.BOT.download_media(tg_id, in_memory=True)
        if not file_data: return web.Response(status=404)
        body_bytes = file_data.getvalue()
        file_data.close()
        return web.Response(body=body_bytes, content_type="image/jpeg", headers={"Cache-Control": "private, no-store"})
    except: return web.Response(status=500)

@post_routes.get('/posts')
async def posts_directory_page(req):
    role, tg_id = await get_auth(req)
    if not role: return web.HTTPFound('/login')

    all_posts, has_next_init = await catalog_page(posts_col, {})

    admin_btn = '''<button onclick="window.location.href='/admin/create_post'" style="background:var(--accent); color:#fff; border:none; padding:10px 15px; border-radius:8px; font-weight:800; cursor:pointer; font-size:13px; flex:1; min-width:130px; box-shadow:0 4px 15px rgba(229,9,20,0.3); transition:0.2s;">➕ Create</button>''' if role == 'admin' else ""
    if role == 'admin':
        admin_btn += '<button onclick="window.location.href=\'/admin/bulk_posts\'" style="background:var(--bg3);color:var(--text);border:1px solid var(--border);padding:10px 15px;border-radius:8px;font-weight:800;cursor:pointer;font-size:13px;flex:1;min-width:130px;">⚡ Group posts</button>'


    needs_details_option = ('<div class="cdd-item" onclick="pickPostCat(\'__needs_details\', \'Needs details\', event)">Needs details</div>'
                            if role == 'admin' else '')
    search_ui = f'''
    {DIRECTORY_CSS}
    
    <div class="search-box">
        <div class="s-row-1" id="postSearchRow">
            <input type="text" id="post_q" class="s-input" placeholder="Search movies, series, posts...">
            <span class="s-spinner" id="postSpinner"></span>
        </div>
        <div class="s-row-2">
            <div class="cdd-wrap" onclick="togglePostCDD('view', event)">
                <span id="post_view_lbl">{'📄 Text' if DEFAULT_CATALOG_MODE == 'text' else '🖼️ Poster'}</span> <span class="cdd-arrow" aria-hidden="true">▼</span>
                <div class="cdd-menu" id="post_view_menu">
                    <div class="cdd-item" onclick="pickPostView('poster', '🖼️ Poster', event)">🖼️ Poster</div>
                    <div class="cdd-item" onclick="pickPostView('text', '📄 Text', event)">📄 Text</div>
                </div>
            </div>
            <div class="cdd-wrap" onclick="togglePostCDD('cat', event)">
                <span id="post_cat_lbl">All</span> <span class="cdd-arrow" aria-hidden="true">▼</span>
                <div class="cdd-menu" id="post_cat_menu">
                    <div class="cdd-item" onclick="pickPostCat('All', 'All', event)">All</div>
                    <div class="cdd-item" onclick="pickPostCat('Movies', '🎬 Movies', event)">🎬 Movies</div>
                    <div class="cdd-item" onclick="pickPostCat('Web Series', '📺 Web Series', event)">📺 Web Series</div>
                    <div class="cdd-item" onclick="pickPostCat('App Video', '📱 App Video', event)">📱 App Video</div>
                    <div class="cdd-item" onclick="pickPostCat('Porn', '🔞 Porn', event)">🔞 Porn</div>
                    <div class="cdd-item" onclick="pickPostCat('Uncategorized', 'Uncategorized', event)">Uncategorized</div>
                    {needs_details_option}
                </div>
            </div>
            {admin_btn}
        </div>
    </div>
    '''

    post_items = ''.join(render_catalog_card(p, 'post') for p in all_posts)

    grid_mode_cls = ' grid-text-mode' if DEFAULT_CATALOG_MODE == 'text' else ''
    empty_grid = '<div style="grid-column:1/-1;text-align:center;padding:60px 20px;color:var(--muted);">No posts found.</div>'
    initial_grid = f'<div id="post_grid_container" class="dir-grid{grid_mode_cls}">{post_items or empty_grid}</div>'

    has_nxt_str = "true" if has_next_init else "false"

    js_logic = f'''
    <div class="pg-bar" id="post_pg_box" style="display:none;">
        <button class="pg-btn" id="post_pBtn" onclick="prevPost()" disabled>Previous</button>
        <span class="pg-info" id="post_pgInfo">Page 1</span>
        <button class="pg-btn" id="post_nBtn" onclick="nextPost()">Next</button>
    </div>

    <script>
    var pOff = 0, pLim = {CATALOG_PAGE_SIZE}, pPage = 1;
    var postReqId = 0;
    var pNext = {has_nxt_str};
    var currentPCat = 'All'; var currentPView = MediaView.get('{DEFAULT_CATALOG_MODE}');
    var lastPQ = "", lastPCat = "All", lastPView = "{DEFAULT_CATALOG_MODE}", lastPOff = 0;

    document.addEventListener("DOMContentLoaded", () => {{
        if(sessionStorage.getItem('ff_post_state')) {{
            document.getElementById('post_q').value = sessionStorage.getItem('ff_post_q') || "";
            currentPCat = sessionStorage.getItem('ff_post_cat') || "All";
            currentPView = MediaView.get('{DEFAULT_CATALOG_MODE}');
            pOff = parseInt(sessionStorage.getItem('ff_post_off') || "0");
            pPage = parseInt(sessionStorage.getItem('ff_post_page') || "1");

            const catMap = {{'All':'All', 'Movies':'🎬 Movies', 'Web Series':'📺 Web Series', 'App Video':'📱 App Video', 'Porn':'🔞 Porn', 'Uncategorized':'Uncategorized', '__needs_details':'Needs details'}};
            const viewMap = {{'poster':'🖼️ Poster', 'text':'📄 Text'}};
            document.getElementById('post_cat_lbl').innerText = catMap[currentPCat] || 'All';
            document.getElementById('post_view_lbl').innerText = viewMap[currentPView] || viewMap['{DEFAULT_CATALOG_MODE}'];

            applyPostViewMode();
            searchPosts(true);
        }} else {{
            document.getElementById('post_view_lbl').innerText = currentPView === 'text' ? '📄 Text' : '🖼️ Poster';
            applyPostViewMode();
            updatePgUI();
            staggerCards(document.getElementById('post_grid_container'));
        }}
    }});

    MediaView.subscribe(function(value) {{
        if(value===currentPView)return;
        currentPView=value;document.getElementById('post_view_lbl').innerText=value==='text'?'📄 Text':'🖼️ Poster';
        lastPView=currentPView;applyPostViewMode();
    }});

    function closeAllPostCDD() {{ document.getElementById('post_view_menu').style.display='none'; document.getElementById('post_cat_menu').style.display='none'; }}
    document.addEventListener('click', closeAllPostCDD);

    function togglePostCDD(type, e) {{
        e.stopPropagation();
        var menu = document.getElementById('post_' + type + '_menu');
        var isVis = menu.style.display === 'block';
        closeAllPostCDD();
        if (!isVis) menu.style.display = 'block';
    }}

    function pickPostView(val, lbl, e) {{ e.stopPropagation(); currentPView = MediaView.set(val); lastPView = currentPView; document.getElementById('post_view_lbl').innerText = lbl; closeAllPostCDD(); applyPostViewMode(); }}
    function pickPostCat(val, lbl, e) {{ e.stopPropagation(); currentPCat = val; document.getElementById('post_cat_lbl').innerText = lbl; closeAllPostCDD(); resetPost(); searchPosts(); }}

    function applyPostViewMode() {{
        var grid = document.getElementById('post_grid_container');
        if(currentPView === 'text') grid.classList.add('grid-text-mode');
        else grid.classList.remove('grid-text-mode');
    }}

    async function searchPosts(forceRestore = false) {{
        var q = document.getElementById('post_q').value.trim();

        if (!forceRestore && q === lastPQ && currentPCat === lastPCat && currentPView === lastPView && pOff === lastPOff) {{ return; }}

        lastPQ = q; lastPCat = currentPCat; lastPView = currentPView; lastPOff = pOff;

        sessionStorage.setItem('ff_post_state', '1');
        sessionStorage.setItem('ff_post_q', q);
        sessionStorage.setItem('ff_post_cat', currentPCat);
        sessionStorage.setItem('ff_post_view', currentPView);
        sessionStorage.setItem('ff_post_off', pOff);
        sessionStorage.setItem('ff_post_page', pPage);

        var myReq = ++postReqId;
        var grid = document.getElementById('post_grid_container');
        var row = document.getElementById('postSearchRow');
        var loadTimer = setTimeout(function() {{
            if (myReq !== postReqId) return;
            if (row) row.classList.add('loading');
        }}, 150);
        try {{
            var res = await fetch(`/api/posts/search?q=${{encodeURIComponent(q)}}&offset=${{pOff}}&category=${{encodeURIComponent(currentPCat)}}`);
            if (myReq !== postReqId) {{ clearTimeout(loadTimer); return; }}
            clearTimeout(loadTimer);
            if (row) row.classList.remove('loading');
            if (!res.ok) throw new Error("HTTP " + res.status);
            var data = await res.json();
            if (myReq !== postReqId) return;
            grid.innerHTML = data.html;
            staggerCards(grid);
            pNext = data.has_next;
            applyPostViewMode();
            updatePgUI();
        }} catch(e) {{ clearTimeout(loadTimer); if (myReq !== postReqId) return; if (row) row.classList.remove('loading'); lastPQ = null; grid.innerHTML = '<div style="grid-column:1/-1; text-align:center; color:var(--accent);">Error loading posts! Please retry.</div>'; }}
    }}
    function updatePgUI() {{ var box = document.getElementById('post_pg_box'); box.style.display = (pOff === 0 && !pNext) ? 'none' : 'flex'; document.getElementById('post_pBtn').disabled = (pOff === 0); document.getElementById('post_nBtn').disabled = !pNext; document.getElementById('post_pgInfo').innerText = 'Page ' + pPage; }}
    function resetPost() {{ pOff = 0; pPage = 1; }}
    function nextPost() {{ if(pNext) {{ pOff += pLim; pPage++; searchPosts(); window.scrollTo(0, 50); }} }}
    function prevPost() {{ if(pOff > 0) {{ pOff = Math.max(0, pOff - pLim); pPage--; searchPosts(); window.scrollTo(0, 50); }} }}
    document.getElementById('post_q').addEventListener('keydown', function(e) {{ if(e.key === 'Enter') {{ clearTimeout(postLiveTimer); resetPost(); searchPosts(); }} }});
    var postLiveTimer;
    document.getElementById('post_q').addEventListener('input', function() {{
        clearTimeout(postLiveTimer);
        postLiveTimer = setTimeout(function() {{ resetPost(); searchPosts(); }}, 350);
    }});
    </script>'''

    return build_page("Posts Catalog", f'<div class="main" style="padding-top:20px; max-width:1100px; margin:0 auto; padding-left:20px; padding-right:20px;">{search_ui}{initial_grid}{js_logic}</div>', "", "posts", role)

@post_routes.get('/api/posts/search')
async def api_posts_search(req):
    role, tg_id = await get_auth(req)
    if not role:
        return web.json_response({"error": "Access denied."}, status=403, dumps=fast_json)
    q = req.query.get("q", "").strip()
    category = req.query.get("category", "All").strip()

    offset = req.query.get("offset", 0)

    query = {}
    if q:
        safe_q = re.escape(q)
        query["$or"] = [{"title": {"$regex": safe_q, "$options": "i"}}, {"tags": {"$regex": safe_q, "$options": "i"}}]

    if category == "__needs_details" and role == 'admin':
        query["$and"] = [{"$or": [{"category": {"$in": ["", None, "Uncategorized"]}},
                                  {"description": {"$in": ["", None]}}]}]
    elif category == "Uncategorized":
        query["category"] = {"$in": ["", None, "Uncategorized"]}
    elif category and category != "All":
        query["category"] = category

    try:
        docs, has_next = await catalog_page(posts_col, query, offset)
    except Exception:
        return web.json_response({"error": "Post search temporarily unavailable."}, status=503, dumps=fast_json)

    if not docs: return web.json_response({"html": '<div style="grid-column:1/-1; text-align:center; color:var(--muted); padding:40px;">No posts matching your search.</div>', "has_next": False}, dumps=fast_json)

    html_out = ''.join(render_catalog_card(p, 'post') for p in docs)

    return web.json_response({"html": html_out, "has_next": has_next}, dumps=fast_json)

@post_routes.get('/post/{id}')
async def single_post_display(req):
    role, tg_id = await get_auth(req)
    if not role: return web.HTTPFound('/login')

    try:
        post = await posts_col.find_one({"_id": ObjectId(req.match_info['id'])})
        if not post: return web.Response(text="Post Not Found", status=404)
    except: return web.Response(text="Invalid ID", status=400)

    cover = post.get("cover_image", "")
    img_src = html.escape(post_image_src(cover), quote=True)

    cat = post.get("category", "")
    cat_html = f'<span style="background:var(--accent); border:1px solid var(--accent); color:#fff; font-size:12px; padding:5px 12px; border-radius:6px; font-weight:800; letter-spacing:0.5px;">📁 {html.escape(cat)}</span>' if cat else ""

    tags_html = "".join([f'<span style="background:var(--bg4); border:1px solid var(--border); color:var(--text); font-size:12px; padding:5px 12px; border-radius:6px; font-weight:700;">#{html.escape(t)}</span>' for t in post.get("tags", [])])
    tags_div = f'<div style="display:flex; flex-wrap:wrap; gap:10px; background:var(--bg); padding:15px; border-radius:8px; margin-top:15px; margin-bottom:15px;">{cat_html}{tags_html}</div>' if (tags_html or cat_html) else ""

    video_buttons = ""
    videos = post.get("videos", [])
    if not videos:
        video_buttons = '<div style="color:var(--muted); font-size:14px; font-weight:bold;">No media attached.</div>'
    else:
        grouped_vids = {}
        for v in videos:
            h = v.get("heading", "Download Links")
            if h not in grouped_vids: grouped_vids[h] = []
            grouped_vids[h].append(v)

        for heading, v_list in grouped_vids.items():
            video_buttons += f'''
            <div style="margin-bottom:20px; background:var(--bg2); border:1px solid var(--border); border-radius:10px; padding:15px; box-shadow:0 4px 12px rgba(0,0,0,0.1);">
                <div style="font-size:16px; font-weight:900; color:var(--text); margin-bottom:12px; display:flex; align-items:center; gap:10px;">
                    <span style="background:var(--accent); width:5px; height:18px; border-radius:4px;"></span>
                    {html.escape(heading)}
                </div>
                <div style="display:flex; flex-wrap:wrap; gap:10px; padding-left:15px;">'''

            for v in v_list:
                vid_id = html.escape(str(v.get('file_id') or ''), quote=True)
                v_name = html.escape(v.get('custom_name', 'Play'))
                player_title = html.escape(f"{heading} · {v.get('custom_name', 'Play')}", quote=True)
                video_buttons += f'<button type="button" class="ep-btn" data-fid="{vid_id}" data-title="{player_title}" onclick="openInlinePlayer(this.dataset.fid,this.dataset.title)">▶ {v_name}</button>'

            video_buttons += '</div></div>'

    ss_html = ""
    for ss in post.get("screenshots", []):
        s_src = html.escape(post_image_src(ss), quote=True)
        ss_html += f'<div style="border:1px solid var(--border); border-radius:8px; overflow:hidden; aspect-ratio:16/9; background:var(--bg3); box-shadow:0 4px 15px rgba(0,0,0,0.2);"><img src="{s_src}" style="width:100%; height:100%; object-fit:cover; cursor:pointer; transition:0.3s;" onmouseover="this.style.transform=\'scale(1.03)\'" onmouseout="this.style.transform=\'scale(1)\'" onclick="window.open(this.src, \'_blank\')"></div>'

    gallery_section = f'''
    <h3 style="font-size:20px; font-weight:800; color:var(--text); border-bottom:1px solid var(--border); padding-bottom:12px; margin-bottom:20px; margin-top:40px; display:flex; align-items:center; gap:10px;">📸 Screenshots</h3>
    <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(280px, 1fr)); gap:20px;">{ss_html}</div>
    ''' if ss_html else ""

    admin_actions = f'''
    <div style="margin-top:30px; padding:20px; border:1px dashed rgba(160,8,8,0.5); border-radius:12px; display:flex; gap:10px; background:var(--bg2);">
        <a href="/admin/edit_post/{str(post['_id'])}" style="background:var(--bg3); border:1px solid var(--border); color:var(--text); padding:12px 24px; border-radius:8px; font-weight:800; text-decoration:none; font-size:14px; transition:0.2s;">✏️ Edit Post</a>
        <button onclick="if(confirm('Are you sure you want to delete this post?')) {{ fetch('/api/post/delete', {{method:'POST', body:JSON.stringify({{post_id:'{str(post['_id'])}'}})}}).then(r=>r.json()).then(d=>{{ if(d.success) window.location.href='/posts'; else alert('Failed to delete'); }}) }}" style="background:rgba(160,8,8,0.8); border:none; color:#fff; padding:12px 24px; border-radius:8px; font-weight:800; cursor:pointer; font-size:14px; transition:0.2s;">🗑️ Delete</button>
    </div>
    ''' if role == 'admin' else ""

    page_body = f'''
    <style>
        .ep-btn {{ background:var(--bg); border:1px solid var(--accent); color:var(--accent); font-family:inherit; font-weight:800; font-size:13px; text-decoration:none; padding:10px 20px; border-radius:6px; transition:0.2s; box-shadow:0 4px 10px rgba(0,0,0,0.2); display:inline-block; cursor:pointer; }}
        .ep-btn:hover {{ background:var(--accent); color:#fff; transform:translateY(-2px); }}
        .ep-btn:active {{ background:#fff !important; color:var(--accent) !important; border-color:#fff !important; transform:scale(0.92); transition:0s; }}
        
        /* 🔥 Hero Section Flexbox Layout */
        .hero-section {{ display:flex; flex-wrap:wrap; gap:30px; margin-bottom:35px; align-items:flex-start; }}
        .hero-poster {{ flex:1 1 250px; max-width:320px; margin:0 auto; width:100%; aspect-ratio:3/4; overflow:hidden; border-radius:12px; box-shadow:0 12px 35px rgba(0,0,0,0.4); border:1px solid var(--border); }}
        .hero-poster img {{ width:100%; height:100%; object-fit:cover; }}
        .hero-details {{ flex:2 1 400px; background:var(--bg2); border:1px solid var(--border); border-radius:12px; padding:30px; box-shadow:0 4px 15px rgba(0,0,0,0.1); }}
        
        @media(max-width:768px) {{
            .hero-poster {{ max-width:280px; }}
            .hero-details {{ padding:20px; }}
        }}
    </style>

    <div class="main" style="max-width:950px; margin:30px auto; padding:0 20px;">
        <div style="display:flex; align-items:center; gap:15px; margin-bottom:25px;">
            <a class="back-pill-btn" href="/posts" onclick="return openBackNav(this,event)" onpointerenter="prefetchCatalogUrl('/posts')" ontouchstart="prefetchCatalogUrl('/posts')">← Back</a>
            <h2 style="font-size:22px; font-weight:800; color:var(--text); margin:0;">View Post</h2>
        </div>
        
        <div class="hero-section">
            <div class="hero-poster">
                <img src="{img_src}" alt="Poster">
            </div>
            <div class="hero-details">
                <h1 style="font-size:32px; font-weight:900; color:var(--text); margin:0;">{html.escape(post.get("title", ""))}</h1>
                {tags_div}
                <div style="font-size:15px; color:var(--muted); line-height:1.7; margin-top:10px; white-space:pre-line; font-weight:500;">
                    {html.escape(post.get("description", ""))}
                </div>
            </div>
        </div>

        <div style="margin-bottom:25px;">
            <h3 style="font-size:20px; font-weight:800; color:var(--text); border-bottom:1px solid var(--border); padding-bottom:12px; margin-bottom:25px; display:flex; align-items:center; gap:10px;">🍿 Episodes / Download Links</h3>
            {video_buttons}
        </div>
        
        {gallery_section}
        {admin_actions}

    </div>
    '''
    return build_page(f"{post.get('title', 'Post')} - Catalog", page_body, "", "posts", role)
