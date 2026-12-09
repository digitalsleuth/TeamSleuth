"""Builds the HTML of the Overview page: the case details, the findings, the data sources and the inventory."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from teamsleuth import addfolder, columns as cols, credentials, discover, firefox, log, origins, sources, zone
from teamsleuth.profiles import NO_DATA_DETAIL, data_source
from teamsleuth.addfolder import ACCOUNT_INFO, NO_DETAILS, SOURCE_KEY, source_lines
from teamsleuth.aliases import Rows
from teamsleuth.casefile import MISSING_NOT_COLLECTED_KEY
from teamsleuth.idb import DAMAGED_FLAG, RECOVERED, UNVERIFIED
from teamsleuth.links import FILE_SCOPE, FILE_SEPARATOR, Link, SOURCES_SCOPE, selection
from teamsleuth.render import Colors, cell, esc, kv_table
from teamsleuth.schema import PROBLEMS_HEADING, PROBLEM_COLUMNS, UNREAD_HEADING, ordered_problems, schema_warnings, unread_files
from teamsleuth.scheme import STATE_COLORS
from teamsleuth.util import human_size, norm_path, path_of, shorten, tail_path

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

CREDENTIAL_FLAGS = {credentials.INFO_KEY: credentials.FLAG, credentials.KEY_INFO_KEY: credentials.KEY_FLAG}
RAW_COUNT_RE = re.compile(r"([\d,]+) raw record\(s\)")
SOURCE_INFO_KEYS = frozenset({"Source folder", addfolder.SOURCES_KEY, *ACCOUNT_INFO})
SOURCES_LINK_TEXT = "Details of each data source"
SOURCES_NOTE = "The folder each data source was read from, a nickname if one was given (Report details), and the account details found for it."
MISSING_FINDING = "Missing threads (index traces)"
UNREAD_COLUMNS = ("File", "Folder", "In use", "Records read", "Why")
UNREAD_FOLDER_PARTS = 3
UNREAD_ERROR_LIMIT = 400
IN_USE_TEXT = {True: "<b>yes</b>", False: "no", None: "unknown"}


def case_pairs(case: TeamsCase) -> list[tuple[str, Any]]:
    """List the details of the case as labels and values, leaving out the empty ones."""
    if not case.meta:
        return []
    count, size = sources.summary()
    if count:
        stored = f"{count:,} source files embedded ({human_size(size)} before compression)"
    elif case.meta.get("path"):
        stored = f"not embedded — views of raw files need the original folder ({case.root})"
    else:
        stored = ""
    pairs = [
        ("Case", case.meta.get("name")),
        ("Case number", case.meta.get("number")),
        ("Examiner", case.meta.get("examiner")),
        ("Report author", case.meta.get("author")),
        ("Organization", case.meta.get("organization")),
        ("Notes", case.meta.get("notes")),
        ("Case file", case.meta.get("path")),
        ("Case file created (UTC)", case.meta.get("created_utc")),
        ("Source files", stored),
        ("Log file", log.path()),
    ]
    return [(label, value) for label, value in pairs if value]


def anchor(link: Link) -> str:
    """Write a link as HTML."""
    return f"<a href='{esc(link.url)}'>{esc(link.text)}</a>"


def linked(warning: Iterable[Any]) -> str:
    """Write a warning made of texts and links as HTML."""
    return "".join(anchor(part) if isinstance(part, Link) else esc(part) for part in warning)


def unread_html(entries: Rows, colors: Colors) -> str:
    """Write the table of the files that could not be read."""
    rows: list[str] = []
    for item in entries:
        name = anchor(Link(item["name"], FILE_SCOPE, "hex", item["path"])) if item["path"] else esc(item["name"])
        count = "" if item["records"] is None else f"{item['records']:,}"
        if item["records"]:
            count = anchor(Link(count, "raw", "file", f"{item['folder']}{FILE_SEPARATOR}{item['name']}"))
        reason = re.sub(rf" in \S.*{re.escape(item['name'])}", "", item["error"])
        cells = (name, esc(tail_path(item["folder"], UNREAD_FOLDER_PARTS)), IN_USE_TEXT[item["in_use"]], count, esc(shorten(reason, UNREAD_ERROR_LIMIT)))
        rows.append("".join(f"<td valign='top' style='padding-right:12px'>{value}</td>" for value in cells))
    head = "".join(f"<th align='left' style='color:{colors['dim']};padding-right:12px'>{title}</th>" for title in UNREAD_COLUMNS)
    return (
        f"<h3 style='color:{colors['accent']}'>{UNREAD_HEADING}</h3><table cellspacing='0' cellpadding='2'><tr>{head}</tr>{''.join(f'<tr>{row}</tr>' for row in rows)}</table>"
        f"<p style='color:{colors['dim']}'><b>In use: no</b> means the database's MANIFEST no longer lists the file. It is a leftover that the live database does not depend on, "
        "but any older or deleted records it held and that were not read are missing from this case. Click a file name to view it in hex.</p>"
    )


def problems_html(case: TeamsCase, colors: Colors) -> str:
    """Write the table of the files that had a problem."""

    def under_root(path: str) -> str:
        """Write a path from the source folder when it is inside it."""
        return str(path_of(path).relative_to(case.root)) if case.root and path_of(path).is_relative_to(case.root) and path_of(path) != path_of(case.root) else path

    rows = "".join(
        "<tr>" + "".join(f"<td valign='top' style='padding-right:12px'>{esc(value)}</td>" for value in (item["problem"], under_root(item["path"]), item["reason"])) + "</tr>"
        for item in ordered_problems(case.file_problems)
    )
    head = "".join(f"<th align='left' style='color:{colors['dim']};padding-right:12px'>{title}</th>" for title in PROBLEM_COLUMNS)
    return (
        f"<h3 style='color:{colors['accent']}'>{PROBLEMS_HEADING}</h3><table cellspacing='0' cellpadding='2'><tr>{head}</tr>{rows}</table>"
        f"<p style='color:{colors['dim']}'>Paths inside the source folder are written from it.</p>"
    )


def info_markup(key: str, value: Any) -> str:
    """Write a piece of case information as HTML, with links to the records it counts."""
    text = zone.convert(cell(value))
    parts = source_lines(text) if key.startswith(SOURCE_KEY.partition("{")[0]) else [text]
    found = "<br>".join(map(esc, parts))
    marked = CREDENTIAL_FLAGS.get(key)
    if marked and text.startswith("Found in "):
        found = RAW_COUNT_RE.sub(lambda count: anchor(Link(count.group(0), "raw", "flag", marked)) if count.group(1) != "0" else count.group(0), found, count=1)
    return found


def source_entries(case: TeamsCase) -> list[dict[str, Any]]:
    """List the data sources of the case with their folder, nickname and account details."""
    nicknames = origins.for_case(case).nicknames
    if not case.accounts:
        details = [(name, case.info[name]) for name in ACCOUNT_INFO if name in case.info]
        folders = {data_source(dump.path, case.root)[0] for dump in case.dumps}
        only = folders.pop() if len(folders) == 1 else None
        folder = norm_path(only) if only and only.is_relative_to(norm_path(case.root)) else case.root
        return [{"name": "", "folder": folder, "nickname": nicknames.get("", ""), "details": details}]
    entries: list[dict[str, Any]] = []
    for label in sorted(case.accounts, key=str.lower):
        folder, details = case.accounts[label].get("folder") or "", []
        for line in source_lines((case.info or {}).get(SOURCE_KEY.format(label), "")):
            name, separator, value = line.partition(": ")
            if separator and name in ACCOUNT_INFO:
                details.append((name, value))
            elif line != NO_DETAILS and not folder:
                folder = line
        if case.accounts[label].get("empty"):
            details.append(("Data", NO_DATA_DETAIL))
        entries.append({"name": label, "folder": folder, "nickname": nicknames.get(label, ""), "details": details})
    return entries


def sources_summary(case: TeamsCase) -> str:
    """Write a short list of the data sources as HTML."""
    lines: list[str] = []
    for entry in source_entries(case):
        text = f"{entry['name']} — {entry['folder']}" if entry["name"] else entry["folder"]
        lines.append(esc(f"{text} (“{entry['nickname']}”)" if entry["nickname"] else text))
    return "<br>".join([*lines, anchor(Link(SOURCES_LINK_TEXT, SOURCES_SCOPE, "all"))])


def sources_html(case: TeamsCase, colors: Colors) -> str:
    """Write the details of each data source as HTML."""
    sections: list[str] = []
    for entry in source_entries(case):
        title = entry["name"] or "This case’s data source"
        title += f" (“{entry['nickname']}”)" if entry["nickname"] else ""
        pairs = [("Folder", entry["folder"]), *(entry["details"] or [("Account details", NO_DETAILS)])]
        sections.append(f"<h3 style='color:{colors['accent']}'>{esc(title)}</h3>{kv_table(pairs, colors)}")
    return f"<h2>Data sources</h2><p style='color:{colors['dim']}'>{esc(SOURCES_NOTE)}</p>{''.join(sections)}"


def legend_html(colors: Colors) -> str:
    """Write the legend of the record states as HTML."""
    shades = {state: f"color:{colors.get(state, color)}" for state, color in STATE_COLORS.items()}
    return (
        "<p><b>Record states</b><br><b>current</b> — newest version of a key<br>"
        f"<span style='{shades['historical']}'><i>historical</i></span> — an older version still stored: one LevelDB has not yet compacted away, or one an SQLite write-ahead log still shows (e.g. before an edit)<br>"
        f"<span style='{shades['deleted']}'>deleted</span> — the last version before a deletion marker was written<br>"
        f"<span style='{shades['tombstone']}'>tombstone</span> — the deletion marker itself<br>"
        f"<span style='{shades['recovered']}'>recovered</span> — a stored value read from a page that no rebuilt state of an SQLite database holds, so where it belongs among the other versions is not known<br>"
        f"<span style='{shades['unverified']}'>unverified</span> — decoded from data that failed its checksum, or that could not be checked or proven whole, so it may be altered, wrong or from somewhere else, and where it belongs among the other versions is not known</p>"
    )


def warnings_html(case: TeamsCase, colors: Colors) -> tuple[int, str]:
    """Give the number of warnings and the HTML that lists them."""
    found = schema_warnings(case)
    if not found:
        return 0, ""
    return len(found), f"<h3 style='color:{colors['warn']}'>Warnings</h3><ul>{''.join(f'<li>{linked(warning)}</li>' for warning in found)}</ul>"


def overview_html(case: TeamsCase, colors: Colors) -> str:
    """Write the Overview page as HTML."""
    flags = Counter(flag for dump in case.dumps for record in dump.records for flag in record.flags)
    states = Counter(record.state for dump in case.dumps for record in dump.records)
    v8_flags = {flag: count for flag, count in flags.items() if flag.startswith("v8-format-")}
    errors = sum(1 for dump in case.dumps for record in dump.records if record.error)
    kinds = Counter(item.kind for item in case.artifacts)
    sizes: Counter[str] = Counter()
    for item in case.artifacts:
        sizes[item.kind] += item.size
    inventory = [(discover.KIND_LABELS.get(kind, kind), f"{count} item(s), {human_size(sizes[kind])}{' — parsed automatically' if kind in discover.AUTO_KINDS else ''}") for kind, count in sorted(kinds.items())]
    counts = [(title, f"{len(getattr(case, attribute)):,}") for attribute, title, _ in cols.TABLES]

    def drill(count: int, kind: str, value: str = "", text: str = "") -> str:
        """Write a count, as a link to the records it counts when it is not zero."""
        shown = text or f"{count:,}"
        return anchor(Link(shown, "raw", kind, value)) if count else shown

    def counted(kind: str) -> int:
        """Count the records a link of a kind selects."""
        accepts = selection(Link("", "raw", kind).url)[2]
        return sum(1 for dump in case.dumps for record in dump.records if accepts(record))

    findings = [
        ("Records parsed", f"{sum(states.values()):,} — current {states['current']:,}, historical {drill(states['historical'], 'state', 'historical')}, deleted {drill(states['deleted'], 'state', 'deleted')}, deletion markers {drill(states['tombstone'], 'state', 'tombstone')}" + (f", recovered {drill(states[RECOVERED], 'state', RECOVERED)}" if states[RECOVERED] else "")),
        ("Newer V8 serialization format", ", ".join(f"{name.split('-')[-1]}: {drill(count, 'flag', name, f'{count:,} records')}" for name, count in sorted(v8_flags.items())) or "none"),
        ("Records that could not be decoded", drill(errors, "errors")),
        ("Records only in obsolete LevelDB files", f"{drill(flags['orphaned-file'], 'flag', 'orphaned-file')} (files not referenced by the MANIFEST — often leftover from compaction; may hold deleted data)"),
        ("Records read only from damaged files", f"{drill(flags[DAMAGED_FLAG], 'flag', DAMAGED_FLAG)} (from files that could not be read in full)"),
        ("Unverified records", f"{drill(states[UNVERIFIED], 'state', UNVERIFIED)} (decoded from data that failed its checksum, or that could not be checked or proven whole)"),
        (
            MISSING_FINDING,
            esc(case.info[MISSING_NOT_COLLECTED_KEY])
            if MISSING_NOT_COLLECTED_KEY in case.info
            else esc(firefox.NEVER_MISSING)
            if firefox.missing_note(case.dumps) == firefox.NEVER_MISSING
            else " ".join(
                filter(
                    None,
                    [
                        f"{anchor(Link(f'{len(case.missing_threads):,}', 'missing_threads', 'all')) if case.missing_threads else '0'} (threads that leftover index entries name, whose record and messages were not found; not messages)",
                        esc(firefox.missing_note(case.dumps)),
                    ],
                )
            ),
        ),
        (
            "Blob-wrapped values",
            f"{drill(counted('blob_decoded'), 'blob_decoded')} decoded from external blob files; {drill(flags['blob-missing'], 'flag', 'blob-missing')} record(s) whose blob file is missing; "
            f"{drill(counted('blob_failed'), 'blob_failed')} whose blob file could not be decoded",
        ),
    ]
    unread = unread_files(case)
    needed = sum(1 for item in unread if item["in_use"] is not False)
    findings.append(
        (UNREAD_HEADING, f"{len(unread):,} — {f'{needed:,} in use, or possibly in use, by its database' if needed else 'none in use by its database'} (listed below)" if unread else "none")
    )
    caches: defaultdict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for row in case.cache_entries:
        summary = caches[row["cache"].split(":")[0]]
        summary[0] += 1
        summary[1] += row["body_size"]
        summary[2] += row["state"] == "deleted"
    cache_summary = [(kind, f"{count:,} entries, {human_size(size)} of bodies, {recovered:,} unreferenced / recovered") for kind, (count, size, recovered) in sorted(caches.items())]
    heading = f"color:{colors['accent']}"
    about = [
        *((key, info_markup(key, value)) for key, value in case_pairs(case)),
        ("Data sources", sources_summary(case)),
        *((key, info_markup(key, value)) for key, value in case.info.items() if key not in SOURCE_INFO_KEYS and not key.startswith(SOURCE_KEY.partition("{")[0])),
    ]
    return (
        f"<h2>Microsoft Teams artifact analysis</h2>{kv_table(about, colors, markup=True)}"
        f"{legend_html(colors)}"
        f"<h3 style='{heading}'>Extracted data</h3>{kv_table(counts, colors)}"
        f"<h3 style='{heading}'>Analyst notes</h3>{kv_table(findings, colors, markup=True)}<p style='color:{colors['dim']}'>Click an underlined item to see those records.</p>"
        f"{unread_html(unread, colors) if unread else ''}"
        f"{problems_html(case, colors) if case.file_problems else ''}"
        f"<h3 style='{heading}'>Artifact inventory</h3>{kv_table(inventory, colors)}"
        f"<h3 style='{heading}'>Browser caches (Web cache tab)</h3>"
        f"{kv_table(cache_summary, colors) if cache_summary else '<p>No cache entries found.</p>'}"
        "<p>Entries of code caches and graphics caches are listed in the Web cache tab with the others. The compiled scripts and shaders inside them are not interpreted.</p>"
    )
