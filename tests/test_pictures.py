"""Pictures: finding them in documents, reading them and checking what they say. No model is asked."""

import base64
import importlib
import io
import json
import random
import struct
import zipfile
import zlib
from dataclasses import replace

import pytest
from test_office import docx, p, picture
from test_pdf import SCAN, pdf, text
from test_pipeline import Fake

from docsistent import pictures as X
from docsistent import prompts as P
from docsistent.baseline import Baseline
from docsistent.document import Doc
from docsistent.formats import format_of
from docsistent.formats.isolated import WORKER
from docsistent.llm import LLMError
from docsistent.load import load
from docsistent.pipeline import Checker, TooLarge
from docsistent.report import FORMATS

# Axes, a curve and some marks, about 200 by 150 points.
CHART = "100 400 m 100 550 l S 100 400 m 300 400 l S 100 400 m 150 500 250 420 300 540 c S 150 395 m 150 405 l S "
CHART += "200 395 m 200 405 l S 250 395 m 250 405 l S "


def image(width=200, height=100, shade=0):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = (b"\0" + bytes([shade]) * width) * height
    head = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def pic(**kw):
    return X.Picture(**({"doc": "a.pdf", "part": 1, "name": "x", "data": image()} | kw))


# --- finding -------------------------------------------------------------


def test_a_chart_drawn_on_a_pdf_page_is_found_with_its_caption_and_place():
    page = text("The pressure is 60 bar.", top=600) + CHART + text("0", top=385) + text("Figure 1: Pressure", top=360)
    (x,) = format_of("a.pdf").pictures(pdf(text("First page."), page))
    assert (x["part"], x["caption"]) == (2, "Figure 1: Pressure")
    assert "The pressure is 60 bar." in x["around"]
    left, top, right, bottom = x["box"]
    assert 0.1 < left < 0.17 and 0.47 < right < 0.55 and 0.28 < top < 0.32 and 0.48 < bottom < 0.53


def test_text_tables_and_rules_are_not_figures():
    rows = " ".join(f"72 {y} m 500 {y} l S" for y in range(500, 621, 20))
    table = rows + " 72 500 m 72 620 l S 500 500 m 500 620 l S "
    cells = "".join(
        text(f"Setting {n} of the program has the value {n} by default", top=606 - 20 * n) for n in range(6)
    )
    assert (
        format_of("a.pdf").pictures(pdf(text("Only text."), text("Title") + "72 690 m 500 690 l S", table + cells))
        == []
    )


def test_images_of_a_word_file_keep_their_paragraph():
    body = docx(p("Setup", 0), p("The limit is 5."), picture("A chart"), p("Figure 2: Limits"), p("Then restart."))
    (x,) = format_of("a.docx").pictures(body)
    assert (x["part"], x["name"], x["caption"], x["alt"]) == (1, "image1.png", "Figure 2: Limits", "A chart")
    assert x["around"] == ["Setup", "The limit is 5.", "Then restart."]


def test_formats_that_cannot_give_pictures_say_so():
    assert format_of("a.md").pictures(b"![](x.png)") is None


@pytest.mark.parametrize(
    "data, media, size",
    [
        (image(30, 20), "image/png", (30, 20)),
        (b"GIF89a" + struct.pack("<HH", 7, 9) + b"\0" * 9, "image/gif", (7, 9)),
        (b"\xff\xd8\xff\xe0\0\x04ab\xff\xc0\0\x11\x08\0\x09\0\x07" + b"\0" * 20, "image/jpeg", (7, 9)),
        (b"\x01\0\0\0EMF", "", (0, 0)),
        (b"", "", (0, 0)),
    ],
)
def test_kinds_of_files(data, media, size):
    assert X.kind_of(data) == (media, size)


def test_what_is_left_out_has_a_reason(tmp_path, monkeypatch):
    given = [("icon", image(20, 20)), ("vector", b"EMF"), ("good", image(shade=9))]
    given += [("logo", image())] * 3

    def found(self, body):
        return [
            {"part": n, "name": name, "data": __import__("base64").b64encode(data).decode()}
            | {"box": None, "caption": "", "around": [], "alt": ""}
            for n, (name, data) in enumerate(given)
        ]

    monkeypatch.setattr(type(format_of("a.pdf")), "pictures", found)
    (tmp_path / "a.pdf").write_bytes(b"x")
    found, able = X.find([Doc("a.pdf", ["x"], path=tmp_path / "a.pdf"), Doc("b.md", ["x"])])
    why = {x.name: x.why_not for x in found}
    assert able == ["a.pdf"] and why["good"] == "" and "small" in why["icon"] and "cannot read" in why["vector"]
    assert "logo" in why["logo"] and [x.name for x in X.distinct(found)] == ["good"]


# --- placing -------------------------------------------------------------


def test_statements_are_put_after_the_caption():
    doc = Doc("a.pdf", ["one", "Figure 1: Speed", "two", "three"], linemap=[1, 1, 1, 2], unit="page")
    new, origin = X.placed(doc, [pic(caption="Figure 1: Speed", statements=["It is 5.", "It is red."])])
    assert new.lines[2:7] == [
        "",
        '[In the picture "Figure 1: Speed"] It is 5.',
        '[In the picture "Figure 1: Speed"] It is red.',
        "",
        "two",
    ]
    assert new.linemap == [1] * 7 + [2] and sorted(origin) == [4, 5]
    late, _ = X.placed(doc, [pic(caption="Not there", statements=["It is 5."])])
    assert late.lines.index("three") > late.lines.index('[In the picture "Not there"] It is 5.')


