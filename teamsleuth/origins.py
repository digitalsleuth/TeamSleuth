"""Keeps the names that stand in for the source folders and data sources of a case, and applies them to paths and text for reports."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from teamsleuth.util import norm_path, path_of, tail_path

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

REPORT_FIELDS = ("author", "organization", "origins", "nicknames")
EXTRA_ROOTS_KEY = "Additional source folders"
SEARCHED_KEY = "Standard places searched"
OUTSIDE = "[outside the source folders]"
OUTSIDE_PARTS = 2
ABSOLUTE_RE = re.compile(r"^([A-Za-z]:|\\\\|/)")
AFTER_FOLDER = r"(?=$|[\\/;,\]\)\"”\n]|: | —|\.(?:\s|$))"


def report_fields(meta: Mapping[str, Any] | None) -> dict[str, Any]:
    """Give the report fields of a case's details."""
    return {name: (meta or {}).get(name, "") for name in REPORT_FIELDS}


def clean(folder: str | None) -> str:
    """Tidy a folder path, or give an empty text for none."""
    return norm_path(folder.strip()).rstrip("\\/") if folder and folder.strip() else ""


def _folded(path: str) -> str:
    """Give a path in the form folders are matched by: forward slashes, no slash at the end, case folded."""
    return path.replace("\\", "/").rstrip("/").casefold()


def source_roots(case: TeamsCase) -> list[str]:
    """List the source folders of a case."""
    extra = (case.info or {}).get(EXTRA_ROOTS_KEY, "")
    return [case.root, *(item for item in extra.split("; ") if item)]


def standard_searched(case: TeamsCase) -> list[str]:
    """List the standard places that were searched for a case."""
    return [item for item in (case.info or {}).get(SEARCHED_KEY, "").split("; ") if item]


def searched_folders(case: TeamsCase) -> list[str]:
    """List the folders that were searched, by source folder."""
    places = standard_searched(case)
    return [folder for root in source_roots(case) for folder in ([item for item in places if path_of(item).is_relative_to(path_of(root))] or [root])]


def suggested_folders(case: TeamsCase) -> list[str]:
    """List the folders to offer for naming: the source folders and those of the accounts."""
    return list(dict.fromkeys([*source_roots(case), *(account["folder"] for account in (case.accounts or {}).values() if account.get("folder"))]))


def source_databases(case: TeamsCase) -> list[str]:
    """List the paths of the databases of a case."""
    return [dump.path for dump in case.dumps]


def source_keys(case: TeamsCase) -> list[str]:
    """List the keys of the data sources of a case."""
    return sorted(case.accounts, key=str.lower) if case.accounts else [""]


def source_titles(case: TeamsCase, shown: Origins) -> dict[str, Any]:
    """Give the title shown for each data source of a case."""
    return {key: shown.text(key) if key else path_of(shown.path(case.root)).name or case.root for key in source_keys(case)}


def stored(meta: Mapping[str, Any] | None, field: str = "origins") -> dict[str, str]:
    """Read a stored mapping of texts from a case's details."""
    try:
        found = json.loads((meta or {}).get(field) or "{}")
    except ValueError:
        return {}
    return {key: value for key, value in found.items() if isinstance(value, str)} if isinstance(found, dict) else {}


def readable(name: str, value: Any) -> Any:
    """Describe a stored mapping in words, or give another value as it is."""
    if name == "origins":
        return ", ".join(f"{folder} shown as {original}" for folder, original in stored({name: value}).items())
    if name == "nicknames":
        return ", ".join(f"{source or 'the data source'} nicknamed {nickname}" for source, nickname in stored({name: value}, name).items())
    return value


def as_json(mapping: Mapping[str, str]) -> str:
    """Write a mapping as JSON, or an empty text for none."""
    return json.dumps(mapping, ensure_ascii=False) if mapping else ""


def to_stored(mapping: Mapping[str, str]) -> str:
    """Write the names given to folders as JSON for storing."""
    return as_json({clean(folder): original.strip() for folder, original in mapping.items() if clean(folder) and original.strip()})


def nicknames_to_stored(mapping: Mapping[str, str]) -> str:
    """Write the nicknames given to data sources as JSON for storing."""
    return as_json({source: nickname.strip() for source, nickname in mapping.items() if nickname.strip()})


def joined(shown: str, rest: str) -> str:
    """Join a shown folder name and the rest of a path with the separator the name uses."""
    if not rest:
        return shown
    written = shown if "/" in shown or "\\" in shown else rest
    separator = "/" if "/" in written and "\\" not in written else "\\"
    return f"{shown.rstrip(chr(92) + '/')}{separator}{rest.replace(chr(92), separator)}"


