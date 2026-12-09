"""Interprets the parsed records of a source into a case: the tables, the directory of people and the info."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from teamsleuth import checked, credentials, downloads, firefox, idbsqlite, log, logevents, missing, notifications, profiles, reading, safari, tokens, visits, whiteboard
from teamsleuth.aliases import Progress, Row
from teamsleuth.files import read_json
from teamsleuth.idb import CURRENT, DECODER_KEY, DECODER_USED, UNVERIFIED, IdbDump, IdbRecord, stitched
from teamsleuth.logs import TIMES_KEY, TIME_NOTE, log_summary
from teamsleuth.origins import EXTRA_ROOTS_KEY
from teamsleuth.util import clean_name, norm_path
from teamsleuth.teamsbase import ACCOUNT_PAIR_RE, PROFILE_INFO, TABLE_COLUMNS, TABLE_ORDER, TENANT_SOURCE, TENANT_SOURCE_KEY, TeamsCase, VERSION_COLUMNS, _live, client_info, db_parts, pick, teams_records, title_map, with_folded
from teamsleuth.teamsmessages import build_directory, extract_conversations, extract_messages
from teamsleuth.teamspeople import extract_calendar, extract_people, extract_user_profiles
from teamsleuth.teamsfiles import extract_files, extract_links
from teamsleuth.teamsactivity import extract_activity, extract_app_tables, extract_calls, extract_events, extract_markers, extract_meetings, extract_notifications, extract_reactions, extract_workspace
from teamsleuth.teamstimeline import build_timeline, log_event_entry

if TYPE_CHECKING:
    from teamsleuth.discover import Artifact
    from teamsleuth.teamsmessages import Directory


def _artifact_json(artifacts: Iterable[Artifact], name: str) -> Any:
    """Read a JSON file of the given name among the artifacts; None if there is none or it cannot be read."""
    for item in artifacts:
        if item.kind == "json" and Path(item.path).name == name:
            try:
                return read_json(item.path)
            except (OSError, ValueError):
                return None
    return None


def signed_in_tenants(dumps: Iterable[IdbDump], me: str) -> set[str]:
    """Give the tenants that browser storage records the signed-in user as belonging to."""
    return {
        tenant.lower()
        for dump in dumps
        if dump.kind == "local_storage"
        for record in dump.records
        if record.state != UNVERIFIED
        for user, tenant in ACCOUNT_PAIR_RE.findall(str(record.key_text))
        if user.lower() == me
    }


def collect_info(case: TeamsCase, records: list[IdbRecord]) -> dict[str, Any]:
    """Collect facts about the account, tenant, client and logs of a case."""
    ecs = _artifact_json(case.artifacts, "ecs_request_param.json") or {}
    settings = _artifact_json(case.artifacts, "app_settings.json") or {}
    directory = cast("Directory", case.directory)
    me = directory.me.replace("8:orgid:", "").lower()
    profile: dict[str, Any] = next(
        (
            record.value
            for record in _live(records, "profiles", "profiles")
            if record.state == CURRENT and str(record.value.get("objectId", "")).lower() == me
        ),
        {},
    )
    tenant = ecs.get("tenantId") or ""
    recorded = set() if tenant or not me else signed_in_tenants(case.dumps, me)
    tenant = tenant or (recorded.pop() if len(recorded) == 1 else "")
    locales = sorted({db_parts(record.database)[1] for record in records if db_parts(record.database)[1]})
    storage = [
        record
        for dump in case.dumps
        if dump.kind == "local_storage"
        for record in dump.records
        if record.state == CURRENT and record.key_text in ("timezone", "localeCode")
    ]
    logs = sorted(item.rel for item in case.artifacts if item.kind == "log" and Path(item.path).name.startswith(("MSTeams_", "Launcher_")))
    versions = sorted(set(re.findall(r"(?:desktopAppVersion|Current desktopAppVersion):\s*([\d.]+)", " ".join(_launcher_text(case.artifacts)))))
    info = {
        "Source folder": case.root,
        "Tenant ID": tenant,
        TENANT_SOURCE_KEY: TENANT_SOURCE if tenant and not ecs.get("tenantId") else "",
        "User object ID": ecs.get("userId") or me,
        "Display name": clean_name(profile.get("displayName") or directory.name(me)),
        "E-mail": pick(profile, "email", "mail", "$$email") or directory.emails.get(me, ""),
        "User principal name": profile.get("userPrincipalName") or "",
        "Job title / department": " / ".join(filter(None, [profile.get("jobTitle"), profile.get("department")])),
        "Region / country / locale": " / ".join(filter(None, [ecs.get("region"), ecs.get("countryCode"), ecs.get("locale")])),
        "Licence categories": ", ".join(ecs.get("teamsLicenseCategory") or []),
        "Cache locales": ", ".join(locales),
        "Browser storage hints": "; ".join(f"{record.key_text}={record.value}" for record in storage),
        "Teams client version(s)": ", ".join(versions),
        "Client log files": f"{len(logs)} (first: {logs[0] if logs else '-'})",
        "Launch / install settings": ", ".join(f"{key}={settings[key]}" for key in ("install_source", "first_app_launch_time", "public_preview") if key in settings),
    }
    return {key: value for key, value in info.items() if value not in ("", None)}


def _launcher_text(artifacts: Iterable[Artifact]) -> Iterator[str]:
    """Give the start of each launcher log as text."""
    for item in artifacts:
        if item.kind == "log" and Path(item.path).name.startswith("Launcher_"):
            try:
                yield reading.read_bytes(item.path).decode("utf-8", errors="replace")[:6000]
            except OSError:
                continue


def build_case(root: str, artifacts: list[Artifact], dumps: list[IdbDump], progress: Progress | None = None, extra_roots: Sequence[str] = (), empty: Iterable[str] = ()) -> TeamsCase:
    """Build a case from the artifacts and parsed dumps of one or more source folders."""
    empty = [norm_path(folder) for folder in empty]
    owner = profiles.source_function([dump.path for dump in dumps], [root, *extra_roots], empty if dumps else ())
    case = interpret_each(root, artifacts, dumps, owner, progress, empty) if owner else interpret(root, artifacts, dumps, progress)
    if empty:
        case.info[profiles.EMPTY_KEY] = "; ".join(f"{profiles.user_name(folder) or Path(folder).name} ({folder})" for folder in empty)
    case.info[checked.CHECKSUM_KEY] = checked.CHECKED
    if firefox.in_dumps(dumps):
        case.info[firefox.INFO_KEY] = firefox.INFO_NOTE
    if safari.in_dumps(dumps):
        case.info[safari.INFO_KEY] = safari.INFO_NOTE
    if idbsqlite.in_dumps(dumps):
        case.info[idbsqlite.INFO_KEY] = idbsqlite.INFO_NOTE
    key, newest_first = TABLE_ORDER["missing_threads"]
    case.missing_threads = sorted(
        missing.build(
            dumps,
            with_folded(case.messages),
            with_folded(case.notifications),
            owner,
            lambda label: title_map([row for row in case.conversations if row.get(profiles.PROFILE) == label]),
        ),
        key=key,
        reverse=newest_first,
    )
    case.downloads, case.info[downloads.INFO_KEY] = downloads.read(artifacts, root, owner)
    downloads.mark(with_folded(case.downloads), (("Links", with_folded(case.links)), (None, with_folded(case.files))))
    case.app_visits, case.info[visits.INFO_KEY] = visits.read(artifacts, root, owner)
    case.log_events, case.info[logevents.INFO_KEY] = logevents.read(artifacts, owner)
    case.whiteboards, case.info[whiteboard.INFO_KEY] = whiteboard.read(artifacts, dumps, owner)
    case.whiteboards.sort(key=TABLE_ORDER["whiteboards"][0])
    if case.log_events:
        case.timeline = sorted([*case.timeline, *map(log_event_entry, case.log_events)], key=TABLE_ORDER["timeline"][0])
    if extra_roots:
        case.info[EXTRA_ROOTS_KEY] = "; ".join(norm_path(item) for item in extra_roots)
    credentials.flag(dumps)
    for item in artifacts:
        if item.kind == "log":
            try:
                case.log_files.append(dict(log_summary(item.path), rel=item.rel, **({profiles.PROFILE: owner(item.path)} if owner else {})))
            except OSError:
                continue
    case.log_files.sort(key=lambda entry: (entry["first"], entry["rel"]), reverse=True)
    credentials.set_note(case)
    if any(entry["first"] for entry in case.log_files):
        case.info[TIMES_KEY] = TIME_NOTE
    tokens.fill(case)
    return case


def _account_progress(progress: Progress, name: str, number: int, count: int) -> Progress:
    """Make a progress callback for one account that spreads its progress over all the accounts."""

    def report(text: str, current: int, total: int) -> None:
        """Pass progress on with the account's name."""
        progress(f"{name}: {text}", number * total + current, count * total)

    return report


