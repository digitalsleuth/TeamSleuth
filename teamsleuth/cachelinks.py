"""Matches the images in messages to the cached copies of those images."""

import re
from collections import defaultdict
from collections.abc import Iterable

from teamsleuth.aliases import Row, Rows

OBJECT_RE = re.compile(r"/v1/objects/([^/?#]+)", re.I)
VIEW_RE = re.compile(r"/views/([^/?#]+)", re.I)
IMG_RE = re.compile(r"<img\b[^>]*>", re.I)
SRC_RE = re.compile(r"""\bsrc\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I)
ORPHAN_PREFIX = "(no entry)"
EMOJI_TYPE = "schema.skype.com/Emoji"
VIEW_RANK = {"imgo": 3, "imgpsh_fullsize_anim": 2}
NEAR_SECONDS = 60
NEAR_LIMIT = 6


def link_key(url: str | None) -> str:
    """Give a key that is the same for every address of one object."""
    found = OBJECT_RE.search(url or "")
    if found:
        return f"object:{found.group(1).lower()}"
    return f"url:{(url or '').split('#')[0].split('?')[0].lower()}"


def tag_source(tag: str) -> str:
    """Give the address an image tag loads, apart from emoji."""
    source = SRC_RE.search(tag)
    return (source.group(1) or source.group(2)) if source and EMOJI_TYPE not in tag else ""


def image_tags(content: str | None) -> list[tuple[str, str]]:
    """List the image tags of a message with their addresses."""
    return [(tag, tag_source(tag)) for tag in IMG_RE.findall(content or "") if tag_source(tag)]


def is_image(row: Row) -> bool:
    """Tell whether a cache entry is an image that has a body."""
    kind = (row.get("content_type") or "").lower()
    return kind.startswith("image/") and "svg" not in kind and "icon" not in kind and bool(row.get("body"))


def rank(row: Row) -> tuple[int, bool, int]:
    """Rank cached copies of one image so that the best is used."""
    view = VIEW_RE.search(row["url"])
    return (VIEW_RANK.get(view.group(1).lower(), 1) if view else 1, str(row.get("status")) == "200", int(row.get("body_size") or 0))


class CacheLinks:
    def __init__(self, entries: Iterable[Row], messages: Iterable[Row] = ()) -> None:
        """Pick the best cached copy of each image and note which messages use it."""
        self.best: dict[str, Row] = {}
        self.orphans: Rows = []
        self.used: defaultdict[str, Rows] = defaultdict(list)
        for row in entries:
            if not is_image(row):
                continue
            if row["url"].startswith(ORPHAN_PREFIX):
                self.orphans.append(row)
                continue
            key = link_key(row["url"])
            if key not in self.best or rank(row) > rank(self.best[key]):
                self.best[key] = row
        self.orphans.sort(key=lambda row: float(row.get("_time") or 0))
        for message in messages:
            for _, source in image_tags(message.get("content")):
                self.used[link_key(source)].append(message)

    def find(self, source: str) -> Row | None:
        """Find the cached copy of an image address."""
        return self.best.get(link_key(source))

    def unlinked(self, message: Row) -> int:
        """Count the images of a message that have no cached copy."""
        return sum(1 for _, source in image_tags(message.get("content")) if self.find(source) is None)

    def nearby(self, message: Row, seconds: int = NEAR_SECONDS, limit: int = NEAR_LIMIT) -> list[tuple[float, Row]]:
        """List unmatched cached images stored near the time of a message."""
        moment = float(message.get("_time") or 0)
        if not moment:
            return []
        close = [(float(row["_time"]) - moment, row) for row in self.orphans if row.get("_time") and abs(float(row["_time"]) - moment) <= seconds]
        close.sort(key=lambda item: abs(item[0]))
        return close[:limit]

    def referenced_by(self, row: Row) -> Rows:
        """List the messages that use a cached image."""
        return self.used.get(link_key(row["url"]), []) if not row["url"].startswith(ORPHAN_PREFIX) else []
