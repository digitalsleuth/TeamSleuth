"""Finds readable sign-in tokens and stored private keys in the records, cache entries and logs of a case."""

from __future__ import annotations

import base64
import re
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING, Any

from teamsleuth.aliases import Cancel
from teamsleuth.idb import IdbDump, IdbRecord, check_cancel
from teamsleuth.util import loads_loose

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

FLAG = "readable-token"
INFO_KEY = "Readable sign-in tokens"
KEY_FLAG = "stored-key"
KEY_INFO_KEY = "Stored private and secret keys"
TOKENS = "readable sign-in tokens, or text shaped like them"
KEYS = "stored private or secret keys"
PRIVATE_KEY_TYPES = ("secret", "private")
OLD_PRIVATE_KEY_TYPES = ("SECRET", "PRIVATE", 2)
TOKEN_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
CUT_TOKEN_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{20,}")
SIGN_IN_TYPES = frozenset({"accesstoken", "refreshtoken", "idtoken"})
DEPTH_LIMIT = 32
SECRET_START = 48
CHECK_EVERY = 2000
NOT_CHECKED = "Cookies, cached page bodies, blob files, embedded source files, the desktop app’s logs and other files were not checked, and can hold credentials too."
FOUND = "Found in {places}. They are shown and saved exactly as stored. {rest}"
NONE_FOUND = "None found in raw records, in web cache addresses and headers, or in web client logs. " + NOT_CHECKED
KEYS_NOT_CHECKED = "Only keys and certificates that a browser stored as objects in decoded records are found: not a key written out as text, one in a file, or one in a record that could not be decoded."
KEYS_FOUND = "Found in {count:,} raw record(s). They are shown and saved exactly as stored. " + KEYS_NOT_CHECKED
KEYS_NONE_FOUND = "None found in raw records. " + KEYS_NOT_CHECKED


def sign_in_secret(value: Any) -> str:
    """Give the secret of a stored sign-in entry, or an empty text."""
    found = loads_loose(value) if isinstance(value, str) else value
    if not isinstance(found, dict) or str(found.get("credentialType", "")).lower() not in SIGN_IN_TYPES:
        return ""
    secret = found.get("secret")
    return secret if isinstance(secret, str) else ""


def _holds_shape(value: Any, depth: int = 0) -> bool:
    """Tell whether a value holds text shaped like a sign-in token."""
    if isinstance(value, str):
        return "eyJ" in value and bool(TOKEN_RE.search(value))
    if isinstance(value, (bytes, bytearray)):
        return b"eyJ" in value and _holds_shape(bytes(value).decode("latin-1"))
    if depth >= DEPTH_LIMIT:
        return False
    if isinstance(value, dict):
        return any(_holds_shape(item, depth + 1) for pair in value.items() for item in pair)
    if isinstance(value, (list, tuple, set)):
        return any(_holds_shape(item, depth + 1) for item in value)
    return False


def holds_token(value: Any) -> bool:
    """Tell whether a value holds a sign-in token or text shaped like one."""
    return bool(sign_in_secret(value)) or _holds_shape(value)


def _is_private(found: dict[str, Any]) -> bool:
    """Tell whether a decoded object is a private or secret key."""
    kind = found.get("__class__")
    if kind == "RTCCertificate":
        return bool(found.get("private_key_pem") or found.get("private_key_jwk"))
    return kind == "CryptoKey" and bool(found.get("key_data")) and (found.get("type") in PRIVATE_KEY_TYPES or found.get("key_type") in OLD_PRIVATE_KEY_TYPES)


def private_keys(value: Any, depth: int = 0) -> Iterator[dict[str, Any]]:
    """Give the private or secret key objects inside a value."""
    if depth >= DEPTH_LIMIT:
        return
    if isinstance(value, dict):
        if _is_private(value):
            yield value
            return
        value = value.values()
    elif not isinstance(value, (list, tuple)):
        return
    for item in value:
        yield from private_keys(item, depth + 1)


def holds_key(value: Any) -> bool:
    """Tell whether a value holds a private or secret key."""
    return next(private_keys(value), None) is not None


