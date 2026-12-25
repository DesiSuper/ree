import asyncio
import html
import logging
import secrets
from time import monotonic, time as time_now
from pyrogram import Client, filters, enums
from pyrogram.errors import FloodWait
from pyrogram.types import LinkPreviewOptions, WebAppInfo
from keyboards import ui_button, ui_keyboard

from Script import script
from database.ia_filterdb import (
    db_count_documents, get_file_details, delete_files, preview_source_delete, execute_source_delete_preview,
    get_directory_counts, get_post_category_counts,
    get_group_for_file, get_files_by_ids, get_groups_by_ids,
    sync_master_collection, is_master_sync_running,
)
from database.users_chats_db import db

from info import (
    URL, BIN_CHANNEL, ADMINS,
    LOG_CHANNEL, IS_STREAM, PM_FILE_DELETE_TIME,
    PROTECT_CONTENT
)
from utils import (
    get_settings, get_size, temp,
    get_readable_time, get_wish, get_seconds
)
from stream_security import sign_params, USER_LINK_TTL, STREAM_TTL, MAX_ADMIN_TTL
from web.utils.custom_dl import TGCustomYield
from web.utils.media_info import prime_media_info

logger = logging.getLogger(__name__)
ACCESS_DENIED = "❌ Access denied."

def _to_https_url(raw_url: str) -> str:
    url = raw_url.strip() if raw_url else ""
    if not url:
        return ""
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    if not url.startswith("https://"):
        url = f"https://{url}"
    return url


def _build_mini_app_url(base_url: str) -> str:
    url = _to_https_url(base_url)
    return f"{url.rstrip('/')}/miniapp" if url else ""


def _is_private_chat(chat) -> bool:
    if not chat:
        return False
    ctype = getattr(chat, "type", None)
    if ctype is not None:
        return ctype == enums.ChatType.PRIVATE
    cid = getattr(chat, "id", None)
    return isinstance(cid, int) and cid > 0


def _watch_button(label: str, msg_id: int, query_str: str, chat=None):
    watch_url = f"{URL}watch/{msg_id}?{query_str}"
    if _is_private_chat(chat):
        return ui_button(label, web_app=WebAppInfo(url=_to_https_url(watch_url)))
    return ui_button(label, url=watch_url)


MINI_APP_URL = _build_mini_app_url(URL)

_GROUP_SEND_ACTIVE = set()
# This gate applies only to Send All, never to thumbnail loading or other sends.
_GROUP_SEND_LOCK = asyncio.Lock()
_GROUP_SEND_INTERVAL = 0.5
_group_send_not_before = 0.0


async def _send_group_media(client, target, media, **kwargs):
    """Pace group sends and share Telegram's cooldown across concurrent groups."""
    global _group_send_not_before
    for attempt in range(2):
        async with _GROUP_SEND_LOCK:
            delay = _group_send_not_before - monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            try:
                message = await client.send_cached_media(target, media, **kwargs)
            except FloodWait as exc:
                _group_send_not_before = max(_group_send_not_before, monotonic() + max(0, exc.value))
                if attempt:
                    raise
            else:
                _group_send_not_before = monotonic() + _GROUP_SEND_INTERVAL
                return message


def _clear_web_search_cache():
    try:
        from web.search_api import _invalidate_search_caches
        _invalidate_search_caches()
    except Exception:
        pass


async def _cleanup_bot_deleted_files(affected):
    if not affected:
        return True
    try:
        from web.search_api import cleanup_bot_delete_results
        await cleanup_bot_delete_results(affected)
        return True
    except Exception:
        logger.exception('Could not reconcile groups after bot delete')
        return False


async def load_send_all_setting():
    temp.SEND_ALL_ENABLED = await db.get_send_all_enabled()
    logger.info("📦 Send All group buttons: %s", "ON" if temp.SEND_ALL_ENABLED else "OFF")


async def load_search_mode():
    temp.SEARCH_MODE = await db.get_search_mode()
    if temp.SEARCH_MODE == "all":
        temp.SEARCH_MODE = "master"
    logger.info("🔎 Search mode: %s", temp.SEARCH_MODE.upper())


def _group_member_order(group):
    members = list(dict.fromkeys(str(x) for x in (group.get("file_ids") or [])))
    if (group.get("group_type") or "quality") != "series":
        return members
    saved = [str(x) for x in (group.get("episode_order") or [])]
    return list(dict.fromkeys([x for x in saved if x in members] + members))


