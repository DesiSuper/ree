import asyncio
import html
import re
import math
import logging
import gc
from lru import LRU  # ✅ LRU-Dict imported for Auto-Pilot RAM Management
from pyrogram import Client, ContinuePropagation, filters, enums
from pyrogram.types import LinkPreviewOptions
from keyboards import ui_button, ui_keyboard

from info import ADMINS, MAX_BOT_RESULTS, IS_PREMIUM, SPELL_CHECK, REACTIONS
from utils import is_premium, get_size, is_check_admin, temp, get_settings, save_group_settings, react_to_message
from database.ia_filterdb import get_search_results, get_db_spell_suggestions
from database.users_chats_db import db
from Script import script  

logger = logging.getLogger(__name__)

# ✅ Auto-Pilot RAM: सिर्फ ताज़ा 300 सर्च मेमोरी में रहेंगे, पुराने अपने आप डिलीट हो जाएंगे!
BUTTONS = LRU(300) 
SRC_TO_SHORT = {"master": "mst", "primary": "pri", "cloud": "cld", "archive": "arc", "all": "all"}
SHORT_TO_SRC = {"mst": "master", "pri": "primary", "cld": "cloud", "arc": "archive", "all": "all"}

# ✅ FIX: Spell-suggestions को callback_data में सीधे embed करने के बजाय यहाँ
# message-id के हिसाब से store किया जाता है, और callback_data में सिर्फ एक
# छोटा index भेजा जाता है। इससे लंबे suggestion नामों पर Telegram के 64-byte
# callback_data limit की वजह से बटन fail होने का खतरा खत्म हो जाता है।
SPELL_SUGGESTIONS = LRU(300)

# ⚡ स्मार्ट डिक्शनरी जो चालू टाइमर्स को ट्रैक करेगी ताकि रिसेट किया जा सके
ACTIVE_DELETE_TASKS = {}

# ⚡ AGGRESSIVE RAM PROTECTION (Koyeb Free Tier Safe Guard)
def check_cache_limit():
    """चूंकि BUTTONS अब LRU से ऑटो-कंट्रोल हो रहा है, हम सिर्फ temp.FILES को फ्लश करेंगे"""
    if len(temp.FILES) > 300:
        temp.FILES.clear()
        gc.collect()
        logger.info("🧹 Auto-Pilot RAM Cleaned: temp.FILES Flushed Successfully.")

async def is_valid_search(message):
    if not message.text or message.text.startswith("/"): return False
    # forward_date deprecated hai — Kurigram ab forward_origin deta hai.
    if getattr(message, "forward_origin", None) or message.photo or message.video or message.document: return False
    if message.entities and any(e.type in [enums.MessageEntityType.URL, enums.MessageEntityType.TEXT_LINK] for e in message.entities): return False
    if not any(c.isalnum() for c in message.text): return False
    return True

# ─────────────────────────────────────────────
# ⏰ SMART AUTO-DELETE WITH RESET ENGINE
# ─────────────────────────────────────────────
async def start_auto_delete_timer(client, chat_id, message_id, delay=300):
    """5 मिनट बाद मैसेज को डिलीट करने का टास्क, जो एक्टिविटी होने पर रिसेट हो सकता है"""
    task_key = f"{chat_id}_{message_id}"
    
    # अगर इस मैसेज का टाइमर पहले से चल रहा है, Outer Time Cancel (Reset) करें
    if task_key in ACTIVE_DELETE_TASKS:
        try:
            ACTIVE_DELETE_TASKS[task_key].cancel()
        except:
            pass

    async def _delete_task():
        try:
            await asyncio.sleep(delay)
            await client.delete_messages(chat_id, message_id)
        except asyncio.CancelledError:
            pass # टाइमर रिसेट होने पर बिना डिलीट किए बंद हो जाएगा
        except Exception as e:
            logger.error(f"Auto-delete runtime error: {e}")
        finally:
            # A cancelled timer can finish after its replacement was registered.
            # Never remove the replacement, but do clean up failures and cancels.
            if ACTIVE_DELETE_TASKS.get(task_key) is asyncio.current_task():
                ACTIVE_DELETE_TASKS.pop(task_key, None)

    # नया 5 मिनट का फ्रेश टाइमर टास्क सेट करें
    task = asyncio.create_task(_delete_task())
    ACTIVE_DELETE_TASKS[task_key] = task

