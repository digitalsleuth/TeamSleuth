# ruff: noqa: F401, F811
"""Gathers the page views, helpers and their constants in one place for the main window."""

import json
import re
from datetime import datetime, timezone
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace
from PyQt6.QtCore import QTimer, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QAction, QDesktopServices, QFont, QPageLayout, QPageSize, QPdfWriter, QTextDocument
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QInputDialog,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from teamsleuth import __appname__, audit, cache, credentials, downloads, firefox, log, logevents, origins, reading, roster, visits, zone
from teamsleuth import addfolder, tokens
from teamsleuth.addfolder import ACCOUNT_INFO, NO_DETAILS, SOURCE_KEY, source_lines
from teamsleuth.casefile import MISSING_NOT_COLLECTED_KEY
from teamsleuth.teams import build_directory, teams_records
from teamsleuth.links import FILE_SCOPE, FILE_SEPARATOR, SOURCES_SCOPE, Link, selection
from teamsleuth.profiles import PROFILE, dump_owners
from teamsleuth.schema import PROBLEM_COLUMNS, PROBLEMS_HEADING, UNREAD_HEADING, ordered_problems, schema_warnings, unread_files
from teamsleuth import columns as cols
from teamsleuth import sources
from teamsleuth import discover
from teamsleuth.idb import CURRENT, DAMAGED_FLAG, LOG_PAGE_FLAG, PARTS_FLAG, RECOVERED, SNAPPY_VALUE_HEADER, UNUSED_FLAG, UNVERIFIED, check_cancel, from_firefox, shown_state
from teamsleuth.gui.hexview import HexView
from teamsleuth.gui.imagelinks import ImageLinks
from teamsleuth.gui.infostrip import InfoStrip
from teamsleuth.gui.rangebar import SpanDialog
from teamsleuth.gui.pages import TablePage, bubble_resources, confirm_credentials, image_resource
from teamsleuth.scheme import STATE_COLORS, settings
from teamsleuth.render import (
    DEFAULT_COLORS,
    FOCUS_ANCHOR,
    MESSAGE_LINK,
    TRANSCRIPT_LIMIT,
    cell,
    conversation_details,
    download_details,
    esc,
    kv_table,
    link_details,
    message_details,
    sync_details,
    visit_details,
    missing_details,
    notification_details,
    record_details,
    row_details,
    transcript_html,
)
from teamsleuth.util import dumps, human_size, norm_path, shorten, tail_path
from teamsleuth.gui.viewsbase import (
    DELETION_COLUMN_NOTE,
    SOURCE_LAYOUT,
    best_version,
    detail_for,
    original_message,
    show_saved,
    with_source,
)
from teamsleuth.gui.viewsoverview import (
    CREDENTIAL_FLAGS,
    IN_USE_TEXT,
    MISSING_FINDING,
    RAW_COUNT_RE,
    SOURCES_LINK_TEXT,
    SOURCES_NOTE,
    SOURCE_INFO_KEYS,
    UNREAD_COLUMNS,
    UNREAD_ERROR_LIMIT,
    UNREAD_FOLDER_PARTS,
    anchor,
    case_pairs,
    info_markup,
    legend_html,
    linked,
    overview_html,
    problems_html,
    source_entries,
    sources_html,
    sources_summary,
    unread_html,
    warnings_html,
)
from teamsleuth.gui.viewscache import (
    BLOB_HEX_WIDTH,
    BLOB_INFO_WIDTH,
    CachePage,
    FAILED_SHOWN,
    HEX_BODY_LIMIT,
    HEX_BYTES,
    IMAGE_LIMIT,
    IMAGE_WIDTH,
    INVALID_NAME_CHARS,
    JSON_PRETTY_LIMIT,
    LAST_BODY_DIR_KEY,
    MAX_NAME_LENGTH,
    NEEDLE_SHOWN,
    SEARCH_BODY_LIMIT,
    TEXT_PREVIEW_CHARS,
    ask_body_search,
    cache_bodies_saved,
    cache_body,
    cache_detail,
    cache_file_name,
    free_path,
    save_cache_bodies,
    save_cache_body,
    search_cache_bodies,
    write_cache_bodies,
)
from teamsleuth.gui.viewspdf import (
    PDF_FONT_POINTS,
    PDF_ID_SUFFIX,
    PDF_NAME_LIMIT,
    PDF_NOTHING_IN_RANGE,
    PDF_PAGE_SIZE,
    PDF_SPAN_END,
    PDF_SPAN_START,
    UNSAFE_NAME,
    WHOLE_DAY_START,
    export_pdfs,
    in_span,
    one_per_conversation,
    pdf_file_stem,
    span_name,
    time_span,
    wire_pdf_button,
    write_pdf,
)
from teamsleuth.gui.viewsraw import (
    ALL_RECORDS_CHOICE,
    CHOOSER_LEAST,
    ESCAPED_BACKSLASH,
    ESCAPED_BREAKS,
    PREVIEW_CHARS,
    RAW_NOTE_CHOICES,
    RAW_WARNING_PREFIXES,
    RawPage,
    SOURCES_KEY,
    TREE_WIDTH,
    raw_choices,
    raw_columns,
    raw_search_text,
    unbroken,
)
from teamsleuth.gui.viewsblobs import (
    BLOB_COLUMNS,
    BlobsPage,
    MAGIC,
    blob_detail,
    blob_rows,
    blobs_page,
    open_folder,
    save_blob,
)
from teamsleuth.gui.viewspages import (
    BOARD_BUTTON,
    CARDS_INFO,
    CARDS_TITLE,
    ConversationsPage,
    DOWNLOADS_INFO,
    DOWNLOADS_TITLE,
    LINKS_INFO,
    LINKS_TITLE,
    LOG_EVENTS_TITLE,
    LOOP_INFO,
    LOOP_TITLE,
    MESSAGE_JUMP_TEXT,
    MISSING_BANNER_NAME,
    MISSING_INFO,
    MISSING_TITLE,
    PAGE_CLASSES,
    PDF_SELECTED_AUDIT,
    PDF_SELECTED_MENU,
    PDF_SELECTED_NAME,
    PDF_SELECTED_NOTE,
    PDF_SPAN_NOTE,
    SYNC_INFO,
    SYNC_TITLE,
    TIMELINE_TIME,
    TOKENS_NONE,
    TOKENS_TITLE,
    VISITS_INFO,
    VISITS_TITLE,
    WHITEBOARD_INFO,
    WHITEBOARD_TITLE,
    build_table_pages,
    tokens_info,
)
