<p align="center"><img src="teamsleuth/assets/lockup_dark.png" alt="TeamSleuth" width="560"></p>

# TeamSleuth

A PyQt6 GUI for forensic analysis of **Microsoft Teams** (new Teams / WebView2). It parses extracted data using
Google's [dfindexeddb](https://github.com/google/dfindexeddb) and presents the artifacts
that matter in an investigation. Source data is only ever read; SQLite databases are
opened from temporary copies.

## Install and run

```bash
pip install .
python teamsleuth.py [path-to-extracted-data-or-case-file]
```

On Windows this can fail while building `python-snappy`: dfindexeddb pins `python-snappy==0.6.1` and
`zstd==1.5.5.1`, and 0.6.1 has no Windows wheel, so pip tries to compile it and stops with
`Cannot open include file: 'snappy-c.h'`. The newer releases work with dfindexeddb, and `python-snappy` 0.7 is a
pure-Python wheel (it uses `cramjam`), so install the compression packages as wheels first and then dfindexeddb without
its pins:

```bash
pip install PyQt6 python-snappy zstd brotli --only-binary :all:
pip install dfindexeddb --no-deps
```

(`pip check` will then report the two pins as a mismatch; that is expected.) The same applies to `pip install -e .`: use
`pip install -e . --no-deps` after the lines above.

The window opens small, with only a start prompt. Once a folder is loaded it grows to full size and a
left sidebar appears, grouping the views into Communication, Evidence and Source data.

Point the tool at any folder that contains the Teams data, for example the
`AppData\Local\Packages\MSTeams_8wekyb3d8bbwe\LocalCache\Microsoft\MSTeams` directory of a profile or the whole package folder
(`MSTeams_...`). Discovery is recursive. A folder or a saved case file (`.tscase`) can also be dropped onto the window or given on the command line, and
*File → Open recent* lists the last ten cases opened or saved.

## What it parses

| Tab | Source |
| --- | --- |
| Conversations | `conversation-manager`, folders, read markers; Teams-style transcript of every message: other participants' bubbles on the left in one colour, the database owner's on the right in another, sender / time / message ID above each bubble, reaction emoji in the bubble's corner, system events centred |
| Messages | `replychain-manager`, drafts / mentions / saved streams, conversation last-message, pinned and system messages |
| People | `profiles`, substrate people suggestions |
| Calendar | Teams calendar store and the Outlook-web (OWA) offline cache |
| Calls | `call-history-manager` and call-log messages |
| Files | chat attachments, recent files, suggested files, files shared in chats, file-preview cache |
| Activity | activity feed, mentions, saved messages, drafts |
| Reactions | who reacted, with what, and when (including reactions removed in later versions) |
| Read markers | `consumption-horizon-manager` history |
| App events | service-worker telemetry log events |
| Web cache | Chromium HTTP cache (blockfile), Cache Storage and Service Worker script cache: URL, status, headers, times, decoded body preview (images, JSON, text, gzip/Brotli/zstd), the whole body (decoded if it was compressed, first 8 MiB) in the same hex viewer as Blobs beside the details, save-body actions, and a search inside cached bodies |
| Timeline | everything above merged and sorted |
| Raw records | every record of every IndexedDB, Local Storage, Session Storage and Service Worker database |
| Blobs | IndexedDB blob store with image preview; unreferenced blobs are flagged; every blob opens in the same peepdf-style hex viewer as *Other artifacts* (whole file, 8 / 16 / 32 bytes per row, go-to, find, copy) next to its properties |
| Logs | Teams client logs (UTF-8 and UTF-16), level / text filter, search across all logs |
| Other artifacts | JSON settings, SQLite databases (History, Cookies, Web Data, telemetry, ...), other LevelDBs; files that are not parsed open in a read-only hex view in the style of peepdf (separate Offset / Bytes / ASCII columns with synced scrolling; click the "Offset (h/d)" header to switch the offsets between hex and decimal; the Bytes column header is a byte-position ruler (00 01 02 … for 8 / 16 / 32 bytes per row, in the same base as the offsets) aligned with the bytes below; drag to select any few bytes in any column and the same bytes are shaded in the others; file-type guess, go-to offset, find as hex / ASCII / UTF-16, copy as continuous hex, spaced hex, ASCII or a hex dump). Large files are shown in 1 MiB pages. Right-click any file to open it as hex |
| Inventory | every artifact found, with on-demand SHA-256 |

