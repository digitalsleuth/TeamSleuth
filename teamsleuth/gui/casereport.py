"""Writes the report of a whole case: its details, warnings, sources, contents, senders and the files it was read from."""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from teamsleuth import audit,discover, firefox, missing, notifications, origins, sources, zone
from teamsleuth import columns as cols
from teamsleuth.addfolder import NO_DETAILS, source_lines
from teamsleuth.aliases import Cancel, Progress, Row, Rows
from teamsleuth.casefile import MISSING_NOT_COLLECTED_KEY
from teamsleuth.gui.models import state_of
from teamsleuth.gui.report import NOT_AVAILABLE, TABLE, add_sources, case_pairs, document, entered_notes, hash_files, info_table, item_sections, prepared_by, used_tags
from teamsleuth.gui.results import SPECS
from teamsleuth.gui.views import one_per_conversation
from teamsleuth.idb import CURRENT, DAMAGED_FLAG, DELETED, HISTORICAL, RECOVERED, TOMBSTONE, UNVERIFIED
from teamsleuth.profiles import PROFILE
from teamsleuth.render import esc
from teamsleuth.schema import PROBLEM_COLUMNS, PROBLEMS_HEADING, UNREAD_HEADING, ordered_problems, plain, schema_warnings, unread_files
from teamsleuth.teams import PROFILE_INFO
from teamsleuth.util import human_size, norm_path

if TYPE_CHECKING:
    from teamsleuth.gui.tagging import TagStore
    from teamsleuth.teamsbase import TeamsCase

Messages = dict[tuple[Any, Any, Any], Row]
TITLE = "Case report"
SENDER_LIMIT = 25
SOURCE_INFO_PREFIX = "Source “"
DATA_SOURCE_WIDTHS = ("10%", "33%", "13%", "10%", "12%", "11%", "11%")
NOT_SENDERS = (*notifications.COPY_THREADS, notifications.CALL_THREAD)
LIMITS = (
    "This report describes what the examined Teams data held. It is not a complete record of anyone’s use of Teams: something missing here may exist elsewhere, and its absence does not show that it never happened.",
    "It covers the whole case. Filters set in the program (data source, source file, tags, columns) do not change it.",
    "Counts in “Contents” are table rows. One item can have several rows (older copies) and, with several data sources, can appear once for each.",
    "<b>current</b> is the newest stored version of a record. <b>historical</b> is an older version the database had not yet cleared away. <b>deleted</b> means the database marked the record as removed; this alone does not show that a person deleted anything.",
    "<b>recovered</b> is a stored value read from a page that no rebuilt state of the database holds (newer Chromium storage and Firefox only). It was stored, but where it belongs among the other versions is not known.",
    "<b>unverified</b> was decoded from data that failed its checksum, or that could not be checked or proven whole, which includes anything read from unused space in a Firefox database. It may be altered, wrong, or not belong to the database it was read from. Such rows have their own column in “Contents” and are left out of the other counts and time ranges in this report. "
    "One shown as “unverified, may be stitched” can be put together from unrelated data, so that what it says may never have been stored: do not rely on it without other support.",
)
AUDIT_PATHS_NOTE = "The audit trail is shown as it was recorded, so it can name the folders and files used for processing."


@dataclass
class Options:
    conversations: bool = True
    senders: bool = True
    hashes: bool = True
    blobs: bool = False
    audit: bool = False
    tagged: bool = False
    details: bool = False


def cell_markup(value: Any) -> str:
    """Write a value, or each of a list of values on its own line, as HTML."""
    return "<br>".join(map(esc, value)) if isinstance(value, list) else esc(value)


