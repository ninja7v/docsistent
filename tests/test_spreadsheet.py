import io
import json
import zipfile

import pytest

from docsistent.document import Doc, locate
from docsistent.excerpt import excerpt
from docsistent.formats import format_of, format_of_response, isolated
from docsistent.load import LoadError, load
from docsistent.pipeline import Claim, Evidence, Finding, Result
from docsistent.report import FORMATS

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"
DRAWING = "http://schemas.openxmlformats.org/drawingml/2006"
CODES = ["General", "0%", "#,##0.00&quot; EUR&quot;", "yyyy-mm-dd", "_-* #,##0.00\\ [$€-407]_-;-* #,##0.00_-", "0000"]


def rels(*targets):
    each = (f'<Relationship Id="r{n}" Type="{OFFICE}/{k}" Target="{t}"/>' for n, (k, t) in enumerate(targets, 1))
    return f'<Relationships xmlns="{PACKAGE}">{"".join(each)}</Relationships>'


def c(ref, value, style=0):
    """A cell with a text, a number, or XML."""
    if not isinstance(value, str):
        return f'<c r="{ref}" s="{style}"><v>{value}</v></c>'
    return value if value.startswith("<") else f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>'


def row(number, *cells, hidden=False):
    found = (
        c(f"{chr(65 + n)}{number}", *(x if isinstance(x, tuple) else (x,))) for n, x in enumerate(cells) if x != ""
    )
    return f'<row r="{number}"{" hidden=" + chr(34) + "1" + chr(34) if hidden else ""}>{"".join(found)}</row>'


def xlsx(*sheets, strings="", drawing="", book="", main=MAIN, **more):
    """Each sheet is (name, rows) or (name, rows, state, what comes after the rows)."""
    named = [(*x, "visible", "")[:4] if len(x) < 4 else x for x in sheets]
    parts = {
        "_rels/.rels": rels(("officeDocument", "xl/workbook.xml")),
        "xl/workbook.xml": f'<workbook xmlns="{main}" xmlns:r="{OFFICE}">{book}<sheets>'
        + "".join(f'<sheet name="{x[0]}" state="{x[2]}" r:id="r{n}"/>' for n, x in enumerate(named, 1))
        + "</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": rels(
            *(("worksheet", f"/xl/worksheets/s{n}.xml") for n in range(len(named))),
            ("styles", "styles.xml"),
            ("sharedStrings", "sharedStrings.xml"),
        ),
        "xl/styles.xml": f'<styleSheet xmlns="{main}"><numFmts>'
        + "".join(f'<numFmt numFmtId="{170 + n}" formatCode="{x}"/>' for n, x in enumerate(CODES))
        + "</numFmts><cellXfs>"
        + "".join(f'<xf numFmtId="{170 + n}"/>' for n in range(len(CODES)))
        + "</cellXfs></styleSheet>",
        "xl/sharedStrings.xml": f'<sst xmlns="{main}">{strings}</sst>',
    }
    for n, (_, rows, _, after) in enumerate(named):
        parts[f"xl/worksheets/s{n}.xml"] = f'<worksheet xmlns="{main}"><sheetData>{rows}</sheetData>{after}</worksheet>'
    if drawing:
        parts["xl/worksheets/_rels/s0.xml.rels"] = rels(("drawing", "../drawings/d.xml"))
        parts["xl/drawings/_rels/d.xml.rels"] = rels(("image", "../media/plan.png"))
        parts["xl/drawings/d.xml"] = (
            f'<d:wsDr xmlns:d="{DRAWING}/spreadsheetDrawing" xmlns:a="{DRAWING}/main" xmlns:r="{OFFICE}">'
            f"{drawing}</d:wsDr>"
        )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in (parts | more).items():
            z.writestr(name, data)
    return out.getvalue()


def read(body, name="a.xlsx"):
    content = format_of(name).read(body)
    assert len(content.lines) == len(content.linemap) and not any("\n" in x for x in content.lines)
    return Doc(name, **vars(content))


def place(doc, quote):
    return doc.place(doc.source_line(locate(doc, quote)[0]))


def filled(doc):
    return [x for x in doc.lines if x]