# --- the whole check -----------------------------------------------------


class Eyes:
    """Finds that the picture and the text differ, and answers as told in the second look."""

    def __init__(
        self, second=("shows", "contradicts"), statements=("At 3000 rpm the pressure is 40 bar.",), fail=False
    ):
        self.second, self.statements, self.fail, self.asked = second, list(statements), fail, []

    def ask(self, system, prompt, schema, effort="medium", stage="", model=None, images=None):
        self.asked.append((system, prompt, model, images))
        if system == P.PICTURE:
            if self.fail:
                raise LLMError("boom")
            return {"readable": bool(self.statements), "statements": self.statements}
        if system == P.LOOK:
            return {"answers": [{"statement": n, "picture": x} for n, x in enumerate(self.second, 1)]}
        if system.startswith(P.READ):
            quotes = [("At 3000 rpm the pressure is 40 bar.", 1), ("The pressure is 60 bar at 3000 rpm.", 1)]
            evidence = [{"document": "a.docx", "line": n, "quote": q} for q, n in quotes]
            return {"findings": [{"evidence": evidence, "explanation": "differ"}] if self.statements else []}
        if system.startswith(P.JUDGE):
            told = {"title": "Pressure", "explanation": "They differ.", "suggestion": "Check."}
            return {"verdict": "contradiction", "severity": "medium", **told}
        return {"variables": [], "rules": []}


@pytest.fixture
def check(tmp_path, monkeypatch):
    body = docx(p("Test", 0), p("The pressure is 60 bar at 3000 rpm."), picture(), p("Figure 1: Pressure"))
    monkeypatch.setattr(X, "kind_of", lambda data: ("image/png", (300, 200)))
    (tmp_path / "a.docx").write_bytes(body)

    def go(eyes, max_images=9, readers=(None, "other"), **kw):
        docs = load([str(tmp_path / "a.docx")])
        docs[0].name = "a.docx"
        return Checker(eyes, readers=readers, max_images=max_images, **kw).run(docs)

    return go


def test_a_contradiction_with_a_picture_is_confirmed_by_a_second_look(check):
    eyes = Eyes()
    res = check(eyes)
    (f,) = res.findings
    assert f.seen == "confirmed" and f.evidence[0].picture == "Figure 1: Pressure" and not f.evidence[1].picture
    assert res.images == [] and len(res.pictures) == 1
    look = next(x for x in eyes.asked if x[0] == P.LOOK)
    assert look[2] == "other" and look[3] and "picture" not in look[1] and "differ" not in look[1]
    assert any(x[0] == P.READ + P.WITH_PICTURES for x in eyes.asked)
    for fmt in ("text", "md"):
        out = FORMATS[fmt](res)
        assert "picture: Figure 1: Pressure" in out and "agrees with what was read" in out
        assert "1 picture compared with the text" in out
    evidence = json.loads(FORMATS["json"](res))["findings"][0]["evidence"]
    assert evidence[0]["picture"] == "Figure 1: Pressure" and "picture" not in evidence[1]


def test_the_report_tells_if_the_same_model_looked_twice(check):
    two, one = check(Eyes()), check(Eyes(), readers=(None,))
    assert "same model" not in FORMATS["text"](two) and "same_model" not in FORMATS["json"](two)
    assert "by the same model agrees" in FORMATS["text"](one) and '"same_model": true' in FORMATS["json"](one)


@pytest.mark.parametrize("second", [("unclear", "contradicts"), ("shows", "unclear"), ()])
def test_what_the_second_look_does_not_settle_stays_potential(check, second):
    res = check(Eyes(second))
    assert [f.seen for f in res.findings] == ["potential"]
    assert "check the picture yourself" in FORMATS["text"](res) and "👀" in FORMATS["text"](res)


def test_no_contradiction_is_reported_if_the_picture_shows_both(check):
    res = check(Eyes(("shows", "shows")))
    assert res.findings == [] and "shows all of this" in res.dismissed[0].explanation


def test_what_was_read_of_a_partly_readable_picture_is_used_and_disclosed(check, monkeypatch):
    eyes = Eyes()
    ask = eyes.ask
    monkeypatch.setattr(eyes, "ask", lambda *a, **k: ask(*a, **k) | ({"readable": False} if a[0] == P.PICTURE else {}))
    res = check(eyes)
    assert len(res.findings) == 1 and len(res.pictures) == 1 and "only a part" in res.images[0][2]


def test_a_misread_picture_does_not_become_a_finding(check):
    res = check(Eyes(("contradicts", "shows")))
    assert res.findings == [] and "did not agree" in res.dismissed[0].explanation


def test_pictures_that_could_not_be_read_stay_listed(check):
    res = check(Eyes(statements=()))
    assert (
        res.pictures == [] and "could not read it" in res.images[0][2] and "1 image not checked" in FORMATS["text"](res)
    )
    failed = check(Eyes(fail=True, statements=()))
    assert "the call failed" in failed.images[0][2] and failed.warnings