# ─────────────────────────────────────────────
# 🧠 SPELL SUGGESTIONS: only searchable files in our own catalogue
# ─────────────────────────────────────────────
async def get_spell_suggestions(query, limit=5, collection_type="all"):
    return await get_db_spell_suggestions(query, limit=limit, collection_type=collection_type)

# ─────────────────────────────────────────────
# 🎨 UI HELPER FUNCTION (Minimalist Layout Lock)
# ─────────────────────────────────────────────
def get_filter_ui(search, files, total, act_src, offset, chat_id, req_id, key, next_off, simple_mode=True, delay=300):
    list_items = [
        f"📁 <a href='https://t.me/{temp.U_NAME}?start=file_{chat_id}_{f['_id']}'>[{get_size(f['file_size'])}] {html.escape(str(f['file_name']), quote=False)}</a>"
        for f in files
    ]
    files_text = "\n\n".join(list_items)
    
    total_pages = math.ceil(total / MAX_BOT_RESULTS)
    curr_page = (int(offset) // MAX_BOT_RESULTS) + 1
    
    delay_min = max(1, round(delay / 60))
    
    header_bq = (f"<blockquote>🎬 <b>Total:</b> {total}\n📚 <b>Source:</b> {act_src.upper()}\n"
                 f"📄 <b>Page:</b> {curr_page}/{total_pages}</blockquote>")
    footer_bq = f"<blockquote>⚠️ This message will delete in {delay_min}m.</blockquote>"
    
    cap = f"{header_bq}\n\n{files_text}\n\n{footer_bq}"

    btn = []
    
    act_src_lower = act_src.lower()
    act_src_short = SRC_TO_SHORT.get(act_src_lower, "all")

    nav = []
    prev_off = int(offset) - MAX_BOT_RESULTS
    if prev_off >= 0: 
        nav.append(ui_button("◀️ Prev", callback_data=f"nav_{req_id}_{key}_{prev_off}_{act_src_short}"))
        
    if next_off: 
        nav.append(ui_button("Next ▶️", callback_data=f"nav_{req_id}_{key}_{next_off}_{act_src_short}"))
    
    if nav: 
        btn.append(nav)

    if not simple_mode:
        col_btn = []
        for c in ["master", "primary", "cloud", "archive"]:
            # ✅ अगर सोर्स 'all' है तो सब पर टिक लगाओ, वरना सिर्फ उसी पर लगाओ जो मैच हो
            tick = "✅" if (act_src_lower == "all" or c == act_src_lower) else "📂"
            col_btn.append(ui_button(f"{tick} {c.title()}", callback_data=f"coll_{req_id}_{key}_{SRC_TO_SHORT[c]}"))
        # 4 tabs fit best as 2 rows — one row of 4 squeezes the labels.
        btn.append(col_btn[:2])
        btn.append(col_btn[2:])
        btn.append([ui_button("❌ Close Result", callback_data=f"close_{req_id}")])
    
    return cap, ui_keyboard(btn) if btn else None

# ─────────────────────────────────────────────
# ⚙️ INLINE GROUP SETTINGS UI CENTER
# ─────────────────────────────────────────────
def get_settings_markup(settings):
    s_del = "✅ ON" if settings.get("auto_delete", True) else "❌ OFF"
    s_spl = "✅ ON" if settings.get("spell_check", True) else "❌ OFF"
    s_btn = "🔲 SIMPLE" if settings.get("simple_mode", True) else "🔳 FULL"
    
    buttons = [
        [ui_button(f"⏳ Auto Delete: {s_del}", callback_data="set_toggle_auto_delete")],
        [ui_button(f"🧠 Spell Check: {s_spl}", callback_data="set_toggle_spell_check")],
        [ui_button(f"🎨 Buttons Style: {s_btn}", callback_data="set_toggle_simple_mode")],
        [ui_button("❌ Close Panel", callback_data="close_admin_panel")]
    ]
    return ui_keyboard(buttons)

@Client.on_message(filters.command("settings") & filters.group)
async def group_settings_panel(client, message):
    if not await is_check_admin(client, message.chat.id, message.from_user.id): return
    settings = await get_settings(message.chat.id)
    await message.reply(
        f"⚙️ <b>Welcome to Inline Control Center!</b>\n\nConfigure settings for <b>{message.chat.title}</b> 👇",
        reply_markup=get_settings_markup(settings)
    )

@Client.on_callback_query(filters.regex(r"^set_toggle_"))
async def toggle_settings_callback(client, query):
    try:
        if not await is_check_admin(client, query.message.chat.id, query.from_user.id):
            return await query.answer("❌ Only Group Admins can tweak settings!", show_alert=True)
        await query.answer()

        key = query.data.replace("set_toggle_", "")
        settings = await get_settings(query.message.chat.id)
        
        settings[key] = not settings.get(key, True)
        await save_group_settings(query.message.chat.id, key, settings[key])
        await query.message.edit_reply_markup(reply_markup=get_settings_markup(settings))
    except Exception as e:
        logger.error(f"Settings Toggle Error: {e}")

@Client.on_callback_query(filters.regex(r"^close_admin_panel"))
async def close_admin_panel(client, query):
    await query.answer()
    try: await query.message.delete()
    except: pass

# ─────────────────────────────────────────────
# 🔍 COMMAND CONTROLS (Group + PM Sync Done ✅)
# ─────────────────────────────────────────────
@Client.on_message(filters.command("button_style") & (filters.group | filters.private))
async def button_style_toggle(client, message):
    if message.chat.type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
        if not await is_check_admin(client, message.chat.id, message.from_user.id): return

    settings = await get_settings(message.chat.id)
    new_mode_val = not settings.get("simple_mode", True)
    await save_group_settings(message.chat.id, "simple_mode", new_mode_val)
    
    new_mode_str = "SIMPLE (Only Next/Prev)" if new_mode_val else "FULL (With Source Buttons)"
    await message.reply(f"✅ <b>Button style changed to:</b> **{new_mode_str}**")

@Client.on_message(filters.command("search") & filters.group)
async def search_toggle(client, message):
    if not await is_check_admin(client, message.chat.id, message.from_user.id): return
    if len(message.command) < 2: return await message.reply("Usage: `/search on` or `/search off`")
    state = True if message.command[1].lower() == "on" else False
    await save_group_settings(message.chat.id, "search_enabled", state)
    await message.reply(f"✅ Search is now **{'ENABLED' if state else 'DISABLED'}**")

# ─────────────────────────────────────────────
# 🔒 STRICT PREMIUM GATE PASSENGERS
# ─────────────────────────────────────────────
@Client.on_message(filters.private & filters.text & filters.incoming)
async def pm_search(client, message):
    if not await is_valid_search(message):
        raise ContinuePropagation
    uid = message.from_user.id
    
    if uid not in ADMINS and not await is_premium(uid, client):
        return await message.reply(
            script.PLAN_TXT.format(10, "@admin"),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
            reply_markup=ui_keyboard([[ui_button("💎 Buy Premium Plan", callback_data="activate_plan")]])
        )
    
    settings = await get_settings(message.chat.id)
    # 🔍 Default search mode = Master (deduped union, fastest). Admin /mode se
    # koi bhi collection chun sakta hai — jo mode abhi set hai, wahi yahan lagega.
    await auto_filter(client, message, collection_type=temp.SEARCH_MODE, settings=settings)

@Client.on_message(filters.group & filters.text & filters.incoming)
async def group_search(client, message):
    if not await is_valid_search(message):
        raise ContinuePropagation
    chat_id, user_id = message.chat.id, message.from_user.id

    settings = await get_settings(chat_id)
    if not settings.get("search_enabled", True): return
    
    if user_id not in ADMINS and not await is_premium(user_id, client): return

    text_lower = message.text.lower()
    
    if "http" in text_lower or "t.me/" in text_lower:
        if re.search(r"(?:http|www\.|t\.me/)", text_lower):
            if not await is_check_admin(client, chat_id, user_id):
                try: await message.delete()
                except: pass
                msg = await message.reply("❌ External Links not allowed in Premium Group!")
                await asyncio.sleep(5)
                try: await msg.delete()
                except: pass
                return

    # 🔍 Group search bhi current mode se (default: Master — duplicate copies
    # bina, ek hi lookup).
    await auto_filter(client, message, collection_type=temp.SEARCH_MODE, settings=settings)

# ─────────────────────────────────────────────
# 🚀 AUTO FILTER CORE (Locked to 12 Buttons)
# ─────────────────────────────────────────────
async def auto_filter(client, msg, collection_type="all", settings=None):
    check_cache_limit() 
    search = msg.text.strip()
    if REACTIONS and getattr(msg, "react", None):
        # Fire-and-forget: an acknowledgement must never delay search results.
        asyncio.create_task(react_to_message(msg, REACTIONS))
    
    counts_out = {}
    files, next_offset, total, act_src = await get_search_results(search, MAX_BOT_RESULTS, 0, collection_type=collection_type, counts_out=counts_out)

    if not settings: settings = await get_settings(msg.chat.id)
    is_simple_mode = settings.get("simple_mode", True)
    auto_delete = settings.get("auto_delete", True)

    if not files:
        # ✅ FIX: पहले सिर्फ़ global SPELL_CHECK env flag चेक होता था, group का अपना
        # "Spell Check ON/OFF" टॉगल (settings में save तो होता था, पढ़ा कभी नहीं जाता
        # था) पूरी तरह अनदेखा हो जाता था। अब global flag एक master kill-switch है,
        # और उसके अंदर per-group setting असल में मायने रखती है।
        if SPELL_CHECK and settings.get("spell_check", True):
            suggestions = await get_spell_suggestions(search, limit=5, collection_type=collection_type)
            if suggestions:
                try:
                    m = await msg.reply("🤔 Checking spelling...")
                except:
                    return
                # ✅ FIX: callback_data में सीधे suggestion टेक्स्ट के बजाय सिर्फ
                # index भेजा जाता है — असली नाम इस reply message के id के तहत
                # SPELL_SUGGESTIONS में रखा जाता है, इसलिए लंबे नामों पर भी
                # callback_data कभी 64-byte limit नहीं तोड़ता।
                skey = f"{m.chat.id}-{m.id}"
                SPELL_SUGGESTIONS[skey] = suggestions
                btn = [
                    [ui_button(f"🔍 {s[:100]}{'…' if len(s) > 100 else ''}", callback_data=f"spellchk_{msg.from_user.id}_{skey}_{i}")]
                    for i, s in enumerate(suggestions)
                ]
                # ✅ FIX: पहले caption में suggestions की पूरी लिस्ट फिर से लिखी
                # जाती थी, जबकि नीचे buttons में वही नाम पहले से दिख रहे होते हैं
                # — दोहराव अच्छा नहीं लगता, इसलिए caption अब सिर्फ छोटा सा prompt
                # है। साथ ही suggestions मौजूद होने पर "❌ not found" जैसा error
                # tone हटाकर सिर्फ "Did you mean" वाला दोस्ताना सवाल रखा है।
                # ✅ FIX: caption में search term फिर से लिखा जा रहा था, जबकि वो
                # पहले से ऊपर quoted reply (Mission/Flizz ब्लॉक) में दिख रहा
                # होता है — इसलिए अब caption सिर्फ "Did you mean?" रखा है।
                cap = "🤔 **Did you mean?**"
                try:
                    await m.edit_text(cap, reply_markup=ui_keyboard(btn))
                    if auto_delete:
                        asyncio.create_task(start_auto_delete_timer(client, m.chat.id, m.id, delay=300))
                except: pass
                return

        try:
            m = await msg.reply(script.NOT_FILE_TXT.format(msg.from_user.mention, html.escape(search, quote=False)))
            if auto_delete:
                asyncio.create_task(start_auto_delete_timer(client, m.chat.id, m.id, delay=15))
        except: pass
        return

    key = f"{msg.chat.id}-{msg.id}"
    temp.FILES[key] = files
    BUTTONS[key] = {"query": search, "counts": {collection_type: counts_out}}

    cap, markup = get_filter_ui(search, files, total, act_src, 0, msg.chat.id, msg.from_user.id, key, next_offset, is_simple_mode, delay=300)

    try:
        res = await msg.reply(cap, reply_markup=markup, link_preview_options=LinkPreviewOptions(is_disabled=True))
        if auto_delete:
            asyncio.create_task(start_auto_delete_timer(client, res.chat.id, res.id, delay=300))
    except Exception as e: 
        logger.error(f"Auto filter response error: {e}")

# ─────────────────────────────────────────────
# 📤 CALLBACK HANDLERS
# ─────────────────────────────────────────────
# ✅ BUG FIX (duplicate handler): `^close_` regex पर दो अलग-अलग handlers रजिस्टर थे —
# यहाँ close_callback और plugins/commands.py में close_cb। pyrogram दोनों को एक ही
# callback पर चलाता था, यानी हर "❌ Close" tap पर delete_messages दो बार चलता,
# दूसरी बार हमेशा MessageDeleteForbidden/MessageIdInvalid exception देता, और दोनों
# अपनी-अपनी सफाई करते थे (एक PM_FILES देखता, दूसरा auto-delete timer)।
# अब एक ही merged handler है जो दोनों की पूरी सफाई करता है, और साथ में search
# result cache (temp.FILES / BUTTONS) भी रिलीज़ करता है — पहले वो close के बाद
# LRU eviction तक RAM में टिका रहता था।
@Client.on_callback_query(filters.regex(r"^close_(?!admin_panel)"))
async def close_callback(client, query):
    try:
        # `close_data` (index cancel बटन) पर कोई owner चेक नहीं, `close_<uid>` पर है
        parts = query.data.split("_")
        if len(parts) > 1 and parts[1].isdigit() and int(parts[1]) != query.from_user.id:
            return await query.answer("❌ You cannot close this result!", show_alert=True)
        await query.answer()

        chat_id = query.message.chat.id
        current_msg_id = query.message.id

        # 1. इस मैसेज पर चल रहा auto-delete टाइमर रोकें (वरना बाद में बेकार API कॉल)
        task_key = f"{chat_id}_{current_msg_id}"
        task = ACTIVE_DELETE_TASKS.pop(task_key, None)
        if task:
            task.cancel()

        # 2. सर्च-रिज़ल्ट कैशे रिलीज़ करें
        search_key = f"{chat_id}-{current_msg_id}"
        temp.FILES.pop(search_key, None)
        BUTTONS.pop(search_key, None)

        # ✅ BUG FIX: अंधे की तरह -1/+1 डिलीट करने के बजाय सिर्फ बोट रिस्पांस और मूल यूज़र क्वेरी को ही डिलीट करें
        msg_ids_to_clean = [current_msg_id]
        reply_id = None
        if query.message.reply_to_message:
            reply_id = query.message.reply_to_message.id
        elif getattr(query.message, "reply_to_message_id", None):
            reply_id = query.message.reply_to_message_id
        if reply_id:
            msg_ids_to_clean.append(reply_id)
            reply_key = f"{chat_id}-{reply_id}"
            temp.FILES.pop(reply_key, None)
            BUTTONS.pop(reply_key, None)

        # 3. PM में भेजी गई फाइल + उसका "will delete in..." नोट भी साथ में साफ़ करें
        for k, v in list(temp.PM_FILES.items()):
            if v.get('file_msg') == current_msg_id or k == current_msg_id:
                if v.get('note_msg'):
                    msg_ids_to_clean.append(v['note_msg'])
                del temp.PM_FILES[k]
                break

        msg_ids_to_clean = [m for m in msg_ids_to_clean if m]
        # Delete the Telegram messages first (and clean DB queue concurrently) so
        # tapping Close responds instantly instead of waiting on MongoDB roundtrips.
        cleanup = [client.delete_messages(chat_id, msg_ids_to_clean)]
        cleanup.extend(db.remove_from_delete_queue(chat_id, mid) for mid in msg_ids_to_clean)
        await asyncio.gather(*cleanup, return_exceptions=True)
    except Exception:
        try: await query.message.delete()
        except: pass

@Client.on_callback_query(filters.regex(r"^spellchk_"))
async def spell_check_handler(client, query):
    answered = False
    try:
        # ✅ FIX: callback_data अब सिर्फ़ index रखता है; असली suggestion टेक्स्ट
        # SPELL_SUGGESTIONS[skey] से निकाला जाता है (देखें ऊपर wildcard-search हैंडलर)।
        _, req_id, skey, idx = query.data.split("_", 3)
        if int(req_id) != query.from_user.id:
            return await query.answer("❌ This suggestion is not for you!", show_alert=True)

        if skey != f"{query.message.chat.id}-{query.message.id}":
            return await query.answer("❌ This suggestion has expired, please search again.", show_alert=True)
        suggestions = SPELL_SUGGESTIONS.get(skey)
        if not suggestions or not idx.isdecimal() or int(idx) >= len(suggestions):
            return await query.answer("❌ This suggestion has expired, please search again.", show_alert=True)
        suggestion = suggestions[int(idx)]

        if IS_PREMIUM and query.from_user.id not in ADMINS and not await is_premium(query.from_user.id, client):
            return await query.answer("❌ Premium Expired!", show_alert=True)
        await query.answer("🔍 Searching...", show_alert=False)
        answered = True
        counts_out = {}
        # Spell-suggestion tap bhi current search mode se hi search karega.
        files, next_offset, total, act_src = await get_search_results(
            suggestion, MAX_BOT_RESULTS, 0, collection_type=temp.SEARCH_MODE, counts_out=counts_out)

        if not files:
            return await query.message.edit_text("❌ This file is no longer available. Please search again.")
            
        key = f"{query.message.chat.id}-{query.message.id}"
        temp.FILES[key] = files
        BUTTONS[key] = {"query": suggestion, "counts": {temp.SEARCH_MODE: counts_out}}
        
        settings = await get_settings(query.message.chat.id)
        is_simple_mode = settings.get("simple_mode", True)

        cap, markup = get_filter_ui(suggestion, files, total, act_src, 0, query.message.chat.id, query.from_user.id, key, next_offset, is_simple_mode, delay=300)
        await query.message.edit_text(cap, reply_markup=markup, link_preview_options=LinkPreviewOptions(is_disabled=True))
        
        if settings.get("auto_delete", True):
            asyncio.create_task(start_auto_delete_timer(client, query.message.chat.id, query.message.id, delay=300))
            
    except Exception as e:
        logger.error(f"Spellcheck Callback Error: {e}")
        if answered:
            # Preserve the buttons so a transient database error can be retried.
            return
        await query.answer("❌ Error during search!", show_alert=True)

# ─────────────────────────────────────────────
# 🔄 PAGINATION & PERFECT TIMER RESET SYNCHRONIZER
# ─────────────────────────────────────────────
@Client.on_callback_query(filters.regex(r"^(nav_|coll_)"))
async def pagination_handler(client, query):
    try:
        data = query.data.split("_")
        action, req, key = data[0], data[1], data[2]
        if int(req) != query.from_user.id: return await query.answer("❌ Not for you!", show_alert=True)
    except: return await query.answer("❌ Error!", show_alert=True)

    if IS_PREMIUM and query.from_user.id not in ADMINS and not await is_premium(query.from_user.id, client): 
        return await query.answer("❌ Premium Expired!", show_alert=True)

    entry = BUTTONS.get(key)
    if not entry: return await query.answer("❌ Search Expired!", show_alert=True)
    # Acknowledge before hitting the database so the button spinner clears
    # immediately; the page edit follows once the query finishes.
    await query.answer()
    search = entry["query"]

    # ✅ Default fallback changed to "all" to support multi-collection scrolling 
    offset, coll_short = (int(data[3]), data[4]) if action == "nav" else (0, data[3])
    coll_type = SHORT_TO_SRC.get(coll_short, "all")

    # ⚡ Isi tab ke liye count pehle se cached hai to dobara count_documents na chale (fast pagination)
    cached = entry["counts"].get(coll_type)
    counts_out = {}
    files, next_off, total, act_src = await get_search_results(
        search, MAX_BOT_RESULTS, offset, collection_type=coll_type,
        cached_counts=cached, counts_out=counts_out
    )
    if counts_out:
        entry["counts"][coll_type] = counts_out
    
    if not files:
        err = "❌ No more pages!" if action == "nav" else f"❌ No files in {coll_type.upper()}"
        try:
            await query.message.edit_text(err)
        except Exception:
            pass
        return

    temp.FILES[key] = files
    settings = await get_settings(query.message.chat.id)
    is_simple_mode = settings.get("simple_mode", True)
    auto_delete = settings.get("auto_delete", True)
    
    cap, markup = get_filter_ui(search, files, total, act_src, offset, query.message.chat.id, req, key, next_off, is_simple_mode, delay=300)

    try: 
        await query.message.edit_text(cap, reply_markup=markup, link_preview_options=LinkPreviewOptions(is_disabled=True))
        if auto_delete:
            asyncio.create_task(start_auto_delete_timer(client, query.message.chat.id, query.message.id, delay=300))
    except Exception as e:
        logger.error(f"Pagination delivery failure: {e}")
        if auto_delete:
            asyncio.create_task(start_auto_delete_timer(client, query.message.chat.id, query.message.id, delay=300))
