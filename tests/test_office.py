import io
import json
import zipfile

import pytest

from docsistent.document import Doc, locate
from docsistent.formats import format_of, format_of_response
from docsistent.load import LoadError, load
from docsistent.pipeline import Evidence, Finding, Result
from docsistent.report import FORMATS

OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006"
MAIN = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
DRAWING = "http://schemas.openxmlformats.org/drawingml/2006"
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def p(text, level=None):
    outline = "" if level is None else f'<w:outlineLvl w:val="{level}"/>'
    return f'<w:p><w:pPr>{outline}</w:pPr><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def picture(alt=""):
    return (
        f'<w:p><w:r><w:drawing><wp:inline><wp:docPr id="1" name="x" descr="{alt}"/><a:graphic><a:graphicData '
        f'uri="{DRAWING}/picture"><pic:pic><pic:blipFill><a:blip r:embed="i1"/></pic:blipFill></pic:pic>'
        "</a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>"
    )


def docx(*body, image="media/image1.png", doctype=""):
    def rels(kind, target):
        return (
            f'<Relationships xmlns="{PACKAGE}/relationships">'
            f'<Relationship Id="i1" Type="{OFFICE}/{kind}" Target="{target}"/></Relationships>'
        )

    names = f'xmlns:w="{MAIN}" xmlns:r="{OFFICE}" xmlns:a="{DRAWING}/main" xmlns:pic="{DRAWING}/picture"'
    names += f' xmlns:wp="{DRAWING}/wordprocessingDrawing"'
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(
            "[Content_Types].xml",
            f'<Types xmlns="{PACKAGE}/content-types"><Default Extension="png" ContentType="image/png"/>'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            f'<Override PartName="/word/document.xml" ContentType="{DOCX_TYPE}.main+xml"/></Types>',
        )
        z.writestr("_rels/.rels", rels("officeDocument", "word/document.xml"))
        z.writestr("word/_rels/document.xml.rels", rels("image", image))
        z.writestr(f"word/{image}", b"\x89PNG\r\n\x1a\n")
        z.writestr("word/document.xml", f"{doctype}<w:document {names}><w:body>{''.join(body)}</w:body></w:document>")
    return out.getvalue()


def read(*body, **options):
    c = format_of("a.docx").read(docx(*body, **options))
    assert len(c.lines) == len(c.linemap) and not any("\n" in x for x in c.lines)
    return Doc("a.docx", c.lines, linemap=c.linemap, markup=c.markup, unit=c.unit)


def place(doc, quote):
    return doc.place(doc.source_line(locate(doc, quote)[0]))


def test_places_are_sections():
    doc = read(p("Intro text."), p("Setup", 0), p("The limit is 5."), p("Use of `x`", 1), p("The size is 6."))
    assert place(doc, "Intro text.") == "a.docx"
    assert place(doc, "The limit is 5.") == 'a.docx, section "Setup"'
    assert place(doc, "The size is 6.") == 'a.docx, section "Use of x"'
    assert len(place(read(p("word " * 60, 0), p("Text.")), "Text.")) < 110


def test_quotes_with_special_characters_are_found():
    text = "Set snake_case to *5* or [x] in C:\\dir, # not `6` | 7 &lt;b&gt;"
    assert locate(read(p(text)), text.replace("&lt;", "<").replace("&gt;", ">"))


def test_tracked_changes_are_read_as_accepted():
    run = "<w:r><w:{0}>{1}</w:{0}></w:r>"
    doc = read(
        f"<w:p>{run.format('t', 'The limit is')}<w:del>{run.format('delText', ' 5')}</w:del>"
        f"<w:ins>{run.format('t', ' 6')}</w:ins></w:p>"
    )
    assert doc.text.strip() == "The limit is 6"