def _group_action_label(group):
    count = len({str(x) for x in (group.get("file_ids") or [])})
    if (group.get("group_type") or "quality") == "series":
        return f"⚡Send All {count} Files"
    return f"♻️Send All {count} Files"


def _group_button(group):
    if not group or len(group.get("file_ids") or []) < 2:
        return None
    return [ui_button(
        _group_action_label(group),
        callback_data=f"grp#{group['_id']}",
        style=enums.ButtonStyle.PRIMARY,
    )]


def _file_caption(template, file):
    return (template or script.FILE_CAPTION).format(
        file_name=html.escape(str(file.get("file_name", "File")), quote=False),
        file_size=get_size(file.get("file_size") or 0),
    )


async def build_stats_texts():
    try:
        files = await db_count_documents()
        f = files if isinstance(files, dict) else {}
    except Exception as e:
        f = {}
        logger.error(f"File Stats Error: {e}")

    (dir_total, dir_actors, dir_apps, dir_web), post_stats = await asyncio.gather(
        get_directory_counts(),
        get_post_category_counts(),
    )
    post_total, post_movies, post_webseries, post_appvid, post_porn = post_stats

    try:
        users, chats = await asyncio.gather(
            db.total_users_count(), db.total_chat_count()
        )
    except Exception:
        users = chats = 0

    uptime = get_readable_time(time_now() - temp.START_TIME)

    admin_text = script.STATUS_TXT.format(
        users, chats,
        f.get('total', 0),
        f.get('primary', 0), f.get('primary_thumb', 0),
        f.get('cloud', 0), f.get('cloud_thumb', 0),
        f.get('archive', 0), f.get('archive_thumb', 0),
        f.get('master', 0), f.get('master_thumb', 0),
        dir_total, dir_actors, dir_apps, dir_web,
        post_total, post_movies, post_webseries, post_appvid, post_porn,
        f.get('total_thumb', 0), uptime
    )

    return admin_text


@Client.on_message(filters.command("start") & filters.incoming)
async def start(client, message):
    if not message.from_user or message.from_user.id not in ADMINS:
        return await message.reply(ACCESS_DENIED)

    if message.chat.type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
        if not await db.get_chat(message.chat.id):
            total = await client.get_chat_members_count(message.chat.id)
            await client.send_message(LOG_CHANNEL, script.NEW_GROUP_TXT.format(
                message.chat.title, message.chat.id,
                f"@{message.chat.username or 'Private'}", total
            ))
            await db.add_chat(message.chat.id, message.chat.title)
        return await message.reply(
            f"<b>Hey {message.from_user.mention}, <i>{get_wish()}</i>\nHow can I help you?</b>"
        )

    if not await db.is_user_exist(message.from_user.id):
        await db.add_user(message.from_user.id, message.from_user.first_name)
        await client.send_message(LOG_CHANNEL, script.NEW_USER_TXT.format(
            message.from_user.mention, message.from_user.id
        ))


    if len(message.command) > 1 and message.command[1] != "premium":
        try:
            parts = message.command[1].split("_")
            if len(parts) >= 3:
                try: await message.delete()
                except: pass

                grp_id, file_id = int(parts[1]), "_".join(parts[2:])
                file = await get_file_details(file_id)
                if not file:
                    return await message.reply("❌ File Not Found!")

                settings = await get_settings(grp_id)
                caption = _file_caption(settings.get('caption', script.FILE_CAPTION), file)

                group = await get_group_for_file(file_id, file.get("group_id")) if temp.SEND_ALL_ENABLED else None
                btn = []
                group_row = _group_button(group) if temp.SEND_ALL_ENABLED else None
                if group_row:
                    btn.append(group_row)
                if IS_STREAM:
                    btn.append([ui_button("▶️ Watch / Download", callback_data=f"stream#{file_id}")])
                btn.append([ui_button('❌ Close', callback_data=f'close_{message.from_user.id}')])

                target_media = file.get('file_ref') if file.get('file_ref') else file_id

                msg = await client.send_cached_media(
                    message.chat.id,
                    target_media,
                    caption=caption,
                    protect_content=settings.get("file_secure", PROTECT_CONTENT),
                    reply_markup=ui_keyboard(btn)
                )
                if PM_FILE_DELETE_TIME > 0:
                    # Persist the file deadline before attempting the optional notice.
                    try:
                        await db.add_to_delete_queue(message.chat.id, msg.id, PM_FILE_DELETE_TIME)
                    except Exception:
                        logger.warning("Could not schedule file deletion for %s/%s", message.chat.id, msg.id, exc_info=True)
                        try:
                            await msg.reply("⚠️ Auto-delete could not be scheduled. Please delete this file manually.")
                        except Exception:
                            logger.warning("Could not warn about unscheduled file deletion", exc_info=True)
                        return
                    del_msg = await msg.reply(
                        f"⚠️ This message will delete in {get_readable_time(PM_FILE_DELETE_TIME)}."
                    )
                    await db.add_to_delete_queue(message.chat.id, del_msg.id, PM_FILE_DELETE_TIME)

                    temp.PM_FILES[msg.id] = {'file_msg': msg.id, 'note_msg': del_msg.id}

                return

        except Exception as e:
            logger.error(f"Start File Extraction Error: {e}")
            return
        return

    btn = [
        [ui_button("🍿 Open Mini App", web_app=WebAppInfo(url=MINI_APP_URL))],
        [ui_button("+ Add to Group +", url=f"https://t.me/{temp.U_NAME}?startgroup=start")],
        [ui_button("👨‍🚒 Help Menu", callback_data="help"), ui_button("📊 Global Stats", callback_data="stats")]
    ]
    await message.reply(
        script.START_TXT.format(message.from_user.mention, get_wish()),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
        reply_markup=ui_keyboard(btn)
    )