@pytest.mark.parametrize("name", ["a.xlsx", "a.xlsm"])
def test_places_are_sheets_and_rows(name):
    rows = row(1, "Limits of 2026") + row(3, "Setting", "Value") + row(7, "Timeout", 30)
    doc = read(xlsx(("Limits", rows), ("Empty", ""), ("Plans", row(2, "Free plan", "5 users"))), name)
    assert filled(doc) == [
        "# Limits",
        "Limits of 2026",
        "| Setting | Value |",
        "| Timeout | 30 |",
        "# Plans",
        "| Free plan | 5 users |",
    ]
    assert place(doc, "Timeout | 30") == f'{name}, sheet "Limits", row 7'
    assert place(doc, "Free plan | 5 users") == f'{name}, sheet "Plans", row 2'
    assert doc.place(doc.source_line(1)) == f'{name}, sheet "Limits"'
    assert doc.heading_path(len(doc.lines)) == ["Plans"]


def test_numbers_are_read_as_they_are_shown():
    numbers = [(0.15, 1), (1234.5, 2), (46082, 3), (1234.5, 4), (7, 5), (0.30000000000000004, 0)]
    doc = read(xlsx(("x", "".join(row(n, f"v{n}", x) for n, x in enumerate(numbers, 1)))))
    shown = [x.split(" | ")[1].removesuffix(" |") for x in filled(doc)[1:]]
    assert shown == ["15%", "1,234.50 EUR", "2026-03-01", "1,234.50 €", "0007", "0.3"]


def test_dates_can_count_from_1904():
    body = xlsx(("x", row(1, "Since", (44620, 3))), book='<workbookPr date1904="1"/>')
    assert "| Since | 2026-03-01 |" in read(body).lines


def test_every_kind_of_cell():
    strings = "<si><r><t>rich </t></r><r><t>text</t></r><rPh><t>aid</t></rPh></si><si><t>a_x000D_\nb|c</t></si>"
    kinds = [
        '<c t="s"><v>0</v></c>',
        '<c t="s"><v>1</v></c>',
        '<c t="b"><v>1</v></c>',
        '<c t="e"><v>#REF!</v></c>',
        '<c t="str"><f>A1</f><v>result</v></c>',
        "<c><f>B4*2</f></c>",
        '<c><f t="shared" si="0"/></c>',
    ]
    doc = read(xlsx(("x", f"<row>{''.join(kinds)}</row>"), strings=strings))  # places may be left out
    want = "| rich text | a b\\|c | TRUE | #REF! | result | =B4*2 | (formula that was not calculated) |"
    assert filled(doc)[1] == want and doc.rows[-1] == ("x", 1)
    assert locate(doc, "a b|c | TRUE")


def test_formulas_with_an_empty_result():
    empty, unknown = '<c t="str"><f>IF(A1=1,1,"")</f><v></v></c>', "<c><f>B4*2</f><v></v></c>"
    assert filled(read(xlsx(("x", f"<row>{c('A1', 'a')}{empty}{unknown}</row>"))))[1] == "| a | =B4*2 |"


def test_hidden_parts_are_read():
    doc = read(xlsx(("Old", row(1, "Limit", 5) + row(2, "Size", 6, hidden=True), "veryHidden", "")))
    assert filled(doc) == ["# Old (hidden)", "| Limit | 5 |", "| Size | 6 |"]


def test_a_cell_over_several_rows_is_repeated():
    rows = row(1, "Free", "5 users") + row(2, "", "1 GB") + row(5, "Pro", "9 users")
    merged = '<mergeCells><mergeCell ref="A1:A3"/><mergeCell ref="A5:B5"/></mergeCells>'
    doc = read(xlsx(("x", rows, "visible", merged)))
    assert filled(doc)[1:] == ["| Free | 5 users |", "| Free | 1 GB |", "| Pro | 9 users |"]


def test_far_cells_do_not_widen_the_table():
    far = '<row r="1048576"><c r="XFD1048576" t="inlineStr"><is><t>The port is always 8080.</t></is></c></row>'
    doc = read(xlsx(("x", row(1, "a", "b") + far)))
    assert filled(doc)[1:] == ["| a | b |", "The port is always 8080."]
    assert place(doc, "port is always") == 'a.xlsx, sheet "x", row 1048576'


