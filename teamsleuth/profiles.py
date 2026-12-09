"""Tells which browser profile or Teams install each source folder belongs to, and finds the profiles under a user folder."""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Iterable
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any, TypeVar

from teamsleuth import firefox, safari
from teamsleuth.util import MAC_GROUP_SUFFIX, is_windows_path, norm_path, path_key, path_of

if TYPE_CHECKING:
    from teamsleuth.teamsbase import TeamsCase

PathLike = str | PurePath
Folder = TypeVar("Folder", str, Path)

PROFILE = "profile"
EMPTY_KEY = "Folders with no Teams data"
NO_DATA_DETAIL = "no usable Teams data was found here"
EMPTY_PLACE = "(no Teams data)"
OTHER_FOLDERS = "(other folders)"
DESKTOP = "Teams desktop app"
CLASSIC = "classic Teams"
MAC_CONTAINER = "com.microsoft.teams2"
APP_PACKAGES = frozenset({"msteams_8wekyb3d8bbwe", "microsoftteams_8wekyb3d8bbwe", MAC_CONTAINER})
APP_PROFILE_PREFIX = "wv2profile_tf"
STORAGE_FOLDERS = frozenset({"indexeddb", "webstorage", "local storage", "session storage", "service worker"})
NOT_OPENED = "cannot be opened (try running as administrator)"
NOTHING_SEEN = "nothing seen in the usual places"
SHORT_NAME = 3
USERS_FOLDERS = (("Users",), ("Windows.old", "Users"))
USERS_FOLDER = "users"
OLD_WINDOWS = "windows.old"
STANDARD_PROFILES = frozenset({"public", "default", "default user", "all users", "defaultuser0", "defaultappcontainer", "shared", "guest"})
LINK_TAGS = frozenset({0xA0000003, 0xA000000C})
PACKAGE_PLACES = ("AppData/Local/Packages/MSTeams_8wekyb3d8bbwe", "AppData/Local/Packages/MicrosoftTeams_8wekyb3d8bbwe", f"Library/Containers/{MAC_CONTAINER}", f"Library/Group Containers/*{MAC_GROUP_SUFFIX}")
CLASSIC_PLACES = ("AppData/Roaming/Microsoft/Teams", "Library/Application Support/Microsoft/Teams")
CLIENT_PLACES = (
    ("Teams desktop app", PACKAGE_PLACES),
    ("classic Teams", tuple(f"{place}/IndexedDB" for place in CLASSIC_PLACES)),
)
CHROMIUM_PROFILES = (
    ("Edge", "AppData/Local/Microsoft/Edge*/User Data/*"),
    ("Chrome", "AppData/Local/Google/Chrome*/User Data/*"),
    ("Brave", "AppData/Local/BraveSoftware/*/User Data/*"),
    ("Vivaldi", "AppData/Local/Vivaldi/User Data/*"),
    ("Chromium", "AppData/Local/Chromium/User Data/*"),
    ("Yandex Browser", "AppData/Local/Yandex/YandexBrowser/User Data/*"),
    ("Arc", "AppData/Local/Packages/TheBrowserCompany.Arc_*/LocalCache/Local/Arc/User Data/*"),
    ("Opera", "AppData/Roaming/Opera Software/*"),
    ("Opera", "AppData/Roaming/Opera Software/*/*"),
    ("Chrome", "Library/Application Support/Google/Chrome*/*"),
)
FIREFOX_PROFILES = (
    ("Firefox", "AppData/Roaming/Mozilla/Firefox/Profiles/*"),
    ("Firefox", "AppData/Local/Packages/Mozilla.Firefox_*/LocalCache/Roaming/Mozilla/Firefox/Profiles/*"),
    ("LibreWolf", "AppData/Roaming/librewolf/Profiles/*"),
    ("Waterfox", "AppData/Roaming/Waterfox/Profiles/*"),
    ("Zen", "AppData/Roaming/zen/Profiles/*"),
    ("Firefox", "Library/Application Support/Firefox/Profiles/*"),
)
CHROMIUM_SITES = ("https_teams*", "https_*.teams.*")
FIREFOX_SITES = ("https+++teams*", "https+++*.teams.*")
BROWSER_PLACES = (
    *((browser, f"{profile}/IndexedDB/{site}") for browser, profile in CHROMIUM_PROFILES for site in CHROMIUM_SITES),
    *((browser, f"{profile}/storage/default/{site}") for browser, profile in FIREFOX_PROFILES for site in FIREFOX_SITES),
)
SAFARI_PLACES = ("Library/Containers/com.apple.Safari/Data/Library/WebKit/WebsiteData/Default", "Library/WebKit/com.apple.Safari/WebsiteData/Default")