def table(headings: Sequence[str], rows: Iterable[Sequence[Any]], classes: Sequence[str] = (), widths: Sequence[str] = ()) -> str:
    """Write a table of rows under headings, with optional classes and widths for the columns."""
    sized = [f" width='{width}'" for width in widths] or [""] * len(headings)
    head = "".join(f"<th{size}>{esc(zone.title(heading))}</th>" for heading, size in zip(headings, sized))
    body = "".join(
        "<tr>" + "".join(f"<td class='{classes[number]}'>{cell_markup(value)}</td>" if number < len(classes) and classes[number] else f"<td>{cell_markup(value)}</td>" for number, value in enumerate(row)) + "</tr>"
        for row in rows
    )
    return f"<table {TABLE}><tr>{head}</tr>{body}</table>"


def span(values: Iterable[str]) -> tuple[str, str]:
    """Give the earliest and latest of some times, in the time zone shown, or empty texts if there are none."""
    stamps = sorted(value for value in values if value and value[:4].isdigit())
    return (zone.convert(stamps[0]), zone.convert(stamps[-1])) if stamps else ("", "")


def number(value: int) -> str:
    """Write a number with thousands separators."""
    return f"{value:,}"


def sound(rows: Iterable[Row]) -> Rows:
    """Keep the rows that are not unverified."""
    return [row for row in rows if state_of(row) != UNVERIFIED]


def distinct_messages(case: TeamsCase) -> Messages:
    """Give each different message once, by data source, conversation and ID, preferring the current version."""
    chosen: Messages = {}
    for message in sound(case.messages):
        key = (message.get(PROFILE), message["conversation_id"], message["id"])
        if key not in chosen or (message["state"] == CURRENT and chosen[key]["state"] != CURRENT):
            chosen[key] = message
    return chosen


def account_of(case: TeamsCase, label: str | None) -> str:
    """Give the ID of the account a data source belongs to."""
    return (case.accounts or {}).get(label, {}).get("me", case.directory.me if case.directory else "")  # type: ignore[arg-type]


def data_sources(case: TeamsCase, messages: Messages) -> str:
    """Write the table of the data sources."""
    rows: list[tuple[Any, ...]] = []
    shown = origins.for_case(case)
    titles = origins.source_titles(case, shown)
    for label in sorted(case.accounts, key=str.lower) if case.accounts else [None]:
        mine = [message for key, message in messages.items() if key[0] == label]
        if label is None:
            details = [shown.text(f"{name}: {case.info[name]}") for name in PROFILE_INFO if name in case.info]
        else:
            details = source_lines(shown.text(case.info.get(f"{SOURCE_INFO_PREFIX}{label}”", "") or NO_DETAILS))
        rows.append(
            (
                shown.named(label, titles[label or ""]),
                details or [NO_DETAILS],
                number(len({row["id"] for row in sound(case.conversations) if row.get(PROFILE) == label})),
                number(len(mine)),
                number(sum(row.get(PROFILE) == label for row in sound(case.notifications))),
                *span(message["time"] for message in mine),
            )
        )
    return table(("Data source", "Account details", "Conversations", "Messages", "Notification rows", "First message (UTC)", "Last message (UTC)"), rows, widths=DATA_SOURCE_WIDTHS)


def contents(case: TeamsCase) -> str:
    """Write the table of what each section of the case holds."""
    rows: list[tuple[Any, ...]] = []
    for attribute, title, _ in cols.TABLES:
        items = getattr(case, attribute)
        states = Counter(state_of(row) for row in items)
        key = SPECS[attribute][0]
        rows.append(
            (
                title,
                number(len(items)),
                number(states[CURRENT]) if states[None] < len(items) else "",
                number(states[HISTORICAL]) if states[None] < len(items) else "",
                number(states[DELETED] + states[TOMBSTONE]) if states[None] < len(items) else "",
                number(states[RECOVERED]) if states[None] < len(items) else "",
                number(states[UNVERIFIED]) if states[None] < len(items) else "",
                *span(row.get(key, "") for row in sound(items)),  # type: ignore[arg-type]
            )
        )
    return table(("Section", "Rows", "Current", "Historical", "Deleted", "Recovered", "Unverified", "Earliest (UTC)", "Latest (UTC)"), rows) + (
        "<p class='dim'>Earliest and latest are the times in each table’s main time column. Calendar entries can lie in the future.</p>"
    )