def test_shapes_and_pictures():
    def anchor(at, what):
        return f"<d:twoCellAnchor><d:from><d:row>{at}</d:row></d:from>{what}</d:twoCellAnchor>"

    box = "<d:sp><d:txBody><a:p><a:r><a:t>At most </a:t></a:r><a:r><a:t>5 users.</a:t></a:r></a:p></d:txBody></d:sp>"
    image = '<d:pic><d:blipFill><a:blip r:embed="r1"/></d:blipFill></d:pic>'
    both = f"<AlternateContent><Choice>{box}</Choice><Fallback>{box}</Fallback></AlternateContent>"
    doc = read(xlsx(("x", row(1, "a") + row(9, "b")), drawing=anchor(3, both) + anchor(8, image)))
    assert doc.text.count("At most 5 users.") == 1
    assert place(doc, "At most 5 users.") == 'a.xlsx, sheet "x", row 4'
    assert [(doc.place(doc.source_line(n)), x) for n, x in doc.images()] == [('a.xlsx, sheet "x", row 9', "plan.png")]


def test_a_cell_cannot_pose_as_a_heading_or_picture():
    doc = read(xlsx(("x", row(1, "# Title") + row(2, "![](x.png)") + row(3, "max_retries") + row(4, "-----"))))
    assert [h[2] for h in doc.markup.headings(doc.lines)] == ["x"] and not doc.images()
    assert "max_retries" in doc.lines


def test_the_strict_format_has_other_names():
    assert "| a | 5 |" in read(xlsx(("x", row(1, "a", 5)), main="http://purl.oclc.org/ooxml/spreadsheetml/main")).lines


def test_reports_name_sheet_and_row():
    doc = read(xlsx(("Limits", row(1, "Name", "Value") + row(4, "Timeout", 30))))
    at = locate(doc, "Timeout | 30")
    shown = excerpt(doc, *at, "30")
    assert shown[0].startswith("  1 |") and any(x.startswith("> 4 |") for x in shown)
    n = doc.source_line(at[0])
    e = Evidence("a.xlsx", n, n, "Timeout | 30")
    f = Finding([e], {"reader"}, "", verdict="contradiction", severity="high", title="T")
    r = Result([doc], [Claim(1, "a.xlsx", n, n, "q", "s")], [f], images=[("a.xlsx", n, "x.png")])
    data = json.loads(FORMATS["json"](r))
    assert data["units"] == {"a.xlsx": "row"}
    for x in (data["findings"][0]["evidence"][0], data["claims"][0], data["images_not_checked"]["places"][0]):
        assert (x["sheet"], x["line"]) == ("Limits", 4)
    for kind in ("text", "md", "sarif"):
        assert "row 4" in FORMATS[kind](r)


@pytest.mark.parametrize(
    "body, why",
    [
        (b"\xd0\xcf\x11\xe0\xa1\xb1", "password"),
        (b"PK\x03\x04", "damaged"),
        (xlsx(("x", "")), "no text"),
        (xlsx(("x", '<row><c t="s"><v>9</v></c></row>')), "damaged"),
        (xlsx(("x", '<row><c r="?"><v>9</v></c></row>')), "damaged"),
        (xlsx(), "no sheets"),
        (xlsx(("x", "<row>")), "damaged: mismatched tag"),
    ],
)
def test_what_cannot_be_read(body, why, tmp_path):
    (tmp_path / "a.xlsx").write_bytes(body)
    with pytest.raises(LoadError, match=why):
        load([str(tmp_path / "a.xlsx")])


def test_a_small_file_cannot_become_endless_text():
    cells = '<row><c t="s"><v>0</v></c></row>' * 200
    body = xlsx(("x", cells), strings=f"<si><t>{'word ' * 200_000}</t></si>")
    with pytest.raises(ValueError, match="too much text"):
        isolated.convert("xlsx", body)


