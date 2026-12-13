import re
import logging
from os import environ
from Script import script

logger = logging.getLogger(__name__)

REQUIRED_ENV = ("API_ID", "API_HASH", "BOT_TOKEN", "ADMINS", "LOG_CHANNEL", "DATABASE_URL", "URL")
_missing_env = [name for name in REQUIRED_ENV if not (environ.get(name) or "").strip()]
if _missing_env:
    logger.error("❌ Missing required environment variable(s): %s", ", ".join(_missing_env))
    exit(1)

def is_enabled(key, default=False):
    val = environ.get(key, str(default)).lower()
    if val in ("true", "1", "yes", "y", "enable"): return True
    if val in ("false", "0", "no", "n", "disable"): return False
    logger.error(f"❌ {key} has invalid value")
    exit(1)

def is_valid_ip(ip):
    ip_pattern = (
        r'\b(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.'
        r'(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.'
        r'(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.'
        r'(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\b'
    )
    return re.match(ip_pattern, ip) is not None

def parse_reactions(raw=None, default="👍 ❤️ 🔥 😍 🤝"):
    source = environ.get("REACTIONS", default) if raw is None else raw
    tokens = str(source or "").replace(",", " ").split()
    return list(dict.fromkeys(token for token in tokens if token))

API_ID = int((environ.get("API_ID") or "0").strip())
API_HASH = (environ.get("API_HASH") or "").strip()
BOT_TOKEN = (environ.get("BOT_TOKEN") or "").strip()

if not API_ID or not API_HASH or not BOT_TOKEN:
    logger.error("❌ API_ID / API_HASH / BOT_TOKEN missing")
    exit(1)

if ":" not in BOT_TOKEN or not BOT_TOKEN.split(":", 1)[0].isdigit():
    logger.error("❌ BOT_TOKEN format invalid (expected 123456789:AA...)")
    exit(1)

PROXY = (environ.get("PROXY") or "").strip()
SESSION_STRING = (environ.get("SESSION_STRING") or "").strip()
SESSION_DIR = (environ.get("SESSION_DIR") or "").strip()

AUTH_RETRY_ATTEMPTS = int(environ.get("AUTH_RETRY_ATTEMPTS", "5"))
AUTH_RETRY_DELAY = int(environ.get("AUTH_RETRY_DELAY", "30"))

PORT = int(environ.get("PORT", 8080))

_raw_admins = environ.get("ADMINS", "")
if not _raw_admins.strip():
    logger.error("❌ ADMINS environment variable missing")
    exit(1)
_invalid_admins = [x for x in _raw_admins.split() if not x.isnumeric()]
if _invalid_admins:
    logger.warning("⚠️ Ignoring invalid non-numeric ADMINS token(s): %s", ", ".join(_invalid_admins))
ADMINS = [int(x) for x in _raw_admins.split() if x.isnumeric()]
if not ADMINS:
    logger.error("❌ ADMINS has no valid numeric Telegram user IDs")
    exit(1)

LOG_CHANNEL = int((environ.get("LOG_CHANNEL") or "").strip() or "0")
if not LOG_CHANNEL:
    logger.error("❌ LOG_CHANNEL missing")
    exit(1)

def _parse_optional_channel(key, fallback):
    raw = (environ.get(key) or "").strip()
    val = int(raw) if raw else 0
    return val or fallback

BIN_CHANNEL = _parse_optional_channel("BIN_CHANNEL", LOG_CHANNEL)

def _resolve_media_storage_channel():
    for key in ("MEDIA_STORAGE_CHANNEL", "THUMBNAIL_STORAGE_CHANNEL", "ACTOR_STORAGE_CHANNEL"):
        raw = (environ.get(key) or "").strip()
        val = int(raw) if raw else 0
        if val:
            return val
    return BIN_CHANNEL or LOG_CHANNEL

MEDIA_STORAGE_CHANNEL = _resolve_media_storage_channel()

DELETE_CHANNEL = _parse_optional_channel("DELETE_CHANNEL", LOG_CHANNEL)

DATABASE_URL = environ.get("DATABASE_URL", "")
DATABASE_NAME = environ.get("DATABASE_NAME", "Cluster0")

if not DATABASE_URL:
    logger.error("❌ DATABASE_URL missing")
    exit(1)

TIME_ZONE = environ.get("TIME_ZONE", "Asia/Kolkata")

MAX_BOT_RESULTS = int(environ.get("MAX_BOT_RESULTS", 12))
MAX_WEB_RESULTS = int(environ.get("MAX_WEB_RESULTS", 21))

PM_FILE_DELETE_TIME = int(environ.get("PM_FILE_DELETE_TIME", 1800))

MAX_THUMB_CACHE = int(environ.get("MAX_THUMB_CACHE", 500))

USE_CAPTION_FILTER = is_enabled("USE_CAPTION_FILTER", True)
AUTO_DELETE = is_enabled("AUTO_DELETE", True)
PROTECT_CONTENT = is_enabled("PROTECT_CONTENT", False)
SPELL_CHECK = is_enabled("SPELL_CHECK", True)
IS_STREAM = is_enabled("IS_STREAM", True)
STARTUP_GROUP_SCAN = is_enabled("STARTUP_GROUP_SCAN", False)

FILE_CAPTION = environ.get("FILE_CAPTION", script.FILE_CAPTION)

URL = environ.get("URL", "").strip()
if not URL:
    logger.error("❌ Web URL environment variable missing")
    exit(1)

if URL.startswith("http://"):
    logger.warning(f"⚠️ URL is HTTP, auto-converting to HTTPS: {URL}")
    URL = "https://" + URL[len("http://"):]

if URL.startswith("https://"):
    if not URL.endswith("/"): URL += "/"
elif is_valid_ip(URL):
    URL = f"https://{URL}/"
    logger.warning("⚠️ IP-based URL detected. Telegram WebApp requires a valid HTTPS domain.")
else:
    if "." in URL:
        URL = "https://" + URL.rstrip("/") + "/"
        logger.info(f"✅ Auto-Formatted incomplete URL string to valid domain structure: {URL}")
    else:
        logger.error("❌ Invalid URL - must start with https:// for Telegram Mini App support")
        exit(1)

REACTIONS = parse_reactions()
