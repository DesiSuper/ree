# Tests

The grouping, editor, cache-invalidation and streaming tests use an in-memory
MongoDB mock and test-only configuration. They check signed inline/range headers,
thumbnail revisions, partial failures, and preservation of post/profile data;
they do not connect to Telegram or require a running MongoDB server. The dependency
upgrade checks also exercise the real PyMongo async driver against a mock MongoDB
wire-protocol server. Grouping
checks cover the two-distinct-file group threshold, runtime/episode matching,
legacy/manual groups, exclusions, live joins, full scans and pagination across
collections. Explicit episode forms include `S01E02`, `1x02`, `Season.01.Episode.02`
and `Episode 2`. Multi-episode or conflicting episode markers are left out of
automatic groups and remain separate in manually curated player groups. Full dates
are not treated as episode ranges. Quality labels prefer a manual override, then
video dimensions, then explicit filename quality; unknown overrides use video
metadata only for sorting. These are conservative heuristics, not proof of the
content. For explicitly separated filename segments (` | ` or ` l `), matching
recognizes multiple segments such as `Iron Man l 720p l ullu` and optional final
separators (even before the file extension). Separated title segments before a
resolution are preserved, including words resembling release labels; generic
segments after the quality boundary are treated as labels. Unmarked separated
suffixes, including a suffix following a leading-only resolution, are ambiguous
and excluded from automatic grouping and joining; they can be grouped manually.
Episode markers are handled separately. Labels are not inferred resolutions.
Quality auto-grouping still requires the same nonzero duration and episode
identity. These heuristics are not guaranteed: a true title segment after a
quality marker may still be treated as a label. Existing saved groups are not
automatically split by a rescan. Bot startup schedules the full scan in the background after database
indexes and the web server are ready; the admin Scan button shares its status and
cannot start another scan while it runs. Shutdown, interrupted-write repair and
subsequent restart scans are covered with mocked services. Removing, moving or deleting a member can dissolve its affected group
if fewer than two files remain; the surviving files are not deleted. Untouched
legacy singleton records are preserved for repair but displayed as individual
files, not groups. Actual media playback still depends on Telegram access and
browser-supported codecs. MongoDB text-index behavior still requires a real-service test.
Catalogue tests cover stable timestamp ties and page boundaries, filters, access,
invalid offsets and database failures. MP4 probe tests cover the shared header/tail fallback for both magic bytes and
filename hints, including error and short-tail cases.
Database overview browser tests cover responsive themes, storage errors and retries,
real cache-clear request handling, and the saved-groups manual rescan control.
The rescan test checks real scan-created groups, confirmation, progress, existing
scans, completion, failures and status retry with the in-memory fixture. Saved-group stats tests cover quality/series counts, legacy records, lifecycle
changes, admin access and database failures. Counts represent stored records,
including preserved legacy singletons, not the number of visible search cards.

Group records use `file_ids` for the authoritative ordered file IDs and `files` for searchable ID/name snapshots. A unique `instance_id` distinguishes groups when numeric IDs are reused. This schema is for fresh databases; old `members` records are not migrated.

The admin Recycle Bin is a separate MongoDB collection (`RecycleBin`), not a flag on
searchable files. `/delete archive Downloaded` previews records in Archive whose file
name **or caption/search tags** contain the literal term at a word boundary. The admin
who requested the preview must confirm it within five minutes; it shows counts and a
sample. Only captured, unchanged records are moved to the bin; changed and newly
indexed records are skipped. `primary`, `cloud` and `all` work similarly (`all` counts
separate collection copies). Matching is case-insensitive and deterministic, and may
differ from Telegram's text/group search. The existing `/delete master` remains a
filename-only catalog hide, not a source-copy deletion. When the file editor is opened
from All, it identifies the catalog mirror rather than showing a blank collection;
select a source collection in search to edit or move a particular copy. Previews are process-local,
limited to 5,000 records and 8 MiB, and expire on restart. Whole-collection
`/delete_all` has its own confirmation.

