"""A line-addressable document, and finding quotes in it."""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from textwrap import shorten

from .formats import Format, markup_of
from .safe import join


@dataclass
class Doc:
    name: str
    lines: list[str]
    path: Path | None = None
    url: str | None = None
    links: list[str] = field(default_factory=list)
    linemap: list[int] | None = None  # source line of each line, for converted documents
    markup: Format = None  # the language of the lines; by default the name tells
    unit: str = "line"  # what source_line counts: "line", "page", "section" or "slide"

    def __post_init__(self):
        if self.markup is None:
            address = urllib.parse.urlsplit(self.url).path if self.url else self.name
            self.markup = markup_of(str(self.path or address))

    def include(self, target: str) -> Path | None:
        """The file that a part of this document is read from. Its path can count from any folder above."""
        names = [target, *(f"{target}{x}" for x in self.markup.suffixes)]
        candidates = (join(folder, name) for folder in self.path.parents for name in names)
        try:
            return next((x.resolve() for x in candidates if x.is_file()), None)
        except (OSError, ValueError):  # not relative, or a name that no file can have
            return None

    def images(self) -> list[tuple[int, str]]:
        """(line, target) of the pictures, whose content is not read. Badges are left out."""
        return [(n, x) for n, x in self.markup.images(self.lines) if not re.search(r"shields\.io|badge", x, re.I)]

    def source_line(self, line: int) -> int:
        return self.linemap[line - 1] if self.linemap else line

    def place(self, n: int) -> str:
        """How reports write a source line, a page, a section or a slide."""
        if self.unit == "line":
            return f"{self.name}:{n}"
        if self.unit == "page":
            return f"{self.name} p. {n}"
        if self.unit == "slide":
            return f"{self.name} slide {n}"
        if not n:  # before the first heading
            return self.name
        title = self.markup.plain(self.markup.headings(self.lines)[n - 1][2])
        return f'{self.name}, section "{shorten(title, 80)}"'

    def plain(self, text: str) -> str:
        """In a form in which a quote can be found although its markup or typography differs."""
        return _normalise(self.markup.plain(text))

    @cached_property
    def plain_text(self) -> str:
        return " ".join(x for x in map(self.plain, self.lines) if x)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def numbered(self, start: int = 1, end: int | None = None) -> str:
        end = min(end or len(self.lines), len(self.lines))
        start = max(1, start)
        return "\n".join(f"{n}| {self.lines[n - 1]}" for n in range(start, end + 1))

    def heading_path(self, line: int) -> list[str]:
        """Headings enclosing a 1-based line, outermost first."""
        path: list[tuple[int, str]] = []
        for n, level, title in self.markup.headings(self.lines):
            if n > line:
                break
            path = [p for p in path if p[0] < level] + [(level, title)]
        return [t for _, t in path]


@dataclass
class Chunk:
    doc: Doc
    start: int
    end: int


def chunk(doc: Doc, max_chars: int = 9000) -> list[Chunk]:
    """Split at headings where possible, never exceeding max_chars by more than a line."""
    breaks = {n for n, _, _ in doc.markup.headings(doc.lines)}
    chunks, start, size = [], 1, 0
    last_break = None
    for n, line in enumerate(doc.lines, 1):
        if n in breaks and n > start:
            last_break = n
        if size + len(line) > max_chars and n > start:
            # Cut at the last heading unless that would leave a tiny piece.
            cut = last_break if last_break and last_break - start > (n - start) // 3 else n
            chunks.append(Chunk(doc, start, cut - 1))
            start, last_break = cut, None
            size = sum(len(x) + 1 for x in doc.lines[cut - 1 : n - 1])
        size += len(line) + 1
    if start <= len(doc.lines):
        chunks.append(Chunk(doc, start, len(doc.lines)))
    return [c for c in chunks if any(x.strip() for x in doc.lines[c.start - 1 : c.end])]


def _normalise(text: str) -> str:
    for a, b in (
        ("\u2019", "'"),
        ("\u2018", "'"),
        ("\u201c", '"'),
        ("\u201d", '"'),
        ("\u2013", "-"),
        ("\u2014", "-"),
        ("\u00a0", " "),
        ("\u00ad", ""),  # a place where a word may be divided
    ):
        text = text.replace(a, b)
    return re.sub(r"\s+", " ", text).strip().lower()


def locate(doc: Doc, quote: str, hint: int = 1) -> tuple[int, int] | None:
    """Find a quote's line range, preferring the match nearest `hint`. None if absent."""
    want = doc.plain(quote)
    if len(want) < 3:
        return None
    best = None
    norm = [doc.plain(x) for x in doc.lines]
    for i in range(len(norm)):
        if not norm[i]:
            continue
        acc = ""
        for j in range(i, min(i + 12, len(norm))):
            acc = f"{acc} {norm[j]}".strip()
            if want in acc:
                # Tighten: skip if the quote does not actually start on line i.
                rest = " ".join(x for x in norm[i + 1 : j + 1] if x)
                if j > i and want in rest:
                    break
                if best is None or abs(i + 1 - hint) < abs(best[0] - hint):
                    best = (i + 1, j + 1)
                break
    return best