@Client.on_message(filters.command(["sendall", "send_all"]) & filters.user(ADMINS))
async def send_all_toggle(client, message):
    arg = message.command[1].lower() if len(message.command) > 1 else ""
    current = "ON" if temp.SEND_ALL_ENABLED else "OFF"
    if arg not in ("on", "off"):
        return await message.reply(
            "⚙️ <b>Send All Buttons</b>\n\n"
            f"Current: <b>{current}</b>\n\n"
            "Usage: <code>/sendAll on</code> or <code>/sendAll off</code>"
        )

    enabled = arg == "on"
    temp.SEND_ALL_ENABLED = enabled
    try:
        await db.set_send_all_enabled(enabled)
    except Exception as e:
        logger.error("Could not persist Send All setting: %s", e)
        return await message.reply(
            f"⚠️ Send All is <b>{'ON' if enabled else 'OFF'}</b> for this run, "
            "but saving it to the database failed. It may reset after a restart."
        )
    await message.reply(
        f"✅ Send All buttons are now <b>{'ON' if enabled else 'OFF'}</b>."
    )


SEARCH_MODE_LABELS = {
    "master": "🌟 All",
    "primary": "🟢 Primary",
    "cloud": "🔵 Cloud",
    "archive": "🟠 Archive",
}


def _search_mode_text(current):
    return (
        "🔍 <b>Search Mode</b>\n\n"
        f"Current: <b>{SEARCH_MODE_LABELS.get(current, current.upper())}</b>\n\n"
        "• <b>🌟 All</b> — default; deduped union of Primary + Cloud + Archive "
        "(every file exactly once — fastest, no duplicates)\n"
        "• <b>Primary / Cloud / Archive</b> — search only in that collection\n"
        "This mode applies to the whole bot (PM + groups)."
    )


def _search_mode_markup(current):
    def label(mode):
        return ("✅ " if mode == current else "") + SEARCH_MODE_LABELS[mode]

    return ui_keyboard([
        [
            ui_button(label("master"), callback_data="mode#master"),
            ui_button(label("primary"), callback_data="mode#primary"),
        ],
        [
            ui_button(label("cloud"), callback_data="mode#cloud"),
            ui_button(label("archive"), callback_data="mode#archive"),
        ],
        [
            ui_button("❌ Close", callback_data="close_data"),
        ],
    ])


@Client.on_message(filters.command("mode") & filters.user(ADMINS))
async def search_mode_cmd(client, message):
    await message.reply(_search_mode_text(temp.SEARCH_MODE),
                        reply_markup=_search_mode_markup(temp.SEARCH_MODE))


@Client.on_callback_query(filters.regex(r"^mode#"))
async def search_mode_cb(client, query):
    if not query.from_user or query.from_user.id not in ADMINS:
        return await query.answer("❌ Admin access required.", show_alert=True)
    mode = query.data.split("#", 1)[1].strip().lower()
    if mode not in SEARCH_MODE_LABELS:
        return await query.answer("❌ Invalid search mode.", show_alert=True)
    temp.SEARCH_MODE = mode
    try:
        await db.set_search_mode(mode)
    except Exception as e:
        logger.error("Could not persist search mode: %s", e)
        return await query.answer(
            f"⚠️ Mode is {mode.upper()} for this run, but saving to DB failed.",
            show_alert=True,
        )
    await query.answer(f"✅ Search mode: {mode.upper()}")
    try:
        await query.message.edit_text(_search_mode_text(mode),
                                      reply_markup=_search_mode_markup(mode))
    except Exception:
        logger.debug("Could not refresh search-mode panel", exc_info=True)


