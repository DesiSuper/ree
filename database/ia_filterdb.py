import logging
import re
import base64
import asyncio
import time
import uuid
import unicodedata
import weakref
from difflib import SequenceMatcher
from struct import pack
from bson.objectid import ObjectId
from pymongo import AsyncMongoClient, InsertOne
from pymongo.errors import DuplicateKeyError, BulkWriteError
from pyrogram.file_id import FileId
from pyrogram.errors import FloodWait
from info import DATABASE_URL, DATABASE_NAME, USE_CAPTION_FILTER, DELETE_CHANNEL
from utils import temp
from media_probe import should_probe_media

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────
# ⚙️ PYMONGO ASYNC CONNECTION — Memory-Leak & RAM Guard Optimized
# ─────────────────────────────────────────────────────────
client = AsyncMongoClient(
    DATABASE_URL,
    maxPoolSize=15,
    minPoolSize=2,              # keep a couple of warm TLS connections for first-click latency
    maxIdleTimeMS=300000,       # idle sockets stay warm for 5 min instead of reconnecting every 30 s
    waitQueueTimeoutMS=10000,   # fail fast instead of hanging forever when the pool is saturated
    serverSelectionTimeoutMS=5000,
    connectTimeoutMS=10000,
    socketTimeoutMS=20000,
    retryWrites=True,
    retryReads=True,
)
db = client[DATABASE_NAME]

primary = db["Primary"]
cloud   = db["Cloud"]
archive = db["Archive"]
# 🌟 Master — automatic, deduped union of Primary + Cloud + Archive. At index
# time every file also lands here (mirror), but the same file_id is never
# inserted twice — even when it comes from another source collection. Group
# building and default search run on this, so one file is never scanned or
# searched repeatedly and everything stays fast.
master  = db["Master"]
actors  = db["Actors"]  # 🎭 Database collection for actor profiles
posts   = db["Posts"]   # 📝 New Posts (CMS) collection
groups  = db["QualityGroups"]      # 🗂️ Quality/series groups; legacy collection name, separate from bot chats
group_seq = db["QualityGroupSeq"]  # Counter for group numbers (1, 2, 3...)
group_search_cursors = db["GroupSearchCursors"]  # Expiring large grouped-search snapshots
recycle_bin = db["RecycleBin"]  # 🗑 Deleted files kept for admin-only restore

COLLECTIONS = {
    "primary": primary,
    "cloud":   cloud,
    "archive": archive,
    "master":  master,
    "actors":  actors,
}

# ✅ DRY: COLLECTIONS also contains "actors", but its schema is not file-like
# (file_ref / file_name / thumb_url). That is why ensure_indexes(), delete_files()
# and warmup.py each had their own `if name == "actors": continue` checks
# (twice in warmup.py). Miss one spot and it would try to send an actor's
# ObjectId as a Telegram file_id. Now only this file-schema subset is used;
# no duplicate exclusions remain.
FILE_COLLECTIONS = {k: v for k, v in COLLECTIONS.items() if k != "actors"}


def _master_col():
    """Master collection handle, ya None (tests/legacy deployments jahan Master nahi).

    ✅ DRY: Master optional mirror hai — tests apna FILE_COLLECTIONS dict dete hain
    jisme Master hota hi nahi, aur purane deployments me bhi nahi hoga. Har
    Master-touching code-path isi se handle leta hai: na ho to bilkul skip.
    """
    return FILE_COLLECTIONS.get("master")


def source_file_collections():
    """Authoritative source copies (Primary/Cloud/Archive) — Master mirror bina.

    Master ek derived mirror hai: kisi bhi "kya file abhi zinda hai?" wale sawal
    ka jawab sources se hi dena chahiye, warna stale mirror galat jawab dega.
    """
    return {k: v for k, v in FILE_COLLECTIONS.items() if k != "master"}


def _master_cols_for_groups():
    """Group-building ke liye scan/search karne wale collections.

    Master ho to sirf wahi (deduped union — ek file ek baar, teen collections
    scan karne ki zaroorat nahi). Na ho to purana fallback: teeno sources.
    (Globals call-time par padhe jaate hain taaki tests apne fakes patch kar saken.)
    """
    mcol = _master_col()
    if mcol is not None:
        return [mcol]
    return [primary, cloud, archive]


# ─────────────────────────────────────────────────────────
# 🌟 MASTER MIRROR ENGINE — insert-only, first copy wins
# ─────────────────────────────────────────────────────────
async def _insert_missing_into_master(docs, tag="primary"):
    """File docs ko Master me mirror karta hai — nayi insert, purani par tag.

    Dedup rule (user requirement): ek baar jo file Master me aa gayi, wo doosre
    collection se dobara Master me NA aayegi — file fields kabhi overwrite nahi
    hote (first copy wins). 🏷️ Tag model (user: "collections = tags"): har source
    collection jahan file index hui, Master doc ke `sources` list me aa jata hai
    ($addToSet) — re-index doosre collection me = sirf tag add.

    Returns: number of docs newly mirrored (tag updates count nahi hote).
    """
    mcol = _master_col()
    if mcol is None:
        return 0
    docs = [d for d in docs if d and d.get("_id") is not None]
    # 🙈 master_hidden (Master-only delete): flagged copies dobara mirror nahi
    # hoti — unhide (recycle restore) ya nayi copy index hone tak catalog se gayab.
    docs = [d for d in docs if not d.get("master_hidden")]
    if not docs:
        return 0
    tag = str(tag or "primary")
    try:
        existing = {
            d["_id"] async for d in mcol.find({"_id": {"$in": [d["_id"] for d in docs]}}, {"_id": 1})
        }
        # 🏷️ Jahan file pehle se hai — sirf sources tag add (fields kabhi nahi).
        if existing:
            try:
                await mcol.update_many({"_id": {"$in": list(existing)}}, {"$addToSet": {"sources": tag}})
            except Exception:
                logger.warning("Master sources tag write failed", exc_info=True)
        ops = [InsertOne({**d, "sources": [tag]}) for d in docs if d["_id"] not in existing]
        if not ops:
            return 0
        try:
            res = await mcol.bulk_write(ops, ordered=False)
            ins = getattr(res, "inserted_count", None)
            return len(ops) if ins is None else int(ins)
        except BulkWriteError as bwe:
            # Race: kisi aur ne isi file ka mirror insert kar diya — fine, dedup hi hai.
            return int((bwe.details or {}).get("nInserted") or 0)
    except Exception:
        logger.warning("Master mirror write failed (source copies are safe)", exc_info=True)
        return 0


async def prune_master_orphans(ids):
    """Jin file_ids ka koi source copy na bache, unke Master mirror hata do.

    Invariant: Master me file tab tak hai jab tak uska kam se kam ek source
    (Primary/Cloud/Archive) copy zinda hai. Delete ke baad mirror stale na rahe,
    isliye last source copy jaate hi mirror bhi jaata hai. Master khud kabhi
    Recycle Bin me nahi jaata — restore par mirror dobara ban jaata hai.
    """
    mcol = _master_col()
    if mcol is None or not ids:
        return 0
    removed = 0
    ids = list({i for i in ids if i})
    for start in range(0, len(ids), 1000):
        chunk = ids[start:start + 1000]
        still_live = set()
        for col in source_file_collections().values():
            try:
                async for doc in col.find({"_id": {"$in": chunk}}, {"_id": 1}):
                    still_live.add(doc["_id"])
            except Exception:
                logger.warning("Master orphan check failed (%s)", col.name, exc_info=True)
                return removed  # shak ho to mirror rehne do — delete safe side
        gone = [fid for fid in chunk if fid not in still_live]
        if gone:
            try:
                res = await mcol.delete_many({"_id": {"$in": gone}})
                removed += int(res.deleted_count or 0)
            except Exception:
                logger.warning("Master orphan prune failed", exc_info=True)
    return removed

async def _pull_master_tags(ids, tag):
    """🏷️ Tag model: ek source copy jaate hi Master ke sources[] se tag hata do.

    Views/copies lookups abhi asli copies se chalte hain (user rule: source
    filter real copies match kare) — ye tag model ka sachai-metadata hai.
    """
    mcol = _master_col()
    if mcol is None or not ids or not tag:
        return
    try:
        await mcol.update_many({"_id": {"$in": [i for i in ids if i]}}, {"$pull": {"sources": tag}})
    except Exception:
        logger.warning("Master sources pull failed", exc_info=True)


# ⚡ GLOBAL STATUS EXPENSIVE COUNT CACHE
_stats_cache = None
_stats_cache_time = 0
STATS_CACHE_TTL = 60  

# ─────────────────────────────────────────────────────────
# ⚡ INDEXES — Dynamic Configuration
# ─────────────────────────────────────────────────────────
async def ensure_indexes():
    # 1. File-collection indexes (actors has a different schema; its indexes are built below)
    for name, col in FILE_COLLECTIONS.items():
        try:
            if USE_CAPTION_FILTER:
                await col.create_index([("file_name", "text"), ("caption", "text")], name=f"{name}_text", default_language="none")
            else:
                await col.create_index([("file_name", "text")], name=f"{name}_text", default_language="none")
            
            await col.create_index("file_name", name=f"{name}_filename_idx")
            await col.create_index([("added_on", -1)], name=f"{name}_added_on_idx")
            await col.create_index("group_id", sparse=True, name=f"{name}_group_idx")
            logger.info(f"✅ Fast Search & Non-Bloated Indexes OK: {name}")
        except Exception as e:
            if "already exists" in str(e) or "IndexKeySpecsConflict" in str(e) or "IndexOptionsConflict" in str(e): pass
            else: logger.warning(f"Index warning [{name}]: {e}")

    # 2. Actors Specific Indexes
    try:
        await actors.create_index([("name", "text")], name="actors_name_text", default_language="none")
        logger.info("✅ Actor Profile System Indexes OK")
    except Exception as e:
        if "already exists" not in str(e) and "IndexKeySpecsConflict" not in str(e) and "IndexOptionsConflict" not in str(e):
            logger.warning(f"Actor Index warning: {e}")

    # 2b. Quality-groups indexes (+ cleanup of the 2 indexes accidentally built on the bot's "Groups" collection)
    for _old in ("groups_members_idx", "groups_name_idx"):
        try:
            await db["Groups"].drop_index(_old)
        except Exception:
            pass
    try:
        await groups.create_index("members", name="qg_members_idx")
        await groups.create_index("auto_keys", name="qg_autokeys_idx")
        await groups.create_index("name", name="qg_name_idx")
        # Group-first search: group ke naam + uski files ke naam par text index (file-search jaisa)
        await groups.create_index([("name", "text"), ("files.name", "text")], name="qg_text_idx", default_language="none")
    except Exception as e:
        if "already exists" not in str(e) and "IndexKeySpecsConflict" not in str(e) and "IndexOptionsConflict" not in str(e):
            logger.warning(f"QualityGroups Index warning: {e}")

    # Large grouped-search continuations are immutable and expire automatically.
    try:
        await group_search_cursors.create_index("expires_at", expireAfterSeconds=0,
                                                name="group_search_cursor_ttl")
    except Exception as e:
        logger.warning(f"Group search cursor TTL index warning: {e}")

    # Deleted files live outside the searchable collections; one entry per source copy.
    try:
        await recycle_bin.create_index([("source_col", 1), ("file_id", 1)],
                                       unique=True, name="recycle_file_idx")
        await recycle_bin.create_index([("deleted_at", -1)], name="recycle_deleted_idx")
    except Exception as e:
        if "already exists" not in str(e) and "IndexKeySpecsConflict" not in str(e):
            logger.warning(f"Recycle Bin Index warning: {e}")

    # 3. Posts Specific Indexes (NEW)
    try:
        await posts.create_index([("title", "text"), ("tags", "text")], name="posts_search_idx")
        logger.info("✅ Posts CMS Search Indexes OK")
    except Exception as e:
        if "already exists" not in str(e) and "IndexKeySpecsConflict" not in str(e):
            logger.warning(f"Posts Index warning: {e}")

