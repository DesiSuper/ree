"""Utility commands — /id (ID inspector) aur /restart (hard restart).

Pehle plugins/p_ttishow.py mein the; woh file admin-only bot mein bekaar
hone ki wajah se hata di gayi (welcome/ban/export/leave features gaye).
"""
import gc
import html
import os
import sys

from pyrogram import Client, filters, enums
from pyrogram.types import LinkPreviewOptions

from info import ADMINS
from utils import is_rate_limited


# ======================================================
# 🔄 CORE HARD RESTART SESSION MANAGER
# ======================================================
@Client.on_message(filters.command('restart') & filters.user(ADMINS))
async def restart_bot(c, m):
    msg = await m.reply("<b>🔄 Restructuring Session Rebuilding...\nHard Restarting Bot Application Engine...</b>")
    with open('restart.txt', 'w') as f:
        f.write(f"{m.chat.id} {msg.id}")

    # सॉकेट्स क्लोज़ करें और गार्बेज कलेक्ट करके फ्रेश पाइथन इंस्टेंस चालू करें
    gc.collect()
    os.execl(sys.executable, sys.executable, "bot.py")


# ======================================================
# 🆔 ADVANCED ID INSPECTOR (/id)
# ======================================================
def get_media_file_id(msg):
    """Extracts media object from message to get file_id and file_ref (Zero RAM Allocation)"""
    if not msg: return None, None
    for attr in ["photo", "video", "document", "audio", "voice", "animation", "sticker"]:
        media = getattr(msg, attr, None)
        if media:
            return media.file_id, getattr(media, "file_ref", "N/A")
    return None, None


@Client.on_message(filters.command("id"))
async def get_id(c, m):
    if is_rate_limited(m.from_user.id, "cmd_id", seconds=3):
        return

    r = m.reply_to_message
    u = r.from_user if r and r.from_user else m.from_user

    b = "👤 Member"
    if m.chat.type in (enums.ChatType.GROUP, enums.ChatType.SUPERGROUP):
        try:
            st = (await c.get_chat_member(m.chat.id, u.id)).status
            if st == enums.ChatMemberStatus.OWNER:
                b = "👑 Owner"
            elif st == enums.ChatMemberStatus.ADMINISTRATOR:
                b = "🛡️ Admin"
        except:
            pass

    full_name = html.escape(f"{u.first_name or ''} {u.last_name or ''}".strip(), quote=False)
    uname_esc = html.escape(u.username or 'N/A', quote=False)
    t = (f"🆔 <b>ID INFORMATION</b>\n\n"
         f"👤 <b>Name:</b> {full_name}\n"
         f"🦹 <b>User ID:</b> <code>{u.id}</code>\n"
         f"🏷 <b>Username:</b> @{uname_esc}\n"
         f"🌐 <b>DC ID:</b> <code>{u.dc_id or 'Unknown'}</code>\n"
         f"🤖 <b>Bot:</b> {'Yes' if u.is_bot else 'No'}\n"
         f"{b}\n🔗 <b>Profile:</b> <a href='tg://user?id={u.id}'>Open</a>\n\n"
         f"💬 <b>CHAT & MESSAGE</b>\n"
         f"🆔 <b>Chat ID:</b> <code>{m.chat.id}</code>\n"
         f"📩 <b>Msg ID:</b> <code>{m.id}</code>\n")

    if m.chat.type in (enums.ChatType.GROUP, enums.ChatType.SUPERGROUP):
        title_esc = html.escape(m.chat.title or '', quote=False)
        chat_uname = html.escape(m.chat.username or 'Private', quote=False)
        t += f"Status: <code>Active Group</code>\n📛 <b>Title:</b> {title_esc}\n🔗 <b>Link:</b> @{chat_uname}\n"

    if r:
        f_id, _ = get_media_file_id(r)
        if f_id:
            t += f"\n📂 <b>MEDIA DETAILS</b>\n🆔 <b>File ID:</b> <code>{f_id}</code>\n"

    await m.reply_text(t, parse_mode=enums.ParseMode.HTML, link_preview_options=LinkPreviewOptions(is_disabled=True))
