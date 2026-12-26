import asyncio
import logging
import random
import re
import secrets
import time
from dataclasses import dataclass, field

from pyrogram import Client, filters
from pyrogram.errors import BadRequest, FloodWait, MessageNotModified
from pymongo import ReturnDocument
from pymongo.errors import AutoReconnect, CursorNotFound
from keyboards import ui_button, ui_keyboard

from database.ia_filterdb import (
    FILE_COLLECTIONS, META_SCHEMA_VERSION, RESOLUTION_FAILURE_FIELD, apply_media_meta_update, groups,
    build_meta_migration_query, msg_media, propagate_file_fields,
)
from info import ADMINS, BIN_CHANNEL, LOG_CHANNEL, MEDIA_STORAGE_CHANNEL
from media_probe import VIDEO_EXTS, probe_telegram_file, should_probe_media
import library_maintenance
from utils import get_readable_time
from web.search_api import _invalidate_search_caches, thumb_cache

logger = logging.getLogger(__name__)
THUMB_QUERY = {"thumb_url": {"$not": re.compile(r"^TG_ID:"), "$ne": "NO_THUMB"},
               "thumb_source": {"$ne": "web"}, "thumb_admin_set": {"$ne": True}}
DELETE_BATCH = 100
REPAIR_PAGE_SIZE = 25
REPAIR_PAGE_ATTEMPTS = 3
_REPAIR_PROJECTION = {"_id": 1, "file_ref": 1, "file_id": 1, "file_name": 1,
                      "file_size": 1, "file_type": 1, "meta": 1,
                      "thumb_url": 1, "thumb_source": 1, "thumb_admin_set": 1, RESOLUTION_FAILURE_FIELD: 1}
# Per-collection record state survives restarts and marks interrupted work as retryable.
_RETRY_FIELD = "_repair_retry_run"
# A schema version only says metadata was stored, not that dimensions were
# successfully read from the file. Re-probe older records once, including v2.
RESOLUTION_PROBE_VERSION = 1
_VIDEO_FILENAME = re.compile(r"(?:\.|\s)(?:" + "|".join(sorted(re.escape(ext[1:]) for ext in VIDEO_EXTS)) + r")\s*$", re.I)
RESOLUTION_QUERY = {"$and": [
    {"meta.resolution_probe_v": {"$ne": RESOLUTION_PROBE_VERSION}},
    {"$or": [
        {RESOLUTION_FAILURE_FIELD: True},
        {"file_type": {"$in": ["video", "animation", "videonote", "video_note"]}},
        {"meta.mime": {"$regex": r"^video/", "$options": "i"}},
        {"file_name": _VIDEO_FILENAME},
    ]},
]}


@dataclass
class RepairRun:
    token: str = field(default_factory=lambda: secrets.token_hex(6))
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    status: object = None
    total: int = 0
    scanned: int = 0
    meta: int = 0
    probed: int = 0
    probe_failed: int = 0
    thumbs: int = 0
    no_thumb: int = 0
    errors: int = 0
    cleanup_errors: int = 0
    group_errors: int = 0
    started: float = field(default_factory=time.monotonic)


_active_run = None


def _needs_thumb(doc):
    thumb = doc.get("thumb_url")
    return (doc.get("thumb_source") != "web" and doc.get("thumb_admin_set") is not True and thumb != "NO_THUMB"
            and not (isinstance(thumb, str) and thumb.startswith("TG_ID:")))


def _needs_meta(doc):
    meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
    mime = meta.get("mime")
    return ("err" not in meta and
            (meta.get("v") != META_SCHEMA_VERSION or
             (doc.get("file_type") == "document" and isinstance(mime, str)
              and (mime.startswith("video/") or mime.startswith("audio/")))))


def _needs_resolution(doc):
    meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
    if meta.get("resolution_probe_v") == RESOLUTION_PROBE_VERSION:
        return False
    mime = str(meta.get("mime") or "").lower()
    return (doc.get(RESOLUTION_FAILURE_FIELD) is True
            or doc.get("file_type") in ("video", "animation", "videonote", "video_note")
            or mime.startswith("video/") or bool(_VIDEO_FILENAME.search(str(doc.get("file_name") or ""))))


def _valid_dimensions(probed):
    try:
        w, h = int(probed.get("w") or 0), int(probed.get("h") or 0)
        return 16 <= w <= 7680 and 16 <= h <= 4320
    except (AttributeError, TypeError, ValueError, OverflowError):
        return False


def _buttons(run):
    return ui_keyboard([[ui_button("🛑 Cancel repair", callback_data=f"repair_cancel:{run.token}")]])


