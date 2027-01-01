"""Corrects the tables of a PDF page, and small raised digits.

The library finds most tables, but it joins the rows of some into one, cuts others into lists, and gives no place to
cells that go on over several rows. Then a value stands beside the wrong name. It also writes 30 with a footnote 1 as
301. The places of the words tell what is meant, so those tables are made again here. All others stay as they are.
"""

import re
from collections import Counter
from dataclasses import dataclass, replace
from itertools import groupby, pairwise
from statistics import median

APART = 0.6  # of the height of the text: a wider gap separates columns, a narrower one words
THIN = 2.5  # points: what is thinner is a line
LONG = 60  # characters
MOST = 4000  # words on a page; a dense one has 1500, and the time grows with the square
WORDS = 3  # in a cell, on average; only one column of a table may have more


@dataclass
class Word:
    text: str
    left: float
    right: float
    top: float
    bottom: float
    item: int  # its number in the text items of the page

    @property
    def middle(self) -> float:
        return (self.top + self.bottom) / 2

    @property
    def height(self) -> float:
        return self.bottom - self.top


@dataclass
class Table:
    rows: list[list[str]]
    words: list[Word]


def corrected(page) -> str:
    """The Markdown of a page."""
    try:
        return _corrected(page)
    except Exception:  # a layout that nobody thought of must not cost the whole document
        return page.markdown


def _corrected(page) -> str:
    if sum(len(item.words) for item in page.text_items) > MOST:
        return page.markdown
    words, raised = _words(page.text_items)
    markdown = page.markdown
    chunks = _chunks(page)
    if chunks is None:  # it is not known which part comes from where
        return markdown
    if raised:
        chunks = [(_marked(text, items, page.text_items, raised), items) for text, items in chunks]
    code = {i for b in page.blocks for i in b.text_item_indices if b.kind == "code"}
    turned = {i: _plain(x.text) for i, x in enumerate(page.text_items) if x.rotation and x.text.strip()}
    joined, drawn = _drawn(page, words)
    for table in joined + _aligned([w for w in words if w.item not in code | drawn], page.width):
        chunks = _replaced(chunks, table, words, turned)
    new = "\n\n".join(text for text, _ in chunks)
    return markdown if _letters(markdown) - _letters(new) else new  # nothing may get lost


# --- words ---------------------------------------------------------------


def _text(words: list[Word]) -> str:
    """With a space only where the page has one: V and its small DD are one word."""
    out = ""
    for before, w in zip([None, *words], words, strict=False):
        close = before and before.item != w.item and abs(w.left - before.right) < 0.08 * before.height
        out += ("" if close or not before else " ") + w.text
    return out


def _words(items) -> tuple[list[Word], dict[int, str]]:
    """The words, and the new text of the items that have raised digits."""
    found = []
    for i, item in enumerate(items):
        if item.rotation:
            continue
        whole = "".join(w.text for w in item.words).split() == ["".join(item.text.split())]
        for w in item.words if whole else [item]:  # the words of a formula are not all there
            if w.text.strip():
                found.append(Word(w.text.strip(), w.x, w.x + w.width, w.y, w.y + w.height, i))
    words, changed = [], {}
    at = {}  # how far each item has been read
    for w, after in zip(found, [*found[1:], None], strict=False):
        old = changed.get(w.item, items[w.item].text)
        place = old.find(w.text, at.get(w.item, 0))
        at[w.item] = place + len(w.text)
        if not (words and place >= 0 and _raised(w, words[-1])) or (
            after and after.text[0].isalpha() and 0 <= after.left - w.right + 1 < 1 + 0.1 * after.height
        ):  # in I2C it is a part of the name
            words.append(w)
            continue
        before = words[-1]
        words[-1] = replace(before, text=f"{before.text}^{w.text}", right=w.right)
        # An item of its own gets a space before it in the Markdown, which _marked takes away.
        changed[w.item] = f"{old[:place]}^{old[place:]}"
        at[w.item] += 1
    return words, changed


def _raised(x: Word, before: Word) -> bool:
    """Whether it is a footnote or an exponent: smaller, higher, and without a space before it."""
    return bool(
        re.fullmatch(r"\d{1,2}", x.text)
        and re.search(r"[A-Za-z0-9)]$", before.text)
        and x.height < 0.9 * before.height
        and x.bottom < before.bottom - 0.12 * before.height
        and x.top < before.top + 0.2 * before.height
        and -0.1 * before.height < x.left - before.right < 0.15 * before.height
    )


