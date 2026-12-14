import re
import time
import asyncio
import logging
import gc
from collections import deque
from pyrogram import Client, ContinuePropagation, filters, enums
from pyrogram.errors import FloodWait
from input_waiter import wait_for_user_message
from info import ADMINS, LOG_CHANNEL
from database.ia_filterdb import save_files_batch
from keyboards import ui_button, ui_keyboard
from utils import temp, get_readable_time
from Script import script

logger = logging.getLogger(__name__)
lock = asyncio.Lock()
INDEX_QUEUE = deque()
_QUEUE_ACTIVE = False
_QUEUE_SEQ = 0
_ACTIVE_MSG_KEY = None


def is_indexing_active():
    return _QUEUE_ACTIVE or lock.locked()


def _msg_key(msg):
    chat_id = getattr(getattr(msg, "chat", None), "id", None)
    msg_id = getattr(msg, "id", None)
    return (chat_id, msg_id) if (chat_id is not None and msg_id is not None) else None


async def _safe_edit(msg, bot, text, reply_markup=None):
    """Edit status message safely; handle FloodWait and fallback to send_message if deleted."""
    kwargs = {"reply_markup": reply_markup} if reply_markup is not None else {}
    for attempt in range(2):
        try:
            await msg.edit(text, **kwargs)
            return msg
        except FloodWait as e:
            if attempt == 0:
                await asyncio.sleep(e.value)
                continue
        except Exception as e:
            if "MESSAGE_NOT_MODIFIED" in str(e).upper():
                return msg
            break
    chat_target = getattr(getattr(msg, "chat", None), "id", None)
    if chat_target is not None and bot is not None:
        try:
            return await bot.send_message(chat_target, text, **kwargs)
        except Exception:
            logger.debug("Could not send fallback index status message", exc_info=True)
    return msg

# ─────────────────────────────────────────────
# 🧩 SHARED UI BUILDERS
# ✅ DRY: collection-picker का button-set + edit-text यहाँ दो बार हुबहू लिखा था
# (`ident == 'yes'` और `ident == 'ask_skip'` branches में) और indexing status text
# तीन बार (cancel / progress / complete)। एक जगह counter rename करना हो तो 3 जगह
# edit करना पड़ता था। अब दोनों एक ही helper से बनते हैं।
# ─────────────────────────────────────────────
def collection_picker_markup(chat, lst_msg_id, skip):
    """Primary / Cloud / Archive चुनने वाला inline keyboard"""
    return ui_keyboard([
        [
            ui_button('✅ PRIMARY', callback_data=f'index#start#{chat}#{lst_msg_id}#{skip}#primary'),
            ui_button('📂 CLOUD', callback_data=f'index#start#{chat}#{lst_msg_id}#{skip}#cloud')
        ],
        [
            ui_button('📦 ARCHIVES', callback_data=f'index#start#{chat}#{lst_msg_id}#{skip}#archive')
        ],
        [
            ui_button('❌ CANCEL', callback_data='close_data')
        ]
    ])

async def show_collection_picker(query, chat, lst_msg_id, skip):
    await query.message.edit(
        "🗂️ <b>Select Collection to Index:</b>\n"
        f"⏭️ Skip: <code>{skip}</code>\n\n"
        "• <b>PRIMARY</b> - Main database\n"
        "• <b>CLOUD</b> - Cloud storage\n"
        "• <b>ARCHIVES</b> - Archive storage",
        reply_markup=collection_picker_markup(chat, lst_msg_id, skip)
    )

def index_status_text(collection_type, time_taken, current, saved, duplicate,
                      deleted, no_media, unsupported, errors, badfiles):
    """Indexing progress/final report — cancel, progress और complete तीनों यही use करते हैं"""
    return (
        f"📚 Collection: <code>{collection_type.upper()}</code>\n"
        f"⏱ Time: <code>{time_taken}</code>\n\n"
        f"📨 Total Received: <code>{current}</code>\n"
        f"📁 Saved Files: <code>{saved}</code>\n"
        f"🔄 Duplicates: <code>{duplicate}</code>\n"
        f"🗑 Deleted: <code>{deleted}</code>\n"
        f"❌ No Media: <code>{no_media}</code>\n"
        f"⚠️ Unsupported: <code>{unsupported}</code>\n"
        f"❗ Errors: <code>{errors}</code>\n"
        f"🚫 Bad Files: <code>{badfiles}</code>"
    )

