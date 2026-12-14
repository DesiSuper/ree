import re
import html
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
import library_maintenance

logger = logging.getLogger(__name__)
lock = asyncio.Lock()
INDEX_QUEUE = deque()
_QUEUE_ACTIVE = False
_QUEUE_SEQ = 0
_ACTIVE_MSG_KEY = None
_ACTIVE_JOB_KEY = None


def is_indexing_active():
    return _QUEUE_ACTIVE or lock.locked()


def _msg_key(msg):
    chat_id = getattr(getattr(msg, "chat", None), "id", None)
    msg_id = getattr(msg, "id", None)
    return (chat_id, msg_id) if (chat_id is not None and msg_id is not None) else None


# Do not let an unresponsive status update hold up the queue indefinitely.
STATUS_IO_TIMEOUT = 15


async def _safe_edit(msg, bot, text, reply_markup=None):
    # Pass None when clearing the keyboard rather than sending an empty inline
    # markup. The latter can be rejected, including by the fallback send.
    kwargs = {"reply_markup": reply_markup}
    for attempt in range(2):
        try:
            await asyncio.wait_for(msg.edit(text, **kwargs), timeout=STATUS_IO_TIMEOUT)
            return msg
        except FloodWait as e:
            logger.warning("Index status edit rate-limited for %ss", e.value)
            if attempt == 0:
                await asyncio.sleep(e.value)
                continue
        except Exception as e:
            if "MESSAGE_NOT_MODIFIED" in str(e).upper():
                return msg
            logger.warning("Index status edit failed (attempt %s/2): %s: %s", attempt + 1, type(e).__name__, e)
            if attempt == 0:
                await asyncio.sleep(1)
                continue

    # Avoid leaving an apparently active Cancel button on a stale progress card.
    try:
        await asyncio.wait_for(msg.edit_reply_markup(reply_markup=None), timeout=STATUS_IO_TIMEOUT)
    except Exception as e:
        if "MESSAGE_NOT_MODIFIED" not in str(e).upper():
            logger.warning("Could not clear stale index controls: %s: %s", type(e).__name__, e)
    chat_target = getattr(getattr(msg, "chat", None), "id", None)
    if chat_target is not None and bot is not None:
        try:
            fallback = await asyncio.wait_for(bot.send_message(chat_target, text, **kwargs),
                                              timeout=STATUS_IO_TIMEOUT)
            if fallback is not None:
                return fallback
        except Exception as e:
            logger.error("Could not deliver index status to the admin: %s: %s", type(e).__name__, e)
    else:
        logger.error("Could not deliver index status: missing chat or bot")
    return msg