def _marked(text: str, indices: list[int], items, raised: dict[int, str]) -> str:
    at, last = 0, ""  # the last word before an item
    for i in indices:
        old, before = items[i].text.strip(), last
        last = (old.split() or [last])[-1]
        place = text.find(old, at)
        if place < 0 or place > at + 300:  # written in another way, such as a formula
            continue
        new = raised.get(i, old).strip()
        if new.startswith("^") and not (before and text[:place].rstrip(" ").endswith(before)):
            continue  # the same digit somewhere else
        if text[:place].endswith("<sup>"):  # marked already
            continue
        before = text[:place].rstrip(" ") if new.startswith("^") else text[:place]
        text = before + new + text[place + len(old) :]
        at = len(before) + len(new)
    return text


# --- what the library made -----------------------------------------------


def _letters(text: str) -> Counter:
    return Counter(re.sub(r"</?\w+>|[^\w.,%<>=+-]|[_-]", "", text))


def _chunks(page) -> list[tuple[str, list[int]]] | None:
    """The parts of the Markdown between empty lines, and the text items in each."""
    parts = [x for x in page.markdown.strip("\n").split("\n\n") if x.strip()]
    units = []
    for kind, blocks in groupby(page.blocks or [], lambda b: b.kind):
        found = [list(b.text_item_indices) for b in blocks]
        units += [[i for x in found for i in x]] if kind == "list_item" else found
    return list(zip(parts, units, strict=True)) if len(parts) == len(units) else None


def _replaced(chunks, table: Table, words: list[Word], turned: dict[int, str]):
    """With the table in place of what the library made of its words, unless that says the same."""
    mine = {w.item for w in table.words}
    touched = [n for n, (_, items) in enumerate(chunks) if mine & set(items)]
    if not touched:
        return chunks
    there = Counter(tuple(r) for n in touched for r in _rows(chunks[n][0]))
    if not Counter(tuple(map(_plain, r)) for r in table.rows) - there:
        return chunks
    if not _better(table, [chunks[n][0] for n in touched]):
        return chunks
    if any(turned.get(i, "\n") in _plain(chunks[n][0]) for n in touched for i in chunks[n][1]):
        return chunks  # text from bottom to top is not among the words, so it would be lost
    first, last = touched[0], touched[-1]
    between = [n for n in range(first, last + 1) if n not in touched]
    top, before, after = min(w.top for w in table.words), [], []
    used = {id(w) for w in table.words}
    for n in touched:
        rest = [w for w in words if w.item in chunks[n][1] and id(w) not in used]
        if rest:  # a sentence that the library joined with the table
            text = _text(rest)
            (before if rest[0].top < top else after).append((text, sorted({w.item for w in rest})))
    if len(before) + len(after) > 2:  # no table that stands on its own
        return chunks
    new = (_markdown(table.rows), sorted(mine))
    return [*chunks[:first], *before, new, *(chunks[n] for n in between), *after, *chunks[last + 1 :]]


def _better(table: Table, old: list[str]) -> bool:
    """Whether it can take the place of these parts. In doubt the library is right."""
    columns = max((len(r) for x in old for r in _rows(x)), default=0)
    if any("<table>" in x for x in old) or len(table.rows[0]) < columns:
        return False
    if any(not re.search(r"\w", "".join(x)) for x in zip(*table.rows, strict=True)):  # the bullets of a list
        return False
    filled = sum(bool(x) for row in table.rows for x in row) / len(table.rows) / len(table.rows[0])
    return filled >= (0.3 if columns >= 3 else 0.7)  # texts in a figure leave much empty


def _plain(cell: str) -> str:
    return re.sub(r"[\s*_`\\]|</?\w+>", "", cell)


def _rows(text: str) -> list[list[str]]:
    lines = [x for x in text.split("\n") if x.startswith("|") and not re.fullmatch(r"[|\s:-]+", x)]
    return [[_plain(c) for c in re.split(r"(?<!\\)\|", x.strip()[1:-1])] for x in lines]


def _markdown(rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(x.replace("|", "\\|") for x in row) + " |" for row in rows]
    return "\n".join([lines[0], "|" + "---|" * len(rows[0]), *lines[1:]])


# --- tables with a line around each cell -----------------------------------