Targeted bot deletes, whole-collection bot deletes and ordinary web deletes
move the full file document (including its group snapshot) out of Primary/Cloud/Archive
before removing it, so bot PM/group search, web search and the mini app cannot return
it. The admin's explicitly confirmed direct permanent delete instead removes one chosen
active source record without creating a Recycle Bin entry; other source copies and any
existing bin entry are kept. Sending to `DELETE_CHANNEL` happens only after a direct
single-file permanent delete or a single-entry Recycle Bin purge succeeds, using the
removed record's own Telegram reference. Bulk purge, moving to the bin and restoring
do not send files to the channel; this also applies when a bulk selection has one file.
The channel copy is best-effort: if Telegram is unavailable, the reference is missing,
or the process stops after deletion, the database deletion is not rolled back and a
channel copy is not guaranteed. Failures are logged; there is no durable retry queue.
The original Telegram media and independently stored backups are not deleted.
Moving a file from one collection to another is insert-only: an existing
destination is never overwritten, and a concurrent source change leaves both copies
for inspection. An interrupted move may leave a partial result and is reported rather
than automatically deleting either copy. `/admin/recycle` is admin-only and supports searching, restoring one record and
permanently purging it. Restore returns a file to its original collection even if
other collections contain a copy. If that original collection already contains the
same file ID, the bin entry is retained and the admin chooses whether to replace the
live record with the saved version, permanently delete only the bin entry, or cancel.
A replacement is conditional on the live record remaining unchanged since the
choice was presented. Other collection copies are not replaced. A durable restore
journal and a temporary ownership marker let a retry resume its own unchanged partial
write instead of treating it as a new file; an independently changed/re-indexed copy
still requires an explicit conflict choice. A failed mirror/group write keeps the bin
entry. The journal does not retroactively identify partial writes made by older versions.
Bulk bot deletes reconcile affected group metadata, report cleanup failures, and retain
per-file group snapshots; a dissolved two-file group is rebuilt only when a survivor
is still live, ungrouped and not explicitly excluded. Restore never rejoins a reused
group number without a matching group instance. Recycle entries are not silently
overwritten by a second delete of the same collection/file. Failed restores keep the
bin entry and report that the collection may require checking. The admin page has live/debounced search, collection and
Poster/Text filters, a thumbnail action popover for restore/permanent delete, and an
admin-only inline preview that reads the original Telegram file reference server-side.
The test suite covers moving, hidden search, restore, duplicate protection, group
rebuild, pagination, filters, playback preparation and admin-only page/API access. A
restored or previewed record still depends on Telegram access; if the original
media/file reference is no longer valid, the database record is restored but playback
can still fail.

Indexing's final PM status and cancel/error statuses use a bounded status-edit
retry and fall back to a separate admin message if editing fails. Terminal status
updates do not send an empty inline keyboard; failures to update either the old card
or the fallback are logged rather than silently hidden. Tests simulate edit errors,
timeouts, fallback delivery and a stale Cancel control. Actual Telegram behavior
still requires a live test.

Indexing fetches up to 100 IDs per batch without reply chains and waits at least
four seconds between batches, including consecutive queued jobs within the same
process. Set `INDEX_REQUEST_INTERVAL` (seconds, 0.1–60; recommended 3–5) to change
the gap; invalid values use the four-second default. Cancellation is checked during
the gap, but a Telegram request already in progress can still take time to finish.
The interval is fixed, not adaptive; Kurigram waits and retries on a Telegram
FloodWait. There is no persistent indexing checkpoint. Streaming defaults to two prefetched chunks and two concurrent Telegram
file requests (`STREAM_PREFETCH` and `STREAM_FETCH_CONCURRENCY` can override these);
a Telegram file FloodWait pauses new in-process file requests for the shared cooldown.
These measures trade throughput for reduced request pressure. Telegram controls
its own rate limits, so neither FloodWait nor delays can be eliminated or coordinated
across separate bot processes. Unit tests simulate pacing, cancellation and cooldown;
real Telegram limits and throughput require production observation.

The PM search Stream Online button opens the signed `/watch/{message_id}` player
in Telegram's Mini App directly. Previously sent `/open-watch/{message_id}` links
validate the same signature and redirect to that local player; invalid and expired
links are rejected and arbitrary redirect targets are ignored. The group-chat button
and `/link` watch button are unchanged. Endpoint and Chromium fixture tests cover the
button and redirect; actual Telegram playback still requires a real-device test.

