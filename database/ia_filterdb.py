import logging
import hashlib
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
from bson import BSON
from pymongo import AsyncMongoClient, DeleteOne, InsertOne, ReturnDocument
from pymongo.errors import DuplicateKeyError, BulkWriteError
from pyrogram.file_id import FileId
from pyrogram.errors import FloodWait
from info import DATABASE_URL, DATABASE_NAME, USE_CAPTION_FILTER, DELETE_CHANNEL
from utils import temp
from media_probe import should_probe_media

logger = logging.getLogger(__name__)

client = AsyncMongoClient(
    DATABASE_URL,
    maxPoolSize=15,
    minPoolSize=2,
    maxIdleTimeMS=300000,
    waitQueueTimeoutMS=10000,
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
master  = db["Master"]
actors  = db["Actors"]
posts   = db["Posts"]
groups  = db["QualityGroups"]
group_seq = db["QualityGroupSeq"]
group_search_cursors = db["GroupSearchCursors"]
recycle_bin = db["RecycleBin"]

COLLECTIONS = {
    "primary": primary,
    "cloud":   cloud,
    "archive": archive,
    "master":  master,
    "actors":  actors,
}

FILE_COLLECTIONS = {k: v for k, v in COLLECTIONS.items() if k != "actors"}


def _master_col():
    return FILE_COLLECTIONS.get("master")


def source_file_collections():
    return {k: v for k, v in FILE_COLLECTIONS.items() if k != "master"}


def _master_cols_for_groups():
    mcol = _master_col()
    if mcol is not None:
        return [mcol]
    return [primary, cloud, archive]


async def _insert_missing_into_master(docs, tag="primary"):
    mcol = _master_col()
    if mcol is None:
        return 0
    docs = [d for d in docs if d and d.get("_id") is not None]
    docs = [d for d in docs if not d.get("master_hidden")]
    if not docs:
        return 0
    tag = str(tag or "primary")
    try:
        existing = {
            d["_id"] async for d in mcol.find({"_id": {"$in": [d["_id"] for d in docs]}}, {"_id": 1})
        }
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
            return int((bwe.details or {}).get("nInserted") or 0)
    except Exception:
        logger.warning("Master mirror write failed (source copies are safe)", exc_info=True)
        return 0


async def prune_master_orphans(ids, *, strict=False):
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
                if strict:
                    raise
                return removed
        gone = [fid for fid in chunk if fid not in still_live]
        if gone:
            try:
                res = await mcol.delete_many({"_id": {"$in": gone}})
                removed += int(res.deleted_count or 0)
            except Exception:
                logger.warning("Master orphan prune failed", exc_info=True)
                if strict:
                    raise
    return removed

async def _pull_master_tags(ids, tag, *, strict=False):
    mcol = _master_col()
    if mcol is None or not ids or not tag:
        return
    try:
        await mcol.update_many({"_id": {"$in": [i for i in ids if i]}}, {"$pull": {"sources": tag}})
    except Exception:
        logger.warning("Master sources pull failed", exc_info=True)
        if strict:
            raise


_stats_cache = None
_stats_cache_time = 0
STATS_CACHE_TTL = 60

async def ensure_indexes():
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

    try:
        await actors.create_index([("name", "text")], name="actors_name_text", default_language="none")
        logger.info("✅ Actor Profile System Indexes OK")
    except Exception as e:
        if "already exists" not in str(e) and "IndexKeySpecsConflict" not in str(e) and "IndexOptionsConflict" not in str(e):
            logger.warning(f"Actor Index warning: {e}")

    for _old in ("groups_members_idx", "groups_name_idx"):
        try:
            await db["Groups"].drop_index(_old)
        except Exception:
            pass
    try:
        await groups.create_index("file_ids", name="qg_file_ids_idx")
        await groups.create_index("auto_keys", name="qg_autokeys_idx")
        await groups.create_index("name", name="qg_name_idx")
        await groups.create_index([("name", "text"), ("files.name", "text")], name="qg_text_idx", default_language="none")
    except Exception as e:
        if "already exists" not in str(e) and "IndexKeySpecsConflict" not in str(e) and "IndexOptionsConflict" not in str(e):
            logger.warning(f"QualityGroups Index warning: {e}")

    try:
        # The dashboard lists saved groups newest first, with _id as a stable
        # tie-breaker. Keep that common listing off a full collection sort.
        await groups.create_index([("updated_at", -1), ("_id", -1)], name="qg_recent_idx")
    except Exception as e:
        if "already exists" not in str(e) and "IndexKeySpecsConflict" not in str(e) and "IndexOptionsConflict" not in str(e):
            logger.warning(f"QualityGroups recent index warning: {e}")

    try:
        await group_search_cursors.create_index("expires_at", expireAfterSeconds=0,
                                                name="group_search_cursor_ttl")
    except Exception as e:
        logger.warning(f"Group search cursor TTL index warning: {e}")

    try:
        await recycle_bin.create_index([("source_col", 1), ("file_id", 1)],
                                       unique=True, name="recycle_file_idx")
        await recycle_bin.create_index([("deleted_at", -1)], name="recycle_deleted_idx")
    except Exception as e:
        if "already exists" not in str(e) and "IndexKeySpecsConflict" not in str(e):
            logger.warning(f"Recycle Bin Index warning: {e}")

    try:
        await posts.create_index([("title", "text"), ("tags", "text")], name="posts_search_idx")
        logger.info("✅ Posts CMS Search Indexes OK")
    except Exception as e:
        if "already exists" not in str(e) and "IndexKeySpecsConflict" not in str(e):
            logger.warning(f"Posts Index warning: {e}")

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


async def get_directory_counts():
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


async def get_post_category_counts():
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

META_SCHEMA_VERSION = 2

def build_media_meta(media, probed=None):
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
    return getattr(msg, msg.media.value, None) if getattr(msg, "media", None) else None

_DOC_MIME_TYPE_MAP = (
    ("video/", "video"),
    ("audio/", "audio"),
)

def media_true_type(media):
    obj_type = type(media).__name__.lower()
    if obj_type != "document":
        return obj_type
    mime = (getattr(media, "mime_type", None) or "").lower()
    for prefix, real in _DOC_MIME_TYPE_MAP:
        if mime.startswith(prefix):
            return real
    return obj_type

RESOLUTION_FAILURE_FIELD = "_resolution_probe_failure"


def build_meta_migration_query():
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

async def apply_media_meta_update(col, file_id, media, current_type=None, probed=None, *, extra_meta=None,
                                  clear_resolution_failure=False):
    meta = build_media_meta(media, probed)
    set_payload = {f"meta.{k}": v for k, v in meta.items()}
    if extra_meta:
        set_payload.update({f"meta.{k}": v for k, v in extra_meta.items()})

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

    unset_fields = ["meta.err"]
    if clear_resolution_failure:
        unset_fields.append(RESOLUTION_FAILURE_FIELD)
    await col.update_one(
        {"_id": file_id},
        {"$set": set_payload, "$unset": {key: "" for key in unset_fields}},
    )
    await propagate_file_fields(file_id, set_fields=set_payload,
                                unset_fields=unset_fields, skip_collections=[col])
    return meta


def _prepare_file_fields(media, probed=None):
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


async def save_files_batch(medias, collection_type="primary"):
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


_MASTER_SYNC_STATE = {"running": False}

def is_master_sync_running():
    return bool(_MASTER_SYNC_STATE.get("running"))


async def sync_master_collection(batch_size=500):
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
                        await asyncio.sleep(0)
                if buf:
                    mirrored = await _insert_missing_into_master(buf, tag=name)
                    stats["copied"] += mirrored
                    stats["existing"] += len(buf) - mirrored
            except Exception as e:
                logger.error(f"Master sync failed while scanning {name}: {e}")
                stats["errors"] += 1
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
    mcol = _master_col()
    if mcol is None:
        return False
    try:
        if await mcol.estimated_document_count():
            return bool(await mcol.count_documents({"sources": {"$exists": False}}, limit=1))
        counts = await asyncio.gather(
            *(col.estimated_document_count() for col in source_file_collections().values())
        )
        return any(counts)
    except Exception:
        return False


async def propagate_file_fields(file_id, set_fields=None, unset_fields=None,
                                guard=None, skip_collections=(), strict=False):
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
            if strict:
                raise


async def propagate_file_edit(file_id, *, name=None, caption=None,
                              quality=None, clear_quality=False):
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

FILE_PROJECTION = {"_id": 1, "file_name": 1, "file_size": 1, "file_type": 1,
                   "file_ref": 1, "caption": 1, "thumb_url": 1, "thumb_revision": 1, "duration": 1,
                   "duration_seconds": 1, "meta": 1, "quality_override": 1, "group_id": 1, "group_auto_excluded": 1}
FILE_PROJECTION_SCORED = {**FILE_PROJECTION, "score": {"$meta": "textScore"}}

_FILENAME_RES_RE = re.compile(r"(?<![A-Za-z0-9])(\d{3,4})[x×](\d{3,4})(?![A-Za-z0-9])", re.IGNORECASE)
_FILENAME_QUALITY_RE = re.compile(r"(?<![A-Za-z0-9])((?:240|360|480|540|576|720|1080|1440|2160|4320)\s*p|[48]k|uhd)(?![A-Za-z0-9])", re.IGNORECASE)
_RES_MIN_W, _RES_MAX_W = 320, 7680
_RES_MIN_H, _RES_MAX_H = 200, 4320

def get_resolution_text(width, height, file_name=""):
    try:
        w = int(width or 0)
        h = int(height or 0)
    except (TypeError, ValueError, OverflowError):
        w = h = 0

    if w > 0 and h > 0:
        return f"{w}×{h}"

    if file_name:
        m = _FILENAME_RES_RE.search(str(file_name))
        if m:
            fw, fh = int(m.group(1)), int(m.group(2))
            if _RES_MIN_W <= fw <= _RES_MAX_W and _RES_MIN_H <= fh <= _RES_MAX_H:
                return f"{fw}×{fh}"
        m = _FILENAME_QUALITY_RE.search(str(file_name))
        if m:
            value = re.sub(r"\s+", "", m.group(1)).lower()
            return value.upper() if value.endswith("k") or value == "uhd" else value
    return ""

def doc_resolution_text(doc):
    meta = doc.get("meta") or {}
    return get_resolution_text(meta.get("w", 0), meta.get("h", 0), doc.get("file_name", ""))

def _strict_text_query(raw_query: str) -> str:
    clean = (raw_query or "").replace('"', '').replace("'", "").strip()
    words = clean.split()
    return " ".join(f'"{w}"' for w in words)

def build_query_filter(raw_query: str, regex, lang=None):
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
    if exclude_grouped:
        return {"$and": [flt, {"group_id": {"$exists": False}}]}
    if grouped_only:
        return {"$and": [flt, {"group_id": {"$exists": True}}]}
    return flt


def _tag_docs(docs, col_name: str):
    for doc in docs:
        doc["file_id"] = doc["_id"]
        doc["source_col"] = col_name
    return docs

async def _search(col, raw_query: str, regex, offset: int, limit: int, lang=None, bypass_count=False, exclude_grouped=False, grouped_only=False, cached_total=None):
    flt, is_text = build_query_filter(raw_query, regex, lang)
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
        if offset and await col.find(flt, {"_id": 1}).limit(1).to_list(length=1):
            return [], 0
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

async def get_search_results(query, max_results, offset=0, lang=None, collection_type="primary", bypass_count=False, cached_counts=None, counts_out=None, exclude_grouped=False, grouped_only=False):
    if collection_type == "all" and _master_col() is not None:
        collection_type = "master"
    if not query: return [], "", 0, collection_type
    raw_query  = str(query).strip()
    regex      = _build_regex(raw_query)

    flt, is_text = build_query_filter(raw_query, regex, lang)
    if not flt:
        return [], "", 0, collection_type
    if collection_type == "all":
        flt, is_text = await group_tag_search_flt(raw_query, regex, flt, is_text)
    flt = _apply_group_filter(flt, exclude_grouped, grouped_only)

    results, total, actual_src = [], 0, collection_type

    if collection_type == "all" and bypass_count:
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

        if cached_counts and all(k in cached_counts for k in ("primary", "cloud", "archive")):
            cnt_p, cnt_c, cnt_a = cached_counts["primary"], cached_counts["cloud"], cached_counts["archive"]
        else:
            cnt_p, cnt_c, cnt_a = await asyncio.gather(
                get_count(primary, flt, bypass_count),
                get_count(cloud, flt, bypass_count),
                get_count(archive, flt, bypass_count)
            )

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
        cached_total = (cached_counts or {}).get(collection_type)
        results, total = await _search(col, raw_query, regex, offset, max_results, lang, bypass_count=bypass_count,
                                       exclude_grouped=exclude_grouped, grouped_only=grouped_only,
                                       cached_total=cached_total)
        actual_src = "All" if collection_type == "master" else collection_type.capitalize()
        if not results: total = 0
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


_SPELL_CANDIDATES_PER_COLLECTION = 50
_SPELL_MAX_VERIFICATIONS = 12
_SPELL_MAX_TIME_MS = 1200
_SPELL_LOOKUP_GATES = weakref.WeakKeyDictionary()


def _spell_words(text, max_words):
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
        if best < 0.65:
            return 0.0
        scores.append(best)
    score = sum(scores) / len(scores)
    return score if score >= 0.72 else 0.0


def _spell_fragments(words):
    fragments = []
    for word in sorted((w for w in words if len(w) >= 4), key=len, reverse=True)[:3]:
        for start in (0, (len(word) - 3) // 2, len(word) - 3):
            fragment = word[start:start + 3]
            if fragment not in fragments:
                fragments.append(fragment)
    return fragments


async def get_db_spell_suggestions(query, limit=5, collection_type="all"):
    if collection_type == "all" and _master_col() is not None:
        collection_type = "master"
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


async def get_recent_files(max_results, offset=0, collection_type="all"):
    if collection_type == "all" and _master_col() is not None:
        collection_type = "master"
    proj = {**FILE_PROJECTION, "added_on": 1}

    if collection_type == "all":
        take = offset + max_results + 1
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


async def _send_permanent_delete_backup(doc):
    """Best-effort channel copy after the selected record was permanently removed."""
    if not DELETE_CHANNEL:
        return
    if not getattr(temp, "BOT", None):
        logger.warning("Delete channel copy skipped for %s: Telegram is unavailable", doc.get('_id'))
        return
    file_ref = doc.get("file_ref")
    if not file_ref:
        logger.warning("Delete channel copy skipped for %s: no Telegram file reference", doc.get('_id'))
        return
    caption = doc.get("caption") or doc.get("file_name") or ""
    for attempt in range(2):
        try:
            await temp.BOT.send_cached_media(chat_id=DELETE_CHANNEL, file_id=file_ref, caption=caption)
            return
        except FloodWait as e:
            if attempt == 0:
                await asyncio.sleep(e.value)
            else:
                logger.warning("Delete channel copy failed for %s: Telegram flood wait", doc.get('_id'))
        except Exception as e:
            logger.warning(f"Delete channel copy failed for {doc.get('_id')}: {e}")
            return


async def _move_to_recycle(source_col, docs, deleted_by=None, group_snapshot=None,
                           group_snapshots=None):
    """Save new bin entries without ever overwriting an earlier deleted version."""
    if not docs:
        return []
    now = int(time.time())
    payloads = []
    for original in docs:
        fid = original.get("_id")
        if fid is None:
            continue
        payloads.append({
            "_id": ObjectId(),
            "source_col": source_col,
            "file_id": str(fid),
            "file_name": str(original.get("file_name") or ""),
            "deleted_at": now,
            "deleted_by": deleted_by,
            "original": original,
            "group_snapshot": (group_snapshots or {}).get(str(fid), group_snapshot),
        })
    if not payloads:
        return []
    try:
        await recycle_bin.insert_many(payloads, ordered=False)
        return [p["original"]["_id"] for p in payloads]
    except Exception as e:
        # An unordered batch may have partly succeeded, including on timeout.
        # Only delete source records whose uniquely assigned bin entry exists.
        logger.warning("Recycle Bin batch write incomplete for %s (%s)", source_col, type(e).__name__)
        try:
            stored = {doc["_id"] async for doc in recycle_bin.find(
                {"_id": {"$in": [p["_id"] for p in payloads]}}, {"_id": 1})}
            return [p["original"]["_id"] for p in payloads if p["_id"] in stored]
        except Exception:
            logger.exception("Could not verify Recycle Bin batch; no source files will be removed")
            return []


async def _recycle_and_delete(source_col, col, flt, *,
                              deleted_by=None, batch_size=200, collect_ids=None, expected=None,
                              cleanup_results=None):
    deleted = failed = 0
    batch = []
    seen = set()

    async def flush():
        nonlocal batch, deleted, failed
        if not batch:
            return
        try:
            snapshots = {}
            batch_ids = {str(doc['_id']) for doc in batch if doc.get('_id') is not None}
            async for group in groups.find({'file_ids': {'$in': list(batch_ids)}}):
                for fid in group.get('file_ids') or []:
                    if str(fid) in batch_ids:
                        snapshots.setdefault(str(fid), group)
            ids = await _move_to_recycle(source_col, batch, deleted_by, group_snapshots=snapshots)
            failed += len(batch) - len(ids)
            if ids:
                try:
                    originals = {doc['_id']: doc for doc in batch}
                    operations = [DeleteOne({'_id': fid, '$expr': {'$eq': ['$$ROOT', {'$literal': originals[fid]}]}})
                                  for fid in ids]
                    res = await col.bulk_write(operations, ordered=False)
                except Exception:
                    # An unordered write may have partially succeeded; reconcile all
                    # candidates against live copies when the outcome is unknown.
                    if collect_ids is not None:
                        collect_ids.extend(ids)
                    if cleanup_results is not None:
                        cleanup_results.extend((source_col, fid) for fid in ids)
                    failed += len(ids)
                    logger.warning("Source deletion incomplete for %s; check bin and library", source_col, exc_info=True)
                else:
                    deleted += res.deleted_count
                    failed += len(ids) - res.deleted_count
                    try:
                        remaining = {d['_id'] async for d in col.find({'_id': {'$in': ids}}, {'_id': 1})}
                        gone = [fid for fid in ids if fid not in remaining]
                    except Exception:
                        # Preserve reconciliation after an uncertain read, too,
                        # but do not remove source tags without verification.
                        gone = None
                        failed += 1
                        logger.warning("Could not verify source deletions for %s", source_col, exc_info=True)
                    reconcile = ids if gone is None else gone
                    if collect_ids is not None:
                        collect_ids.extend(reconcile)
                    if cleanup_results is not None:
                        cleanup_results.extend((source_col, fid) for fid in reconcile)
                    try:
                        await _pull_master_tags(gone or [], source_col, strict=True)
                    except Exception:
                        failed += 1
                        logger.warning("Master source tag cleanup failed for %s", source_col, exc_info=True)
        except Exception:
            failed += len(batch)
            logger.warning("Could not prepare delete batch for %s", source_col, exc_info=True)
        finally:
            batch = []

    try:
        async for doc in col.find(flt):
            if expected is not None:
                fid = doc.get('_id')
                seen.add(fid)
                if fid not in expected or doc != expected[fid]:
                    failed += 1
                    continue
            batch.append(doc)
            if len(batch) >= batch_size:
                await flush()
        await flush()
    except Exception:
        failed += len(batch) + 1  # a read error can leave an unknown number unprocessed
        logger.warning("Could not finish reading %s for deletion", source_col, exc_info=True)
    if expected is not None:
        failed += len(set(expected) - seen)
    return deleted, failed


async def preview_source_delete(query, collection_type, *, max_records=5000, max_bytes=8 * 1024 * 1024):
    """Capture bounded, exact source records matching a literal name or search tag."""
    if collection_type not in ('primary', 'cloud', 'archive', 'all'):
        raise ValueError('Invalid source collection.')
    query = str(query or '').strip()
    regex = _build_regex(query)
    if not regex or query == '*':
        raise ValueError('Enter a more specific search term.')
    flt = {'$or': [{'file_name': regex}, {'caption': regex}]}
    captured, count, size = {}, 0, 0
    for name, col in source_file_collections().items():
        if collection_type != 'all' and name != collection_type:
            continue
        docs = []
        async for doc in col.find(flt):
            count += 1
            size += len(BSON.encode(doc))
            if count > max_records or size > max_bytes:
                raise ValueError('Too many matches to preview safely. Use a more specific search term.')
            docs.append(doc)
        if docs:
            captured[name] = docs
    return captured


async def execute_source_delete_preview(snapshot, deleted_by=None, *, cleanup_results=None):
    """Recycle only unchanged source records captured in a confirmed preview."""
    deleted = failed = 0
    collected = []
    for name, docs in snapshot.items():
        col = source_file_collections().get(name)
        if col is None:
            failed += len(docs)
            continue
        for start in range(0, len(docs), 200):
            batch = docs[start:start + 200]
            expected = {doc['_id']: doc for doc in batch}
            moved, skipped = await _recycle_and_delete(
                name, col, {'_id': {'$in': list(expected)}},
                deleted_by=deleted_by, collect_ids=collected, expected=expected,
                cleanup_results=cleanup_results)
            deleted += moved
            failed += skipped
    try:
        await prune_master_orphans(collected, strict=True)
    except Exception:
        logger.exception('Master cleanup failed after confirmed delete')
        failed += 1
    return deleted, failed


async def delete_files(query, collection_type="all", deleted_by=None, *, detailed=False, cleanup_results=None):
    deleted = failed = 0
    try:
        if collection_type == "master":
            return await hide_matching_files(query, deleted_by=deleted_by, detailed=detailed, cleanup_results=cleanup_results)

        cols = [(name, col) for name, col in source_file_collections().items()
                if collection_type == "all" or name == collection_type]
        collected = []
        if query == "*":
            flt = {}
        else:
            regex = _build_regex(str(query))
            if not regex:
                return (0, 0) if detailed else 0
            flt = {"file_name": regex}
        for name, col in cols:
            moved, skipped = await _recycle_and_delete(name, col, flt,
                                                       deleted_by=deleted_by, collect_ids=collected,
                                                       cleanup_results=cleanup_results)
            deleted += moved
            failed += skipped
        await prune_master_orphans(collected, strict=True)
    except Exception as e:
        logger.error("delete_files error: %s", e)
        failed += 1
    return (deleted, failed) if detailed else deleted


async def hide_from_master(file_id, deleted_by=None, *, expected_doc=None):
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
        if expected_doc is not None and original != expected_doc:
            return False
        if not original:
            return False
        group_snapshot = await groups.find_one({"file_ids": file_id})
        saved = await _move_to_recycle("master", [original], deleted_by,
                                       group_snapshot=group_snapshot)
        if not saved:
            return False
        await propagate_file_fields(file_id, set_fields={"master_hidden": True},
                                    skip_collections=["master"], strict=True)
        if mcol is not None and master_doc is not None:
            result = await mcol.delete_one({"_id": file_id, "$expr": {"$eq": ["$$ROOT", {"$literal": master_doc}]}})
            if not result.deleted_count:
                return False
        return True
    except Exception as e:
        logger.error(f"hide_from_master error: {e}")
        return False


async def hide_matching_files(query, deleted_by=None, *, detailed=False, cleanup_results=None):
    ids = []
    try:
        if query == "*":
            flt = {}
        else:
            regex = _build_regex(str(query))
            if not regex:
                return (0, 0) if detailed else 0
            flt = {"file_name": regex}
        for col in source_file_collections().values():
            async for doc in col.find(flt, {"_id": 1}):
                ids.append(doc["_id"])
    except Exception as e:
        logger.error(f"hide_matching_files lookup error: {e}")
        return (0, 1) if detailed else 0
    hidden = failed = 0
    for fid in dict.fromkeys(ids):
        if await hide_from_master(fid, deleted_by=deleted_by):
            hidden += 1
            if cleanup_results is not None:
                cleanup_results.append(('master', fid))
        else:
            failed += 1
    return (hidden, failed) if detailed else hidden


async def delete_single_file(file_id, collection_type="primary", deleted_by=None, *, expected_doc=None):
    try:
        if collection_type == "master":
            # An absent copy is not a failure, but failure to recycle an existing
            # copy must not be reported as a successful all-collection delete.
            names = [name for name, col in source_file_collections().items()
                     if await col.find_one({"_id": file_id}, {"_id": 1})]
            deleted_any = False
            failed = False
            for name in names:
                if await delete_single_file(file_id, name, deleted_by=deleted_by):
                    deleted_any = True
                else:
                    failed = True
            if failed:
                logger.warning("All-collection delete incomplete for %s; a copy remains", file_id)
                return False
            mcol = _master_col()
            if mcol is not None and not names:
                # Even a master-only orphan must enter the bin before removal.
                return await hide_from_master(file_id, deleted_by=deleted_by)
            if mcol is not None:
                # The per-copy orphan prune is best effort; verify the source
                # state and finish removing the derived master record here.
                for col in source_file_collections().values():
                    if await col.find_one({"_id": file_id}, {"_id": 1}):
                        return False
                await mcol.delete_one({"_id": file_id})
            return deleted_any

        col = COLLECTIONS.get(collection_type)
        if col is None:
            return False
        doc = await col.find_one({"_id": file_id})
        if not doc or (expected_doc is not None and doc != expected_doc):
            return False
        if collection_type in FILE_COLLECTIONS:
            group_snapshot = await groups.find_one({"file_ids": file_id})
            ids = await _move_to_recycle(collection_type, [doc], deleted_by,
                                         group_snapshot=group_snapshot)
            if not ids:
                return False
        res = await col.delete_one({"_id": file_id, "$expr": {"$eq": ["$$ROOT", {"$literal": doc}]}})
        if res.deleted_count and collection_type in source_file_collections():
            await _pull_master_tags([file_id], collection_type, strict=True)
            await prune_master_orphans([file_id], strict=True)
        return bool(res.deleted_count)
    except Exception as e:
        logger.error(f"delete_single_file error: {e}")
        return False


async def permanently_delete_source_file(file_id, collection_type):
    """Remove only an active source record, leaving existing bin entries untouched."""
    try:
        col = source_file_collections().get(collection_type)
        if col is None:
            return False
        doc = await col.find_one({'_id': file_id})
        if not doc:
            return False
        result = await col.delete_one({'_id': file_id, '$expr': {'$eq': ['$$ROOT', {'$literal': doc}]}})
        if not result.deleted_count:
            return False
        # Reconcile the catalogue before a potentially slow Telegram request.
        # Even if that cleanup fails, the selected source record is already gone.
        try:
            await _pull_master_tags([file_id], collection_type, strict=True)
            await prune_master_orphans([file_id], strict=True)
        finally:
            try:
                await _send_permanent_delete_backup(doc)
            except Exception:
                logger.warning('Delete channel copy failed after permanent source delete', exc_info=True)
        return True
    except Exception:
        logger.exception('Permanent source delete or cleanup failed for %s (%s)', file_id, collection_type)
        return False


async def list_recycle_files(query="", offset=0, limit=24, collection="all"):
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
    except Exception:
        logger.exception("list_recycle_files error")
        raise


async def recycle_file_count():
    try:
        return await recycle_bin.count_documents({})
    except Exception:
        logger.exception("recycle_file_count error")
        raise


async def _restore_group_membership(snapshot, original, fid):
    # A numeric group ID may have been reused while the file was in the bin.
    # Rejoin only the exact saved group instance, never a group guessed from group_id.
    fid = str(fid)
    owner = await groups.find_one({"file_ids": fid}, {"_id": 1})
    if owner:
        await propagate_file_fields(fid, set_fields={"group_id": str(owner["_id"])}, strict=True)
        return

    async def leave_ungrouped():
        await propagate_file_fields(fid, unset_fields=["group_id"], strict=True)

    if not snapshot or not snapshot.get("instance_id"):
        await leave_ungrouped()
        return
    gid, token = snapshot.get("_id"), snapshot["instance_id"]
    if gid in (None, "") or fid not in (snapshot.get("file_ids") or []):
        await leave_ungrouped()
        return

    existing = await groups.find_one({"_id": gid})
    if existing:
        if existing.get("instance_id") != token or fid in (existing.get("excluded") or []):
            await leave_ungrouped()
            return
        add = {"file_ids": fid}
        if not any(item.get("id") == fid for item in (existing.get("files") or []) if isinstance(item, dict)):
            add["files"] = {"id": fid, "name": str(original.get("file_name") or "")}
        result = await groups.update_one({"_id": gid, "instance_id": token, "excluded": {"$ne": fid}},
                                         {"$addToSet": add})
        if result.matched_count:
            await propagate_file_fields(fid, set_fields={"group_id": str(gid)}, unset_fields=["group_auto_excluded"], strict=True)
        else:
            await leave_ungrouped()
        return

    live = {fid}
    for member in snapshot.get("file_ids") or []:
        if str(member) == fid:
            continue
        if await groups.find_one({"file_ids": member}, {"_id": 1}):
            continue
        copies = [doc for col in source_file_collections().values()
                  if (doc := await col.find_one({"_id": member}, {"group_auto_excluded": 1}))]
        if copies and not any(doc.get("group_auto_excluded") for doc in copies):
            live.add(str(member))
    if len(live) < 2:
        await leave_ungrouped()
        return

    rebuilt = dict(snapshot)
    rebuilt["file_ids"] = [str(m) for m in (snapshot.get("file_ids") or []) if str(m) in live]
    rebuilt["files"] = [f for f in (snapshot.get("files") or [])
                        if isinstance(f, dict) and str(f.get("id")) in live]
    if not any(str(f.get("id")) == fid for f in rebuilt["files"]):
        rebuilt["files"].append({"id": fid, "name": str(original.get("file_name") or "")})
    if rebuilt.get("episode_order"):
        rebuilt["episode_order"] = [str(x) for x in rebuilt["episode_order"] if str(x) in live]
    if rebuilt.get("episode_labels"):
        rebuilt["episode_labels"] = [x for x in rebuilt["episode_labels"] if str(x.get("id")) in live]
    if str(rebuilt.get("thumb_fid") or "") not in live:
        rebuilt["thumb_fid"] = ""
        rebuilt["thumb_col"] = ""

    try:
        await groups.insert_one(rebuilt)
    except DuplicateKeyError:
        await leave_ungrouped()
        return
    for member in live:
        await propagate_file_fields(member, set_fields={"group_id": str(gid)}, unset_fields=["group_auto_excluded"], strict=True)


async def get_recycle_original(recycle_id):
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


def _preserve_admin_thumb(restored, current):
    """Keep the active admin artwork when replacing an older recycle snapshot.

    Older web uploads already carry thumb_source=web; is_thumb_permanent alone
    cannot identify admin artwork because automatic repair also sets it.
    """
    if not current or not (current.get("thumb_admin_set") is True or current.get("thumb_source") == "web"):
        return
    thumb = current.get("thumb_url")
    if not isinstance(thumb, str) or not thumb or thumb == "NO_THUMB":
        return
    for field in ("thumb_url", "thumb_revision", "thumb_source", "is_thumb_permanent", "thumb_admin_set"):
        if field in current:
            restored[field] = current[field]
        else:
            restored.pop(field, None)
    restored.update(thumb_source="web", is_thumb_permanent=True, thumb_admin_set=True)


def _restore_revision(doc):
    """Opaque fingerprint for detecting a live record changed after confirmation."""
    return hashlib.sha256(BSON.encode(doc)).hexdigest()


def _restore_conflict(source_col, current):
    return {"ok": False, "conflict": True, "collection": source_col,
            "current_name": str(current.get("file_name") or "Untitled file"),
            "revision": _restore_revision(current),
            "error": "This file already exists in the original collection."}


async def _replace_if_unchanged(col, current, replacement):
    # MongoDB checks the whole document and replaces it atomically. Never
    # overwrite a newer admin edit/index operation made after the confirmation.
    result = await col.replace_one(
        {"_id": current["_id"], "$expr": {"$eq": ["$$ROOT", {"$literal": current}]}},
        replacement)
    return bool(result.matched_count)


async def _restore_source_mirror(restored, source_col, *, replace=False):
    mcol = _master_col()
    if mcol is None or restored.get("master_hidden"):
        return
    fid = restored["_id"]
    current = await mcol.find_one({"_id": fid})
    if current:
        if replace:
            mirror = dict(restored)
            mirror["sources"] = list(dict.fromkeys((current.get("sources") or []) + [source_col]))
            if not await _replace_if_unchanged(mcol, current, mirror):
                raise RuntimeError("Master changed while restoring")
        else:
            result = await mcol.update_one({"_id": fid}, {"$addToSet": {"sources": source_col}})
            if not result.matched_count:
                raise RuntimeError("Master changed while restoring")
    else:
        await mcol.insert_one({**restored, "sources": [source_col]})


# A short-lived bin-entry claim prevents concurrent restore/purge decisions from
# both acting on the same saved version. The lease recovers after process death.
_RESTORE_LEASE_SECONDS = 1800


def _unclaimed_bin_filter(rid):
    return {"_id": rid, "$or": [{"restore_lock": {"$exists": False}},
                                {"restore_lock.expires": {"$lt": time.time()}}]}


async def restore_recycle_file(recycle_id, *, replace=False, revision=None):
    try:
        rid = ObjectId(str(recycle_id))
    except Exception:
        return {"ok": False, "error": "Invalid Recycle Bin ID."}
    claim = uuid.uuid4().hex
    acquired = False
    try:
        item = await recycle_bin.find_one_and_update(
            _unclaimed_bin_filter(rid),
            {"$set": {"restore_lock": {"token": claim, "expires": time.time() + _RESTORE_LEASE_SECONDS}}},
            return_document=ReturnDocument.AFTER)
        if not item:
            return {"ok": False, "changed": True,
                    "error": "This item is unavailable or another restore is in progress. Please refresh."}
        acquired = True
        return await _restore_claimed_item(item, claim, replace=replace, revision=revision)
    except Exception as e:
        logger.error("restore_recycle_file error: %s", e)
        return {"ok": False, "error": "Could not complete restore. Check the library and Recycle Bin before retrying."}
    finally:
        if acquired:
            try:
                await recycle_bin.update_one({"_id": rid, "restore_lock.token": claim}, {"$unset": {"restore_lock": ""}})
            except Exception:
                logger.warning("Could not release recycle restore claim; it will expire", exc_info=True)


async def _restore_journal_mirror(restored, source_col, progress):
    """Complete a replace without overwriting a mirror changed during a retry."""
    mcol = _master_col()
    if mcol is None or restored.get('master_hidden'):
        return
    before, after = progress.get('mirror_before'), progress.get('mirror_after')
    current = await mcol.find_one({'_id': restored['_id']})
    if current == after:
        return
    if current != before:
        raise RuntimeError('Master changed after the restore was confirmed')
    if before is None:
        await mcol.insert_one(after)
    elif not await _replace_if_unchanged(mcol, before, after):
        raise RuntimeError('Master changed while restoring')


def _restore_progress_matches(current, progress):
    if not current or current.get('_restore_pending') != progress.get('token'):
        return False
    actual = dict(current)
    actual.pop('_restore_pending', None)
    expected = dict(progress['restored'])
    # A fresh restore may have updated group metadata in an earlier attempt.
    # Preserve later group/visibility choices rather than mistaking them for
    # a different re-indexed record. All other fields must match exactly.
    if not progress.get('replacing'):
        for field in ('group_id', 'group_auto_excluded', 'master_hidden'):
            actual.pop(field, None)
            expected.pop(field, None)
    return actual == expected


async def _restore_claimed_item(item, claim, *, replace=False, revision=None):
    rid = item["_id"]
    try:
        source_col = str(item.get("source_col") or "")
        original = item.get("original") or {}
        fid = original.get("_id")
        if fid is None:
            return {"ok": False, "error": "The stored file record is incomplete."}
        if source_col not in FILE_COLLECTIONS:
            return {"ok": False, "error": "The original collection is no longer valid."}

        target = FILE_COLLECTIONS[source_col]
        current = await target.find_one({"_id": fid})
        progress = item.get('restore_progress')
        continuing = bool(progress and _restore_progress_matches(current, progress))
        # A saved plan is safe to resume before the source write only if the
        # original confirmed record still matches. No new copy is overwritten.
        prepared = bool(progress and not current and not progress.get('replacing'))
        prepared_replace = bool(progress and progress.get('replacing') and current == progress.get('previous'))
        if not (continuing or prepared or prepared_replace):
            if current and (not replace or revision != _restore_revision(current)):
                return _restore_conflict(source_col, current)
            if replace and not current:
                return {"ok": False, "changed": True,
                        "error": "The existing file changed or was removed. Refresh and try again."}
            progress = None
        if not progress:
            restored = dict(original)
            restored.pop('_restore_pending', None)
            restored["_id"] = fid
            _preserve_admin_thumb(restored, current)
            if source_col == "master":
                restored.pop("master_hidden", None)
                sources = []
                for name, col in source_file_collections().items():
                    if await col.find_one({"_id": fid}, {"_id": 1}):
                        sources.append(name)
                restored["sources"] = sources or list(original.get("sources") or [])
            elif current:
                for field in ("master_hidden", "group_id", "group_auto_excluded"):
                    if field in current:
                        restored[field] = current[field]
                    else:
                        restored.pop(field, None)
            else:
                live_copies = []
                for name, col in source_file_collections().items():
                    if name != source_col:
                        doc = await col.find_one({"_id": fid}, {"master_hidden": 1})
                        if doc:
                            live_copies.append(doc)
                if live_copies:
                    if any(doc.get("master_hidden") for doc in live_copies):
                        restored["master_hidden"] = True
                    else:
                        restored.pop("master_hidden", None)
            progress = {'token': uuid.uuid4().hex, 'restored': restored,
                        'replacing': bool(current), 'previous': current}
            if current and source_col != 'master' and _master_col() is not None and not restored.get('master_hidden'):
                before = await _master_col().find_one({'_id': fid})
                after = dict(restored)
                _preserve_admin_thumb(after, before)
                after['sources'] = list(dict.fromkeys(((before or {}).get('sources') or []) + [source_col]))
                progress.update(mirror_before=before, mirror_after=after)
            saved = await recycle_bin.update_one(
                {'_id': rid, 'restore_lock.token': claim, 'restore_lock.expires': {'$gt': time.time()}},
                {'$set': {'restore_progress': progress}})
            if not saved.matched_count:
                raise RuntimeError('Restore claim expired before preparing the write')
            continuing = False
        restored = dict(progress['restored'])
        if not continuing:
            marked = {**restored, '_restore_pending': progress['token']}
            if progress.get('replacing'):
                if not await _replace_if_unchanged(target, progress['previous'], marked):
                    return {"ok": False, "changed": True,
                            "error": "The existing file changed. Refresh and try again."}
            else:
                try:
                    await target.insert_one(marked)
                except DuplicateKeyError:
                    competing = await target.find_one({"_id": fid})
                    if competing:
                        return _restore_conflict(source_col, competing)
                    raise
        else:
            # Group or visibility may legitimately have changed since insertion.
            restored = dict(current)
            restored.pop('_restore_pending', None)

        claim_doc = await recycle_bin.find_one({'_id': rid, 'restore_lock.token': claim,
                                                'restore_lock.expires': {'$gt': time.time()}}, {'_id': 1})
        if not claim_doc:
            raise RuntimeError('Restore claim expired before finishing')
        if source_col == "master":
            await propagate_file_fields(fid, unset_fields=["master_hidden"],
                                        skip_collections=["master"], strict=True)
        elif progress.get('replacing'):
            await _restore_journal_mirror(restored, source_col, progress)
        else:
            await _restore_source_mirror(restored, source_col, replace=False)
        if not progress.get('replacing') and not (continuing and restored.get('group_auto_excluded')):
            await _restore_group_membership(item.get("group_snapshot"), original, fid)

        # Never finish an operation after the inserted record was independently
        # edited, removed or re-indexed during the restore.
        latest = await target.find_one({'_id': fid})
        if not _restore_progress_matches(latest, progress):
            if latest:
                return _restore_conflict(source_col, latest)
            return {"ok": False, "changed": True, "error": "The restored file changed or was removed. Check the collection."}
        removed = await recycle_bin.delete_one({'_id': rid, 'restore_lock.token': claim,
                                                'restore_lock.expires': {'$gt': time.time()}})
        if not removed.deleted_count:
            raise RuntimeError("Recycle Bin restore claim expired or was removed")
        try:
            await target.update_one({'_id': fid, '_restore_pending': progress['token']},
                                    {'$unset': {'_restore_pending': ''}})
        except Exception:
            logger.warning('Restored file marker cleanup failed; the file is still restored', exc_info=True)
        result = {"ok": True, "collection": source_col}
        if progress.get('replacing'):
            result["replaced"] = True
        return result
    except Exception as e:
        logger.error("restore_recycle_file error: %s", e)
        return {"ok": False, "error": "Could not complete restore. Check the library and Recycle Bin before retrying."}


async def purge_recycle_file(recycle_id, *, send_to_channel=True):
    try:
        rid = ObjectId(str(recycle_id))
    except Exception:
        return False
    try:
        item = await recycle_bin.find_one_and_delete(_unclaimed_bin_filter(rid))
        if not item:
            return False
        progress = item.get('restore_progress') or {}
        col = FILE_COLLECTIONS.get(item.get('source_col'))
        fid = (item.get('original') or {}).get('_id')
        if col is not None and fid is not None and progress.get('token'):
            try:
                await col.update_one({'_id': fid, '_restore_pending': progress['token']},
                                     {'$unset': {'_restore_pending': ''}})
            except Exception:
                logger.warning('Could not clear a purged restore marker', exc_info=True)
        if send_to_channel:
            # Use the deleted bin snapshot, not a possibly re-indexed active copy.
            try:
                await _send_permanent_delete_backup(item.get('original') or {})
            except Exception:
                logger.warning('Delete channel copy failed after permanent bin purge', exc_info=True)
        return True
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

# file_ids is the authoritative ordered list; files stores searchable ID/name snapshots.
GROUP_PROJECTION = {"name": 1, "num": 1, "file_ids": 1, "files": 1, "auto_created": 1, "auto_keys": 1, "excluded": 1,
                    "group_type": 1, "episode_order": 1, "episode_labels": 1,
                    "actors": 1, "caption": 1,
                    "thumb_fid": 1, "thumb_col": 1, "thumb_url": 1, "thumb_revision": 1, "updated_at": 1,
                    "scanned_at": 1}


_GROUP_ID_QUERY = re.compile(r"^(?:\s*#\d+\s*[,;]?\s*)+$")

_GROUP_TAG_CACHE = {}
_GROUP_TAG_CACHE_TTL = 300


def invalidate_group_tag_cache():
    _GROUP_TAG_CACHE.clear()


async def group_tag_gids(raw_query, regex=None, limit=400):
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

        async def direct_tags():
            cur = groups.find({"$or": [{"caption": regex}, {"actors": regex}]}, {"_id": 1})
            return await cur.to_list(length=limit)

        async def actor_tags():
            try:
                acur = actors.find({"$or": [{"name": regex}, {"tags": regex}]}, {"name": 1})
                names = [a.get("name") for a in await acur.to_list(length=200) if a.get("name")]
                if names:
                    ecur = groups.find({"actors": {"$in": names}}, {"_id": 1})
                    return await ecur.to_list(length=limit)
            except Exception as exc:
                logger.debug(f"group_tag_gids actor expansion failed: {exc}")
            return []

        # Independent direct-tag and actor lookups can run together. Preserve
        # direct matches first and keep actor lookup failures non-fatal.
        direct, expanded = await asyncio.gather(direct_tags(), actor_tags(), return_exceptions=True)
        if isinstance(direct, BaseException):
            raise direct
        if isinstance(expanded, BaseException):
            raise expanded
        for d in direct + expanded:
            _add(d)
        return _done(out)
    except Exception as e:
        logger.warning(f"group_tag_gids failed: {e}")
        return _done([])


async def group_tag_or_clause(raw_query, regex=None):
    gids = await group_tag_gids(raw_query, regex)
    return {"group_id": {"$in": gids}} if gids else None


def is_group_id_query(raw_query) -> bool:
    return bool(_GROUP_ID_QUERY.match(str(raw_query or "").strip()))


async def group_tag_search_flt(raw_query, regex, flt, is_text):
    if is_group_id_query(raw_query):
        gids = await group_tag_gids(raw_query, regex)
        return ({"group_id": {"$in": gids}} if gids else {"group_id": {"$in": []}}), False
    clause = await group_tag_or_clause(raw_query, regex)
    if clause and flt:
        return {"$or": [flt, clause]}, False
    return flt, is_text


async def search_groups(query, limit=600):
    raw = str(query or "").strip()
    if not raw:
        return []
    if is_group_id_query(raw):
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
                logger.warning(f"search_groups text search unavailable, using regex: {exc}")
                docs = []
        if not docs and regex:
            docs = await groups.find({"$or": [{"name": regex}, {"files.name": regex},
                                             {"caption": regex}, {"actors": regex}]},
                                     GROUP_PROJECTION).limit(limit).to_list(length=limit)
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
    fid = str(file_id or "")
    gid = str(group_id or "").strip()
    if not fid:
        return None
    try:
        if gid:
            group = await groups.find_one({"_id": gid, "file_ids": fid}, GROUP_PROJECTION)
            if group:
                return group
        return await groups.find_one({"file_ids": fid}, GROUP_PROJECTION)
    except Exception as e:
        logger.warning(f"get_group_for_file error: {e}")
        return None


async def get_files_by_ids(ids):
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
        presence = {}
        wanted = [d["_id"] for d in out]

        async def find_copies(name, col):
            found = []
            try:
                async for hit in col.find({"_id": {"$in": wanted}}, {"_id": 1}):
                    found.append(hit["_id"])
            except Exception:
                logger.warning("file copies lookup failed (%s)", name, exc_info=True)
            return name, found

        # Copy-presence queries are independent; keep their existing failure
        # isolation while avoiding one network round trip per source in series.
        copies = await asyncio.gather(*(find_copies(name, col)
                                        for name, col in source_file_collections().items()))
        for name, found_ids in copies:
            for fid in found_ids:
                presence.setdefault(fid, set()).add(name)
        for d in out:
            copies = set(presence.get(d["_id"], ()))
            copies.add(d.get("source_col") or "primary")
            d["copies"] = sorted(copies)
    return out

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

def build_actor_search_filter(actor_name, tags_list=None):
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


async def delete_actor_profile(actor_id):
    try:
        res = await actors.delete_one({"_id": ObjectId(actor_id)})
        return bool(res.deleted_count)
    except Exception as e:
        logger.error(f"delete_actor_profile error: {e}")
        return False

async def delete_gallery_image_by_index(actor_id, index: int):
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
