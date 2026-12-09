"""Matches search text against strings and bytes in four modes, treating quote marks and spaces loosely."""

import re
from collections.abc import Iterable
from itertools import islice
from typing import Any

from teamsleuth.util import PLAIN_QUOTES, plain_text

PHRASE, WORDS, ANY, REGEX = "phrase", "words", "any", "regex"
MODES = ((PHRASE, "Exact phrase"), (WORDS, "All words, any order"), (ANY, "Any of the words"), (REGEX, "Regular expression"))
TERM_RE = re.compile(r'"([^"]+)"|(\S+)')
TERM_LIMIT = 1000
ENCODINGS = ("utf-8", "utf-16-le")
QUOTE_FORMS = {plain: "".join(mark for mark, other in PLAIN_QUOTES if other == plain) for _, plain in PLAIN_QUOTES}


def flexible(term: str) -> str:
    """Make a pattern for a term that matches any form of its quote marks and any run of spaces."""
    return "".join(r"\s+" if char == " " else f"[{char}{QUOTE_FORMS[char]}]" if char in QUOTE_FORMS else re.escape(char) for char in plain_text(term))


def split_terms(text: str) -> list[str]:
    """Split search text into words and "quoted phrases"."""
    return [quoted or bare for quoted, bare in TERM_RE.findall(text)]


def quote_terms(lines: Iterable[str]) -> str:
    """Join lines into search text, quoting those with spaces."""
    terms = [" ".join(line.replace('"', " ").split()) for line in lines]
    return " ".join(f'"{term}"' if " " in term else term for term in terms if term)


def _byte_forms(term: str) -> list[bytes]:
    """Give the byte forms a term can be stored in."""
    forms = [term.encode(name) for name in ENCODINGS]
    try:
        forms.append(term.encode("latin-1"))
    except UnicodeEncodeError:
        pass
    return list(dict.fromkeys(forms))


class Matcher:
    def __init__(self, text: str, mode: str = PHRASE, case: bool = False) -> None:
        """Prepare the patterns for the search text; raise ValueError for an invalid regular expression."""
        text = text.strip()
        self.mode, self.case, self.plain = mode, case, mode != REGEX
        self.terms: list[str] = [term for term in split_terms(text) if term.strip()][:TERM_LIMIT] if mode in (WORDS, ANY) else ([text] if text else [])
        self.needles = [self.fold(term) for term in self.terms]
        flags = re.MULTILINE | (0 if case else re.IGNORECASE)
        try:
            self.patterns = [re.compile(flexible(term) if self.plain else term, flags) for term in self.terms]
            self.combined: Any = re.compile("|".join(flexible(term) for term in sorted(self.terms, key=len, reverse=True)), flags) if self.plain and self.terms else (self.patterns[0] if self.patterns else None)
        except re.error as failure:
            raise ValueError(f"The regular expression is not valid: {failure}") from None

    def __bool__(self) -> bool:
        """Tell whether there is anything to search for."""
        return bool(self.terms)

    def fold(self, text: str) -> str:
        """Fold text the way the needles are folded, for matching."""
        if not self.plain:
            return text
        return plain_text(text) if self.case else plain_text(text).lower()

    def matches_folded(self, text: str) -> bool:
        """Tell whether already folded text matches."""
        found = (needle in text for needle in self.needles) if self.plain else (pattern.search(text) for pattern in self.patterns)
        return any(found) if self.mode == ANY else all(found)

    def matches(self, text: str) -> bool:
        """Tell whether text matches."""
        return self.matches_folded(self.fold(text))

    def spans(self, text: str, limit: int | None = None) -> list[tuple[int, int]]:
        """Give the start and end of each match in text, up to a limit."""
        found: list[tuple[int, int]] = []
        for hit in self.combined.finditer(text):
            if hit.end() > hit.start():
                found.append((hit.start(), hit.end()))
                if limit is not None and len(found) >= limit:
                    break
        return found

    def count(self, text: str) -> int:
        """Count the matches in text."""
        return sum(1 for hit in self.combined.finditer(text) if hit.end() > hit.start())

    def first(self, text: str) -> tuple[int, int]:
        """Give the first match in text, or (0, 0)."""
        found = self.spans(text, 1)
        return found[0] if found else (0, 0)

    def label(self) -> str:
        """Describe the search in words."""
        words = {PHRASE: "", WORDS: " (all words, any order)", ANY: " (any of the words)", REGEX: " (regular expression)"}[self.mode]
        return f"{' '.join(self.terms)}{words}{', matching case' if self.case else ''}"

    def byte_offsets(self, data: bytes, limit: int) -> list[int] | None:
        """Give the offsets of matches in bytes, or None if the bytes do not match."""
        if not self.plain:
            views = ((data.decode("latin-1"), 1), (data.decode("utf-16-le", "replace"), 2))
            offsets = sorted(
                offset
                for view, width in views
                for offset in islice((hit.start() * width for hit in self.patterns[0].finditer(view) if hit.end() > hit.start()), limit)
            )
            return offsets[:limit] or None
        haystack = data if self.case else data.lower()
        forms = [_byte_forms(term if self.case else term.lower()) for term in self.terms]
        present = [any(form in haystack for form in pair) for pair in forms]
        if not (any(present) if self.mode == ANY else all(present)):
            return None
        positions: set[int] = set()
        for pair, here in zip(forms, present):
            for form in pair if here else ():
                position = haystack.find(form)
                for _ in range(limit):
                    if position == -1:
                        break
                    positions.add(position)
                    position = haystack.find(form, position + len(form))
        return sorted(positions)[:limit]