@Client.on_message(filters.command("sync_master") & filters.user(ADMINS))
async def sync_master_cmd(client, message):
    if is_master_sync_running():
        return await message.reply("⏳ All catalog sync is already running — let it finish.")
    msg = await message.reply(
        "🔄 <b>All catalog sync started...</b>\n"
        "Primary / Cloud / Archive → All catalog (sirf missing copies)."
    )

    async def _run():
        try:
            stats = await sync_master_collection()
            if stats is None:
                text = "❌ All catalog is not available on this deployment."
            elif stats.get("error"):
                text = f"⚠️ All catalog sync {stats['error']}."
            else:
                text = (
                    "✅ <b>All catalog sync complete</b>\n\n"
                    f"🔎 Scanned: <code>{stats['scanned']}</code>\n"
                    f"🌟 Newly mirrored: <code>{stats['copied']}</code>\n"
                    f"♻️ Already in All catalog: <code>{stats['existing']}</code>\n"
                    f"❗ Errors: <code>{stats['errors']}</code>"
                )
            await msg.edit(text)
        except Exception as e:
            logger.exception("All catalog sync task failed")
            try:
                await msg.edit(f"❌ All catalog sync failed: <code>{e}</code>")
            except Exception:
                pass

    asyncio.create_task(_run())


@Client.on_callback_query(filters.regex(r"^grp#"))
async def send_group_files(client, query):
    if not query.message or not query.from_user:
        return await query.answer("❌ Invalid request.", show_alert=True)

    uid = query.from_user.id
    if not temp.SEND_ALL_ENABLED:
        return await query.answer("❌ Send All buttons are turned off by the admin.", show_alert=True)

    gid = query.data.split("#", 1)[1].strip() if "#" in query.data else ""
    if not gid:
        return await query.answer("❌ Group not found.", show_alert=True)

    send_key = (uid, gid)
    if send_key in _GROUP_SEND_ACTIVE:
        return await query.answer("⏳ This group is already being sent.", show_alert=True)
    _GROUP_SEND_ACTIVE.add(send_key)

    try:
        groups = await get_groups_by_ids([gid])
        group = groups[0] if groups else None
        if not group:
            return await query.answer("❌ This group is no longer available.", show_alert=True)

        order = _group_member_order(group)
        if len(order) < 2:
            return await query.answer("❌ This group has only one file.", show_alert=True)

        await query.answer(
            f"📤 Sending {len(order)} files…" if query.message.chat.id == uid
            else "📩 Check your PM — sending all files…"
        )

        files = await get_files_by_ids(order)
        by_id = {str(doc.get("_id")): doc for doc in files if doc}
        ordered = [by_id[fid] for fid in order if fid in by_id]
        if not ordered:
            try:
                await client.send_message(query.message.chat.id, "❌ Could not load the group's files. They may be unavailable; please try again later.")
            except Exception:
                logger.warning("Could not report unavailable group files for %s", gid, exc_info=True)
            return

        settings = await get_settings(query.message.chat.id)
        template = settings.get("caption", script.FILE_CAPTION)
        protect_content = settings.get("file_secure", PROTECT_CONTENT)
        target = uid
        sent = 0
        scheduled = 0

        for file in ordered:
            fid = str(file.get("_id"))
            buttons = [[ui_button("❌ Close", callback_data=f"close_{uid}")]]
            if IS_STREAM:
                buttons.insert(0, [ui_button("▶️ Watch / Download", callback_data=f"stream#{fid}")])
            media = file.get("file_ref") if file.get("file_ref") else fid
            caption = _file_caption(template, file)

            try:
                message = await _send_group_media(
                    client, target, media, caption=caption,
                    protect_content=protect_content,
                    reply_markup=ui_keyboard(buttons)
                )
            except FloodWait:
                logger.warning("Group send FloodWait retry failed for %s", fid)
                continue
            except Exception as e:
                logger.warning("Group send failed for %s: %s", fid, e)
                continue
            if message is not None:
                sent += 1
                if PM_FILE_DELETE_TIME > 0:
                    try:
                        # Schedule each successful send immediately; a later send,
                        # FloodWait or failed notice must not strand earlier files.
                        await db.add_to_delete_queue(target, message.id, PM_FILE_DELETE_TIME)
                        scheduled += 1
                    except Exception:
                        logger.warning("Could not schedule group file deletion for %s/%s", target, message.id, exc_info=True)

        if not sent:
            try:
                await client.send_message(
                    query.message.chat.id,
                    "❌ Files could not be sent. Telegram may be busy; check that you have started the bot in PM and try again later.",
                )
            except Exception:
                pass
            return

        if PM_FILE_DELETE_TIME > 0:
            if scheduled == sent:
                text = (f"⚠️ Each of these {sent} files is scheduled for deletion "
                        f"{get_readable_time(PM_FILE_DELETE_TIME)} after it was sent.")
            else:
                text = (f"⚠️ Auto-delete could not be scheduled for {sent - scheduled} of {sent} files. "
                        "Please delete the sent files manually if needed.")
            try:
                note = await client.send_message(target, text)
                await db.add_to_delete_queue(target, note.id, PM_FILE_DELETE_TIME)
            except Exception:
                logger.warning("Could not send or schedule group deletion notice", exc_info=True)
        if sent < len(order):
            try:
                await client.send_message(
                    query.message.chat.id,
                    f"⚠️ Sent {sent} of {len(order)} files. Some were unavailable or could not be sent; please try again later.",
                )
            except Exception:
                logger.warning("Could not report incomplete group send for %s", gid, exc_info=True)
    finally:
        _GROUP_SEND_ACTIVE.discard(send_key)