Opening a file in the web player lists its saved group below the video, with a chip
for the file being played. `/api/file/switches` requires an authenticated web
session and resolves the live saved group that owns that database file ID. Series
groups are nested for display only: episodes come from explicit filename markers
(`S01E02`), an admin's `episode_labels` rename the episode for all its qualities, and
quality versions are grouped inside their episode; each quality chip shows its
duration and file size. Files without an episode marker
stay in their own bucket, so nothing is hidden or wrongly merged. This is derived on
read from the saved flat `file_ids` list, so saved groups, scans, deletes and
merges keep one source of truth and need no migration. Quality groups keep one sorted
row and are capped at 300 items; series are capped at 100 episodes with the playing
episode always kept and marked truncated. Membership is never guessed from the title:
standalone files, deleted members and groups left with fewer than two live files show
no switcher. A stale loose `group_id` mark cannot expose another group's members; the
saved file IDs decide. Changing quality reuses the signed inline stream and
keeps the playback position and play/pause state. Changing episode prefers the same
quality label in the new episode, otherwise the best available one, and starts from
the beginning. Tests cover episode/quality ordering, admin labels, unlabelled files,
stale marks, dissolved groups, both caps, access errors and both player UIs. They do
not cover real Telegram media or a real browser, so actual codec support and mobile
layout still need manual checks.

Telegram's Bot API supports coloured inline buttons through the optional
`style` field (`primary`, `success`, `danger`); clients released before
9 February 2026 ignore it. The bot runs on Kurigram 2.2.28, which exposes the
field natively as `InlineKeyboardButton(style=enums.ButtonStyle.X)`. All plugins
build keyboards with `keyboards.py` (`ui_button` / `ui_keyboard`), so every
screen gets a colour without patching third-party classes. A row of up to three
buttons never repeats a colour: when two actions want the same colour, the later
one moves to the next unused colour; longer rows cycle while keeping neighbours
different. An explicit `style=` passed to `ui_button` is kept when it is unique
in the row. Colours are semantic: red for close/cancel/delete/reject actions,
green for watch/download/buy/approve/index actions, blue for navigation,
settings and links. Tests cover the matching rules, toggle labels, explicit
styles, row uniqueness, and a guard that plugins never fall back to raw button
types. Actual colours still need a visual check on a current Telegram client;
older clients show the default.

Payments and indexing need one follow-up message from the user. `input_waiter.py`
provides `wait_for_user_message`, built on Kurigram's dispatcher: a temporary
`MessageHandler` in group `-1` resolves a future, `StopPropagation` prevents the
input from also becoming a search, and `InputTimeout` subclasses
`asyncio.TimeoutError`. The handler is always removed. This is a helper rather
than a patched `Client` method. Tests cover capture, timeout and cleanup.

Kurigram's preferred native crypto backend, `kuricrypt`, is pinned in place of
TgCrypto (local IGE benchmark: about 830 MB/s versus 155 MB/s for 1 MB blocks,
roughly 5x); `uvloop` and `orjson` were already enabled, so the MTProto
encryption path is now the fastest one Kurigram supports. The dependency test
also checks that Pyrogram actually selected `kuricrypt` at runtime.

For grouped `/api/search` requests, treat `next_offset` as an opaque continuation
value and send it back unchanged, including when a selective filter returns an
empty page. Large continuations are stored in `GroupSearchCursors` and expire after
two hours; the application's index setup creates a TTL index to clean them up.
Restart the search if a cursor expires. All searches saved GroupQuality records
first, followed by standalone files in Primary, Cloud, Archive order. Group reads
only saved group records. UnGroup searches individual files in Primary, Cloud,
Archive order, without group expansion; its offsets are numeric.

```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt -r tests/requirements.txt
.venv/bin/python -m unittest discover -s tests -v
```

## Bot spelling suggestions

PM and group searches use only the Primary, Cloud and Archive catalogue; no
Google request is made. When a search returns nothing, candidates are ranked
by approximate word similarity, then each displayed filename is checked with
the bot's normal search before its button is shown. Results can disappear if a
file is removed or access changes between showing and clicking a button.

