"""Pictures: finding them in documents, reading them and checking what they say. No model is asked."""

import io
import json
import struct
import zipfile
import zlib

import pytest
from test_office import docx, p, picture
from test_pdf import SCAN, pdf, text
from test_pipeline import Fake

from docsistent import pictures as X
from docsistent import prompts as P
from docsistent.baseline import Baseline
from docsistent.document import Doc
from docsistent.formats import format_of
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

    def go(eyes, max_images=9, **kw):
        docs = load([str(tmp_path / "a.docx")])
        docs[0].name = "a.docx"
        return Checker(eyes, readers=(None, "other"), max_images=max_images, **kw).run(docs)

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
    (x,) = slide(*shapes, line(2, 3, '<a:tailEnd type="triangle"/>'), line(4, 3), line(2, 9))
    assert x["statements"] == [
        'An arrow goes from "Web" to "Orders".',
        'A line connects "Data" and "Orders".',
    ]
    assert X.distinct([X.Picture("a", 1, "d", b"", statements=x["statements"], certain=True)]) == []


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