@Client.on_message(filters.command("stats") & filters.user(ADMINS))
async def stats(_, message):
    msg = await message.reply("🔄 Fetching Advanced Database Metrics...")

    try:
        stats_text = await build_stats_texts()

        buttons = [
            [ui_button("❌ CLOSE PANEL", callback_data=f"close_{message.from_user.id}")]
        ]
        await msg.edit(stats_text, reply_markup=ui_keyboard(buttons))

    except Exception as ex:
        await msg.edit(f"❌ **System Error during Stats generation:**\n\n<code>{ex}</code>\n\n_Please check your script.py placeholders._")


# Confirmations are intentionally process-local: a restart invalidates them safely.
_DELETE_PREVIEWS = {}
_DELETE_PREVIEW_TTL = 300
_DELETE_PREVIEW_MAX = 10


def _expire_delete_previews():
    now = time_now()
    for token, entry in list(_DELETE_PREVIEWS.items()):
        if entry['expires'] <= now:
            _DELETE_PREVIEWS.pop(token, None)


@Client.on_message(filters.command("delete") & filters.user(ADMINS))
async def delete_file_cmd(client, message):
    if len(message.command) < 3:
        return await message.reply(
            "Usage: `/delete archive Downloaded`\n"
            "Source: `primary`/`cloud`/`archive` or `all`. Matches file names and search tags; "
            "review the preview before moving files to Recycle Bin. "
            "`master` uses the existing filename-only hide behavior.")
    storage = message.command[1].lower()
    if storage not in ["primary", "cloud", "archive", "master", "all"]:
        return await message.reply("❌ Invalid Storage! Use: primary, cloud, archive, master, all")
    term = " ".join(message.command[2:]).strip()
    if not term or term == '*' or len(term) > 200:
        return await message.reply("❌ Enter a specific search term (maximum 200 characters). To delete all files use /delete_all.")
    if storage == 'master':
        msg = await message.reply("🙈 All catalog se hata rahe hain (copies safe rahengi)...")
        affected = []
        count, failed = await delete_files(term, storage, deleted_by=message.from_user.id, detailed=True,
                                           cleanup_results=affected)
        if not await _cleanup_bot_deleted_files(affected):
            failed += 1
        _clear_web_search_cache()
        if failed:
            return await msg.edit(f"⚠️ `{count}` files hidden, but one or more operations failed. Check the library and Recycle Bin.")
        return await msg.edit(f"📚 `{count}` files All catalog se hata di gayi (copies safe). Undo: Web → Recycle Bin → Restore."
                              if count else "❌ No file names found matching this term in the source collections.")
    _expire_delete_previews()
    if len(_DELETE_PREVIEWS) >= _DELETE_PREVIEW_MAX:
        return await message.reply("⚠️ Too many pending delete previews. Wait a few minutes and try again.")
    msg = await message.reply("🔎 Checking file names and search tags; nothing has been deleted...")
    try:
        snapshot = await preview_source_delete(term, storage)
    except ValueError as exc:
        return await msg.edit('❌ ' + html.escape(str(exc)))
    except Exception:
        logger.exception('Delete preview lookup failed')
        return await msg.edit('❌ Could not check the collection. Nothing was deleted; please try again.')
    count = sum(len(docs) for docs in snapshot.values())
    if not count:
        return await msg.edit("❌ No file names or search tags matched in this collection. Nothing was deleted.")
    _expire_delete_previews()
    if len(_DELETE_PREVIEWS) >= _DELETE_PREVIEW_MAX:
        return await msg.edit("⚠️ Too many pending delete previews. Nothing was deleted; try again later.")
    token = secrets.token_urlsafe(9)
    _DELETE_PREVIEWS[token] = {'owner': message.from_user.id, 'expires': time_now() + _DELETE_PREVIEW_TTL,
                               'storage': storage, 'snapshot': snapshot}
    counts = ', '.join(f"{html.escape(name.title())}: {len(docs)}" for name, docs in snapshot.items())
    samples = []
    for name, docs in snapshot.items():
        for doc in docs:
            if len(samples) >= 5:
                break
            title = str(doc.get('file_name') or 'Untitled').replace('\n', ' ')[:110]
            samples.append(f"• {html.escape(name.title())}: {html.escape(title)}")
    text = (f"🔎 <b>Review delete matches</b>\nSearch: <code>{html.escape(term)}</code>\n"
            f"Collection: <b>{html.escape(storage.upper())}</b>\nMatched file records: <b>{count}</b> ({counts})\n\n"
            + '\n'.join(samples) + ('\n…' if count > len(samples) else '') +
            "\n\nMatches include file names or search tags, not necessarily the same as Telegram search results. "
            "Only the shown collection(s) will be moved to Recycle Bin. Changed/new files will not be deleted. "
            "Preview expires in 5 minutes.")
    try:
        await msg.edit(text, reply_markup=ui_keyboard([[
            ui_button('♻️ Confirm delete', callback_data=f'delpreview#yes#{token}', style=enums.ButtonStyle.DANGER),
            ui_button('Cancel', callback_data=f'delpreview#no#{token}')
        ]]))
    except Exception:
        _DELETE_PREVIEWS.pop(token, None)
        raise


