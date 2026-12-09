"""Lists the readable sign-in tokens a case holds: what each says about itself, whether it has expired and where it is stored."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from teamsleuth import credentials, log, logs, profiles, zone
from teamsleuth.aliases import Row, Rows
from teamsleuth.idb import IdbRecord
from teamsleuth.render import esc, kv_table
from teamsleuth.util import dumps, tail_path

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

Colors = dict[str, str]
Found = dict[tuple[Any, str], Row]

KINDS = {"accesstoken": "Access token", "idtoken": "ID token", "refreshtoken": "Refresh token"}
EXPIRED, LIVE, NO_EXPIRY, UNREADABLE = "Expired", "Not expired", "No expiry stored", "Not readable"
GUESSED = " (by its claims)"
MASK = "[token]"
JWT = "JWT"
MILLISECONDS_FROM = 100_000_000_000
TIME_CLAIMS = ("iat", "nbf", "exp", "auth_time")
USER_CLAIMS = ("upn", "preferred_username", "unique_name", "email")
CLIENT_CLAIMS = ("appid", "azp")
CLAIM_LIMIT = 300
PLACE_LIMIT = 40
SOURCE_PARTS = 2
CACHE_PLACE = "Web cache"
LIFETIME_UNITS = ((86400, "day"), (3600, "hour"), (60, "minute"), (1, "second"))
STATUS_MEANING = {
    EXPIRED: "Its expiry time has passed by this computer's clock, so a service would refuse it.",
    LIVE: "Its expiry time has not passed by this computer's clock. A service can still refuse it, for example after the user signed out or the sessions were revoked. This program never tests a token.",
    NO_EXPIRY: "The token does not say when it ends.",
    UNREADABLE: "The body of the token is not readable JSON (it may be encrypted, or made of something else), so who it is for and when it ends cannot be read.",
}
SEEN_VALID, SEEN_EXPIRED, SEEN_UNKNOWN = "Valid when last seen", "Expired when last seen", "Not known"
SEEN_MEANING = {
    SEEN_VALID: "The latest time the data gives for this token is before its expiry, so it was still valid then. That does not show that a service accepted it, or that it still is.",
    SEEN_EXPIRED: "The latest time the data gives for this token is after its expiry: it was already expired when it was stored or written.",
    SEEN_UNKNOWN: "No time is stored with the token, or it does not say when it ends, so this cannot be told.",
}
STAMP_FORMAT = "%Y-%m-%d %H:%M:%S"
TIME_LABELS = {"entry": "cached at", "cache": "web cache entry at", "log": "written"}
NOTE = (
    "Each readable sign-in token the case holds in raw records, web cache addresses and headers, and web client logs, once "
    "however many places it was found in: what the token says about "
    "itself (who, for what, until when), and where it is stored. The token itself is not repeated here; open its raw record "
    "or log line for it. <b>Status</b> compares the expiry time with this computer's clock ({now} UTC), not with when the data was "
    "stored. <b>When last seen</b> compares it with the latest time the data itself gives for the token (when a sign-in entry "
    "was cached, a web cache entry stored or a log entry written), so it says whether the token was still valid then; a token "
    "with no such time is <i>Not known</i>. A token that has not expired can still have been revoked. This program does not "
    "use or test any token."
)
INFO_KEY = "Tokens not listed"
LOG_PLACE = "Web client log"
LOGGED = "{count:,} log entry(ies) that hold a token could not be listed, because the web client log could not be read now (its file is not at its place and was not embedded in the case)."


def stamp(value: Any) -> str:
    """Write a stored Unix time (seconds or milliseconds) as a UTC time; blank if it cannot be read."""
    try:
        seconds = float(value)
        seconds = seconds / 1000 if seconds >= MILLISECONDS_FROM else seconds
        return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def seconds_of(value: Any) -> float | None:
    """Give a stored Unix time (seconds or milliseconds) in seconds."""
    try:
        number = float(value)
        return number / 1000 if number >= MILLISECONDS_FROM else number
    except (TypeError, ValueError):
        return None


def _part(text: str) -> dict[str, Any]:
    """Decode one dot-separated part of a token as JSON."""
    try:
        value = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    except (ValueError, UnicodeDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def decode(token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Decode a token's header and claims; each is empty if it cannot be read."""
    parts = token.split(".")
    return _part(parts[0]), _part(parts[1]) if len(parts) > 1 else {}


