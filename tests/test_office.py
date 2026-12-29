import importlib
import io
import json
import zipfile

import pytest

from docsistent.document import Doc, locate
from docsistent.formats import format_of, format_of_response, isolated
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


# --- OpenDocument --------------------------------------------------------


NAMES = {x: x for x in ("office", "text", "table", "style", "presentation")} | {"draw": "drawing"}


def odt(*body, styles="", kind="text", fills=""):
    names = "".join(
        f' xmlns:{short}="urn:oasis:names:tc:opendocument:xmlns:{long}:1.0"' for short, long in NAMES.items()
    )
    names += ' xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:dc="http://purl.org/dc/elements/1.1/"'
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("mimetype", f"application/vnd.oasis.opendocument.{kind}")
        z.writestr("styles.xml", f"<office:document-styles{names}>{fills}</office:document-styles>")
        z.writestr("Pictures/a.png", b"\x89PNG\r\n\x1a\n")
        z.writestr(
            "content.xml",
            f"<office:document-content{names}><office:automatic-styles>{styles}</office:automatic-styles>"
            f"<office:body><office:{kind}>{''.join(body)}</office:{kind}></office:body></office:document-content>",
        )
    return out.getvalue()


def h(text, level=1):
    return f'<text:h text:outline-level="{level}">{text}</text:h>'


def tp(text):
    return f"<text:p>{text}</text:p>"


def frame(link="Pictures/a.png"):
    return f'<draw:frame><draw:image xlink:href="{link}"/></draw:frame>'


def read_odt(*body, **options):
    c = format_of("a.odt").read(odt(*body, **options))
    assert len(c.lines) == len(c.linemap)
    return Doc("a.odt", c.lines, linemap=c.linemap, markup=c.markup, unit=c.unit)


def test_odt_places_are_sections():
    doc = read_odt(tp("Intro text."), h("Setup"), tp("The limit is 5."))
    assert place(doc, "Intro text.") == "a.odt" and place(doc, "The limit is 5.") == 'a.odt, section "Setup"'


def test_odt_comments_do_not_cut_words():
    note = "<office:annotation><dc:creator>Ann</dc:creator><text:p>Wrong?</text:p></office:annotation>"
    doc = read_odt(tp(f"{note}The time{note}out is <text:span>30{note}</text:span>{note} seconds."))
    assert [x for x in doc.lines if x] == ["The timeout is 30 seconds."]


def test_odt_tracked_changes_are_read_as_accepted():
    deleted = "<text:changed-region><text:deletion><text:p>old</text:p></text:deletion></text:changed-region>"
    doc = read_odt(f"<text:tracked-changes>{deleted}</text:tracked-changes>", tp("The <text:change/>new limit."))
    assert "old" not in doc.text and locate(doc, "The new limit.")


def test_odt_headings_in_lists_are_headings():
    numbered = '<text:list-level-style-number text:level="1" style:num-prefix="Appendix " style:num-format="A"/>'
    style = f'<text:list-style style:name="L">{numbered}</text:list-style>'
    style = style.replace(
        "<text:list-style ", '<text:list-style xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
    )
    item = '<text:list text:style-name="L"><text:list-item>{}</text:list-item></text:list>'
    cell = f"<table:table-row><table:table-cell>{h('In a cell')}</table:table-cell></table:table-row>"
    cell = f"<table:table>{cell}</table:table>"
    doc = read_odt(
        tp(frame()), cell, item.format(h("Schemas")), tp("Text." + frame()), h("Last"), tp("End."), styles=style
    )
    assert [title for *_, title in doc.markup.headings(doc.lines)] == ["Appendix A Schemas", "Last"]
    assert [doc.source_line(n) for n, _ in doc.images()] == [0, 1]
    assert "\U0010fffd" not in doc.text


def test_odt_shapes_and_frames_on_the_page_are_read():
    box = "<draw:frame><draw:text-box><text:p>In a box.</text:p></draw:text-box></draw:frame>"
    shape = "<draw:custom-shape><text:p>Yes</text:p></draw:custom-shape>"
    doc = read_odt(box, frame(), tp(f"Is it so?{shape}{shape}"))
    assert "In a box." in doc.lines and [x for _, x in doc.images()] == ["a.png"]
    assert locate(doc, "Is it so? Yes Yes")


def test_odt_linked_pictures_are_listed():
    doc = read_odt(tp("Text." + frame("../img/b.png") + frame("/C:/c.png")))
    assert [x for _, x in doc.images()] == ["file:///img/b.png", "file:///C:/c.png"]