@Client.on_callback_query(filters.regex(r'^index#'))
async def index_files(bot, query):
    global _QUEUE_ACTIVE, _QUEUE_SEQ, _ACTIVE_MSG_KEY
    if not query.from_user or query.from_user.id not in ADMINS:
        return await query.answer('❌ Admin access required.', show_alert=True)
    data_parts = query.data.split('#')
    if len(data_parts) < 2 or data_parts[1] not in ('yes', 'ask_skip', 'start', 'cancel', 'qdel'):
        return await query.answer('❌ Invalid indexing request.', show_alert=True)
    ident = data_parts[1]
    expected = {'yes': 5, 'ask_skip': 4, 'start': 6, 'qdel': 3}
    if ident in expected:
        try:
            if len(data_parts) != expected[ident] or not data_parts[2]:
                raise ValueError
            if ident == 'qdel':
                int(data_parts[2])
            else:
                last = int(data_parts[3])
                if last <= 0:
                    raise ValueError
                if ident in ('yes', 'start') and not 0 <= int(data_parts[4]) <= last:
                    raise ValueError
                if ident == 'start' and data_parts[5] not in ('primary', 'cloud', 'archive'):
                    raise ValueError
        except ValueError:
            return await query.answer('❌ Invalid indexing request.', show_alert=True)
    await query.answer()
    
    if ident == 'yes':
        chat = data_parts[2]
        lst_msg_id = data_parts[3]
        skip = data_parts[4]
        
        await show_collection_picker(query, chat, lst_msg_id, skip)

    elif ident == 'ask_skip':
        chat = data_parts[2]
        lst_msg_id = data_parts[3]
        
        await query.message.edit("📝 <b>Send the number of messages to skip:</b>\n\nSend <code>0</code> to start from beginning.")
        
        try:
            msg = await wait_for_user_message(bot, chat_id=query.message.chat.id, user_id=query.from_user.id, timeout=60)
            skip = int(msg.text)
            if not 0 <= skip <= int(lst_msg_id):
                raise ValueError
        except (ValueError, TypeError, asyncio.TimeoutError):
            return await query.message.edit("❌ Invalid number or Timeout. Try again.")
        try:
            await msg.delete()
        except Exception:
            logger.debug("Could not delete indexing skip reply", exc_info=True)

        await show_collection_picker(query, chat, lst_msg_id, skip)

    
    elif ident == 'start':
        chat = data_parts[2]
        lst_msg_id = int(data_parts[3])
        skip = int(data_parts[4])
        collection = data_parts[5]
        msg = query.message

        try:
            chat = int(chat)
        except Exception:
            pass

        mkey = _msg_key(msg)
        if mkey is not None and (
            mkey == _ACTIVE_MSG_KEY
            or any(_msg_key(j["msg"]) == mkey for j in INDEX_QUEUE)
        ):
            return

        if is_indexing_active():
            _QUEUE_SEQ += 1
            job_id = _QUEUE_SEQ
            INDEX_QUEUE.append({
                "id": job_id,
                "lst_msg_id": lst_msg_id,
                "chat": chat,
                "msg": msg,
                "bot": bot,
                "skip": skip,
                "collection": collection,
            })
            pos = len(INDEX_QUEUE)
            q_btn = ui_keyboard([[ui_button('❌ Remove from Queue', callback_data=f'index#qdel#{job_id}')]])
            try:
                await msg.edit(
                    f"⏳ <b>Added to Indexing Queue (#{pos})</b>\n\n"
                    f"📚 Collection: <code>{collection.upper()}</code>\n"
                    f"📨 Target Messages: <code>{lst_msg_id}</code> (Skip: <code>{skip}</code>)\n\n"
                    "It will start automatically once the current index finishes.",
                    reply_markup=q_btn,
                )
            except Exception:
                logger.debug("Could not edit queued index message", exc_info=True)
            return

        _QUEUE_ACTIVE = True
        try:
            _ACTIVE_MSG_KEY = mkey
            msg = await _safe_edit(msg, bot, f"Starting Indexing to <b>{collection.upper()}</b> collection...")
            try:
                await index_files_to_db(lst_msg_id, chat, msg, bot, skip, collection)
            except Exception:
                logger.exception("Active indexing job raised unexpectedly")

            while True:
                if not INDEX_QUEUE:
                    break
                next_job = INDEX_QUEUE.popleft()
                n_msg = next_job["msg"]
                n_col = next_job["collection"]
                _ACTIVE_MSG_KEY = _msg_key(n_msg)
                n_msg = await _safe_edit(
                    n_msg,
                    next_job["bot"],
                    f"▶️ <b>Queue turn reached!</b>\n"
                    f"Starting Indexing to <b>{n_col.upper()}</b> collection...",
                )
                try:
                    await index_files_to_db(
                        next_job["lst_msg_id"],
                        next_job["chat"],
                        n_msg,
                        next_job["bot"],
                        next_job["skip"],
                        n_col,
                    )
                except Exception:
                    logger.exception("Queued indexing job raised unexpectedly")
        finally:
            _ACTIVE_MSG_KEY = None
            _QUEUE_ACTIVE = False
    
    elif ident == 'cancel':
        if not is_indexing_active():
            return await _safe_edit(query.message, bot, "ℹ️ No active indexing process.")
        temp.CANCEL = True
        extra = f"\n\n⏳ Queued jobs remaining: <code>{len(INDEX_QUEUE)}</code>" if INDEX_QUEUE else ""
        await _safe_edit(query.message, bot, "Trying to cancel Indexing..." + extra)

    elif ident == 'qdel':
        job_id = int(data_parts[2])
        removed = False
        for item in list(INDEX_QUEUE):
            if item["id"] == job_id:
                INDEX_QUEUE.remove(item)
                removed = True
                break
        if removed:
            await _safe_edit(query.message, bot, "🗑 <b>Removed from Indexing Queue.</b>")
        else:
            await _safe_edit(query.message, bot, "ℹ️ This job is already running or finished.")