def reading(case: TeamsCase) -> str:
    """Write how the records were read and what could not be."""
    records = [record for dump in case.dumps for record in dump.records]
    states = Counter(record.state for record in records)
    flags = Counter(flag for record in records for flag in record.flags)
    pairs = [
        ("Records read", f"{len(records):,} — current {states[CURRENT]:,}, historical {states[HISTORICAL]:,}, deleted {states[DELETED]:,}, deletion markers {states[TOMBSTONE]:,}, recovered {states[RECOVERED]:,}, unverified {states[UNVERIFIED]:,}"),
        ("Records that could not be decoded", f"{sum(bool(record.error) for record in records):,}"),
        ("Records only in obsolete database files", f"{flags['orphaned-file']:,}"),
        ("Records read only from damaged files", f"{flags[DAMAGED_FLAG]:,}"),
        ("Records whose blob file is missing", f"{flags['blob-missing']:,}"),
        (
            "Missing threads (index traces)",
            (case.info or {}).get(MISSING_NOT_COLLECTED_KEY)
            or (firefox.NEVER_MISSING if firefox.missing_note(case.dumps) == firefox.NEVER_MISSING else "")
            or " ".join(
                filter(
                    None,
                    [
                        f"{len(case.missing_threads):,} — message threads that leftover index entries name, whose record and messages were not found in this case. They are not messages, and the entries do not show why the data is gone.",
                        firefox.missing_note(case.dumps),
                    ],
                )
            ),
        ),
    ]
    unread = unread_files(case)
    pairs.append((UNREAD_HEADING, f"{len(unread):,}"))
    html = info_table(pairs)
    if unread:
        in_use = {True: "yes", False: "no", None: "unknown"}
        shown = origins.for_case(case)
        html += "<br>" + table(
            ("File", "Folder", "In use by its database", "Records read", "Why"),
            [(item["name"], shown.path(item["folder"]), in_use[item["in_use"]], "" if item["records"] is None else number(item["records"]), shown.text(item["error"])) for item in unread],
            ("path", "path"),
        )
    if case.file_problems:
        shown = origins.for_case(case)
        html += f"<p><b>{PROBLEMS_HEADING}</b></p>" + table(
            PROBLEM_COLUMNS,
            [(item["problem"], shown.path(item["path"]), item["reason"]) for item in ordered_problems(case.file_problems)],
            ("", "path"),
        )
    return html


def conversations(case: TeamsCase, messages: Messages) -> str:
    """Write the table of the conversations."""
    found: dict[tuple[Any, Any], list[str]] = {}
    for key, message in messages.items():
        found.setdefault(key[:2], []).append(message["time"])
    several = bool(case.accounts)
    shown = origins.for_case(case)
    listed = sorted(one_per_conversation(case.conversations), key=lambda row: row["last_message"], reverse=True)
    rows: list[tuple[Any, ...]] = []
    for row in listed:
        flagged = (("hidden", row.get("hidden")), ("deleted", row.get("deleted")), ("only older copies stored", row["state"] not in (CURRENT, UNVERIFIED)), ("only from data that failed its checksum or could not be checked (unverified)", row["state"] == UNVERIFIED))
        marks = [word for word, on in flagged if on]
        times = found.get((row.get(PROFILE), row["id"]), [])
        rows.append((*((shown.label(row.get(PROFILE)),) if several else ()),row["title"], row["kind"], number(len(times)), *span(times), ", ".join(marks)))  # type: ignore[arg-type]
    without = len(set(found) - {(row.get(PROFILE), row["id"]) for row in listed})
    stray = sum(len(times) for key, times in found.items() if key not in {(row.get(PROFILE), row["id"]) for row in listed})
    note = f"<p class='dim'>One line for each conversation{' in each data source' if several else ''}: {len(listed):,} lines, from {len(case.conversations):,} rows in the Conversations table. “Messages” counts the different messages found in this case, system notices included."
    note += f" A further {stray:,} message(s) belong to {without:,} conversation ID(s) that have no conversation record." if stray else ""
    headings = (*(("Data source",) if several else ()), "Title / participants", "Type", "Messages", "First message (UTC)", "Last message (UTC)", "Marked")
    return note + "</p>" + table(headings, rows)