Candidate searches are capped to 50 per collection per retrieval strategy,
12 verifications, 1.2 seconds server time per candidate query and 8 seconds
per lookup. Only two suggestion lookups run per process; extra requests receive
no suggestions. The fuzzy substring fallback may still scan file names, so
measure it on the production dataset. The bounds mean suggestions can be
incomplete, especially for very short queries, busy databases, large catalogues
or changes to the first few characters. Suggestions are deduplicated by exact
filename (case/whitespace-insensitive), not by movie or quality group.

The Python tests include mongomock regex fallback and a real PyMongo client
against a mock wire server. MongoDB's actual text tokenization/ranking and
Telegram button delivery still need testing against live services.

## Dependency compatibility

Production dependencies are pinned in `requirements.txt`; the MongoDB driver is
PyMongo Async, not Motor. PyMongo 4.19 requires MongoDB 4.4 or newer, so check the
server version before deployment. The container remains on Python 3.11 until a
newer Python image and its native dependencies can be validated. Plyr 3.8.5 is
maintenance-only; a future player replacement should be tested separately.

Timezone handling
uses Python `zoneinfo`: the Docker image installs system tzdata, and the Python
requirements install `tzdata` on Windows. Other environments without a system
IANA timezone database must install the `tzdata` package separately. Auto-delete
deadlines and the rolling login window use elapsed UTC time across DST changes.

For PM and Send All deliveries, each successfully sent file is queued for
expiration before any optional expiry notice is sent. Send All deadlines run
from each file's delivery, rather than from completion of the entire group. If a
queue write fails, a best-effort warning requests manual deletion; an interrupted
process or simultaneous MongoDB and Telegram failures can still prevent a queue
entry or warning. Real Telegram and MongoDB delivery require live verification.

## Audit and web authentication notes

Audit regressions cover indexing authorization, inclusive message ranges and
fetch failures, timer cleanup, HTML escaping, ImgBB URL restrictions, OTP
races and send limits, and registration/password handling. They use mocks; live
Telegram and MongoDB behavior still needs integration testing.

Index requests in one bot process use a FIFO queue across all collections. A
queue status update must finish before that job starts, and Cancel only affects
the matching active status message; delayed acknowledgements and cancellation
at startup or during batch flush are tested. If a status edit fails, removing
its stale controls is best-effort. This queue is in memory: a restart loses
queued work, and separate bot processes or deployments do not share a queue.
Run a single bot instance for serialized indexing; real Telegram scheduling
still needs live verification.

New or changed web passwords use salted PBKDF2-SHA256 (600,000 iterations).
Legacy SHA-256 passwords continue to work and are upgraded after a successful
login. **Older application versions cannot authenticate these upgraded hashes**:
plan a rollback accordingly. CPU cost is intentional; hashing runs off the event
loop with a two-operation per-process concurrency limit. Load-test on the target
instance before deployment. Login and registration do not yet have a distributed
rate limiter; registration OTP state is process-local and pending plaintext
passwords remain in memory until consumed, replaced, cleaned by a subsequent
registration, or process restart. Avoid multi-instance registration until that
state is moved to shared, appropriately protected storage.

The Docker build excludes `.env` and `.env.*`, `.git`, virtual environments and
other local caches. Supply runtime secrets via the deployment environment, not
files copied into the image.

## Optional group-move browser test

The browser test exercises group-card keyboard/name opening, duration and ID chips,
both file/group moves and the group editor: exact ID lookup, preview confirmation,
stale requests, changed targets, empty-page navigation and a 320px layout. It
also checks that dashboard and actor thumbnails reveal admin editing controls,
file names play, group names open groups, and text-mode controls start hidden and
can be revealed by clicking the card or using the keyboard. It also checks
outside-click dismissal, nested-card hover and reduced-motion behavior, selection mode and non-admin behavior.
The file-editor test checks quality overrides, current membership, destination
preview and confirmation, changed destinations, and moves from dashboard and
actor cards. The ungrouped-view test covers the All, Group and UnGroup filter
choices, grouped and standalone files, group-name-only exclusion, playback, group IDs
appearing only on group cards, and the admin scan control in Group Mode. The
recent-view test covers raw collection order, older group members, standalone files and multi-page
forward/back navigation without changing group membership and verifies next-page
prefetch reuse. Shared-view checks cover the All labels, common text/poster
preference across dashboard, posts, profiles and miniapp, including another tab.
The catalog search check covers error handling, same-query retry and stale-response races.
The prefetch check verifies navigation retries when a speculative request fails.
The home search-panel check compares its shared style with posts/profiles and tests
mobile layout, desktop filters below the full-width search, matching shared filter styles,
keyboard use, themes, dropdowns and search
on 320px through desktop widths.
The branding check covers the original red F logo and its original font sizes
on the dashboard, sidebar, guest page, mini-app, landing and watch page at
mobile and desktop sizes, as well as navigation emoji and both themes.
It uses a **test-only, always-admin, in-memory** server; never deploy that server.
Install Node.js and Playwright separately, for example:

```sh
mkdir -p /tmp/all2-playwright
npm --prefix /tmp/all2-playwright install --no-save --no-package-lock playwright cropperjs@2.3.1 plyr@3.8.5
/tmp/all2-playwright/node_modules/.bin/playwright install chromium

# Terminal 1, from the repository root (restart for each test run):
.venv/bin/python tests/group_ui_fixture.py

# Terminal 2, from the repository root:
NODE_PATH=/tmp/all2-playwright/node_modules node tests/group_ui_check.cjs

# Restart the fixture before each of these additional tests:
NODE_PATH=/tmp/all2-playwright/node_modules node tests/file_editor_ui_check.cjs
NODE_PATH=/tmp/all2-playwright/node_modules node tests/cropper_ui_check.cjs
NODE_PATH=/tmp/all2-playwright/node_modules node tests/plyr_ui_check.cjs
NODE_PATH=/tmp/all2-playwright/node_modules node tests/ungrouped_view_ui_check.cjs
NODE_PATH=/tmp/all2-playwright/node_modules node tests/ungrouped_recent_ui_check.cjs
NODE_PATH=/tmp/all2-playwright/node_modules node tests/shared_view_ui_check.cjs
NODE_PATH=/tmp/all2-playwright/node_modules node tests/catalog_search_ui_check.cjs
NODE_PATH=/tmp/all2-playwright/node_modules node tests/prefetch_ui_check.cjs
NODE_PATH=/tmp/all2-playwright/node_modules node tests/search_panel_ui_check.cjs
NODE_PATH=/tmp/all2-playwright/node_modules node tests/brand_ui_check.cjs
NODE_PATH=/tmp/all2-playwright/node_modules node tests/group_stats_ui_check.cjs
NODE_PATH=/tmp/all2-playwright/node_modules node tests/stats_ui_check.cjs
```

The cropper check loads the installed Cropper.js locally, checks portrait, landscape
and square selections, bounds, exact JPEG output, both uploads and the CDN fallback.
The Plyr check loads the installed player locally and uses a browser-generated video
to test watch and mini-app controls; it does not test real Telegram streams.

The group and file editor browser checks also verify matching destination previews,
thumbnail fallbacks, absence of member lists, and move confirmation and stale-target safety. Show Group previews are read-only, do not overwrite full file data, and report when their contents are truncated.

The fixture uses port 8765 by default. Set `ALL2_UI_PORT` on the fixture and
`ALL2_UI_URL` on the browser test to use a different port. `CHROMIUM_PATH` can
point to a compatible Chromium executable instead of Playwright's installed one.
The fixture and browser test do not use real Telegram or MongoDB services.

## Optional profile links browser test

With the same Playwright setup, run the separate test-only fixture and test:

```sh
# Terminal 1 (uses port 8765 by default):
.venv/bin/python tests/profile_ui_fixture.py

# Terminal 2:
NODE_PATH=/tmp/all2-playwright/node_modules node tests/profile_ui_check.cjs
```

It checks profile navigation and light/dark layouts, the mobile file editor's
thumbnail upload and metadata save, legacy and custom links, adding and removing
rows, validation, preserving links across saves, avatar upload inside the editor,
profile creation and the 320px layout. Both fixtures use mocked MongoDB and Telegram; stop one
before starting the other or set a different `ALL2_UI_PORT` and `ALL2_UI_URL`.

Thumbnail regressions also exercise concurrent cover requests, lock cancellation,
revision isolation and serving a poster without waiting for a slow metadata probe.
The backfill queue is bounded and falls back to inline work under saturation.
Grouped search tests check that repeated batches reuse request-local query plans.
These tests use mocks; real MongoDB query timing and Telegram throughput/flood
limits must be measured in the deployment environment.