@Client.on_message(filters.private & filters.user(ADMINS) & (filters.forwarded | filters.text))
async def auto_index(bot, message):
    if message.text and not message.text.startswith("https://t.me"):
        if not message.forward_from_chat:
            # This admin PM is not an indexing request. Returning alone would
            # consume it, so hand it to the search/command handlers instead.
            raise ContinuePropagation
    
    if message.forward_from_chat and message.forward_from_chat.type == enums.ChatType.CHANNEL:
        last_msg_id = message.forward_from_message_id
        chat_id = message.forward_from_chat.username or message.forward_from_chat.id
    
    elif message.text and message.text.startswith("https://t.me"):
        try:
            msg_link = message.text.strip().split("?")[0].rstrip("/").split("/")
            last_msg_id = int(msg_link[-1])
            chat_id = msg_link[-2]
            if chat_id.isnumeric():
                chat_id = int(("-100" + chat_id))
        except:
            return await message.reply('❌ Invalid message link!')
    else:
        raise ContinuePropagation
    
    try:
        chat = await bot.get_chat(chat_id)
    except Exception as e:
        return await message.reply(f'❌ Error: {e}')

    if chat.type != enums.ChatType.CHANNEL:
        return await message.reply("⚠️ I can only index channels.")

    buttons = [
        [
            ui_button('⚡ START INDEXING (Skip 0)', callback_data=f'index#yes#{chat_id}#{last_msg_id}#0')
        ],
        [
            ui_button('📝 CUSTOM SKIP', callback_data=f'index#ask_skip#{chat_id}#{last_msg_id}')
        ],
        [
            ui_button('❌ CANCEL', callback_data='close_data')
        ]
    ]
    queue_note = ""
    if is_indexing_active():
        q_pos = len(INDEX_QUEUE) + 1
        queue_note = (
            f"\n\n⏳ <i>Another index is running — selecting a collection will add this "
            f"to Queue (#{q_pos}) and auto-start next.</i>"
        )
    await message.reply(
        f'🗂️ <b>Ready to Index:</b>\n\n'
        f'📢 Channel: <b>{chat.title}</b>\n'
        f'📨 Total Messages: <code>{last_msg_id}</code>{queue_note}\n\n'
        f'Choose an option:',
        reply_markup=ui_keyboard(buttons)
    )


