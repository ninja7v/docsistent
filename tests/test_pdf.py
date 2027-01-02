import importlib
import json
import re
import time
from types import SimpleNamespace

import pytest

from docsistent.document import Doc, locate
from docsistent.formats import format_of, format_of_response, isolated
from docsistent.formats.isolated import WORKER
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


def placed(*words, size=12):
    """Each word at its place, counted from the bottom left."""
    return "".join(f"BT /F1 {size} Tf {x} {y} Td ({word}) Tj ET " for x, y, word in words)


def rows(table, lefts, top=600, step=14):
    return placed(
        *((x, top - step * n, w) for n, row in enumerate(table) for x, w in zip(lefts, row, strict=True) if w)
    )


def box(x, y, width, height):
    return f"{x} {y} {width} {height} re f "


def tables(doc):
    lines = [x for x in doc.lines if x.startswith("|") and "---" not in x]
    return [[c.strip() for c in x.strip("|").split("|")] for x in lines]


INTRO = text("The program reads these settings when it starts, and stops with a message if one is wrong.", size=11)
SPARSE = [
    ["Setting", "Windows", "Linux", "macOS"],
    ["max_files", "", "1024", "256"],
    ["max_path", "260", "4096", ""],
    ["cache_days", "", "", "30"],
    ["log_level", "2", "", "4"],
]


@pytest.mark.parametrize("lefts", [(72, 180, 260, 340), (72, 147, 206, 250)])
@pytest.mark.parametrize("lines", ["", box(70, 614, 330, 1) + box(70, 596, 330, 0.5) + box(70, 540, 330, 1)])
def test_values_stay_beside_their_names(lines, lefts):
    """With empty cells and narrow gaps, as LaTeX makes them, each column became a text of its own."""
    assert tables(read(INTRO + lines + rows(SPARSE, lefts))) == SPARSE


def test_a_table_and_the_sentence_after_it_are_kept_apart():
    after = text("These limits are checked when the program starts.", size=12, top=515)
    doc = read(INTRO + rows(SPARSE, (72, 180, 260, 340)) + after)
    assert tables(doc) == SPARSE and "These limits are checked when the program starts." in doc.lines


def test_texts_that_go_on_in_their_cell_are_one_text():
    table = [
        ["Setting", "Meaning", "Default"],
        ["timeout", "How long the program waits for the", "30 s"],
        ["", "server before it gives up", ""],
        ["retries", "How often it asks again when the", "3"],
        ["", "server is busy", ""],
    ]
    assert tables(read(INTRO + rows(table, (72, 160, 380)))) == [
        ["Setting", "Meaning", "Default"],
        ["timeout", "How long the program waits for the server before it gives up", "30 s"],
        ["retries", "How often it asks again when the server is busy", "3"],
    ]


def test_a_name_for_several_rows_is_given_in_each():
    across = [(72, 400, y) for y in (620, 600, 560, 520)] + [(150, 320, y) for y in (580, 540)]
    grid = "".join(box(a, y, b - a, 0.7) for a, b, y in across)
    grid += "".join(box(x, 520, 0.7, 100) for x in (72, 150, 240, 320, 400))
    words = [(76, 606, "Model"), (154, 606, "Mode"), (244, 606, "Power"), (324, 606, "Weight")]
    for name, weight, y in (("A100", "12 kg", 580), ("B200", "19 kg", 540)):
        words += [(76, y - 4, name), (324, y - 4, weight)]
        words += [(154, y + 6, "eco"), (244, y + 6, f"{y} W"), (154, y - 14, "full"), (244, y - 14, f"{y + 9} W")]
    assert tables(read(INTRO + grid + placed(*words))) == [
        ["Model", "Mode", "Power", "Weight"],
        ["A100", "eco", "580 W", "12 kg"],
        ["A100", "full", "589 W", "12 kg"],
        ["B200", "eco", "540 W", "19 kg"],
        ["B200", "full", "549 W", "19 kg"],
    ]


def test_small_raised_digits_are_no_part_of_the_number():
    number = placed((72, 600, "30")) + placed((85.5, 604.5, "1"), size=8) + placed((92, 600, "seconds"))
    name = placed((72, 560, "I")) + placed((75.5, 564.5, "2"), size=8) + placed((80, 560, "C bus"))
    doc = read(INTRO + number + name)
    assert "30^1 seconds" in doc.text and "301" not in doc.text
    assert "^2" not in doc.text  # the name is I2C


def test_a_raised_digit_is_not_marked_in_another_number(monkeypatch):
    """The library writes max\\_files, so the text before the digit is not found."""
    monkeypatch.syspath_prepend(str(WORKER))
    from tables import _marked

    items = [SimpleNamespace(text=x) for x in ("max_files is 1234 or 30", "1", "more")]
    raised = {1: "^1"}
    assert _marked(r"max\_files is 1234 or 30 1 more", [0, 1, 2], items, raised) == r"max\_files is 1234 or 30 1 more"
    assert _marked("files is 1234 or 30 1 more", [1, 2], items, raised) == "files is 1234 or 30 1 more"
    items[0].text = "files is 1234 or 30"
    assert _marked("files is 1234 or 30 1 more", [0, 1, 2], items, raised) == "files is 1234 or 30^1 more"


def test_a_page_with_very_many_words_is_read_fast():
    words = [(20 + c * 9, 20 + r * 5, "ab") for r in range(150) for c in range(60)]
    started = time.monotonic()
    read(placed(*words[::2], size=3) + placed(*words[1::2], size=6))
    assert time.monotonic() - started < 5


def test_other_layouts_are_left_alone():
    left = ["The first column tells how to set up", "the program and what it needs to run"] * 5
    right = ["The second column is about the daily", "work with it and about its settings"] * 5
    doc = read(text(*left, size=11) + text(*right, size=11).replace(" 72 700 Td", " 320 700 Td"))
    assert not tables(doc) and "set up the program" in doc.text and "daily work" in doc.text
    bullets = [(72, 600 - 20 * n, "\\267") for n in range(4)]
    texts = [(90, 600 - 20 * n, f"Point {n}") for n in range(4)] + [(250, 600 - 20 * n, f"Use {n}") for n in range(4)]
    assert all(re.search(r"\w", row[0]) for row in tables(read(INTRO + placed(*bullets, *texts))))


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


@pytest.mark.process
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


@pytest.mark.process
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


def test_a_layout_that_nobody_thought_of_does_not_cost_the_document(monkeypatch):
    monkeypatch.syspath_prepend(str(WORKER))
    tables = importlib.import_module("tables")
    monkeypatch.setattr(tables, "_corrected", lambda page: 1 / 0)
    assert "The limit is 5." in read(text("The limit is 5.")).lines


@pytest.mark.parametrize(
    "page",
    [
        "",
        "BT /F1 0 Tf 72 700 Td (Nothing) Tj ET",
        "BT /F1 12 Tf -900 99999 Td (Far away) Tj ET",
        "BT /F1 12 Tf 0 1 -1 0 300 300 Tm (Turned) Tj ET",
        "q Q Q Q BT (No font) Tj",
        "1e99 0 0 1e99 0 0 cm 0 0 1 1 re S",
    ],
)
def test_odd_pages_do_not_cost_the_others(page):
    doc = read(text("The limit is 5."), page, text("The limit is 6."))
    assert [doc.source_line(doc.lines.index(x) + 1) for x in ("The limit is 5.", "The limit is 6.")] == [1, 3]
    PDF.pictures(pdf(text("The limit is 5."), page))
