<p align="center"><img src="teamsleuth/assets/lockup_dark.png" alt="TeamSleuth" width="560"></p>

# TeamSleuth

A PyQt6 application for forensic analysis of Microsoft Teams data: the new Teams (WebView2) desktop app, and Teams on
the web in Chromium browsers, Firefox and Safari. Source data is only ever read.

## Installation

Only needed to run from source (see [Usage](#usage) for the executables). Requires Python 3.10 or newer. From the
project folder:

```bash
pip install "PyQt6>=6.11" python-snappy cramjam zstd brotli --only-binary :all:
pip install "dfindexeddb>=20260210" --no-deps
pip install . --no-deps
```

Install in this order: `dfindexeddb` pins older compression packages that fail to build on most systems. `pip check`
reporting those pins as a mismatch is expected. Older versions of `dfindexeddb` silently miss most of the data.

## Usage

Download the executable for Windows, macOS or Linux from the Releases section and run it; no installation is needed.

If you installed from source instead:

```bash
teamsleuth [folder-or-case-file]
```

or `python teamsleuth.py [folder-or-case-file]` without installing the package.

1. **Open data.** *File → Open Teams data folder…* for a quick look, or *File → New case…* to save one. Any folder that
   holds Teams data works, including a profile, a whole drive or a mounted image; for a drive or `Users` folder you are
   asked which users to parse. Folders and case files can also be dropped onto the window.
2. **Review.** Pick a view in the sidebar. Tables can be sorted, filtered by column, date range and record state, and
   exported to CSV. Check the **Warnings** button on the Overview before relying on a case.
3. **Search.** *Ctrl+Shift+F* searches the whole case.
4. **Tag and note** items, from the *Tag* button or the right-click menu.
5. **Report and export.** *File → Create case report…*, *Tags → Create a report of tagged items…* (HTML or PDF),
   conversation PDFs and *File → Export all tables*.

Case files (`.tscase`) are single SQLite files that reopen without the source folder. Source files can optionally be
embedded in them.

## Capabilities

**Sources**

* New Teams desktop app on Windows and macOS
* Teams in Chromium browsers (LevelDB and SQLite storage), Firefox and Safari
* Several users, folders or computers in one case, each kept apart as its own data source
* Classic (Electron) Teams is not interpreted

**Artifacts**

* **Communication:** conversations with transcripts, messages, reactions, notifications, calls, meetings, calendar,
  people, contacts, team tags and tabs
* **Content:** files, links, downloads, app visits, Loop and Notes text, adaptive cards, and Whiteboards (including a
  drawn board view)
* **Activity:** timeline, activity feed, read markers, search history, sync history, log events and presence
* **Source data:** web cache, raw records, blobs, client logs, sign-in tokens, and SQLite, JSON and hex viewers

**Recovery**

* Older versions and deleted records where the storage still holds them, each marked with its state: current,
  historical, deleted, tombstone, recovered or unverified
* Checksum verification of LevelDB data

**Case handling**

* Search across tables, raw records, blobs, cached pages, logs and other files, with phrases, keyword lists and
  regular expressions
* Tags and notes
* Hash-chained audit trail and case verification
* Comparison of two acquisitions
* Adding folders, and removing data sources or items from a case
* Warnings before readable sign-in tokens or private keys are saved or exported