# ─────────────────────────────────────────────────────────
# 📊 DB STATS
# ─────────────────────────────────────────────────────────
async def db_count_documents():
    global _stats_cache, _stats_cache_time
    now = time.time()
    if _stats_cache and (now - _stats_cache_time < STATS_CACHE_TTL):
        return _stats_cache

    try:
        p_task = primary.estimated_document_count()
        c_task = cloud.estimated_document_count()
        a_task = archive.estimated_document_count()
        
        thumb_query = {"thumb_url": {"$exists": True, "$type": "string", "$ne": "NO_THUMB"}}
        pt_task = primary.count_documents(thumb_query)
        ct_task = cloud.count_documents(thumb_query)
        at_task = archive.count_documents(thumb_query)

        p, c, a, pt, ct, at = await asyncio.gather(p_task, c_task, a_task, pt_task, ct_task, at_task)

        # 🌟 Master = unique files (deduped union) — total se alag dikhata hai kyunki
        # ek hi file Primary+Cloud dono me ho sakti hai, Master me sirf ek baar.
        mcol = _master_col()
        if mcol is not None:
            m, mt = await asyncio.gather(mcol.estimated_document_count(), mcol.count_documents(thumb_query))
        else:
            m, mt = 0, 0

        _stats_cache = {
            "primary": p, "cloud": c, "archive": a, "master": m,
            "total": p + c + a, "master_total": m,
            "primary_thumb": pt, "cloud_thumb": ct, "archive_thumb": at,
            "master_thumb": mt, "total_thumb": pt + ct + at,
        }
        _stats_cache_time = now
        return _stats_cache
    except Exception as e:
        logger.error(f"Count Breakdown error: {e}")
        return {"primary": 0, "cloud": 0, "archive": 0, "master": 0, "total": 0, "master_total": 0,
                "primary_thumb": 0, "cloud_thumb": 0, "archive_thumb": 0, "master_thumb": 0, "total_thumb": 0}


async def get_saved_group_counts():
    """Count saved QualityGroups records; old/unknown types are quality groups.

    Records are counted as stored, including legacy singletons retained for repair.
    Telegram chat records in the separate Groups collection are not included.
    Errors propagate so the stats page can distinguish an outage from zero groups.
    """
    pipeline = [{"$group": {
        "_id": {"$cond": [{"$eq": [{"$ifNull": ["$group_type", "quality"]}, "series"]}, "series", "quality"]},
        "count": {"$sum": 1},
    }}]
    counts = {"quality": 0, "series": 0}
    try:
        async for row in await groups.aggregate(pipeline):
            counts[row["_id"]] = row["count"]
    except Exception:
        logger.exception("Could not count saved groups")
        raise
    return {"total": counts["quality"] + counts["series"], **counts}


# ─────────────────────────────────────────────────────────
# 🗂️ UNIVERSAL DIRECTORY COUNTS (actors / apps / websites)
# ✅ DRY + FAST: this 4-line block was copied in 3 places (commands./stats,
# commands.ui_cb, web/stats_routes). Now there is one helper, and the three
# count_documents calls used to run sequentially (3 round-trips) — they are now
# parallel via asyncio.gather, saving ~2 round-trips on the stats page/command.
# ─────────────────────────────────────────────────────────
async def get_directory_counts():
    """Returns (total, actors, apps, websites); all 0 on DB failure."""
    try:
        total, apps, websites = await asyncio.gather(
            actors.count_documents({}),
            actors.count_documents({"category": "app"}),
            actors.count_documents({"category": "website"}),
        )
        return total, total - apps - websites, apps, websites
    except Exception as e:
        logger.error(f"Directory Stats Error: {e}")
        return 0, 0, 0, 0


# ─────────────────────────────────────────────────────────
# 📝 POSTS CMS CATEGORY COUNTS
# ✅ DRY: this same aggregation was written separately in commands.py (_get_post_stats)
# and web/stats_routes.py. Instead of loading the whole array into RAM, MongoDB
# does the group-by. The posts collection handle is also shared now
# (web/post_routes.py used to build its own `motor_db.db["Posts"]`).
# ─────────────────────────────────────────────────────────
async def get_post_category_counts():
    """Returns (total, movies, web_series, app_video, adult)."""
    counts = {}
    try:
        pipeline = [{"$group": {"_id": {"$ifNull": ["$category", "Uncategorized"]},
                                "count": {"$sum": 1}}}]
        async for doc in await posts.aggregate(pipeline):
            counts[doc["_id"]] = doc["count"]
    except Exception as e:
        logger.error(f"Post Stats Error: {e}")
    return (sum(counts.values()),
            counts.get("Movies", 0),
            counts.get("Web Series", 0),
            counts.get("App Video", 0),
            counts.get("Porn", 0))

# ─────────────────────────────────────────────────────────
# 📐 MEDIA META (resolution + container) — INDEX-TIME CAPTURE
# ✅ width / height / mime_type Telegram se SIRF indexing ke waqt milte hain.
# Inhe baad me nikaalne ke liye poora channel dobara scan karna padega
# (flood-wait + ghante), isliye ye teen fields abhi hi save kar lete hain —
# aage se "1080p only", "mkv only", aspect-ratio jaise filter isi se banenge.
# Document par width/height hota hi nahi (getattr se safe) aur mime_type kabhi
# None bhi ho sakta hai, isliye dono ke liye sane default (0 / "") rakhe hain.
#
# ⚠️ v2 (2026-09-25, bug report: sab par 1280×720): Telegram ke w/h attributes
# par aankh-band bharosa GALAT nikla — uploader ne 1080p file par bhi default
# 1280×720 likh rakha tha. Isliye ab media_probe.py file ke ACTUAL BYTES
# (container header) se asli w/h/duration nikalta hai, aur probed values
# Telegram attributes ko OVERRIDE karti hain (neeche `probed` param). Version
# bump se purane (v1, possibly-jhoothe) docs migration me dobara uthenge aur
# probe se sach likha jayega — ye re-run ek baar ka hai, uske baad v2 final.
# ─────────────────────────────────────────────────────────
META_SCHEMA_VERSION = 2  # v1 → Telegram attrs copy; v2 → probed real w/h/duration

def build_media_meta(media, probed=None):
    """media object se {v, w, h, mime} dict banata hai (pure function — testable).

    `probed` = media_probe.probe_telegram_file() ka result ({w, h, duration}).
    File ke actual bytes se nikle w/h Telegram attributes se ZYADA sachche hain
    (uploader aksar default 1280×720 likh deta hai), isliye probed dims mile to
    wahi likhte hain. probed None/partial ho to attributes (purana behaviour).
    """
    w = int(getattr(media, "width", 0) or 0)
    h = int(getattr(media, "height", 0) or 0)
    if probed:
        try:
            pw, ph = int(probed.get("w") or 0), int(probed.get("h") or 0)
        except (TypeError, ValueError):
            pw = ph = 0
        if pw > 0 and ph > 0:
            w, h = pw, ph
    return {
        "v": META_SCHEMA_VERSION,
        "w": w,
        "h": h,
        "mime": str(getattr(media, "mime_type", None) or ""),
    }

def msg_media(msg):
    """Telegram message se asli media object (video/document/...) nikalta hai; na ho to None.

    ✅ DRY: ye helper pehle web/search_api.py me `_msg_media` ke naam se tha.
    Meta-migration plugin ko bhi wahi chahiye, isliye yahan ek hi jagah rakha.
    """
    return getattr(msg, msg.media.value, None) if getattr(msg, "media", None) else None

# ─────────────────────────────────────────────────────────
# 🎬 ASLI MEDIA TYPE — "document" me chhupi video/audio bhi pakadta hai
# ⚠️ YE WOH GADBAD HAI JO REPAIR HOGI: kuch asli video files Telegram par
#    "document" ki tarah store ho gayi thi (client ne unhe file ki tarah bheja,
#    video ki tarah nahi), to index ke waqt `type(media).__name__` = "document"
#    likh diya gaya. File khud video hai — uska mime_type `video/mp4` /
#    `video/x-matroska` hota hai. Isliye document ke liye mime_type dekh kar
#    asli type nikalte hain, taaki galat type wapas se na bane.
#
# ⚠️ LEKIN: Document object par `duration` / `width` / `height`
#    ATTRIBUTE HI NAHI HOTA (sirf file_id, file_name, mime_type, file_size,
#    thumbs). To aisi file ka duration/w/h is tarah NAHI mil sakta — uske liye
#    file download karke probe karna padega (ya dobara index). Sirf TYPE theek
#    ho jayega, aur ye bhi bina re-index ke.
#
# ℹ️ `image/*` (jpg/png/gif document) jaan-boojhkar nahi chhedte — Telegram
#    khud unhe document hi rakhta hai, aur search UI video/document maangta hai.
# ─────────────────────────────────────────────────────────
_DOC_MIME_TYPE_MAP = (
    ("video/", "video"),
    ("audio/", "audio"),
)

def media_true_type(media):
    """Media ka asli type — Telegram object se, warna mime_type se.

    Document jo asli me video/audio hai use "video"/"audio" deta hai (pure
    function, isliye seedhe testable).
    """
    obj_type = type(media).__name__.lower()
    if obj_type != "document":
        return obj_type
    mime = (getattr(media, "mime_type", None) or "").lower()
    for prefix, real in _DOC_MIME_TYPE_MAP:
        if mime.startswith(prefix):
            return real
    return obj_type

# ─────────────────────────────────────────────────────────
# 🔄 OLD-INDEX META MIGRATION (duration + width/height + mime_type)
# ✅ Purani indexed files me ye fields missing hain (baad me add hue the).
# Inhe nikaalne ke liye poora channel dobara index karne ki zaroorat NAHI —
# DB me saved `file_ref` (Telegram file_id) se hi file cached-media ki tarah
# wapas mangwa sakte hain, aur jo message milta hai usme duration / width /
# height / mime_type sab hota hai (warmup.py bilkul yahi karta hai).
#
# ⚠️ Jo is tarah NAHI mil sakta: msg_id / chat_id / msg_date (asli upload date).
#    Unke liye channel ko dobara index karna hi padega.
# ─────────────────────────────────────────────────────────
def build_meta_migration_query():
    """Jin docs me duration ya meta adhoora hai, unka mongo filter.

    - `meta.v` missing/!= current  → meta kabhi likha hi nahi gaya, ya purana
      schema (v1 docs dobara uthenge — unke w/h Telegram attributes se copy hue
      the jo jhoothe ho sakte hain; v2 run me probe se asli dims likhenge).
      ℹ️ v1→v2 re-run ek baar ka hai (audio/PDF docs bhi ek baar chhuenge —
      unpar probe skip hota hai, sirf v2 finalize hota hai; query simple rakhne
      ke liye inhe exclude nahi kiya).
    - `file_type` "document" hai par `meta.mime` video/audio ka → asli me video/audio
      file galat tarah se index hui thi (mime_type se pakad kar theek karte hain).
      ℹ️ Ye files Telegram par ASLI VIDEO hain (play bhi hoti hain) — sirf DB
      me purane code ke bug se "document" likh gaya tha. Isliye inhe fetch karne
      par poora Video object milta hai, aur duration + w + h + mime + type sab
      ek saath theek ho jaata hai.
    - `meta.err` wale (tooti hui file_ref) skip — warna har run me dobara fail honge

    ℹ️ "duration adhoora" wala branch jaan-boojhkar NAHI hai: jo doc par
    `meta.v` already set hai uski duration 0 hi rahegi (Document object par
    duration attribute hota hi nahi), to wo har run me dobara uthati — bina koi
    fayda. Pehli baar process hone ke baad doc query se apne aap nikal jaati hai.
    (Document-as-video ka duration ab probe se mil jaata hai — attributes se nahi.)
    """
    return {
        "$and": [
            {"meta.err": {"$exists": False}},
            {"$or": [
                {"meta.v": {"$ne": META_SCHEMA_VERSION}},
                {"$and": [
                    {"file_type": "document"},
                    {"meta.mime": {"$regex": r"^(video|audio)/"}},
                ]},
            ]},
        ],
    }

