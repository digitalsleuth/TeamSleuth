"""Tells reactions apart from thread-follow entries in a message's emotions."""

from typing import Any

from teamsleuth.aliases import Row

FOLLOW_KEY = "follow"
FOLLOW_KINDS = {"1": "Followed", "0": "Unfollowed"}
UNKNOWN_FOLLOW = "Follow entry, meaning not known"
FOLLOW_CATEGORY = "Thread follow"
NO_ONE = "no one listed"


def reaction_entries(emotions: list[Any]) -> list[Row]:
    """Keep the entries that are reactions."""
    return [item for item in emotions if isinstance(item, dict) and item.get("key") != FOLLOW_KEY]


def follow_entries(emotions: list[Any]) -> list[Row]:
    """Keep the entries that are thread follows."""
    return [item for item in emotions if isinstance(item, dict) and item.get("key") == FOLLOW_KEY]


def follow_kind(user: Row) -> tuple[str, str]:
    """Say what a follow entry means, with a note when the value is not known."""
    value = str(user.get("value"))
    return (FOLLOW_KINDS[value], "") if value in FOLLOW_KINDS else (UNKNOWN_FOLLOW, f"value {value}")


def reaction_text(emotions: list[Any]) -> str:
    """List the reactions with how many people gave each."""
    return ", ".join(
        f"{item.get('key')}×{len(item['users'])}" if item.get("users") else f"{item.get('key')} ({NO_ONE})" for item in reaction_entries(emotions)
    )
