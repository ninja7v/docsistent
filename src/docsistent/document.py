"""A line-addressable document, and finding quotes in it."""

from __future__ import annotations

import difflib
import re
import urllib.parse
from bisect import bisect_right
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path
from textwrap import shorten

from .formats import Attachment, Format, Heading, markup_of
from .safe import join

NUMBER_EVERY = 10  # lines with text
NOT_LATIN = re.compile("[^\x00-\u024f]+")
BADGE = re.compile(r"shields\.io|badge", re.I)
LONG_LINE = 4000  # longer ones are cut, as places are given and texts are divided by lines


@dataclass
class Doc:
    name: str
    lines: list[str]
    path: Path | None = None
    url: str | None = None
    links: list[str] = field(default_factory=list)
    linemap: list[int] | None = None  # source line of each line, for converted documents
    markup: Format = None  # the language of the lines; by default the name tells
    unit: str = "line"  # what source_line counts: "line", "page", "section", "slide" or "row"
    rows: list[tuple[str, int]] = field(default_factory=list)  # for "row": the sheet, and the row or 0 for its name
    # For the pictures that it links to, see linked.py:
    root: Path | None = None  # the folder of the project, which they have to be in
    exclude: tuple[str, ...] = ()
    own: bool = False  # on a server in the user's own network, which they named
    inline: dict[str, str] = field(default_factory=dict)  # data addresses that were taken out of the text, by target

    attachments: list[Attachment] = field(default_factory=list)  # until load.py makes documents of them
    pictures: list[dict] | None = None  # see Content
    data: bytes | None = None  # the file, for one that was attached to a mail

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
        found = [(n, x) for n, x in self.markup.images(self.lines) if not self.badge(x)]
        return [(n, "inline-image" if x.startswith("data:") else x) for n, x in found]

    @staticmethod
    def badge(target: str) -> bool:
        return not target.startswith("data:") and bool(BADGE.search(target))

    def source_line(self, line: int) -> int:
        return self.linemap[line - 1] if self.linemap else line

    def number(self, line: int) -> str:
        """What stands beside a line in the original, if it has such numbers."""
        n = self.source_line(line)
        if self.unit == "row":
            return str(self.rows[n - 1][1] or "")
        return str(n) if self.unit == "line" else ""

    def place(self, n: int) -> str:
        """How reports write a source line, a page, a section, a slide or a row."""
        if self.unit == "line":
            return f"{self.name}:{n}"
        if self.unit == "page":
            return f"{self.name} p. {n}"
        if self.unit == "slide":
            return f"{self.name} slide {n}"
        if self.unit == "row":
            sheet, row = self.rows[n - 1]
            return f'{self.name}, sheet "{sheet}"' + (f", row {row}" if row else "")
        if not n:  # before the first heading
            return self.name
        title = self.markup.plain(self.headings[n - 1][2])
        return f'{self.name}, section "{shorten(title, 80)}"'

    def plain(self, text: str) -> str:
        """In a form in which a quote can be found although its markup or typography differs."""
        return _normalise(self.markup.plain(text))

    @cached_property
    def plain_index(self) -> tuple[str, list[int], list[int]]:
        """The whole text as `plain` gives it, and where in it which line starts. Made once, as quotes are many."""
        starts, numbers, found, at = [], [], [], 0
        for n, line in enumerate(self.lines, 1):
            if x := self.plain(line):
                starts.append(at)
                numbers.append(n)
                found.append(x)
                at += len(x) + 1
        return " ".join(found), starts, numbers

    @property
    def plain_text(self) -> str:
        return self.plain_index[0]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def numbered(self, start: int = 1, end: int | None = None) -> str:
        end = min(end or len(self.lines), len(self.lines))
        start = max(1, start)
        return "\n".join(f"{n}| {self.lines[n - 1]}" for n in range(start, end + 1))

    def compact(self, start: int, end: int) -> str:
        """For long texts, where a number on every line would be a tenth of the cost."""
        out, count = [], 0
        for n in range(start, end + 1):
            line = squeeze(self.lines[n - 1])
            if line and count % NUMBER_EVERY == 0:
                line = f"{n}| {line}"
            count += bool(line)
            out.append(line)
        return re.sub(r"\n{3,}", "\n\n", "\n".join(out))

    @cached_property
    def headings(self) -> list[Heading]:
        return list(self.markup.headings(self.lines))

    def heading_path(self, line: int) -> list[str]:
        """Headings enclosing a 1-based line, outermost first."""
        path: list[tuple[int, str]] = []
        for n, level, title in self.headings:
            if n > line:
                break
            path = [p for p in path if p[0] < level] + [(level, title)]
        return [t for _, t in path]


@dataclass
class Chunk:
    doc: Doc
    start: int
    end: int
    excerpt: bool = False  # only here to be compared with other documents