**Export** (File → Export all tables) writes one CSV per table, `raw_records.jsonl`,
`artifacts.csv` (optionally with SHA-256), and `case_info.json`. Every table also has its
own *Export CSV* button that honours the current filter.

**Saving cache bodies**: in the Web cache table, right-click → *Save body as stored…* or *Save body decoded…*. With one row
selected this asks for a file name; with several rows selected (Ctrl / Shift-click) it asks for a folder and writes one
file per row, named from the URL (unsafe characters replaced, duplicates numbered, existing files never overwritten).
Rows whose body cannot be read are listed afterwards and the others are still saved.

**Conversation PDFs**: the Conversations table allows multi-select (Ctrl / Shift-click).
*Export PDF…* (or right-click → *Export selected as PDF…*) asks for a folder and writes one
PDF per selected conversation, named `<title> [<id suffix>].pdf`. Each PDF is the full
transcript (not just the latest 2,500 messages shown on screen) in the same bubble layout,
always on a light background whatever the active theme. Records that share a conversation ID
are exported once.

**Images in messages**: a pasted or uploaded picture is stored in a message as a link to Teams' image service
(`…/v1/objects/<id>/views/imgo`). When the web cache holds that image, the transcript bubble, the Messages detail pane,
the PDFs and the tagged-items report show the picture itself instead of the word "image". The match is made on the
object ID (so a different host, view or query string still matches), preferring the original view over thumbnails;
emoji are left as text. The cache entry's own detail pane lists the messages that show it, and large pictures are
shown at most 360 px wide (stored at up to 720 px). Needs the source files or the embedded web cache, as other cache
views do.

When a message has images that no cache entry names, its detail pane may add **Possibly related cached images**: cache
files with no surviving entry (so no URL) that were written within 60 seconds of the message, nearest first, with their
file names and the time difference. That is a guess from timing, not a link: the file time is when the client wrote the
file, which can be minutes away from the message time, and the cache may hold other pictures from the same moment. The
candidates only appear in the detail pane, never in the transcript. In the development sample none of the 248 inline
image IDs survives in the cache index (the pictures are in orphaned cache files), so only candidates are offered there.

**Columns**: in every table, drag a column header to move the column. Right-click a header to show or hide
columns (the menu stays open so several can be changed at once; at least one column always stays visible),
*Show all columns*, or *Reset columns*. The order, visibility and widths are remembered for each table between
sessions, and *Export CSV…* and *Copy row* use the columns as shown, in the shown order.

**Selecting and copying**: every table allows several rows to be selected (Ctrl / Shift-click, Ctrl+A for all of them).
Ctrl+C, or right-click → *Copy N rows*, puts the selected rows on the clipboard as tab-separated text (one line per row,
shown columns only, pastes straight into a spreadsheet); Ctrl+Shift+C, or *Copy N rows with column headers*, adds a header line.

**View menu**: *Source tree in Raw records* hides or shows the source / database / store tree on the left of the Raw
records table, to give the table the full width. The choice is remembered between sessions.

## Searching a case

**Search** (sidebar, under Overview; or *View → Search the case…*, Ctrl+Shift+F) looks for a word or phrase in the whole
case at once. Choose where to look:

* **Parsed tables**: every column of every table (Conversations, Messages, People, … Timeline, Web cache entries, Blobs,
  Log file list, Inventory), including the tags.