def test_pictures_are_only_read_when_asked_and_up_to_a_limit(check):
    eyes = Eyes(statements=())
    res = check(eyes, max_images=0)
    assert len(res.images) == 1 and all(x[0] != P.PICTURE for x in eyes.asked)
    assert all(x[0] != P.READ + P.WITH_PICTURES for x in eyes.asked)


def test_too_many_pictures_are_refused(check, monkeypatch):
    monkeypatch.setattr(X, "distinct", lambda found: found * 3)
    with pytest.raises(TooLarge, match="--max-images 3"):
        check(Eyes(), max_images=2)


def test_without_asking_some_are_left_out_instead(check, monkeypatch):
    find = X.find

    def two(docs, most):
        found, able = find(docs, most)
        return [*found, replace(found[0], data=found[0].data + b"other")], able

    monkeypatch.setattr(X, "find", two)
    eyes = Eyes()
    res = check(eyes, max_images=1, all_images=False)
    assert sum(x[0] == P.PICTURE for x in eyes.asked) == 1 and len(res.pictures) == 1
    assert ["over the limit of 1" in x[2] for x in res.images] == [True] and not res.warnings


def test_a_page_with_sideways_text_is_taken_whole():
    page = text("The pressure is 60 bar.", top=600) + CHART + text("Figure 1: Pressure", top=360)
    turned = pdf(page).replace(b"792]", b"792]/Rotate 90")
    (x,) = format_of("a.pdf").pictures(turned)
    assert x["box"] == [0, 0, 1, 1]  # the renderer turns the page, but not the places of its texts


def test_a_figure_is_recognised_on_another_page():
    pages = [text("Title of the page", top=700) + CHART + text(str(n), top=385) for n in (7, 8)]
    first, second = format_of("a.pdf").pictures(pdf(*pages))
    assert first["same"] == second["same"]
    (other,) = format_of("a.pdf").pictures(pdf(CHART + "120 420 m 180 480 l S"))
    assert other["same"] != first["same"]


def test_a_scanned_page_is_a_picture():
    found = format_of("a.pdf").pictures(pdf(text("Stamp"), SCAN + text("Page 2")))
    assert [x["part"] for x in found] == [2]


def slide(*shapes):
    """A presentation with one slide."""
    names = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    names += 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
    names += 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    rels = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(
            "ppt/presentation.xml",
            f'<p:presentation {names}><p:sldIdLst><p:sldId id="256" r:id="r1"/></p:sldIdLst>'
            '<p:sldSz cx="1000" cy="500"/></p:presentation>',
        )
        z.writestr(
            "ppt/_rels/presentation.xml.rels", rels + '<Relationship Id="r1" Target="slides/s.xml"/></Relationships>'
        )
        z.writestr(
            "ppt/slides/_rels/s.xml.rels", rels + '<Relationship Id="i1" Target="../media/a.png"/></Relationships>'
        )
        z.writestr("ppt/media/a.png", image())
        tree = "".join(shapes)
        z.writestr("ppt/slides/s.xml", f"<p:sld {names}><p:cSld><p:spTree>{tree}</p:spTree></p:cSld></p:sld>")
    return format_of("a.pptx").pictures(out.getvalue())


def at(x, y, wide, high):
    return f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{wide}" cy="{high}"/></a:xfrm></p:spPr>'


def shape(number, said, where=""):
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{number}" name="x"/></p:nvSpPr>{where}'
        f"<p:txBody><a:p><a:r><a:t>{said}</a:t></a:r></a:p></p:txBody></p:sp>"
    )


def test_what_cannot_be_read_in_office_files_is_listed():
    art = '<p:graphicFrame><a:graphic><a:graphicData><d:relIds xmlns:d="{}/diagram"/></a:graphicData></a:graphic>'
    art = art.format("http://schemas.openxmlformats.org/drawingml/2006") + "</p:graphicFrame>"
    (found,) = slide(art)
    assert found["part"] == 1 and "SmartArt" in found["name"] and found["why_not"]
    line = '<w:r><w:pict><v:line xmlns:v="urn:schemas-microsoft-com:vml" from="0,0" to="9,9"/></w:pict></w:r>'
    (found,) = format_of("a.docx").pictures(docx(p("Text", 0), f"<w:p>{line}</w:p>"))
    assert found["name"] == "old drawings with 1 line" and "Word 2007" in found["why_not"]
    emf = X.useless(pic(data=b"\1\0\0\0" + bytes(36) + b" EMF"), (0, 0), 1)
    assert "EMF" in emf


def test_a_picture_that_is_shown_often_is_passed_on_once():
    pics = [f'<p:pic><p:blipFill><a:blip r:embed="i1"/></p:blipFill>{at(0, n, 50, 50)}</p:pic>' for n in range(20)]
    found = slide(*pics)
    assert len(found) == 20 and len({id(x["data"]) for x in found}) == 1
    assert base64.b64decode(found[0]["data"]) == image()