def _parsed(path: PathLike) -> PurePath:
    """Give a path to take apart, keeping the separators of the system it was written on."""
    return path_of(norm_path(path))


def windows_user(path: PathLike, root: PathLike) -> str:
    """Give the Windows user a path lies under, or an empty text."""
    parts = _parsed(path).parts
    for number in range(max(len(_parsed(root).parts) - 2, 0), len(parts) - 1):
        if parts[number].lower() == "users":
            old = number > 0 and parts[number - 1].lower() == "windows.old"
            return f"{parts[number + 1]} (Windows.old)" if old else parts[number + 1]
    return ""


def root_labels(roots: Iterable[PathLike]) -> list[str]:
    """Give each root folder a short label that differs from the others."""
    seen: Counter[str] = Counter()
    labels: list[str] = []
    for root in roots:
        path = _parsed(root)
        name = path.name or str(path)
        if len(name) <= SHORT_NAME and path.parent.name:
            name = str(type(path)(path.parent.name, name))
        seen[name] += 1
        labels.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
    return labels


def data_source(path: PathLike, root: PathLike) -> tuple[PurePath, str, bool]:
    """Give the folder that holds a path's data, what kind of client it is, and whether it is an installed client."""
    parsed = _parsed(path)
    make, parts = type(parsed), parsed.parts
    lower = [part.lower() for part in parts]
    if found := firefox.profile_of(parts):
        return make(*found[0]), found[1], True
    for number, part in enumerate(lower):
        if part == "websitedata" and lower[number + 1 : number + 2] == ["default"]:
            return make(*parts[: number + 2]), safari.LABEL, True
        if number > 1 and part in (safari.IDB_FOLDER.lower(), safari.LS_FOLDER.lower(), safari.CACHE_FOLDER.lower(), safari.FILES_FOLDER.lower()) and safari.is_site_hash(parts[number - 1]) and safari.is_site_hash(parts[number - 2]):
            return make(*parts[: number - 2]), safari.LABEL, False
        if part == "group containers" and lower[number + 1 : number + 2] and lower[number + 1].endswith(MAC_GROUP_SUFFIX):
            return make(*parts[:number], "Containers", MAC_CONTAINER), DESKTOP, True
        if part in APP_PACKAGES:
            return make(*parts[: number + 1]), DESKTOP, True
        if lower[number : number + 3] == ["localcache", "microsoft", "msteams"]:
            return make(*parts[:number]), DESKTOP, True
        if lower[number : number + 3] in (["roaming", "microsoft", "teams"], ["application support", "microsoft", "teams"]):
            return make(*parts[: number + 3]), CLASSIC, True
        if part == "ebwebview":
            return make(*parts[:number]), DESKTOP if any(item.startswith(APP_PROFILE_PREFIX) for item in lower) else "", True
        if part.startswith(APP_PROFILE_PREFIX):
            return make(*parts[:number]), DESKTOP, True
    for number in range(max(len(_parsed(root).parts) - 2, 0), len(parts)):
        if lower[number] in STORAGE_FOLDERS:
            if lower[max(number - 4, 0) : number - 2] == ["application support", "google"]:
                return make(*parts[:number]), f"{parts[number - 2]} ({parts[number - 1]})", False
            data = lower[:number].index("user data") if "user data" in lower[:number] else 0
            return make(*parts[:number]), f"{parts[data - 1]} ({parts[data + 1]})" if 0 < data < number - 1 else "", False
    return make(*parts[:-1]), "", False


