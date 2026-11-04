import os
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

from teamsleuth import ldb
from teamsleuth.files import SIDECAR_SUFFIXES, is_sqlite
from teamsleuth.idb import check_cancel
from teamsleuth.util import human_size, norm_path

SHORT_NAME = 3
KIND_INDEXEDDB = "indexeddb"
KIND_SQLITE = "sqlite"
KIND_JSON = "json"
KIND_LOG = "log"
KIND_TEXT = "text"
KIND_CACHE = "cache"
KIND_OTHER = "other"
KIND_LABELS = {
    KIND_INDEXEDDB: "IndexedDB",
    ldb.KIND_LOCAL: "Local Storage",
    ldb.KIND_SESSION: "Session Storage",
    ldb.KIND_SERVICE_WORKER: "Service Worker DB",
    ldb.KIND_GENERIC: "Other LevelDB",
    KIND_SQLITE: "SQLite database",
    KIND_JSON: "JSON / settings",
    KIND_LOG: "Log files",
    KIND_TEXT: "Text / config",
    KIND_CACHE: "Cache (HTTP / Cache Storage)",
    KIND_OTHER: "Other files",
}
AUTO_KINDS = (KIND_INDEXEDDB, ldb.KIND_LOCAL, ldb.KIND_SESSION, ldb.KIND_SERVICE_WORKER)
CACHE_DIRS = frozenset(
    {
        "Cache",
        "Code Cache",
        "GPUCache",
        "CacheStorage",
        "GrShaderCache",
        "ShaderCache",
        "DawnGraphiteCache",
        "GraphiteDawnCache",
        "blob_storage",
        "ScriptCache",
        "Cache_Data",
    }
)
JSON_NAMES = frozenset(
    {
        "Preferences",
        "Secure Preferences",
        "Local State",
        "Network Persistent State",
        "TransportSecurity",
    }
)
TEXT_SUFFIXES = frozenset({".conf", ".txt", ".ini"})
LOG_SUFFIXES = frozenset({".log", ".old"})
SKIP_SUFFIXES = frozenset({".etl", ".dat", ".time", ".bin", ".ico", ".png", ".jpg", ".jpeg", ".pma"})
JSON_LIMIT = 8 * 1024 * 1024


@dataclass
class Artifact:
    kind: str
    path: str
    rel: str
    size: int
    note: str = ""

    @property
    def label(self):
        return KIND_LABELS.get(self.kind, self.kind)

    @property
    def auto(self):
        return self.kind in AUTO_KINDS


def _is_leveldb(names):
    return "CURRENT" in names and any(name.startswith("MANIFEST-") for name in names)


def _leveldb_kind(path):
    if path.name.endswith("indexeddb.leveldb"):
        return KIND_INDEXEDDB
    if path.parent.name == "Local Storage":
        return ldb.KIND_LOCAL
    if path.name == "Session Storage":
        return ldb.KIND_SESSION
    if path.name == "Database" and path.parent.name == "Service Worker":
        return ldb.KIND_SERVICE_WORKER
    return ldb.KIND_GENERIC


def _tree_size(path):
    total = count = 0
    for current, _, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(current, name))
                count += 1
            except OSError:
                pass
    return total, count


def _classify_file(path):
    suffix = path.suffix.lower()
    name = path.name
    if name.endswith(SIDECAR_SUFFIXES) or name in ("LOCK", "LOG", "LOG.old", "CURRENT"):
        return None
    if suffix in SKIP_SUFFIXES:
        return KIND_OTHER
    if is_sqlite(path):
        return KIND_SQLITE
    if suffix == ".json" or name in JSON_NAMES:
        return KIND_JSON if path.stat().st_size <= JSON_LIMIT else KIND_OTHER
    if suffix in LOG_SUFFIXES or ".log" in name:
        return KIND_LOG
    if suffix in TEXT_SUFFIXES:
        return KIND_TEXT
    return KIND_OTHER


def _rel(path, root):
    return norm_path(path.relative_to(root))


def discover(root, cancel=None):
    root = Path(norm_path(root))
    artifacts = []
    for current, dirs, files in os.walk(root):
        check_cancel(cancel)
        path = Path(current)
        rel = _rel(path, root) if path != root else "."
        if _is_leveldb(set(files)):
            kind = _leveldb_kind(path)
            size, count = _tree_size(path)
            note = "" if kind in AUTO_KINDS else "parsed on demand"
            artifacts.append(Artifact(kind, norm_path(path), rel, size, f"{count} files {note}".strip()))
            if kind == KIND_INDEXEDDB:
                blob = path.with_name(f"{path.name.removesuffix('.leveldb')}.blob")
                if blob.is_dir():
                    size, count = _tree_size(blob)
                    artifacts.append(Artifact(KIND_OTHER, norm_path(blob), _rel(blob, root), size, f"IndexedDB blob store, {count} files"))
            dirs[:] = []
            continue
        pruned = [name for name in dirs if name in CACHE_DIRS or name.endswith(".blob")]
        for name in pruned:
            if name.endswith(".blob"):
                continue
            size, count = _tree_size(path / name)
            if count:
                artifacts.append(
                    Artifact(KIND_CACHE, norm_path(path / name), _rel(path / name, root), size, f"{count} files, {human_size(size)}")
                )
        dirs[:] = [name for name in dirs if name not in pruned]
        for name in files:
            file = path / name
            try:
                kind = _classify_file(file)
                if kind is None or not file.stat().st_size:
                    continue
                note = ""
                if kind == KIND_SQLITE:
                    sidecars = [item for item in SIDECAR_SUFFIXES if (path / (name + item)).is_file() and (path / (name + item)).stat().st_size]
                    note = f"with {', '.join(sidecars)}" if sidecars else ""
                artifacts.append(Artifact(kind, norm_path(file), _rel(file, root), file.stat().st_size, note))
            except OSError:
                continue
    artifacts.sort(key=lambda item: (item.kind, item.rel.lower()))
    return artifacts


def root_labels(roots):
    seen, labels = Counter(), []
    for root in roots:
        path = Path(norm_path(root))
        name = path.name or norm_path(root)
        if len(name) <= SHORT_NAME and path.parent.name:
            name = f"{path.parent.name}\\{name}"
        seen[name] += 1
        labels.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
    return labels


def discover_all(roots, cancel=None):
    if len(roots) == 1:
        return discover(roots[0], cancel)
    found = []
    for root, label in zip(roots, root_labels(roots)):
        found.extend(replace(item, rel=norm_path(Path(label) / item.rel)) for item in discover(root, cancel))
    found.sort(key=lambda item: (item.kind, item.rel.lower()))
    return found