def collection_picker_markup(chat, lst_msg_id, skip):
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
    global _QUEUE_ACTIVE, _QUEUE_SEQ, _ACTIVE_MSG_KEY, _ACTIVE_JOB_KEY
    if not query.from_user or query.from_user.id not in ADMINS:
        return await query.answer('❌ Admin access required.', show_alert=True)
    data_parts = query.data.split('#')
    if len(data_parts) < 2 or data_parts[1] not in ('yes', 'ask_skip', 'start', 'cancel', 'qdel'):
        return await query.answer('❌ Invalid indexing request.', show_alert=True)
    ident = data_parts[1]
    expected = {'yes': 5, 'ask_skip': 4, 'start': 6, 'cancel': 5, 'qdel': 3}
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
                if ident in ('yes', 'start', 'cancel') and not 0 <= int(data_parts[4]) <= last:
                    raise ValueError
                if ident == 'start' and data_parts[5] not in ('primary', 'cloud', 'archive'):
                    raise ValueError
        except ValueError:
            return await query.answer('❌ Invalid indexing request.', show_alert=True)
    if ident not in ('start', 'cancel', 'qdel'):
        await query.answer()

    if ident == 'yes':
        chat = data_parts[2]
        lst_msg_id = data_parts[3]
        skip = data_parts[4]

        await show_collection_picker(query, chat, lst_msg_id, skip)

    elif ident == 'ask_skip':
        chat = data_parts[2]
        lst_msg_id = data_parts[3]

        await query.message.edit("📝 <b>Send the number of messages to skip:</b>\n\nSend <code>0</code> to start from beginning.", reply_markup=ui_keyboard([]))

        try:
            msg = await wait_for_user_message(bot, chat_id=query.message.chat.id, user_id=query.from_user.id, timeout=60)
            skip = int(msg.text)
            if not 0 <= skip <= int(lst_msg_id):
                raise ValueError
        except (ValueError, TypeError, asyncio.TimeoutError):
            return await query.message.edit("❌ Invalid number or Timeout. Try again.", reply_markup=ui_keyboard([]))
        try:
            await msg.delete()
        except Exception:
            logger.debug("Could not delete indexing skip reply", exc_info=True)

        await show_collection_picker(query, chat, lst_msg_id, skip)


    elif ident == 'start':
        # This check and reservation below contain no await, so a wipe cannot
        # start between checking the guard and marking the queue active.
        if library_maintenance.is_wiping():
            return await query.answer('Library wipe in progress. Try indexing after it finishes.', show_alert=True)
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
            return await query.answer('This indexing request is already active or queued.', show_alert=False)

        if is_indexing_active():
            _QUEUE_SEQ += 1
            job_id = _QUEUE_SEQ
            announced = asyncio.Event()
            INDEX_QUEUE.append({
                "id": job_id,
                "announced": announced,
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
                await query.answer()
                await msg.edit(
                    f"⏳ <b>Added to Indexing Queue (#{pos})</b>\n\n"
                    f"📚 Collection: <code>{collection.upper()}</code>\n"
                    f"📨 Target Messages: <code>{lst_msg_id}</code> (Skip: <code>{skip}</code>)\n\n"
                    "It will start automatically once the current index finishes.",
                    reply_markup=q_btn,
                )
            except Exception:
                logger.debug("Could not edit queued index message", exc_info=True)
            finally:
                announced.set()
            return

        _QUEUE_ACTIVE = True
        try:
            _ACTIVE_MSG_KEY = mkey
            _ACTIVE_JOB_KEY = (str(chat), str(lst_msg_id), str(skip))
            temp.CANCEL = False
            try:
                await query.answer()
            except Exception:
                logger.debug("Could not acknowledge index request", exc_info=True)
            cancel_markup = ui_keyboard([[ui_button('CANCEL', callback_data=f'index#cancel#{chat}#{lst_msg_id}#{skip}')]])
            msg = await _safe_edit(
                msg, bot, f"Starting Indexing to <b>{collection.upper()}</b> collection...\n"
                          "Telegram may temporarily pause requests; indexing will continue after the wait.",
                reply_markup=cancel_markup,
            )
            _ACTIVE_MSG_KEY = _msg_key(msg) or mkey
            try:
                await index_files_to_db(lst_msg_id, chat, msg, bot, skip, collection)
            except Exception:
                logger.exception("Active indexing job raised unexpectedly")

            while True:
                if not INDEX_QUEUE:
                    break
                next_job = INDEX_QUEUE.popleft()
                _ACTIVE_MSG_KEY = _msg_key(next_job["msg"])
                _ACTIVE_JOB_KEY = None
                # A delayed queue announcement must never overwrite progress.
                await next_job["announced"].wait()
                n_msg = next_job["msg"]
                n_col = next_job["collection"]
                _ACTIVE_MSG_KEY = _msg_key(n_msg)
                _ACTIVE_JOB_KEY = (str(next_job["chat"]), str(next_job["lst_msg_id"]), str(next_job["skip"]))
                temp.CANCEL = False
                n_msg = await _safe_edit(
                    n_msg,
                    next_job["bot"],
                    f"▶️ <b>Queue turn reached!</b>\n"
                    f"Starting Indexing to <b>{n_col.upper()}</b> collection...\n"
                    "Telegram may temporarily pause requests; indexing will continue after the wait.",
                    reply_markup=ui_keyboard([[ui_button(
                        'CANCEL', callback_data=f'index#cancel#{next_job["chat"]}#{next_job["lst_msg_id"]}#{next_job["skip"]}'
                    )]]),
                )
                _ACTIVE_MSG_KEY = _msg_key(n_msg) or _ACTIVE_MSG_KEY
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
            _ACTIVE_JOB_KEY = None
            _QUEUE_ACTIVE = False
            temp.CANCEL = False

    elif ident == 'cancel':
        job_key = (data_parts[2], str(int(data_parts[3])), str(int(data_parts[4])))
        msg_key = _msg_key(query.message)
        if (not is_indexing_active() or job_key != _ACTIVE_JOB_KEY
                or (msg_key is not None and _ACTIVE_MSG_KEY is not None and msg_key != _ACTIVE_MSG_KEY)):
            await query.answer('This indexing job is no longer active.', show_alert=False)
            if msg_key != _ACTIVE_MSG_KEY:
                await _safe_edit(query.message, bot, "ℹ️ This indexing job is no longer active.")
            return
        # Set the flag before any await: this callback must never cancel the
        # next job if the current job finishes while Telegram acknowledges it.
        temp.CANCEL = True
        await query.answer('Cancelling this indexing job...', show_alert=False)

    elif ident == 'qdel':
        job_id = int(data_parts[2])
        removed = None
        for item in list(INDEX_QUEUE):
            if item["id"] == job_id:
                INDEX_QUEUE.remove(item)
                removed = item
                break
        if removed:
            await query.answer()
            await removed["announced"].wait()
            await _safe_edit(query.message, bot, "🗑 <b>Removed from Indexing Queue.</b>")
        else:
            # Do not overwrite progress if the queued job has already started.
            await query.answer('This job is already running or finished.', show_alert=False)


@Client.on_message(filters.private & filters.user(ADMINS) & (filters.forwarded | filters.text))
async def auto_index(bot, message):
    origin = getattr(message, "forward_origin", None)
    forward_chat = getattr(origin, "chat", None)
    if message.text and not message.text.startswith("https://t.me") and not forward_chat:
        raise ContinuePropagation

    if forward_chat and forward_chat.type == enums.ChatType.CHANNEL:
        last_msg_id = getattr(origin, "message_id", None)
        if not isinstance(last_msg_id, int) or last_msg_id <= 0:
            return await message.reply("❌ Original channel message ID is unavailable. Send a message link instead.")
        chat_id = forward_chat.username or forward_chat.id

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
    # A standalone control card has no reply chain. Kurigram can otherwise
    # fetch replied-to messages while parsing edits to a reply card; a Telegram
    # FloodWait on that fetch can stall the collection-selection callback.
    await bot.send_message(
        message.chat.id,
        f'🗂️ <b>Ready to Index:</b>\n\n'
        f'📢 Channel: <b>{chat.title}</b>\n'
        f'📨 Total Messages: <code>{last_msg_id}</code>{queue_note}\n\n'
        f'Choose an option:',
        reply_markup=ui_keyboard(buttons)
    )


async def index_files_to_db(lst_msg_id, chat, msg, bot, skip, collection_type="primary"):
    global _ACTIVE_JOB_KEY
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

    try:
        chat_obj = await bot.get_chat(chat)
        chat_title = chat_obj.title
        chat_id_str = str(chat_obj.id)
    except:
        chat_title = "Unknown Channel"
        chat_id_str = str(chat)

    INDEX_BATCH_SIZE = 100
    pending_media = []

    async def _flush_batch():
        nonlocal total_files, duplicate, errors
        if not pending_media:
            return
        batch = pending_media[:]
        s, d, e = await save_files_batch(batch, collection_type=collection_type)
        del pending_media[:len(batch)]
        total_files += s
        duplicate += d
        errors += e

    async with lock:
        async def finish_cancelled():
            global _ACTIVE_JOB_KEY
            nonlocal msg
            _ACTIVE_JOB_KEY = None
            temp.CANCEL = False
            await _flush_batch()
            time_taken = get_readable_time(time.time() - start_time)
            msg = await _safe_edit(
                msg, bot,
                "<b>✅ Successfully Cancelled!</b>\n"
                + index_status_text(collection_type, time_taken, current, total_files,
                                    duplicate, deleted, no_media, unsupported, errors, badfiles),
            )
            if LOG_CHANNEL:
                try:
                    await bot.send_message(
                        LOG_CHANNEL,
                        script.LOG_INDEX_TXT.format(chat_title, chat_id_str, collection_type.upper(), current, total_files, duplicate, unsupported, errors) + "\n\n⚠️ <b>Status:</b> <code>Cancelled by Admin 🛑</code>"
                    )
                except Exception:
                    logger.debug("Could not send cancellation log", exc_info=True)

        try:
            if temp.CANCEL:
                await finish_cancelled()
                return
            async for message in bot.iter_messages(chat, lst_msg_id, skip):
                time_taken = get_readable_time(time.time() - start_time)

                if temp.CANCEL:
                    await finish_cancelled()
                    return

                current += 1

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
                    except Exception as exc:
                        if "MESSAGE_NOT_MODIFIED" not in str(exc).upper():
                            logger.warning("Could not update indexing progress: %s", exc)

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

                pending_media.append(media)
                if len(pending_media) >= INDEX_BATCH_SIZE:
                    await _flush_batch()

            if temp.CANCEL:
                await finish_cancelled()
                return
            await _flush_batch()
            if temp.CANCEL:
                await finish_cancelled()
                return
            _ACTIVE_JOB_KEY = None
            time_taken = get_readable_time(time.time() - start_time)
            msg = await _safe_edit(
                msg, bot,
                "<b>✅ Successfully Indexed!</b>\n"
                + index_status_text(collection_type, time_taken, current, total_files,
                                    duplicate, deleted, no_media, unsupported, errors, badfiles),
            )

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
        except Exception as exc:
            _ACTIVE_JOB_KEY = None
            temp.CANCEL = False
            logger.exception("Indexing failed")
            # A failed batch stays pending; retry once before reporting the
            # failure. Database writes are deduplicated on retry.
            try:
                await _flush_batch()
            except Exception:
                logger.exception("Could not save pending files after indexing failure")
            await _safe_edit(msg, bot, "❌ Index stopped due to an error: " + html.escape(str(exc))
                             + "\nSome files may not have been saved; retry indexing if needed.")
        finally:
            gc.collect()
