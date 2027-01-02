"""Spreadsheets, shown as tables in Markdown. Places are a sheet and a row, as everybody sees them there, or the line in
a text file."""

from __future__ import annotations

import csv
import re
from collections import Counter
from itertools import chain

from .base import Content, Format, decode, split_lines
from .isolated import convert
from .markdown import MARKDOWN

SENTENCE = 4  # words: a text of its own, wherever it stands
SAMPLE = 200  # rows, to find out what separates the cells
MOST_CELLS = 20_000_000  # with the empty ones between others, which a small file can have without end


def content(sheets: list[dict]) -> Content:
    """From sheets as `sheets` in worker/workbook.py describes them."""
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


class Sheets(Format):
    converted = True

    def __init__(self, kind: str, suffixes: tuple[str, ...], *media_types: str):
        self.kind, self.suffixes, self.media_types = kind, suffixes, media_types

    def read(self, body, charset=None):
        return content(convert(self.kind, body)["sheets"])


class Separated(Format):
    """CSV and TSV. There is no heading for the one table, as the name of the file says as much."""

    converted = True

    def __init__(self, suffix: str, separators: str, *media_types: str):
        self.suffixes = (suffix,)
        self.separators = separators  # the likeliest first
        self.media_types = media_types

    def read(self, body, charset=None):
        source = split_lines(decode(body, charset))
        told = re.fullmatch(r'"?sep=([^\w"])"?[;,\s]*', source[0], re.I) if source else None  # a line for Excel
        separator, skip = (told[1], 1) if told else (self._separator(source), 0)
        found = []
        for start, end, cells in _records(source[skip:], separator):
            if filled := {k: x for k, v in enumerate(cells) if (x := _text(v))}:
                found.append((start + skip, end + skip, filled))
        columns = sorted({k for _, _, cells in found for k in cells})
        if len(columns) * len(found) > MOST_CELLS:
            raise ValueError("its table is too large")
        lines, linemap, last = [], [], 0
        for start, end, cells in found:
            if last and start > last + 1:  # usually another table
                lines.append("")
                linemap.append(last)
            lines.append(_row(cells, columns))
            linemap.append(start)
            last = end
        if not any(re.search(r"[^\W_]", x) for x in lines):
            raise ValueError("it has no text")
        return Content(lines, MARKDOWN, linemap=linemap)

    def _separator(self, source: list[str]) -> str:
        """The one that gives most rows the same number of cells. With decimal commas, several can do."""

        def score(x):
            widths = [len(cells) for _, _, cells in _records(source, x, SAMPLE) if any(cells)]
            count = Counter(n for n in widths if n > 1)
            return max(count.values(), default=0) / len(widths) if widths else 0

        return max(self.separators, key=score)


def _records(source: list[str], separator: str, most: int | None = None) -> list[tuple[int, int, list[str]]]:
    """First line, last line and cells of each row: a cell in quotes can have several lines."""
    csv.field_size_limit(2**31 - 1)  # 131,072 characters by default
    end = [["end"]]
    for quoting in (csv.QUOTE_MINIMAL, csv.QUOTE_NONE):
        text = chain((f"{x}\n" for x in source), ["end\n"])
        # Many write a space before the quotes, which would then be part of the text.
        spaces = separator != " "
        reader = csv.reader(text, delimiter=separator, quoting=quoting, skipinitialspace=spaces)
        out, line = [], 0
        for cells in reader:
            out.append((line + 1, reader.line_num, cells))
            line = reader.line_num
            if len(out) == most and line <= len(source):
                return out
        if [x for _, _, x in out[-1:]] == end:  # otherwise a quote that never closes has taken in the rest
            break
    return out[:-1]


EXCEL = Sheets(
    "xlsx",
    (".xlsx", ".xlsm"),
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel.sheet.macroenabled.12",
)
ODS = Sheets("ods", (".ods",), "application/vnd.oasis.opendocument.spreadsheet")
# In countries with decimal commas, Excel separates with semicolons.
CSV = Separated(".csv", ";\t,|", "text/csv", "application/csv", "text/x-csv")
TSV = Separated(".tsv", "\t;,|", "text/tab-separated-values", "text/tsv")