@Client.on_callback_query(filters.regex(r"^delpreview#(?:yes|no)#[A-Za-z0-9_-]+$"))
async def delete_preview_callback(client, query):
    if query.from_user.id not in ADMINS:
        return await query.answer("❌ Admin access required.", show_alert=True)
    _expire_delete_previews()
    _, action, token = query.data.split('#', 2)
    entry = _DELETE_PREVIEWS.get(token)
    if not entry:
        return await query.answer("Preview expired or already used. Run /delete again.", show_alert=True)
    if entry['owner'] != query.from_user.id:
        return await query.answer("Only the admin who requested this preview can confirm it.", show_alert=True)
    _DELETE_PREVIEWS.pop(token, None)
    await query.answer()
    if action == 'no':
        return await query.message.edit("Cancelled. Nothing was deleted.")
    await query.message.edit("♻️ Moving the confirmed, unchanged records to Recycle Bin...")
    affected = []
    try:
        count, failed = await execute_source_delete_preview(entry['snapshot'], deleted_by=query.from_user.id,
                                                             cleanup_results=affected)
    except Exception:
        logger.exception('Confirmed delete failed')
        await _cleanup_bot_deleted_files(affected)
        _clear_web_search_cache()
        return await query.message.edit("⚠️ Delete did not finish. Some files may already be in Recycle Bin; check before retrying.")
    if not await _cleanup_bot_deleted_files(affected):
        failed += 1
    _clear_web_search_cache()
    if failed:
        return await query.message.edit(
            f"⚠️ `{count}` records moved, but some records changed, disappeared, or could not be processed. "
            "Check the collection, groups and Recycle Bin before retrying.")
    return await query.message.edit(f"♻️ Moved `{count}` records from `{entry['storage']}` to Recycle Bin. Restore: Web → Recycle Bin.")


@Client.on_message(filters.command("delete_all") & filters.user(ADMINS))
async def delete_all_cmd(client, message):
    if len(message.command) < 2:
        return await message.reply("Usage: `/delete_all primary` (ya `master`/`all`)")
    storage = message.command[1].lower()
    if storage not in ["primary", "cloud", "archive", "master", "all"]:
        return await message.reply("❌ Invalid Collection Target!")

    is_hide = storage == "master"
    await message.reply(
        ("⚠️ <b>DANGER ZONE WARNING!</b>\n\nYou are hiding ALL documents from `master` "
         "(catalog) — Primary/Cloud/Archive copies stay safe.\nUndo: Web → Recycle Bin.\nAre you absolutely sure?")
        if is_hide else
        (f"⚠️ <b>DANGER ZONE WARNING!</b>\n\nYou are moving ALL documents from `{storage}` to the Recycle Bin.\nThey can be restored from Web → Recycle Bin.\nAre you absolutely sure?"),
        reply_markup=ui_keyboard([[
            ui_button("🙈 HIDE ALL FROM MASTER" if is_hide else "♻️ MOVE ALL TO RECYCLE BIN",
                      callback_data=f"confirm_del#{storage}",
                      style=enums.ButtonStyle.DANGER),
            ui_button("❌ ABORT", callback_data=f"close_{message.from_user.id}")
        ]])
    )