class Origins:
    def __init__(self, mapping: Mapping[str, str] | None = None, roots: Sequence[str] = (), known: Iterable[str] = (), nicknames: Mapping[str, str] | None = None) -> None:
        """Set up the names given to folders and the nicknames given to data sources."""
        given = {clean(folder): original.strip() for folder, original in (mapping or {}).items() if clean(folder) and original.strip()}
        self.given = given
        self.nicknames = dict(nicknames or {})
        self.known = [path for path in known if path]
        self.entries = dict(given)
        for number, root in enumerate(roots, 1) if given else ():
            if self.find(clean(root)) is None:
                self.entries[clean(root)] = "[source folder]" if len(roots) == 1 else f"[source folder {number}]"
        self.by_fold = {_folded(folder): shown for folder, shown in self.entries.items()}
        alternatives = "|".join(r"[\\/]".join(map(re.escape, re.split(r"[\\/]", folder))) for folder in sorted(self.entries, key=len, reverse=True))
        self.pattern: Any = re.compile(f"(?:{alternatives}){AFTER_FOLDER}", re.I) if alternatives else None

    def __bool__(self) -> bool:
        """Tell whether any folder has been given a name."""
        return bool(self.given)

    def named(self, source: str | None, title: str) -> str:
        """Give a data source title with its nickname, if it has one."""
        nickname = self.nicknames.get(source or "")
        return f"{title} (“{nickname}”)" if nickname else title

    def label(self, source: str) -> str:
        """Give the title of a data source with its nickname."""
        return self.named(source, self.text(source))

    def nicknamed_details(self, rendered: str, source: str) -> str:
        """Put the nickname of a data source into its rendered details."""
        if not source or source not in self.nicknames:
            return rendered
        rendered = rendered.replace(f">Data source</td><td>{html.escape(source)}</td>", f">Data source</td><td>{html.escape(self.label(source))}</td>", 1)
        heading = html.escape(f"— from “{source}”")
        return rendered.replace(f"{heading}</h3>", f"{html.escape(self.named(source, f'— from “{self.text(source)}”'))}</h3>", 1)

    def find(self, path: str) -> tuple[str, str] | None:
        """Find the named folder a path is in, with the rest of the path."""
        folded = _folded(path)
        for folder in sorted(self.entries, key=len, reverse=True):
            if folded == _folded(folder):
                return folder, ""
            if folded.startswith(_folded(folder) + "/"):
                return folder, path[len(folder.rstrip("\\/")) + 1 :]
        return None

    def stands_in(self, path: str) -> bool:
        """Tell whether a path is in a folder that was named only because it is a source folder."""
        found = self.find(norm_path(path)) if self else None
        return found is not None and found[0] not in self.given

    def path(self, value: Any) -> Any:
        """Give a path with its named folder shown, or a path outside the source folders cut short."""
        if not self or not value:
            return value
        text = norm_path(str(value))
        found = self.find(text)
        if found:
            return joined(self.entries[found[0]], found[1])
        separator = "/" if text.startswith("/") else "\\"
        return f"{OUTSIDE}{separator}{tail_path(text, OUTSIDE_PARTS).replace(chr(92), separator).lstrip('…' + separator)}" if ABSOLUTE_RE.match(text) else str(value)

    def text(self, value: Any) -> Any:
        """Give text with the named folders shown in place of the real ones."""
        if not self or not isinstance(value, str):
            return value

        def shown(found: re.Match[str]) -> str:
            """Give the name to show for a folder that was found."""
            replacement = self.by_fold[_folded(found.group(0))]
            return replacement.rstrip("\\/") if found.string[found.end() : found.end() + 1] in ("\\", "/") else replacement

        return self.pattern.sub(shown, value)

    def html(self, rendered: str, paths: Iterable[Any] = ()) -> str:
        """Give rendered HTML with the named folders shown in place of the real ones."""
        if not self:
            return rendered
        table: dict[str, str] = {}
        for path in map(str, filter(None, [*self.known, *paths])):
            if ABSOLUTE_RE.match(path) and path != path_of(path).anchor:
                shown = str(self.path(path))
                table[html.escape(path)] = html.escape(shown)
                table[html.escape(path.replace("\\", "\\\\"))] = html.escape(shown)
        if not table:
            return rendered
        pattern = "|".join(map(re.escape, sorted(table, key=len, reverse=True)))
        return re.sub(f"(?:{pattern})(?![\\w-])", lambda found: table[found.group(0)], rendered)


def for_case(case: TeamsCase) -> Origins:
    """Give the names that stand in for the folders and data sources of a case."""
    known = [path for dump in case.dumps for path in (dump.path, getattr(dump, "blob_dir", ""))]
    nicknames = {source: nickname for source, nickname in stored(case.meta, "nicknames").items() if source in source_keys(case)}
    return Origins(stored(case.meta), source_roots(case), known, nicknames)