def interpret_each(root: str, artifacts: list[Artifact], dumps: list[IdbDump], owner: Any, progress: Progress | None = None, empty: Iterable[str] = ()) -> TeamsCase:
    """Interpret each account on its own and merge the results into one case."""
    groups: defaultdict[str, list[IdbDump]] = defaultdict(list)
    for dump in dumps:
        groups[owner(dump.path)].append(dump)
    parts: dict[str, TeamsCase] = {}
    for number, name in enumerate(sorted(groups, key=str.lower)):
        report = _account_progress(progress, name, number, len(groups)) if progress else None
        parts[name] = interpret(root, [item for item in artifacts if owner(item.path) == name], groups[name], report)
    case = TeamsCase(root=norm_path(root), artifacts=artifacts, dumps=dumps)
    for table, (key, newest_first) in TABLE_ORDER.items():
        rows: list[Row] = []
        for name, part in parts.items():
            for row in with_folded(getattr(part, table)):
                row[profiles.PROFILE] = name
            rows.extend(getattr(part, table))
        rows.sort(key=key, reverse=newest_first)
        setattr(case, table, rows)
    case.accounts = {name: {"me": cast("Directory", part.directory).me, "dumps": [dump.path for dump in groups[name]], "folder": owner.folders.get(name, "")} for name, part in parts.items()}
    case.directory = build_directory(teams_records(dumps), cast("Directory", next(iter(parts.values())).directory).me)
    case.info = {"Source folder": case.root, DECODER_KEY: DECODER_USED, "Data sources in this case": f"{len(parts)}, each read on its own: {', '.join(parts)}", **client_info(teams_records(dumps))}
    for name, part in parts.items():
        details = "; ".join(f"{label}: {part.info[label]}" for label in PROFILE_INFO if label in part.info)
        case.info[f"Source “{name}”"] = "; ".join(filter(None, [case.accounts[name]["folder"], details or "no account details found"]))
    for folder in empty:
        name = owner(profiles.empty_place(folder))
        if name not in case.accounts:
            case.accounts[name] = {"me": "", "dumps": [], "folder": owner.folders.get(name, folder), "empty": True}
            case.info[f"Source “{name}”"] = "; ".join([case.accounts[name]["folder"], profiles.NO_DATA_DETAIL])
    return case


