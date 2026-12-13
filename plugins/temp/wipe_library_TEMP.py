"""One-off admin tool: /wipe_library. Remove this file and restart after use.

PURGES every file document from Primary/Cloud/Archive/Master — permanently,
Recycle Bin me bhi NAHI jayega. Naya index karke test karne ke liye clean
slate chahiye tabhi use karo. Derived state (saved groups, recycle records,
search caches) bhi saaf hota hai taaki kuch stale na rahe.

Actors, Posts, users aur settings nahi chhoote — sirf library files.
It does not own any helpers used by indexing, search or streaming, so
deleting this plugin won't break those paths.
"""
import logging

from pyrogram import Client, enums, filters
from keyboards import ui_button, ui_keyboard

from database.ia_filterdb import (
    FILE_COLLECTIONS, group_search_cursors, groups, recycle_bin,
)
from info import ADMINS
from web import search_api
from web.search_api import _invalidate_search_caches, thumb_cache

logger = logging.getLogger(__name__)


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
    await message.reply(
        "🔥 <b>WIPE LIBRARY — PERMANENT DELETE</b>\n\n"
        f"Files: <b>{total}</b> ({lines})\n"
        f"Recycle Bin records: {recycle}\n"
        f"Saved groups: {saved_groups}\n\n"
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
    if query.from_user.id != initiator or query.from_user.id not in ADMINS:
        return await query.answer(
            "❌ Sirf jis admin ne shuru kiya tha wahi confirm kar sakta hai.",
            show_alert=True)
    await query.answer()
    try:
        await query.message.edit_text("🔥 Wiping library... please wait.")
    except Exception:
        pass

    deleted = {}
    try:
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

        # RAM caches bhi saaf — warna web purane ghost results dikha sakta hai.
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
        await query.message.edit_text(
            "✅ <b>Library wiped — permanent.</b>\n\n"
            f"Files deleted: <b>{total}</b> ({lines})\n"
            f"Recycle records purged: {recycle_res.deleted_count}\n"
            f"Saved groups removed: {group_res.deleted_count}\n\n"
            "Ab naya index kar sakte ho. Ye tool ab hata sakte ho: "
            "<code>plugins/temp/wipe_library_TEMP.py</code> delete karke "
            "bot restart karo."
        )
    except Exception as exc:
        logger.error("wipe_library failed: %s", exc, exc_info=True)
        try:
            await query.message.edit_text(f"❌ Wipe failed midway: {exc}")
        except Exception:
            pass
