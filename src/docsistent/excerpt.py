"""Show a quote where it stands: with the lines around it, and marked in the text."""

from __future__ import annotations

import re
import unicodedata

from .document import Doc

WIDTH = 96  # columns of text in a row
# What could move the cursor, start a line, or turn the direction of the text around.
CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def columns(text: str) -> int:
    """How wide a terminal or a fixed-width font shows it."""
    if text.isascii() and text.isprintable():
        return len(text)
    return sum(
        0 if unicodedata.category(x) in ("Mn", "Me", "Cf") else 2 if unicodedata.east_asian_width(x) in "WF" else 1
        for x in text
    )


def span(text: str, quote: str) -> tuple[int, int] | None:
    """Where the quote is. Models leave out markup and change typography, so the words alone may have to do."""
    exact = r"\s+".join(map(re.escape, quote.split()))
    words = r"[\W_]+".join(re.findall(r"[^\W_]+", quote))
    for pattern in filter(None, (exact, words)):
        # Preferably not a part of a longer word or number: "port 80" is also in "port 8080".
        found = [m.span() for m in re.finditer(pattern, text, re.I)]
        if found:
            return next((x for x in found if not _cuts(text, *x)), found[0])
    return None


def _cuts(text: str, start: int, end: int) -> bool:
    """Whether a word goes on beyond either end."""
    return any(0 < i < len(text) and text[i - 1].isalnum() and text[i].isalnum() for i in (start, end))


def rows(line: str) -> list[tuple[int, int]]:
    """The parts of a line that fit in the width, cut between words where possible."""
    if len(line) <= WIDTH and line.isascii():
        return [(0, len(line))]
    out, start, size, space = [], 0, 0, 0
    for i, x in enumerate(line):
        size += columns(x)
        if size > WIDTH and i > start:
            cut = space if space > start else i
            out.append((start, cut))
            start, size = cut, columns(line[cut : i + 1])
        if x == " ":
            space = i + 1
    return [*out, (start, len(line))]


def folded(text: str) -> list[str]:
    """A text that has no lines around it, such as what a picture says."""
    text = CONTROLS.sub(" ", text)
    return ["> | " + text[a:b].rstrip() for a, b in rows(text)]


def excerpt(doc: Doc, start: int, end: int, quote: str, others: set[int] = frozenset()) -> list[str]:
    """The lines from start to end with the nearest line of text on each side, unless it is one of the `others`,
    which are shown by themselves."""
    total = len(doc.lines)

    def clean(n: int) -> str:  # one character for one, so that places stay the same
        return CONTROLS.sub(" ", doc.lines[n - 1]).rstrip()

    quoted = [n for n in range(max(1, start), min(end, total) + 1) if clean(n)]
    if not quoted:
        return []
    around = [
        next((n for n in some if clean(n)), None) for some in (range(start - 1, 0, -1), range(end + 1, total + 1))
    ]
    before, after = (n if n not in others else None for n in around)

    shown = [n for n in (before, *quoted, after) if n]
    margin = min(len(clean(n)) - len(clean(n).lstrip()) for n in shown)
    numbers = {n: doc.number(n) for n in shown}
    gutter = max(map(len, numbers.values()))

    def row(mark: str, number: str, text: str) -> str:
        return f"{mark} {number:>{gutter}} | {text}".rstrip()

    def context(n: int) -> str:
        line = clean(n)[margin:]
        first, last = rows(line)[0]
        return row(" ", numbers[n], line[first:last].rstrip() + (" ..." if last < len(line) else ""))

    text = "\n".join(clean(n)[margin:] for n in quoted)
    at = span(text, quote) or (0, len(text))
    whole = not re.search(r"\w", text[: at[0]] + text[at[1] :])  # then there is nothing to tell apart
    out, offset = [context(before)] if before else [], 0
    for n in quoted:
        line = clean(n)[margin:]
        low, high = max(0, at[0] - offset), min(len(line), at[1] - offset)
        parts = rows(line)
        hit = [i for i, (a, b) in enumerate(parts) if a < high and low < b]
        # Of a paragraph in one line, only the rows around the quote.
        near = range(max(0, hit[0] - 1), min(len(parts), hit[-1] + 2)) if hit else range(1)
        for i in near:
            a, b = parts[i]
            shown_part = line[a:b].rstrip()
            lead = "... " if i == near[0] and i else ""
            tail = " ..." if i == near[-1] and i + 1 < len(parts) else ""
            out.append(row(">", numbers[n] if i == near[0] else "", lead + shown_part + tail))
            x, y = max(a, low), min(a + len(shown_part), high)
            if not whole and x < y:
                out.append(row(" ", "", " " * columns(lead + line[a:x]) + "^" * columns(line[x:y])))
        offset += len(line) + 1
    return out + ([context(after)] if after else [])
