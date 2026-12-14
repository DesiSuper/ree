import html
import logging

from pyrogram import Client, enums, filters
from keyboards import ui_button, ui_keyboard

from database.ia_filterdb import (
    FILE_COLLECTIONS, group_search_cursors, groups, recycle_bin, is_master_sync_running,
)
from info import ADMINS
import library_maintenance
from plugins import index
from web import search_api
from web.search_api import _invalidate_search_caches, thumb_cache

logger = logging.getLogger(__name__)


def _busy_reason():
    if library_maintenance.is_repairing():
        return "Library repair is active. Wait for it to finish first."
    if index.is_indexing_active():
        return "Indexing/queue is active. Cancel indexing and wait for it to finish first."
    if search_api.SCAN_STATE.get("running"):
        return "Group scan is active. Wait for the scan to finish first."
    if is_master_sync_running():
        return "Master sync is active. Wait for it to finish first."
    if library_maintenance.is_wiping():
        return "A library wipe is already in progress."
    return ""


async def _counts():
    per = {}
    for name, col in FILE_COLLECTIONS.items():
        try:
            per[name] = await col.estimated_document_count()
        except Exception:
            per[name] = -1

    async def _safe(col):
        try:
            return await col.estimated_document_count()
        except Exception:
            return -1

    return per, await _safe(recycle_bin), await _safe(groups)


@Client.on_message(filters.command("wipe_library") & filters.user(ADMINS))
async def wipe_library_cmd(client, message):
    per, recycle, saved_groups = await _counts()
    total = sum(v for v in per.values() if v > 0)
    lines = ", ".join(f"{name}={count}" for name, count in per.items())
    busy = _busy_reason()
    warning = f"⚠️ <b>{busy}</b>\n\n" if busy else ""
    await message.reply(
        "🔥 <b>WIPE LIBRARY — PERMANENT DELETE</b>\n\n"
        f"Estimated records: <b>{total}</b> ({lines})\n"
        "Master and source copies are counted separately.\n"
        f"Recycle Bin records: {recycle}\n"
        f"Saved groups: {saved_groups}\n\n"
        f"{warning}"
        "⚠️ Ye <b>SAB kuch hamesha ke liye delete</b> hoga — Recycle Bin me "
        "bhi nahi jayega, wapas NAHI aayega. Sirf tabhi chalao jab naya "
        "index karke fresh test karna ho.\n\n"
        "Confirm karo?",
        reply_markup=ui_keyboard([[
            ui_button("🔥 HAAN, SAB KUCH PERMANENTLY MITAO",
                      callback_data=f"wipe_lib#{message.from_user.id}",
                      style=enums.ButtonStyle.DANGER),
            ui_button("❌ ABORT", callback_data=f"close_{message.from_user.id}"),
        ]]),
    )


@Client.on_callback_query(filters.regex(r"^wipe_lib#"))
async def wipe_library_confirm(client, query):
    try:
        initiator = int(str(query.data).split("#")[1])
    except (ValueError, IndexError):
        initiator = None
    if not query.from_user or query.from_user.id != initiator or query.from_user.id not in ADMINS:
        return await query.answer(
            "❌ Sirf jis admin ne shuru kiya tha wahi confirm kar sakta hai.",
            show_alert=True)

    # Reserve before the first await. The indexing, group scan and master sync
    # start paths also check this process-local guard before starting work.
    reason = _busy_reason()
    if reason:
        return await query.answer("⚠️ " + reason, show_alert=True)
    if not library_maintenance.try_begin_wipe():
        return await query.answer("⚠️ A library wipe is already in progress.", show_alert=True)
    try:
        try:
            await query.answer()
        except Exception as exc:
            # A stale/failed confirmation must NEVER start a destructive wipe.
            logger.warning("Library wipe confirmation failed; no deletion started: %s", exc)
            try:
                await query.message.edit_text("⚠️ Confirmation expired or failed. Nothing was deleted; send /wipe_library again if still needed.")
            except Exception:
                logger.warning("Could not update expired wipe confirmation", exc_info=True)
            return
        try:
            await query.message.edit_text("🔥 Wiping library... please wait.")
        except Exception:
            logger.warning("Could not show wipe progress", exc_info=True)

        deleted = {}
        try:
            # Wait for in-flight group writes to finish before deleting groups.
            async with search_api._AUTO_GROUP_LOCK:
                for name, col in FILE_COLLECTIONS.items():
                    try:
                        res = await col.delete_many({})
                        deleted[name] = res.deleted_count
                    except Exception:
                        logger.error("wipe failed for %s", name, exc_info=True)
                        deleted[name] = -1
                recycle_res = await recycle_bin.delete_many({})
                group_res = await groups.delete_many({})
                try:
                    await group_search_cursors.delete_many({})
                except Exception:
                    logger.warning("group cursor purge failed", exc_info=True)

                thumb_cache.clear()
                _invalidate_search_caches()
                for cache in (getattr(search_api, "PREFETCH_CACHE", None),
                              getattr(search_api, "TRENDING_CACHE", None),
                              getattr(search_api, "_GH_CACHE", None),
                              getattr(search_api, "_SIB_CACHE", None)):
                    if cache is not None:
                        try:
                            cache.clear()
                        except Exception:
                            pass

            total = sum(v for v in deleted.values() if v > 0)
            lines = ", ".join(f"{name}={count}" for name, count in deleted.items())
            failed = [name for name, count in deleted.items() if count < 0]
            title = ("⚠️ <b>Wipe incomplete — some collections failed.</b>" if failed else
                     "✅ <b>Library wiped — permanent.</b>")
            detail = ("Check the log and retry only after reviewing failures." if failed else
                      "Ab naya index kar sakte ho. Ye tool ab hata sakte ho: "
                      "<code>plugins/temp/wipe_library_TEMP.py</code> delete karke bot restart karo.")
            await query.message.edit_text(
                f"{title}\n\n"
                f"Records deleted: <b>{total}</b> ({lines})\n"
                "Master and source copies are counted separately.\n"
                f"Recycle records purged: {recycle_res.deleted_count}\n"
                f"Saved groups removed: {group_res.deleted_count}\n\n"
                f"{detail}"
            )
        except Exception as exc:
            logger.error("wipe_library failed: %s", exc, exc_info=True)
            try:
                await query.message.edit_text(f"❌ Wipe failed midway. Check logs before retrying: {html.escape(str(exc))}")
            except Exception:
                logger.warning("Could not report wipe failure", exc_info=True)
    finally:
        library_maintenance.end_wipe()
