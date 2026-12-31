import json

import pytest

from docsistent.document import Doc, locate
from docsistent.formats import format_of, format_of_response, isolated
from docsistent.formats.pdf import _lines
from docsistent.load import LoadError, load
from docsistent.pipeline import Evidence, Finding, Result
from docsistent.report import FORMATS

PDF = format_of("a.pdf")
SCAN = "q 612 0 0 792 0 0 cm BI /W 1 /H 1 /CS /G /BPC 8 ID x EI Q"  # a picture that fills the page


def text(*lines, size=12, top=700):
    return f"BT /F1 {size} Tf 72 {top} Td 14 TL " + " ".join(f"({x}) Tj T*" for x in lines) + " ET "


def pdf(*pages):
    """A PDF made of pages, each given by what it draws."""
    kids = " ".join(f"{5 + 2 * i} 0 R" for i in range(len(pages)))
    objects = [
        "<</Type/Catalog/Pages 2 0 R>>",
        f"<</Type/Pages/Count {len(pages)}/Kids[{kids}]>>",
        "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    for i, page in enumerate(pages):
        objects += [
            f"<</Length {len(page)}>>stream\n{page}\nendstream",
            f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents {4 + 2 * i} 0 R"
            "/Resources<</Font<</F1 3 0 R>>>>>>",
        ]
    out, offsets = "%PDF-1.4\n", []
    for n, x in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{x}\nendobj\n"
    size, table = len(objects) + 1, "".join(f"{x:010d} 00000 n \n" for x in offsets)
    trailer = f"trailer<</Size {size}/Root 1 0 R>>\nstartxref\n{len(out)}\n%%EOF"
    return (out + f"xref\n0 {size}\n0000000000 65535 f \n{table}{trailer}").encode("latin-1")


def read(*pages):
    c = PDF.read(pdf(*pages))
    return Doc("a.pdf", c.lines, linemap=c.linemap, markup=c.markup, unit=c.unit)


def pages_of(doc, line):
    return [doc.source_line(n) for n, x in enumerate(doc.lines, 1) if x == line]


def test_places_are_pages():
    doc = read(text("First page."), text("The limit is 5."))
    assert len(doc.linemap) == len(doc.lines)
    assert pages_of(doc, "The limit is 5.") == [2]
    assert doc.place(2) == "a.pdf p. 2" and Doc("a.md", ["x"]).place(2) == "a.md:2"


def test_headings_are_found():
    doc = read(
        text("Setup of the program", size=24) + text(*["The program needs a key and a name to start."] * 6, top=650)
    )
    assert [title for *_, title in doc.markup.headings(doc.lines)] == ["Setup of the program"]


def test_similar_sentences_are_not_taken_for_a_header():
    doc = read(text("The timeout is 30 seconds."), text("The timeout is 60 seconds."))
    assert "30 seconds" in doc.text and "60 seconds" in doc.text
    limits = [f"Level {n} allows {n * 10} users." for n in range(1, 6)]
    doc = read(*(text(x, "Ask for more.", f"Text {x}") for x in limits))
    assert all(x in doc.lines or x in doc.text for x in limits)


def test_headers_and_footers_do_not_cut_a_sentence():
    body = [
        ("One.", "The default"),
        ("timeout is 30 seconds.", "The largest"),
        ("size is 5 MB.", "Three."),
        ("A.", "B."),
    ]
    doc = read(
        *(
            text("Manual of the program", top=760) + text(*x, top=600) + text(f"Usage {n}", top=30)
            for n, x in enumerate(body, 7)
        )
    )
    assert doc.text.count("Manual of the program") == 1 and doc.text.count("Usage") == 1  # the first ones stay
    first, last = locate(doc, "The largest size is 5 MB.")
    assert (doc.source_line(first), doc.source_line(last)) == (2, 3)


def test_scanned_pages_are_listed_as_pictures():
    recognised = text(*["All the words of the scanned page are here."] * 40).replace("BT", "BT 3 Tr")  # invisible
    doc = read(text("Some text."), SCAN, SCAN + " " + text("CONFIDENTIAL", top=30), SCAN + " " + recognised)
    assert [(doc.source_line(n), x) for n, x in doc.images()] == [(2, "scanned-page"), (3, "scanned-page")]
    assert "All the words" in doc.text


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (pdf(SCAN), "OCR"),
        (pdf(""), "no text"),
        (pdf(), "no text"),
        (b"%PDF-1.7\nhello", "invalid"),
        (b"", "not a PDF"),
        (b"PK\x03\x04 a Word document with a wrong name", "not a PDF"),
    ],
)
def test_unreadable_files_say_why(tmp_path, body, reason):
    (tmp_path / "m.pdf").write_bytes(body)
    with pytest.raises(LoadError, match=reason):
        load([str(tmp_path / "m.pdf")])


