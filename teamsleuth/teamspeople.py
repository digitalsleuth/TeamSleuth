"""Extracts the people, signed-in user profiles and calendar events that the Teams data holds."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from typing import Any

from teamsleuth import profiles, userprofile
from teamsleuth.aliases import Row, Rows
from teamsleuth.idb import CURRENT, TOMBSTONE, UNVERIFIED, IdbDump, IdbRecord
from teamsleuth.reading import PathLike
from teamsleuth.util import clean_name, fmt_ts, shorten
from teamsleuth.teamsbase import ACCOUNT_PAIR_RE, LOCALE_RE, MANAGER_RE, PEOPLE_STORES, PREVIEW, TABLE_ORDER, TENANT_USERS, UUID_RE, _live, _row, _sources, db_parts, merge_rows, pick, store_key, with_folded
from teamsleuth.teamsmessages import Directory


def _profile_entry(record: IdbRecord, value: Row) -> Row:
    """Read a person's details out of a record of one of the people stores."""
    store = record.store
    if store == "people":
        phones = value.get("Phones") or []
        return {
            "name": clean_name(value.get("DisplayName")),
            "email": value.get("UserPrincipalName") or (value.get("EmailAddresses") or [""])[0],
            "upn": value.get("UserPrincipalName"),
            "mri": value.get("MRI"),
            "object_id": value.get("ExternalDirectoryObjectId"),
            "phone": ", ".join(item.get("Number", "") for item in phones if isinstance(item, dict)),
            "department": value.get("Department"),
            "job_title": value.get("JobTitle"),
            "company": value.get("CompanyName"),
            "kind": value.get("PeopleSubtype") or value.get("PeopleType"),
        }
    if store == TENANT_USERS[1]:
        return {
            "name": clean_name(value.get("displayName")),
            "email": value.get("mail"),
            "upn": value.get("userPrincipalName"),
            "mri": value.get("mri"),
            "object_id": value.get("objectId"),
            "kind": value.get("userType"),
            "tenant_admin": {True: "true", False: "false"}.get(value.get("isTenantAdmin"), ""),  # type: ignore[arg-type]
        }
    phones = value.get("phones") or []
    return {
        "name": clean_name(value.get("displayName")),
        "email": pick(value, "email", "mail", "$$email"),
        "upn": value.get("userPrincipalName"),
        "mri": value.get("mri"),
        "object_id": value.get("objectId"),
        "phone": ", ".join(filter(None, [value.get("telephoneNumber"), value.get("mobile")] + [item.get("number", "") for item in phones if isinstance(item, dict)])),
        "department": value.get("department"),
        "job_title": value.get("jobTitle"),
        "company": value.get("companyName"),
        "kind": value.get("type") or value.get("userType"),
        "tenant": value.get("tenantName") or value.get("tenantId"),
        "last_seen": fmt_ts((value.get("metadata") or {}).get("lastAccessedTimestamp")),
    }


def extract_people(records: Iterable[IdbRecord]) -> Rows:
    """Merge the records of the people stores into one row for each person."""
    people: dict[str, Row] = {}
    for record in sorted(_live(records, None, *{store for _, store in PEOPLE_STORES}), key=lambda record: store_key(record) == TENANT_USERS):
        if store_key(record) not in PEOPLE_STORES:
            continue
        entry = _profile_entry(record, record.value)
        identity = (Directory.keys_for(entry.get("object_id") or entry.get("mri") or entry.get("upn") or entry.get("name")) or [""])[-1]
        merged = people.setdefault(identity, {"sources": [], "state": record.state, "rec": record})
        if merged["rec"] is not record:
            merged.setdefault("more_recs", []).append(record)
        for name, value in entry.items():
            if value and not merged.get(name):
                merged[name] = value
        for source in _sources(record):
            if source not in merged["sources"]:
                merged["sources"].append(source)
        if record.state == CURRENT:
            merged["state"] = CURRENT
    rows = list(people.values())
    for row in rows:
        for name in ("name", "email", "upn", "mri", "object_id", "phone", "department", "job_title", "company", "kind", "tenant_admin", "tenant", "last_seen"):
            row.setdefault(name, "")
    rows.sort(key=lambda row: row["name"].lower())
    return rows


