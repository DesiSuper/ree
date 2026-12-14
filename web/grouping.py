import re
import unicodedata
from collections import defaultdict

GROUP_TYPES = frozenset(("quality", "series"))
AUTO_GROUP_MIN = 2
AUTO_QUALITY_MAX = 30
AUTO_SERIES_MAX = 500

_RELEASE_WORDS = frozenset("""
144p 240p 360p 480p 540p 576p 720p 1080p 1440p 2160p 4320p 4k 8k uhd hd sd
hdr hdr10 hdr10plus dv sdr 10bit 8bit hevc x264 x265 h264 h265 avc xvid divx
bluray blueray blu ray brrip bdrip bdremux remux webdl webrip web dl hdtv dvdrip dvd
cam hdcam predvd ts tc hdrip dvdscr r5 hindi english eng tamil telugu kannada
malayalam bengali marathi punjabi dual multi audio org original esub esubs sub subs
subtitle subtitles dd dd5 dd51 ddp ac3 aac mp3 flac truehd atmos 2ch 5ch 6ch
imax extended proper repack unrated theatrical directors cut amzn nf netflix dsnp
hmax hotstar prime zee sony mkv mp4 avi mov webm m4v wmv flv mpeg mpg m2ts vob
3gp iso www http https com net org
""".split())
_RESOLUTION = re.compile(r"(?<![A-Za-z0-9])(?:\d{3,4}[x×]\d{3,4}|(?:240|360|480|540|576|720|1080|1440|2160|4320)\s*p|[48]k)(?![A-Za-z0-9])", re.I)


# A separated suffix can be a release label, but can also be a subtitle.
# Preserve explicit years, numbered parts and episode markers instead of
# throwing them away. Exact runtime and episode checks still apply to groups.
_FILE_EXTENSION = re.compile(r"\.(?:mkv|mp4|avi|mov|webm|m4v|wmv|flv|mpeg|mpg|m2ts|vob|3gp)$", re.I)
# A final separator is also valid, including immediately before an extension.
_RELEASE_SEPARATOR = re.compile(
    r"\s*\|\s*|\s+[lL](?=\s|$|\.(?:mkv|mp4|avi|mov|webm|m4v|wmv|flv|mpeg|mpg|m2ts|vob|3gp)\s*$)", re.I)


def _is_release_segment(value, require_resolution=False):
    text = unicodedata.normalize("NFKC", _FILE_EXTENSION.sub("", str(value or ""))).casefold().strip()
    has_resolution = bool(_RESOLUTION.search(text))
    remainder = _RESOLUTION.sub(" ", text)
    words = re.findall(r"[^\W_]+", remainder, flags=re.UNICODE)
    if require_resolution:
        return has_resolution and all(word in _RELEASE_WORDS for word in words)
    if not text or not words and not has_resolution:
        return False
    if len(words) > 5 or len(text) > 80:
        return False
    if re.search(r"(?<!\d)(?:19|20)\d{2}(?!\d)|(?<!\w)\d+(?!\w)", remainder):
        return False
    # Keep episode information in title segments and never discard a range.
    if ambiguous_episode(text) or episode_identity(text):
        return False
    return True


def strip_release_segments(name):
    text = str(name or "")
    split = _RELEASE_SEPARATOR.split(text)
    parts = [part.strip() for part in split if part.strip() and not _FILE_EXTENSION.fullmatch(part.strip())]
    if len(parts) < 2:
        return (parts[0] if len(split) > 1 and parts else text), []
    removed = []
    # Only a resolution is unambiguous at the start: a word like "Sky" may
    # itself be the title. Never discard the last remaining title segment.
    while len(parts) > 1 and _is_release_segment(parts[0], require_resolution=True):
        removed.append(parts.pop(0))
    # A generic suffix before an explicit quality may be part of the title.
    # Only remove generic trailing segments when a resolution marks their start.
    anchor = next((i for i, part in enumerate(parts)
                   if (i == 0 and _RESOLUTION.search(part))
                   or (i > 0 and _is_release_segment(part, require_resolution=True))), None)
    if anchor is not None:
        while len(parts) > max(1, anchor) and _is_release_segment(parts[-1]):
            removed.append(parts.pop())
    return " | ".join(parts), removed


def ambiguous_release(name):
    """Do not auto-group unidentified separated suffixes as release labels."""
    text = str(name or "")
    # Episode positions provide their own boundary for series recognition.
    if episode_identity(text):
        return False
    split = _RELEASE_SEPARATOR.split(text)
    parts = [part.strip() for part in split if part.strip() and not _FILE_EXTENSION.fullmatch(part.strip())]
    while len(parts) > 1 and _is_release_segment(parts[0], require_resolution=True):
        parts.pop(0)
    if len(parts) < 2:
        return False
    if _RESOLUTION.search(parts[0]) or any(_is_release_segment(part, require_resolution=True) for part in parts[1:]):
        return False
    # Unknown suffixes may be subtitles even when they are long, punctuation
    # only or resemble a release word. Numeric title parts remain explicit.
    return any(not re.fullmatch(r"[\s\[\](){}]*\d+[\s\[\](){}]*",
                                _FILE_EXTENSION.sub("", part)) for part in parts[1:])


