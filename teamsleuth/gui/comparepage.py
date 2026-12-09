"""The page that lists what differs between the open case and a baseline case."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QWidget

from teamsleuth import compare, zone
from teamsleuth.aliases import Row, Rows
from teamsleuth.derive import TITLES
from teamsleuth.gui import jump
from teamsleuth.gui.pages import FittingLabel, TablePage
from teamsleuth.gui.results import describe, several_sources
from teamsleuth.gui.views import with_source
from teamsleuth.render import cell, esc
from teamsleuth.util import html_to_text, shorten

COLUMNS = [
    ("Change", "change", 80),
    ("Type", "type", 110),
    ("Time (UTC)", "time", 150),
    ("Who", "who", 150),
    ("Item", "item", 340),
    ("Context", "context", 220),
    ("What changed", "what", 460),
]
SHOWN_FIELDS = 4
VALUE_LIMIT = 60
HTML_FIELDS = ("content",)
TABLE_STYLE = "border='1' cellspacing='0' cellpadding='4' width='100%'"
HINT = "<p style='color:{dim}'>Nothing differs between the two cases in the compared tables.</p>"


def readable(field: str, value: Any) -> Any:
    """Give a compared value as text a person can read."""
    return html_to_text(value) if field in HTML_FIELDS else value


def what_changed(change: Row) -> str:
    """Summarise what changed in one difference."""
    if change["change"] == compare.ADDED:
        return "Not in the baseline"
    if change["change"] == compare.REMOVED:
        return "Not in this case"
    parts = [f"{field}: {shorten(readable(field, old), VALUE_LIMIT) or '(empty)'} → {shorten(readable(field, new), VALUE_LIMIT) or '(empty)'}" for field, old, new in change["fields"][:SHOWN_FIELDS]]
    more = f" (+{len(change['fields']) - SHOWN_FIELDS} more)" if len(change["fields"]) > SHOWN_FIELDS else ""
    return "; ".join(parts) + more


def build_rows(changes: Iterable[Row], pages: Mapping[str, TablePage]) -> Rows:
    """Build the rows of the page from the differences."""
    indexes = {scope: {id(row): number for number, row in enumerate(page.model.rows)} for scope, page in pages.items()}
    rows: Rows = []
    for change in changes:
        row = change["after"] or change["before"]
        scope = change["scope"]
        rows.append(
            {
                **change,
                "type": TITLES.get(scope, scope),
                **describe(scope, row, pages.get(scope)),
                "what": what_changed(change),
                "index": indexes.get(scope, {}).get(id(change["after"])) if change["after"] is not None else None,
            }
        )
    return rows


def cell_html(field: str, value: Any) -> str:
    """Build a table cell that shows a value."""
    return f"<td><pre style='margin:0;white-space:pre-wrap'>{esc(readable(field, value))}</pre></td>"


def detail(row: Row, colors: Mapping[str, str]) -> str:
    """Build the details of one difference."""
    head = f"<h3 style='margin-bottom:0'>{esc(row['change'])} — {esc(row['type'])}</h3><p style='margin:0;color:{colors['dim']}'>{esc(row['item'])}</p>"
    scope = row["scope"]
    compared = compare.SPECS[scope][1]
    before, after = row["before"], row["after"]
    if row["change"] == compare.CHANGED:
        body = "".join(f"<tr><td><b>{esc(field)}</b></td>{cell_html(field, old)}{cell_html(field, new)}</tr>" for field, old, new in row["fields"])
        table = f"<table {TABLE_STYLE}><tr><th>Field</th><th>Baseline</th><th>This case</th></tr>{body}</table>"
        versions = row["versions"]
        note = f"<p style='color:{colors['dim']}'>{versions[0]} version(s) in the baseline, {versions[1]} in this case; the versions that differ are compared.</p>"
    else:
        shown = after if after is not None else before
        body = "".join(f"<tr><td><b>{esc(field)}</b></td>{cell_html(field, cell(shown.get(field)))}</tr>" for field in compared if shown.get(field) not in (None, "", [], {}))
        table = f"<table {TABLE_STYLE}><tr><th>Field</th><th>Value</th></tr>{body}</table>"
        note = f"<p style='color:{colors['dim']}'>{'Only in this case' if after is not None else 'Only in the baseline'}; {zone.note()}</p>"
    return head + note + table


class ComparisonPage(TablePage):
    def __init__(self, baseline: str, changes: Sequence[Row], pages: Mapping[str, TablePage], goto: Callable[[str, int], Any], parent: QWidget | None = None) -> None:
        """Build the page with the differences and a line that names the baseline."""
        label = FittingLabel(Qt.TextElideMode.ElideMiddle)
        columns, layout_key = with_source(several_sources(pages), COLUMNS, "comparison")
        super().__init__(
            columns,
            detail=detail,
            stateful=False,
            extra_widgets=[label],
            layout_key=layout_key,
            parent=parent,
        )
        self.menu_hooks.append(lambda menu, row: row["index"] is not None and jump.add(menu, row["scope"], None, lambda: goto(row["scope"], row["index"])))
        self.baseline = baseline
        self.goto = goto
        totals = {kind: sum(1 for change in changes if change["change"] == kind) for kind in (compare.ADDED, compare.REMOVED, compare.CHANGED)}
        label.setText(f"Baseline: {baseline}   —   {totals[compare.ADDED]:,} added, {totals[compare.REMOVED]:,} removed, {totals[compare.CHANGED]:,} changed")
        self.set_rows(build_rows(changes, pages))
        if not changes:
            self.view.setHtml(HINT.format(**self.colors))
