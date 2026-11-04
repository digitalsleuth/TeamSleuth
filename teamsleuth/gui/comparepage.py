from PyQt6.QtWidgets import QLabel

from teamsleuth import compare, zone
from teamsleuth.derive import TITLES
from teamsleuth.gui.pages import FILTER_ALL, TablePage
from teamsleuth.gui.results import describe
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


def readable(field, value):
    return html_to_text(value) if field in HTML_FIELDS else value


def what_changed(change):
    if change["change"] == compare.ADDED:
        return "Not in the baseline"
    if change["change"] == compare.REMOVED:
        return "Not in this case"
    parts = [f"{field}: {shorten(readable(field, old), VALUE_LIMIT) or '(empty)'} → {shorten(readable(field, new), VALUE_LIMIT) or '(empty)'}" for field, old, new in change["fields"][:SHOWN_FIELDS]]
    more = f" (+{len(change['fields']) - SHOWN_FIELDS} more)" if len(change["fields"]) > SHOWN_FIELDS else ""
    return "; ".join(parts) + more


def build_rows(changes, pages):
    indexes = {scope: {id(row): number for number, row in enumerate(page.model.rows)} for scope, page in pages.items()}
    rows = []
    for change in changes:
        row = change["after"] or change["before"]
        scope = change["scope"]
        rows.append(
            {
                **change,
                "type": TITLES.get(scope, scope),
                **describe(scope, row),
                "what": what_changed(change),
                "index": indexes.get(scope, {}).get(id(change["after"])) if change["after"] is not None else None,
            }
        )
    return rows


def cell_html(field, value):
    return f"<td><pre style='margin:0;white-space:pre-wrap'>{esc(readable(field, value))}</pre></td>"


def detail(row, colors):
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
    def __init__(self, baseline, changes, pages, goto, parent=None):
        label = QLabel()
        super().__init__(
            COLUMNS,
            detail=detail,
            default_filter=FILTER_ALL,
            stateful=False,
            actions=[("Show in its own table", lambda row: goto(row["scope"], row["index"]) if row["index"] is not None else None)],
            extra_widgets=[label],
            layout_key="comparison",
            parent=parent,
        )
        self.baseline = baseline
        self.goto = goto
        totals = {kind: sum(1 for change in changes if change["change"] == kind) for kind in (compare.ADDED, compare.REMOVED, compare.CHANGED)}
        label.setText(f"Baseline: {baseline}   —   {totals[compare.ADDED]:,} added, {totals[compare.REMOVED]:,} removed, {totals[compare.CHANGED]:,} changed")
        self.set_rows(build_rows(changes, pages))
        if not changes:
            self.view.setHtml(HINT.format(**self.colors))
