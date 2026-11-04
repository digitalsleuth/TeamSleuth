import re
from itertools import islice

PHRASE, WORDS, ANY, REGEX = "phrase", "words", "any", "regex"
MODES = ((PHRASE, "Exact phrase"), (WORDS, "All words, any order"), (ANY, "Any of the words"), (REGEX, "Regular expression"))
TERM_RE = re.compile(r'"([^"]+)"|(\S+)')
TERM_LIMIT = 1000
ENCODINGS = ("utf-8", "utf-16-le")


def split_terms(text):
    return [quoted or bare for quoted, bare in TERM_RE.findall(text)]


def quote_terms(lines):
    terms = [" ".join(line.replace('"', " ").split()) for line in lines]
    return " ".join(f'"{term}"' if " " in term else term for term in terms if term)


class Matcher:
    def __init__(self, text, mode=PHRASE, case=False):
        text = text.strip()
        self.mode, self.case, self.plain = mode, case, mode != REGEX
        self.terms = split_terms(text)[:TERM_LIMIT] if mode in (WORDS, ANY) else ([text] if text else [])
        self.needles = self.terms if case else [term.lower() for term in self.terms]
        flags = re.MULTILINE | (0 if case else re.IGNORECASE)
        try:
            self.patterns = [re.compile(term if mode == REGEX else re.escape(term), flags) for term in self.terms]
            self.combined = re.compile("|".join(re.escape(term) for term in sorted(self.terms, key=len, reverse=True)), flags) if self.plain and self.terms else (self.patterns[0] if self.patterns else None)
        except re.error as failure:
            raise ValueError(f"The regular expression is not valid: {failure}") from None

    def __bool__(self):
        return bool(self.terms)

    def fold(self, text):
        return text if self.case else text.lower()

    def matches_folded(self, text):
        found = (needle in text for needle in self.needles) if self.plain else (pattern.search(text) for pattern in self.patterns)
        return any(found) if self.mode == ANY else all(found)

    def matches(self, text):
        return self.matches_folded(self.fold(text))

    def spans(self, text, limit=None):
        found = []
        for hit in self.combined.finditer(text):
            if hit.end() > hit.start():
                found.append((hit.start(), hit.end()))
                if limit is not None and len(found) >= limit:
                    break
        return found

    def count(self, text):
        return sum(1 for hit in self.combined.finditer(text) if hit.end() > hit.start())

    def first(self, text):
        found = self.spans(text, 1)
        return found[0] if found else (0, 0)

    def label(self):
        words = {PHRASE: "", WORDS: " (all words, any order)", ANY: " (any of the words)", REGEX: " (regular expression)"}[self.mode]
        return f"{' '.join(self.terms)}{words}{', matching case' if self.case else ''}"

    def byte_offsets(self, data, limit):
        if not self.plain:
            views = ((data.decode("latin-1"), 1), (data.decode("utf-16-le", "replace"), 2))
            offsets = sorted(
                offset
                for view, width in views
                for offset in islice((hit.start() * width for hit in self.patterns[0].finditer(view) if hit.end() > hit.start()), limit)
            )
            return offsets[:limit] or None
        haystack = data if self.case else data.lower()
        forms = [[needle.encode(name) for name in ENCODINGS] for needle in self.needles]
        present = [any(form in haystack for form in pair) for pair in forms]
        if not (any(present) if self.mode == ANY else all(present)):
            return None
        offsets = set()
        for pair, here in zip(forms, present):
            for form in pair if here else ():
                position = haystack.find(form)
                for _ in range(limit):
                    if position == -1:
                        break
                    offsets.add(position)
                    position = haystack.find(form, position + len(form))
        return sorted(offsets)[:limit]