def interpret(root: str, artifacts: list[Artifact], dumps: list[IdbDump], progress: Progress | None = None) -> TeamsCase:
    """Interpret the dumps of one account into a case."""
    case = TeamsCase(root=norm_path(root), artifacts=artifacts, dumps=dumps)
    records = teams_records(dumps)
    steps = (
        "Resolving identities",
        "Extracting messages",
        "Extracting conversations",
        "Extracting people, calendar, files",
        "Extracting activity, calls, reactions",
        "Building timeline",
    )

    def step(number: int) -> None:
        """Report which step the interpretation has reached."""
        if progress:
            progress(steps[number], number + 1, len(steps))

    step(0)
    ecs = _artifact_json(artifacts, "ecs_request_param.json") or {}
    directory = build_directory(records, f"8:orgid:{ecs['userId']}" if ecs.get("userId") else "")
    case.directory = directory
    sound = [record for record in records if record.state != UNVERIFIED]
    fill_tables(case, sound, directory, step)
    case.user_profiles = extract_user_profiles(sound, dumps, lambda name: _artifact_json(artifacts, name), root, directory.me, case.messages)
    for may_be_stitched in (False, True):
        add_unverified(case, [record for record in records if record.state == UNVERIFIED and stitched(record) == may_be_stitched], directory)
    case.info = {**collect_info(case, sound), DECODER_KEY: DECODER_USED, **client_info(sound)}
    return case