def test_images_on_a_slide_keep_their_place_part_and_own_caption():
    def pic(where, cut=""):
        return f'<p:pic><p:blipFill><a:blip r:embed="i1"/>{cut}</p:blipFill>{at(*where)}</p:pic>'

    found = slide(
        shape(2, "Figure 1: Speed", at(100, 450, 300, 20)),
        shape(3, "It is 5."),
        pic((900, 0, 50, 50)),
        pic((100, 250, 400, 200), '<a:srcRect l="25000" b="10000"/>'),
    )
    assert [x["caption"] for x in found] == ["", "Figure 1: Speed"] and found[1]["around"] == ["It is 5."]
    assert found[1]["box"] == [0.1, 0.5, 0.5, 0.9]
    assert [x["visible"] for x in found] == [None, [0.25, 0, 1, 0.9]]


def test_what_the_lines_of_a_slide_connect_is_known_without_a_model():
    def line(a, b, tip=""):
        ends = f'<a:stCxn id="{a}" idx="0"/><a:endCxn id="{b}" idx="0"/>'
        return (
            f"<p:cxnSp><p:nvCxnSpPr><p:cNvCxnSpPr>{ends}</p:cNvCxnSpPr></p:nvCxnSpPr>"
            f"<p:spPr><a:ln>{tip}</a:ln></p:spPr></p:cxnSp>"
        )

    shapes = [shape(n, x) for n, x in ((2, "Web"), (3, "Orders"), (4, "Data"))]
    x, other = slide(*shapes, line(2, 3, '<a:tailEnd type="triangle"/>'), line(4, 3), line(2, 9))
    assert (other["name"], other["why_not"]) == ("1 line on slide 1", "it is not clear what it connects")
    assert x["statements"] == [
        'An arrow goes from "Web" to "Orders".',
        'A line connects "Data" and "Orders".',
    ]
    assert X.distinct([X.Picture("a", 1, "d", b"", statements=x["statements"], certain=True)]) == []


WORD = 'xmlns:{0}="http://schemas.microsoft.com/office/word/2010/wordprocessing{1}"'
WORD = " ".join(WORD.format(*x) for x in (("wps", "Shape"), ("wpg", "Group"), ("wpc", "Canvas")))
MC = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
TIP = '<a:tailEnd type="triangle"/>'
MM = 36000


def frame(tag, x, y, wide, high, turned="", more=""):
    places = f'<a:off x="{x * MM}" y="{y * MM}"/><a:ext cx="{wide * MM}" cy="{high * MM}"/>{more}'
    return f"<{tag}><a:xfrm {turned}>{places}</a:xfrm>"


def box(said, x, y, wide=20, high=10, number=0, turned=""):
    inner = f"<wps:txbx><w:txbxContent>{p(said)}</w:txbxContent></wps:txbx>" if said else ""
    geometry = '<a:prstGeom prst="rect"/></wps:spPr>'
    about = f'<wps:cNvPr id="{number}" name="x"/>' if number else ""
    return f"<wps:wsp>{about}<wps:cNvSpPr/>{frame('wps:spPr', x, y, wide, high, turned)}{geometry}{inner}</wps:wsp>"


def line(x, y, wide, high, tip=TIP, turned="", ends="", kind="straightConnector1"):
    geometry = f'<a:prstGeom prst="{kind}"/><a:ln>{tip}</a:ln></wps:spPr>'
    return (
        f"<wps:wsp><wps:cNvCnPr>{ends}</wps:cNvCnPr>{frame('wps:spPr', x, y, wide, high, turned)}{geometry}</wps:wsp>"
    )


def group(where, inside, *shapes, turned=""):
    """`where` it is, and the place that its shapes are counted in."""
    x, y, wide, high = inside
    more = f'<a:chOff x="{x * MM}" y="{y * MM}"/><a:chExt cx="{wide * MM}" cy="{high * MM}"/>'
    return f"<wpg:wgp>{frame('wpg:grpSpPr', *where, turned, more)}</wpg:grpSpPr>{''.join(shapes)}</wpg:wgp>"


def drawn(content, place=None, number=1, origin="paragraph"):
    """As Word stores a drawing, with the same again for old versions."""
    tag = "anchor" if place else "inline"
    where = ""
    if place:
        h, v = (f"<wp:posOffset>{n * MM}</wp:posOffset>" for n in place)
        where = f'<wp:positionH relativeFrom="column">{h}</wp:positionH>'
        where += f'<wp:positionV relativeFrom="{origin}">{v}</wp:positionV>'
    return (
        f'<w:r><mc:AlternateContent {MC} {WORD}><mc:Choice Requires="wps"><w:drawing><wp:{tag}>{where}'
        f'<wp:docPr id="{number}" name="x" descr=""/><a:graphic><a:graphicData uri="u">{content}</a:graphicData>'
        f"</a:graphic></wp:{tag}></w:drawing></mc:Choice><mc:Fallback><w:t>old</w:t></mc:Fallback></mc:AlternateContent></w:r>"
    )


def canvas(*shapes):
    return "<w:p>" + drawn(f"<wpc:wpc>{''.join(shapes)}</wpc:wpc>") + "</w:p>"


def in_word(*body):
    return format_of("a.docx").pictures(docx(*body))


def said(*body):
    return [y for x in in_word(*body) for y in x.get("statements", [x["name"]])]


WEB, ORDERS = box("Web", 0, 0), box("Orders", 50, 0)
WEB_TO_ORDERS = ['An arrow goes from "Web" to "Orders".']


