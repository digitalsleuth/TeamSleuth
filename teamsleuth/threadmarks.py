"""Reads whether a thread is saved or followed from the records that hold it."""

from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import Any

from teamsleuth.aliases import Row
from teamsleuth.idb import CURRENT, IdbRecord

SAVED_FIELD = "isRootSaved"
FOLLOW_FIELD = "followState"
SAVED = "Saved"
NOT_CURRENT = "not in the current record"
FOLLOW_STATES = {1: "Followed", 3: "Unfollowed"}
UNKNOWN = "meaning not known"


def root_of(record: IdbRecord) -> str:
    """Give the ID of the thread a record belongs to."""
    key = record.key if isinstance(record.key, list) else []
    return str(record.value.get("replyChainId") or (key[1] if len(key) > 1 else ""))


def saved_text(records: list[IdbRecord]) -> str:
    """Say whether any record marks the thread as saved."""
    flagged = [record for record in records if record.value.get(SAVED_FIELD) is True]
    if not flagged:
        return ""
    return SAVED if any(record.state == CURRENT for record in flagged) else f"{SAVED} ({NOT_CURRENT})"


def follow_text(records: list[IdbRecord]) -> str:
    """Say whether the thread is followed, from the newest record that holds the state."""
    holding = [record for record in records if record.value.get(FOLLOW_FIELD) is not None]
    if not holding:
        return ""
    current = [record for record in holding if record.state == CURRENT]
    value = max(current or holding, key=lambda record: record.seq).value[FOLLOW_FIELD]
    known = FOLLOW_STATES.get(value) if type(value) is int else None
    notes = [f"{FOLLOW_FIELD} {value}" if known else UNKNOWN, *([] if current else [NOT_CURRENT])]
    return f"{known or f'{FOLLOW_FIELD} {value}'} ({', '.join(notes)})"


def apply(rows: Iterable[Row], records: list[IdbRecord], owner: Callable[[Any], Any]) -> None:
    """Fill the saved and follow columns of message rows."""
    held: defaultdict[tuple[Any, str, str], list[IdbRecord]] = defaultdict(list)
    for record in records:
        held[(owner(record.database), str(record.value.get("conversationId")), root_of(record))].append(record)
    found = {key: (saved_text(group), follow_text(group)) for key, group in held.items()}
    for row in rows:
        row["saved"], row["thread_follow"] = found.get((owner(row["rec"].database), str(row["conversation_id"]), row["id"]), ("", ""))