def _place(folder: PurePath, root: PurePath, root_label: str, several_roots: bool) -> str:
    """Describe where a data folder is, for its label."""
    user = windows_user(folder / "x", root)
    if user:
        return user
    parts = folder.relative_to(root).parts if folder.is_relative_to(root) else folder.parts[-2:]
    cut = next((number for number, part in enumerate(parts) if part.lower() in ("appdata", "user data") or part.lower() in APP_PACKAGES), len(parts))
    return ("\\" if is_windows_path(folder) else "/").join(filter(None, [root_label if several_roots else "", *parts[:cut]]))


def empty_folders(folders: Iterable[Folder], paths: Iterable[PathLike]) -> list[Folder]:
    """List the folders that hold none of the given paths."""
    found = [_parsed(path) for path in paths]
    return [folder for folder in folders if not any(path.is_relative_to(_parsed(folder)) for path in found)]


def empty_place(folder: PathLike) -> str:
    """Give a made-up path inside a folder, used to stand for the folder when it holds no data."""
    return str(_parsed(folder) / EMPTY_PLACE)


def source_function(paths: Iterable[PathLike], roots: Iterable[PathLike], empty: Iterable[PathLike] = ()) -> Any:
    """Make a function that names the data source of a path; None when there are fewer than two sources."""
    roots = [_parsed(root) for root in roots]
    labels = root_labels(roots)
    paths = [*paths, *map(empty_place, empty)]

    def root_of(path: PathLike) -> int:
        """Give the number of the root a path lies under."""
        return next((number for number, root in enumerate(roots) if _parsed(path).is_relative_to(root)), 0)

    found: dict[PurePath, dict[str, Any]] = {}
    for path in paths:
        number = root_of(path)
        folder, kind, _ = data_source(path, roots[number])
        entry = found.setdefault(folder, {"kind": "", "root": number, "inside": set()})
        entry["kind"] = entry["kind"] or kind
        if _parsed(path).is_relative_to(folder) and _parsed(path) != folder:
            entry["inside"].add(_parsed(path).relative_to(folder).parts[0])
    if len(found) < 2:
        return None
    names: dict[PurePath, str] = {}
    shown: dict[PurePath, PurePath] = {}
    for folder, entry in found.items():
        number = entry["root"]
        label = " · ".join(filter(None, [_place(folder, roots[number], labels[number], len(roots) > 1), entry["kind"]]))
        storage = next(iter(entry["inside"])) if len(entry["inside"]) == 1 else ""
        storage = storage if storage.lower() in STORAGE_FOLDERS else ""
        names[folder] = label or storage or labels[number]
        shown[folder] = folder / storage if storage and not label else folder
    repeated = {name for name, count in Counter(names.values()).items() if count > 1}
    for folder, name in names.items():
        if name in repeated:
            root = roots[found[folder]["root"]]
            names[folder] = f"{name} [{folder.relative_to(root) if folder.is_relative_to(root) and folder != root else folder}]"
    taken: Counter[str] = Counter()
    for folder, name in sorted(names.items(), key=lambda item: str(item[0]).lower()):
        taken[name] += 1
        if taken[name] > 1:
            names[folder] = f"{name} ({taken[name]})"

    def label_of(path: PathLike) -> str:
        """Give the name of the data source a path belongs to."""
        folder, _, installed = data_source(path, roots[root_of(path)])
        if folder in names:
            return names[folder]
        above = [item for item in names if folder.is_relative_to(item)] if not installed else []
        return names[max(above, key=lambda item: len(item.parts))] if above else OTHER_FOLDERS

    label_of.folders = {name: str(shown[folder]) for folder, name in names.items()}  # type: ignore[attr-defined]
    return label_of


