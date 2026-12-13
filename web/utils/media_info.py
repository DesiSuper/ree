import asyncio
import logging
import time
from collections import OrderedDict

from pyrogram.file_id import FileId

from info import BIN_CHANNEL
from utils import temp

logger = logging.getLogger(__name__)

_TTL = 300
_MAX = 256
_CACHE = OrderedDict()
_INFLIGHT = {}


class MediaInfo:
    __slots__ = ("file_id", "file_id_obj", "file_size", "file_name", "mime_type", "is_video")

    def __init__(self, file_id, file_id_obj, file_size, file_name, mime_type, is_video):
        self.file_id = file_id
        self.file_id_obj = file_id_obj
        self.file_size = file_size
        self.file_name = file_name
        self.mime_type = mime_type
        self.is_video = is_video


def prime_media_info(msg):
    msg_id = getattr(msg, "id", None)
    media = getattr(msg, msg.media.value, None) if msg and getattr(msg, "media", None) else None
    if not msg_id or not media or not getattr(media, "file_id", None):
        return None
    try:
        file_id_obj = FileId.decode(media.file_id)
    except Exception:
        return None
    info = MediaInfo(
        file_id=media.file_id,
        file_id_obj=file_id_obj,
        file_size=getattr(media, "file_size", None) or 0,
        file_name=getattr(media, "file_name", None),
        mime_type=getattr(media, "mime_type", None),
        is_video=bool(getattr(msg, "video", None)),
    )
    _CACHE[msg_id] = (time.monotonic(), info)
    _CACHE.move_to_end(msg_id)
    while len(_CACHE) > _MAX:
        _CACHE.popitem(last=False)
    return info


async def _fetch(message_id):
    msg = await temp.BOT.get_messages(BIN_CHANNEL, message_id)
    return prime_media_info(msg)


async def get_media_info(message_id):
    hit = _CACHE.get(message_id)
    if hit and time.monotonic() - hit[0] < _TTL:
        _CACHE.move_to_end(message_id)
        return hit[1]

    task = _INFLIGHT.get(message_id)
    if task is None:
        task = asyncio.ensure_future(_fetch(message_id))
        _INFLIGHT[message_id] = task
        task.add_done_callback(lambda _t, _m=message_id: _INFLIGHT.pop(_m, None))
    return await asyncio.shield(task)