def test_pictures_are_listed_in_their_section():
    doc = read(picture("A cat"), p("One", 0), p("Text."), picture(), p("Two", 0), p("End."))
    assert [(doc.source_line(n), x) for n, x in doc.images()] == [(0, "image1.png"), (1, "image1.png")]
    assert "A cat" in doc.text and place(doc, "End.") == 'a.docx, section "Two"'


def test_headings_that_markdown_does_not_show_lose_no_picture():
    cell = f"<w:tbl><w:tr><w:tc>{p('In a cell', 0)}{picture()}</w:tc></w:tr></w:tbl>"
    only_picture = picture().replace("<w:p>", '<w:p><w:pPr><w:outlineLvl w:val="0"/></w:pPr>')
    doc = read(p("One", 0), cell, p("", 0), p("Two", 0), only_picture, p("Three", 0), picture())
    assert [doc.source_line(n) for n, _ in doc.images()] == [1, 2, 3]


def test_inserted_symbols_are_read():
    def symbol(font, code):
        return f'<w:p><w:r><w:t>x </w:t><w:sym w:font="{font}" w:char="{code}"/><w:t> 5</w:t></w:r></w:p>'

    symbols = [
        ("Symbol", "F0A3"),
        ("Symbol", "00B3"),
        ("Wingdings", "F0FC"),
        ("Arial", "2264"),
        ("Symbol", "2264"),
        ("Webdings", "F061"),
    ]
    lines = [x for x in read(*(symbol(*x) for x in symbols)).lines if x]
    assert lines == ["x ≤ 5", "x ≥ 5", "x ✓ 5", "x ≤ 5", "x ≤ 5", "x \ufffd 5"]


def test_picture_names_cannot_break_the_text():
    doc = read(p("One", 0), picture(), image="media/a b)&#10;# Two.png")
    assert [title for *_, title in doc.markup.headings(doc.lines)] == ["One"]


def test_entities_are_not_expanded():
    secret = '<!DOCTYPE d [<!ENTITY x SYSTEM "file:///etc/passwd"><!ENTITY y "expanded">]>'
    doc = read(p("a &x; &y; b"), doctype=secret)
    assert "root:" not in doc.text and "expanded" not in doc.text


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (docx(), "no text"),
        (b"hello", "zip"),
        (docx(p("x"))[:300], "zip"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(4096), "OLE"),
    ],
)
def test_unreadable_files_say_why(tmp_path, body, reason):
    (tmp_path / "a.docx").write_bytes(body)
    with pytest.raises(LoadError, match=reason):
        load([str(tmp_path / "a.docx")])


def test_open_documents_do_not_disturb(tmp_path):
    (tmp_path / "guide.docx").write_bytes(docx(p("Hello.")))
    (tmp_path / "~$guide.docx").write_bytes(b"owner")
    (tmp_path / "guide.pdf").write_bytes(b"its export")
    warnings = []
    assert [d.name for d in load([str(tmp_path)], warnings=warnings)] == ["guide.docx"]
    assert not warnings


def test_documents_from_the_web():
    assert format_of_response(DOCX_TYPE, "/download") is format_of("a.docx")
    assert format_of_response("application/octet-stream", "/a.docx") is format_of("a.docx")


def test_reports_show_sections():
    doc = read(p("Setup", 0), p("The limit is 5."))
    evidence = [Evidence("a.docx", 1, 1, "limit is 5"), Evidence("b.md", 3, 3, "limit is 6")]
    r = Result(
        [doc, Doc("b.md", ["", "", "The limit is 6."])], findings=[Finding(evidence, {"reader"}, "", verdict="gap")]
    )
    for fmt in ("text", "md"):
        assert 'a.docx, section "Setup"' in FORMATS[fmt](r)
    assert json.loads(FORMATS["json"](r))["units"] == {"a.docx": "section"}
    found = json.loads(FORMATS["sarif"](r))["runs"][0]["results"][0]
    assert found["message"]["text"].startswith('a.docx, section "Setup": ')
