"""Signed (HMAC) stream links.

/watch/<id> aur /download/<id> ab sirf wahi link kholte hain jisme valid
`e` (expiry) aur `s` (signature) ho. Login check KHOLNE wale par nahi hota
-> admin ka /link wala public link koi bhi khol sakta hai, par message-id
guess karke files nahi nikaal sakta.

Secret: DB mein random-generate hokar store hota hai (Settings collection,
id 'stream_secret') — env STREAM_SECRET ya BOT_TOKEN ki zaroorat nahi.
Restart/multiple workers par wahi secret milta hai, links stable rehte hain.
NOTE: secret badalne par saare purane links turant band ho jaate hain.
"""
import base64
import hashlib
import hmac
import logging
import os
import time

_logger = logging.getLogger(__name__)

# ── Link validity (seconds) ──────────────────────────────────────────
USER_LINK_TTL = 24 * 3600         # user ke /link ki validity (1 din)
STREAM_TTL = 6 * 3600             # search/dashboard "Stream" button ke links
MAX_ADMIN_TTL = 365 * 24 * 3600   # admin ke custom /link ki max limit

# Signing key. Production mein bot.py startup par init_secret() ise DB se
# set karta hai (web bind hone se pehle). Fallback ephemeral key sirf tests
# ya init se pehle aaye request ke liye — process restart par badal jaata hai.
_FALLBACK_KEY = hashlib.sha256(b"stream-link:ephemeral:" + os.urandom(32)).digest()
_KEY = _FALLBACK_KEY
_fallback_warned = False


async def init_secret(database=None):
    """Stream signing secret DB se load karo (nahi hai to random generate + save).

    Idempotent — ek baar set hone par dobara DB nahi padhta.
    """
    global _KEY
    if _KEY is not _FALLBACK_KEY:
        return
    if database is None:
        from database.users_chats_db import db as database
    raw = await database.get_stream_secret()
    _KEY = hashlib.sha256(b"stream-link:" + raw.encode()).digest()
    _logger.info("✅ Stream signing secret loaded from DB")


def _key():
    global _fallback_warned
    if _KEY is _FALLBACK_KEY and not _fallback_warned:
        _fallback_warned = True
        _logger.warning(
            "⚠️ stream signing key abhi ephemeral hai (init_secret call nahi hua) "
            "— restart par links tootenge")
    return _KEY


def _sig(mid: int, exp: int) -> str:
    mac = hmac.new(_key(), f"{int(mid)}:{int(exp)}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac[:16]).decode().rstrip("=")


def sign_params(mid: int, ttl=STREAM_TTL) -> str:
    """Query string 'e=..&s=..' banata hai. ttl=None => kabhi expire nahi (e=0)."""
    exp = 0 if ttl is None else int(time.time()) + int(ttl)
    return f"e={exp}&s={_sig(mid, exp)}"


def verify(mid: int, exp, sig) -> bool:
    try:
        exp = int(exp)
        sig_str = str(sig or "")
        if not sig_str.isascii():
            return False
    except (TypeError, ValueError):
        return False
    if exp < 0 or (exp and exp < time.time()):
        return False
    return hmac.compare_digest(_sig(mid, exp), sig_str)
