"""Holds the texts, settings keys and sizes the main window uses, and the base its mixins are type-checked against."""

from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QMargins
from PyQt6.QtWidgets import QListWidgetItem, QMainWindow, QPushButton, QTableView, QWidget

if TYPE_CHECKING:
    from teamsleuth.gui.pages import TablePage

from teamsleuth import casefile, columns as cols
from teamsleuth.gui import report as reports

if TYPE_CHECKING:

    class MixinBase(QMainWindow):
        """Declares the state the window mixins share, for the type checker only."""

        case: Any
        case_path: str
        tags_warned: bool
        tags_dirty: bool
        searches_dirty: bool
        pending: Any
        worker: Any
        hidden_sources: set[str]
        shown_file: tuple[str, str] | None
        scoped: dict[str, TablePage]
        entries: dict[str, tuple[str, QWidget]]
        pages: list[QWidget]
        focused_table: QTableView | None
        groups: dict[str, tuple[QPushButton, list[QListWidgetItem]]]

else:
    MixinBase = object

NOT_READ_STATUS =" — {:,} file(s) could not be read (see the Overview)"
NOT_EMBEDDED_STATUS = " — {:,} file(s) NOT embedded"
SAVED_WITHOUT = "The case was saved, but {:,} file(s) could not be read and are NOT embedded in it. Keep the originals. The Overview lists them under “{}”. Saved to:"
NO_DATA_TITLE = "No usable Teams data"
NO_DATA_TEXT = "No usable Teams data was found in:\n\n{folders}\n\n"
NO_DATA_LISTED = "Each is still listed as a data source (on the Sources page and in the Data Sources menu), with no rows, and the Overview warns about it."
NO_DATA_NOTHING_ELSE = "Nothing else was found either, so the case is empty. The Overview says which folders were searched."
LAST_FOLDER_KEY = "paths/last_folder"
LAST_CASE_DIR_KEY = "paths/last_case_dir"
ZONE_KEY = "display/time_zone"
PARALLEL_KEY = "parse/parallel"
RECENT_KEY = "paths/recent_cases"
RECENT_LIMIT = 10
CASE_SUFFIXES = (casefile.EXTENSION, ".teamscase")
CASE_FILTER = f"Teams case (*{casefile.EXTENSION});;All files (*)"
REPORT_FILTERS = {"html": "HTML page (*.html);;All files (*)", "pdf": "PDF document (*.pdf);;All files (*)"}
REPORT_TITLE = reports.TITLE
REPORT_KEY = "report/{}"
REMEMBERED_FIELDS = ("author", "organization")
LABEL_PARTS = 3
HIDDEN_ITEM = "That item is hidden by the Data Sources menu, the source file filter or the Tags filter. Show all data sources (Data Sources menu), all source files (View menu) and all items (Tags menu), then try again."
FILE_NOTE = "Only results from {name}  —  click to show everything"
NAV_KEYS = {"log_files": "logs"}
SELECTED_NOTE = "Selected: {count:,}"
RECORD_MENU_WIDTH = 90
SELECTED_STYLE = "QLabel {{ border: 1px solid {dim}; border-radius: 4px; padding: 0 8px; color: {text}; }}"
INVENTORY_COLUMNS = [
    ("Type", "label", 150),
    ("Path (relative to the selected folder)", "rel", 560),
    ("Size", "size_text", 80),
    ("Note", "note", 220),
    ("SHA-256", "sha256", 480),
]
START_SIZE = (680, 350)
FULL_SIZE = (1500, 900)
NAV_WIDTH = 210
NAV_STYLE = (
    "QListWidget { border: none; border-right: 1px solid palette(mid); outline: 0; padding: 6px 0; }"
    "QListWidget::item { padding: 5px 12px; margin: 1px 8px; border-radius: 6px; }"
    "QListWidget::item:selected { background: palette(highlight); color: SELECTED_TEXT; }"
    "QListWidget::item:hover:!selected:enabled { background: palette(midlight); }"
    "QListWidget::item:disabled { color: palette(mid); }"
)
ITEM_INSET = QMargins(8, 1, 8, 1)
HEADER_PADDING = "0 8px"
SUB_ITEM_INDENT = 14
HEADER_HEIGHT = 30
ABOUT_ICON_SIZE = 96
STATUS_INDENT = 10
EXPORT_CASE_TITLE = "Save the tagged items as a new case"
ADD_TITLE = "Add a folder to the case"
NAV = (
    ("", ("start", "overview", "sources", "user_profiles", "search")),
    ("Communication", ("conversations", "messages", "notifications", "loop_texts", "whiteboards", "people", "contacts", "team_tags", "tabs", "calendar", "meetings", "calls", "cards")),
    ("Evidence", ("files", "links", "downloads", "app_visits", "activity","search_history", "reactions", "markers", "events", "log_events", "app_state", "sync_history", "missing_threads", "tokens", "timeline")),
    ("Source data", ("cache_entries", "raw", "blobs", "logs", "other", "inventory")),
    ("Tags", ("tagged", "notes")),
    ("Compare", ("comparison",)),
)
TAG_ENTRIES = {"log_files": "logs"}
NAV_TITLES = {
    "start": "Start",
    "overview": "Overview",
    "sources": "Sources",
    "tokens": "Tokens",
    "raw": "Raw records",
    "blobs": "Blobs",
    "logs": "Logs",
    "other": "Other artifacts",
    "inventory": "Inventory",
    "tagged": "Tagged items",
    "notes": "Notes",
    "comparison": "Differences",
    "search": "Search",
    **{attribute: title for attribute, title, _ in cols.TABLES},
}
