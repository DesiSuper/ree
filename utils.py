import logging
import random
import re
import time
from zoneinfo import ZoneInfo
from datetime import datetime
from pyrogram import enums
from pyrogram.errors import FloodWait

from info import TIME_ZONE
# ✅ DRY: the premium plan's reset-state dict comes from the database layer itself
# (defined in one place) so utils/premium/users_chats_db all keep the same 11 keys.
from database.users_chats_db import db

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────
# 🧠 TEMP RUNTIME STORAGE (Central context bucket)
# ✅ FIX: USER_SESSIONS and REG_PENDING were not declared here before — login_routes.py
# created them at runtime after a `hasattr()` check, and web_assets.py / dashboard_
# routes.py / users_chats_db.py then read them via `hasattr()` again. The result was
# that before the first login, the RAM-session part of
# users_chats_db.get_today_logged_in_users_count() was silently skipped. All buckets
# are now declared in one place, so no hasattr guards are needed anywhere.
# ─────────────────────────────────────────────
class temp(object):
    START_TIME = 0
    BANNED_USERS, BANNED_CHATS = set(), set()
    ME, BOT, U_NAME, B_NAME = None, None, None, None
    # Web thumbnails/streaming depend on the Kurigram client. Keep this flag
    # False until Telegram auth has actually completed.
    BOT_READY = False
    CANCEL = False
    SEND_ALL_ENABLED = True
    # 🔍 Global search-source mode (master/primary/cloud/archive/all).
    # Default "master" — the deduped union collection; /mode switches it.
    SEARCH_MODE = "master"
    FILES, PM_FILES = {}, {}
    USER_SESSIONS = {}   # web dashboard login sessions  (web/login_routes.py)
    REG_PENDING = {}     # web registration OTP flow      (web/login_routes.py)

# ─────────────────────────────────────────────
# 💬 TELEGRAM MESSAGE REACTIONS (optional, config-driven)
# ─────────────────────────────────────────────
_reaction_warnings = set()

async def react_to_message(message, reactions, big=False):
    """React with one random configured emoji; never break the caller.

    Telegram may reject a reaction (invalid emoji, old message, FloodWait, or
    missing permission), so a failed reaction is intentionally non-fatal.
    """
    if not reactions or message is None:
        return False
    choices = reactions.split() if isinstance(reactions, str) else list(reactions)
    choices = [str(item) for item in choices if str(item).strip()]
    react = getattr(message, "react", None)
    if not choices or not callable(react):
        return False
    try:
        await react(random.choice(choices), big=big)
        return True
    except FloodWait as e:
        logger.warning("Reaction skipped: FloodWait %ss", getattr(e, "value", "?"))
    except Exception as e:
        # Surface a misconfigured/unsupported emoji once, but do not spam the
        # log for every search in a chat where reactions are not permitted.
        signature = f"{type(e).__name__}: {e}"
        if signature not in _reaction_warnings:
            _reaction_warnings.add(signature)
            logger.warning("Reaction skipped (%s): %s", type(e).__name__, e)
        else:
            logger.debug("Reaction skipped: %s", e)
    return False


# ─────────────────────────────────────────────
# 🛡️ RATE LIMITER UTILITY (Aggressive RAM Flush Sync)
# ─────────────────────────────────────────────
_rate_limits = {}

def is_rate_limited(user_id, action, seconds):
    """Blocks spam on heavy premium commands and force-flushes RAM."""
    key = f"{user_id}:{action}"
    now = time.time()
    
    # smart periodic cleanup (Koyeb RAM Safe Protection)
    if len(_rate_limits) > 300: # RAM leak guard threshold locked at 300
        cutoff = now - 60 
        expired_keys = [k for k, v in _rate_limits.items() if v < cutoff]
        for k in expired_keys:
            _rate_limits.pop(k, None)
            
    if key in _rate_limits and now - _rate_limits[key] < seconds:
        return True
        
    _rate_limits[key] = now
    return False

# ─────────────────────────────────────────────
# 👮 BOT CHAT ADMIN LOOKUP GUARD
# ─────────────────────────────────────────────
async def is_check_admin(bot, chat_id, user_id):
    try:
        return (await bot.get_chat_member(chat_id, user_id)).status in (
            enums.ChatMemberStatus.ADMINISTRATOR, 
            enums.ChatMemberStatus.OWNER
        )
    except: 
        return False

# ─────────────────────────────────────────────
# 🌍 SHARED LOCAL-TIME HELPER (naive datetime, TIME_ZONE-aware)
# ─────────────────────────────────────────────
# ⚠️ Note: database/users_chats_db.py also has a get_local_now(), but that one returns
# a tzinfo-AWARE datetime (for delete-queue scheduling). This one is deliberately kept
# naive (tzinfo-stripped) because premium plan 'expire' strings parse via strptime as
# naive datetimes, and comparing naive vs tz-aware datetimes raises TypeError in
# Python. The two are therefore kept separate on purpose — do not merge them.
# Deliberately kept separate — do not merge them.
def get_local_now():
    tz = ZoneInfo(TIME_ZONE)
    return datetime.now(tz).replace(tzinfo=None)