def test_a_sparse_sheet_does_not_grow_without_end(monkeypatch):
    monkeypatch.setattr("docsistent.formats.spreadsheet.MOST_CELLS", 8)
    assert read(xlsx(("x", row(1, "a") + row(2, "", "b"))))
    with pytest.raises(ValueError, match="too large"):
        read(xlsx(("x", row(1, "a") + row(2, "", "b") + row(3, "", "", "c"))))


def test_more_numbers_than_the_library_takes():
    rows = "".join(f'<row><c s="1"><v>{n}</v></c></row>' for n in range(1, 100_003))
    assert filled(read(xlsx(("x", rows))))[-1] == "10000200%"


def test_half_a_character():
    assert "a \ufffd \U0001f600" in read(xlsx(("x", row(1, "a _xD83D_ _xD83D__xDE00_")))).text


def test_found_in_folders_and_on_the_web(tmp_path):
    (tmp_path / "a.xlsx").write_bytes(xlsx(("x", row(1, "Limit", 5))))
    (tmp_path / "~$a.xlsx").write_bytes(b"open in Excel")
    assert [d.name for d in load([str(tmp_path)])] == ["a.xlsx"]
    kind = format_of_response("application/vnd.ms-excel.sheet.macroenabled.12", "download")
    assert kind is format_of("b.xlsm") is format_of_response("application/octet-stream", "b.XLSX")


def table(text, name="a.csv"):
    return read(text if isinstance(text, bytes) else text.encode(), name)


def test_tables_as_text_keep_their_lines():
    doc = table('Setting,Value,Note\nTimeout,30,"two\nlines, ""quoted"""\n\n\nSize,5\n')
    assert doc.lines == ["| Setting | Value | Note |", '| Timeout | 30 | two lines, "quoted" |', "", "| Size | 5 |"]
    assert place(doc, "Timeout | 30") == "a.csv:2" and place(doc, "Size | 5") == "a.csv:6"
    assert excerpt(doc, 4, 4, "5")[-2].startswith("> 6 |")


@pytest.mark.parametrize(
    "text, row",
    [
        ("Name;Price\nA;1,5\nB;2,5", "| A | 1,5 |"),
        ("1,5;2,5\n3,5;4,5", "| 3,5 | 4,5 |"),
        ("Title\n\nName,Price\nA,5\nB,6", "| A | 5 |"),
        ("Name\tPrice\nA, or a\t5", "| A, or a | 5 |"),
        ("Name|Price\nA|5", "| A | 5 |"),
        ("sep=;\nA,a;5", "| A,a | 5 |"),
        ("sep=\t\nA;a\t5", "| A;a | 5 |"),
        ("A,,5\nB,,6", "| A | 5 |"),
        ("A,x,5\nB,,6", "| B |  | 6 |"),
        ("Just one column\nof text", "of text"),
        ('Name, Note\nA, "one, two"', "| A | one, two |"),
        ("sep= \nA 5", "| A | 5 |"),
        ('Name,Note\nA,"' + "one; two\n" * 300 + '"\nB,5', "| B | 5 |"),
        ("\ufeffA,5", "| A | 5 |"),
        ("A,caf\u00e9".encode("cp1252"), "| A | caf\u00e9 |"),
        ("A\tcaf\u00e9\nB\t5".encode("utf-16"), "| A | caf\u00e9 |"),
        (f"A,{'x' * 200_000}", f"| A | {'x' * 200_000} |"),
    ],
)
def test_what_separates_the_cells(text, row):
    assert row in table(text).lines


def test_a_quote_that_never_closes_does_not_swallow_the_rest():
    doc = table('Pipe\tSize\n"half inch\t5\nB\t6\n', "a.tsv")
    assert doc.lines == ["| Pipe | Size |", '| "half inch | 5 |', "| B | 6 |"]


@pytest.mark.parametrize("body", [b"", b"\n\n", b",,\n,,", b"a\0b"])
def test_tables_without_text(body):
    with pytest.raises(ValueError):
        format_of("a.csv").read(body)