def database_ids(database: str | None) -> tuple[str, str] | None:
    """Read the user and tenant IDs out of the name of a Teams database."""
    match = MANAGER_RE.match(database or "")
    if not match:
        return None
    parts = match.group("rest").split(":")
    if LOCALE_RE.match(parts[-1]):
        parts.pop()
    if len(parts) < 2 or not UUID_RE.fullmatch(parts[0]):
        return None
    return parts[0].lower(), userprofile.user_key(":".join(parts[1:]))


def extract_user_profiles(records: Iterable[IdbRecord], dumps: Iterable[IdbDump], read_settings: Callable[[str], Any], root: PathLike, me: str, messages: Rows) -> Rows:
    """Build a row for each account that signed in, from its profile, its databases and its settings."""
    accounts: dict[str, Row] = {}
    record: Any

    def account(ident: str) -> Row:
        """Give the details gathered for an account, adding it if it is new."""
        return accounts.setdefault(ident, {"tenants": {}, "databases": {}, "found": {}, "profiles": [], "domains": {}})

    for dump in dumps:
        if dump.kind != "local_storage":
            continue
        for record in dump.records:
            if record.state == UNVERIFIED:
                continue
            for user, tenant in ACCOUNT_PAIR_RE.findall(str(record.key_text)):
                entry = account(user.lower())
                entry["tenants"][tenant.lower()] = None
                entry["found"][userprofile.FOUND_SIGN_IN] = None
    ecs = read_settings(userprofile.ECS_FILE)
    ecs = ecs if isinstance(ecs, dict) else {}
    if ecs_user := userprofile.user_key(ecs.get("userId")):
        entry = account(ecs_user)
        if ecs.get("tenantId"):
            entry["tenants"][str(ecs["tenantId"]).lower()] = None
        entry["found"][userprofile.FOUND_ECS] = None
    settings = read_settings(userprofile.APP_SETTINGS)
    listed = settings.get("active_users") if isinstance(settings, dict) else None
    active = {userprofile.user_key(item.get("id")): item for item in listed if isinstance(item, dict) and item.get("id")} if isinstance(listed, list) else {}
    for ident in active:
        account(ident)["found"][userprofile.FOUND_ACTIVE] = None
    mine = userprofile.user_key(me)
    known = {*accounts, mine} - {""}
    names: dict[str, IdbRecord] = {}
    for record in records:
        names.setdefault(record.database, record)
    named = {name: ids for name in names if (ids := database_ids(name))}
    second = Counter(user for _, user in named.values())
    owners: dict[str, str] = {}
    for name, (first, last) in named.items():
        user, tenant = max(((last, first), (first, last)), key=lambda pair: (pair[0] in known, second[pair[0]]))
        owners[name] = user
        entry = account(user)
        entry["tenants"][tenant] = None
        entry["databases"][name] = names[name]
        entry["found"][userprofile.FOUND_DATABASES] = None
    if mine and mine not in accounts:
        account(mine)["found"][userprofile.FOUND_ME] = None
    for record in _live(records, "profiles", "profiles"):
        for ident in {userprofile.user_key(record.value.get("objectId")), userprofile.user_key(record.value.get("mri"))} & accounts.keys():
            accounts[ident]["profiles"].append(record)
    for record in _live(records, "tenant-manager", "tenant"):
        if record.database in owners and record.value.get("category") == "domains" and isinstance(record.value.get("value"), list):
            accounts[owners[record.database]]["domains"].update(dict.fromkeys(str(item) for item in record.value["value"] if item))
    client = ", ".join(sorted(filter(None, {profiles.data_source(dump.path, root)[1] for dump in dumps})))
    sent: defaultdict[str, set[tuple[Any, Any]]] = defaultdict(set)
    for message in with_folded(messages):
        if not message["system"]:
            sent[userprofile.user_key(message["from_mri"])].add((message["conversation_id"], message["id"]))
    rows: Rows = []
    for ident, entry in accounts.items():
        found = sorted(entry["profiles"], key=lambda record: record.state != CURRENT)
        value = found[0].value if found else {}
        record = found[0] if found else next(iter(entry["databases"].values()), None)
        if found:
            entry["found"][userprofile.FOUND_PROFILE] = None
        fields: Any = userprofile.profile_fields(value)
        fields.update(
            time="",
            _time=0.0,
            user_id=ident,
            tenant_id=", ".join(entry["tenants"]),
            client=client,
            is_me="Yes" if ident == mine else "",
            messages_sent=len(sent.get(ident, ())),
            domains=", ".join(entry["domains"]),
            other=userprofile.other_details(value, ecs if ident == ecs_user else {}, active.get(ident, {})),
            found="; ".join(entry["found"]),
            databases=len(entry["databases"]),
            locales=", ".join(sorted(filter(None, {db_parts(name)[1] for name in entry["databases"]}))),
            note="" if found else userprofile.NO_PROFILE,
        )
        row = _row(record, **fields) if record else {"state": CURRENT, "rec": None, "sources": list(entry["found"]), **fields}
        if len(found) > 1:
            row["more_recs"] = found[1:]
            row["sources"] = list(dict.fromkeys(source for item in found for source in _sources(item)))
        rows.append(row)
    rows.sort(key=TABLE_ORDER["user_profiles"][0])
    return rows