async def index_files_to_db(lst_msg_id, chat, msg, bot, skip, collection_type="primary"):
    start_time = time.time()
    last_update_time = time.time()
    
    total_files = 0
    duplicate = 0
    errors = 0
    deleted = 0
    no_media = 0
    unsupported = 0
    badfiles = 0
    current = skip
    
    # लॉगर इन्फो के लिए चैनल टाइटल निकालें
    try:
        chat_obj = await bot.get_chat(chat)
        chat_title = chat_obj.title
        chat_id_str = str(chat_obj.id)
    except:
        chat_title = "Unknown Channel"
        chat_id_str = str(chat)

    INDEX_BATCH_SIZE = 200
    pending_media = []

    async def _flush_batch():
        nonlocal total_files, duplicate, errors
        if not pending_media:
            return
        batch = pending_media[:]
        pending_media.clear()
        s, d, e = await save_files_batch(batch, collection_type=collection_type)
        total_files += s
        duplicate += d
        errors += e

    async with lock:
        temp.CANCEL = False
        try:
            async for message in bot.iter_messages(chat, lst_msg_id, skip):
                time_taken = get_readable_time(time.time() - start_time)
                
                if temp.CANCEL:
                    temp.CANCEL = False
                    await _flush_batch()
                    msg = await _safe_edit(
                        msg, bot,
                        "<b>✅ Successfully Cancelled!</b>\n"
                        + index_status_text(collection_type, time_taken, current, total_files,
                                            duplicate, deleted, no_media, unsupported, errors, badfiles),
                    )
                    
                    # ✅ FIX: कैंसिल होने पर भी LOG_CHANNEL में पूरी रिपोर्ट पुश करें
                    if LOG_CHANNEL:
                        try:
                            await bot.send_message(
                                LOG_CHANNEL,
                                script.LOG_INDEX_TXT.format(chat_title, chat_id_str, collection_type.upper(), current, total_files, duplicate, unsupported, errors) + "\n\n⚠️ <b>Status:</b> <code>Cancelled by Admin 🛑</code>"
                            )
                        except: pass
                    return
                
                current += 1
                
                # टेलीग्राम फ्लड प्रिवेंटर — हर 50 मैसेज + न्यूनतम 4 सेकंड का टाइम इंटरवल गैप
                if current % 50 == 0 and (time.time() - last_update_time > 4):
                    await _flush_batch()
                    last_update_time = time.time()
                    btn = [[
                        ui_button('CANCEL', callback_data=f'index#cancel#{chat}#{lst_msg_id}#{skip}')
                    ]]
                    try:
                        await msg.edit_text(
                            text="<b>📊 Indexing Progress</b>\n"
                                 + index_status_text(collection_type, time_taken, current, total_files,
                                                     duplicate, deleted, no_media, unsupported, errors, badfiles),
                            reply_markup=ui_keyboard(btn)
                        )
                    except FloodWait as e:
                        await asyncio.sleep(e.value)
                    except Exception:
                        pass
                
                if message.empty:
                    deleted += 1
                    continue
                elif not message.media:
                    no_media += 1
                    continue
                elif message.media not in [enums.MessageMediaType.VIDEO, enums.MessageMediaType.DOCUMENT]:
                    unsupported += 1
                    continue
                
                media = getattr(message, message.media.value, None)
                if not media:
                    unsupported += 1
                    continue
                
                file_size = getattr(media, 'file_size', 0)
                if collection_type != 'archive' and file_size < 2097152:
                    badfiles += 1
                    continue
                
                media.caption = message.caption
                try:
                    if getattr(media, 'file_name', None):
                        media.file_name = re.sub(r"@\w+|(_|\-|\.|\+)", " ", str(media.file_name)).strip()
                except:
                    pass

                # ⚡ Fast batch indexing: skip blocking 2-6 MB per-file probe downloads;
                # save_files_batch marks video-ish docs with meta.v=1 for lazy backfill.
                pending_media.append(media)
                if len(pending_media) >= INDEX_BATCH_SIZE:
                    await _flush_batch()
                    
        except Exception as e:
            try:
                await _flush_batch()
            except Exception:
                pass
            logger.error(f"Indexing Crash Intercepted: {e}")
            try:
                await msg.reply(f'❌ Index canceled due to Error - {e}')
            except Exception:
                await _safe_edit(msg, bot, f'❌ Index canceled due to Error - {e}')
        else:
            await _flush_batch()
            time_taken = get_readable_time(time.time() - start_time)
            msg = await _safe_edit(
                msg, bot,
                "<b>✅ Successfully Indexed!</b>\n"
                + index_status_text(collection_type, time_taken, current, total_files,
                                    duplicate, deleted, no_media, unsupported, errors, badfiles),
            )
            
            # 📢 ✅ FIX: इंडेक्सिंग सफलतापूर्वक ख़त्म होते ही LOG_CHANNEL में सुपर रिपोर्ट भेजें
            if LOG_CHANNEL:
                try:
                    await bot.send_message(
                        LOG_CHANNEL,
                        script.LOG_INDEX_TXT.format(
                            chat_title, 
                            chat_id_str, 
                            collection_type.upper(), 
                            current, 
                            total_files, 
                            duplicate, 
                            unsupported, 
                            errors
                        )
                    )
                except Exception as log_err:
                    logger.error(f"Failed to send indexing log to LOG_CHANNEL: {log_err}")
        finally:
            gc.collect() # अंतिम इन-मेमोरी क्लीनअप पैश ताकि कोएब रैम खाली रहे