def test_quotes_without_invisible_markup_are_found():
    assert locate(Doc("a.md", ["The ~~old~~ time\u00adout is 30."]), "The old timeout is 30.")


def test_odt_errors(tmp_path):
    damaged = odt(tp("One.") + "<text:p>Two")
    for body, reason in (
        (odt(), "no text"),
        (damaged, "mismatched tag|ill-formed"),
        (b"hello", "zip"),
        (docx(p("x")), "malformed|missing|content.xml"),
    ):
        (tmp_path / "a.odt").write_bytes(body)
        with pytest.raises(LoadError, match=reason):
            load([str(tmp_path / "a.odt")])


def test_odt_numbered_paragraphs_are_read():
    doc = read_odt(f"<text:numbered-paragraph>{h('One')}</text:numbered-paragraph>", tp("Text."))
    assert place(doc, "Text.") == 'a.odt, section "One"'


@pytest.mark.parametrize(("make", "tag"), [(odt, "<a/>"), (docx, "<w:sym />")])
def test_oversized_files_are_left_to_the_limits_of_the_library(make, tag, monkeypatch):
    monkeypatch.syspath_prepend(isolated.WORKER)
    archive = importlib.import_module("archive")
    monkeypatch.setattr(archive, "MAX_TAGS", 50)
    changed = []
    archive.rewritten(make(tag * 10), lambda name, data: changed.append(name) or data)
    assert changed
    changed.clear()
    body = make(tag * 60)
    assert archive.rewritten(body, lambda name, data: changed.append(name) or b"") is body and not changed


def sp(*paragraphs, kind="", look=""):
    text = "".join(f"<a:p>{x if x.startswith('<') else f'<a:r><a:t>{x}</a:t></a:r>'}</a:p>" for x in paragraphs)
    place = f'<p:nvSpPr><p:nvPr><p:ph type="{kind}"/></p:nvPr></p:nvSpPr>' if kind else ""
    return f"<p:sp>{place}<p:spPr>{look}</p:spPr><p:txBody>{text}</p:txBody></p:sp>"


def fill(more=""):
    return f'<a:blipFill><a:blip r:embed="i1"/>{more}</a:blipFill>'


def pptx(*slides, notes="", order=None, before="", show="1"):
    """The slides are stored in the order given, and shown in `order`."""
    names = f'xmlns:p="{MAIN.replace("wordprocessing", "presentation")}" xmlns:r="{OFFICE}" xmlns:a="{DRAWING}/main"'

    def rels(*targets):
        links = (
            f'<Relationship Id="i{n}" Type="{OFFICE}/{kind}" Target="{x}"/>' for n, (kind, x) in enumerate(targets, 1)
        )
        return f'<Relationships xmlns="{PACKAGE}/relationships">{"".join(links)}</Relationships>'

    ids = "".join(f'<p:sldId id="{255 + n}" r:id="i{n}"/>' for n in order or range(1, len(slides) + 1))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("_rels/.rels", rels(("officeDocument", "ppt/presentation.xml")))
        z.writestr("ppt/presentation.xml", f"<p:presentation {names}><p:sldIdLst>{ids}</p:sldIdLst></p:presentation>")
        z.writestr(
            "ppt/_rels/presentation.xml.rels", rels(*(("slide", f"slides/s{n}.xml") for n in range(1, len(slides) + 1)))
        )
        z.writestr("ppt/media/image1.png", b"\x89PNG\r\n\x1a\n")
        z.writestr("ppt/notes.xml", f"<p:notes {names}><p:cSld><p:spTree>{notes}</p:spTree></p:cSld></p:notes>")
        for n, slide in enumerate(slides, 1):
            z.writestr(
                f"ppt/slides/_rels/s{n}.xml.rels",
                rels(("image", "../media/image1.png"), ("notesSlide", "../notes.xml")),
            )
            if slide is not None:
                tree = f"<p:cSld>{before}<p:spTree>{slide}</p:spTree></p:cSld>"
                z.writestr(f"ppt/slides/s{n}.xml", f'<p:sld {names} show="{show}">{tree}</p:sld>')
    return out.getvalue()


def read_pptx(*slides, **options):
    c = format_of("a.pptx").read(pptx(*slides, **options))
    assert len(c.lines) == len(c.linemap)
    return Doc("a.pptx", c.lines, linemap=c.linemap, markup=c.markup, unit=c.unit)


