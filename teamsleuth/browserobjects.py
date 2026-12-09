"""Plain dictionaries for browser objects that are stored in IndexedDB values."""

from typing import Any, Sequence

from teamsleuth.aliases import Row

KEY_FORMATS = {"secret": "raw", "public": "spki", "private": "pkcs8"}


def used(bits: int, names: Sequence[str], first: int = 0) -> list[str]:
    """Name the flags that are set in a bit field."""
    return [name for position, name in enumerate(names) if bits >> (first + position) & 1]


def crypto_key(algorithm: Any, kind: str, extractable: Any, usages: Any, key_data: Any, details: Row | None = None, data_format: str | None = None) -> Row:
    """Describe a stored CryptoKey as a dictionary."""
    return {
        "__class__": "CryptoKey",
        "algorithm": algorithm,
        "type": kind,
        "extractable": extractable,
        "usages": usages,
        **(details or {}),
        "key_data_format": data_format or KEY_FORMATS[kind],
        "key_data": key_data,
    }
