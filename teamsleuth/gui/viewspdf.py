"""Exports conversations as PDF files, one per conversation, optionally within a date range."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QUrl, Qt
from PyQt6.QtGui import QFont, QPageLayout, QPageSize, QPdfWriter, QTextDocument
from PyQt6.QtWidgets import QApplication, QFileDialog, QProgressDialog, QPushButton, QWidget

from teamsleuth import __appname__, audit, credentials, zone
from teamsleuth.aliases import Row, Rows
from teamsleuth.gui.pages import TablePage, bubble_resources, confirm_credentials
from teamsleuth.render import DEFAULT_COLORS
from teamsleuth.util import norm_path

from teamsleuth.gui.viewsbase import best_version, show_saved


PDF_PAGE_SIZE = QPageSize.PageSizeId.Letter
PDF_FONT_POINTS = 10
PDF_NAME_LIMIT = 80
PDF_ID_SUFFIX = 8
PDF_SPAN_START, PDF_SPAN_END = "the start", "the end"
PDF_NOTHING_IN_RANGE = "{title}: no message in the range"
WHOLE_DAY_START = " 00:00:00"
UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def wire_pdf_button(page: TablePage, button: QPushButton, export: Callable[[Rows], Any]) -> None:
    """Make a button export the selected rows of a page and show how many that is."""

    def update() -> None:
        """Set the button's text and whether it can be clicked."""
        rows = page.selected_rows()
        button.setEnabled(bool(rows))
        button.setText(f"Export {len(rows):,} as PDF…" if len(rows) > 1 else "Export PDF…")

    button.clicked.connect(lambda: export(page.selected_rows()))
    page.table.selectionModel().selectionChanged.connect(update)
    update()


def pdf_file_stem(row: Row) -> str:
    """Give a safe file name, without the extension, for the PDF of a conversation."""
    title = UNSAFE_NAME.sub("_", row["title"] or "").strip(" ._")[:PDF_NAME_LIMIT] or "conversation"
    suffix = UNSAFE_NAME.sub("", row["id"] or "").replace(".", "")[-PDF_ID_SUFFIX:]
    stem = f"{title} [{suffix}]" if suffix else title
    return f"{stem} ({UNSAFE_NAME.sub('_', row['profile'])})" if row.get("profile") else stem


def write_pdf(path: str | Path, title: str, html: str, resources: Callable[[str], dict[str, Any]] | None = None) -> None:
    """Write some HTML to a PDF file."""
    document = QTextDocument()
    document.setDefaultFont(QFont(QApplication.font().family(), PDF_FONT_POINTS))
    for name, image in {**bubble_resources(html, Qt.GlobalColor.white), **(resources(html) if resources else {})}.items():
        document.addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)
    document.setHtml(html)
    writer = QPdfWriter(norm_path(path))
    writer.setPageSize(QPageSize(PDF_PAGE_SIZE))
    writer.setPageOrientation(QPageLayout.Orientation.Landscape)
    writer.setTitle(title)
    writer.setCreator(__appname__)
    document.print(writer)


def one_per_conversation(rows: Iterable[Row]) -> Rows:
    """Keep the best version of each conversation."""
    chosen: dict[Any, Row] = {}
    for row in rows:
        key = (row.get("profile"), row["id"])
        if key not in chosen or best_version(row) < best_version(chosen[key]):
            chosen[key] = row
    return list(chosen.values())


def time_span(messages: Iterable[Row]) -> tuple[str, str] | None:
    """Give the first and last times of some messages, or None if none has a time."""
    times = sorted(zone.convert(message["time"])[: zone.STAMP_LENGTH] for message in messages if message.get("time"))
    return (times[0], times[-1]) if times else None


def in_span(message: Row, first: str, last: str) -> bool:
    """Tell whether a message was sent within a range; an empty end is open."""
    if not (first or last):
        return True
    stamp = (message.get("time") or "")[: zone.STAMP_LENGTH]
    return bool(stamp) and (not first or stamp >= first[: zone.STAMP_LENGTH]) and (not last or stamp <= last[: zone.STAMP_LENGTH])


def span_name(first: str, last: str) -> str:
    """Name a range of times for a file name."""

    def short(text: str) -> str:
        """Shorten a time to its day when it is the start or end of one."""
        return text[:10] if text.endswith((WHOLE_DAY_START, " 23:59:59")) else text[: zone.STAMP_LENGTH].replace(":", ".")

    return f"messages {short(first) if first else PDF_SPAN_START} to {short(last) if last else PDF_SPAN_END}"


def export_pdfs(
    parent: QWidget | None,
    rows: Sequence[Row],
    transcript: Callable[[Row, Mapping[str, str]], str | None],
    resources: Callable[[str], dict[str, Any]] | None = None,
    suffix: str = "",
    what: str = "",
) -> None:
    """Ask for a folder and write a PDF of each conversation in it."""
    rows = one_per_conversation(rows)
    if not rows:
        return
    folder = QFileDialog.getExistingDirectory(parent, f"Choose a folder for {len(rows):,} PDF{'s' if len(rows) != 1 else ''}")
    if not folder:
        return
    folder = norm_path(folder)
    progress = QProgressDialog("Preparing…", "Cancel", 0, len(rows), parent)
    progress.setWindowTitle("Export PDF")
    progress.setMinimumDuration(0)
    progress.setAutoClose(False)
    progress.setAutoReset(False)
    used: set[str]
    written: list[Path]
    failed: list[str]
    skipped: list[str]
    used, written, failed, skipped, agreed = set(), [], [], [], False
    for number, row in enumerate(rows):
        progress.setLabelText(f"{number + 1} of {len(rows)}: {row['title'] or row['id']}")
        progress.setValue(number)
        QApplication.processEvents()
        if progress.wasCanceled():
            break
        stem = f"{pdf_file_stem(row)} ({UNSAFE_NAME.sub('_', suffix)})" if suffix else pdf_file_stem(row)
        path, copy = Path(folder) / f"{stem}.pdf", 1
        while path.name.lower() in used or path.exists():
            copy += 1
            path = Path(folder) / f"{stem} ({copy}).pdf"
        html = transcript(row, DEFAULT_COLORS)
        if html is None:
            skipped.append(PDF_NOTHING_IN_RANGE.format(title=row["title"] or row["id"]))
            continue
        used.add(path.name.lower())
        if not agreed and (held := credentials.held_in_text(html)):
            if not confirm_credentials(parent, "A transcript PDF", held):
                break
            agreed = True
        try:
            write_pdf(path, row["title"] or row["id"], html, resources)
            written.append(path)
        except OSError as error:
            failed.append(f"{path.name}: {error}")
    progress.close()
    audit.record("Conversations exported to PDF", f"{len(written):,} file(s) to {folder}: {audit.keys_text(path.name for path in written)}" + (f"; {what}" if what else "") + (f"; {len(skipped):,} left out as empty" if skipped else ""))
    text = f"Wrote {len(written):,} PDF{'s' if len(written) != 1 else ''} to:\n{folder}"
    if skipped:
        text += "\n\nLeft out:\n" + "\n".join(skipped[:10])
    if failed:
        text += "\n\nFailed:\n" + "\n".join(failed[:10])
    show_saved(parent, "Export PDF", text, folder, written[0] if len(written) == 1 else None, bool(failed))