def _drawn(page, words: list[Word]) -> tuple[list[Table], set[int]]:
    """Those with cells that go on over several rows or columns. Their text is repeated in each.

    Also the text items of all tables with lines, as the library reads the others well.
    """
    flat, upright = [], []  # (place, from, to)
    for x in page.vector_graphics.shapes if page.vector_graphics else []:
        left, top, width, height = x.bbox
        if height <= THIN < width:
            flat.append((top + height / 2, left, left + width))
        elif width <= THIN < height:
            upright.append((left + width / 2, top, top + height))
    for x in page.vector_graphics.lines if page.vector_graphics else []:
        (a, b), (c, d) = (x.x1, x.y1), (x.x2, x.y2)
        if abs(b - d) <= THIN < abs(a - c):
            flat.append(((b + d) / 2, min(a, c), max(a, c)))
        elif abs(a - c) <= THIN < abs(b - d):
            upright.append(((a + c) / 2, min(b, d), max(b, d)))
    out, items = [], set()
    for block in page.blocks or []:
        if block.kind not in ("table", "merged_table", "grid_fallback") or not block.bbox:
            continue
        b = block.bbox
        inside = [
            (at, start, end)
            for at, start, end in flat
            if b.y - 15 < at < b.y + b.height + 15 and start < b.x + b.width and end > b.x
        ]
        beside = [
            (at, start, end)
            for at, start, end in upright
            if b.x - 15 < at < b.x + b.width + 15 and start < b.y + b.height and end > b.y
        ]
        ys, xs = _places(x for x, *_ in inside), _places(x for x, *_ in beside)
        if 3 <= len(xs) <= 40 and 3 <= len(ys) <= 400:
            table = _grid(xs, ys, inside, beside, words)
            if table:
                items |= {w.item for w in table.words} | set(block.text_item_indices)
                # With a double line around each cell there are more places than columns.
                if table.rows and block.kind == "table" and len(xs) - 1 == len(block.header or block.rows[0]):
                    out.append(table)
    return out, items


def _places(values) -> list[float]:
    out = []
    for x in sorted(values):
        if not out or x - out[-1] > THIN + 1:
            out.append(x)
    return out


def _grid(xs, ys, flat, upright, words: list[Word]) -> Table | None:
    """None if the lines do not separate the cells. Without rows if the library reads it well, as a plain table."""
    wide = len(xs) - 1

    at_y = {y: [(a, b) for at, a, b in flat if abs(at - y) <= THIN + 1] for y in ys}
    at_x = {x: [(a, b) for at, a, b in upright if abs(at - x) <= THIN + 1] for x in xs}

    def covered(y, c) -> bool:
        """Whether a line goes through the whole column: others are below words, such as links."""
        parts = [(max(a, xs[c]), min(b, xs[c + 1])) for a, b in at_y[y]]
        return sum(b - a for a, b in _united([x for x in parts if x[1] > x[0]], 0)) > 0.85 * (xs[c + 1] - xs[c])

    ys = [y for y in ys if any(covered(y, c) for c in range(wide))]
    high = len(ys) - 1
    if high < 2:
        return None

    # Each cell knows the first of those that it is one with.
    first = {(r, c): (r, c) for r in range(high) for c in range(wide)}
    for r in range(high):
        for c in range(wide):
            y = (ys[r] + ys[r + 1]) / 2
            if r and not covered(ys[r], c):
                first[r, c] = first[r - 1, c]
            elif c and not any(a - 1 <= y <= b + 1 for a, b in at_x[xs[c]]):
                first[r, c] = first[r, c - 1]
    if all(k == v for k, v in first.items()):
        return Table([], [])
    texts: dict[tuple[int, int], list[Word]] = {}
    used = []
    for w, middle in [(w, _middle(line)) for line in _lines(words) for w in line]:
        r = next((n for n, (a, b) in enumerate(pairwise(ys)) if a <= middle < b), None)
        c = next((n for n, (a, b) in enumerate(pairwise(xs)) if a <= (w.left + w.right) / 2 < b), None)
        if r is not None and c is not None:
            texts.setdefault(first[r, c], []).append(w)
            used.append(w)
    if len(texts) < 4:
        return None
    for cell in texts.values():  # the edges of coloured rows look like lines
        for line in _lines(cell):
            if len(parts := _segments(line)) > 1 and len({sum(x[0].left > at for at in xs) for x in parts}) > 1:
                return None
    if any(first[r, c][1] != c for r in range(2, high) for c in range(wide)):
        return Table([], [])  # titles between the rows, which the library writes as headings
    for (r, c), cell in list(texts.items()):  # a line for each row: only a line between them was left out
        joined = [k for k in range(high) if first[k, c] == (r, c)]
        if len(joined) > 1 and len(_lines(cell)) == len(joined) and len(cell) <= 2 * len(joined):
            for k, line in zip(joined, _lines(cell), strict=True):
                first[k, c] = (k, c)
                texts[k, c] = line
    rows = [[_text(texts.get(first[r, c], [])) for c in range(wide)] for r in range(high)]
    for r, row in enumerate(rows):  # a name is given again in each row, but not a long text
        row[:] = [x if first[r, c][0] == r or len(x) <= LONG else "" for c, x in enumerate(row)]
    # Titles above several columns: one line of titles says it all.
    while len(rows) > 2 and any(first[0, c] == first[0, c + 1] for c in range(wide - 1)):
        rows[:2] = [[a if a == b else f"{a} {b}".strip() for a, b in zip(*rows[:2], strict=True)]]
        first = {(r, c): first[r + 1, c] for r in range(len(rows)) for c in range(wide)}
    return Table([row for row in rows if any(row)], used)