def _summary(run, heading):
    return (f"<b>{heading}</b>\n\n"
            f"📂 Records processed: <code>{run.scanned:,}</code> (initially pending: <code>{run.total:,}</code>; source/Master counted separately)\n"
            f"🎬 Metadata updated: <code>{run.meta:,}</code> (resolution probed: <code>{run.probed:,}</code>)\n"
            f"⚠️ Resolution probe failed (retry): <code>{run.probe_failed:,}</code>\n"
            f"🖼 Thumbnails saved: <code>{run.thumbs:,}</code> (no thumbnail: <code>{run.no_thumb:,}</code>)\n"
            f"⚠️ Errors: <code>{run.errors:,}</code> (group covers: <code>{run.group_errors:,}</code>; cleanup: <code>{run.cleanup_errors:,}</code>)\n"
            f"⏱ Time: <code>{get_readable_time(time.monotonic() - run.started)}</code>")


async def _show(run, text, running=True):
    try:
        await run.status.edit(text, reply_markup=_buttons(run) if running else None)
    except MessageNotModified:
        pass
    except Exception:
        logger.warning("Could not update repair progress", exc_info=True)


async def _pause(run, seconds):
    try:
        await asyncio.wait_for(run.stop.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


async def _flush_messages(client, pending, run):
    while pending:
        batch = pending[:DELETE_BATCH]
        del pending[:DELETE_BATCH]
        try:
            await client.delete_messages(BIN_CHANNEL, batch)
        except FloodWait as exc:
            await asyncio.sleep(exc.value + 1)
            try:
                await client.delete_messages(BIN_CHANNEL, batch)
            except Exception:
                run.cleanup_errors += len(batch)
                logger.warning("Could not clean repair messages", exc_info=True)
        except Exception:
            run.cleanup_errors += len(batch)
            logger.warning("Could not clean repair messages", exc_info=True)


async def _update_thumb(collection, doc, value, run):
    observed_thumb = doc["thumb_url"] if "thumb_url" in doc else {"$exists": False}
    revision = secrets.token_hex(16)
    result = await collection.update_one(
        {"$and": [{"_id": doc["_id"], "thumb_url": observed_thumb}, THUMB_QUERY]},
        {"$set": {**value, "thumb_revision": revision}})
    if result.modified_count:
        empty_slots = [{"thumb_url": {"$exists": False}}, {"thumb_url": ""},
                       {"thumb_url": None}]
        if str(value.get("thumb_url", "")).startswith("TG_ID:"):
            empty_slots.append({"thumb_url": "NO_THUMB"})
        await propagate_file_fields(
            doc["_id"],
            set_fields={**value, "thumb_revision": revision},
            guard={"$or": empty_slots, "thumb_source": {"$ne": "web"}, "thumb_admin_set": {"$ne": True}},
            skip_collections=[collection],
        )
        try:
            await groups.update_many({"thumb_fid": doc["_id"]},
                                     {"$set": {"thumb_revision": revision}})
        except Exception:
            run.errors += 1
            run.group_errors += 1
            logger.warning("Thumbnail saved but group cover revision failed for %s; refresh group cover manually",
                           doc["_id"], exc_info=True)
        finally:
            for _cname in FILE_COLLECTIONS:
                thumb_cache.pop(f"{_cname}:{doc['_id']}", None)
            _invalidate_search_caches()
    return result


async def _repair_file(client, collection, doc, run, pending):
    need_meta, need_thumb = _needs_meta(doc), _needs_thumb(doc)
    need_resolution = _needs_resolution(doc)
    if not need_meta and not need_resolution and not need_thumb:
        return True
    fid = doc.get("file_ref") or doc.get("file_id") or doc.get("_id")
    if not fid:
        run.errors += 1
        return False

    incomplete = False
    for attempt in range(4):
        msg = None
        try:
            try:
                msg = await client.send_cached_media(chat_id=BIN_CHANNEL, file_id=fid)
            except BadRequest:
                run.errors += 1
                logger.warning("Could not fetch cached media for %s", doc.get("_id"), exc_info=True)
                return False

            media = msg_media(msg)
            if not media:
                raise RuntimeError("Cached message did not contain media")
            if need_meta or need_resolution:
                probed = {}
                probe_needed = (doc.get(RESOLUTION_FAILURE_FIELD) is True
                                or should_probe_media(media, doc.get("file_name", "")))
                if probe_needed:
                    try:
                        probed = await probe_telegram_file(
                            client, getattr(media, "file_id", None) or fid,
                            file_size=doc.get("file_size", 0) or 0,
                            file_name=str(doc.get("file_name", ""))) or {}
                    except FloodWait:
                        raise
                    except Exception:
                        logger.warning("Media probe failed for %s", doc.get("_id"), exc_info=True)
                if (probe_needed or need_resolution) and not _valid_dimensions(probed):
                    # Do not overwrite dimensions, migrate v2, or mark this video
                    # as verified when probing failed. Keep it retryable.
                    run.probe_failed += 1
                    incomplete = True
                    guard = {"meta.resolution_probe_v": {"$ne": RESOLUTION_PROBE_VERSION}}
                    await collection.update_one({"_id": doc["_id"], **guard},
                                                {"$set": {RESOLUTION_FAILURE_FIELD: True}})
                    await propagate_file_fields(doc["_id"], set_fields={RESOLUTION_FAILURE_FIELD: True},
                                                guard=guard, skip_collections=[collection], strict=True)
                    logger.warning("Resolution unverified for file %s; retry repair", doc.get("_id"))
                else:
                    marker = {"resolution_probe_v": RESOLUTION_PROBE_VERSION} if probe_needed else None
                    await apply_media_meta_update(collection, doc["_id"], media,
                                                  current_type=doc.get("file_type"), probed=probed or None,
                                                  extra_meta=marker, clear_resolution_failure=probe_needed)
                    run.meta += 1
                    _invalidate_search_caches()
                    if probe_needed:
                        run.probed += 1
                # FloodWait retries for the thumbnail must not re-run this step.
                need_meta = need_resolution = False

            if run.stop.is_set():
                return False
            if need_thumb:
                thumbnail_media = getattr(msg, "video", None) or getattr(msg, "document", None)
                thumbs = getattr(thumbnail_media, "thumbs", None) or []
                thumb_id = getattr(thumbs[0], "file_id", None) if thumbs else None
                if not isinstance(thumb_id, str) or len(thumb_id.strip()) <= 20 or "NO_THUMB" in thumb_id:
                    result = await _update_thumb(collection, doc, {"thumb_url": "NO_THUMB"}, run)
                    run.no_thumb += bool(result.modified_count)
                else:
                    buffer = await client.download_media(thumb_id, in_memory=True)
                    if not buffer:
                        raise RuntimeError("Thumbnail download returned no data")
                    try:
                        buffer.seek(0)
                        uploaded = await client.send_photo(chat_id=MEDIA_STORAGE_CHANNEL, photo=buffer)
                    finally:
                        buffer.close()
                    photo = getattr(uploaded, "photo", None)
                    sizes = getattr(photo, "sizes", None) if photo else None
                    new_id = getattr(sizes[-1], "file_id", None) if sizes else getattr(photo, "file_id", None)
                    if not new_id:
                        raise RuntimeError("Thumbnail upload returned no file ID")
                    result = await _update_thumb(collection, doc, {"thumb_url": f"TG_ID:{new_id}", "is_thumb_permanent": True}, run)
                    run.thumbs += bool(result.modified_count)
                need_thumb = False
            return not incomplete
        except FloodWait as exc:
            if attempt == 3:
                run.errors += 1
                logger.warning("Repair flood wait retries exhausted")
                return False
            await _show(run, _summary(run, f"⏳ Telegram rate limit: waiting {exc.value + 10}s"))
            await _pause(run, exc.value + 10)
            if run.stop.is_set():
                return False
        except Exception:
            run.errors += 1
            logger.warning("Repair failed for file %s", doc.get("_id"), exc_info=True)
            return False
        finally:
            if msg is not None:
                pending.append(msg.id)
                if len(pending) >= DELETE_BATCH:
                    await _flush_messages(client, pending, run)


async def _read_repair_page(collection, phase_query, run, *, last_id=None, has_last=False, cross_type=False):
    """Read and close one bounded page before any slow Telegram processing."""
    if has_last:
        # A normal range uses the _id index, but MongoDB's query comparisons
        # are type-bracketed. The infrequent expression fallback crosses BSON
        # types so an imported non-string ID cannot hide later records.
        seek = ({"$expr": {"$gt": ["$_id", {"$literal": last_id}]}} if cross_type
                else {"_id": {"$gt": last_id}})
        page_query = {"$and": [phase_query, seek]}
    else:
        page_query = phase_query
    for attempt in range(REPAIR_PAGE_ATTEMPTS):
        cursor = None
        try:
            cursor = collection.find(page_query, {"_id": 1}).sort("_id", 1).limit(REPAIR_PAGE_SIZE)
            return await cursor.to_list(length=REPAIR_PAGE_SIZE)
        except (CursorNotFound, AutoReconnect):
            if attempt + 1 == REPAIR_PAGE_ATTEMPTS:
                raise
            logger.warning("Repair page read interrupted in %s; retrying", collection.name, exc_info=True)
        finally:
            if cursor is not None:
                try:
                    await cursor.close()
                except Exception:
                    logger.warning("Could not close repair page cursor", exc_info=True)
        await _pause(run, min(2 ** attempt, 5))
        if run.stop.is_set():
            return []


async def run_repair(client, run):
    query = {"$or": [build_meta_migration_query(), RESOLUTION_QUERY, THUMB_QUERY]}
    pending = []
    interrupted = False
    try:
        pending_query = {"$or": [query, {_RETRY_FIELD: {"$exists": True}}]}
        counts = await asyncio.gather(*(col.count_documents(pending_query) for col in FILE_COLLECTIONS.values()))
        run.total = sum(counts)
        await _show(run, _summary(run, "🔄 Library repair running"))
        # Complete the fresh pass over *all* collections before old failures.
        # A record marked with this run's token must not be retried again in
        # the same run, even if it fails in the fresh pass.
        for retry_phase in (False, True):
            marker_filter = ({"$exists": True, "$ne": run.token} if retry_phase
                             else {"$exists": False})
            phase_query = ({_RETRY_FIELD: marker_filter} if retry_phase else
                           {"$and": [query, {_RETRY_FIELD: marker_filter}]})
            for (name, collection), count in zip(FILE_COLLECTIONS.items(), counts):
                if not count or run.stop.is_set():
                    continue
                logger.info("Repairing collection %s (%s)", name, "retry" if retry_phase else "new")
                last_id, has_last = None, False
                while not run.stop.is_set():
                    page = await _read_repair_page(collection, phase_query, run,
                                                   last_id=last_id, has_last=has_last)
                    if not page and has_last and not run.stop.is_set():
                        page = await _read_repair_page(collection, phase_query, run,
                                                       last_id=last_id, has_last=True, cross_type=True)
                    if not page:
                        break
                    for doc in page:
                        if run.stop.is_set():
                            break
                        last_id, has_last = doc["_id"], True
                        # Claim before Telegram work so cancellation or a crash
                        # also defers this record to a future run.
                        claimed = await collection.find_one_and_update(
                            {"$and": [{"_id": doc["_id"]}, phase_query]},
                            {"$set": {_RETRY_FIELD: run.token}},
                            projection=_REPAIR_PROJECTION, return_document=ReturnDocument.AFTER)
                        if claimed is None:
                            continue
                        run.scanned += 1
                        complete = await _repair_file(client, collection, claimed, run, pending)
                        if complete:
                            await collection.update_one(
                                {"_id": doc["_id"], _RETRY_FIELD: run.token},
                                {"$unset": {_RETRY_FIELD: ""}})
                        if run.scanned % 10 == 0 or run.scanned == run.total:
                            await _show(run, _summary(run, "🔄 Library repair running"))
                        if not run.stop.is_set():
                            await _pause(run, random.uniform(8.0, 14.0))
    except asyncio.CancelledError:
        interrupted = True
        raise
    except Exception:
        interrupted = True
        run.errors += 1
        logger.exception("Library repair stopped unexpectedly")
    finally:
        await _flush_messages(client, pending, run)
        heading = ("🛑 Library repair cancelled" if run.stop.is_set() else
                   "❌ Library repair interrupted" if interrupted else
                   "⚠️ Library repair finished with errors" if run.errors or run.cleanup_errors or run.probe_failed else
                   "✅ Library repair complete")
        report = _summary(run, heading)
        await _show(run, report, running=False)
        if LOG_CHANNEL:
            try:
                await client.send_message(LOG_CHANNEL, report)
            except Exception:
                logger.warning("Could not send library repair log", exc_info=True)


@Client.on_message(filters.command("repair_library") & filters.user(ADMINS))
async def repair_library_cmd(client, message):
    global _active_run
    if not message.from_user or message.from_user.id not in ADMINS:
        return
    if _active_run is not None:
        return await message.reply("⏳ A library repair is already running.")
    if not library_maintenance.try_begin_repair():
        return await message.reply("⚠️ A library repair is already running. Wait for it to finish.")
    run = _active_run = RepairRun()
    try:
        run.status = await message.reply("⚙️ Starting library repair…", reply_markup=_buttons(run))
        await run_repair(client, run)
    finally:
        if _active_run is run:
            _active_run = None
        library_maintenance.end_repair()


@Client.on_callback_query(filters.regex(r"^repair_cancel:"))
async def repair_cancel(client, query):
    run = _active_run
    if not query.from_user or query.from_user.id not in ADMINS:
        return await query.answer("❌ Admin only.", show_alert=True)
    if (not run or not run.status or query.data != f"repair_cancel:{run.token}"
            or query.message.chat.id != run.status.chat.id or query.message.id != run.status.id):
        return await query.answer("This repair is no longer running.", show_alert=True)
    run.stop.set()
    await query.answer("🛑 Stopping after the current operation.")