async def apply_media_meta_update(col, file_id, media, current_type=None, probed=None):
    """Fetched media object se duration + meta.w/h/mime DB me likh deta hai.

    duration sirf tab likhte hain jab media par ho — documents par duration
    attribute hota hi nahi, aur unki legit 0 duration overwrap nahi karni.
    `meta.err` hata deta hai (agli baar query me dobara na aaye).

    🎬 `current_type` diya ho to galat `file_type` bhi theek karta hai:
    document likha hai par asli me video/audio hai (mime_type se pata chalta
    hai) → "video"/"audio" likh deta hai. Isse wo doc query se nikal jaata hai,
    to ye ek hi baar chalta hai (infinite loop nahi hota).

    🔍 `probed` (media_probe se asli w/h/duration) mile to wahi jeetta hai —
    Telegram attributes uploader ke likhe hote hain aur jhoothe ho sakte hain
    (1280×720 default wala bug), jabki probe file ke actual bytes se bolta hai.
    """
    meta = build_media_meta(media, probed)
    set_payload = {f"meta.{k}": v for k, v in meta.items()}

    probed_dur = 0
    if probed:
        try:
            probed_dur = int(probed.get("duration") or 0)
        except (TypeError, ValueError):
            probed_dur = 0
    if probed_dur > 0:
        set_payload["duration"] = probed_dur
    else:
        duration = getattr(media, "duration", None)
        if duration:
            set_payload["duration"] = int(duration)

    if current_type is not None:
        true_type = media_true_type(media)
        if true_type != current_type:
            set_payload["file_type"] = true_type

    await col.update_one(
        {"_id": file_id},
        {"$set": set_payload, "$unset": {"meta.err": ""}},
    )
    # 🌟 Meta/duration/file_type bhi file ka hissa hai: repair ka fresh/probed
    # data (ground truth) SARI copies par force apply hota hai.
    await propagate_file_fields(file_id, set_fields=set_payload,
                                unset_fields=["meta.err"], skip_collections=[col])
    return meta


# ─────────────────────────────────────────────────────────
# 💾 SAVE FILE
# ─────────────────────────────────────────────────────────
async def file_already_indexed(media, collection_type="primary"):
    """True agar ye file is collection me pehle se hai (save_file 'dup' deta).

    ✅ Index plugin isse PEHLE check karta hai, taaki duplicate file ke liye
    2-6 MB probe download bekaar na ho (re-index par hazaaron files duplicate hoti hain).
    """
    try:
        file_id = unpack_new_file_id(media.file_id)
        if not file_id:
            return False
        col = COLLECTIONS.get(collection_type, primary)
        return bool(await col.find_one({"_id": file_id}, {"_id": 1}))
    except Exception:
        return False  # shak ho to normal flow (save_file khud dup pakad leta hai)

def _prepare_file_fields(media, probed=None):
    """Build normalized metadata fields for save_file() and save_files_batch()."""
    file_id = unpack_new_file_id(media.file_id)
    if not file_id:
        return None, None, None

    f_name = re.sub(r"@\w+|(_|\-|\.|\+)", " ", str(media.file_name or "")).strip()
    caption = re.sub(r"@\w+|(_|\-|\.|\+)", " ", str(media.caption or "")).strip()
    file_type = media_true_type(media)

    probed_dur = 0
    if probed:
        try:
            probed_dur = int(probed.get("duration") or 0)
        except (TypeError, ValueError):
            probed_dur = 0
    duration = probed_dur if probed_dur > 0 else int(getattr(media, "duration", 0) or 0)
    meta = build_media_meta(media, probed)

    if should_probe_media(media, getattr(media, "file_name", "") or "") \
            and not (probed and probed.get("w") and probed.get("h")):
        meta["v"] = 1

    fields = {
        "file_ref": media.file_id,
        "file_name": f_name,
        "file_size": getattr(media, "file_size", None) or 0,
        "file_type": file_type,
        "duration": duration,
        "meta": meta,
    }
    return file_id, fields, (caption if (USE_CAPTION_FILTER and caption) else "")


async def save_file(media, collection_type="primary", probed=None):
    try:
        file_id, fields, caption = _prepare_file_fields(media, probed=probed)
        if not file_id:
            return "err"

        col = COLLECTIONS.get(collection_type, primary)

        existing_doc = await col.find_one({"_id": file_id}, {"_id": 1})
        if existing_doc:
            return "dup"

        meta = fields["meta"]
        # ✅ meta ko dotted keys ($set: {"meta.w": ...}) se likhna zaroori hai —
        # agar poora "meta" sub-document ek $set me bhejte, to future me kisi
        # naye meta field ke backfill ka data isi write se mit jaata.
        update_set = {
            "file_ref":  fields["file_ref"],
            "file_name": fields["file_name"],
            "file_size": fields["file_size"],
            "file_type": fields["file_type"],
            "duration":  fields["duration"],
            "meta.v":    meta["v"],
            "meta.w":    meta["w"],
            "meta.h":    meta["h"],
            "meta.mime": meta["mime"],
        }

        update_payload = {"$set": update_set, "$setOnInsert": {"added_on": time.time()}}
        unset_payload = {}

        if caption: update_set["caption"] = caption
        else: unset_payload["caption"] = ""

        if unset_payload: update_payload["$unset"] = unset_payload

        await col.update_one({"_id": file_id}, update_payload, upsert=True)
        # 🌟 Master mirror: source save ke saath-saath Master me bhi (agar na ho).
        if collection_type != "master":
            mirror_doc = {"_id": file_id, **fields, "added_on": time.time()}
            if caption:
                mirror_doc["caption"] = caption
            await _insert_missing_into_master([mirror_doc])
        return "suc"
    except Exception as e:
        logger.error(f"save_file error: {e}")
        return "err"


async def save_files_batch(medias, collection_type="primary"):
    """Insert a batch of media objects using 1 duplicate lookup + 1 bulk_write.

    Returns (saved, duplicate, errors).
    """
    if not medias:
        return 0, 0, 0
    col = COLLECTIONS.get(collection_type, primary)
    saved = 0
    duplicate = 0
    errors = 0
    candidates = {}
    now = time.time()

    for media in medias:
        try:
            file_id, fields, caption = _prepare_file_fields(media)
            if not file_id:
                errors += 1
                continue
            if file_id in candidates:
                duplicate += 1
                continue
            doc = {"_id": file_id, **fields, "added_on": now}
            if caption:
                doc["caption"] = caption
            candidates[file_id] = doc
        except Exception as e:
            logger.error(f"save_files_batch prep error: {e}")
            errors += 1

    if not candidates:
        return saved, duplicate, errors

    try:
        existing_ids = {
            doc["_id"]
            async for doc in col.find({"_id": {"$in": list(candidates.keys())}}, {"_id": 1})
        }
    except Exception as e:
        logger.error(f"save_files_batch lookup error: {e}")
        return saved, duplicate, errors + len(candidates)

    duplicate += len(existing_ids)
    ops = [InsertOne(doc) for fid, doc in candidates.items() if fid not in existing_ids]

    # 🌟 Master mirror — indexing ke waqt har file Master me bhi (deduped):
    # ye chahe target collection me nayi ho ya wahan duplicate — Master me sirf
    # tab aayegi jab wahan pehle se na ho ("ek baar aaya, dobara nahi").
    # Ye source ke result counters (saved/duplicate/errors) ko chhu-ta bhi nahi —
    # indexing bilkul pehle jaisa hi chalta hai.
    if collection_type != "master":
        await _insert_missing_into_master(list(candidates.values()), tag=collection_type)

    if not ops:
        return saved, duplicate, errors

    try:
        res = await col.bulk_write(ops, ordered=False)
        ins = getattr(res, "inserted_count", None)
        saved += len(ops) if ins is None else int(ins)
    except BulkWriteError as bwe:
        details = bwe.details or {}
        saved += int(details.get("nInserted") or 0)
        for werr in details.get("writeErrors") or []:
            if werr.get("code") == 11000:
                duplicate += 1
            else:
                errors += 1
    except Exception as e:
        logger.error(f"save_files_batch bulk_write error: {e}")
        errors += len(ops)

    return saved, duplicate, errors


# ─────────────────────────────────────────────────────────
# 🌟 MASTER SYNC — one-time backfill + gap healer
# ─────────────────────────────────────────────────────────
_MASTER_SYNC_STATE = {"running": False}

def is_master_sync_running():
    return bool(_MASTER_SYNC_STATE.get("running"))


async def sync_master_collection(batch_size=500):
    """Primary/Cloud/Archive ki har file ka Master me mirror banao (jo missing ho).

    Ye wahi index-time mirror rule follow karta hai: ek hi file_id Master me
    sirf ek baar — pehli copy rehti hai (first copy wins), overwrite nahi.
    Duplicate source copies (same file Primary me bhi, Cloud me bhi) apne aap
    ek hi Master entry par converge ho jaati hain. Chunked bulk writes RAM-safe
    hain, isliye lakhs wale DB par bhi chal jaata hai.

    Returns stats dict: {"scanned", "copied", "existing", "errors"} ya None agar
    Master collection hi maujood na ho (tests/legacy).
    """
    mcol = _master_col()
    if mcol is None:
        return None
    if _MASTER_SYNC_STATE.get("running"):
        return {"error": "already running"}
    _MASTER_SYNC_STATE["running"] = True
    stats = {"scanned": 0, "copied": 0, "existing": 0, "errors": 0}
    try:
        for name, col in source_file_collections().items():
            buf = []
            try:
                async for doc in col.find({}).batch_size(batch_size):
                    stats["scanned"] += 1
                    buf.append(doc)
                    if len(buf) >= batch_size:
                        mirrored = await _insert_missing_into_master(buf, tag=name)
                        stats["copied"] += mirrored
                        stats["existing"] += len(buf) - mirrored
                        buf = []
                        await asyncio.sleep(0)  # event loop ko saans lene do
                if buf:
                    mirrored = await _insert_missing_into_master(buf, tag=name)
                    stats["copied"] += mirrored
                    stats["existing"] += len(buf) - mirrored
            except Exception as e:
                logger.error(f"Master sync failed while scanning {name}: {e}")
                stats["errors"] += 1
        # 🏷️ Purani Master rows jinme sources[] nahi — asli copies se bhar do.
        try:
            missing = [d["_id"] async for d in mcol.find({"sources": {"$exists": False}}, {"_id": 1})]
            for fid in missing:
                tags = [name for name, col in source_file_collections().items()
                        if await col.find_one({"_id": fid}, {"_id": 1})]
                if tags:
                    await mcol.update_one({"_id": fid}, {"$set": {"sources": tags}})
        except Exception:
            logger.warning("Master sources backfill failed", exc_info=True)
        logger.info(
            "🌟 Master sync done: scanned=%s copied=%s existing=%s errors=%s",
            stats["scanned"], stats["copied"], stats["existing"], stats["errors"],
        )
        return stats
    finally:
        _MASTER_SYNC_STATE["running"] = False