def posted(messages: Messages) -> dict[tuple[Any, Any], dict[str, Any]]:
    """Group the messages by the person who wrote them, matching a name-only message to a person of that name."""
    people: dict[tuple[Any, Any], dict[str, Any]]
    nameless: list[tuple[Any, Row]]
    people, nameless = {}, []
    for (label, conversation, _), message in messages.items():
        if message["system"] or conversation in NOT_SENDERS:
            continue
        if not message["from_mri"]:
            nameless.append((label, message))
            continue
        people.setdefault((label, message["from_mri"]), {"name": message["from_name"], "times": [], "mri": message["from_mri"]})["times"].append(message["time"])
    named: dict[tuple[Any, Any], list[tuple[Any, Any]]] = {}
    for (label, mri), entry in people.items():
        named.setdefault((label, entry["name"]), []).append((label, mri))
    for label, message in nameless:
        found = named.get((label, message["from_name"]), [])
        key = found[0] if len(found) == 1 else (label, f"name only: {message['from_name']}")
        people.setdefault(key, {"name": message["from_name"], "times": [], "mri": ""})["times"].append(message["time"])
    return people


def senders(case: TeamsCase, messages: Messages) -> str:
    """Write the table of the people with the most messages."""
    people = posted(messages)
    ranked = sorted(people.items(), key=lambda pair: (-len(pair[1]["times"]), pair[1]["name"]))
    several = bool(case.accounts)
    shown = origins.for_case(case)
    rows = [
        (
            entry["name"] + (" (the account whose data this is)" if entry["mri"] and entry["mri"] == account_of(case, label) else ""),
            *((shown.label(label),) if several else ()),
            number(len(entry["times"])),
            *span(entry["times"]),
        )
        for (label, _), entry in ranked[:SENDER_LIMIT]
    ]
    note = f"<p class='dim'>Showing {len(rows):,} of {len(ranked):,} sender(s): those with the most messages found. System notices, call log entries and saved, mention and annotation copies are not counted. A low count does not show that a person wrote little.</p>"
    return note + table(("Sender", *(("Data source",) if several else ()), "Messages found", "First (UTC)", "Last (UTC)"), rows)


def shown_path(case: TeamsCase, path: str, shown: origins.Origins) -> str:
    """Write a path at its original location, or from the source folder when it lies inside it."""
    if shown:
        return shown.path(path)
    try:
        return norm_path(Path(path).relative_to(case.root))
    except ValueError:
        return norm_path(path)


def read_from(case: TeamsCase) -> tuple[Counter[str], Counter[str]]:
    """Count the records read from each database file and the records that use each blob file."""
    counts: Counter[str] = Counter()
    blobs: Counter[str] = Counter()
    for dump in case.dumps:
        for record in dump.records:
            counts.update(str(Path(record.source) / name) for name in record.files)
            blobs.update(blob["path"] for blob in record.blobs if blob.get("exists", True) and not blob.get("inside"))
    return counts, blobs


def further_files(case: TeamsCase, counts: Mapping[str, int]) -> dict[str, int]:
    """Count the index entries of the files that only the missing threads came from."""
    return {path: count for path, count in Counter(str(Path(folder) / name) for folder, name in missing.trace_files(case.missing_threads)).items() if path not in counts}