def test_what_the_lines_between_word_shapes_connect_is_known_without_a_model():
    head = p("Setup", 0)
    (x,) = in_word(head, p("Before."), canvas(WEB, ORDERS, line(20, 5, 30, 0)), p("Figure 1: Services"), p("After."))
    assert x["statements"] == WEB_TO_ORDERS and (x["part"], x["caption"]) == (1, "Figure 1: Services")
    assert "Web" in x["around"] and "After." in x["around"]
    assert said(canvas(WEB, ORDERS, line(20, 5, 30, 0, tip=""))) == ['A line connects "Web" and "Orders".']


@pytest.mark.parametrize(
    "arrow",
    [
        line(20, 5, 30, 0, '<a:headEnd type="triangle"/>', 'flipH="1"'),  # drawn from right to left
        line(20, 5, 30, 0, '<a:headEnd type="triangle"/>', 'rot="10800000"'),
        line(35, -10, 0, 30, turned='rot="16200000"'),  # upright, and turned to the left: from its top on the left
        line(21, 5, 28, 0),  # drawn by hand
        line(20, 2, 30, 5),  # not level
        line(90, 90, 1, 1, ends='<a:stCxn id="7" idx="0"/><a:endCxn id="8" idx="0"/>'),  # Word says so
    ],
)
def test_turned_and_attached_lines(arrow):
    assert said(canvas(box("Web", 0, 0, number=7), box("Orders", 50, 0, number=8), arrow)) == WEB_TO_ORDERS


def test_groups_move_scale_and_mirror_their_shapes():
    inner = group((0, 0, 10, 10), (0, 0, 100, 100), WEB, line(20, 5, 30, 0))  # ten times smaller
    assert said(canvas(inner, box("Orders", 5, 0, 2, 1))) == WEB_TO_ORDERS
    mirrored = group((0, 0, 100, 10), (0, 0, 100, 10), WEB, line(20, 5, 30, 0), turned='flipH="1"')
    assert said(canvas(mirrored, box("Orders", 30, 0))) == WEB_TO_ORDERS


def test_shapes_beside_each_other_in_the_text():
    def paragraph(origin="paragraph"):
        parts = [(box("Web", 0, 0), (10, 5)), (box("Orders", 0, 0), (60, 5)), (line(0, 0, 30, 0), (30, 10))]
        return [drawn(x, place, n, origin if n == 3 else "paragraph") for n, (x, place) in enumerate(parts, 1)]

    assert said("<w:p>" + "".join(paragraph()) + "</w:p>") == WEB_TO_ORDERS
    assert said("<w:p>" + "".join(paragraph("page")) + "</w:p>") == ["1 line of diagram 1"]  # unknown distance


def test_lines_that_are_not_clear_are_listed_and_not_guessed():
    (x,) = in_word(canvas(WEB, ORDERS, line(20, 5, 20, 0)))  # ends 10 mm before the other
    assert (x["name"], x["why_not"], x.get("statements")) == (
        "1 line of diagram 1",
        "it is not clear what it connects",
        None,
    )
    both = box("Data", 50, 10)
    assert said(canvas(WEB, ORDERS, both, line(20, 10, 30, 0))) == ["1 line of diagram 1"]  # where two shapes meet
    branch = [line(0, 11, 70, 0, ""), line(60, 11, 0, 19)]  # from a rule close to both, which connects nothing itself
    assert said(canvas(WEB, ORDERS, box("Data", 50, 30), *branch)) == ["2 lines of diagram 1"]
    assert said(canvas(WEB, ORDERS, line(0, 11, 70, 0))) == ["1 line of diagram 1"]  # it runs along both
    around = box("Shop", -10, -10, 90, 40)  # a background
    assert said(canvas(around, WEB, ORDERS, line(20, 5, 20, 0))) == ["1 line of diagram 1"]
    assert said(canvas(WEB, line(0, 12, 20, 0))) == []  # a rule under one text is no diagram


BOSS = box("Boss", 40, 0)
TEAMS = [box(x, 40 * n, 30) for n, x in enumerate(("One", "Two", "Three"))]


def chart(tip="", *more, stem=10, stub=10, bar=(10, 80)):
    """An organisation chart: a line down from the top, one across, and one down to each team."""
    down = [line(10 + 40 * n, 30 - stub, 0, stub, tip) for n in range(3)]
    return canvas(BOSS, *TEAMS, line(50, 10, 0, stem, ""), line(bar[0], 20, bar[1], 0, ""), *down, *more)


def test_lines_that_branch():
    plain = ['Branching lines connect "One", "Boss", "Two" and "Three", with "Boss" at the top.']
    assert said(chart()) == plain
    assert said(chart(stem=9, stub=9)) == plain  # drawn by hand
    assert said(chart(TIP)) == ['Branching arrows go from "Boss" to "One", "Two" and "Three".']
    # Several lines can also be one with bends.
    bent = [line(20, 5, 10, 0, ""), line(30, 5, 0, 30, ""), line(30, 35, 20, 0)]
    assert said(canvas(WEB, box("Data", 50, 30), *bent)) == ['An arrow goes from "Web" to "Data".']
    two_ways = chart(TIP).replace(f"<a:ln>{TIP}", f'<a:ln><a:headEnd type="triangle"/>{TIP}', 1)
    assert said(two_ways) == plain
    # Two arrows that meet just before a shape do not connect what they come from.
    meet = [line(20, 5, 29, 10), line(20, 15, 29, 10, turned='flipV="1"')]
    assert said(canvas(WEB, box("Data", 0, 20), box("Orders", 50, 10), *meet)) == [
        'An arrow goes from "Web" to "Orders".',
        'An arrow goes from "Data" to "Orders".',
    ]