@Client.on_message(filters.command("link"))
async def link_generator(client, message):

    media = (
        getattr(message.reply_to_message, 'document', None) or
        getattr(message.reply_to_message, 'video', None) or
        getattr(message.reply_to_message, 'audio', None)
    )
    if not media:
        return await message.reply("❌ **No streamable media found in the replied message.**")

    ttl = USER_LINK_TTL
    if message.from_user.id in ADMINS and len(message.command) > 1:
        arg = message.command[1].lower()
        if arg in ("0", "never", "forever"):
            ttl = None
        else:
            secs = await get_seconds(arg)
            if secs <= 0:
                return await message.reply(
                    "❌ **Usage:** `/link` (default 1 day)\n`/link 12h` | `/link 3d` | `/link 30m` | `/link 0` (never expire)"
                )
            ttl = min(secs, MAX_ADMIN_TTL)

    msg = await message.reply("⏳ **Injecting into Stream Stream Tunnel...**")
    try:
        copied = await message.reply_to_message.copy(BIN_CHANNEL)
        primed = prime_media_info(copied)
        if primed:
            TGCustomYield.warm_media_session(primed.file_id_obj)
        q = sign_params(copied.id, ttl)
        valid_txt = "Never" if ttl is None else get_readable_time(ttl)
        btn = [
            [
                _watch_button("🍿 WATCH ONLINE", copied.id, q, message.chat),
                ui_button("📥 FAST DOWNLOAD", url=f"{URL}download/{copied.id}?{q}")
            ],
            [ui_button("❌ CLOSE ❌", callback_data=f"close_{message.from_user.id}")]
        ]
        coros = [
            msg.edit_text(
                f"<i><b>Direct High-Speed Pipeline Ready ⚡</b></i>\n⏳ <b>Valid for:</b> <code>{valid_txt}</code>",
                reply_markup=ui_keyboard(btn)
            )
        ]
        if ttl is not None:
            coros.append(db.add_to_delete_queue(BIN_CHANNEL, copied.id, ttl))
        await asyncio.gather(*coros)
    except Exception as e:
        await msg.edit_text(f"❌ **Error generating links:** `{e}`")


@Client.on_callback_query(filters.regex(r"^(help|user_cmds|admin_cmds|stats|back_start)$"))
async def ui_cb(client, query):
    data = query.data
    buttons_markup = None

    if data == "admin_cmds" and query.from_user.id not in ADMINS:
        return await query.answer("❌ You are not an Admin!", show_alert=True)
    await query.answer()

    if data == "back_start":
        text = script.START_TXT.format(query.from_user.mention, get_wish())
        btn = [
            [ui_button("🍿 Open Mini App", web_app=WebAppInfo(url=MINI_APP_URL))],
            [ui_button("+ Add to Group +", url=f"https://t.me/{temp.U_NAME}?startgroup=start")],
            [ui_button("👨‍🚒 Help Menu", callback_data="help"), ui_button("📊 Global Stats", callback_data="stats")]
        ]
        buttons_markup = ui_keyboard(btn)

    elif data == "help":
        text = script.HELP_TXT.format(query.from_user.mention)
        btn = [[ui_button("👨‍💻 Common Commands", callback_data="user_cmds")]]
        if query.from_user.id in ADMINS:
            btn[0].append(ui_button("👮‍♂️ Admin Commands", callback_data="admin_cmds"))
        btn.append([ui_button("⬅️ Back Menu", callback_data="back_start")])
        buttons_markup = ui_keyboard(btn)

    elif data == "user_cmds":
        text = script.COMMON_COMMAND_TXT
        btn = [[ui_button("⬅️ Back Menu", callback_data="help")]]
        buttons_markup = ui_keyboard(btn)

    elif data == "admin_cmds":
        text = script.ADMIN_COMMAND_TXT
        btn = [[ui_button("⬅️ Back Menu", callback_data="help")]]
        buttons_markup = ui_keyboard(btn)

    elif data == "stats":
        try:
            text = await build_stats_texts()
            buttons_markup = ui_keyboard(
                [[ui_button("⬅️ Back Menu", callback_data="back_start")]]
            )
        except Exception as ex:
            logger.error(f"Stats callback failed: {ex}")
            return

    try:
        if getattr(query.message, "media", None) or getattr(query.message, "photo", None):
            await query.message.edit_caption(caption=text, reply_markup=buttons_markup)
        else:
            await query.message.edit_text(text=text, reply_markup=buttons_markup,
                                          link_preview_options=LinkPreviewOptions(is_disabled=True))
    except Exception:
        try:
            await query.message.edit_text(text=text, reply_markup=buttons_markup)
        except Exception:
            try:
                await query.message.edit_caption(caption=text, reply_markup=buttons_markup)
            except Exception:
                pass