def width(line: str) -> int:
    """The size, in characters of English: other scripts need two or three times as many tokens."""
    return len(line) + 1 + (0 if line.isascii() else round(1.5 * (len(line) - len(NOT_LATIN.sub("", line)))))


def wrapped(doc: Doc, limit: int = LONG_LINE) -> Doc:
    """The document with its longest lines cut, at the end of a sentence or word if there is one."""
    if all(width(x) <= limit for x in doc.lines):
        return doc
    lines, source = [], []
    for n, line in enumerate(doc.lines, 1):
        start = 0
        while True:
            size, end = 1.0, start  # counted like width
            while end < len(line) and size + (more := 2.5 if line[end] > "\u024f" else 1) <= limit:
                size, end = size + more, end + 1
            if end < len(line):
                half = (start + end) // 2
                ends = [m.end() for m in re.finditer(r"\s+|[\u3001\u3002\uff0c\uff1b\uff01\uff1f]", line[half:end])]
                end = half + ends[-1] if ends else max(start + 1, end)
            lines.append(line[start:end])
            source.append(doc.source_line(n))
            start = end
            if start >= len(line):
                break
    return replace(doc, lines=lines, linemap=source)


def chunk(doc: Doc, max_chars: int = 9000) -> list[Chunk]:
    """Split at headings where possible. Only a line that is too long by itself can exceed max_chars, see `wrapped`."""
    breaks = {n for n, _, _ in doc.headings}
    widths = list(map(width, doc.lines))
    chunks, start, size = [], 1, 0
    last_break = None
    for n, wide in enumerate(widths, 1):
        if n in breaks and n > start:
            last_break = n
        while size + wide > max_chars and n > start:
            # Cut at the last heading unless that would leave a tiny piece.
            cut = last_break if last_break and last_break - start > (n - start) // 3 else n
            chunks.append(Chunk(doc, start, cut - 1))
            start, last_break = cut, None
            size = sum(widths[cut - 1 : n - 1])
        size += wide
    if start <= len(doc.lines):
        chunks.append(Chunk(doc, start, len(doc.lines)))
    return [c for c in chunks if any(x.strip() for x in doc.lines[c.start - 1 : c.end])]


LEADERS = re.compile(r"(?: ?\. ?){4,}")
RULERS = re.compile(r"([-=_.*#~+])\1{3,}")
GAPS = re.compile(r"\s{2,}")


def squeeze(line: str) -> str:
    """Without the characters that only draw: wide gaps, dot leaders and rulers. The indentation stays."""
    line = line.rstrip()
    body = line.lstrip()
    indent = line[: len(line) - len(body)]
    if "." in body:
        body = LEADERS.sub(" ... ", body)
    return indent + GAPS.sub(" ", RULERS.sub(r"\1\1\1", body)).rstrip()


# The last one is a place where a word may be divided.
TYPOGRAPHY = str.maketrans("\u2019\u2018\u201c\u201d\u2013\u2014\u00a0", "''\"\"-- ", "\u00ad")


def _normalise(text: str) -> str:
    if not text.isascii():
        text = text.translate(TYPOGRAPHY)
    return " ".join(squeeze(text).split()).lower()


def nearest(doc: Doc, quote: str, hint: int, reach: int = NUMBER_EVERY * 2) -> int | None:
    """The line around `hint` that a misquoted text most likely means. None if nothing there resembles it."""
    want = doc.plain(quote)
    best, score = None, 0.6
    for n in range(max(1, hint - reach), min(len(doc.lines), hint + reach) + 1):
        line = doc.plain(doc.lines[n - 1])
        if line and want:
            match = difflib.SequenceMatcher(None, want, line, autojunk=False)
            # A quote is often a small part of a long line, so count how much of the quote is there.
            same = sum(b.size for b in match.get_matching_blocks() if b.size > 3) / len(want)
            if same > score:
                best, score = n, same
    return best


def locate(doc: Doc, quote: str, hint: int = 1) -> tuple[int, int] | None:
    """Find a quote's line range, preferring the match nearest `hint`. None if absent."""
    want = doc.plain(quote)
    if len(want) < 3:
        return None
    text, starts, numbers = doc.plain_index

    def place(at: int) -> tuple[int, int]:
        return tuple(numbers[bisect_right(starts, x) - 1] for x in (at, at + len(want) - 1))

    best, at = None, text.find(want)
    while at >= 0:
        first, last = place(at)
        at = text.find(want, at + 1)
        if at >= 0 and first < place(at)[0] and place(at)[1] <= last:
            continue  # it repeats itself, and the next match needs fewer lines
        if last - first < 12 and (best is None or abs(first - hint) < abs(best[0] - hint)):
            best = (first, last)
    return best