def history_counts(case: TeamsCase) -> Counter[str]:
    """Count the rows that came from each history file."""
    return Counter(path for row in (*case.downloads, *case.app_visits) for path in row["history_files"])


def file_table(case: TeamsCase, counts: Mapping[str, int], hashes: Mapping[str, dict[str, Any]] | None, heading: str, counted: str = "Records") -> str:
    """Write the table of some files with their sizes, counts and, if calculated, SHA-256 values."""
    rows: list[list[Any]] = []
    shown = origins.for_case(case)
    for path in sorted(counts, key=str.lower):
        facts = hashes.get(path) if hashes else None
        size = facts["size"] if facts else sources.size(path)
        row = [shown_path(case, path, shown),human_size(size) if size is not None else "not available", number(counts[path])]
        if hashes is not None:
            row.append(facts["sha256"] or NOT_AVAILABLE)  # type: ignore[index]
        rows.append(row)
    return table((heading, "Size", counted, *(("SHA-256",) if hashes is not None else ())), rows, ("path", "", "", "hash"))


def acquired(case: TeamsCase, options: Options, hashes: Mapping[str, dict[str, Any]] | None) -> str:
    """Write what was found in the source folder and the files the data was read from."""
    kinds = Counter(item.kind for item in case.artifacts)
    sizes: Counter[str] = Counter()
    for item in case.artifacts:
        sizes[item.kind] += item.size
    html = "<h3>Items found in the source folder</h3>" + table(
        ("Type", "Items", "Size", "Read into the tables automatically"),
        [(discover.KIND_LABELS.get(kind, kind), number(count), human_size(sizes[kind]), "yes" if kind in discover.AUTO_KINDS else "") for kind, count in sorted(kinds.items())],
    )
    counts, blobs = read_from(case)
    html += f"<h3>Database files the records were read from ({len(counts):,})</h3>"
    described = "Paths are shown at the original locations entered for this report." if origins.for_case(case) else "Paths are relative to the source folder where they lie inside it."
    html += f"<p class='dim'>{described}</p>" if counts else ""
    html += file_table(case, counts, hashes, "File")
    further = further_files(case, counts)
    if further:
        html += f"<h3>Further database files that only Missing threads entries came from ({len(further):,})</h3>" + file_table(case, further, hashes, "File", "Index entries")
    histories = history_counts(case)
    if histories:
        html += f"<h3>History files the Downloads and App visits tables came from ({len(histories):,})</h3>" + file_table(case, histories, hashes, "File", "Rows")
    if options.blobs:
        html += f"<h3>Blob files used by records ({len(blobs):,})</h3>" + file_table(case, blobs, hashes, "Blob file")
    else:
        html += f"<p class='dim'>Records also use {len(blobs):,} blob file(s), which are not listed here.</p>"
    if hashes is None:
        return html + "<p class='dim'>SHA-256 values were not calculated for this report.</p>"
    return html + (
        "<p class='dim'>For a source file embedded in the case, the SHA-256 is the value recorded when it was embedded. For any other file it was calculated from the file on disk when this report was made, "
        "which does not by itself show that the file is unchanged since the data was read.</p>"
    )


def tagging(store: TagStore, listed: Sequence[Row] | None = None, names: Sequence[str] = ()) -> str:
    """Write the tags with their item counts, and say whether the tagged items are listed."""
    rows = [(name, number(store.count(name))) for name in store.names]
    if listed is None:
        said = "This report does not list tagged items. To list them, tick <i>Add the tagged items</i> when making it, or use <i>Tags → Create a report of tagged items</i>."
    else:
        said = (
            f"This report lists the {len(listed):,} item(s) carrying {', '.join(f'“{esc(name)}”' for name in names)}, with any note on them, in every record state (unverified included). "
            "An item with none of these tags is not listed, even if it has a note."
        )
    return (table(("Tag", "Items"), rows) if rows else "") + f"<p>Items with a note: {len(store.notes):,}. {said}</p>"