def _mailbox(item: Any) -> str:
    """Give the name or address of a mailbox in a calendar entry."""
    mailbox = (item or {}).get("Mailbox") if isinstance(item, dict) else None
    return (mailbox or {}).get("Name") or (mailbox or {}).get("EmailAddress") or ""


def extract_calendar(records: Iterable[IdbRecord]) -> Rows:
    """Build a row for each calendar event, from the Teams calendar and the Outlook web offline cache."""
    rows: Rows = []
    for record in _live(records, "calendar", "calendar"):
        value = record.value
        attendees = [item.get("name") or item.get("address") for item in value.get("attendees") or [] if isinstance(item, dict)]
        rows.append(
            _row(
                record,
                subject=value.get("subject") or "",
                start=fmt_ts(value.get("startTime")),
                end=fmt_ts(value.get("endTime")),
                time_zone=value.get("eventTimeZone") or "",
                organizer=clean_name(value.get("organizerName")) or value.get("organizerAddress") or "",
                location=value.get("location") or "",
                online=bool(value.get("isOnlineMeeting")),
                join_url=value.get("skypeTeamsMeetingUrl") or value.get("shortOnlineMeetingJoinUrl") or "",
                response=value.get("myResponseType") or "",
                cancelled=bool(value.get("isCancelled")),
                recurrence=value.get("recurrencePattern") or "",
                attendees="; ".join(filter(None, attendees)),
                preview=shorten(value.get("bodyPreview") or "", PREVIEW),
                modified=fmt_ts(value.get("lastModifiedTime")),
                origin="Teams calendar",
            )
        )
    for record in records:
        if record.store != "events" or "owa-offline-data" not in record.database or record.state == TOMBSTONE or not isinstance(record.value, dict):
            continue
        value = record.value
        attendees = [_mailbox(item) for item in (value.get("RequiredAttendees") or []) + (value.get("OptionalAttendees") or [])]
        location = value.get("Location")
        rows.append(
            {
                "state": record.state,
                "rec": record,
                "sources": [f"{record.database[:22]}… / events"],
                "subject": value.get("Subject") or "",
                "start": fmt_ts(value.get("Start")),
                "end": fmt_ts(value.get("End")),
                "time_zone": value.get("StartTimeZoneId") or "",
                "organizer": _mailbox(value.get("Organizer")),
                "location": (location.get("DisplayName") if isinstance(location, dict) else location) or "",
                "online": bool(value.get("IsOnlineMeeting")),
                "join_url": value.get("OnlineMeetingJoinUrl") or "",
                "response": value.get("ResponseType") or "",
                "cancelled": bool(value.get("IsCancelled")),
                "recurrence": value.get("Recurrence") and "recurring" or "",
                "attendees": "; ".join(filter(None, attendees)),
                "preview": shorten(value.get("Preview") or "", PREVIEW),
                "modified": fmt_ts(value.get("LastModifiedTime")),
                "origin": "Outlook web (OWA offline cache)",
            }
        )
    rows = merge_rows(rows, lambda row: (row["subject"], row["start"], row["end"], row["origin"], row["state"], row["modified"]))
    rows.sort(key=lambda row: row["start"], reverse=True)
    return rows
