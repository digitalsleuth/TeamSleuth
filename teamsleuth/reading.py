"""Opens evidence files read-only, even when another program has them open, and records the files that could not be read."""

import contextlib
import hashlib
import io
import os
import shutil
import threading
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any, BinaryIO

from teamsleuth import log
from teamsleuth.util import long_path, norm_path

HASH_CHUNK = 1 << 20
GENERIC_READ = 0x80000000
SHARE_ALL = 0x1 | 0x2 | 0x4
OPEN_EXISTING = 3
ATTRIBUTE_NORMAL = 0x80
ACCESS_DENIED = 5
SHARING_VIOLATION = 32
INDEXEDDB_FOLDER = "IndexedDB"
NOT_READ = "not read"
IN_USE = "read while in use"
NOT_EMBEDDED = "not embedded"
OPEN_ELSEWHERE = "another program has it open and lets nothing else read it"
DENIED = "access denied: this account may not read it (running as administrator may help)"
PART_LOCKED = "another program has locked part of it"
GONE = "it was no longer there"
SHARED_REASON = "another program had it open"

_lock = threading.Lock()
_in_use: set[str] = set()
_refused: dict[str, str] = {}
_local = threading.local()
PathLike = str | Path


@contextlib.contextmanager
def unrecorded() -> Iterator[None]:
    """Within the block, do not record files that cannot be read or are in use."""
    before = getattr(_local, "quiet", False)
    _local.quiet = True
    try:
        yield
    finally:
        _local.quiet = before


def forget() -> None:
    """Clear the record of files in use and refused."""
    with _lock:
        _in_use.clear()
        _refused.clear()


def collected() -> tuple[list[str], dict[str, str]]:
    """Give the files read while in use and the files refused, with the reasons."""
    with _lock:
        return sorted(_in_use), dict(_refused)


def add(in_use: Iterable[str], refused: dict[str, str]) -> None:
    """Add files noted in another process to the record."""
    with _lock:
        _in_use.update(in_use)
        _refused.update(refused)


def problems() -> list[dict[str, str]]:
    """List the files that could not be read or were read while in use."""
    in_use, refused = collected()
    return [
        *({"path": path, "problem": NOT_READ, "reason": reason} for path, reason in sorted(refused.items())),
        *({"path": path, "problem": IN_USE, "reason": SHARED_REASON} for path in in_use if path not in refused),
    ]


def was_refused(path: PathLike) -> bool:
    """Tell whether a file was refused when it was opened."""
    with _lock:
        return shown(path) in _refused


def shown(path: PathLike) -> str:
    """Give a path as it is shown, without the long-path prefix."""
    text = str(path)
    return norm_path(f"\\\\{text[8:]}" if text.startswith("\\\\?\\UNC\\") else text.removeprefix("\\\\?\\"))


def not_listed(error: OSError) -> None:
    """Record a file or folder that a directory listing could not reach."""
    refuse(error.filename, why(error))


def refuse(path: PathLike, reason: str) -> None:
    """Record a file that could not be read, once, and log it."""
    if getattr(_local, "quiet", False):
        return
    name = shown(path)
    with _lock:
        fresh = name not in _refused
        _refused.setdefault(name, reason)
    if fresh:
        log.skipped("File could not be read", f"{name}: {reason}")


def why(error: Any) -> str:
    """Give the reason a file could not be read, in words."""
    if isinstance(error, FileNotFoundError):
        return GONE
    if getattr(error, "strerror", None) in (OPEN_ELSEWHERE, DENIED, PART_LOCKED):
        return error.strerror
    number = getattr(error, "winerror", None)
    if number == SHARING_VIOLATION:
        return OPEN_ELSEWHERE
    if number == ACCESS_DENIED or (not number and isinstance(error, PermissionError)):
        return DENIED
    return str(error)


def _open_shared(path: str) -> BinaryIO:
    """Open a file read-only while allowing every other program to read, write and delete it; Windows only."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    handle = kernel.CreateFileW(path, GENERIC_READ, SHARE_ALL, None, OPEN_EXISTING, ATTRIBUTE_NORMAL, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), "rb")


def open_binary(path: PathLike) -> BinaryIO:
    """Open a file for reading bytes, falling back to shared access when it is in use."""
    full = long_path(path)
    shared = False
    try:
        handle: BinaryIO = open(full, "rb")
    except FileNotFoundError:
        raise
    except PermissionError as failure:
        if os.path.isdir(full):
            raise
        if os.name != "nt":
            refuse(path, DENIED)
            raise
        try:
            handle, shared = _open_shared(full), True
        except OSError as second:
            refuse(path, why(second))
            raise PermissionError(failure.errno, why(second), str(path)) from None
    except OSError as failure:
        refuse(path, why(failure))
        raise
    if not os.fstat(handle.fileno()).st_size:
        handle.close()
        return io.BytesIO()
    if shared and not getattr(_local, "quiet", False):
        with _lock:
            _in_use.add(shown(path))
    return handle


def open_text(path: PathLike, **options: Any) -> io.TextIOWrapper:
    """Open a file for reading text."""
    return io.TextIOWrapper(open_binary(path), **options)


@contextlib.contextmanager
def whole(path: PathLike) -> Iterator[BinaryIO]:
    """Open a file for reading; note it if part of it turns out to be locked."""
    with open_binary(path) as handle:
        try:
            yield handle
        except PermissionError:
            refuse(path, PART_LOCKED)
            raise


def read_bytes(path: PathLike) -> bytes:
    """Read a whole file."""
    with whole(path) as handle:
        return handle.read()


def copy(source: PathLike, target: PathLike) -> None:
    """Copy a file, keeping its dates."""
    with open(long_path(target), "wb") as writer, whole(source) as reader:
        shutil.copyfileobj(reader, writer, HASH_CHUNK)
    try:
        shutil.copystat(long_path(source), long_path(target))
    except OSError:
        pass


def sha256_file(path: PathLike, step: Callable[[int], None] | None = None) -> str:
    """Give the SHA-256 of a file; step is told how many bytes each chunk read."""
    digest = hashlib.sha256()
    with whole(path) as handle:
        for chunk in iter(lambda: handle.read(HASH_CHUNK), b""):
            digest.update(chunk)
            if step:
                step(len(chunk))
    return digest.hexdigest()