* **Raw records**: the full decoded value, key and database / store names of every IndexedDB, Local Storage, Session
  Storage and Service Worker record.
* **Web cache bodies**: the decoded text of cached responses up to 16 MiB (JSON, text, scripts, gzip …). This reads the
  body files, so it needs the source folder or embedded source files, and it is the slowest part (about 20 s for 640 MB on
  the development sample).
* **Log files**: every line of the Teams client logs (also needs the source files).
* **Other artifacts**: every row of every table of the SQLite databases (History, Cookies, Web Data … opened from
  temporary copies, with time columns also searchable as dates), JSON and text / config files (one result per file with
  the match count and excerpts), the records of other LevelDBs, and the raw bytes of unparsed files up to 64 MiB (the
  text is looked for both as UTF-8 and as UTF-16, and the offsets of the first hits are listed). Double-click a result to
  open the artifact, and for SQLite the table, in *Other artifacts*.

**How the text is matched** is chosen in the box beside the search field, and *Match case* makes upper / lower case count
(otherwise it is ignored):

* **Exact phrase**: the text must appear as typed.
* **All words, any order**: every word must appear somewhere in the item. Put a phrase in double quotes to keep it
  together (`"falcon report" budget`).
* **Any of the words**: at least one word or quoted phrase must appear. **Keywords from file…** reads a list (one word
  or phrase per line, blank lines and lines starting with `#` ignored, the first 1,000 used) and searches for any of them.
* **Regular expression**: Python syntax, for example `\b\d{3}-\d{4}\b` or `^ERROR`. `^` and `$` match at the start and
  end of a line, so they work inside cached bodies, log text and files. A mistake in the expression is explained instead
  of searching. Unparsed binary files are searched as 8-bit text and as UTF-16, so offsets stay exact. A very
  complicated expression over large bodies can be slow; Cancel stops the search between items, not inside one item.

**Only items dated … to …** limits the results to items whose time falls on those days, read in the time zone you are
viewing (View → Time zone). It applies to everything that has a time: messages, timeline, calls, files, web cache
entries, log lines and so on. Raw records, blobs, the inventory and other artifacts have no time, so they are skipped
(and not scanned) while it is on.

**Save search…** stores the current text, mode, case option, places and dates under a name inside the case file; pick it
from the list to fill in the options and run it again. *Delete* removes the selected one. Saved searches are the query,
not the results (results change with the data and the time zone), are not part of the case checksum, and are not copied
into sanitized or tagged-item cases. Each saved search, deletion, keyword-file load and search run is written to the
audit trail.

The search runs in the background with a progress bar and Cancel. Results use the same common columns as *Tagged items* (Type, Time, Who,
Item, Context, State) plus **Match**, which names the column and shows the text around the first hit. Selecting a result
shows that item's normal detail pane with the keyword highlighted; double-click, or right-click → *Show in its own table*,
jumps to it (for a log line, to that line of the log). The filter box above the table narrows the results further, and
results can be tagged with the **Tag** button, so "find everything that mentions X, tag it, then delete the tagged items" is
one workflow. Log-line results cannot be tagged. At most 20,000 results are kept.

Not searched: the bytes of IndexedDB blob files (the *Blobs* tab lists them by name only), cache and other folders as a
whole, and unparsed files over 64 MiB; file names are always covered through the Inventory. Text that is compressed or
encrypted inside a file (for example encrypted cookie values) cannot match.

## Cases

A **case** is one SQLite file (`.tscase`) holding everything parsed from one examination, so
it can be reopened instantly, copied or moved without the source folder.

* **File → New case…** asks for the case name, number, examiner, notes, the source folder and
  where to save the case file, parses the folder, then asks which source files to embed.
  *File → Open case…* (Ctrl+Shift+O) reopens it; *Save case as…* saves a folder you opened
  without a case, or makes a copy of an open case; *Case details…* edits the metadata.
  *Open Teams data folder…* still gives a quick look without creating a case.