def test_data_before_the_header_does_not_make_it_another_format():
    assert "Hello." in PDF.read(b"PK\x03\x04 <html>" + pdf(text("Hello."))).lines


def test_pdf_next_to_its_source_is_left_out(tmp_path):
    for name in ("guide.pdf", "other.pdf"):
        (tmp_path / name).write_bytes(pdf(text("Hello.")))
    (tmp_path / "guide.md").write_text("Hello.", encoding="utf-8")
    log = []
    assert sorted(d.name for d in load([str(tmp_path)], log=log.append)) == ["guide.md", "other.pdf"]
    assert any("guide.pdf left out" in x for x in log)
    assert len(load([str(tmp_path / "guide.md"), str(tmp_path / "guide.pdf")])) == 2


@pytest.mark.parametrize(
    ("media_type", "name", "suffix"),
    [
        ("application/pdf", "/download", ".pdf"),
        ("application/octet-stream", "/a.pdf", ".pdf"),
        ("text/html", "/a.md", ".html"),
        ("text/plain", "/a.rst", ".rst"),
        ("text/plain", "/a.html", ".txt"),
        ("application/octet-stream", "/a.exe", None),
        ("image/png", "/a.pdf", None),
    ],
)
def test_format_of_a_web_page(media_type, name, suffix):
    assert format_of_response(media_type, name) is (format_of(f"x{suffix}") if suffix else None)


def test_reports_show_pages():
    c = PDF.read(pdf(text("One."), text("The limit is 5.")))
    docs = [
        Doc("a.pdf", c.lines, linemap=c.linemap, markup=c.markup, unit=c.unit),
        Doc("b.md", ["", "", "The limit is 6."]),
    ]
    evidence = [Evidence("a.pdf", 2, 2, "limit is 5", []), Evidence("b.md", 3, 3, "limit is 6", [])]
    r = Result(docs, findings=[Finding(evidence, {"reader"}, "", verdict="contradiction", severity="high")])
    for fmt in ("text", "md"):
        assert "a.pdf p. 2" in FORMATS[fmt](r) and "b.md:3" in FORMATS[fmt](r)
    assert json.loads(FORMATS["json"](r))["units"] == {"a.pdf": "page"}
    found = json.loads(FORMATS["sarif"](r))["runs"][0]["results"][0]
    assert found["message"]["text"].startswith("a.pdf p. 2: ")
    assert found["locations"][0]["physicalLocation"]["region"]["startLine"] == 1  # GitHub requires a line
    assert found["locations"][0]["message"]["text"] == "a.pdf p. 2"
    assert found["relatedLocations"][0]["physicalLocation"]["region"]["startLine"] == 3


@pytest.mark.parametrize(
    ("worker", "reason"),
    [("import os; os._exit(3)", "crashed: exit code 3"), ("import time; time.sleep(60)", "more than 1 seconds")],
)
def test_crash_or_endless_work_only_costs_that_file(tmp_path, monkeypatch, worker, reason):
    (tmp_path / "worker.py").write_text(worker, encoding="utf-8")
    monkeypatch.setattr(isolated, "WORKER", tmp_path / "worker.py")
    monkeypatch.setattr(isolated, "TIMEOUT", 1)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("hi", encoding="utf-8")
    (tmp_path / "docs" / "b.pdf").write_bytes(pdf(text("Hello.")))
    warnings = []
    assert [d.name for d in load([str(tmp_path / "docs")], warnings=warnings)] == ["a.md"]
    assert len(warnings) == 1 and reason in warnings[0]


def test_modules_in_the_current_folder_are_not_run(tmp_path, monkeypatch):
    for name in ("json", "liteparse", "pickle", "re"):
        (tmp_path / f"{name}.py").write_text("open('planted', 'w').close()", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert "Hello." in read(text("Hello.")).lines
    assert not (tmp_path / "planted").exists()


def test_the_dots_of_a_table_of_contents_are_left_out():
    page = {
        "markdown": "1.2 Import . . . . . . . . .12 1.3 Export.......14\nWait ... then go. v1.2.3.4.5.6",
        "scanned": False,
    }
    assert _lines(page)[:2] == ["1.2 Import … 12 1.3 Export … 14", "Wait ... then go. v1.2.3.4.5.6"]