## Temporary library repair

`plugins/temp/repair_library_TEMP.py` is an optional, admin-only one-off tool
(grouped with `plugins/temp/check_db_TEMP.py` so the whole `plugins/temp/`
folder can be removed cleanly at any time).
After deploying and restarting the bot, run `/repair_library` in Telegram. It
scans Primary, Cloud, Archive and Master for pending metadata, video-resolution
probes and thumbnails. Existing `TG_ID:`, `NO_THUMB`, web-custom posters and
manual quality overrides are preserved. Backup the database before running it.
Stop indexing and other database writers first; only a wipe in the same bot
process is automatically excluded. Multiple bot instances need external coordination.

Video records are selected for a one-time resolution probe even if their metadata
schema was already current. A successful probe saves dimensions and a versioned
probe marker to source/Master copies; a failed probe does not replace the existing
metadata or mark it verified and is counted under `Resolution probe failed (retry)`.
A subsequent run retries these records. Probe success means the container metadata
was read, not an independent guarantee that it represents the visible video quality.
An override still takes precedence. The initial pending count is records across
collections; propagating a successful result may reduce the number processed.

It reads Telegram media, probes video bytes, writes MongoDB, and may upload posters
to the configured thumbnail storage channel. There is a random 8–14 second pause
after each processed record, in addition to processing time and Telegram FloodWaits;
use Cancel to stop after the current operation.

Each source/Master record is marked in MongoDB before processing. On a later run,
new pending records from all collections are processed first; failed or interrupted
records from earlier runs are retried afterwards. A failure in the current run is not
retried again in that run (Telegram FloodWait retries within an individual attempt
are unchanged). Successful records have the marker removed. If another operation has
already repaired a marked record, the next run clears its marker without sending
media. This ordering survives restarts but only applies to failures recorded after
this feature is deployed; older failures have no history to distinguish them from
new work. Marker writes must succeed, or the run stops rather than silently losing
retry order. Records added while the scan is in progress may wait until another run.
The scan reads small ordered pages and closes each MongoDB cursor before slow
Telegram work, avoiding a long-idle cursor. A lost cursor or temporary connection
failure during a page read is retried up to three times from the last processed ID;
if retries or other database operations fail, the run reports interruption and can
be run again. Live MongoDB cursor and failure behavior still require verification.
Inspect probe failures, other errors and cleanup counts; rerun for pending work.
Broken or inaccessible references are left unchanged so they can be retried. A group
cover revision failure is reported separately: the thumbnail may already be saved,
so refresh the affected group cover manually (the bot log records the file ID).
Only one repair can run **per bot instance**; never run multiple instances together.

After checking the results, remove `plugins/temp/repair_library_TEMP.py` (or the whole `plugins/temp/` folder) and redeploy
or restart the bot. The admin help entry disappears on restart; indexing, search,
streaming and shared metadata/probe helpers remain installed. The regression
tests for the plugin skip if it has been removed. Live Telegram and MongoDB
behavior must still be verified separately.

## Post group picker

The post editor can import a snapshot of a saved quality or series group. It
keeps existing edits, skips duplicate file IDs, warns about missing members, and
lets the admin edit labels, ordering and category before publishing. Saved posts
do not automatically follow later group changes. The group import endpoint is
admin-only and refuses oversized groups rather than silently truncating them.
Python integration tests cover ordering, missing members, permissions, failure
and publishing. An optional DOM integration test can be run against
`tests/group_ui_fixture.py` with Node and `jsdom` available:

```sh
# In one terminal: .venv/bin/python tests/group_ui_fixture.py
# In another (with jsdom installed):
node tests/post_group_ui_check.cjs
```

The DOM test does not replace testing layout in a real mobile browser.

## Bulk posts from saved groups

The admin Posts page links to Group posts. Admins can load and review saved groups,
then confirm publishing them with category and description empty. Admins can add
those fields later, independently, in the post editor. The post directory has a
Needs details filter for admins and an Uncategorized filter. Existing posts are
not changed by bulk publication or retries. Normal manual posts still require a
description; group-generated posts may be edited with either detail still empty.