# --- tables that only the places of the words show -------------------------


def _aligned(words: list[Word], width: float) -> list[Table]:
    out = []
    for column in _columns_of_text(words, width):
        lines = _lines(column)
        start = 0
        while start < len(lines):
            end, spans = _run(lines, start)
            table = _table(lines[start:end], spans) if end - start >= 3 and len(spans) >= 3 else None
            if table:
                out.append(table)
            start = end if table else start + 1
    return out


def _lines(words: list[Word]) -> list[list[Word]]:
    usual = median(w.height for w in words) if words else 0
    small = [w for w in words if w.height < 0.85 * usual]
    lines: list[list[Word]] = []
    for w in sorted((w for w in words if w.height >= 0.85 * usual), key=lambda w: w.middle):
        if lines and abs(w.middle - lines[-1][0].middle) < 0.35 * max(w.height, lines[-1][0].height):
            lines[-1].append(w)
        else:
            lines.append([w])
    alone = []
    for w in small:  # below or above the line that it belongs to
        beside = [x for x in lines if any(-w.height < w.left - y.right < w.height for y in x)]
        near = min(beside, key=lambda x: abs(w.middle - x[0].middle), default=None)
        if near and abs(w.middle - near[0].middle) < 0.8 * near[0].height:
            near.append(w)
        else:
            alone.append(w)
    lines += _lines(alone) if alone else []
    return sorted((sorted(x, key=lambda w: w.left) for x in lines), key=lambda x: max(x, key=lambda w: w.height).middle)


def _middle(line: list[Word]) -> float:
    return max(line, key=lambda w: w.height).middle


def _segments(line: list[Word]) -> list[list[Word]]:
    out = [[line[0]]]
    for a, b in pairwise(line):
        if b.left - a.right > APART * max(a.height, b.height):
            out.append([])
        out[-1].append(b)
    return out


def _columns_of_text(words: list[Word], width: float) -> list[list[Word]]:
    """The words of each column, on a page that is set in two or more."""
    edges: dict[float, list[float]] = {}  # where long lines start, and where they end
    for line in _lines(words):
        for x in _segments(line):
            if len(x) >= 5 and x[-1].right - x[0].left > width / 6:
                start = next((k for k in edges if abs(k - x[0].left) < 4), x[0].left)
                edges.setdefault(start, []).append(x[-1].right)
    found = sorted((start, max(ends)) for start, ends in edges.items() if len(ends) >= 8)
    if len(found) < 2 or any(end > start for (_, end), (start, _) in pairwise(found)):
        return [words]
    cuts = [(end + start) / 2 for (_, end), (start, _) in pairwise(found)]
    out: list[list[Word]] = [[] for _ in found]
    for w in words:
        out[sum(w.left > x for x in cuts)].append(w)
    return out


