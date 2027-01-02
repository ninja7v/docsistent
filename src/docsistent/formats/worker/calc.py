"""OpenDocument spreadsheets, read here for the same reasons as those of Excel. Cells have their text as it is shown."""

import posixpath
import re
from collections.abc import Iterator
from xml.etree.ElementTree import Element, fromstring

from archive import MAX_TAGS
from opendocument import DRAW, LINK, OFFICE, STYLE, TABLE, TEXT
from workbook import Cells, Package, spread

ROWS = {f"{TABLE}{x}" for x in ("table-header-rows", "table-row-group", "table-rows")}  # can contain each other
MOST_COPIES = 1000  # of a cell or row that is repeated: one can fill the sheet to its end
NOT_SHOWN = (f"{OFFICE}annotation", f"{TEXT}ruby-text")


def sheets(package: Package) -> list[dict]:
    if b"encryption-data" in package.part("META-INF/manifest.xml") or "encrypted-package" in package.names:
        raise ValueError("it is protected with a password")
    data = package.part("content.xml")
    if not data:
        raise ValueError("not an OpenDocument file")
    root = fromstring(data)
    hidden = {
        style.get(f"{STYLE}name")
        for style in root.iter(f"{STYLE}style")
        for x in style.findall(f"{STYLE}table-properties")
        if x.get(f"{TABLE}display") == "false"
    }
    left = [MAX_TAGS]  # cells: a small file can say that one is repeated millions of times
    return [
        {"name": x.get(f"{TABLE}name", ""), "hidden": x.get(f"{TABLE}style-name") in hidden} | _table(x, left)
        for x in root.findall(f"{OFFICE}body/{OFFICE}spreadsheet/{TABLE}table")
        # Not the copies of what formulas use from other files: 'file:///a.ods'#Sheet1
        if x.find(f"{TABLE}table-source") is None or "'#" not in x.get(f"{TABLE}name", "")
    ]


def _table(table: Element, left: list[int]) -> dict:
    rows: dict[int, Cells] = {}
    merged, texts, images = [], [], []

    def look(shapes: Element, n: int) -> None:
        for kind, x in _drawn(shapes):
            (texts if kind == "text" else images).append((n, x))

    for shapes in table.findall(f"{TABLE}shapes"):
        look(shapes, 1)
    number = 1
    for row in _rows(table):
        cells, column = {}, 1
        for x in row:
            if x.tag not in (f"{TABLE}table-cell", f"{TABLE}covered-table-cell"):
                continue
            times = _count(x, "number-columns-repeated")
            if x.tag == f"{TABLE}table-cell":  # what others cover is not shown
                look(x, number)
                if text := _shown(x):
                    cells |= dict.fromkeys(range(column, column + min(times, MOST_COPIES)), text)
                    if (high := _count(x, "number-rows-spanned")) > 1:
                        merged.append((number, column, number + high - 1))
            column += times
        times = _count(row, "number-rows-repeated")
        if cells:
            copies = min(times, MOST_COPIES)
            left[0] -= len(cells) * copies
            if left[0] < 0:
                raise ValueError("it has too many cells")
            rows |= {n: dict(cells) for n in range(number, number + copies)}
        number += times
    spread(rows, merged)
    return {"rows": list(rows.items()), "texts": texts, "images": images}


def _count(x: Element, name: str) -> int:
    found = x.get(f"{TABLE}{name}", "")
    return max(1, int(found)) if re.fullmatch(r"\d{1,9}", found) else 1


def _rows(parent: Element) -> Iterator[Element]:
    for x in parent:
        if x.tag == f"{TABLE}table-row":
            yield x
        elif x.tag in ROWS:
            yield from _rows(x)


def _shown(cell: Element) -> str:
    """Some programs write only the value, or a formula that nobody has calculated. Old versions of LibreOffice write an
    empty text for the results of formulas."""
    paragraphs = cell.findall(f"{TEXT}p")
    if text := "\n".join(map(_text, paragraphs)).strip():
        return text
    kind, value = cell.get(f"{OFFICE}value-type"), cell.get(f"{OFFICE}value")
    if value and kind == "percentage":
        return f"{float(value) * 100:.10g}%"
    if value:
        return f"{value} {cell.get(f'{OFFICE}currency', '')}".strip()
    for x in ("string", "date", "time", "boolean"):
        if found := cell.get(f"{OFFICE}{x}-value"):
            clock = re.fullmatch(r"PT(\d+)H(\d+)M(\d+)(?:[.,]\d+)?S", found)
            return ":".join(clock.groups()) if clock else found.upper() if x == "boolean" else found
    return "" if paragraphs else re.sub(r"^\w+:(?==)", "", cell.get(f"{TABLE}formula", ""))


def _text(x: Element) -> str:
    """Without comments and shapes, which can be in the middle of it."""
    out = [x.text or ""]
    for y in x:
        if y.tag == f"{TEXT}s":
            out.append(" ")
        elif y.tag in (f"{TEXT}tab", f"{TEXT}line-break"):
            out.append("\n")
        elif isinstance(y.tag, str) and y.tag not in NOT_SHOWN and not y.tag.startswith(DRAW):
            out.append(_text(y))
        out.append(y.tail or "")
    return "".join(out)


def _drawn(parent: Element, inside: bool = False) -> Iterator[tuple[str, str]]:
    """The texts and pictures of the shapes in it."""
    pictured = False
    for x in parent:
        if x.tag in NOT_SHOWN or not isinstance(x.tag, str):
            continue
        if x.tag == f"{DRAW}image":
            # Only the first: others are the same in another format. Charts come with one that is not theirs.
            if not pictured and parent.find(f"{DRAW}object") is None:
                yield "image", posixpath.basename(x.get(LINK, "")) or "image"
            pictured = True
            continue
        if inside and x.tag == f"{TEXT}p" and (text := _text(x)).strip():
            yield "text", text
        yield from _drawn(x, inside or x.tag.startswith(DRAW))