* While a case is opening the window shrinks to a compact loading page (logo, case name, number, examiner, location,
  size, creation time, source folder, and a progress bar with a Cancel button) instead of the launcher with its buttons,
  and grows back, centred, when the case is ready. If opening fails or is cancelled the launcher returns.
* **Always saved**: every parsed table, the raw IndexedDB / LevelDB records (all versions and
  states), the artifact inventory, log summaries, the overview and your tags. Tables, transcripts, raw
  records, PDF and CSV export work with no source files at all.
* **Optionally embedded** (chosen after parsing, with sizes shown; the web cache is off by
  default because it is the largest): the raw source files, compressed in 8 MiB chunks with a
  SHA-256 recorded for each. They are used in preference to the original folder, so the hex
  view, SQLite / JSON / text viewers, log text and search, IndexedDB blob previews and cached
  web bodies keep working offline. Without them those views need the original folder.
  For the sample (1.3 GB of sources): parsed data only ≈ 200 MB; with everything but the web
  cache ≈ 300 MB more; with everything ≈ 860 MB.
* **Log file**: every case has a log, saved next to the case file as `<case file name>.log` (for example
  `Test.tscase.log`), so it travels with the case. It records opening, parsing, saving and exporting, warnings (records
  that could not be decoded, files that could not be read, a MANIFEST that could not be used) and the full details of any
  error. Repeated problems of one kind are listed for the first 20 and then only counted. The log is appended to across
  sessions (rotated at 5 MB, two older files kept). Until a case file exists, for example while a folder is being parsed
  for a new case, messages are held in memory and written to the log when the case is saved. If the case's folder cannot
  be written to, the log is kept in `%APPDATA%\digitalsleuth\teamsleuth\logs` instead and the log window says so. Error
  messages offer *View log* and *Show log folder*, and **Help → View log…** shows the log at any time, with copy and save
  buttons; the Overview page lists the log file's location. The log holds file paths and record names, so treat it as part
  of the case when sharing it.
* Temporary copies (SQLite snapshots, extracted embedded files) are kept in `%TEMP%\teamsleuth_*` folders, each marked
  with the process that owns it. They are removed when the case is closed, and any left behind by a crash are removed
  the next time the program starts, as long as the program that made them is no longer running.
* The case file is opened read-only, and a save writes to `<name>.tscase.partial` and
  renames it, so a cancelled or failed save leaves nothing behind. Embedded files are extracted
  on demand to a temporary folder that is removed when the case is closed.
* The file is plain SQLite (`meta`, `dumps`, `records`, `rows`, `sources`, `source_chunks`, and `audit` once something
  has been recorded); record and row data are JSON, so `json_extract(data, '$.title')` works in any SQLite browser.
  Values that JSON cannot hold (bytes, `undefined`, tuples, sets) are stored as `{"$t": …}` tags.
* **Compress the parsed data** (a tick box in the save dialog, off by default) stores each record and table row as zlib
  data instead of JSON text. On the development sample the parsed part drops from 205 MB to 108 MB; saving takes about
  2 s longer and opening about 0.5 s longer. The price is that the tables can no longer be read in an SQLite viewer
  (`data` is binary; decompress it with zlib first), and the case is marked format 2, so an older version of the program
  refuses it with a clear message. Tags, saved searches and the audit trail stay readable text, embedded source files are
  compressed either way, and *Verify case* works the same. Cases made from a compressed case (sanitized or tagged-item
  cases) are compressed too; a copy made with *Save a copy* is byte-identical.

### Integrity and the audit trail

**File → Verify case…** checks a saved case and shows (and logs) the result, which you can copy or save as text:

* **Case file SHA-256**, as it was when the check began. Note it down to prove later that the file has not changed; it
  changes whenever tags, details or the audit trail are edited, so it is a snapshot, not a fixed value.
