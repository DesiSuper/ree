import asyncio
import logging
import math
import os
import time
from collections import deque

from pyrogram import Client, utils, raw
import pyrogram.errors as _herr
from pyrogram.types import Message
from pyrogram.errors import FloodWait
from pyrogram.file_id import FileId, FileType, ThumbnailSource
from utils import temp

logger = logging.getLogger(__name__)

PREFETCH = max(1, int(os.environ.get("STREAM_PREFETCH", "2")))
FETCH_CONCURRENCY = max(1, int(os.environ.get("STREAM_FETCH_CONCURRENCY", "2")))

_fetch_sem = None
_fetch_cooldown_until = 0.0


def _sem() -> asyncio.Semaphore:
    global _fetch_sem
    if _fetch_sem is None:
        _fetch_sem = asyncio.Semaphore(FETCH_CONCURRENCY)
    return _fetch_sem


async def _wait_for_fetch_cooldown():
    # Another in-flight request can extend the shared deadline while we sleep.
    while True:
        remaining = _fetch_cooldown_until - time.monotonic()
        if remaining <= 0:
            return
        await asyncio.sleep(remaining)


_RETRY_ERRORS = tuple(
    err for err in (
        asyncio.TimeoutError,
        OSError,
        getattr(_herr, "InternalServerError", None),
        getattr(_herr, "ServiceUnavailable", None),
        getattr(_herr, "BadMsgNotification", None),
    ) if err is not None
)


def chunk_size(length):
    return 2 ** max(min(math.ceil(math.log2(length / 1024)), 10), 2) * 1024

def offset_fix(offset, chunksize):
    return offset - (offset % chunksize)


class TGCustomYield:
    _session_locks = {}

    def __init__(self):
        self.main_bot = temp.BOT

    @staticmethod
    async def generate_file_properties(msg: Message) -> FileId:
        return FileId.decode(getattr(msg, msg.media.value).file_id)

    async def generate_media_session(self, c: Client, d: FileId):
        ms = c.media_sessions.get(d.dc_id)
        if ms:
            return ms

        lock = TGCustomYield._session_locks.setdefault(d.dc_id, asyncio.Lock())
        async with lock:
            ms = c.media_sessions.get(d.dc_id)
            if ms:
                return ms
            ms = await c.get_session(d.dc_id, is_media=True)
        return ms

    @classmethod
    def warm_media_session(cls, file_id_obj: FileId):
        bot = getattr(temp, "BOT", None)
        if not bot or not isinstance(file_id_obj, FileId):
            return None
        media_sessions = getattr(bot, "media_sessions", None)
        if isinstance(media_sessions, dict) and media_sessions.get(file_id_obj.dc_id):
            return None
        if not hasattr(bot, "get_session"):
            return None

        async def _warm():
            try:
                await cls().generate_media_session(bot, file_id_obj)
            except Exception:
                pass

        try:
            return asyncio.create_task(_warm())
        except RuntimeError:
            return None

    @staticmethod
    async def get_location(f: FileId):
        if f.file_type == FileType.CHAT_PHOTO:
            if f.chat_id > 0:
                peer = raw.types.InputPeerUser(user_id=f.chat_id, access_hash=f.chat_access_hash)
            elif f.chat_access_hash == 0:
                peer = raw.types.InputPeerChat(chat_id=-f.chat_id)
            else:
                peer = raw.types.InputPeerChannel(
                    channel_id=utils.get_channel_id(f.chat_id),
                    access_hash=f.chat_access_hash
                )
            return raw.types.InputPeerPhotoFileLocation(
                peer=peer,
                photo_id=f.media_id,
                big=f.thumbnail_source in (
                    ThumbnailSource.CHAT_PHOTO_BIG,
                    getattr(ThumbnailSource, "CHAT_PHOTO_BIG_LEGACY", ThumbnailSource.CHAT_PHOTO_BIG),
                ),
            )
        elif f.file_type == FileType.PHOTO:
            return raw.types.InputPhotoFileLocation(
                id=f.media_id, access_hash=f.access_hash,
                file_reference=f.file_reference, thumb_size=f.thumbnail_size
            )
        return raw.types.InputDocumentFileLocation(
            id=f.media_id, access_hash=f.access_hash,
            file_reference=f.file_reference, thumb_size=f.thumbnail_size
        )

    async def _get_chunk(self, ms, loc, offset, limit) -> bytes:
        global _fetch_cooldown_until
        query = raw.functions.upload.GetFile(location=loc, offset=offset, limit=limit)
        use_invoke = hasattr(ms, "invoke")
        attempts = 2 if use_invoke else 4
        for attempt in range(attempts):
            try:
                async with _sem():
                    await _wait_for_fetch_cooldown()
                    try:
                        if use_invoke:
                            r = await ms.invoke(query, retries=2, sleep_threshold=0)
                        else:
                            r = await ms.send(query)
                    except FloodWait as e:
                        wait = int(getattr(e, "value", None) or getattr(e, "seconds", 0) or 0)
                        _fetch_cooldown_until = max(_fetch_cooldown_until, time.monotonic() + wait + 0.5)
                        raise
                if isinstance(r, raw.types.upload.File):
                    return r.bytes
                logger.warning(f"GetFile unexpected response {type(r).__name__} @ {offset}")
                return b""
            except FloodWait as e:
                wait = int(getattr(e, "value", None) or getattr(e, "seconds", 0) or 0)
                if attempt == attempts - 1 or wait > 20:
                    raise
                logger.warning(f"GetFile FloodWait {wait}s @ {offset}; cooling down concurrent requests")
            except _RETRY_ERRORS as e:
                if attempt == attempts - 1:
                    raise
                logger.warning(f"GetFile retry {attempt + 1} @ {offset}: {e!r}")
                await asyncio.sleep(0.4 * (attempt + 1))
        return b""

    async def yield_file(
        self, msg,
        offset: int, first_cut: int, last_cut: int,
        parts: int, chunk_size: int
    ):
        file_props = msg if isinstance(msg, FileId) else await self.generate_file_properties(msg)
        ms = await self.generate_media_session(self.main_bot, file_props)
        loc = await self.get_location(file_props)

        pending = deque()
        sched_i, sched_off = 0, offset

        def _schedule():
            nonlocal sched_i, sched_off
            while sched_i < parts and len(pending) < PREFETCH:
                pending.append(asyncio.ensure_future(
                    self._get_chunk(ms, loc, sched_off, chunk_size)
                ))
                sched_i += 1
                sched_off += chunk_size

        try:
            _schedule()
            for i in range(1, parts + 1):
                chunk = await pending.popleft()
                _schedule()
                if not chunk:
                    break

                if parts == 1:
                    yield chunk[first_cut:last_cut]
                elif i == 1:
                    yield chunk[first_cut:]
                elif i == parts:
                    yield chunk[:last_cut]
                else:
                    yield chunk

                if len(chunk) < chunk_size:
                    break
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"Streaming error near offset {offset}: {e!r}")
            raise
        finally:
            for t in pending:
                t.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