def mask(text: str) -> str:
    """Replace every token in text with a mark."""
    return credentials.CUT_TOKEN_RE.sub(MASK, text)


def lifetime(seconds: float) -> str:
    """Write a length of time in its largest unit."""
    seconds = int(seconds)
    if seconds <= 0:
        return ""
    unit = next((pair for pair in LIFETIME_UNITS if seconds >= pair[0]), LIFETIME_UNITS[-1])
    count = seconds // unit[0]
    return f"{count:,} {unit[1]}{'s' if count != 1 else ''}"


def _text(value: Any) -> str:
    """Write a claim value as text."""
    return ", ".join(map(str, value)) if isinstance(value, (list, tuple)) else str(value if value is not None else "")


def _kind(entry: dict[str, Any] | None, claims: dict[str, Any]) -> str:
    """Name the kind of a token, from its sign-in entry or from its claims."""
    if entry and (named := KINDS.get(str(entry.get("credentialType", "")).lower())):
        return named
    if "scp" in claims or "roles" in claims:
        return f"Access token{GUESSED}"
    return f"ID token{GUESSED}" if claims.get("aud") and any(name in claims for name in (*USER_CLAIMS, "name")) else JWT


def status_for(expires: float, readable: bool, now: float) -> str:
    """Compare a token's expiry with the clock."""
    return (EXPIRED if expires < now else LIVE) if expires else (NO_EXPIRY if readable else UNREADABLE)


def refresh(case: TeamsCase, now: float | None = None) -> None:
    """Bring the status of every token up to date with the clock."""
    now = time.time() if now is None else now
    for row in case.tokens:
        row["status"] = status_for(row["_expires"], row["readable"], now)


def _new(token: str, entry: dict[str, Any] | None, claims: dict[str, Any], header: dict[str, Any], now: float) -> Row:
    """Start a row for a token."""
    expires = seconds_of(claims.get("exp")) or seconds_of((entry or {}).get("expiresOn"))
    issued = stamp(claims.get("iat") or (entry or {}).get("cachedAt"))
    readable = bool(claims)
    return {
        "readable": readable,
        "kind": _kind(entry, claims),
        "user": next((claims[name] for name in USER_CLAIMS if claims.get(name)), "") or str(claims.get("name") or ""),
        "tenant": str(claims.get("tid") or (entry or {}).get("realm") or ""),
        "audience": _text(claims.get("aud")),
        "scopes": _text(claims.get("scp") or claims.get("roles") or (entry or {}).get("target")),
        "client": str(next((claims[name] for name in CLIENT_CLAIMS if claims.get(name)), "") or (entry or {}).get("clientId") or ""),
        "issued": issued,
        "expires": stamp(expires) if expires else "",
        "status": status_for(expires or 0, readable, now),
        "seen": "",
        "when_seen": SEEN_UNKNOWN,
        "algorithm": str(header.get("alg") or ""),
        "fingerprint": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "length": len(token),
        "claims": claims,
        "header": header,
        "entry": {key: value for key, value in (entry or {}).items() if key != "secret"},
        "places": [],
        "stored_in": "",
        "found_in": 0,
        "rec": None,
        "more_recs": [],
        "_expires": expires or 0,
    }


def _place(record: IdbRecord, entry: dict[str, Any] | None = None) -> dict[str, Any]:
    """Describe where a record stores a token."""
    when = stamp((entry or {}).get("cachedAt") or (entry or {}).get("lastUpdatedAt"))
    return {"source": f"{record.database} / {record.store}", "key": mask(str(record.key_text)), "file": record.source, "state": record.state, "time": when, "time_label": TIME_LABELS["entry"] if when else ""}