* **Database structure**: SQLite's own `quick_check`.
* **Parsed contents**: one SHA-256 over every dump, raw record and parsed row is recorded in the case when it is saved
  (`content_sha256` in `meta`) and recomputed here. Tags and case details are left out because they are meant to be
  edited. Cases saved by older versions have no such checksum; they get a note instead of a failure.
* **Embedded files**: each one is decompressed and its size and SHA-256 compared with the values recorded when it was
  embedded, so a damaged or swapped source file is found.
* **Audit trail**: see below.

The **audit trail** (View → Audit trail…) is an append-only list stored in the case (`audit` table) of what was done
with it, by whom (Windows user and computer name) and when (UTC): the case being opened, saved, copied or verified;
folders parsed; every tag created, applied, removed, renamed, merged, recoloured or deleted (with the affected item keys),
and every note added, edited or removed (with its text);
searches (what was asked, where, how many results, including the cache-body and log searches); CSV, PDF, report,
cache-body and blob exports; details edited (the notes text itself is not copied into the trail); time-zone changes; and
the creation of sanitized or tagged-item cases, which start their own trail. *Save as CSV…* in the audit window exports
it. Entries are also written to the log.

Each entry carries a checksum chained to the one before it, starting from the case's content checksum, so *Verify case*
reports an entry that was changed, removed from the middle, or inserted. This makes tampering evident, not impossible:
anyone able to edit the file and recompute the chain can rewrite the trail, and the last entries can be cut off without
a trace. Keep the SHA-256 of the case file (or a copy of the trail) somewhere else if that matters. Entries made before
a case has a file wait in memory and are written when it is saved; while a long task is running they wait for it to
finish so the file is never changed during a copy or save. Viewing is not recorded (opening a table, selecting a row),
nor is copying rows to the clipboard.

### Several folders in one case