def test_branches_are_only_told_if_all_of_them_are_clear():
    unclear = ["5 lines of diagram 1"]
    assert said(chart(bar=(10, 100))) == unclear  # it goes on to nowhere
    assert said(chart(stem=5)) == unclear  # the one at the top does not get there
    assert said(chart("", line(30, 15, 0, 10))) == ["6 lines of diagram 1"]  # does it cross or join?
    assert said(chart("", line(10, 25, 40, 0, ""))) == ["6 lines of diagram 1"]  # they go around something
    bend = [line(20, 5, 29, 0, ""), line(49, 5, 0, 30)]  # 1 mm beside a box, which it may or may not lead to
    assert said(canvas(WEB, ORDERS, box("Data", 40, 35), *bend)) == ["2 lines of diagram 1"]
    # A frame of lines, and arrows that lead to it.
    sides = [line(30, 0, 40, 0, ""), line(30, 40, 40, 0, ""), line(30, 0, 0, 40, ""), line(70, 0, 0, 40, "")]
    arrows = [line(20, 5, 10, 0), line(20, 25, 10, 0)]
    assert said(canvas(WEB, box("Data", 0, 20), *sides, *arrows)) == ["6 lines of diagram 1"]
    # An arrow from a note to a line may only explain it.
    note = [box("Note", 25, 30), line(35, 5, 0, 25, '<a:headEnd type="triangle"/>')]
    assert said(canvas(WEB, ORDERS, line(20, 5, 30, 0, ""), *note)) == [
        'A line connects "Web" and "Orders".',
        "1 line of diagram 1",
    ]


def test_the_label_can_be_a_text_box_in_an_empty_shape():
    empty = box("", 48, -2, 30, 20)
    assert said(canvas(WEB, empty, ORDERS, line(20, 5, 28, 0))) == WEB_TO_ORDERS


def test_unusual_word_files():
    arrow = line(20, 5, 30, 0)
    assert said(canvas(WEB, ORDERS, arrow.replace(f'x="{20 * MM}"', 'x="?"'))) == ["diagrams made of shapes"]
    assert said(p("\U0010fffd7;"), canvas(WEB, ORDERS, arrow)) == WEB_TO_ORDERS  # our own mark
    # Places in a text box are not counted from the same point as those beside it.
    parts = [drawn(box("Web", 0, 0), (0, 0)), drawn(line(0, 0, 30, 0), (20, 5))]
    host = box("Note", 0, 0).replace("</w:t></w:r>", "</w:t></w:r>" + drawn(box("Orders", 0, 0), (50, 0)))
    assert said("<w:p>" + "".join(parts) + drawn(host, (0, 90)) + "</w:p>") == ["1 line of diagram 1"]


def test_a_diagram_in_a_word_file_reaches_the_check(tmp_path):
    (tmp_path / "a.docx").write_bytes(
        docx(p("Orders sends to Web."), canvas(WEB, ORDERS, line(20, 5, 30, 0)), p("End."))
    )
    (doc,) = load([str(tmp_path / "a.docx")])
    (found,), _ = X.find([doc])
    assert found.certain and X.distinct([found]) == []
    new, origin = X.placed(doc, [found])
    assert [new.lines[n - 1] for n in origin] == [f'[In the picture "diagram 1"] {WEB_TO_ORDERS[0]}']
    assert "\U0010fffd" not in new.text


def on_slide(number, said, *where, turned=""):
    return shape(number, said, frame("p:spPr", *where, turned) + "</p:spPr>")


def free_line(*where, tip=TIP, ends="", tag="cxnSp", turned=""):
    about = f'<p:nvCxnSpPr><p:cNvPr id="90" name="x"/><p:cNvCxnSpPr>{ends}</p:cNvCxnSpPr></p:nvCxnSpPr>'
    form = '<a:prstGeom prst="straightConnector1"/>' if tag == "cxnSp" else '<a:prstGeom prst="line"/>'
    about = about if tag == "cxnSp" else ""
    return f"<p:{tag}>{about}{frame('p:spPr', *where, turned)}{form}<a:ln>{tip}</a:ln></p:spPr></p:{tag}>"


def told(*shapes):
    return [y for x in slide(*shapes) for y in x.get("statements", [x["name"]])]


ON_SLIDE = on_slide(2, "Web", 0, 0, 20, 10), on_slide(3, "Orders", 50, 0, 20, 10)


