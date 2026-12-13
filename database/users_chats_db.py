import asyncio
import logging
import hashlib
import hmac
import secrets
import time
import weakref
from datetime import datetime, timedelta, timezone
from pymongo import ReturnDocument
from zoneinfo import ZoneInfo
from pymongo import AsyncMongoClient
from pymongo.errors import DuplicateKeyError
from info import (DATABASE_URL, DATABASE_NAME, FILE_CAPTION, 
                  SPELL_CHECK, PROTECT_CONTENT, AUTO_DELETE, TIME_ZONE)

logger = logging.getLogger(__name__)

# =========================================
# 🌍 TIMEZONE HELPER ENGINE
# =========================================
def get_local_now():
    """Returns live local time per info.py's TIME_ZONE"""
    tz = ZoneInfo(TIME_ZONE)
    return datetime.now(tz)

# =========================================
# 🌐 WEB AUTHENTICATION DATABASE (RAM Protected)
# =========================================
# New passwords use per-user salts and a deliberately expensive KDF. Legacy
# SHA-256 hashes are verified once and upgraded on a successful login.
PASSWORD_ITERATIONS = 600_000
_PASSWORD_GATES = weakref.WeakKeyDictionary()


def hash_password(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), bytes.fromhex(salt), PASSWORD_ITERATIONS).hex()
    return f'pbkdf2_sha256${PASSWORD_ITERATIONS}${salt}${digest}'


def verify_password(password, stored):
    if not isinstance(password, str) or not isinstance(stored, str):
        return False
    if '$' not in stored:
        # Legacy accounts used an unsalted sha256 hex string.
        try:
            return hmac.compare_digest(hashlib.sha256(password.encode('utf-8')).hexdigest(), stored)
        except TypeError:
            return False
    try:
        algorithm, rounds, salt, digest = stored.split('$')
        rounds = int(rounds)
        if (algorithm != 'pbkdf2_sha256' or not 1 <= rounds <= 2_000_000
                or len(salt) != 32 or len(digest) != 64):
            return False
        computed = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), bytes.fromhex(salt), rounds).hex()
        return hmac.compare_digest(computed, digest)
    except (ValueError, TypeError):
        return False


async def _password_work(func, *args):
    # Keep password hashing off the event loop and bound CPU-heavy work on the
    # small Koyeb instance. The gate is per loop (tests create multiple loops).
    loop = asyncio.get_running_loop()
    gate = _PASSWORD_GATES.get(loop)
    if gate is None:
        gate = _PASSWORD_GATES[loop] = asyncio.Semaphore(2)
    async with gate:
        return await asyncio.to_thread(func, *args)

# ── 🔐 OTP / Session settings ──
OTP_TTL = 600          # OTP valid for 10 minutes
OTP_MAX_TRIES = 5      # OTP cancelled after this many wrong attempts
OTP_MAX_SENDS = 3      # max OTPs sendable to one Telegram ID in 10 minutes


class OTPRateLimited(Exception):
    """OTP requested too frequently."""