*File → New case…* has a **More folders** list under *Source folder*: add other extracted folders (another computer's
or another user's profile) and they are discovered and parsed together into one case. In the inventory each artifact's
path is prefixed with the name of the folder it came from (numbered if two folders share a name), and the Overview lists
the additional folders. The first folder decides whose point of view the conversations use (the “me” side of the
transcripts); records of the other profiles are shown with their own names. Folders that repeat or overlap are refused.
Everything is parsed in one pass, so the large stores of all folders benefit from parallel parsing. This is a first
version: items present in several profiles (the same group chat seen from two computers) appear once per source, with
their source files in the detail pane, and are not merged into one row.

### Comparing two acquisitions

**File → Compare with another case…** asks for a saved case to use as the **baseline** (for example the same profile
acquired earlier) and compares it with the case that is open, which is treated as the later one. The **Differences**
page (under *Compare* in the sidebar) lists one row per item: **Added** (only in the open case), **Removed** (only in the
baseline: something that was deleted or aged out between the two acquisitions) or **Changed**, with the type, time, who,
item and context, and a *What changed* column such as `content: old text → new text`. Select a row to see the baseline
and current values side by side (or the item's fields for an added or removed one); *Show in its own table* jumps to an
added or changed item in this case. The filter box, sorting and *Export CSV…* work as on any table, and the page is
replaced by the next comparison; it is not stored in the case. The comparison is written to the audit trail.

Items are matched by what identifies them, not by position: messages by conversation and message ID, conversations by ID,
people by MRI / object ID, calls by call ID, web cache entries by URL, log files by name, and calendar entries, files,
activity, reactions, read markers and app events by their time, name and participants. An item present in both is
**Changed** when any of its meaningful fields differ, including a message that gained an edit or deletion time, lost an
older version, or has new reactions. Fields that change just by using Teams (read state, last seen, the record's own
current / historical state, source offsets) are ignored, so two acquisitions of an untouched profile compare as identical:
the development sample compared with its own saved copy gives no differences. The Timeline is not compared because it is
built from the other tables, and cache files with no surviving entry (no URL) cannot be matched across acquisitions and are
left out. To compare a raw folder, open it and save it as a case first.

## Tags

Rows can be tagged with your own labels. There are no built-in tags; you create whatever you need.

* In any table that supports tagging, select one or more rows (Ctrl / Shift-click) and use the **Tag** button
  or right-click → **Tag**. Pick an existing tag to apply it (or take it off again), or choose **New tag…**, which asks for the
  name (required: OK stays disabled until something is typed) and, optionally, a color, with a live preview of the bubble.
  A tag name is matched without regard to case. The last column of the table, **Tags**, lists the tags of every row,
  is sortable, and is included in *Export CSV…*. Drag it elsewhere if you prefer; that position is remembered, and
  *Reset columns* puts it back at the end.
* Each tag shows as a rounded bubble in the **Tags** column, and can have its own color: **Tags → Manage tags…**, select a
  tag and use **Color** to pick one of the presets, a custom color, or *No color* (a neutral bubble). The colors are saved
  with the tags in the case file, follow a tag when it is renamed, show as small swatches in the Tags menu, and are kept
  by *Export tagged items to a new case…* and *Delete tagged items…*.
* The **Tags** column starts compact: wide enough for its title with the sort arrow, or for one small dot in the tag's
  color per tag on the most-tagged row of that page, whichever is larger (hover a dot to see the tag's name). Drag the
  column edge wider to show the tags as named bubbles (the ones that do not fit stay dots); that width then stays put for
  the session. Double-click the edge, or use *Reset columns*, to go back to the compact width. The column can never be
  made narrower than that, so no tag disappears.
* As soon as a tag exists a **Tags** menu appears. Tick one or more tags there and every taggable table shows only
  the rows that carry any of the ticked tags (the menu stays open so several can be ticked in a row); *Items must have
  all the selected tags* switches to rows that carry every ticked tag, and *Show all items* clears the filter. The
  status bar shows which tags are filtering. *Manage tags…* renames, merges and deletes tags.
* Taggable tables: all Communication, Evidence and Timeline tables, Web cache, Raw records, Blobs, the log file list
  and Inventory. Each table keeps its own tags: tagging a message does not tag the same message in the Timeline.
* **Notes**: right-click a row (or use the Tag button) with a single row selected and choose **Add note…** / **Edit note…**
  to write your own free text about that item (up to 20,000 characters; clearing the text removes the note). The note is
  shown in a highlighted block at the top of the item's detail pane, as the **Note** column just before **Tags** (sortable,
  searchable, and included in *Export CSV…*), and on the **Notes** page under *Tags* in the sidebar, which lists every
  item that has a note whether or not it is tagged (double-click to jump to the item; right-click → *Edit note…*). Notes
  are stored with the tags in the case file, so they are saved as you type them, follow the item into *Export tagged items
  to a new case…* and *Delete tagged items…* (the note of an item that is removed goes with it, so a sanitized case never
  keeps a remark about something that was deleted), appear in the **Note** column and the item details of the tagged-items
  report, and are found by the whole-case search (the match reads “Note: …”). Each note added, edited or removed is
  written to the audit trail together with its text. A note belongs to the row of one table, like a tag: a note on a
  message is not shown on the same message in the Timeline. Items need a tag, as before, to be included in the report.
  Column layouts you had saved for tables are reset once, because the tables gained the Note column.
  Log lines, the SQLite viewer and the hex view are not taggable yet.
* **Tagged items** (sidebar, under *Tags*) lists every tagged item of every table in one place, with common columns:
  Tags, Type (which table it comes from), Time, Who, Item (the main text, such as a message, a file name or a URL),
  Context (conversation, origin or source) and State. Selecting a row shows that item's normal detail pane; double-click
  it, or right-click → *Show in its own table*, to jump to the item in its table (any filters that hide it are cleared).
  The Tags menu filter applies here too, and right-click → *Remove all tags from the selected items* untags several
  rows at once. Columns can be moved, hidden and exported like in any table.
* Tags belong to the case: they are saved in the case file, and once a case is saved or opened every change to the
  tags is written to it straight away. Tags on a folder opened without a case are kept only until it is closed or a
  case is saved.

### Sanitizing a case and exporting tagged items

The **Tags** menu has two actions that work across all taggable tables at once. Both ask which tags to use (any /
all of the ticked tags), show how many items of each kind are affected, and then write a **new case file**. The case
that is open is never changed, so the original stays complete.

* **Delete tagged items…** writes a copy of the case without those items, for example to hand a case to another
  investigator after removing everything tagged *irrelevant*. Besides the tagged items it also removes the messages
  and every other version of a removed conversation, every other item built from the same source record as a removed
  item (reactions, timeline rows, files, calls … of a removed message), the raw records behind them, and the records,
  blobs and log entries of a removed inventory file. The preview shows these counts before anything is written. The
  identity directory is rebuilt from the records that remain. The tags used for the deletion are not carried over; other
  tags are.
* **Export tagged items to a new case…** writes a case that contains only the tagged items. Optionally it also includes
  the messages of exported conversations, and the raw records the exported items were built from (these can hold other
  items too, so they are off by default; without them the *Raw record* and *Provenance* panes of an exported item are empty).
* The new case never embeds source files (they hold everything), so views that read the original files (hex view,
  cached bodies, log text, blob previews) show nothing for whoever opens it without the original folder.
* Not edited: text in a remaining row that merely mentions a removed item, for example a conversation's last-message
  preview, and the overview. Review the new case before sharing it. The notes of the new case record what was removed
  or exported, which tags were used, and when.

### Report of tagged items

**Tags → Create a report of tagged items…** writes a document of everything you tagged, as an **HTML page** (one
self-contained file that opens in any browser) or a **PDF**. Choose the tags to include (the ticked tags of the Tags
menu filter are the default), whether to add the full details of every item, and whether to hash the source files.

The report contains:

* the case name, number, examiner and notes, the source folder, the case file and its SHA-256, when and by what the
  report was made, and the time zone in use (it follows **View → Time zone**, and the column title says so);
* a summary of the items per tag and per table;
* one section per tag, with the tag's color, listing every item with its number, type, time, who, text, context and
  state, the item's other tags, and references to its source files; an item with several tags appears in each section
  and keeps one number;
* optionally **Item details**: the same detail view you see in the program for each item (message fields, cache headers
  and a decoded preview, call details, the raw record …), with images embedded;
* **Source files**: the LevelDB, cache, blob and log files the items were read from, with size and **SHA-256**
  (the stored hash for files embedded in the case), and which items used each file. Files that can no longer be read are
  listed as not available.

The report is built in the background with a progress bar and Cancel. It is always light-colored for printing, and the
source data is only read. The details option makes the file much longer (about 19 MB for 130 items on the development
sample, because every item includes its raw record).

## Record states

LevelDB does not overwrite data in place, so older versions often survive. Every record
carries a state, shown in colour in all tables and filterable with the state selector:

* **current** – newest version of the key
* *historical* – an older version that has not been compacted away (for example before an edit)
* **deleted** – the last value before a deletion marker was written
* **tombstone** – the deletion marker itself

The *Provenance* section of every detail pane lists the LevelDB sequence number and the files
the record was found in. A *Flags* entry `orphaned-file` marks records that exist only in
LevelDB files that are no longer referenced by the MANIFEST.

## Notes and limitations

* **Classic Teams and newer Teams versions.** This program was written against new Teams (WebView2) and one real
  extraction of it. It does **not** interpret classic (Electron) Teams: there is no conversation, message or people
  extraction for it, because that needs a real classic sample to get right and none was available. Instead of failing
  silently, the Overview shows a **Warnings** list (and the log records each one) when the data looks unfamiliar:
  a database named `skypexspaces-…` with 20 or more records (classic Teams); conversation or message records that
  produced no conversations or messages; most messages without a time stamp; Teams data stores whose names were not in the
  development sample (a newer Teams version, listed with their record counts); and V8 serialization formats newer than 16.
  The development sample gives no warnings. The records of anything not interpreted are still in *Raw records*, *Search*
  and the *Web cache*. If you have a classic Teams extraction you can share, interpreting it would be the next step.

* **V8 serialization format 16.** dfindexeddb 20260210 only accepts V8 formats up to 15, but
  current WebView2 builds write 16. On the development sample the stock library returned just
  39 of the 14,057 object-store records of `teams.microsoft.com` (and 103 of 4,057 for the
  SharePoint store); everything else was skipped with an "Unsupported header" message on stderr.
  This tool raises the library's accepted version at import time (`teamsleuth/idb.py`) and tags
  those records `v8-format-16`. All records then decode without errors and the content (text,
  nested objects, dates, numbers) checks out, but format 16 is newer than the library's tested
  range, so spot-check anything that matters against the original application.
* **Parsing in several processes.** The IndexedDB decoding is pure Python and bound to one core, so a folder with several
  large IndexedDB stores (the usual case: `teams.microsoft.com`, SharePoint, the web storage partitions) is parsed with up
  to six worker processes, one store each, while small stores are read in the main process. On the development sample
  (16 logical cores) the parse of the sources drops from about 20 s to about 11 s; it cannot go below the time of the
  largest single store (8 s here), and the web cache and the Teams interpretation that follow stay on one core. The result
  is identical to a single-process parse: the same dumps in the same order, and values that JavaScript stores as sets are
  now always written in a fixed (sorted) order, which also makes repeated parses of the same folder produce the same case.
  Warnings and skipped-record notes from the workers are replayed into the log in source order. Turn it off under
  **File → Parse large sources in several processes** (remembered between sessions) if memory is tight; a folder with fewer
  than two large stores, or a computer where the worker processes cannot start, is parsed in the main process
  automatically, with a log line saying so. Cancel stops the workers.
* **Nothing is dropped.** Records that fail to decode are kept with the error text and a hex
  preview. Blob-wrapped values are resolved through the `.blob` directory; missing blob files are
  reported rather than skipped.
* **Web cache.** The HTTP cache is read directly from its block files, so entries whose blocks
  are no longer allocated are recovered too (state *deleted*). External body files (`f_xxxxxx`) with no
  surviving cache entry are listed as `(no entry)` rows, with the type sniffed from the content and the
  file's modified time as the timestamp; on the development sample these were 737 files (about
  128 MB, including chat screenshots) next to 341 live entries. Script-cache names are resolved to
  URLs through the Service Worker database. Not parsed: Code Cache (V8 bytecode) and GPU / shader caches.
* Identical records that exist in several LevelDB files (typical after a compaction) are shown
  once; different versions of a key are kept separate.
* Timestamps are stored and shown in UTC by default. **View → Time zone** switches every table, detail pane, transcript,
  PDF, copy, CSV export and search to this computer's local time (daylight saving is applied for each date, using the
  computer's own rules) or to a fixed offset from UTC−12:00 to UTC+14:00 (including the :30 and :45 zones). The choice is
  remembered, the status bar always shows it ("Times: UTC-05:00"), column titles such as *Time (UTC)* become
  *Time (UTC-05:00)*, and exports and transcripts say which zone they use. Sorting is always chronological, and searching
  matches the times as shown. The case file itself is never changed. Two limits: times typed inside message text, and the
  read-marker times written inside a Timeline summary, are not converted, and dates before 1970 stay in UTC in local-time
  mode.
* Opening a case only prepares its tables; each table is sorted, laid out and its first row rendered the first time you
  open it (a fraction of a second, about 0.6 s for the 22,000-row Raw records table on the development sample). Search,
  tagging and the Tagged items page work on the data directly, so they do not depend on a table having been visited.

