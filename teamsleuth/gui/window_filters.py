"""The part of the main window that sets the time zone and filters the data sources and the source file shown."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from PyQt6.QtWidgets import QInputDialog

from teamsleuth import audit, links, log, profiles, zone
from teamsleuth.gui import views
from teamsleuth.gui.dialogs import SourceFileDialog
from teamsleuth.gui.filespage import FilesPage
from teamsleuth.gui.pages import TablePage
from teamsleuth.scheme import settings
from teamsleuth.util import norm_path
from teamsleuth.gui.windowconst import FILE_NOTE, ZONE_KEY, MixinBase


class FiltersMixin(MixinBase):
    def _sync_zone(self) -> None:
        """Show the time zone in the menu and the status bar."""
        self.zone_actions[zone.state["mode"]].setChecked(True)
        self.zone_note.setText(f"Times: {zone.suffix()}   ")
        self.zone_note.setToolTip(f"All times are shown in {zone.name()}. Change it under View → Time zone.")

    def _choose_zone(self, mode: str) -> None:
        """Change the time zone in which times are shown."""
        if mode == zone.FIXED:
            labels = [zone.offset_text(minutes) for minutes in zone.OFFSETS]
            current = zone.offset_text(zone.state["minutes"]) if zone.state["mode"] == zone.FIXED else zone.offset_text(0)
            label, accepted = QInputDialog.getItem(self, "Time zone", "Show all times as:", labels, labels.index(current), False)
            if not accepted:
                self._sync_zone()
                return
            zone.set_zone(zone.FIXED, zone.OFFSETS[labels.index(label)])
        else:
            zone.set_zone(mode)
        settings().setValue(ZONE_KEY, zone.dump())
        self._zone_changed()

    def _zone_changed(self) -> None:
        """Redraw the pages after a change of the time zone."""
        self._sync_zone()
        log.info("Times are now shown in %s", zone.name())
        if self.case:
            audit.record("Time zone changed", f"Times are now shown in {zone.name()}")
        for page in self.findChildren(TablePage):
            page.refresh_display()
        if self.case and "overview" in self.entries:
            self._refresh_overview()

    def _sources_toggled(self, shown: bool) -> None:
        """Remember and apply whether the source column is shown."""
        settings().setValue(views.SOURCES_KEY, shown)
        raw = self.entries.get("raw")
        if raw:
            raw[1].set_sources_shown(shown)

    def source_names(self) -> list[str]:
        """List the names of the data sources of the case."""
        return sorted((self.case.accounts if self.case else {}), key=str.lower)

    def _fill_sources_menu(self) -> None:
        """Fill the Data Sources menu with an entry for each source."""
        menu = self.sources_menu
        menu.clear()
        names = self.source_names()
        counts = Counter(message.get(profiles.PROFILE) for message in self.case.messages)
        for name in names:
            action = menu.addAction(f"{name.replace('&', '&&')}  ({counts[name]:,} messages)")
            action.setCheckable(True)
            action.setChecked(name not in self.hidden_sources)
            action.setEnabled(name in self.hidden_sources or len(self.hidden_sources) < len(names) - 1)
            action.setToolTip(self.case.accounts[name].get("folder", ""))
            action.triggered.connect(lambda on, name=name: self.show_sources(self.hidden_sources - {name} if on else self.hidden_sources | {name}))
        menu.setToolTipsVisible(True)
        menu.addSeparator()
        only = menu.addMenu("Show only")
        for name in names:
            only.addAction(name.replace("&", "&&")).triggered.connect(lambda _=False, name=name: self.show_sources(set(names) - {name}))
        show_all = menu.addAction("Show all data sources")
        show_all.setEnabled(bool(self.hidden_sources))
        show_all.triggered.connect(lambda _=False: self.show_sources(set()))

    def show_sources(self, hidden: Iterable[str]) -> None:
        """Hide the rows of the given data sources and show the others."""
        names = self.source_names()
        self.hidden_sources = set(hidden) & set(names)
        self._apply_sources(self.findChildren(TablePage))
        for page in self.pages:
            if isinstance(page, FilesPage):
                page.show_sources(self.hidden_sources, lambda path: profiles.label_for(self.case, path))
        shown = [name for name in names if name not in self.hidden_sources]
        listed = shown[0] if len(shown) == 1 else f"{len(shown)} of {len(names)}"
        self.source_note.setText(f"Data sources shown: {listed}   " if self.hidden_sources else "")
        self.source_note.setToolTip("\n".join(shown) if self.hidden_sources else "")
        if self.sources_menu.isVisible():
            for action, name in zip(self.sources_menu.actions(), names):
                action.setChecked(name not in self.hidden_sources)
                action.setEnabled(name in self.hidden_sources or len(self.hidden_sources) < len(names) - 1)

    def _apply_sources(self, tables: Iterable[TablePage]) -> None:
        """Pass the hidden data sources to some tables."""
        for table in tables:
            table.set_hidden_sources(self.hidden_sources)

    def source_files(self) -> list[tuple[Any, ...]]:
        """List the source files of the case with their record counts."""
        found: list[tuple[Any, ...]] = []
        for dump in self.case.dumps:
            counts = Counter(name for record in dump.records for name in record.files)
            found += [(dump.path, name, counts[name], name in dump.active_files if dump.active_files else None) for name in sorted(counts)]
        return found

    def choose_file(self) -> None:
        """Ask which source file to show results from."""
        if not self.case:
            return
        dialog = SourceFileDialog(self, self.source_files())
        if dialog.exec():
            self.show_file(dialog.chosen())

    def show_file(self, chosen: tuple[str, str] | None) -> None:
        """Show only the results from one source file, or from all of them."""
        if chosen == self.shown_file:
            return
        self.shown_file: tuple[str, str] | None = chosen
        accepts: Any = None
        if chosen:
            accepts = links.file_filter((record for dump in self.case.dumps for record in dump.records), *chosen)
            self.entries["raw"][1].show_all_sources()
        for page in self.scoped.values():
            page.set_file_filter(accepts)
        self.file_note.setText(FILE_NOTE.format(name=chosen[1]) if chosen else "")
        self.file_note.setToolTip(norm_path(Path(chosen[0]) / chosen[1]) if chosen else "")
        self.file_note.setVisible(bool(chosen))
        self.all_files_action.setEnabled(bool(chosen))