async def master_needs_backfill():
    """True agar Master abhi khali hai par sources me files hain (first migration).

    Startup par ek baar auto-backfill chalane ke liye — normal restarts par
    (Master bhar chuka ho) ye False deta hai, koi scan nahi hota.
    """
    mcol = _master_col()
    if mcol is None:
        return False
    try:
        if await mcol.estimated_document_count():
            # 🏷️ Legacy rows (sources[] se pehle deploy): ek baar tag backfill chahiye.
            return bool(await mcol.count_documents({"sources": {"$exists": False}}, limit=1))
        counts = await asyncio.gather(
            *(col.estimated_document_count() for col in source_file_collections().values())
        )
        return any(counts)
    except Exception:
        return False


async def propagate_file_fields(file_id, set_fields=None, unset_fields=None,
                                guard=None, skip_collections=()):
    """Ek file ke changed fields uski SARI copies (Primary/Cloud/Archive/Master) par.

    Ek file ka thumbnail/caption/meta jahan bhi index ho — sab jagah SAME rehna
    chahiye, isliye ek copy par hua badlav har collection ki copy me apply hota hai.

    • `guard`: optional extra filter jo HAR copy par lagta hai — jaise auto-fill
      admin ke permanent thumb ko kabhi overwrite na kare.
    • `skip_collections`: copies jo caller ne khud update ki hain (collection key,
      collection name ya collection object — sab chalte hain).
    • Ek copy fail ho to sirf warning — main write kabhi block nahi hota.
    """
    upd = {}
    clean_set = {k: v for k, v in (set_fields or {}).items()}
    if clean_set:
        upd["$set"] = clean_set
    if unset_fields:
        upd["$unset"] = {k: "" for k in unset_fields}
    if not upd:
        return
    skip_items = tuple(skip_collections)
    skip = {str(name).lower() for name in skip_items}
    for cname, col in FILE_COLLECTIONS.items():
        if (cname in skip or str(col.name).lower() in skip
                or any(item is col for item in skip_items)):
            continue
        flt = {"_id": file_id}
        if guard:
            flt.update(guard)
        try:
            await col.update_one(flt, upd)
        except Exception:
            logger.warning("File field propagate failed (%s)", cname, exc_info=True)


async def propagate_file_edit(file_id, *, name=None, caption=None,
                              quality=None, clear_quality=False):
    """Ek file ki rename/caption/quality edit ko uski SARI copies par le jao.

    Web editor se naam badalne par Master mirror (aur doosre source copies) stale
    reh jaate the — Master-based search purana naam dikhata tha. Ab har copy par
    same fields update hote hain. Ye helper idempotent hai: jis copy ko caller
    ne khud update kiya tha, uspar dobara same $set lagana harmless hai.
    """
    set_fields = {}
    if name is not None:
        set_fields["file_name"] = name
    if caption is not None:
        set_fields["caption"] = caption
    if quality:
        set_fields["quality_override"] = quality
    await propagate_file_fields(
        file_id,
        set_fields=set_fields or None,
        unset_fields=["quality_override"] if clear_quality else None,
    )

# ─────────────────────────────────────────────────────────
# 🔍 REGEX BUILDER WITH SHORT-QUERY SHIELD
# ─────────────────────────────────────────────────────────
ALLOWED_SHORT = {"hd", "4k", "3d", "8k", "5.1", "7.1", "kg", "rr", "uhd", "hevc", "x265", "x264"}

def _build_regex(query: str):
    query = query.strip()
    if not query: return None
    q_lower = query.lower()
    
    if len(query) < 2 or (len(query) == 2 and q_lower not in ALLOWED_SHORT): return None
    if ' ' not in query: raw = r'(\b|[\.\+\-_])' + re.escape(query) + r'(\b|[\.\+\-_])'
    else: raw = re.escape(query).replace(r'\ ', r'.*[\s\.\+\-_]')

    try: return re.compile(raw, flags=re.IGNORECASE)
    except Exception: return re.compile(re.escape(query), flags=re.IGNORECASE)

# ─────────────────────────────────────────────────────────
# 📑 SHARED PROJECTION (previously typed out verbatim in 7 places)
# ✅ meta bhi projection me hai — web/search API ko resolution & container
# chahiye hoti hai (filter/dropdown ke liye), aur yeh sirf ~40 bytes/doc ka hai.
# ─────────────────────────────────────────────────────────
FILE_PROJECTION = {"_id": 1, "file_name": 1, "file_size": 1, "file_type": 1,
                   "file_ref": 1, "caption": 1, "thumb_url": 1, "thumb_revision": 1, "duration": 1,
                   "duration_seconds": 1, "meta": 1, "quality_override": 1, "group_id": 1, "group_auto_excluded": 1}
FILE_PROJECTION_SCORED = {**FILE_PROJECTION, "score": {"$meta": "textScore"}}

# ─────────────────────────────────────────────────────────
# 🖼️ RESOLUTION TEXT (poster/poster-text chip ke liye)
# User ki requirement: "jo resolution rahega wahi show karega" — isliye yahan
# koi '720p'/'1080p' guess nahi hai. 1280×720 par "1280×720", 1245×655 par
# "1245×655" — jaisa hai waisa.
# ─────────────────────────────────────────────────────────
# filename me explicit "1280x720" likha ho to (purani files ke liye fallback).
# ⚠️ digits aur 'x' ke beech me SPACE allowed nahi — "2021 x265" (saal + codec)
# jaisi aam filename par "2021×265" galat resolution nikal aata tha.
_FILENAME_RES_RE = re.compile(r"\b(\d{3,4})[x×](\d{3,4})\b", re.IGNORECASE)
# resolution ki sanity range (chhota ~320x240, bada ~8K)
_RES_MIN_W, _RES_MAX_W = 320, 7680
_RES_MIN_H, _RES_MAX_H = 200, 4320

def get_resolution_text(width, height, file_name=""):
    """Asli resolution '1280×720' format me deta hai; na mile to khaali string.

    Resolution pata na chale (meta missing ya 0) to khaali — UI me chip banta hi
    nahi (duration chip jaise hi null-tolerant behaviour).
    """
    try:
        w = int(width or 0)
        h = int(height or 0)
    except (TypeError, ValueError):
        return ""

    if w > 0 and h > 0:
        return f"{w}×{h}"

    # meta khali (purani file) — filename me explicit resolution likha ho to use kalo
    if file_name:
        m = _FILENAME_RES_RE.search(str(file_name))
        if m:
            fw, fh = int(m.group(1)), int(m.group(2))
            if _RES_MIN_W <= fw <= _RES_MAX_W and _RES_MIN_H <= fh <= _RES_MAX_H:
                return f"{fw}×{fh}"
    return ""

def doc_resolution_text(doc):
    """DB doc se resolution text (meta missing/None hone par bhi safe)."""
    meta = doc.get("meta") or {}
    return get_resolution_text(meta.get("w", 0), meta.get("h", 0), doc.get("file_name", ""))

# ─────────────────────────────────────────────────────────
# 🧩 QUERY → MONGO FILTER BUILDER (single source of truth)
# ✅ DRY: this is the same logic that was written separately in both _search()
# and get_search_results() before (clean_query → strict_query → $text, else
# regex $or, and $and wrap when lang is set). The two copies could diverge at
# any time — bot and web could run different filters on the same query; now it is built in one place.
# ─────────────────────────────────────────────────────────
def _strict_text_query(raw_query: str) -> str:
    """Strips quotes and builds a strict $text query with each word individually quoted"""
    clean = (raw_query or "").replace('"', '').replace("'", "").strip()
    words = clean.split()
    return " ".join(f'"{w}"' for w in words)

def build_query_filter(raw_query: str, regex, lang=None):
    """Returns (mongo_filter, is_text_search); (None, False) when no match can be built"""
    strict_query = _strict_text_query(raw_query)
    if strict_query:
        flt = {"$text": {"$search": strict_query}}
        if lang:
            flt = {"$and": [flt, {"file_name": re.compile(lang, re.IGNORECASE)}]}
        return flt, True

    if regex:
        flt = ({"$or": [{"file_name": regex}, {"caption": regex}]}
               if USE_CAPTION_FILTER else {"file_name": regex})
        if lang:
            flt = {"$and": [flt, {"file_name": re.compile(lang, re.IGNORECASE)}]}
        return flt, False

    return None, False

def _apply_group_filter(flt, exclude_grouped=False, grouped_only=False):
    """Apply group membership filtering, with exclusion taking precedence."""
    if exclude_grouped:
        return {"$and": [flt, {"group_id": {"$exists": False}}]}
    if grouped_only:
        return {"$and": [flt, {"group_id": {"$exists": True}}]}
    return flt


def _tag_docs(docs, col_name: str):
    """Fills file_id/source_col on each doc (needed by both UI and JSON)"""
    for doc in docs:
        doc["file_id"] = doc["_id"]
        doc["source_col"] = col_name
    return docs

# ─────────────────────────────────────────────────────────
# 🚀 SMART SEARCH
# ─────────────────────────────────────────────────────────
async def _search(col, raw_query: str, regex, offset: int, limit: int, lang=None, bypass_count=False, exclude_grouped=False, grouped_only=False, cached_total=None):
    """cached_total: caller ke paas isi query ka pehle se count ho to dobara
    count_documents na chale (bot pagination har page par poora count karta tha)."""
    flt, is_text = build_query_filter(raw_query, regex, lang)
    # 🌟 Group tags (actors/caption) + '#N' id search (group_tag_search_flt).
    flt, is_text = await group_tag_search_flt(raw_query, regex, flt, is_text)
    if not flt:
        return [], 0
    flt = _apply_group_filter(flt, exclude_grouped, grouped_only)

    col_name = col.name.lower()

    if is_text:
        cursor = col.find(flt, FILE_PROJECTION_SCORED).sort([("score", {"$meta": "textScore"}), ("_id", -1)])
        cursor.skip(offset).limit(limit)
        docs = await cursor.to_list(length=limit)
        if docs:
            _tag_docs(docs, col_name)
            count = 0 if bypass_count else (cached_total if cached_total is not None else await col.count_documents(flt))
            return docs, count
        # An exhausted text page is not an empty text search. Falling back to a
        # differently sorted regex stream midway would repeat or skip files.
        if offset and await col.find(flt, {"_id": 1}).limit(1).to_list(length=1):
            return [], 0
        # text search came back empty — the regex fallback below runs
        flt, is_text = build_query_filter("", regex, lang)
        if not flt:
            return [], 0
        flt = _apply_group_filter(flt, exclude_grouped, grouped_only)

    cursor = col.find(flt, FILE_PROJECTION).sort('_id', -1)
    cursor.skip(offset).limit(limit)
    docs = await cursor.to_list(length=limit)
    _tag_docs(docs, col_name)

    count = 0 if bypass_count else ((cached_total if cached_total is not None else await col.count_documents(flt)) if docs else 0)
    return docs, count

async def get_count(col, flt, bypass):
    if bypass: return 1000
    return await col.count_documents(flt)

