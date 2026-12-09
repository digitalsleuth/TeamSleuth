"""Reads and compares the web addresses in messages and records: normalising them, finding the item IDs in them and listing the links in a message."""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import SplitResult, parse_qs, unquote, urlsplit, urlunsplit

from teamsleuth.aliases import Row
from teamsleuth.util import html_to_text, parse_time

WEB_PREFIXES = ("http://", "https://")
SAFE_LINKS_HOST = "safelinks.protection.outlook.com"
ITEM_PARAMETERS = ("uniqueid", "sourcedoc")
ANCHOR_RE = re.compile(r"<a\b[^>]*?\bhref\s*=\s*([\"'])(?P<url>.*?)\1[^>]*>(?P<text>.*?)</a>", re.I | re.S)
REPLY_RE = re.compile(r"<blockquote\b[^>]*\bitemtype\s*=\s*[\"'][^\"']*/Reply[\"'][^>]*>.*?</blockquote>", re.I | re.S)
TAG_RE = re.compile(r"<[^>]+>")
TYPED_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
TRAILING = ".,;:!?)]}"
GUID_RE = re.compile(r"\{?[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}\}?", re.I)
MESSAGE_ID_RE = re.compile(r"\d{13}")
TEXT_TYPES = ("RichText", "Text")


def is_web(url: Any) -> bool:
    """Tell whether a value is a web address."""
    return isinstance(url, str) and url.lower().startswith(WEB_PREFIXES)


def split(url: Any) -> SplitResult | None:
    """Split a web address into its parts, or give None if it cannot be split."""
    try:
        return urlsplit(str(url).strip())
    except ValueError:
        return None


def url_key(url: Any) -> str:
    """Give a web address in the form used to compare addresses, with Safe Links wrapping removed."""
    parts = split(url)
    if parts is None:
        return str(url).strip()
    if parts.netloc.lower().endswith(SAFE_LINKS_HOST):
        inner = parse_qs(parts.query).get("url")
        if inner:
            return url_key(inner[0])
    return unquote(urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, parts.fragment))).rstrip("/")


def domain(url: Any) -> str:
    """Give the host name of a web address."""
    parts = split(url_key(url))
    return (parts.hostname or "") if parts is not None else ""


def guid(value: Any) -> str:
    """Give a GUID without braces and dashes, in lower case, or an empty text if the value is not one."""
    text = str(value or "").strip()
    return re.sub(r"[{}-]", "", text).lower() if GUID_RE.fullmatch(text) else ""


def url_ids(url: Any) -> set[str]:
    """Give the item IDs that a web address names in its query."""
    parts = split(url)
    if parts is None:
        return set()
    return {found for name, values in parse_qs(parts.query).items() if name.lower() in ITEM_PARAMETERS for value in values if (found := guid(value))}


def posted_time(ident: str) -> str | None:
    """Give a message ID if it is a time, or None."""
    return ident if MESSAGE_ID_RE.fullmatch(ident) and parse_time(ident) else None


def message_links(message: Row) -> dict[str, tuple[str, str]]:
    """Map each web address in a message to the address as written and its link text."""
    found: dict[str, tuple[str, str]] = {}

    def keep(url: Any, title: str = "") -> None:
        """Note a web address, keeping the first title seen for it."""
        if is_web(url):
            found.setdefault(url_key(url), (url, title))

    content = REPLY_RE.sub(" ", message.get("content") or "") if str(message.get("type") or "").startswith(TEXT_TYPES) else ""
    for anchor in ANCHOR_RE.finditer(content):
        url, text = html.unescape(anchor["url"]).strip(), " ".join(html_to_text(anchor["text"]).split())
        keep(url, "" if is_web(text) else text)
    for url in TYPED_RE.findall(html.unescape(TAG_RE.sub(" ", ANCHOR_RE.sub(" ", content)))):
        keep(url.rstrip(TRAILING))
    for url in message.get("links") or []:
        keep(url)
    return found
