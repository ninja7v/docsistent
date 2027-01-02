"""Excel workbooks. anydoc leaves out hidden rows and sheets, and does not tell which row something is in, so the sheets
are read here. It only writes the numbers as Excel shows them: 0.15 can be 15%, and 46082 a date."""

import io
import posixpath
import re
import zipfile
from bisect import bisect_right
from collections.abc import Callable, Iterator
from xml.etree.ElementTree import Element, ParseError, iterparse
from xml.sax.saxutils import escape

import archive

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006"
SHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml"
Cells = dict[int, object]  # by column, from 1: a text, or a Number until all are written
Number = tuple[str, str]  # value, style
AT_ONCE = 100_000  # numbers; anydoc refuses more than about 300,000


class Package:
    """The parts of an Office file, and what they refer to."""

    def __init__(self, body: bytes):
        if body.startswith(b"\xd0\xcf\x11\xe0"):
            raise ValueError("it is protected with a password, or in the old format of Excel (.xls)")
        try:
            self.zip = zipfile.ZipFile(io.BytesIO(body))
        except zipfile.BadZipFile as e:
            raise ValueError("not a spreadsheet, or a damaged one") from e
        files = self.zip.infolist()
        self.names = {x.filename.lower(): x for x in files} | {x.filename: x for x in files}
        if sum(x.file_size for x in files) > archive.MAX_UNPACKED:
            raise ValueError("it is too large")

    def part(self, name: str) -> bytes:
        """Empty if it is missing."""
        found = self.names.get(name) or self.names.get(name.lower())
        try:
            return archive.read(self.zip, found) if found else b""
        except ValueError as e:
            raise ValueError("it is too large") from e

    def related(self, name: str) -> dict[str, tuple[str, str]]:
        """Kind and name of the parts that a part refers to, by the name it uses for them."""
        folder, file = posixpath.split(name)
        out = {}
        for x in elements(self.part(f"{folder}/_rels/{file}.rels".lstrip("/")), "Relationship"):
            if x.get("TargetMode") != "External":
                target = posixpath.normpath(posixpath.join("/", folder, x.get("Target", ""))).lstrip("/")
                out[x.get("Id")] = (x.get("Type", "").rsplit("/", 1)[-1], target)
        return out

    def first(self, name: str, kind: str) -> str:
        return next((target for k, target in self.related(name).values() if k == kind), "")


def elements(data: bytes, *names: str) -> Iterator[Element]:
    """The elements with these names, without their namespace, which has two forms. Each is emptied after its use."""
    if not data:
        return
    for _, x in iterparse(io.BytesIO(data)):
        for y in (x, *x):
            if isinstance(y.tag, str):
                y.tag = y.tag.rpartition("}")[2]
        if x.tag in names:
            yield x
            x.clear()


def attribute(x: Element, name: str) -> str | None:
    """Of any namespace."""
    return next((v for k, v in x.items() if k.rpartition("}")[2] == name), None)


def words(x: Element) -> str:
    """The text of a cell. It can be in several parts, and have a reading aid for Japanese, which would double it."""
    parts = [x, *(y for y in x if y.tag == "r")]
    text = "".join(t.text or "" for y in parts for t in y if t.tag == "t")
    return re.sub(r"_x([0-9A-Fa-f]{4})_", lambda m: chr(int(m[1], 16)), text)


def place(ref: str) -> tuple[int, int]:
    """(row, column) of a cell such as B5."""
    letters, digits = re.fullmatch(r"\$?([A-Za-z]{1,3})\$?(\d{1,7})", ref).groups()
    column = 0
    for x in letters.upper():
        column = column * 26 + ord(x) - 64
    return int(digits), column


def cell(x: Element, strings: list[str]) -> str | Number:
    found = {y.tag: y for y in x}
    kind, value = x.get("t", "n"), found["v"].text if "v" in found else None
    if kind == "inlineStr":
        return words(found["is"]) if "is" in found else ""
    if value is None:
        if "f" not in found or (kind == "str" and "v" in found):  # calculated, and the result is an empty text
            return ""
        # Programs other than Excel can leave the calculation to whoever opens the file.
        return f"={found['f'].text}" if found["f"].text else "(formula that was not calculated)"
    if kind == "s":
        return strings[int(value)]
    if kind == "b":
        return "TRUE" if value.strip() == "1" else "FALSE"
    return (value.strip(), x.get("s", "0")) if kind == "n" else value


def table(data: bytes, strings: list[str]) -> dict[int, Cells]:
    """The cells that hold something, by row."""
    rows: dict[int, Cells] = {}
    merged = []
    row = 0
    for x in elements(data, "row", "mergeCell"):
        if x.tag == "mergeCell":
            first, _, last = x.get("ref", "").partition(":")
            merged.append((*place(first), place(last or first)[0]))
            continue
        row, column, cells = int(x.get("r") or row + 1), 0, {}
        for c in x:
            if c.tag == "c":
                column = place(c.get("r"))[1] if c.get("r") else column + 1
                if (content := cell(c, strings)) != "":
                    cells[column] = content
        if cells:
            rows[row] = cells
    spread(rows, merged)
    return dict(sorted(rows.items()))


def spread(rows: dict[int, Cells], merged: list[tuple[int, int, int]]) -> None:
    """Repeat each cell over several rows, as it is about all of them. `merged` has top row, column and bottom row."""
    numbers = sorted(rows)
    for top, column, bottom in merged:
        if bottom > top and column in rows.get(top, ()):
            for n in numbers[bisect_right(numbers, top) : bisect_right(numbers, bottom)]:
                rows[n].setdefault(column, rows[top][column])