def filename_release_label(name):
    _, removed = strip_release_segments(name)
    labels = []
    for segment in reversed(removed):
        text = _FILE_EXTENSION.sub("", segment).strip()
        text = _RESOLUTION.sub(" ", text).strip()
        # Indexing may normalize "source.mp4" to "source mp4".
        text = re.sub(r"(?:^|\s+)(?:mkv|mp4|avi|mov|webm|m4v|wmv|flv|mpeg|mpg|m2ts|vob|3gp)\s*$",
                      "", text, flags=re.I)
        text = re.sub(r"^[\s._\-–—]+|[\s._\-–—]+$", "", text)
        if text:
            labels.append(text)
    return " · ".join(labels)


def duration_seconds(value):
    if isinstance(value, dict):
        raw = value.get("duration_seconds")
        if raw in (None, "", 0, "0"):
            raw = value.get("duration")
    else:
        raw = value
    if isinstance(raw, bool):
        return 0
    try:
        return max(0, int(raw or 0))
    except (TypeError, ValueError, OverflowError):
        pass
    text = str(raw or "").strip().replace("：", ":")
    parts = text.split(":")
    if len(parts) not in (2, 3) or not all(p.strip().isdigit() for p in parts):
        return 0
    total = 0
    for part in parts:
        total = total * 60 + int(part)
    return total


def _normalized_title(text):
    text = unicodedata.normalize("NFKC", strip_release_segments(text)[0]).casefold()

    def bracket_metadata(match):
        content = (match.group(1) or match.group(2) or "").strip()
        if content.isdigit():
            return " " + content + " "
        # Years often share brackets with a language or release tag. Keep them
        # so remakes are not merged just because their runtime happens to match.
        years = re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", content)
        return " " + " ".join(years) + " "

    normalized = []
    for index, part in enumerate(_RELEASE_SEPARATOR.split(text)):
        part = _FILE_EXTENSION.sub("", part)
        if index == 0:
            part = re.sub(r"\[([^\[\]]*)\]|\(([^()]*)\)", bracket_metadata, part)
        # Separated title segments are not release tags: keep their words and
        # bracket contents, even if a word such as "Original" resembles a tag.
        part = _RESOLUTION.sub(" ", part)
        chars = [ch if ch.isalnum() or unicodedata.category(ch).startswith("M") else " " for ch in part]
        words = "".join(chars).split()
        normalized.extend(word for word in words if index or word not in _RELEASE_WORDS)
    # Comparing only a prefix can merge different long titles into one group.
    return " ".join(normalized)


def group_type(group):
    value = (group or {}).get("group_type")
    return value if isinstance(value, str) and value in GROUP_TYPES else "quality"


_EPISODE_PATTERNS = (
    (re.compile(r"(?<![A-Za-z0-9])s(?:eason)?[\s._-]*(\d{1,2})[\s._-]*e(?:p(?:isode)?)?[\s._-]*(\d{1,3})(?![A-Za-z0-9])", re.I), True),
    (re.compile(r"(?<![A-Za-z0-9])(\d{1,2})x(\d{2,3})(?![A-Za-z0-9])", re.I), True),
    (re.compile(r"(?<![A-Za-z0-9])(?:episode|ep|e|part|pt|chapter|ch)[\s._-]*(\d{1,3})(?![A-Za-z0-9])", re.I), False),
    (re.compile(r"(?<![A-Za-z0-9/])(\d{1,3})\s*(?:of|/)\s*\d{1,3}(?![A-Za-z0-9])(?!\s*/\s*\d)", re.I), False),
)


# A combined or ranged episode is not the same thing as its first episode.
# Leave these files for manual grouping rather than guessing their identity.
_MULTI_EPISODE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"s(?:eason)?[\s._-]*\d{1,2}[\s._-]*e(?:p(?:isode)?)?[\s._-]*\d{1,3}"
    r"|\d{1,2}x\d{2,3}|(?:episode|ep|e|part|pt|chapter|ch)[\s._-]*\d{1,3}"
    r")(?:[\s._]*(?:[-–—~&+]|/)[\s._]*(?:s(?:eason)?[\s._-]*\d{1,2}[\s._-]*)?"
    r"(?:e(?:p(?:isode)?)?[\s._-]*)?\d{1,3}|e[\s._-]*\d{1,3})(?![A-Za-z0-9])",
    re.I,
)


_SLASH_DATE = re.compile(r"(?<![A-Za-z0-9])\d{1,4}\s*/\s*\d{1,2}\s*/\s*\d{1,4}(?![A-Za-z0-9])")


def _episode_matches(text):
    dates = [match.span() for match in _SLASH_DATE.finditer(text)]
    found = []
    for index, (pattern, has_season) in enumerate(_EPISODE_PATTERNS):
        for match in pattern.finditer(text):
            if any(match.start() < end and match.end() > start for start, end in dates):
                continue
            found.append((match.start(), index, match, has_season))
    return found