def test_large_tables_in_folders_are_data(tmp_path):
    (tmp_path / "small.csv").write_text("Limit,5\n")
    (tmp_path / "small.pdf").write_bytes(b"no PDF")
    (tmp_path / "large.tsv").write_text("Limit\t5\n" * 30_000)
    said, warnings = [], []
    assert [d.name for d in load([str(tmp_path)], log=said.append, warnings=warnings)] == ["small.csv"]
    assert "large.tsv left out" in " ".join(said)
    assert "small.pdf" in " ".join(warnings)  # a table is not its source, so it was tried
    assert load([str(tmp_path / "large.tsv")])


def test_tables_from_the_web():
    kind = format_of("a.csv")
    assert kind is format_of_response("text/csv", "/export")
    assert (
        kind is format_of_response("text/plain", "/a.csv") is format_of_response("application/vnd.ms-excel", "/a.csv")
    )
    assert format_of_response("text/html", "/a.csv") is format_of("a.html")


URN = "urn:oasis:names:tc:opendocument:xmlns:"
NAMES = ("office", "text", "table", "style")
ENCRYPTED = '<m:manifest xmlns:m="x"><m:encryption-data/></m:manifest>'


def ods(tables, **more):
    names = "".join(f' xmlns:{x}="{URN}{x}:1.0"' for x in NAMES)
    names += f' xmlns:draw="{URN}drawing:1.0" xmlns:xlink="http://www.w3.org/1999/xlink"'
    hidden = '<style:style style:name="h" style:family="table"><style:table-properties table:display="false"/>'
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(
            "content.xml",
            f"<office:document-content{names}><office:automatic-styles>{hidden}</style:style></office:automatic-styles>"
            f"<office:body><office:spreadsheet>{tables}</office:spreadsheet></office:body></office:document-content>",
        )
        for name, data in more.items():
            z.writestr(name, data)
    return out.getvalue()


def sheet(*rows, name="x", more=""):
    return f'<table:table table:name="{name}" {more}>{"".join(rows)}</table:table>'


def line(*cells, more=""):
    """Each cell is a text, or XML."""
    found = (x if x.startswith("<") else cell(f"<text:p>{x}</text:p>" if x else "") for x in cells)
    return f"<table:table-row {more}>{''.join(found)}</table:table-row>"


def cell(content="", **attributes):
    given = "".join(f' {k.replace("__", ":").replace("_", "-")}="{v}"' for k, v in attributes.items())
    return f"<table:table-cell{given}>{content}</table:table-cell>"


def test_calc_places_and_repeats():
    empty = line(cell(table__number_columns_repeated=1024), more='table:number-rows-repeated="5"')
    grouped = (
        f"<table:table-row-group><table:table-rows>{line('Size', '5 GB')}</table:table-rows></table:table-row-group>"
    )
    wide = line(
        "a", cell(table__number_columns_repeated=3), cell("<text:p>b</text:p>", table__number_columns_repeated=2)
    )
    last = line(cell(table__number_columns_repeated=1024), more='table:number-rows-repeated="1048000"')
    doc = read(ods(sheet(line("Name", "Value"), empty, grouped, wide, last) + sheet(name="Empty")), "a.ods")
    assert filled(doc) == ["# x", "| Name | Value |", "| Size | 5 GB |", "| a |  | b | b |"]
    assert place(doc, "Size | 5 GB") == 'a.ods, sheet "x", row 7'


def test_calc_cells():
    cells = [
        "<text:p>a<text:s/>b<text:line-break/>c <text:a>link</text:a></text:p><text:p>d</text:p>",
        "<office:annotation><text:p>comment</text:p></office:annotation><text:p>15 %</text:p>",
        "<text:p><text:ruby><text:ruby-base>base</text:ruby-base><text:ruby-text>aid</text:ruby-text></text:ruby></text:p>",
    ]
    values = [
        cell("<text:p/>", table__formula="of:=CSC([.A1])", office__value_type="float", office__value="2.5"),
        cell(office__value_type="percentage", office__value="0.15"),
        cell(office__value_type="currency", office__value="12", office__currency="EUR"),
        cell(office__value_type="date", office__date_value="2026-03-01"),
        cell(office__value_type="time", office__time_value="PT08H30M00S"),
        cell(office__value_type="boolean", office__boolean_value="true"),
        cell(table__formula="of:=[.B4]*2"),
        cell("<text:p/>", table__formula="of:=IF([.B4];1;&quot;&quot;)"),
        "end",
    ]
    doc = read(ods(sheet(line(*map(cell, cells)), line(*values))), "a.ods")
    assert filled(doc)[1:] == [
        "| a b c link d | 15 % | base |",
        "| 2.5 | 15% | 12 EUR | 2026-03-01 | 08:30:00 | TRUE | =[.B4]*2 | end |",
    ]