# ─────────────────────────────────────────────────────────
# 🌐 PUBLIC SEARCH API (NEW UPGRADE: CROSS-COLLECTION MERGE)
# ─────────────────────────────────────────────────────────
async def get_search_results(query, max_results, offset=0, lang=None, collection_type="primary", bypass_count=False, cached_counts=None, counts_out=None, exclude_grouped=False, grouped_only=False):
    if collection_type == "all" and _master_col() is not None:
        # 🌟 All = Master catalog (user rename): deduped — ek file ek baar.
        # Master na ho (tests/legacy) to purana 3-source merge fallback chalta hai.
        collection_type = "master"
    if not query: return [], "", 0, collection_type
    raw_query  = str(query).strip()
    regex      = _build_regex(raw_query)

    # ✅ DRY: query-cleaning used to be written inline here a second time; now the
    # shared build_query_filter() is used — the same one _search() uses.
    flt, is_text = build_query_filter(raw_query, regex, lang)
    if not flt:
        return [], "", 0, collection_type
    # 🌟 Group tags + '#N' id — sirf 'all' branches yeh flt use karti hain;
    # single-collection path _search() me wrap hota hai (double-work avoid).
    if collection_type == "all":
        flt, is_text = await group_tag_search_flt(raw_query, regex, flt, is_text)
    flt = _apply_group_filter(flt, exclude_grouped, grouped_only)

    results, total, actual_src = [], 0, collection_type

    if collection_type == "all" and bypass_count:
        # A made-up count per collection makes offsets jump or repeat as soon as
        # the primary collection has fewer than that many matches. Only count a
        # collection when an offset has actually passed its end.
        remaining, skip = max_results, max(0, offset)
        projection = FILE_PROJECTION_SCORED if is_text else FILE_PROJECTION
        sources = []
        for col in (primary, cloud, archive):
            if remaining <= 0:
                break
            cursor = col.find(flt, projection)
            cursor = cursor.sort([("score", {"$meta": "textScore"}), ("_id", -1)]) if is_text else cursor.sort('_id', -1)
            docs = await cursor.skip(skip).limit(remaining).to_list(length=remaining)
            if docs:
                _tag_docs(docs, col.name.lower())
                results.extend(docs)
                sources.append(col.name.capitalize())
                remaining -= len(docs)
                skip = 0
            elif skip:
                count = await col.count_documents(flt)
                skip = max(0, skip - count)
        next_offset = offset + max_results if len(results) == max_results else ""
        actual_src = "All" if len(sources) > 1 else (sources[0] if sources else "None")
        return results, next_offset, offset + len(results) + (1 if next_offset else 0), actual_src

    if collection_type == "all":

        # ✅ FIX: filter.py (bot side) sends pre-computed counts (cached_counts)
        # so changing pages does not count_documents all three collections again
        # (fast pagination). bypass_count is always False here (the bot always
        # wants the real count; web sends bypass_count=True separately).
        if cached_counts and all(k in cached_counts for k in ("primary", "cloud", "archive")):
            cnt_p, cnt_c, cnt_a = cached_counts["primary"], cached_counts["cloud"], cached_counts["archive"]
        else:
            cnt_p, cnt_c, cnt_a = await asyncio.gather(
                get_count(primary, flt, bypass_count),
                get_count(cloud, flt, bypass_count),
                get_count(archive, flt, bypass_count)
            )

        # ✅ FIX: return real breakdown counts to the caller (bot) so the UI can
        # show them and send them back as cached_counts next time
        if counts_out is not None:
            counts_out["primary"], counts_out["cloud"], counts_out["archive"] = cnt_p, cnt_c, cnt_a

        total = cnt_p + cnt_c + cnt_a

        sources = []
        if cnt_p > 0: sources.append("Primary")
        if cnt_c > 0: sources.append("Cloud")
        if cnt_a > 0: sources.append("Archive")

        if len(sources) > 1:
            actual_src = "All"
        elif len(sources) == 1:
            actual_src = sources[0]
        else:
            actual_src = "None"

        rem_limit = max_results
        curr_offset = offset
        projection = FILE_PROJECTION_SCORED if is_text else FILE_PROJECTION

        for col, cnt in [(primary, cnt_p), (cloud, cnt_c), (archive, cnt_a)]:
            if cnt == 0 or rem_limit <= 0: continue

            if curr_offset >= cnt:
                curr_offset -= cnt
                continue

            cursor = col.find(flt, projection)
            cursor = cursor.sort([("score", {"$meta": "textScore"}), ("_id", -1)]) if is_text else cursor.sort('_id', -1)
            cursor.skip(curr_offset).limit(rem_limit)
            docs = await cursor.to_list(length=rem_limit)

            results.extend(_tag_docs(docs, col.name.lower()))

            rem_limit -= len(docs)
            curr_offset = 0

    else:
        col = COLLECTIONS.get(collection_type, primary)
        # ⚡ cached_counts ab single/master path par bhi — page change par
        # dobara count_documents na chale (key = counts_out jaisi hi: "master").
        cached_total = (cached_counts or {}).get(collection_type)
        results, total = await _search(col, raw_query, regex, offset, max_results, lang, bypass_count=bypass_count,
                                       exclude_grouped=exclude_grouped, grouped_only=grouped_only,
                                       cached_total=cached_total)
        actual_src = "All" if collection_type == "master" else collection_type.capitalize()
        if not results: total = 0
        # ✅ FIX: also fill counts_out for single-collection tabs (primary/cloud/archive)
        if counts_out is not None:
            counts_out[collection_type] = total

    if bypass_count:
        has_more = len(results) == max_results
        next_offset = offset + max_results if has_more else ""
        total = offset + len(results) + (1 if has_more else 0)
    else:
        next_offset = offset + max_results
        next_offset = "" if next_offset >= total else next_offset

    return results, next_offset, total, actual_src


# ─────────────────────────────────────────────────────────
# Database-only, bounded spelling suggestions for bot PM and group search
# ─────────────────────────────────────────────────────────
_SPELL_CANDIDATES_PER_COLLECTION = 50
_SPELL_MAX_VERIFICATIONS = 12
_SPELL_MAX_TIME_MS = 1200
_SPELL_LOOKUP_GATES = weakref.WeakKeyDictionary()


def _spell_words(text, max_words):
    # Preserve combining marks in scripts such as Hindi. Limit work for both
    # arbitrary user input and unusually long filenames.
    text = unicodedata.normalize("NFKC", text[:512]).casefold()
    chars = (c if c.isalnum() or unicodedata.category(c).startswith("M") else " " for c in text)
    return [word[:40] for word in "".join(chars).split()[:max_words]]


def _spell_score(words, title):
    title_words = _spell_words(title, 32)
    if not title_words:
        return 0.0
    scores = []
    for word in words:
        best = max(SequenceMatcher(None, word, token, autojunk=False).ratio()
                   for token in title_words)
        # A shared word like "the" alone should not make an unrelated movie
        # a recommendation. Stop scoring obvious non-matches early.
        if best < 0.65:
            return 0.0
        scores.append(best)
    score = sum(scores) / len(scores)
    return score if score >= 0.72 else 0.0