def drawn(package: Package, sheet: str) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """Texts in shapes, and names of pictures, each with its row."""
    texts, images = [], []
    name = package.first(sheet, "drawing")
    targets = package.related(name) if name else {}
    # A "Fallback" has the same again for older programs, and is emptied before its anchor ends.
    for x in elements(package.part(name), "Fallback", "twoCellAnchor", "oneCellAnchor", "absoluteAnchor"):
        if x.tag == "Fallback":
            continue
        start = next((y for y in x if y.tag == "from"), ())
        row = next((int(y.text) + 1 for y in start if y.tag == "row"), 1)
        for y in x.iter():
            if y.tag == "p":
                texts.append((row, "".join(t.text or "" for t in y.iter() if t.tag == "t")))
            elif y.tag == "blip" and (target := targets.get(attribute(y, "embed"))):
                images.append((row, posixpath.basename(target[1])))
    return [x for x in texts if x[1].strip()], images


def simpler(style: bytes) -> bytes:
    """Without the gaps in number formats, such as _- and "* ", for which anydoc ignores the whole format."""

    def change(m):
        return m[1] + re.sub(r"(&quot;.*?&quot;|\\.)|_(?:&\w+;|.)|\*(?:&\w+;|.)", lambda x: x[1] or "", m[2]) + m[3]

    return re.sub(r'(\bformatCode=")([^"]*)(")', change, style.decode("utf-8")).encode()


def written(numbers: list[Number], style: bytes, since_1904: bool) -> dict[Number, str]:
    """The numbers as Excel shows them, from a workbook that has nothing else."""
    import anydoc

    def related(*targets):
        each = (f'<Relationship Id="r{n}" Type="{OFFICE}/{kind}" Target="{x}"/>' for n, (kind, x) in enumerate(targets))
        return f'<Relationships xmlns="{PACKAGE}/relationships">{"".join(each)}</Relationships>'

    def typed(part, kind):
        return f'<Override PartName="/xl/{part}.xml" ContentType="{SHEET}.{kind}+xml"/>'

    rows = "".join(
        f'<row r="{n}"><c r="A{n}" t="inlineStr"><is><t>n{n}</t></is></c>'
        f'<c r="B{n}" s="{escape(s, {chr(34): ""})}"><v>{escape(v)}</v></c></row>'
        for n, (v, s) in enumerate(numbers, 1)
    )
    rels = "application/vnd.openxmlformats-package.relationships+xml"
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{PACKAGE}/content-types">'
        f'<Default Extension="rels" ContentType="{rels}"/>'
        f"{typed('workbook', 'sheet.main')}{typed('sheet', 'worksheet')}{typed('styles', 'styles')}</Types>",
        "_rels/.rels": related(("officeDocument", "xl/workbook.xml")),
        "xl/_rels/workbook.xml.rels": related(("worksheet", "sheet.xml"), ("styles", "styles.xml")),
        "xl/workbook.xml": f'<workbook xmlns="{MAIN}" xmlns:r="{OFFICE}"><workbookPr date1904="{int(since_1904)}"/>'
        '<sheets><sheet name="x" sheetId="1" r:id="r0"/></sheets></workbook>',
        "xl/sheet.xml": f'<worksheet xmlns="{MAIN}"><sheetData>{rows}</sheetData></worksheet>',
        "xl/styles.xml": simpler(style) if style else f'<styleSheet xmlns="{MAIN}"/>',
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in parts.items():
            z.writestr(name, data)

    def text(slot):
        found = (x for block in (slot.cell.blocks if slot.cell else []) for x in block.content or [])
        return "".join(x.text or "" for x in found).strip()

    shown = {}
    for block in anydoc.to_document(out.getvalue(), "xlsx").blocks:
        for name, *value in block.table.grid if block.table else []:
            shown[text(name)] = text(value[0]) if value else ""
    return {x: shown.get(f"n{n}", x[0]) for n, x in enumerate(numbers, 1)}


def excel(package: Package) -> list[dict]:
    book = package.first("", "officeDocument") or "xl/workbook.xml"
    targets = package.related(book)
    strings = [words(x) for x in elements(package.part(package.first(book, "sharedStrings")), "si")]
    since_1904, found = False, []
    for x in elements(package.part(book), "workbookPr", "sheet"):
        if x.tag == "workbookPr":
            since_1904 = x.get("date1904") in ("1", "true")
            continue
        kind, part = targets.get(attribute(x, "id"), ("", ""))
        if kind == "worksheet":  # others have only a chart, or old macros
            texts, images = drawn(package, part)
            about = {"name": x.get("name", ""), "hidden": x.get("state", "visible") != "visible"}
            found.append(about | {"rows": table(package.part(part), strings), "texts": texts, "images": images})
    numbers = {c: None for s in found for cells in s["rows"].values() for c in cells.values() if isinstance(c, tuple)}
    todo, style, shown = list(numbers), package.part(package.first(book, "styles")), {}
    for n in range(0, len(todo), AT_ONCE):
        shown |= written(todo[n : n + AT_ONCE], style, since_1904)
    for s in found:
        s["rows"] = [(n, {k: shown.get(c, c) for k, c in cells.items()}) for n, cells in s["rows"].items()]
    return found


def sheets(body: bytes, read: Callable[[Package], list[dict]] = excel) -> list[dict]:
    """Each with its name, its rows as (number, {column: text}), and what is drawn on it."""
    try:
        found = read(Package(body))
    except ParseError as e:
        raise ValueError(f"it is damaged: {e}") from e
    except (LookupError, AttributeError, TypeError) as e:  # a part or an attribute that has to be there
        raise ValueError("it is damaged") from e
    if not found:
        raise ValueError("no sheets were found in it")
    if sum(len(x) for s in found for _, cells in s["rows"] for x in cells.values()) > archive.MAX_PART:
        raise ValueError("it has too much text")  # a small file can use the same long text in every cell
    return found