@Client.on_callback_query(filters.regex(r"^confirm_del#"))
async def confirm_del(client, query):
    if query.from_user.id not in ADMINS:
        return await query.answer("❌ You are not an Admin!", show_alert=True)
    await query.answer()

    storage = query.data.split("#")[1]
    await query.message.edit("🙈 All catalog se hata rahe hain... Please stand by."
                             if storage == "master"
                             else "♻️ Moving collection blocks to Recycle Bin... Please stand by.")
    affected = []
    count, failed = await delete_files("*", storage, deleted_by=query.from_user.id, detailed=True,
                                       cleanup_results=affected)
    if not await _cleanup_bot_deleted_files(affected):
        failed += 1
    _clear_web_search_cache()
    if failed:
        return await query.message.edit(
            f"⚠️ `{count}` file records moved/hidden, but one or more delete or cleanup operations failed. "
            "Check the library, groups and Recycle Bin before retrying; an older bin entry may already exist."
        )
    if storage == "master":
        await query.message.edit(
            f"📚 `{count}` files All catalog se hata di gayi (copies safe). "
            "Undo: Web → Recycle Bin → Restore."
        )
    else:
        await query.message.edit(
            f"♻️ Moved `{count}` files to Recycle Bin from `{storage}`. "
            "Restore them from Web → Recycle Bin."
        )


@Client.on_callback_query(filters.regex(r"^stream#"))
async def stream_cb(client, query):
    file_id = query.data.split("#")[1]
    answered = False
    try:
        file = await get_file_details(file_id)
        if not file:
            return await query.answer("❌ File removed or structural ID broken!", show_alert=True)
        await query.answer("🔗 Generating Video Stream Tunnel Link...", show_alert=False)
        answered = True

        target_media = file.get('file_ref') if file.get('file_ref') else file_id

        msg = await client.send_cached_media(BIN_CHANNEL, target_media)
        primed = prime_media_info(msg)
        if primed:
            TGCustomYield.warm_media_session(primed.file_id_obj)
        q = sign_params(msg.id, STREAM_TTL)
        btn = [
            [
                _watch_button("🎬 Stream Online", msg.id, q, getattr(query, "message", None) and query.message.chat),
                ui_button("⚡ Download File", url=f"{URL}download/{msg.id}?{q}")
            ],
            [ui_button("❌ Close Panel", callback_data=f"close_{query.from_user.id}")]
        ]
        tasks = [
            query.message.edit_reply_markup(ui_keyboard(btn)),
            db.add_to_delete_queue(BIN_CHANNEL, msg.id, STREAM_TTL),
        ]
        q_msg = getattr(query, "message", None)
        q_chat = getattr(q_msg, "chat", None)
        q_mid = getattr(q_msg, "id", None)
        if (
            PM_FILE_DELETE_TIME > 0
            and q_mid is not None
            and q_chat is not None
            and getattr(q_chat, "type", None) == enums.ChatType.PRIVATE
        ):
            extended_pm_ttl = max(PM_FILE_DELETE_TIME, min(STREAM_TTL, 3600))
            tasks.append(db.add_to_delete_queue(q_chat.id, q_mid, extended_pm_ttl))
            pm_pair = temp.PM_FILES.get(q_mid)
            if pm_pair and pm_pair.get("note_msg"):
                tasks.append(db.add_to_delete_queue(q_chat.id, pm_pair["note_msg"], extended_pm_ttl))
        await asyncio.gather(*tasks)
    except Exception as e:
        if not answered:
            await query.answer(f"Error: {e}", show_alert=True)
        else:
            logger.warning(f"Stream callback failed for {file_id}: {e}")