# ─────────────────────────────────────────────
# 💎 PREMIUM AUTO-VALIDATOR (Perfect info.py TIME_ZONE Sync)
# ─────────────────────────────────────────────
# ❌ FIX: 'broadcast_messages' (the old heavy broadcast-engine junk) is fully deleted.
# This enforces the no-repetition rule and a clean architecture.

# ─────────────────────────────────────────────
# ⚙️ TTL SETTINGS CACHE (Bounded Memory Leak Proof)
# ─────────────────────────────────────────────
_settings_cache = {}
_CACHE_TTL = 300 

async def get_settings(group_id):
    now = time.time()
    if group_id in _settings_cache:
        data, ts = _settings_cache[group_id]
        if now - ts < _CACHE_TTL:
            return data
            
    data = await db.get_settings(group_id)
    
    # ✅ FIX: bounded cache guard to stop the in-memory dictionary from growing uncapped
    if len(_settings_cache) > 200:
        _settings_cache.clear()
        
    _settings_cache[group_id] = (data, now)
    return data

async def save_group_settings(group_id, key, value):
    data = await get_settings(group_id)
    data[key] = value
    _settings_cache[group_id] = (data, time.time())
    await db.update_settings(group_id, data)

# ─────────────────────────────────────────────
# 📦 FORMATTING & RAIN TIME UTILS
# ─────────────────────────────────────────────
def get_size(size):
    units = ["Bytes", "KB", "MB", "GB", "TB"]
    size, i = float(size), 0
    while size >= 1024 and i < 4:
        size, i = size / 1024, i + 1
    return f"{size:.2f} {units[i]}"

def get_readable_time(seconds):
    res, periods = "", [('d', 86400), ('h', 3600), ('m', 60), ('s', 1)]
    for name, sec in periods:
        if seconds >= sec:
            val, seconds = divmod(seconds, sec)
            res += f"{int(val)}{name} "
    return res.strip() or "0s"

def get_duration_str(seconds):
    """Video/audio duration ko media-player style string me badalta hai.

    get_readable_time() se jaan-boojhkar alag hai: wo "1h 2m 3s" deta hai (uptime ke
    liye), jabki video cards par duniya bhar me "1:02:03" chalta hai.
    - duration na ho / 0 ho to "" (khali) — UI me chip hi nahi banega, "0:00" jaisa
      bekaar text nahi dikhega.
    - 1 ghante se chhota:  "M:SS"      (e.g. 12:34)
    - 1 ghante ya zyada:   "H:MM:SS"   (e.g. 1:02:03)
    """
    try:
        total = int(seconds)
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"

def get_wish():
    # ✅ FIX: garbage text and typos removed; synced with the custom timezone wish engine
    tz = ZoneInfo(TIME_ZONE)
    h = datetime.now(tz).hour
    return "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 🌞" if h < 12 else "ɢᴏᴏᴅ ᴀꜰᴛᴇʀɴᴏᴏɴ 🌗" if h < 18 else "ɢᴏᴏᴅ ᴇᴠᴇɴɪɴɢ 🌘"

async def get_seconds(time_string):
    # ✅ BUG FIX: previously only full words (min/hour/day) were valid; common shorthand
    # like "1m"/"1h"/"1d" (which admins usually type, and which get_readable_time()
    # itself outputs) never matched the regex — it silently returned 0, so the default
    # "5m" delay got applied and the user's time (e.g. "1m") was appended to the
    # keyword by mistake.
    # ⚠️ Order matters: longer words ("month","hour") come first so the regex does not
    # accidentally half-match them as the shorter prefixes ("m","h").
    match = re.match(
        r"(\d+)\s*(month|min|mo|m|hour|hr|h|day|d|year|y|sec|s)",
        time_string.strip(),
        re.IGNORECASE
    )
    if not match:
        return 0
    unit = match.group(2).lower()
    return int(match.group(1)) * {
        "s": 1, "sec": 1,
        "m": 60, "min": 60,
        "h": 3600, "hr": 3600, "hour": 3600,
        "d": 86400, "day": 86400,
        "mo": 2592000, "month": 2592000,
        "y": 31536000, "year": 31536000,
    }.get(unit, 0)

# 🛠️ PREMIUM LIFECYCLE TIME PARSERS
def parse_expire_time(e):
    if isinstance(e, datetime): 
        return e
    try: 
        return datetime.strptime(e, "%Y-%m-%d %H:%M:%S") if e else None
    except: 
        return None

# ❌ DEAD CODE REMOVED: there used to be a get_ist_str() that added +5:30 to dt and
# formatted it. Nothing in the whole repo called it (plugins/premium.py's own
# format_plan_expiry() is what is really used, and it does not add +5:30 because
# premium expiry is already stored in local time). The near-identical name only
# created confusion, so it was removed.

async def safe_del(c, cid, mids):
    try: 
        await c.delete_messages(cid, mids)
    except: 
        pass