The client sends batches of at most 25 and can stop between batches; groups with
missing files, changed group data, database errors or no videos are reported
individually rather than silently posted. Concurrent retries of this tool use a
deterministic post ID and the MongoDB `_id` unique index to prevent duplicates.
Manually created older posts are not automatically detected and must be checked
before publishing. Group custom/selected covers are used where available; otherwise
a representative file thumbnail is linked and may need Telegram at viewing time.
The link can still fail if the file has no accessible thumbnail or its source is
removed. Previously published posts are not modified by this change.
Posts are snapshots, and an open page must remain active for
the full bulk operation. Publication is not atomic across groups.

Python tests cover pagination, blank metadata, subsequent edits, permissions,
retries, concurrent writes and partial failures. The optional DOM test runs
against the mock group fixture (never a real database):

```sh
# Start: .venv/bin/python tests/group_ui_fixture.py
# With jsdom installed, in another terminal:
node tests/bulk_posts_ui_check.cjs
```
Real Telegram/MongoDB deployment and mobile layout need separate verification.

## Admin playlists

The Playlists menu is available only to admins. Playlists are shared between all
admins and contain individually selected library files, not live groups. The
playlist grid shows the first available video thumbnail, or a placeholder when
none is available; reordering changes the cover. Add videos from their thumbnails
in poster view, or search and add them on the playlist page. The thumbnail
picker can create a playlist and add the selected video in one step. Successfully
adding a video shows a notification with the playlist name. The New playlist
button on the page opens the creation form. Search results include a thumbnail when
available. Use the playlist page to remove or reorder videos. Playlist cards are one per row on
mobile and three on desktop, with the name below the cover. The Text/Poster
filter beside New playlist, below the search bar, changes both the playlist list and its video cards;
the playlist search finds names across all pages, case-insensitively. Playlist and
video cards use the main page’s scroll entrance animation (unless reduced motion
is enabled). Click the open playlist name again to collapse
it. Collapsing does not interrupt an active player. The name is fixed when a
playlist is created; deleting a playlist or removing an item never deletes its
library video. A playlist holds up to 500 files. A file removed from the visible library is marked unavailable, and the
player stops if the next item is unavailable. The inline player can continue to
the next item when the current one ends; quality/episode switches away from the
playlist item stop that automatic continuation. Browser autoplay restrictions may
require tapping play. Concurrent admin edits use a version check; on conflict the
page reloads the latest playlist instead of overwriting it. If the thumbnail picker
reports a conflict, close and reopen it to refresh the playlist versions.

Run Python coverage with `python -m unittest discover -s tests -p test_playlists.py`.
For the optional DOM integration test, start `tests/group_ui_fixture.py` and run
`node tests/playlist_ui_check.cjs` and `node tests/playlist_picker_ui_check.cjs`
with jsdom installed. These tests use a mock database and do not replace checking
playback with real Telegram, MongoDB, and a mobile browser.

### Mini App private thumbnails

The Mini App sends verified Telegram initialization data when loading private
thumbnails, rather than putting that data in image URLs. To test header use,
lazy loading, retry, blob cleanup and rejection of cross-origin image URLs:

```sh
NODE_PATH=/tmp/ree-jsdom/node_modules node tests/miniapp_private_thumbs_ui_check.cjs
```

This jsdom check does not replace a real Telegram WebView test. Signed watch and
download URLs are bearer links: anyone who receives a valid link can use it
until it expires (or indefinitely for an explicitly non-expiring link).

### Streaming-inspired theme browser check

With the group UI fixture running and Playwright installed, run:

```sh
NODE_PATH=/tmp/all2-playwright/node_modules node tests/theme_ui_check.cjs
```

It checks dark/light palettes, existing controls and overflow at mobile and
desktop sizes, plus Telegram Mini App theme changes and authenticated posters.
Set `CHROMIUM_PATH` if using a separate Chromium executable.

### Shared top-down navigation menu

The authenticated menu opens down from the topbar with staggered menu items
and emojis. Escape or the menu button closes it; focus returns to the menu
button and background scrolling is restored. Keyboard focus cycles between the
button and menu links. Reduced-motion preferences turn off the transitions.
The menu destinations and permissions remain unchanged.

Run the browser check with the group fixture running:

```sh
CHROMIUM_PATH=/path/to/chromium NODE_PATH=/path/to/node_modules node tests/sidebar_ui_check.cjs
```