def test_lines_on_a_slide_that_are_not_attached():
    assert told(*ON_SLIDE, free_line(20, 5, 30, 0)) == WEB_TO_ORDERS
    assert told(*ON_SLIDE, free_line(20, 5, 30, 0, tag="sp")) == WEB_TO_ORDERS  # drawn as a shape
    assert told(*ON_SLIDE, free_line(20, 5, 30, 0, ends='<a:stCxn id="2" idx="0"/>')) == WEB_TO_ORDERS  # at one end
    more = '<a:chOff x="0" y="0"/><a:chExt cx="100" cy="100"/>'
    moved = f"<p:grpSp>{frame('p:grpSpPr', 0, 50, 100, 100, more=more)}</p:grpSpPr>{ON_SLIDE[0]}</p:grpSp>"
    assert told(moved, ON_SLIDE[1], free_line(20, 5, 30, 0)) == ["1 line on slide 1"]
    split = shape(2, "Web</a:t></a:r><a:br/><a:r><a:t>shop", frame("p:spPr", 0, 0, 20, 10) + "</p:spPr>")
    assert told(split, ON_SLIDE[1], free_line(20, 5, 30, 0)) == ['An arrow goes from "Web shop" to "Orders".']


def test_what_is_not_clear_on_a_slide():
    assert told(*ON_SLIDE, free_line(0, 40, 90, 0, tip="")) == []  # a rule
    assert told(*ON_SLIDE, free_line(0, 40, 90, 0)) == ["1 line on slide 1"]
    image = f"<p:pic>{frame('p:spPr', 50, 20, 20, 10)}</p:spPr></p:pic>"
    assert told(*ON_SLIDE, image, free_line(20, 5, 30, 20)) == ["1 line on slide 1"]  # to an image
    hidden = free_line(20, 5, 30, 0).replace('name="x"', 'name="x" hidden="1"')
    assert told(*ON_SLIDE, hidden) == []
    assert told(*ON_SLIDE, free_line(20, 5, 30, 0).replace(f'x="{20 * MM}"', 'x="?"')) == ["diagram on slide 1"]


def test_a_very_full_slide_still_tells_what_is_attached():
    many = [on_slide(n, "", n, 90, 1, 1) for n in range(100, 700)]
    ends = '<a:stCxn id="2" idx="0"/><a:endCxn id="3" idx="0"/>'
    lines = [free_line(20, 5, 30, 0, ends=ends), free_line(20, 5, 30, 0)]
    assert told(*ON_SLIDE, *many, *lines) == [*WEB_TO_ORDERS, "1 line on slide 1"]


def test_arrows_drawn_with_a_gap():
    assert told(*ON_SLIDE, free_line(24, 5, 22, 0)) == WEB_TO_ORDERS
    assert told(*ON_SLIDE, free_line(24, 5, 22, 0, tip="")) == []  # it can be anything
    beside = on_slide(4, "Data", 50, 12, 20, 10)
    assert told(*ON_SLIDE, beside, free_line(24, 9, 22, 1)) == ["1 line on slide 1"]  # to which of the two?
    past = free_line(46, 40, 0, 20, turned='flipV="1"')  # it goes up beside the box, and not towards it
    assert told(*ON_SLIDE, past) == ["1 line on slide 1"]
    # Several from one place.
    below = on_slide(4, "Data", 50, 20, 20, 10)
    fan = [free_line(24, 5, 26, 1), free_line(24, 5, 26, 18)]
    assert told(*ON_SLIDE, below, *fan) == [*WEB_TO_ORDERS, 'An arrow goes from "Web" to "Data".']
    away = [free_line(30, 15, 20, 10), free_line(30, 5, 20, 10, turned='flipV="1"')]  # from nowhere
    assert told(*ON_SLIDE, below, *away) == ["2 lines on slide 1"]


def test_a_cropped_image_is_described_as_such():
    eyes = Eyes()
    X.read(eyes, pic(visible=[0.25, 0, 1, 0.9]))
    assert "from 25% to 100% of its width" in eyes.asked[0][1] and "0% to 90% of its height" in eyes.asked[0][1]


def test_icons_and_logos_are_listed_together():
    some = [pic(part=n, name=f"i{n}", why_not="too small to say much") for n in (1, 2, 3)]
    assert X.left_out([*some, pic(name="z", why_not="too large to send"), pic()]) == [
        ("a.pdf", 1, "i1 and 2 more (too small to say much)"),
        ("a.pdf", 1, "z (too large to send)"),
    ]


def test_an_accepted_finding_about_a_picture_stays_accepted(check, tmp_path):
    res = check(Eyes())
    baseline = Baseline()
    baseline.apply(res)
    baseline.update(res)
    baseline.write(tmp_path / "b.json")
    # Another run words the picture differently.
    other = check(Eyes())
    other.findings[0].evidence[0].quote = "The pressure at 3000 rpm is about 40 bar."
    again = Baseline.read(tmp_path / "b.json")
    again.apply(other)
    assert other.findings == [] and len(other.accepted) == 1
    again.update(other)
    assert len(again.findings) == 1
    changed = check(Eyes())
    changed.findings[0].evidence[0].image = "another"
    again.apply(changed)
    assert len(changed.findings) == 1


def test_nothing_is_paid_if_the_texts_are_too_large_anyway(check):
    eyes = Eyes()
    with pytest.raises(TooLarge, match="--max-batches"):
        check(eyes, max_batches=1)
    assert eyes.asked == []


@pytest.mark.parametrize("move, number", [("900 0", 0), ("0 600", 0), ("400 0", 1)])
def test_a_drawing_beyond_the_page_does_not_cost_the_other_pictures(move, number):
    page = f"q 1 0 0 1 {move} cm {CHART} Q" + text("Text")
    found = format_of("a.pdf").pictures(pdf(page, CHART + text("Text")))
    assert [x["part"] for x in found] == [1] * number + [2]