def trail(entries: Iterable[Row]) -> str:
    """Write the audit trail as a table."""
    return table(("Time (UTC)", "User", "Computer", "Action", "Detail"), [(zone.convert(item["time"]), item["user"], item["host"], item["action"], item["detail"]) for item in entries], ("", "", "", "", "path"))


def titled(heading: str, body: str) -> tuple[str, str, str]:
    """Make a section whose label and heading are the same."""
    return heading, esc(heading), body


def build_html(
    case: TeamsCase,
    store: TagStore,
    options: Options,
    hashes: Mapping[str, dict[str, Any]] | None = None,
    case_path: str = "",
    case_hash: str = "",
    entries: Iterable[Row] = (),
    web: bool = False,
    items: Sequence[Row] = (),
    chosen: Collection[str] = (),
) -> str:
    """Build the report of the whole case."""
    messages = distinct_messages(case)
    warnings = schema_warnings(case)
    created = (case.meta or {}).get("created_utc")
    names = [name for name in used_tags(store, items) if name in chosen]
    shown = origins.for_case(case)
    tagged, details, files = item_sections(store, items, hashes, options.details, names, shown, web) if options.tagged else ([], [], [])
    sections = [
        ("Case", info_table([*case_pairs(case, case_path, case_hash), ("Case file created (UTC)", created)]) + entered_notes(case)),
        ("Before relying on this report", "<ul>" + "".join(f"<li>{line}</li>" for line in LIMITS) + "</ul>"),
        ("Warnings", "<ul class='warnings'>" +"".join(f"<li><b>{esc(shown.text(plain(warning)))}</b></li>" for warning in warnings) + "</ul>" if warnings else "<p>The program raised no warnings about this data.</p>"),
        ("Data sources", data_sources(case, messages)),
        ("About the data", info_table([(name, shown.text(value)) for name, value in case.info.items() if not name.startswith(SOURCE_INFO_PREFIX) and name not in (*PROFILE_INFO, "Source folder")])),
        ("Contents", contents(case)),
        ("Reading and recovery", reading(case)),
        ("Conversations", conversations(case, messages) if options.conversations else ""),
        ("Most frequent senders", senders(case, messages) if options.senders else ""),
        ("Source data", acquired(case, options, hashes)),
        ("Tags and notes", tagging(store, items if options.tagged else None, names) if store.names or store.notes else ""),
    ]
    ordered = [
        *(titled(heading, body) for heading, body in sections if body),
        *((f"Tagged: {link}", f"Tagged: {heading}", body) for link, heading, body in tagged),
        *(titled("Source files of tagged items", body) for *_, body in files),
        *([titled("Audit trail", (f"<p class='dim'>{AUDIT_PATHS_NOTE}</p>" if shown else "") + trail(entries))] if options.audit else ()),
        *(titled("Tagged item details", body) for *_, body in details),
    ]
    return document(TITLE, "", ordered, web, prepared_by(case))


def prepare(case: TeamsCase, store: TagStore, options: Options, case_path: str, progress: Progress, cancel: Cancel, web: bool = False, items: Sequence[Row] = (), chosen: Collection[str] = ()) -> str:
    """Hash the files if asked, then build the report of the whole case."""
    hashes, case_hash = None, ""
    item_files = add_sources(items)
    if options.hashes:
        counts, blobs = read_from(case)
        hashes = hash_files(list(dict.fromkeys([*counts, *further_files(case, counts), *history_counts(case), *(blobs if options.blobs else ()), *item_files])), progress, cancel)
        if case_path and os.path.isfile(case_path):
            progress("Hashing the case file", 0, 0)
            case_hash = sources.sha256(case_path)
    progress("Writing the report", 0, 0)
    return build_html(case, store, options, hashes, case_path, case_hash, audit.entries() if options.audit else (), web, items, chosen)