def _run(lines: list[list[Word]], start: int) -> tuple[int, list[tuple[float, float]]]:
    """The lines from there on that leave the same gaps free, and the columns between the gaps."""
    spans: list[tuple[float, float]] = []
    end, usual = start, 0.0
    for n in range(start, len(lines)):
        line = lines[n]
        if n > start:
            pitch = _middle(line) - _middle(lines[n - 1])
            if pitch > (2.2 * usual if usual else 3.2 * max(w.height for w in line)) or any(
                "...." in w.text or w.text == "." for w in line
            ):
                break
            usual = max(usual, pitch)
        gap = APART * max(w.height for w in line)
        new = _united([*spans, *((x[0].left, x[-1].right) for x in _segments(line))], gap)
        if n == start and len(new) < 2:
            return start, []
        if len(new) < len(spans) or len(new) < 2:
            break
        spans, end = new, n + 1
    while end - start > 2 and len(_segments(lines[end - 1])) == 1 and not _inside(lines[end - 1], spans):
        end -= 1
    return end, spans


def _united(spans: list[tuple[float, float]], gap: float) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for left, right in sorted(spans):
        if out and left - out[-1][1] <= gap:
            out[-1] = (out[-1][0], max(out[-1][1], right))
        else:
            out.append((left, right))
    return out


def _inside(line: list[Word], spans) -> bool:
    return any(a - 1 <= line[0].left and line[-1].right <= b + 1 for a, b in spans)


def _table(lines: list[list[Word]], spans) -> Table | None:
    cells = []  # of each line, the words in each column
    for line in lines:
        cells.append([[w for w in line if a - 1 <= (w.left + w.right) / 2 <= b + 1] for a, b in spans])
    wordy = 0
    for column in zip(*cells, strict=True):
        filled = [x for x in column if x]
        wordy += sum(len(w.text.split()) for x in filled for w in x) / len(filled) > WORDS
        if len(filled) < 2:  # a page number or a mark beside the text
            return None
    if wordy > 1 or sum(len([x for x in row if x]) >= 2 for row in cells) < 3:
        return None
    rows = [row for group in _groups(lines, cells) for row in _rows_of(group, spans)]
    if len(rows) < 2:
        return None
    return Table([[_text(cell) for cell in row] for row in rows], [w for x in lines for w in x])


def _groups(lines: list[list[Word]], cells: list) -> list[list]:
    """The lines that have less space between them than others, so they can be one row."""
    height = max(w.height for w in lines[-1])
    pitches = [_middle(b) - _middle(a) for a, b in pairwise(lines)]
    close = min((x for x in pitches if x > 0.95 * height), default=height)
    out = [[cells[0]]]
    for row, pitch in zip(cells[1:], pitches, strict=True):
        if pitch > 1.2 * close:
            out.append([])
        out[-1].append(row)
    return out


def _rows_of(group: list, spans) -> list[list[list[Word]]]:
    counts = [sum(bool(x) for x in column) for column in zip(*group, strict=True)]
    if sum(n > 1 for n in counts) <= 1 and (group[0][0] or not any(x[0] for x in group) or len(group) > 2):
        return [[[w for x in column for w in x] for column in zip(*group, strict=True)]]
    # A name in the middle of its rows, between their lines, is for all of them.
    most = counts.index(max(counts))
    main = [row for row in group if row[most]]
    others = [row for row in group if not row[most]]
    if others and all(sum(bool(x[n]) for x in others) == counts[n] == 1 for x in others for n, c in enumerate(x) if c):
        common = [next((x[n] for x in others if x[n]), None) for n in range(len(spans))]
        group = [[c or x for c, x in zip(common, row, strict=True)] for row in main]
        return group
    rows: list[list[list[Word]]] = []
    for n, row in enumerate(group):
        if n and _goes_on(row, group[n - 1], rows[-1], spans):
            for cell, more in zip(rows[-1], row, strict=True):
                cell += more
        else:
            rows.append([list(x) for x in row])
    return rows


def _goes_on(row, above, whole, spans) -> bool:
    """Whether a line only has the rest of texts that were too long for their columns."""
    filled = [n for n, x in enumerate(row) if x]
    if 0 in filled and len(filled) > 1:
        return False
    if not any(whole[n] for n in filled):  # as titles in the middle beside others with two lines
        return row[filled[0]][0].middle - max(x[0].middle for x in above if x) < 0.95 * row[filled[0]][0].height
    if len(filled) > 1 and all(len(above[n]) <= 2 and len(row[n]) <= 2 for n in filled):
        return False  # short values below each other
    for n in filled:
        if not above[n]:
            return False
        space = spans[n][1] - spans[n][0]
        if above[n][-1].right - above[n][0].left + row[n][0].right - row[n][0].left + 0.2 * row[n][0].height < space:
            return False  # there was room for it
    return True