def _epoch(text: str) -> Any:
    """Read a UTC time text as a Unix time."""
    try:
        return datetime.strptime(text[: zone.STAMP_LENGTH], STAMP_FORMAT).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _seen(row: Row) -> None:
    """Work out the latest time the data gives for a token and whether it was valid then."""
    times = [place["time"] for place in row["places"] if place.get("time") and _epoch(place["time"]) is not None]
    row["seen"] = max(times, key=_epoch) if times else ""
    if row["seen"] and row["_expires"]:
        row["when_seen"] = SEEN_VALID if row["_expires"] >= _epoch(row["seen"]) else SEEN_EXPIRED


def _add(found: Found, token: str, entry: dict[str, Any] | None, now: float, record: IdbRecord | None = None, place: dict[str, Any] | None = None, owner: str | None = None) -> None:
    """Add a token and where it was found to the rows, once however many places it is in."""
    row = found.get((owner, token))
    if row is None:
        header, claims = decode(token)
        row = found[(owner, token)] = _new(token, entry, claims, header, now)
        if owner:
            row[profiles.PROFILE] = owner
    elif entry and not row["entry"]:
        fresh = _new(token, entry, row["claims"], row["header"], now)
        row.update({name: fresh[name] for name in ("kind", "client", "scopes", "tenant", "issued", "expires", "status", "entry", "_expires") if fresh[name] or name == "entry"})
    if record is not None and all(record is not seen for seen in (row["rec"], *row["more_recs"])):
        if row["rec"] is None:
            row["rec"] = record
        else:
            row["more_recs"].append(record)
    if place is not None and place not in row["places"]:
        row["places"].append(place)
        row["stored_in"], row["found_in"] = row["places"][0]["source"], len(row["places"])


def log_hits(case: TeamsCase) -> Iterator[tuple[Row, Any, str, list[str]]]:
    """Give the web client log entries that hold tokens, with the tokens."""
    for item in case.log_files:
        if not item.get("tokens"):
            continue
        try:
            entries = logs.web_entries(item["path"])
        except OSError as failure:
            log.warning("The web client log %s could not be read for its tokens: %s", item["path"], failure)
            continue
        for number, utc, _, _, _, _, message in entries:
            if found := [token for token in (credentials.sign_in_secret(message), *credentials.TOKEN_RE.findall(message)) if token]:
                yield item, number, utc, found


def rows(case: TeamsCase, now: float | None = None, stats: dict[str, int] | None = None) -> Rows:
    """List the tokens of a case, those that end last first."""
    now = time.time() if now is None else now
    found: Found = {}
    owners = profiles.dump_owners(case)
    for record in credentials.flagged(case):
        entry = record.value if credentials.sign_in_secret(record.value) else None
        text = dumps(record.value, indent=None) + " " + str(record.key_text)
        tokens = [credentials.sign_in_secret(record.value), *credentials.TOKEN_RE.findall(text)]
        for token in dict.fromkeys(token for token in tokens if token):
            own = entry if token == credentials.sign_in_secret(record.value) else None
            _add(found, token, own, now, record, _place(record, own), owners.get(record.source))
    for item in case.cache_entries:
        stored = str(item.get("time") or "")
        stored = stored if _epoch(stored) is not None else ""
        for token in dict.fromkeys(credentials.TOKEN_RE.findall(f"{item.get('url') or ''} {dumps(item.get('headers') or '', indent=None)}")):
            address = urlsplit(item.get("url") or "")
            place = {"source": f"{CACHE_PLACE} / {address.netloc}", "key": mask(f"{address.scheme}://{address.netloc}{address.path}"), "file": item.get("source") or "", "state": item.get("state") or ""}
            _add(found, token, None, now, None, {**place, "time": stored, "time_label": TIME_LABELS["cache"] if stored else ""}, item.get(profiles.PROFILE))
    entries = 0
    for item, number, utc, tokens_found in log_hits(case):
        entries += 1
        place = {"source": f"{LOG_PLACE} / {item['name']}", "key": f"entry {number}", "file": item["path"], "state": "", "time": utc, "time_label": TIME_LABELS["log"] if utc else "", "log_path": item["path"], "line": number}
        for token in dict.fromkeys(tokens_found):
            _add(found, token, None, now, None, place, item.get(profiles.PROFILE))
    for row in found.values():
        _seen(row)
    if stats is not None:
        stats["log_entries"] = entries
    return sorted(found.values(), key=order, reverse=True)