def fill_tables(case: TeamsCase, records: list[IdbRecord], directory: Directory, step: Callable[[int], None], sound: TeamsCase | None = None) -> None:
    """Fill the tables of a case from records."""
    step(1)
    messages = extract_messages(records, directory)
    case.messages = [message for message in messages if message["conversation_id"] != notifications.THREAD]
    step(2)
    case.conversations = extract_conversations(records, directory, [*(sound.messages if sound else ()), *case.messages])
    titles = {**title_map(case.conversations), **(title_map(sound.conversations) if sound else {})}
    for message in messages:
        message["conversation_title"] = titles.get(message["conversation_id"], message["conversation_id"])
    for message in with_folded(messages):
        message["forwarded_conversation"] = titles.get(message["forwarded_thread"], "")
    step(3)
    case.people = extract_people(records)
    case.calendar = extract_calendar(records)
    case.files = extract_files(records, case.messages, directory)
    case.links = extract_links(records, case.messages, directory, titles, sound.messages if sound else ())
    step(4)
    case.notifications = extract_notifications(records, [message for message in messages if message["conversation_id"] == notifications.THREAD], directory, titles)
    case.activity = extract_activity(records, case.messages, directory, titles)
    case.calls = extract_calls(records, case.messages, directory)
    case.meetings = extract_meetings(records, messages, directory, titles)
    case.reactions = extract_reactions(case.messages, directory, titles)
    case.markers = extract_markers(records, titles)
    case.events = extract_events(records)
    for name, rows in {**extract_app_tables(records, directory, titles), **extract_workspace(records, directory, titles, case.messages)}.items():
        setattr(case, name, rows)
    step(5)
    case.timeline = build_timeline(case, titles)


def _shown_as(table: str, row: Row) -> tuple[str, ...]:
    """Give what a row shows in its table, apart from the version columns."""
    return tuple(str(row.get(key)) for _, key, _ in TABLE_COLUMNS[table] if key not in VERSION_COLUMNS)


def _unverified_part(records: list[IdbRecord], directory: Directory, case: TeamsCase) -> TeamsCase:
    """Interpret unverified records into a case of their own."""
    part = TeamsCase()
    fill_tables(part, records, directory, lambda number: None, case)
    return part


def add_unverified(case: TeamsCase, records: list[IdbRecord], directory: Directory) -> None:
    """Add the rows of unverified records to the case, apart from those already shown."""
    if not records:
        return
    try:
        parts = [_unverified_part(records, directory, case)]
    except Exception as failure:
        log.warning("The unverified records could not be interpreted together (%s: %s); each is tried on its own", type(failure).__name__, failure)
        parts = []
        for record in records:
            try:
                parts.append(_unverified_part([record], directory, case))
            except Exception as problem:
                log.skipped("Unverified record not shown in the tables", f"{record.database} / {record.store}: {type(problem).__name__}: {problem}")
    for table, (key, newest_first) in TABLE_ORDER.items():
        if table not in TABLE_COLUMNS or table == "missing_threads":
            continue
        shown = {_shown_as(table, row) for row in with_folded(getattr(case, table))}
        added = [row for part in parts for row in getattr(part, table) if _shown_as(table, row) not in shown]
        if added:
            setattr(case, table, sorted([*getattr(case, table), *added], key=key, reverse=newest_first))