def test_two_parts_of_one_image_are_two_pictures():
    left, right = pic(visible=[0, 0, 0.5, 1]), pic(visible=[0.5, 0, 1, 1])
    assert X.distinct([left, right]) == [left, right] and left.identity != right.identity
    assert X.distinct([pic(), pic()]) == [pic()]


def test_a_large_figure_is_not_a_logo():
    assert "logo" in X.useless(pic(media="image/png", box=(0, 0, 0.2, 0.1)), (200, 100), 3)
    assert X.useless(pic(media="image/png", box=(0, 0, 0.5, 0.5)), (200, 100), 3) == ""


@pytest.mark.parametrize(
    "said, own, texts, result",
    [
        (["shows", "unclear"], {1}, set(), "confirmed"),  # the other one is about another picture
        (["shows", "unclear"], {1}, {2}, "potential"),
        (["shows", "contradicts"], {1}, {2}, "confirmed"),
        (["shows", "shows"], {1}, {2}, "agrees"),
        (["shows", "shows", "unclear"], {1}, {2}, "potential"),  # it can contradict the third, of another picture
        (["contradicts", "shows"], {1}, {2}, "misread"),
    ],
)
def test_second_look(said, own, texts, result):
    assert X.look_again(Eyes(said), pic(), ["a", "b", "c"][: len(said)], own, texts, None) == result


def test_an_unclear_statement_is_reported_although_the_picture_shows_both(check):
    eyes = Eyes(("shows", "shows"))
    ask = eyes.ask
    eyes.ask = lambda *a, **k: ask(*a, **k) | ({"verdict": "ambiguous"} if a[0].startswith(P.JUDGE) else {})
    assert [f.seen for f in check(eyes).findings] == ["potential"]


def test_an_accepted_finding_is_kept_if_its_picture_could_not_be_read(check):
    res = check(Eyes())
    baseline = Baseline()
    baseline.apply(res)
    baseline.update(res)
    res.findings, res.pictures = [], [pic()]
    res.images = [("a.docx", 1, "image1.png (the call failed)")]
    baseline.update(res)
    assert len(baseline.findings) == 1
    res.images = []
    baseline.update(res)
    assert baseline.findings == []


def test_links_can_be_checked_without_a_model_that_sees(run):
    assert run(Fake(), "--images", "--mode", "links", "--backend", "ollama")[0] != 2


def test_kinds_of_pictures():
    jpeg = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x11\x08\x00\x64\x00\xc8" + b"x" * 9
    assert X.kind_of(image(7, 5)) == ("image/png", (7, 5)) and X.kind_of(jpeg) == ("image/jpeg", (200, 100))
    assert X.kind_of(b"GIF89a\x03\x00\x04\x00") == ("image/gif", (3, 4))
    assert X.kind_of(b"RIFF1234WEBPVP8 ") == ("image/webp", (0, 0))
    assert X.kind_of(b"\xff\xd8\xff" + b"\0" * 30) == ("image/jpeg", (0, 0))  # damaged, but perhaps not for others
    for start in (image(), jpeg, b"GIF89a\x03\x00\x04\x00", b"RIFF1234WEBP", b"BM", b""):
        for n in range(len(start[:40])):
            X.kind_of(start[:n])
    assert X.useless(pic(media="image/png"), (X.LARGEST + 1, 500), 1) == "too large to send"


@pytest.mark.parametrize(
    "box, where",
    [((0, 0, 0.2, 0.2), "top left"), ((0.8, 0.8, 1, 1), "bottom right"), ((0.4, 0.4, 0.6, 0.6), "middle"), (None, "")],
)
def test_where_a_picture_is(box, where):
    assert pic(box=box).where == where


def test_pictures_of_a_damaged_file_are_reported(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4 damaged")
    gone = Doc("b.pdf", ["text"], path=tmp_path / "gone.pdf")
    found, able = X.find([Doc("a.pdf", ["text"], path=tmp_path / "a.pdf"), gone])
    assert [x.doc for x in found] == ["a.pdf", "b.pdf"] and not able
    assert all("cannot be read: " in x.why_not and not x.data for x in found)


def test_rows_of_a_png_are_read_as_the_standard_says(monkeypatch):
    monkeypatch.syspath_prepend(str(WORKER))
    unfiltered = importlib.import_module("pictures").unfiltered
    pick = random.Random(1)

    def paeth(a, b, c):
        return min((a, b, c), key=lambda x: abs(a + b - c - x))

    for _ in range(300):
        step, kind = pick.randint(1, 4), pick.randint(0, 4)
        size = step * pick.randint(1, 9)
        line, above = (bytearray(pick.choice([0, 1, 127, 128, 255, 200]) for _ in range(size)) for _ in "ab")
        if pick.random() < 0.3:
            line, above = bytearray(size), bytearray([pick.randrange(256)]) * size
        out = bytearray()
        for i, x in enumerate(line):
            a, c = (out[i - step], above[i - step]) if i >= step else (0, 0)
            out.append((x + (0, a, above[i], (a + above[i]) // 2, paeth(a, above[i], c))[kind]) & 255)
        assert unfiltered(kind, bytearray(line), bytearray(above), step) == out, (kind, step, line, above)