def fill(case: TeamsCase) -> None:
    """Fill the tokens table of a case and note the tokens that could not be listed."""
    stats: dict[str, int] = {}
    case.tokens = rows(case, stats=stats)
    if missed := credentials.log_count(case) - stats["log_entries"]:
        case.info[INFO_KEY] = LOGGED.format(count=missed)
    else:
        case.info.pop(INFO_KEY, None)


def order(row: Row) -> tuple[Any, ...]:
    """Give the sort key of a token row."""
    return row["_expires"], row["kind"], row["fingerprint"]


def place_line(place: dict[str, Any]) -> str:
    """Describe a place a token is stored in, as HTML."""
    parts = [tail_path(place["file"], SOURCE_PARTS * 2), place["state"], f"{place['time_label']} {zone.convert(place['time'])} {zone.suffix()}" if place.get("time") else ""]
    return " · ".join(esc(part) for part in parts if part)


def places_html(row: Row, colors: Colors) -> str:
    """List the places a token is stored in, as HTML."""
    return "<br>".join(
        f"{esc(place['source'])} — {esc(place['key'][:PLACE_LIMIT * 3])}<br><span style='color:{colors['dim']}'>{place_line(place)}</span>" for place in row["places"]
    )


def claim_text(name: str, value: Any) -> str:
    """Write a claim's value, with the time it stands for when it is a time claim."""
    shown = mask(_text(value) if not isinstance(value, (dict, list)) else dumps(value, indent=None))
    when = stamp(value) if name in TIME_CLAIMS else ""
    return f"{shown[:CLAIM_LIMIT]}{'…' if len(shown) > CLAIM_LIMIT else ''}" + (f"  ({when} UTC)" if when else "")


def detail_html(row: Row, colors: Colors) -> str:
    """Describe a token as HTML for the detail pane."""
    claims, entry = row["claims"], row["entry"]
    seconds = seconds_of(claims.get("exp"))
    started = seconds_of(claims.get("iat"))
    pairs = [
        ("Type", row["kind"]),
        ("Status", f"{row['status']}. {STATUS_MEANING[row['status']]}"),
        ("Last seen (UTC)", row["seen"]),
        ("When last seen", f"{row['when_seen']}. {SEEN_MEANING[row['when_seen']]}"),
        ("Expires (UTC)", row["expires"]),
        ("Issued (UTC)", row["issued"]),
        ("Valid from (UTC)", stamp(claims.get("nbf"))),
        ("Lifetime", lifetime(seconds - started) if seconds and started else ""),
        ("Stored in the cache at (UTC)", stamp(entry.get("cachedAt"))),
        ("User", row["user"]),
        ("Name", str(claims.get("name") or "")),
        ("Tenant ID", row["tenant"]),
        ("User object ID", str(claims.get("oid") or "")),
        ("Audience (the service it is for)", row["audience"]),
        ("Issuer", str(claims.get("iss") or "")),
        ("Scopes", row["scopes"]),
        ("Client app ID", row["client"]),
        ("Signed with", row["algorithm"]),
        ("Length", f"{row['length']:,} characters"),
        ("SHA-256 of the token", row["fingerprint"]),
    ]
    html = [kv_table(pairs, colors)]
    if row["places"]:
        html.append(f"<h4 style='margin-bottom:2px'>Where it is stored ({len(row['places']):,})</h4><p style='margin-top:0'>{places_html(row, colors)}</p>")
    if entry:
        html.append("<h4 style='margin-bottom:2px'>The sign-in entry around it</h4>" + kv_table([(name, stamp(value) if name in ("cachedAt", "expiresOn", "extendedExpiresOn", "lastUpdatedAt") and stamp(value) else value) for name, value in sorted(entry.items())], colors))
    if claims:
        html.append("<h4 style='margin-bottom:2px'>Everything the token says</h4>" + kv_table([(name, claim_text(name, value)) for name, value in claims.items()], colors))
    html.append(f"<p style='color:{colors['dim']}'>The token itself is not shown here; right-click the row → Jump to Raw record for it. Times are in the zone chosen in View.</p>")
    return "".join(html)