def _spell_fragments(words):
    # Adjacent 3-character fragments catch many single-character typos,
    # including mistakes near the start. Restrict query size and never
    # interpolate unescaped regex input. Short tokens use $text only.
    fragments = []
    for word in sorted((w for w in words if len(w) >= 4), key=len, reverse=True)[:3]:
        for start in (0, (len(word) - 3) // 2, len(word) - 3):
            fragment = word[start:start + 3]
            if fragment not in fragments:
                fragments.append(fragment)
    return fragments


async def get_db_spell_suggestions(query, limit=5, collection_type="all"):
    if collection_type == "all" and _master_col() is not None:
        # 🌟 All = Master catalog (user rename) — spell bhi deduped catalog se.
        collection_type = "master"
    # Bound expensive fuzzy scans per bot instance. Under load, fail closed
    # rather than accumulating an unbounded queue of pending searches.
    loop = asyncio.get_running_loop()
    gate = _SPELL_LOOKUP_GATES.get(loop)
    if gate is None:
        gate = _SPELL_LOOKUP_GATES[loop] = asyncio.Semaphore(2)
    if gate.locked():
        return []
    async with gate:
        try:
            return await asyncio.wait_for(_find_db_spell_suggestions(query, limit, collection_type), timeout=8)
        except asyncio.TimeoutError:
            logger.warning("Spell suggestion lookup timed out")
            return []


async def _find_db_spell_suggestions(query, limit, collection_type):
    q = str(query or "").strip()
    words = _spell_words(q, 8)
    if not words or len(q) > 120 or limit <= 0:
        return []
    limit = min(limit, 5)
    cols = [primary, cloud, archive] if collection_type == "all" else [COLLECTIONS.get(collection_type, primary)]
    text_query = " ".join(words)
    fragments = _spell_fragments(words)

    async def candidates_from(col, use_text):
        try:
            if use_text:
                cursor = col.find({"$text": {"$search": text_query}},
                                  {"file_name": 1, "score": {"$meta": "textScore"}})
                cursor = cursor.sort([("score", {"$meta": "textScore"})])
            else:
                cursor = col.find({"$or": [{"file_name": re.compile(re.escape(part), re.IGNORECASE)}
                                            for part in fragments]}, {"file_name": 1})
            return await cursor.limit(_SPELL_CANDIDATES_PER_COLLECTION).max_time_ms(_SPELL_MAX_TIME_MS).to_list(
                length=_SPELL_CANDIDATES_PER_COLLECTION)
        except Exception as exc:
            # A broken index or a timeout should not send the query to a third
            # party or turn unrelated matches into suggestions.
            logger.warning("Spell candidate lookup failed in %s: %s", col.name, exc)
            return []

    tasks = [candidates_from(col, True) for col in cols]
    if fragments:
        tasks.extend(candidates_from(col, False) for col in cols)
    rows = await asyncio.gather(*tasks)
    ranked, seen = [], set()
    examined = 0
    for row in rows:
        for doc in row:
            examined += 1
            if examined % 5 == 0:
                # Do not monopolize the bot's event loop during fuzzy ranking;
                # this also lets the overall lookup timeout cancel CPU work.
                await asyncio.sleep(0)
            name = doc.get("file_name")
            if not isinstance(name, str):
                continue
            title = re.sub(r'\s+', ' ', name).strip()
            key = title.casefold()
            if not title or key in seen or key == q.casefold():
                continue
            seen.add(key)
            score = _spell_score(words, title)
            if score:
                ranked.append((score, title))
    ranked.sort(key=lambda item: (-item[0], item[1].casefold()))

    # A database filename alone does not guarantee the bot's normal search
    # will find it (tokenization and punctuation differ). Verify with exactly
    # the same all/single-collection search path the button will later use.
    # Do not display unverifiable candidates on database errors.
    async def searchable(title):
        try:
            files, _, _, _ = await get_search_results(title, 1, 0, collection_type=collection_type, bypass_count=True)
            return bool(files)
        except Exception as exc:
            logger.warning("Spell suggestion verification failed: %s", exc)
            return False

    verified = []
    candidates = [title for _, title in ranked[:_SPELL_MAX_VERIFICATIONS]]
    for offset in range(0, len(candidates), 3):
        batch = candidates[offset:offset + 3]
        checks = await asyncio.gather(*(searchable(title) for title in batch))
        verified.extend(title for title, ok in zip(batch, checks) if ok)
        if len(verified) >= limit:
            break
    return verified[:limit]


# ─────────────────────────────────────────────────────────
# 🆕 RECENT FILES (shown on the dashboard when there is no query
# — the newest uploaded files, so the page never looks empty)
# ─────────────────────────────────────────────────────────
async def get_recent_files(max_results, offset=0, collection_type="all"):
    if collection_type == "all" and _master_col() is not None:
        # 🌟 All = Master catalog (user rename) — deduped recent list.
        collection_type = "master"
    proj = {**FILE_PROJECTION, "added_on": 1}

    if collection_type == "all":
        take = offset + max_results + 1  # +1 so has_more can be detected
        merged = []
        for col in (primary, cloud, archive):
            cursor = col.find({}, proj).sort([('added_on', -1), ('_id', -1)]).limit(take)
            docs = await cursor.to_list(length=take)
            for doc in docs:
                doc["file_id"] = doc["_id"]
                doc["source_col"] = col.name.lower()
            merged.extend(docs)

        merged.sort(key=lambda d: (d.get("added_on") or 0, str(d["_id"])), reverse=True)
        has_more = len(merged) > offset + max_results
        page = merged[offset: offset + max_results]
        next_offset = offset + max_results if has_more else ""
        return page, next_offset

    col = COLLECTIONS.get(collection_type, primary)
    cursor = col.find({}, proj).sort([('added_on', -1), ('_id', -1)]).skip(offset).limit(max_results)
    docs = await cursor.to_list(length=max_results)
    for doc in docs:
        doc["file_id"] = doc["_id"]
        doc["source_col"] = collection_type
    has_more = len(docs) == max_results
    next_offset = offset + max_results if has_more else ""
    return docs, next_offset


# ─────────────────────────────────────────────────────────
# 🗑 DELETE FILES  (✅ DELETE_CHANNEL backup engine)
# Before a delete via /delete (regex targeted delete) or web /api/delete, the
# file is forwarded to DELETE_CHANNEL. /delete_all (full collection wipe)
# deliberately skips the backup.
# ─────────────────────────────────────────────────────────
async def _backup_before_delete(doc):
    """Backs up a file document to DELETE_CHANNEL before deleting it.
    A failed backup never blocks the delete — it just logs a warning and moves on
    (so a Telegram flood or network hiccup never stalls an admin's delete operation)."""
    if not DELETE_CHANNEL or not getattr(temp, "BOT", None):
        return
    file_ref = doc.get("file_ref")
    if not file_ref:
        return
    # Only the real caption (if any), else the file name — no extra text/emoji
    caption = doc.get("caption") or doc.get("file_name") or ""
    for _attempt in range(2):  # 1 real try + 1 retry after FloodWait
        try:
            await temp.BOT.send_cached_media(chat_id=DELETE_CHANNEL, file_id=file_ref, caption=caption)
            return
        except FloodWait as e:
            await asyncio.sleep(e.value)
        except Exception as e:
            logger.warning(f"Delete-backup failed for {doc.get('_id')}: {e}")
            return


async def _move_to_recycle(source_col, docs, deleted_by=None, group_snapshot=None):
    """Move complete file documents into the admin-only RecycleBin collection.

    The active collection still owns search; removing a file from it is what
    hides the item everywhere. The RecycleBin keeps the full document so an
    admin can put it back without depending on a Telegram backup channel.
    """
    if not docs:
        return []
    now = int(time.time())
    payloads, ids = [], []
    for original in docs:
        fid = original.get("_id")
        if fid is None:
            continue
        ids.append(fid)
        payloads.append({
            "source_col": source_col,
            "file_id": str(fid),
            "file_name": str(original.get("file_name") or ""),
            "deleted_at": now,
            "deleted_by": deleted_by,
            "original": original,
            "group_snapshot": group_snapshot,
        })
    if not payloads:
        return []
    keys = [payload["file_id"] for payload in payloads]
    try:
        # Replace any older bin entry for the same source+file, then bulk-insert
        # this batch. This is one write pair per batch instead of one per file.
        await recycle_bin.delete_many({"source_col": source_col, "file_id": {"$in": keys}})
        await recycle_bin.insert_many(payloads, ordered=False)
        return ids
    except Exception as e:
        logger.warning(f"Recycle Bin bulk write failed for {source_col}: {e}; retrying individually")
        moved = []
        try:
            for payload in payloads:
                await recycle_bin.replace_one(
                    {"source_col": source_col, "file_id": payload["file_id"]},
                    payload, upsert=True)
                moved.append(payload["original"].get("_id"))
            return [fid for fid in moved if fid is not None]
        except Exception as e2:
            # Do not delete active copies if their recycle entry could not be
            # written; a failed move must never become an unrecoverable delete.
            logger.error(f"Recycle Bin write failed for {source_col}: {e2}")
            return []


async def _recycle_and_delete(source_col, col, flt, *, backup=False,
                              deleted_by=None, batch_size=200, collect_ids=None):
    """Stream matching docs into the RecycleBin, then delete them by exact ID.

    `collect_ids` (optional list) me actually-deleted file_ids collect hote hain
    — caller inhe Master orphan-prune ke liye use karta hai.
    """
    deleted = 0
    batch = []

    async def flush():
        nonlocal batch, deleted
        if not batch:
            return
        ids = await _move_to_recycle(source_col, batch, deleted_by)
        if ids:
            res = await col.delete_many({"_id": {"$in": ids}})
            deleted += res.deleted_count
            await _pull_master_tags(ids, source_col)
            if collect_ids is not None:
                collect_ids.extend(ids)
        batch = []

    async for doc in col.find(flt):
        if backup:
            await _backup_before_delete(doc)
        batch.append(doc)
        if len(batch) >= batch_size:
            await flush()
    await flush()
    return deleted


async def delete_files(query, collection_type="all", deleted_by=None):
    deleted = 0
    try:
        # Master-only delete = hide (user rule): file catalog (search/groups) se
        # gayab, par Primary/Cloud/Archive ki copies mehfooz. Undo: Recycle Bin.
        if collection_type == "master":
            return await hide_matching_files(query, deleted_by=deleted_by)

        # Master kabhi Recycle Bin me nahi jaata (derived mirror hai): recycle
        # sirf source copies ka hota hai, Master mirror neeche prune ho jaata hai.
        cols = [(name, col) for name, col in source_file_collections().items()
                if collection_type == "all" or name == collection_type]

        collected = []

        if query == "*":
            # /delete_all is also recoverable now. Telegram backup is skipped
            # for a whole-collection move (thousands of files would flood and
            # stall the bot); the full database documents still go to the bin.
            for name, col in cols:
                deleted += await _recycle_and_delete(name, col, {}, backup=False,
                                                     deleted_by=deleted_by,
                                                     collect_ids=collected)
            await prune_master_orphans(collected)
            return deleted

        regex = _build_regex(str(query))
        if not regex:
            return 0
        flt = {"file_name": regex}

        for name, col in cols:
            # Keep the existing DELETE_CHANNEL media backup for targeted deletes.
            deleted += await _recycle_and_delete(name, col, flt, backup=True,
                                                 deleted_by=deleted_by,
                                                 collect_ids=collected)
        # Jin files ka koi source copy na bache, unke Master mirrors bhi hata do.
        await prune_master_orphans(collected)
        return deleted
    except Exception as e:
        logger.error(f"delete_files error: {e}")
        return deleted


async def hide_from_master(file_id, deleted_by=None):
    """Sirf Master catalog se hatao (hide); source copies mehfooz rehti hain.

    User rule: "delete sirf Master se" = file search/groups se gayab, par
    Primary/Cloud/Archive me har copy safe. Sync/backfill dobara mirror na
    laaye isliye har source copy par `master_hidden` flag lagta hai.
    Undo: Recycle Bin (source_col "master") se restore par flag hat-ta hai
    aur mirror wapas aata hai.
    """
    try:
        mcol = _master_col()
        master_doc = await mcol.find_one({"_id": file_id}) if mcol is not None else None
        source_doc = None
        if master_doc is None:
            for col in source_file_collections().values():
                source_doc = await col.find_one({"_id": file_id})
                if source_doc:
                    break
        original = master_doc or source_doc
        if not original:
            return False
        group_snapshot = await groups.find_one({"members": file_id})
        # Flag har source copy par: re-mirror rokne ke liye.
        await propagate_file_fields(file_id, set_fields={"master_hidden": True},
                                    skip_collections=["master"])
        # Undo ke liye Recycle Bin entry (Master ki ek hi entry rehti hai).
        await _move_to_recycle("master", [original], deleted_by,
                               group_snapshot=group_snapshot)
        if mcol is not None and master_doc is not None:
            await mcol.delete_one({"_id": file_id})
        return True
    except Exception as e:
        logger.error(f"hide_from_master error: {e}")
        return False


async def hide_matching_files(query, deleted_by=None):
    """Bulk Master-only delete (hide): name/`*` se match karke har file hide karo."""
    ids = []
    try:
        if query == "*":
            flt = {}
        else:
            regex = _build_regex(str(query))
            if not regex:
                return 0
            flt = {"file_name": regex}
        for col in source_file_collections().values():
            async for doc in col.find(flt, {"_id": 1}):
                ids.append(doc["_id"])
    except Exception as e:
        logger.error(f"hide_matching_files lookup error: {e}")
        return 0
    hidden = 0
    for fid in dict.fromkeys(ids):
        if await hide_from_master(fid, deleted_by=deleted_by):
            hidden += 1
    return hidden


async def delete_single_file(file_id, collection_type="primary", deleted_by=None):
    """Move one file to the RecycleBin and remove it from its active collection.

    The web /api/delete endpoint calls this. Non-file collections keep their
    previous hard-delete behaviour because Actor documents are not media files.

    🌟 Master semantics: Master se delete = file hi delete (har source copy
    Recycle Bin me, mirror drop). Source se delete = sirf wo copy; Master mirror
    tab tak rehta hai jab tak koi aur source copy zinda ho.
    """
    try:
        if collection_type == "master":
            # Master is the canonical deduped view of the file itself: recycle
            # every live source copy (each keeps its own restore entry) and drop
            # the derived mirror. Restore re-creates the mirror automatically.
            deleted_any = False
            for name in list(source_file_collections()):
                if await delete_single_file(file_id, name, deleted_by=deleted_by):
                    deleted_any = True
            mcol = _master_col()
            if mcol is not None:
                res = await mcol.delete_one({"_id": file_id})
                deleted_any = deleted_any or bool(res.deleted_count)
            return deleted_any

        col = COLLECTIONS.get(collection_type)
        if col is None:
            return False
        doc = await col.find_one({"_id": file_id})
        if not doc:
            return False
        await _backup_before_delete(doc)
        if collection_type in FILE_COLLECTIONS:
            # Keep the group document before the web cleanup below can dissolve
            # a two-member group. A restore can then rebuild that group.
            group_snapshot = await groups.find_one({"members": file_id})
            ids = await _move_to_recycle(collection_type, [doc], deleted_by,
                                         group_snapshot=group_snapshot)
            if not ids:
                return False
        res = await col.delete_one({"_id": file_id})
        if res.deleted_count and collection_type in source_file_collections():
            # 🏷️ Tag hatao, phir last source copy gayi to stale mirror bhi hata do.
            await _pull_master_tags([file_id], collection_type)
            await prune_master_orphans([file_id])
        return bool(res.deleted_count)
    except Exception as e:
        logger.error(f"delete_single_file error: {e}")
        return False


async def list_recycle_files(query="", offset=0, limit=24, collection="all"):
    """Admin Recycle Bin listing. Recycle documents are never in search paths."""
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    flt = {}
    q = str(query or "").strip()
    if q:
        flt["file_name"] = re.compile(re.escape(q), re.IGNORECASE)
    collection = str(collection or "all").lower()
    if collection in FILE_COLLECTIONS:
        flt["source_col"] = collection
    projection = {
        "source_col": 1, "file_id": 1, "file_name": 1, "deleted_at": 1,
        "deleted_by": 1, "original.file_name": 1, "original.file_size": 1,
        "original.thumb_url": 1, "original.group_id": 1, "original.file_ref": 1,
    }
    try:
        total = await recycle_bin.count_documents(flt)
        cursor = recycle_bin.find(flt, projection).sort([("deleted_at", -1), ("_id", -1)])
        docs = await cursor.skip(offset).limit(limit).to_list(length=limit)
        return total, docs
    except Exception as e:
        logger.error(f"list_recycle_files error: {e}")
        return 0, []


async def recycle_file_count():
    try:
        return await recycle_bin.count_documents({})
    except Exception as e:
        logger.warning(f"recycle_file_count error: {e}")
        return 0


async def _restore_group_membership(snapshot, original, fid):
    """Re-add a restored file to its group and rebuild a dissolved group."""
    gid = (snapshot or {}).get("_id") or original.get("group_id")
    if gid in (None, ""):
        return

    existing = None
    for candidate in (gid, str(gid)):
        existing = await groups.find_one({"_id": candidate}, {"members": 1})
        if existing:
            break
    if existing:
        await groups.update_one({"_id": existing["_id"]},
                                {"$addToSet": {"members": str(fid)}})
        return

    if not snapshot:
        return

    # Only rebuild with members that are still live somewhere. A group with
    # fewer than two live files would not be a useful group.
    # (Master mirror ko "live" nahi maante — liveness ka jawab sources dete hain.)
    live = {str(fid)}
    for member in snapshot.get("members") or []:
        mid = str(member)
        for col in source_file_collections().values():
            if await col.find_one({"_id": member}, {"_id": 1}):
                live.add(mid)
                break
    if len(live) < 2:
        return

    rebuilt = dict(snapshot)
    rebuilt["members"] = [str(m) for m in (snapshot.get("members") or [])
                          if str(m) in live]
    if str(fid) not in rebuilt["members"]:
        rebuilt["members"].append(str(fid))
    if rebuilt.get("files"):
        rebuilt["files"] = [f for f in rebuilt["files"] if str(f.get("id")) in live]
        if not any(str(f.get("id")) == str(fid) for f in rebuilt["files"]):
            rebuilt["files"].append({"id": str(fid),
                                     "name": str(original.get("file_name") or "")})
    if rebuilt.get("episode_order"):
        rebuilt["episode_order"] = [str(x) for x in rebuilt["episode_order"]
                                    if str(x) in live]
    if rebuilt.get("episode_labels"):
        rebuilt["episode_labels"] = [x for x in rebuilt["episode_labels"]
                                     if str(x.get("id")) in live]
    if str(rebuilt.get("thumb_fid") or "") not in live:
        rebuilt["thumb_fid"] = str(fid)

    try:
        await groups.insert_one(rebuilt)
    except DuplicateKeyError:
        await groups.update_one({"_id": snapshot["_id"]},
                                {"$addToSet": {"members": str(fid)}})
        return

    # The survivor may have had its sparse group_id cleared during cleanup.
    # Har copy (sources + Master mirror) par mark lagao taaki group filters
    # kisi bhi collection se search ho, sab jagah consistent rahe.
    for member in live:
        for col in FILE_COLLECTIONS.values():
            try:
                await col.update_one({"_id": member}, {"$set": {"group_id": gid}})
            except Exception:
                logger.warning("Restore group mark failed (%s)", col.name, exc_info=True)


async def get_recycle_original(recycle_id):
    """Return the original file document for one Recycle Bin record."""
    try:
        rid = ObjectId(str(recycle_id))
    except Exception:
        return None
    try:
        item = await recycle_bin.find_one({"_id": rid}, {"original": 1})
        return (item or {}).get("original") or None
    except Exception as e:
        logger.error(f"get_recycle_original error: {e}")
        return None


async def restore_recycle_file(recycle_id):
    """Restore one file to its original collection, avoiding duplicate copies."""
    try:
        rid = ObjectId(str(recycle_id))
    except Exception:
        return {"ok": False, "error": "Invalid Recycle Bin ID."}
    try:
        item = await recycle_bin.find_one({"_id": rid})
        if not item:
            return {"ok": False, "error": "This item is no longer in the Recycle Bin."}
        source_col = str(item.get("source_col") or "")
        original = item.get("original") or {}
        fid = original.get("_id")
        if fid is None:
            return {"ok": False, "error": "The stored file record is incomplete."}
        # 🌟 Master-only delete (hide) ka undo: sources zinda hain — sirf unhide
        # karo, mirror wapas lao, group wapas jodo.
        if source_col == "master":
            await propagate_file_fields(fid, unset_fields=["master_hidden"],
                                        skip_collections=["master"])
            restored = dict(original)
            restored.pop("master_hidden", None)
            await _insert_missing_into_master([restored])
            await recycle_bin.delete_one({"_id": rid})
            try:
                await _restore_group_membership(item.get("group_snapshot"), original, fid)
            except Exception as e:
                logger.warning(f"Recycle restore group update failed: {e}")
            return {"ok": True, "collection": "master"}
        if source_col not in FILE_COLLECTIONS:
            return {"ok": False, "error": "The original collection is no longer valid."}

        # A second copy may still be live in another collection. In that case
        # the file is already searchable; just clear the stale bin entry.
        # (Master mirror ko "live copy" nahi maante — wo sirf derived mirror hai.)
        for name, col in source_file_collections().items():
            if await col.find_one({"_id": fid}, {"_id": 1}):
                await recycle_bin.delete_one({"_id": rid})
                return {"ok": True, "already": True, "collection": name}

        restored = dict(original)
        restored["_id"] = fid
        try:
            await FILE_COLLECTIONS[source_col].insert_one(restored)
        except DuplicateKeyError:
            await recycle_bin.delete_one({"_id": rid})
            return {"ok": True, "already": True, "collection": source_col}

        await recycle_bin.delete_one({"_id": rid})

        # 🌟 Restore = mirror bhi wapas: Master me agar ye file nahi hai to ab aa jayegi.
        await _insert_missing_into_master([restored])

        # Re-join a surviving group, or rebuild one that was dissolved when a
        # two-member group lost this file. A failed group repair never rolls
        # back the file restore.
        try:
            await _restore_group_membership(item.get("group_snapshot"), original, fid)
        except Exception as e:
            logger.warning(f"Recycle restore group update failed: {e}")
        return {"ok": True, "collection": source_col}
    except Exception as e:
        logger.error(f"restore_recycle_file error: {e}")
        return {"ok": False, "error": "Could not restore this file. Please retry."}


async def purge_recycle_file(recycle_id):
    """Permanently remove one Recycle Bin record (never touches active files)."""
    try:
        rid = ObjectId(str(recycle_id))
    except Exception:
        return False
    try:
        res = await recycle_bin.delete_one({"_id": rid})
        return bool(res.deleted_count)
    except Exception as e:
        logger.error(f"purge_recycle_file error: {e}")
        return False


async def get_file_details(file_id):
    try:
        for col in [primary, cloud, archive]:
            doc = await col.find_one({"_id": file_id}, FILE_PROJECTION)
            if doc:
                doc["file_id"] = doc["_id"]  
                return doc
        # 🌟 Safety net: Master mirror (source copies already checked above —
        # normal me Master me file tab tak hai jab tak source copy zinda hai).
        mcol = _master_col()
        if mcol is not None:
            doc = await mcol.find_one({"_id": file_id}, FILE_PROJECTION)
            if doc:
                doc["file_id"] = doc["_id"]
                return doc
        return None
    except Exception as e:
        logger.error(f"get_file_details error: {e}")
        return None

GROUP_PROJECTION = {"name": 1, "num": 1, "members": 1, "auto_keys": 1, "excluded": 1,
                    "group_type": 1, "episode_order": 1, "episode_labels": 1,
                    "actors": 1, "caption": 1,
                    "thumb_fid": 1, "thumb_col": 1, "thumb_url": 1, "thumb_revision": 1, "updated_at": 1,
                    "scanned_at": 1}


_GROUP_ID_QUERY = re.compile(r"^(?:\s*#\d+\s*[,;]?\s*)+$")

# 🌟 Group-tag lookup cache: har search par 2-3 extra (unindexed) queries bachao —
# pagination/prefetch/dobara search par turant. Group edits par invalidate.
_GROUP_TAG_CACHE = {}
_GROUP_TAG_CACHE_TTL = 300  # 5 min — page flips par tag lookups dobara na chalein; edits par invalidate_group_tag_cache


def invalidate_group_tag_cache():
    """group_tag_gids ka cache — group save/update/ungroup ke turant baad."""
    _GROUP_TAG_CACHE.clear()


async def group_tag_gids(raw_query, regex=None, limit=400):
    """🌟 Group-level tags se match karne wale group ids (str): group.caption +
    group.actors (Actor list ke naam) + Actor list ke naam/tags ka expansion.
    Yeh sirf NAYE tag fields dekhta hai — group-name matching purana tareeka hai.
    Semantics (user-confirmed): tag match = us group ke SAARE files search me.
    🌟 "#12" / "#12 #26" = seedha group-id search (user: number ka group show karo)."""
    raw = str(raw_query or "").strip()
    if not raw:
        return []
    cache_key = raw.lower()
    now = time.time()
    hit = _GROUP_TAG_CACHE.get(cache_key)
    if hit and hit[0] > now:
        return list(hit[1])

    def _done(out):
        if len(_GROUP_TAG_CACHE) > 500:
            _GROUP_TAG_CACHE.clear()
        _GROUP_TAG_CACHE[cache_key] = (now + _GROUP_TAG_CACHE_TTL, out)
        return list(out)

    try:
        # 0) Pure #N id query — seedha group number se (num ya _id dono se).
        if _GROUP_ID_QUERY.match(raw):
            out, seen = [], set()
            for num_s in re.findall(r"#(\d+)", raw):
                try:
                    n = int(num_s)
                except ValueError:
                    continue
                d = await groups.find_one({"$or": [{"num": n}, {"_id": str(n)}]}, {"_id": 1})
                gid = str((d or {}).get("_id") or "")
                if gid and gid not in seen:
                    seen.add(gid)
                    out.append(gid)
            return _done(out)
        if regex is None:
            regex = _build_regex(raw)
        if not regex:
            return []
        out, seen = [], set()

        def _add(doc):
            gid = str(doc.get("_id") or "")
            if gid and gid not in seen:
                seen.add(gid)
                out.append(gid)

        # 1) direct: group.caption / group.actors per regex
        cur = groups.find({"$or": [{"caption": regex}, {"actors": regex}]}, {"_id": 1})
        for d in await cur.to_list(length=limit):
            _add(d)
        # 2) Actor list expansion: query actor naam/tags se mile -> un naam wali groups
        try:
            acur = actors.find({"$or": [{"name": regex}, {"tags": regex}]}, {"name": 1})
            names = [a.get("name") for a in await acur.to_list(length=200) if a.get("name")]
            if names:
                ecur = groups.find({"actors": {"$in": names}}, {"_id": 1})
                for d in await ecur.to_list(length=limit):
                    _add(d)
        except Exception as exc:
            logger.debug(f"group_tag_gids actor expansion failed: {exc}")
        return _done(out)
    except Exception as e:
        logger.warning(f"group_tag_gids failed: {e}")
        return _done([])


async def group_tag_or_clause(raw_query, regex=None):
    """File-search filter me jodne wala OR-branch: tag-matched groups ke saare files."""
    gids = await group_tag_gids(raw_query, regex)
    return {"group_id": {"$in": gids}} if gids else None


def is_group_id_query(raw_query) -> bool:
    """'#12' / '#12 #26' jaisa pure group-id query?"""
    return bool(_GROUP_ID_QUERY.match(str(raw_query or "").strip()))


async def group_tag_search_flt(raw_query, regex, flt, is_text):
    """Search filter ko group smarthi do:
    - pure '#N' query -> flt = SIRF group-id clause (na mile to khali result);
      $text '#12' me '12' bach jata hai (Mongo # ko todta hai) — isliye replace.
    - warna tag match (caption/actors/actor-tags) ho to base flt ko OR-wrap.
    - kuch na ho to original (flt, is_text)."""
    if is_group_id_query(raw_query):
        gids = await group_tag_gids(raw_query, regex)
        return ({"group_id": {"$in": gids}} if gids else {"group_id": {"$in": []}}), False
    clause = await group_tag_or_clause(raw_query, regex)
    if clause and flt:
        return {"$or": [flt, clause]}, False
    return flt, is_text


async def search_groups(query, limit=600):
    """GROUP-FIRST search ka pehla step: QualityGroups me naam/files ke naam se search
    (file-search wale hi query-rules: _strict_text_query / regex). Fail ho to None."""
    raw = str(query or "").strip()
    if not raw:
        return []
    if is_group_id_query(raw):
        # 🌟 '#12' = sirf group #12 — naam me '12' wale groups NAHI.
        try:
            ids = await group_tag_gids(raw)
            if not ids:
                return []
            return await groups.find({"_id": {"$in": ids}},
                                     GROUP_PROJECTION).limit(limit).to_list(length=limit)
        except Exception as e:
            logger.warning(f"search_groups id lookup failed: {e}")
            return None
    try:
        regex = _build_regex(raw)
        strict = _strict_text_query(raw)
        docs = []
        if strict:
            try:
                cur = groups.find({"$text": {"$search": strict}}, {**GROUP_PROJECTION, "score": {"$meta": "textScore"}})
                cur = cur.sort([("score", {"$meta": "textScore"})]).limit(limit)
                docs = await cur.to_list(length=limit)
            except Exception as exc:
                # text index na ho (tests/legacy) to regex chalega — fail nahi.
                logger.warning(f"search_groups text search unavailable, using regex: {exc}")
                docs = []
        if not docs and regex:
            docs = await groups.find({"$or": [{"name": regex}, {"files.name": regex},
                                             {"caption": regex}, {"actors": regex}]},
                                     GROUP_PROJECTION).limit(limit).to_list(length=limit)
        # 🌟 Tag fields (caption/actors + Actor-list expansion + #N id) text-index
        # me nahi hote — unhe alag se milao; fail-safe.
        try:
            tag_ids = await group_tag_gids(raw, regex)
            if tag_ids:
                extra = await groups.find({"_id": {"$in": tag_ids}},
                                          GROUP_PROJECTION).limit(limit).to_list(length=limit)
                have = {d["_id"] for d in docs}
                for d in extra:
                    if d["_id"] not in have:
                        have.add(d["_id"])
                        docs.append(d)
        except Exception as exc:
            logger.warning(f"search_groups tag merge failed: {exc}")
        return docs
    except Exception as e:
        logger.warning(f"search_groups failed: {e}")
        return None


async def get_groups_by_ids(ids):
    """Group docs, diye gaye ids ke order me."""
    ids = [i for i in ids if i]
    if not ids:
        return []
    try:
        docs = await groups.find({"_id": {"$in": ids}}, GROUP_PROJECTION).to_list(length=len(ids))
    except Exception as e:
        logger.warning(f"get_groups_by_ids error: {e}")
        return []
    by = {d["_id"]: d for d in docs}
    return [by[i] for i in ids if i in by]


async def get_group_for_file(file_id, group_id=None):
    """Return the live QualityGroup that contains *file_id*, if any.

    ``group_id`` is a loose mark written by the scanner; membership in the
    saved ``members`` array is authoritative, so verify it and fall back to a
    member lookup for legacy/stale marks.
    """
    fid = str(file_id or "")
    gid = str(group_id or "").strip()
    if not fid:
        return None
    try:
        if gid:
            group = await groups.find_one({"_id": gid, "members": fid}, GROUP_PROJECTION)
            if group:
                return group
        return await groups.find_one({"members": fid}, GROUP_PROJECTION)
    except Exception as e:
        logger.warning(f"get_group_for_file error: {e}")
        return None


async def get_files_by_ids(ids):
    """Quality-group ki files: Master se pehle (1 lookup), phir sources se fallback.

    🌟 Group Master ke files se bante hain, isliye members aksar Master me milte
    hi hain — pehle wahi dekho (fast), jo na mile unke liye Primary/Cloud/Archive
    (legacy groups/backfill se pehle wale docs). source_col tag ke saath.
    """
    remaining = {i for i in ids if i}
    out = []
    mcol = _master_col()
    cols = ([mcol] if mcol is not None else []) + [primary, cloud, archive]
    for col in cols:
        if not remaining:
            break
        try:
            docs = await col.find({"_id": {"$in": list(remaining)}}, FILE_PROJECTION).to_list(length=len(remaining))
        except Exception as e:
            logger.error(f"get_files_by_ids error ({col.name}): {e}")
            continue
        _tag_docs(docs, col.name.lower())
        for d in docs:
            remaining.discard(d["_id"])
        out.extend(docs)
    if out:
        # 🌟 Copies: file kis-kis collection me hai — Source filter ko tag se
        # nahi, asli maujudgi se match karna chahiye (Master mirror hone par
        # har row "master" tag hoti thi, isliye Primary/Cloud/Archive filter
        # kuch nahi dikhata tha). Cheap _id-only lookups, per call.
        presence = {}
        wanted = [d["_id"] for d in out]
        for name, col in source_file_collections().items():
            try:
                async for hit in col.find({"_id": {"$in": wanted}}, {"_id": 1}):
                    presence.setdefault(hit["_id"], set()).add(name)
            except Exception:
                logger.warning("file copies lookup failed (%s)", name, exc_info=True)
        for d in out:
            copies = set(presence.get(d["_id"], ()))
            copies.add(d.get("source_col") or "primary")
            d["copies"] = sorted(copies)
    return out

# MongoDB's default English text index omits these words. Do not pick one as
# the sole indexed anchor when another title word is available.
_MONGO_ENGLISH_STOP_WORDS = frozenset("""
a about above after again against all am an and any are as at be because been
before being below between both but by cannot could did do does doing down during
each few for from further had has have having he her here hers herself him
himself his how i if in into is it its itself me more most my myself no nor not
of off on once only or other ought our ours ourselves out over own same she
should so some such than that the their theirs them themselves then there these
they this those through to too under until up very was we were what when where
which while who whom why with would you your yours yourself yourselves
""".split())


async def find_phrase_files(phrase, limit=100):
    """Find bounded title candidates across collections for grouping.

    A normalized title may have release tags between its words in the original
    filename, so an exact Mongo text phrase misses valid siblings. Use one
    indexed non-stop-word plus independent literal lookaheads for the title;
    the caller applies the full normalized-title/episode checks afterwards.
    All-stop-word titles use the bounded regex query instead.
    """
    words = str(phrase or "").split()[:12]
    if not words:
        return []
    indexed = [word for word in words if word.casefold() not in _MONGO_ENGLISH_STOP_WORDS]
    pattern = "^" + "".join("(?=.*" + re.escape(word) + ")" for word in words)
    q = {"file_name": re.compile(pattern, re.I)}
    if indexed:
        longest = max(indexed, key=len).replace('"', " ")
        q["$text"] = {"$search": f'"{longest}"'}

    async def one(col):
        try:
            docs = await col.find(q, FILE_PROJECTION).limit(limit).to_list(length=limit)
            _tag_docs(docs, col.name.lower())
            return docs
        except Exception as exc:
            logger.warning(f"find_phrase_files error ({col.name}): {exc}")
            return None

    results = await asyncio.gather(*(
        one(col) for col in (_master_cols_for_groups())
    ))
    if any(part is None for part in results):
        raise RuntimeError("Could not search all file collections for group siblings")
    return [doc for part in results for doc in part]

def encode_file_id(s: bytes) -> str:
    r, n = b"", 0
    for i in s + bytes([22]) + bytes([4]):
        if i == 0: n += 1
        else:
            if n: r += b"\x00" + bytes([n]); n = 0
            r += bytes([i])
    return base64.urlsafe_b64encode(r).decode().rstrip("=")

def unpack_new_file_id(new_file_id: str):
    try:
        decoded = FileId.decode(new_file_id)
        return encode_file_id(pack("<iiqq", int(decoded.file_type), decoded.dc_id, decoded.media_id, decoded.access_hash))
    except Exception as e:
        logger.error(f"unpack_new_file_id error: {e}")
        return None

# ─────────────────────────────────────────────────────────
# 🎭 ACTOR TAGS MULTI-PIPELINE SEARCH ENGINE (100% ISOLATED & DOUBLE CHECKED)
# ─────────────────────────────────────────────────────────
def build_actor_search_filter(actor_name, tags_list=None):
    """Build a safe compiled regex and Mongo filter from an actor query and tag list."""
    all_terms = []
    if actor_name and str(actor_name).strip():
        all_terms.append(str(actor_name).strip())
    if tags_list and isinstance(tags_list, list):
        for t in tags_list:
            if t and str(t).strip():
                t_str = str(t).strip()
                if t_str not in all_terms:
                    all_terms.append(t_str)
    if not all_terms:
        return None, None, []

    escaped_terms = [re.escape(term) for term in all_terms]
    combined_raw = r'(' + '|'.join(escaped_terms) + r')'
    try:
        regex = re.compile(combined_raw, flags=re.IGNORECASE)
    except Exception:
        regex = re.compile(re.escape(all_terms[0]), flags=re.IGNORECASE)

    reg_flt = {"$or": [{"file_name": regex}, {"caption": regex}]} if USE_CAPTION_FILTER else {"file_name": regex}
    return regex, reg_flt, all_terms


async def get_actor_search_results(actor_name, tags_list, max_results, offset=0, collection_type="all"):
    """Syncs the name with all customized tags so wildcards never crash."""
    _, reg_flt, _ = build_actor_search_filter(actor_name, tags_list)
    if not reg_flt:
        return [], ""

    if collection_type == "all" and _master_col() is not None:
        # 🌟 All = Master catalog (user rename) — sab search paths par yahi rule.
        collection_type = "master"

    results = []
    cols = [primary, cloud, archive] if collection_type == "all" else [COLLECTIONS.get(collection_type, primary)]
    
    for col in cols:
        cursor = col.find(reg_flt, FILE_PROJECTION).sort('_id', -1)
        cursor.skip(offset).limit(max_results)
        docs = await cursor.to_list(length=max_results)
        if docs:
            for doc in docs:
                doc["file_id"] = doc["_id"]
                doc["source_col"] = col.name.lower()
            results.extend(docs)
            if len(results) >= max_results:
                results = results[:max_results]
                break

    has_more = len(results) == max_results
    next_offset = offset + max_results if has_more else ""
    return results, next_offset

# ─────────────────────────────────────────────────────────
# 🗑️ ACTOR PROFILE & GALLERY ELEMENT PURGE PIPELINE (NEW UPGRADE)
# ─────────────────────────────────────────────────────────
async def delete_actor_profile(actor_id):
    """Deletes an actor's full profile from the database."""
    try:
        res = await actors.delete_one({"_id": ObjectId(actor_id)})
        return bool(res.deleted_count)
    except Exception as e:
        logger.error(f"delete_actor_profile error: {e}")
        return False

async def delete_gallery_image_by_index(actor_id, index: int):
    """Remove exactly one gallery position and atomically change its URL revision.

    Duplicate Telegram IDs must stay distinct. Compare the observed array when
    writing so a concurrent upload/delete cannot silently remove the wrong item.
    """
    try:
        oid = ObjectId(actor_id)
        doc = await actors.find_one({"_id": oid}, {"gallery": 1})
        gallery = (doc or {}).get("gallery")
        if not isinstance(gallery, list) or index < 0 or index >= len(gallery):
            return False
        remaining = gallery[:index] + gallery[index + 1:]
        res = await actors.update_one(
            {"_id": oid, "gallery": gallery},
            {"$set": {"gallery": remaining, "gallery_updated_at": int(time.time()),
                      "gallery_revision": uuid.uuid4().hex}},
        )
        return bool(res.matched_count)
    except Exception as e:
        logger.error(f"delete_gallery_image error: {e}")
        return False
