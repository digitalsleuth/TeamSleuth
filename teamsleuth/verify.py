"""Checks a saved case file: its database structure, the checksum of its parsed contents, its embedded source files and its audit trail."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from teamsleuth import audit, casefile
from teamsleuth.aliases import Cancel, Progress
from teamsleuth.idb import check_cancel
from teamsleuth.reading import PathLike, sha256_file
from teamsleuth.util import human_size

Finding = tuple[str, str, str]
OK, FAILED, NOTE = "ok", "failed", "note"
LISTED = 10
REBUILT = "Added or removed data"
MARKS = {OK: "PASS", FAILED: "FAIL", NOTE: "NOTE"}


@dataclass
class Report:
    path: str
    file_sha256: str = ""
    findings: list[Finding] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """Tell whether no check failed."""
        return not any(status == FAILED for status, _, _ in self.findings)

    def text(self) -> str:
        """Write the report as text."""
        lines = [f"Case file: {self.path}", f"SHA-256 of the file as it was when the check began: {self.file_sha256}", ""]
        for status, label, detail in self.findings:
            lines.append(f"[{MARKS[status]}] {label}")
            lines.extend(f"        {line}" for line in detail.splitlines())
        lines += ["", "Result: " + ("every check passed" if self.passed else "AT LEAST ONE CHECK FAILED")]
        return "\n".join(lines)


def check_structure(connection: sqlite3.Connection) -> list[Finding]:
    """Check the structure of the case file's database."""
    problems = [row[0] for row in connection.execute("PRAGMA quick_check")]
    if problems == ["ok"]:
        return [(OK, "Database structure", "SQLite reports no damage.")]
    return [(FAILED, "Database structure", "\n".join(problems[:LISTED]))]


def check_content(connection: sqlite3.Connection, progress: Progress | None, cancel: Cancel | None) -> list[Finding]:
    """Check the parsed contents against the checksum recorded when the case was saved."""
    stored = connection.execute("SELECT value FROM meta WHERE key = ?", (casefile.DIGEST_KEY,)).fetchone()
    if not stored:
        return [(NOTE, "Parsed contents", "This case was saved by a version that did not record a checksum of the parsed contents, so they cannot be checked.")]
    if casefile.content_digest(connection, progress, cancel) == stored[0]:
        return [(OK, "Parsed contents", "The records and tables match the checksum recorded when the case was saved (tags, saved searches and details are not part of it, as they can be edited).")]
    return [(FAILED, "Parsed contents", "The records or tables differ from the checksum recorded when the case was saved.")]


def check_embedded(connection: sqlite3.Connection, progress: Progress | None, cancel: Cancel | None) -> list[Finding]:
    """Check each embedded source file against its recorded size and SHA-256."""
    present = connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'sources'").fetchone()
    sources = connection.execute("SELECT id, path, size, sha256, chunks FROM sources ORDER BY id").fetchall() if present else []
    if not sources:
        return [(NOTE, "Embedded files", "This case has no embedded source files.")]
    total = sum(size for _, _, size, _, _ in sources) or 1
    bad: list[str]
    done, bad = 0, []
    for number, path, size, expected, chunks in sources:
        digest, length, found, reason = hashlib.sha256(), 0, 0, ""
        try:
            for (data,) in connection.execute("SELECT data FROM source_chunks WHERE source = ? ORDER BY seq", (number,)):
                check_cancel(cancel)
                part = zlib.decompress(data)
                digest.update(part)
                length += len(part)
                found += 1
                done += len(part)
                if progress:
                    progress(f"Checking {Path(path).name}", min(done, total), total)
        except zlib.error as failure:
            reason = f"stored data is damaged ({failure})"
        if not reason and found != chunks:
            reason = f"{found} of {chunks} stored pieces are present"
        elif not reason and length != size:
            reason = f"{human_size(length)} found, {human_size(size)} recorded"
        elif not reason and digest.hexdigest() != expected:
            reason = "the SHA-256 differs from the one recorded when the file was embedded"
        if reason:
            bad.append(f"{path}: {reason}")
    if not bad:
        return [(OK, "Embedded files", f"{len(sources):,} file(s), {human_size(total)}: size and SHA-256 match what was recorded when each was embedded.")]
    more = [f"… and {len(bad) - LISTED:,} more"] if len(bad) > LISTED else []
    return [(FAILED, "Embedded files", f"{len(bad):,} of {len(sources):,} file(s) do not match:\n" + "\n".join(bad[:LISTED] + more))]


def check_audit(path: PathLike) -> list[Finding]:
    """Check the chain of checksums of the audit trail."""
    count, broken = audit.check_chain(path)
    if not count:
        return [(NOTE, "Audit trail", "The case has no audit trail yet.")]
    if broken is None:
        return [(OK, "Audit trail", f"{count:,} entries; the chain of checksums that links them is intact.")]
    return [(FAILED, "Audit trail", f"The chain breaks at entry {broken}: an entry was changed, removed or inserted.")]


def check_added(connection: sqlite3.Connection, path: PathLike) -> list[Finding]:
    """Check that the audit trail records the present checksum, for a case that had data added or removed."""
    details = dict(connection.execute("SELECT key, value FROM meta"))
    if casefile.AUDIT_BASE_KEY not in details:
        return []
    last = next((item for item in reversed(audit.read(path)) if item["action"] in (audit.FOLDER_ADDED, audit.SOURCE_REMOVED, audit.ITEMS_REMOVED)), None)
    if last and str(last["detail"]).endswith(f"{audit.CHECKSUM_AFTER}{details.get(casefile.DIGEST_KEY)}"):
        return [(OK, REBUILT, "Data or items were added to or removed from this case, and the audit trail records the present checksum of the parsed contents.")]
    return [(FAILED, REBUILT, "Data or items were added to or removed from this case, but the audit trail does not record the present checksum of the parsed contents.")]


def run(path: PathLike, progress: Progress | None = None, cancel: Cancel | None = None) -> Report:
    """Run every check on a case file and give the report."""
    path = os.path.abspath(path)
    done = 0
    total = os.path.getsize(path) or 1

    def hashed(size: int) -> None:
        """Count the bytes hashed and report progress."""
        nonlocal done
        done += size
        check_cancel(cancel)
        if progress:
            progress("Hashing the case file", min(done, total), total)

    report = Report(path, sha256_file(path, hashed))
    connection = casefile.open_case_file(path)
    try:
        for label, check in (
            ("Database structure", lambda: check_structure(connection)),
            ("Parsed contents", lambda: check_content(connection, progress, cancel)),
            ("Embedded files", lambda: check_embedded(connection, progress, cancel)),
            ("Audit trail", lambda: check_audit(path)),
            (REBUILT, lambda: check_added(connection, path)),
        ):
            try:
                report.findings += check()
            except sqlite3.DatabaseError as failure:
                report.findings.append((FAILED, label, f"Could not be read: {failure}"))
    finally:
        connection.close()
    return report