def dump_owners(case: TeamsCase) -> dict[str, str]:
    """Map each dump's path to the name of its data source."""
    return {path: name for name, account in (case.accounts or {}).items() for path in account["dumps"]}


def label_for(case: TeamsCase, path: PathLike) -> str:
    """Give the name of the data source whose folder holds a path, or an empty text."""
    key = path_key(path)
    folders = {name: path_key(account["folder"]) for name, account in (case.accounts or {}).items() if account.get("folder")}
    matches = [(len(path_of(folder).parts), name) for name, folder in folders.items() if key == folder or key.startswith(folder.rstrip("\\/") + ("\\" if is_windows_path(folder) else "/"))]
    return max(matches)[1] if matches else ""


def merged_sources(case: TeamsCase) -> bool:
    """Tell whether a case holds data of several sources under one name."""
    groups = [account["dumps"] for account in case.accounts.values() if not account.get("folder")] if case.accounts else [[dump.path for dump in case.dumps]]
    return any(len({data_source(path, case.root or path)[0] for path in group}) > 1 for group in groups)


def is_link(path: PathLike) -> bool:
    """Tell whether a path is a symbolic link, junction or other reparse point."""
    try:
        return getattr(os.lstat(path), "st_reparse_tag", 0) in LINK_TAGS or os.path.islink(path)
    except OSError:
        return False


def user_name(folder: PathLike) -> str:
    """Give the name of the user whose profile folder this is."""
    path = Path(norm_path(folder))
    return f"{path.name} (Windows.old)" if path.parent.parent.name.lower() == OLD_WINDOWS else path.name


def user_profiles(folder: PathLike) -> list[dict[str, str]]:
    """List the user profile folders under a Users folder, a drive or a Windows.old folder."""
    folder = Path(norm_path(folder))
    found: list[dict[str, str]] = []
    for users in [folder] if folder.name.lower() == USERS_FOLDER else [folder.joinpath(*parts) for parts in USERS_FOLDERS]:
        try:
            children = sorted((item for item in users.iterdir() if os.path.isdir(item)), key=lambda item: item.name.lower())
        except OSError:
            continue
        found += [{"name": user_name(item), "path": norm_path(item)} for item in children if item.name.lower() not in STANDARD_PROFILES and not is_link(item)]
    return found


def is_user_folder(folder: PathLike) -> bool:
    """Tell whether a folder looks like a Windows or Mac user profile."""
    path = Path(norm_path(folder))
    return path.parent.name.lower() == USERS_FOLDER or os.path.isdir(path / "AppData") or os.path.isdir(path / "Library" / "Containers")


def is_drive_root(folder: PathLike) -> bool:
    """Tell whether a folder is the root of a drive."""
    path = Path(norm_path(folder))
    return bool(path.anchor) and path == Path(path.anchor)


def why_empty(folder: PathLike) -> str:
    """Say why no data could be used from a folder."""
    look = quick_look(folder)
    if look == NOT_OPENED:
        return "the folder could not be opened (try running as administrator)"
    if look == NOTHING_SEEN:
        return "nothing of Teams was seen in the usual places"
    return f"{look} is there, but no database or file in it could be used"


def quick_look(profile: PathLike) -> str:
    """Name the Teams clients and browsers whose data a profile folder holds."""
    root = Path(profile)
    found: list[str] = []
    try:
        names = {name.lower(): name for name in os.listdir(root)}
        for name in ("appdata", "library"):
            if name in names:
                os.listdir(root / names[name])
    except OSError:
        return NOT_OPENED
    for label, places in CLIENT_PLACES:
        if any(os.path.isdir(root / place) for place in places):
            found.append(label)
    for label, pattern in BROWSER_PLACES:
        try:
            if f"Teams in {label}" not in found and next(root.glob(pattern), None) is not None:
                found.append(f"Teams in {label}")
        except OSError:
            continue
    if any(safari.holds_teams(root / place) for place in SAFARI_PLACES):
        found.append(f"Teams in {safari.LABEL}")
    return ", ".join(found) or NOTHING_SEEN