def flag(dumps: Iterable[IdbDump], cancel: Cancel | None = None) -> None:
    """Flag the records that hold tokens or keys."""
    records = (record for dump in dumps for record in dump.records)
    for number, record in enumerate(records):
        if number % CHECK_EVERY == 0:
            check_cancel(cancel)
        if FLAG not in record.flags and (holds_token(record.value) or holds_token(record.key)):
            record.flags.append(FLAG)
        if KEY_FLAG not in record.flags and holds_key(record.value):
            record.flags.append(KEY_FLAG)


def flagged(case: TeamsCase, marked: str = FLAG) -> list[IdbRecord]:
    """List the records of a case that carry a flag."""
    return [record for dump in case.dumps for record in dump.records if marked in record.flags]


def cache_count(case: TeamsCase) -> int:
    """Count the cache entries whose address or headers hold a token."""
    return sum(_holds_shape(row.get("url")) or _holds_shape(row.get("headers")) for row in case.cache_entries)


def log_count(case: TeamsCase) -> int:
    """Count the log entries that hold a token."""
    return sum(entry.get("tokens", 0) for entry in case.log_files)


def in_case(case: TeamsCase) -> list[str]:
    """List the kinds of credentials a case holds."""
    tokens = bool(flagged(case)) or bool(cache_count(case)) or bool(log_count(case))
    return [*([TOKENS] if tokens else []), *([KEYS] if flagged(case, KEY_FLAG) else [])]


def note(case: TeamsCase) -> str:
    """Describe where a case holds sign-in tokens."""
    records, cache, logged = flagged(case), cache_count(case), log_count(case)
    if not records and not cache and not logged:
        return NONE_FOUND
    signed_in = sum(bool(sign_in_secret(record.value)) for record in records)
    places = [f"{len(records):,} raw record(s) ({signed_in:,} of them stored sign-in entries)"]
    places += [f"{cache:,} web cache address or header set(s)"] if cache else []
    places += [f"{logged:,} web client log entry(ies)"] if logged else []
    return FOUND.format(places=" and ".join(places), rest=NOT_CHECKED)


def key_note(case: TeamsCase) -> str:
    """Describe where a case holds stored keys."""
    count = len(flagged(case, KEY_FLAG))
    return KEYS_FOUND.format(count=count) if count else KEYS_NONE_FOUND


def notes(case: TeamsCase) -> dict[str, str]:
    """Give the token and key notes by their info keys."""
    return {INFO_KEY: note(case), KEY_INFO_KEY: key_note(case)}


def set_note(case: TeamsCase) -> None:
    """Put the token and key notes in a case's info."""
    case.info.update(notes(case))


def secrets(case: TeamsCase) -> list[str]:
    """List the secrets of the stored sign-in entries."""
    return [secret for record in flagged(case) if (secret := sign_in_secret(record.value))]


def _written_as(found: dict[str, Any]) -> str:
    """Give the first characters of a key as it would be written out as text."""
    if found.get("private_key_pem"):
        lines = [line for line in found["private_key_pem"].splitlines() if line and "-----" not in line]
        return lines[0][:SECRET_START] if lines else ""
    if found.get("private_key_jwk"):
        key = loads_loose(found["private_key_jwk"])
        part = (key.get("d") or key.get("k")) if isinstance(key, dict) else None
        return str(part or "")[:SECRET_START]
    data = found.get("key_data")
    return f"base64:{base64.b64encode(data).decode('ascii')[:SECRET_START]}" if isinstance(data, (bytes, bytearray)) else ""


def key_starts(case: TeamsCase) -> set[str]:
    """Give the beginnings of the stored keys, as they would be written out as text."""
    return {text for record in flagged(case, KEY_FLAG) for found in private_keys(record.value) if (text := _written_as(found))}


def in_text(text: str, known: Iterable[str] = ()) -> bool:
    """Tell whether text holds a token or the start of a known secret."""
    return bool("eyJ" in text and CUT_TOKEN_RE.search(text)) or any(secret[:SECRET_START] in text for secret in known if len(secret) >= SECRET_START)


def held_in_text(text: str, case: Any = None) -> list[str]:
    """List the kinds of credentials that text holds."""
    tokens = in_text(text, secrets(case) if case else ())
    keys = bool(case) and any(start in text for start in key_starts(case))
    return [*([TOKENS] if tokens else []), *([KEYS] if keys else [])]