def test_calc_hidden_merged_and_linked():
    covered = "<table:covered-table-cell><text:p>not shown</text:p></table:covered-table-cell>"
    merged = cell("<text:p>Free</text:p>", table__number_rows_spanned=2)
    rows = line(merged, "5 users") + line(covered, "1 GB", more='table:visibility="collapse"')
    source = '<table:table-source xlink:href="b.ods"/>'
    linked = sheet(source, line("Linked"), name="L") + sheet(source, line("Copy"), name="'file:///b.ods'#S")
    doc = read(ods(sheet(rows, more='table:style-name="h"') + linked), "a.ods")
    assert filled(doc) == ["# x (hidden)", "| Free | 5 users |", "| Free | 1 GB |", "# L", "Linked"]


def test_calc_shapes_and_pictures():
    box = "<text:p>At most <text:span>5 users.</text:span></text:p>"
    box = f"<draw:frame><draw:text-box>{box}</draw:text-box></draw:frame>"
    image = (
        '<draw:frame><draw:image xlink:href="Pictures/a.svg"/><draw:image xlink:href="Pictures/a.png"/></draw:frame>'
    )
    chart = '<draw:frame><draw:object/><draw:image xlink:href="./ObjectReplacements/Object 1"/></draw:frame>'
    rows = f"<table:shapes>{box}</table:shapes>{line('a')}{line('', cell(image + chart + '<text:p>b</text:p>'))}"
    doc = read(ods(sheet(rows)), "a.ods")
    assert place(doc, "At most 5 users.") == 'a.ods, sheet "x", row 1'
    assert [(doc.place(doc.source_line(n)), x) for n, x in doc.images()] == [('a.ods, sheet "x", row 2', "a.svg")]


def test_calc_text_to_the_end_of_the_sheet():
    full = cell("<text:p>same</text:p>", table__number_columns_repeated=16384)
    doc = read(ods(sheet(line("a"), line(full, more='table:number-rows-repeated="3"'), line("end"))), "a.ods")
    assert place(doc, "end") == 'a.ods, sheet "x", row 5'
    rows = line("same", more='table:number-rows-repeated="1048000"') + line("end")
    doc = read(ods(sheet(rows)), "a.ods")
    assert place(doc, "end") == 'a.ods, sheet "x", row 1048001' and len(doc.lines) < 1010


@pytest.mark.parametrize(
    "body, why",
    [
        (ods("", **{"META-INF/manifest.xml": ENCRYPTED}), "password"),
        (ods(""), "no sheets"),
        (ods(sheet()), "no text"),
        (ods("<table:table>"), "damaged"),
        (xlsx(("x", row(1, "a"))), "not an OpenDocument"),
        (ods(sheet(line(*["a"] * 5000, more='table:number-rows-repeated="1000"'))), "too many cells"),
    ],
)
def test_calc_files_that_cannot_be_read(body, why):
    with pytest.raises(ValueError, match=why):
        format_of("a.ods").read(body)


def test_calc_repeats_that_make_no_sense():
    rows = [
        line("a"),
        line("b", more='table:number-rows-repeated="-5"'),
        line("c", more='table:number-rows-repeated="x"'),
    ]
    assert filled(read(ods(sheet(*rows)), "a.ods")) == ["# x", "a", "b", "c"]


def test_a_sheet_that_is_too_large():
    with pytest.raises(ValueError, match="it is too large"):
        format_of("a.ods").read(ods(sheet(line("a") * 700_000)))


def test_calc_from_the_web():
    assert format_of_response("application/vnd.oasis.opendocument.spreadsheet", "/x") is format_of("a.ods")