The check exercises mobile and desktop sizing, animation, focus and reduced motion.

### Telegram command menu

After connecting to Telegram, the bot updates its default command menu in the
background on every startup, including the commands in `plugins/temp`. The menu
is visible to users as Telegram's default command list, but it does not grant
access: the existing admin guard and each handler's checks still apply. Group-only
and private-only operations remain restricted to those contexts. Telegram errors
are logged and retried with backoff; FloodWait is respected and shutdown cancels
an in-progress retry. More specific language- or chat-scoped command lists already
configured on Telegram may take precedence over this default menu.

Run `python -m unittest discover -s tests -p test_bot_commands.py` for mock-based
coverage, including an inventory check against plugin command decorators. Actual
Telegram menu updates and client caching require a live bot test.

### Recycle Bin bulk selection

Admin users can individually select entries or select all matching the current
search and source filter across pages, then restore or purge with confirmation.
The selection is a captured list of bin entry IDs, not a live filter; changing
search or source clears it. Select All refuses matches above 5,000 rather than
silently selecting only part of the results. Restores never automatically replace
existing files: conflicts remain selected and in the bin. Operations are sent
one at a time; after a connection interruption, check the library and bin before
retrying. Purging bin entries does not delete active library records or Telegram
media. Live MongoDB and Telegram behavior are not covered by the mock fixture.

For the isolated browser check, start `RECYCLE_BULK_FIXTURE=1 ALL2_UI_PORT=8779
.venv/bin/python tests/recycle_ui_fixture.py` and run
`ALL2_UI_URL=http://127.0.0.1:8779 NODE_PATH=/path/to/node_modules
CHROMIUM_PATH=/path/to/chromium node tests/recycle_bulk_ui_check.cjs`.

The same page defaults to **Recycle Bin**; the adjacent filter switches to
**Delete** (active records). Active-file search uses case-insensitive literal
matches on filename or caption in the selected source; All searches the master
catalogue. Selection includes matching files across pages, up to 5,000 and 8 MiB
of captured document data. A preview captures exact source copies and requires
an explicit choice of All-catalogue hide or all source copies when the source is
All. A specific source moves only that source copy. Changes between selection,
preview and delete are rejected; existing bin entries are not overwritten.
Previews are owner-bound, expire after 30 minutes, and are lost on restart.
Operations are not transactional: partial copies or group cleanup can fail and
are reported; review both library and bin before retrying. Concurrent changes
and real MongoDB/Telegram behavior still require live testing.

For active-file browser coverage start `ACTIVE_BULK_FIXTURE=1 ALL2_UI_PORT=8779
.venv/bin/python tests/recycle_ui_fixture.py` and run
`ALL2_UI_URL=http://127.0.0.1:8779 NODE_PATH=/path/to/node_modules
CHROMIUM_PATH=/path/to/chromium node tests/recycle_active_bulk_ui_check.cjs`.

Resolution Failed in the Recycle Bin is an admin-only, searchable view of active
records whose resolution probes failed after this feature was deployed. It uses
the main file editor and does not offer Recycle Bin bulk actions. Older failure
counters did not retain file IDs and cannot be reconstructed. Editing quality,
name, caption or artwork does not verify the resolution. A later successful
repair probe clears the marker; failed records remain eligible for later runs.
The All collection is the Master catalog, as in the active Delete view.

Admin file-thumbnail uploads carry `thumb_admin_set: true` alongside the existing
`thumb_source: web` and `is_thumb_permanent` markers. Existing uploads identified
by `thumb_source: web` are protected too. Automatic thumbnail extraction and
repair do not overwrite these markers; a restore replacing an active record keeps
its current admin thumbnail. An admin may deliberately upload a new thumbnail.
Partial copy synchronization is reported, not silently treated as success. This
is not a backup: permanent deletion of the file record or loss of the Telegram
storage media cannot be prevented by a database flag.

The Recycle Bin page opens active files in the shared inline player from both
Delete and Resolution Failed views. Playback resolves the exact currently
selected collection (All means Master) on the server, without returning stored
Telegram references to the browser. Deleted entries continue to play from the
Recycle Bin snapshot. Playwright coverage is in
`tests/recycle_active_play_ui_check.cjs` using `ACTIVE_PLAY_FIXTURE=1`.