class WebAuthDB:
    def __init__(self, db):
        self.col = db["web_users"] 
        self.sessions = db["web_sessions"]     # login sessions (survive restarts)
        
    async def create_user(self, tg_id, email, password):
        # strict projection {"_id": 1} applied to save cursor load
        if await self.col.find_one({"$or": [{"tg_id": tg_id}, {"email": email}]}, {"_id": 1}):
            return False, "Telegram ID or Email already registered!"
            
        user_data = {
            "tg_id": tg_id,
            "email": email,
            "password": await _password_work(hash_password, password),
            "joined_date": get_local_now() # centralized timezone sync
        }
        await self.col.insert_one(user_data)
        return True, "Account Created Successfully!"

    async def verify_login(self, email, password):
        if not isinstance(email, str) or not isinstance(password, str):
            return None
        user = await self.col.find_one({"email": email})
        if not user or not await _password_work(verify_password, password, user.get("password")):
            return None
        old_hash = user["password"]
        if '$' not in old_hash:
            new_hash = await _password_work(hash_password, password)
            result = await self.col.update_one(
                {"_id": user["_id"], "password": old_hash}, {"$set": {"password": new_hash}}
            )
            if not result.matched_count:
                # Another login may have upgraded the same legacy hash, or a
                # reset may have changed it. Authenticate against current data.
                user = await self.col.find_one({"_id": user["_id"], "email": email})
                if not user or not await _password_work(verify_password, password, user.get("password")):
                    return None
            else:
                user["password"] = new_hash
        return user

    # ───────────── 🔐 PASSWORD-RESET OTP ─────────────
    # ✅ FIX: otp_expiry used to be saved as a tz-aware datetime but read back
    # from MongoDB as naive — comparing the two raised TypeError, so even a correct
    # OTP crashed the reset with a 500. Time is now stored as epoch (number); no timezone mess.
    async def generate_otp(self, tg_id):
        # Compare-and-set the send counter: concurrent requests must not all
        # observe the same count and bypass the per-user rate limit.
        for _ in range(12):
            user = await self.col.find_one({"tg_id": tg_id}, {"otp_win": 1, "otp_sends": 1})
            if not user:
                return None
            now = time.time()
            win, sends = user.get("otp_win", 0), user.get("otp_sends", 0)
            if now - win > OTP_TTL:
                win, sends = now, 0
            if sends >= OTP_MAX_SENDS:
                raise OTPRateLimited()
            otp = str(secrets.randbelow(900000) + 100000)
            condition = {"_id": user["_id"]}
            for field in ("otp_win", "otp_sends"):
                condition[field] = user[field] if field in user else {"$exists": False}
            result = await self.col.update_one(condition, {
                "$set": {"otp": otp, "otp_exp": now + OTP_TTL, "otp_tries": 0,
                         "otp_win": win, "otp_sends": sends + 1},
                "$unset": {"otp_expiry": ""}})
            if result.matched_count:
                return otp
        raise OTPRateLimited()

    async def verify_otp_and_reset(self, tg_id, otp, new_password):
        otp = str(otp or "").strip()
        if not otp or not new_password:
            return False
        # every attempt is counted first (atomic) so concurrent guesses cannot slip past the limit
        user = await self.col.find_one_and_update(
            {"tg_id": tg_id, "otp": {"$exists": True}},
            {"$inc": {"otp_tries": 1}},
            projection={"otp": 1, "otp_exp": 1, "otp_tries": 1},
            return_document=ReturnDocument.AFTER)
        if not user:
            return False
        clear = {"$unset": {"otp": "", "otp_exp": "", "otp_tries": "", "otp_expiry": ""}}
        # Only act on the exact OTP observed above: a concurrent request may
        # already have consumed it or issued a newer one.
        current_otp = {"tg_id": tg_id, "otp": user.get("otp"), "otp_exp": user.get("otp_exp")}
        if user.get("otp_exp", 0) <= time.time() or user.get("otp_tries", 0) > OTP_MAX_TRIES:
            await self.col.update_one(current_otp, clear)
            return False
        if not hmac.compare_digest(str(user.get("otp", "")).encode(), otp.encode()):
            if user.get("otp_tries", 0) >= OTP_MAX_TRIES:
                await self.col.update_one(current_otp, clear)
            return False
        new_hash = await _password_work(hash_password, new_password)
        result = await self.col.update_one(
            {"tg_id": tg_id, "otp": user.get("otp"),
             "otp_exp": {"$eq": user.get("otp_exp"), "$gt": time.time()},
             "otp_tries": {"$lte": OTP_MAX_TRIES}},
            {"$set": {"password": new_hash}, **clear})
        return bool(result.matched_count)

    # ───────────── 🍪 LOGIN SESSIONS (in DB, so no logout on restart/redeploy) ─────────────
    async def create_session(self, sid, tg_id, expiry):
        await self.sessions.replace_one(
            {"_id": sid},
            {"_id": sid, "tg_id": tg_id, "expiry": expiry,
             "expire_at": datetime.fromtimestamp(expiry, tz=timezone.utc)},   # TTL index deletes it once the time passes
            upsert=True)

    async def get_session(self, sid):
        d = await self.sessions.find_one({"_id": sid}, {"tg_id": 1, "expiry": 1})
        if d and d.get("expiry", 0) > time.time():
            return {"tg_id": d["tg_id"], "expiry": d["expiry"]}
        return None

    async def delete_session(self, sid):
        await self.sessions.delete_one({"_id": sid})

    async def delete_user_sessions(self, tg_id):
        await self.sessions.delete_many({"tg_id": tg_id})


