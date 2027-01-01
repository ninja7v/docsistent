"""Spreadsheets, shown as tables in Markdown. Places are a sheet and a row, as everybody sees them there."""

from __future__ import annotations

import re

from .base import Content, Format
from .isolated import convert
from .markdown import MARKDOWN

SENTENCE = 4  # words: a text of its own, wherever it stands
MOST_CELLS = 20_000_000  # with the empty ones between others, which a small file can have without end


def content(sheets: list[dict]) -> Content:
    """From sheets as worker/workbook.py describes them."""
    lines, linemap, rows, size = [], [], [], 0
    for sheet in sheets:
        name = " ".join(sheet["name"].split())

        def add(line, row, name=name):
            if not rows or rows[-1] != (name, row):
                rows.append((name, row))
            lines.append(line)
            linemap.append(len(rows))

        cells = {n: {int(k): x for k, v in found.items() if (x := _text(v))} for n, found in sheet["rows"]}
        drawn = [(n, _text(x)) for n, x in sheet["texts"]]
        drawn += [(n, f"![]({re.sub(r'[^\w.-]', '_', x)})") for n, x in sheet["images"]]
        beside: dict[int, list[str]] = {}
        for n, x in drawn:
            beside.setdefault(n, []).append(x)
        columns = sorted({k for found in cells.values() for k in found})
        size += len(columns) * len(cells)
        if size > MOST_CELLS:
            raise ValueError("its sheets are too large")
        last = 0
        for n in sorted({n for n, found in cells.items() if found} | set(beside)):
            if not last:
                add(f"# {name}{' (hidden)' if sheet['hidden'] else ''}", 0)
                add("", 0)
            elif n > last + 1:  # usually another table
                add("", last)
            if found := cells.get(n):
                add(_row(found, columns), n)
            for x in beside.get(n, ()):
                for line in ("", x, ""):
                    add(line, n)
            last = n
        if last:
            add("", last)
    if not any(re.search(r"[^\W_]", x) for x in lines if not x.startswith("# ")):
        raise ValueError("it has no text")
    return Content(lines, MARKDOWN, linemap=linemap, unit="row", rows=rows)


def _text(x: str) -> str:
    """Only what would end the cell or look like a picture is escaped, so that names stay readable."""
    x = re.sub("[\ud800-\udfff]", "\ufffd", x)  # half of a character, which cannot be sent
    return " ".join(x.split()).replace("|", "\\|").replace("![", "!\\[")


def _row(found: dict[int, str], columns: list[int]) -> str:
    """Without the columns that are empty in the whole sheet, and those after the last text."""
    first, last = min(found), max(found)
    alone = found[first]
    if first == last and alone[0].isalnum() and (first == columns[0] or len(alone.split()) >= SENTENCE):
        return alone
    return f"| {' | '.join(found.get(k, '') for k in columns if k <= last)} |"


class Excel(Format):
    suffixes = (".xlsx", ".xlsm")
    media_types = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel.sheet.macroenabled.12",
    )
    converted = True

    def read(self, body, charset=None):
        return content(convert("xlsx", body)["sheets"])


EXCEL = Excel()