def ambiguous_episode(name):
    text = str(name or "")
    if _MULTI_EPISODE.search(text):
        return True
    matches = []
    for _, _, match, _ in _episode_matches(text):
        if not any(match.start() < end and match.end() > start for start, end in matches):
            matches.append(match.span())
    return len(matches) > 1


def _episode_match(name):
    text = str(name or "")
    if ambiguous_episode(text):
        return None
    matches = _episode_matches(text)
    if not matches:
        return None
    _, _, match, has_season = min(matches, key=lambda item: (item[0], item[1]))
    return match, has_season


def episode_number(name):
    found = _episode_match(name)
    if not found:
        return None
    match, has_season = found
    if has_season:
        season, episode = int(match.group(1)), int(match.group(2))
        return season, episode, f"S{season:02d}E{episode:02d}"
    episode = int(match.group(1))
    return None, episode, f"E{episode:02d}"


def episode_identity(name):
    detected = episode_number(name)
    return detected[2] if detected else ""


def quality_title_key(name):
    text = str(name or "")
    found = _episode_match(text)
    if found:
        match, _ = found
        text = text[:match.start()] + " " + text[match.end():]
    return _normalized_title(text)


def _series_title_part(name):
    text = str(name or "")
    found = _episode_match(text)
    if not found:
        return ""
    match, _ = found
    prefix = re.sub(r"(?:\s*\|\s*|\s+[lL]\s*)$", " ", text[:match.start()])
    for opening, closing in (("[", "]"), ("(", ")")):
        if prefix.rfind(opening) > prefix.rfind(closing):
            prefix = prefix[:prefix.rfind(opening)]
    if _normalized_title(prefix):
        return prefix
    return re.sub(r"^(?:\s*\|\s*|\s*[lL]\s+)", " ", text[match.end():])


def series_key(name):
    return _normalized_title(_series_title_part(name))


def series_title(name):
    text = _RESOLUTION.sub(" ", strip_release_segments(_series_title_part(name))[0])
    text = re.sub(r"\.(?:mkv|mp4|avi|mov|webm|m4v|wmv|flv|mpeg|mpg)$", "", text, flags=re.I)
    text = re.sub(r"[._]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" \t|–-")
    return re.sub(r"^[\]\)}\s]+", "", text)


def auto_group_plan(rows, blocked=()):
    blocked = set(blocked or ())
    unique = {}
    for row in rows:
        fid = row.get("file_id") or row.get("_id")
        if not fid:
            continue
        if (row.get("group_auto_excluded") or ambiguous_episode(row.get("name") or row.get("file_name"))
                or ambiguous_release(row.get("name") or row.get("file_name"))):
            blocked.add(fid)
        unique.setdefault(fid, row)
    available = {fid: row for fid, row in unique.items() if fid not in blocked}
    by_series = defaultdict(list)
    for fid, row in available.items():
        name = row.get("name") or row.get("file_name") or ""
        key = series_key(name) if episode_identity(name) else ""
        if len(key) >= 2:
            by_series[key].append((fid, row))

    plans, in_series = [], set()
    for key, entries in by_series.items():
        identities = {episode_identity(row.get("name") or row.get("file_name")) for _, row in entries}
        if AUTO_GROUP_MIN <= len(entries) <= AUTO_SERIES_MAX and len(identities) >= 2:
            plans.append({"kind": "series", "key": key, "items": entries})
            in_series.update(fid for fid, _ in entries)

    by_quality = defaultdict(list)
    for fid, row in available.items():
        if fid in in_series:
            continue
        name = row.get("name") or row.get("file_name") or ""
        title, seconds = quality_title_key(name), duration_seconds(row)
        if title and seconds:
            by_quality[(title, seconds, episode_identity(name))].append((fid, row))
    for (key, seconds, episode), entries in by_quality.items():
        if AUTO_GROUP_MIN <= len(entries) <= AUTO_QUALITY_MAX:
            plans.append({"kind": "quality", "key": key, "seconds": seconds,
                          "episode": episode, "items": entries})
    return plans


def order_series(variants, group):
    group = group or {}
    saved_order = {fid: i for i, fid in enumerate(group.get("episode_order") or [])}
    member_order = {fid: i for i, fid in enumerate(group.get("file_ids") or [])}
    labels = {item.get("id"): item.get("label", "") for item in (group.get("episode_labels") or [])
              if isinstance(item, dict) and item.get("id")}
    rows = []
    for index, variant in enumerate(variants):
        item = dict(variant)
        fid = item.get("file_id")
        detected = episode_number(item.get("name"))
        custom = str(labels.get(fid) or "").strip()
        item["episode_custom_label"] = custom
        item["episode_detected_label"] = detected[2] if detected else ""
        item["episode_label"] = custom or item["episode_detected_label"]
        position = member_order.get(fid, len(member_order) + index)
        if saved_order:
            key = (0, saved_order[fid]) if fid in saved_order else (1, position)
        elif detected:
            key = (0, detected[0] if detected[0] is not None else 0, detected[1], position)
        else:
            key = (1, position)
        rows.append((key, item))
    rows.sort(key=lambda row: row[0])
    ordered = [row[1] for row in rows]
    for position, item in enumerate(ordered, 1):
        item["episode_position"] = position
    return ordered