# =========================================
# 🤖 BOT & MAIN DATABASE — RAM & Security Guarded
# =========================================
class Database:
    def __init__(self):
        # ✅ PYMONGO ASYNC ENGINE: safe tuning against Koyeb idle throttling and connection DROPs
        self.client = AsyncMongoClient(
            DATABASE_URL, 
            minPoolSize=2,            # 2 warm connections: first click/query doesn't pay TLS setup
            maxPoolSize=15,           # 15-connection pool for heavy traffic
            maxIdleTimeMS=300000,     # idle sockets stay warm for 5 min (was 30s)
            waitQueueTimeoutMS=10000, # fail in 10s if the pool is saturated — never hang forever
            serverSelectionTimeoutMS=5000
        )
        self.db = self.client[DATABASE_NAME]
        
        # Collections
        self.users, self.groups = self.db.Users, self.db.Groups
        self.settings = self.db.Settings
        self.delete_queue = self.db.AutoDeleteQueue 

    async def _ensure_indexes(self):
        # index sync for bot collections
        for col in [self.users, self.groups, self.settings]:
            try: 
                await col.create_index("id", unique=True)
            except Exception as e: 
                logger.warning(f"Index warn: {e}")
        
        # ✅ NEW UPGRADE: strict unique index tuning for WebAuthDB (web_users) — RAM and COLLSCAN protection
        try:
            web_users = self.db["web_users"]
            await web_users.create_index("tg_id", unique=True)
            await web_users.create_index("email", unique=True)
            logger.info("✅ Web Auth unique indexes (tg_id, email) initialized successfully.")
            web_sessions = self.db["web_sessions"]
            await web_sessions.create_index("expire_at", expireAfterSeconds=0)   # sessions self-delete once expired
            await web_sessions.create_index("tg_id")
        except Exception as e:
            if "already exists" not in str(e):
                logger.warning(f"Web Auth Index warn: {e}")
        
        # if an old invalid 'id_1' index is sitting in the database queue, destroy it completely
        try:
            await self.delete_queue.drop_index("id_1")
            logger.info("🗑️ Old defective unique index 'id_1' dropped from AutoDeleteQueue.")
        except Exception:
            pass # safe bypass if it does not already exist

        # index sync for the auto-delete queue
        try:
            await self.delete_queue.create_index([("delete_at", 1)])
        except: pass

    # ⚙️ Default Global Settings Config
    df_set = {"file_secure": PROTECT_CONTENT, "spell_check": SPELL_CHECK, "auto_delete": AUTO_DELETE, "caption": FILE_CAPTION, "search_enabled": True, "blacklist": [], "dlink": {}, "notes": {}}

    df_ban = {"is_banned": False, "ban_reason": ""}
    df_chat = {"is_disabled": False, "reason": ""}

    # ───────────────── USERS (Strict Premium Model) ─────────────────
    async def add_user(self, uid, name): 
        await self.users.update_one({"id": int(uid)}, {"$set": {"name": name}, "$setOnInsert": {"ban_status": self.df_ban}}, upsert=True)
        
    async def is_user_exist(self, uid): 
        return bool(await self.users.find_one({"id": int(uid)}, {"_id": 1}))
        
    async def total_users_count(self): 
        return await self.users.count_documents({})
    
    # 'get_all_users' (old broadcast cursor) has been removed entirely to avoid RAM leaks.
    
    # ───────────────── GROUPS ─────────────────
    async def add_chat(self, gid, title): 
        await self.groups.update_one({"id": int(gid)}, {"$set": {"title": title}, "$setOnInsert": {"settings": self.df_set, "chat_status": self.df_chat}}, upsert=True)
        
    async def get_chat(self, gid): 
        return (await self.groups.find_one({"id": int(gid)}, {"chat_status": 1}) or {}).get("chat_status", None)
        
    async def total_chat_count(self): 
        return await self.groups.count_documents({})
    
    # ───────────────── SETTINGS & INLINE UI MGMT ─────────────────
    async def update_settings(self, gid, st): 
        await self.groups.update_one({"id": int(gid)}, {"$set": {"settings": st}}, upsert=True)
        
    async def get_settings(self, gid): 
        return {**self.df_set, **((await self.groups.find_one({"id": int(gid)}, {"settings": 1})) or {}).get("settings", {})}
    
    # ───────────────── BOT FEATURE FLAGS ─────────────────
    async def get_send_all_enabled(self):
        """Global admin switch for the Send All group buttons (default ON)."""
        doc = await self.settings.find_one({"id": "send_all_enabled"}, {"value": 1})
        return True if not doc else bool(doc.get("value", True))

    async def set_send_all_enabled(self, enabled):
        await self.settings.update_one(
            {"id": "send_all_enabled"},
            {"$set": {"value": bool(enabled)}},
            upsert=True,
        )

    # 🔍 Global search-source mode: bot kis collection me search kare.
    # Default "master" (deduped union — fastest + no duplicate results).
    SEARCH_MODES = ("master", "primary", "cloud", "archive", "all")

    async def get_search_mode(self):
        """Persisted search mode (default: master)."""
        doc = await self.settings.find_one({"id": "search_mode"}, {"value": 1})
        val = str((doc or {}).get("value") or "").strip().lower()
        return val if val in self.SEARCH_MODES else "master"

    async def set_search_mode(self, mode):
        mode = str(mode or "").strip().lower()
        if mode not in self.SEARCH_MODES:
            raise ValueError(f"Invalid search mode: {mode}")
        await self.settings.update_one(
            {"id": "search_mode"},
            {"$set": {"value": mode}},
            upsert=True,
        )

    # 🔐 Stream link signing secret (HMAC key) — random, DB-persisted.
    async def get_stream_secret(self):
        """Stream link HMAC key. Pehli baar par random generate karke Settings
        mein save hota hai; restarts/multiple workers par wahi secret milta
        hai (signed links stable rehte hain)."""
        secret = secrets.token_urlsafe(32)
        doc = await self.settings.find_one_and_update(
            {"id": "stream_secret"},
            {"$setOnInsert": {"value": secret}},
            upsert=True, return_document=ReturnDocument.AFTER,
        )
        return doc["value"]

    # ───────────────── SECURITY STATS BREAKDOWN ─────────────────
    async def get_banned(self):
        banned_users = [u["id"] async for u in self.users.find({"ban_status.is_banned": True}, {"id": 1})]
        banned_groups = [g["id"] async for g in self.groups.find({"chat_status.is_disabled": True}, {"id": 1})]
        return banned_users, banned_groups

    # ───────────────── ⏳ PERSISTENT AUTO-DELETE QUEUE ENGINE ─────────────────
    async def add_to_delete_queue(self, chat_id, message_id, delay_seconds):
        if not chat_id or not message_id:
            return False 
            
        # Elapsed time is measured in UTC so DST transitions cannot shift the deadline.
        delete_at = get_local_now().astimezone(timezone.utc) + timedelta(seconds=delay_seconds)
        
        # build a totally unique chat-id + message-id combo string so the 'id: null' mess is gone for good!
        task_id = f"{int(chat_id)}_{int(message_id)}"
        
        await self.delete_queue.update_one(
            {"_id": task_id},
            {
                "$set": {
                    "_id": task_id,
                    "chat_id": int(chat_id),
                    "message_id": int(message_id),
                    "delete_at": delete_at
                }
            },
            upsert=True
        )

    async def get_expired_delete_tasks(self):
        now = get_local_now()
        # Bounded batch: a large backlog must not monopolise the event loop and
        # delay /start, searches or callback edits. The next 15 s cycle continues.
        return self.delete_queue.find({"delete_at": {"$lte": now}}).sort("delete_at", 1).limit(100)

    async def remove_from_delete_queue(self, chat_id, message_id):
        # when removing a delete task, target the unique combo key directly
        task_id = f"{int(chat_id)}_{int(message_id)}"
        await self.delete_queue.delete_one({"_id": task_id})

    # ───────────────── 🔐 PERSISTENT BOT SESSION (MONGO) ─────────────────
    @staticmethod
    def _bot_session_doc_id(bot_token: str) -> str:
        digest = hashlib.sha256((bot_token or "").encode("utf-8")).hexdigest()[:16]
        return f"tg_bot_session:{digest}"

    async def get_bot_session(self, bot_token: str) -> str:
        try:
            doc = await self.settings.find_one({"id": self._bot_session_doc_id(bot_token)})
            val = (doc or {}).get("session_string") or ""
            return val if isinstance(val, str) else ""
        except Exception as e:
            logger.warning(f"Could not read saved Telegram session from DB: {e}")
            return ""

    async def save_bot_session(self, bot_token: str, session_string: str) -> bool:
        if not session_string:
            return False
        try:
            await self.settings.update_one(
                {"id": self._bot_session_doc_id(bot_token)},
                {"$set": {"session_string": session_string, "updated_at": get_local_now()}},
                upsert=True,
            )
            return True
        except Exception as e:
            logger.warning(f"Could not save Telegram session to DB: {e}")
            return False

    async def delete_bot_session(self, bot_token: str) -> None:
        try:
            await self.settings.delete_one({"id": self._bot_session_doc_id(bot_token)})
        except Exception:
            pass

    # ───────────────── 🎥 VIDEO STREAM ANALYTICS COUNTER ─────────────────
    async def track_video_play(self):
        """Records global stream-play counting for the website / mini-app"""
        try:
            await self.settings.update_one(
                {"id": "global_stream_stats"},
                {"$inc": {"total_web_plays": 1}},
                upsert=True
            )
            return True
        except Exception as e:
            logger.error(f"Error in track_video_play pipeline: {e}")
            return False

    # ───────────────── 👥 LIVE DASHBOARD WEB LOGINERS COUNTERS ─────────────────
    async def get_today_logged_in_users_count(self):
        """Returns the number of active users who logged in to the website today"""
        try:
            from utils import temp
            ram_users = set()

            # 1. Scan active tokens from Active Live RAM Sessions
            # ✅ FIX: there used to be a `hasattr(temp, "USER_SESSIONS")` guard here, and
            # USER_SESSIONS was not declared in the temp class — so before the first login
            # this whole block was silently skipped. It is now declared in temp.
            now = time.time()
            for session_data in temp.USER_SESSIONS.values():
                if session_data.get("expiry", 0) > now:
                    ram_users.add(session_data.get("tg_id"))

            # 2. Check the last 24h of login history from the Database `web_users` collection
            # ✅ BUG FIX: this used to use naive datetime.now(), while 'last_login'
            # (in login_routes.py) is written by this file's tz-aware get_local_now().
            # MongoDB converts tz-aware datetimes to real UTC when storing, but treats
            # naive datetimes as-is — the result was an IST mismatch of about 5.5 hours
            # (wrong count) — about a 5.5-hour IST mismatch.
            # Both write and read now use the same get_local_now().
            # This is a rolling 24-hour window, including across DST transitions.
            today_start = get_local_now().astimezone(timezone.utc) - timedelta(days=1)
            db_cursor = self.db["web_users"].find({"last_login": {"$gte": today_start}}, {"tg_id": 1})
            async for user in db_cursor:
                ram_users.add(user.get("tg_id"))

            return len(ram_users)
        except Exception as e:
            logger.error(f"Error counting logged in users: {e}")
            return 0

# =========================================
# 🚀 INITIALIZE DATABASES
# =========================================
db = Database()
web_db = WebAuthDB(db.db)