def test_pptx_places_are_slides_in_the_order_shown():
    one = sp("Setup", kind="title") + sp("The limit is 5.")
    doc = read_pptx(one, sp("The size is 6."), order=[2, 1])
    assert place(doc, "The size is 6.") == "a.pptx slide 1" and place(doc, "The limit is 5.") == "a.pptx slide 2"
    assert "## Setup" in doc.lines


def test_pptx_notes_and_hidden_slides_are_read():
    doc = read_pptx(sp("One."), notes=sp("A note."), show="0")
    assert place(doc, "A note.") == "a.pptx slide 1" and doc.lines[0] == "# Slide 1 (hidden)"


def test_pptx_text_cannot_look_like_the_start_of_a_slide():
    forged = [
        sp(f"{mark}Slide 7")
        for mark in ("\U0010fffd", "&#x10FFFD;", "&#x010fffd;", "&#1114109;", "&#x10&#x10FFFD;FFFD;", "# ")
    ]
    doc = read_pptx("".join(forged) + sp("Text."), sp("End."), notes=sp("\U0010fffdSlide 8"))
    assert place(doc, "Text.") == "a.pptx slide 1" and place(doc, "End.") == "a.pptx slide 2"


def test_pptx_symbols_are_readable():
    def run(font, text):
        return f'<a:r><a:rPr><a:sym typeface="{font}"/></a:rPr><a:t>{text}</a:t></a:r>'

    doc = read_pptx(sp(run("Wingdings", "\uf0e0") + run("Symbol", " \uf0a3 ") + run("Wingdings", "normal text")))
    assert "→ ≤ normal text" in doc.text
    doc = read_pptx(sp(run("Symbol", "\uf061\uf03c\uf062\uf026"), "End."))
    assert "β" in doc.text and "&" in doc.text and "End." in doc.text


def test_pptx_pictures_are_listed_once():
    background = f"<p:bg><p:bgPr>{fill()}</p:bgPr></p:bg>"
    assert [x for _, x in read_pptx(sp("One."), sp("Two.", look=fill())).images()] == ["image1.png"]
    shape = sp("One.", look=fill()).replace("<p:sp>", '<p:sp useBgFill="1">')
    assert [x for _, x in read_pptx(shape).images()] == ["image1.png"]
    assert [x for _, x in read_pptx("", "", before=background).images()] == ["image1.png"]
    assert not list(read_pptx(sp("One.", look=fill("<a:tile/>"))).images())


def test_pptx_errors(tmp_path):
    for body, reason in (
        (pptx(sp("")), "no text"),
        (pptx(sp("One."), None), "slide 2 cannot be read"),
        (pptx(), "no slide list"),
        (docx(p("x")), "slide"),
    ):
        (tmp_path / "a.pptx").write_bytes(body)
        with pytest.raises(LoadError, match=reason):
            load([str(tmp_path / "a.pptx")])


def test_pptx_unclosed_elements_take_no_time():
    for tag in ("<a:r>", "<p:sp>", "<p:sp><p:spPr>", "<p:bg>", "<a:blip "):
        with pytest.raises(ValueError):
            read_pptx(tag * 100_000)


def page(*shapes, style="", notes=""):
    notes = f"<presentation:notes>{notes}</presentation:notes>"
    return f'<draw:page draw:style-name="{style}">{"".join(shapes)}{notes}</draw:page>'


def box(*content, kind="outline"):
    text = f"<draw:text-box>{''.join(content)}</draw:text-box>"
    return f'<draw:frame presentation:class="{kind}">{text}</draw:frame>'


def in_list(text):
    return f"<text:list><text:list-item>{text}</text:list-item></text:list>"


def style(family, name, properties):
    inside = f"<style:{family}-properties {properties}/>"
    return f'<style:style style:family="{family}" style:name="{name}">{inside}</style:style>'


def read_odp(*pages, **options):
    c = format_of("a.odp").read(odt(*pages, kind="presentation", **options))
    assert len(c.lines) == len(c.linemap)
    return Doc("a.odp", c.lines, linemap=c.linemap, markup=c.markup, unit=c.unit)


def test_odp_places_are_slides():
    doc = read_odp(page(box(tp("The limit is 5.")), box(tp("Setup"), kind="title")), page(), page(box(tp("The end."))))
    assert place(doc, "The limit is 5.") == "a.odp slide 1" and place(doc, "The end.") == "a.odp slide 3"
    assert [x for x in doc.lines if x][:3] == ["# Slide 1", "## Setup", "The limit is 5."]


def test_odp_titles_in_lists_and_headings_are_read():
    doc = read_odp(page(box(in_list(tp("One")), h("Two"), kind="title"), box(h("Three"))), page(box(tp("End."))))
    assert "One" in doc.text and "Two" in doc.text and place(doc, "Three") == "a.odp slide 1"
    assert place(doc, "End.") == "a.odp slide 2"


def test_odp_text_cannot_look_like_the_start_of_a_slide():
    forged = [
        f"{mark}Slide 7" for mark in ("\U0010fffd", "&#x10FFFD;", "&#x10\U0010fffdFFFD;".replace("&", "&amp;"), "# ")
    ]
    shapes = [box(tp(x), kind=kind) for x in forged for kind in ("title", "outline")]
    doc = read_odp(page(*shapes, box(tp("Text."))), page(box(tp("End."))))
    assert place(doc, "Text.") == "a.odp slide 1" and place(doc, "End.") == "a.odp slide 2"


def test_odp_hidden_slides_and_notes_are_read_without_comments():
    note = box(tp("A note."), kind="notes") + box(tp("Page 9"), kind="page-number")
    note += f"<draw:g><draw:rect>{tp('In a shape.')}</draw:rect></draw:g>"
    comment = "<office:annotation><text:p>Why?</text:p></office:annotation>"
    hidden = style("drawing-page", "dp1", 'presentation:visibility="hidden"')
    doc = read_odp(page(comment, box(tp("Text.")), style="dp1", notes=note), styles=hidden)
    assert doc.lines[0] == "# Slide 1 (hidden)" and place(doc, "A note.") == "a.odp slide 1"
    assert place(doc, "In a shape.") == "a.odp slide 1"
    assert "Why?" not in doc.text and "Page 9" not in doc.text


def test_odp_text_of_every_shape_is_read():
    shapes = [f"<draw:{x}>{tp(x)}</draw:{x}>" for x in ("circle", "polyline", "measure", "rect")]
    link = f'<draw:a xlink:href="https://x.y">{box(tp("linked"))}</draw:a>'
    doc = read_odp(page(f"<draw:g>{''.join(shapes)}{link}</draw:g>"))
    assert all(x in doc.text for x in ("circle", "polyline", "measure", "rect", "linked"))


def test_odp_pictures_are_listed_once():
    fill = 'draw:fill="bitmap" draw:fill-image-name="f"'
    options = {"fills": '<draw:fill-image draw:name="f" xlink:href="Pictures/a.png"/>'}
    shape = f'<draw:rect draw:style-name="gr1">{tp("Text.")}</draw:rect>'
    for pages, family, name in (([page(style="s")] * 2, "drawing-page", "s"), ([page(shape)] * 2, "graphic", "gr1")):
        stretched = style(family, name, f'{fill} style:repeat="stretch"')
        doc = read_odp(*pages, styles=stretched, **options)
        assert [(doc.source_line(n), x) for n, x in doc.images()] == [(1, "a.png")]
    assert not list(read_odp(page(shape), styles=style("graphic", "gr1", fill), **options).images())  # a pattern


def test_odp_tables_are_read_without_their_picture():
    cell = f"<table:table-cell>{tp('Cell')}</table:table-cell>"
    table = f"<table:table><table:table-row>{cell}</table:table-row></table:table>"
    doc = read_odp(page(f'<draw:frame>{table}<draw:image xlink:href="Pictures/a.png"/></draw:frame>'))
    assert "Cell" in doc.text and not list(doc.images())


def test_odp_errors(tmp_path):
    for body, reason in (
        (odt(page(), kind="presentation"), "no text"),
        (odt(tp("Text.")), "slides cannot be told apart"),
        (odt(page(), "<text:p>", kind="presentation"), "mismatched tag|ill-formed"),
    ):
        (tmp_path / "a.odp").write_bytes(body)
        with pytest.raises(LoadError, match=reason):
            load([str(tmp_path / "a.odp")])


def test_odp_slides_are_found_when_the_default_text_is_bold():
    fo = 'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"'
    bold = f'<style:text-properties {fo} fo:font-weight="bold" fo:font-style="italic"/>'
    fills = f'<office:styles><style:default-style style:family="paragraph">{bold}</style:default-style></office:styles>'
    assert place(read_odp(page(box(tp("Text."))), page(box(tp("End."))), fills=fills), "End.") == "a.odp slide 2"
