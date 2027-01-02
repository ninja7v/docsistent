"""Pictures that text documents link to. No model is asked, and nothing is requested from the internet."""

import base64
import threading
import time

import pytest
from test_pictures import image

from docsistent import linked
from docsistent import pictures as X
from docsistent.document import Doc
from docsistent.formats import format_of
from docsistent.load import LoadError, load

BIG = image(300, 200)


@pytest.fixture
def project(tmp_path):
    """A repository with a document in docs/guide, beside a file that is not part of it."""
    root = tmp_path / "project"
    for folder in (".git", "docs/guide/img", "docs/static/shots", "assets"):
        (root / folder).mkdir(parents=True)
    (tmp_path / "secret.png").write_bytes(BIG)
    for n, name in enumerate(("docs/guide/img/a b.png", "docs/static/shots/s.png", "assets/logo.png")):
        (root / name).write_bytes(image(300, 200, n))

    def find(text, source="docs", name="page.md", **options):
        (root / "docs/guide" / name).write_text(text, encoding="utf-8")
        found, _ = X.find(load([str(root / source)], **options))
        return found

    return find


@pytest.mark.parametrize(
    "link",
    [
        "![A chart](<img/a b.png>)",
        "![A chart](img/a%20b.png?raw=true#gh-dark-mode-only 'Title')",
        "![A chart][c]\n\n[C]: <img/a b.png>",
        '<p><img width="9" src="img/a%20b.png" alt="A chart"></p>',
    ],
)
def test_files_beside_a_document(project, link):
    (x,) = project(f"# Speed\n\nIt is 5.\n\n{link}\n\nThen stop.\n")
    assert (x.doc, x.part, x.line, x.alt, x.why_not) == ("guide/page.md", 5, 5, "A chart", "")
    assert x.data == image(300, 200, 0) and x.around[:2] == ["Speed", "# Speed"] and "Then stop." in x.around


def test_other_places_in_the_project(project):
    assert project("![](/shots/s.png)")[0].data == image(300, 200, 1)  # as Hugo and Docusaurus count
    assert project("![](../../assets/logo.png)")[0].data == image(300, 200, 2)
    assert project("![](../../assets/logo.png)", source="docs/guide/page.md")[0].data == image(300, 200, 2)
    assert project("Text\n\n.. image:: img/a b.png\n", name="page.rst")[0].data
    (x,) = project('<h1>T</h1><p>Text</p><img src="img/a b.png" alt="A chart">', "docs/guide/page.html", "page.html")
    assert x.data and x.alt == "A chart"


@pytest.mark.parametrize(
    "target, why",
    [
        ("../../../secret.png", "outside of"),
        ("/../../../secret.png", "outside of"),
        ("//server/share/a.png", "on the web"),
        ("https://example.com/a.png", "on the web"),
        ("file:///c:/secret.png", "on the web"),
        ("c:/secret.png", "no such file"),
        ("\\\\server\\share\\a.png", "no such file"),
        ("img/gone.png", "no such file"),
        ("{{site.url}}/a.png", "when the site is built"),
        ("../../assets/logo.png", "--exclude"),
    ],
)
def test_what_is_not_read(project, target, why, monkeypatch):
    monkeypatch.setattr(linked, "fetch", None)
    (x,) = project(f"![]({target})", exclude=["assets"])
    assert why in x.why_not and not x.data and X.distinct([x]) == []


def test_latex_pictures_count_from_the_main_file(tmp_path):
    for n, name in enumerate(("fig/a.png", "plots/b.png", "chapters/c.png")):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(image(300, 200, n))
    main = "\\graphicspath{{plots/}{../}{//server/share/}}\n\\input{chapters/one}\n"
    (tmp_path / "main.tex").write_text(main, encoding="utf-8")
    texts = [f"\\includegraphics[width=3cm]{{{x}}}\n\n" for x in ("fig/a", "b", "c.png", "gone")]
    (tmp_path / "chapters/one.tex").write_text("".join(texts), encoding="utf-8")
    found, _ = X.find(load([str(tmp_path)]))
    assert [x.data for x in found] == [image(300, 200, n) for n in range(3)] + [b""]


def test_asciidoc_pictures_in_a_folder_of_their_own(tmp_path):
    for n, name in enumerate(("a.png", "shots/b.png", "modules/one/images/c.png")):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(image(300, 200, n))
    (tmp_path / "modules/one/pages/deep").mkdir(parents=True)
    text = "image::a.png[]\n\n:imagesdir: shots/\n\nimage::b.png[]\n\nimage::{imagesdir}/b.png[]\n"
    text += "\n:imagesdir!:\n\nimage::a.png[]\n"
    (tmp_path / "x.adoc").write_text(text, encoding="utf-8")
    (tmp_path / "modules/one/pages/deep/y.adoc").write_text("image::c.png[]\n", encoding="utf-8")
    found, _ = X.find(load([str(tmp_path)]))
    data = {x.name: x.data for x in found}
    assert [data[x] for x in ("a.png", "shots/b.png", "c.png")] == [image(300, 200, n) for n in range(3)]
    assert len(found) == 5 and all(x.data for x in found)


def test_links_to_files_outside_are_not_followed(project, tmp_path):
    try:
        (tmp_path / "project/docs/guide/img/link.png").symlink_to(tmp_path / "secret.png")
    except OSError:
        pytest.skip("needs the right to make links")
    assert "outside of" in project("![](img/link.png)")[0].why_not


def test_without_a_repository_only_the_checked_folder_counts(tmp_path, monkeypatch):
    (tmp_path / "docs").mkdir()
    (tmp_path / "a.png").write_bytes(BIG)
    (tmp_path / "docs/a.md").write_text("![](../a.png)", encoding="utf-8")
    assert "outside of" in X.find(load([str(tmp_path / "docs")]))[0][0].why_not
    # Somebody who keeps all of their files in one repository has not made them one project.
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    assert "outside of" in X.find(load([str(tmp_path / "docs")]))[0][0].why_not


def test_files_that_are_no_pictures_are_never_sent(project, tmp_path):
    (tmp_path / "project/docs/guide/key.png").write_bytes(b"-----BEGIN PRIVATE KEY-----")
    (x,) = project("![](key.png)")
    assert "cannot read" in x.why_not and X.distinct([x]) == []


@pytest.mark.parametrize("name", ["page.md", "page.html"])
def test_pictures_inside_a_document(project, name):
    data = base64.b64encode(BIG).decode()
    tag = f'<img src="data:image/png;base64,{data}" alt="A chart">'
    (x,) = project(f"Text.\n\n{tag}\n", name=name)
    assert x.data == BIG and x.alt == "A chart" and x.name == "inline-image-1"
    text = format_of(name).read(f"Text.\n\n{tag}\n".encode())
    assert data[:50] not in "\n".join(text.lines)  # which would be paid for


def test_pages_from_the_web(monkeypatch):
    asked = []

    def fetch(url, own, limit):
        asked.append((url, own))
        if "gone" in url:
            raise LoadError("404")
        return BIG, "image/png", None, url

    monkeypatch.setattr(linked, "fetch", fetch)
    lines = ["![](a.png)", "![](/b.png)", "![](http://10.0.0.1/c.png)", "![](gone.png)", "![](a.png)"]
    page = Doc("x", [*lines, "![](file:///etc/passwd)"], url="https://docs.example.com/guide/x.html")
    found, _ = X.find([page])
    assert sorted(asked) == [
        ("http://10.0.0.1/c.png", False),  # fetch refuses it then
        ("https://docs.example.com/b.png", False),
        ("https://docs.example.com/guide/a.png", False),
        ("https://docs.example.com/guide/gone.png", False),
    ]
    assert "404" in found[3].why_not and found[5].why_not and found[0].data
    asked.clear()
    X.find([Doc("x", lines[:3], url="http://wiki.lan/x", own=True)])  # a server that the user named, and another
    assert dict(asked) == {"http://wiki.lan/a.png": True, "http://wiki.lan/b.png": True, "http://10.0.0.1/c.png": False}


def test_the_texts_of_an_svg_drawing_are_compared(project, tmp_path):
    svg = "<?xml version='1.0'?><svg xmlns='http://www.w3.org/2000/svg'><title>x</title>"
    svg += "<text>Port</text><text><tspan>63</tspan><tspan>80</tspan></text><text>Port</text></svg>"
    (tmp_path / "project/docs/guide/a.svg").write_text(svg, encoding="utf-8")
    (x,) = project("One\n\n![Flow](a.svg)\n\nTwo\n")
    assert x.statements == ['It has the texts "Port", "63 80".'] and x.certain and "only the texts" in x.why_not
    assert X.distinct([x]) == []
    old = "<svg><foreignObject><div>Port 6380</div></foreignObject><text>Port 6...</text><text>Host</text>"
    (tmp_path / "project/docs/guide/b.svg").write_text(old + "<text>Text is not SVG - cannot display</text></svg>")
    assert project("![Flow](b.svg)")[0].statements == ['It has the texts "Port 6380", "Host".']


def test_a_drawing_on_many_pages_is_compared_once(project, tmp_path):
    svg = "<svg><text>Port 6380</text><text>Host</text></svg>"
    (tmp_path / "project/docs/guide/a.svg").write_text(svg, encoding="utf-8")
    first, *others = project("\n\n".join(["![Flow](a.svg)"] * 4))
    assert first.statements == ['It has the texts "Port 6380", "Host".']
    assert len(others) == 3 and all(not x.statements and "compared once" in x.why_not for x in others)


def test_downloads_are_limited(monkeypatch):
    asked = []

    def fetch(url, own, limit):
        asked.append(url)
        assert limit <= 3_500_000  # more cannot be sent anyway
        return BIG, "image/png", None, url

    monkeypatch.setattr(linked, "fetch", fetch)
    page = Doc("x", [f"![]({n}.png)" for n in range(5000)], url="https://docs.example.com/x.html")
    found, _ = X.find([page], 2)
    assert len(asked) == 2 * linked.DOWNLOADS_EACH and len(found) == 5000
    assert found[0].data and "--max-images" in found[-1].why_not and not found[-1].data
    assert len([x for x in X.left_out(found) if "not downloaded" in x[2]]) == 1  # not a line for each
    asked.clear()
    monkeypatch.setattr(linked, "BYTES_EACH", len(BIG) * 2)
    found, _ = X.find([page], 2)
    assert len(asked) == 4 == sum(bool(x.data) for x in found)


@pytest.mark.parametrize("fails", [False, True])
def test_downloads_at_the_same_time_stay_within_the_limit(monkeypatch, fails):
    size, most = 1000, 5500
    monkeypatch.setattr(linked, "MOST_BYTES", size)
    monkeypatch.setattr(linked, "BYTES_EACH", most)
    received, running, together, lock = [], 0, 0, threading.Lock()

    def fetch(url, own, limit):
        nonlocal running, together
        with lock:
            running += 1
            together = max(together, running)
        time.sleep(0.02)  # so that the others look at what is left
        with lock:
            running -= 1
            received.append(min(size, limit + 1))
        if fails or size > limit:
            raise LoadError("too large", received=received[-1])
        return b"x" * size, "image/png", None, url

    monkeypatch.setattr(linked, "fetch", fetch)
    page = Doc("x", [], url="https://docs.example.com/x.html")
    answers = linked._downloads({f"https://docs.example.com/{n}.png": page for n in range(20)}, 1)
    assert together > 1 and sum(received) <= most and len(answers) == 20
    assert sum(isinstance(x, bytes) for x in answers.values()) == (0 if fails else 5)
    assert "--max-images" in str(list(answers.values())[-1])


def test_a_picture_with_many_links_is_kept_once(project):
    found = project("![](<img/a b.png>)\n\n" * 50)
    assert len(found) == 50 and len({id(x.data) for x in found}) == 1


def test_a_large_picture_on_many_pages_is_no_logo(project, tmp_path):
    many = "\n\n".join(["![](img/{0}.png)"] * 3)
    for name, size in (("large", (600, 400)), ("small", (200, 200))):
        (tmp_path / f"project/docs/guide/img/{name}.png").write_bytes(image(*size))
    assert [bool(x.why_not) for x in project(many.format("large"))] == [False] * 3
    assert all("like a logo" in x.why_not for x in project(many.format("small")))


def test_statements_are_put_below_the_link():
    doc = Doc("a.md", ["same", "![](a.png)", "same", "![](b.png)", "end"])
    found = [X.Picture("a.md", n, "x", b"", line=n, statements=[f"It is {n}."]) for n in (2, 4)]
    new, origin = X.placed(doc, found)
    assert [new.lines[n - 1][-8:] for n in origin] == ["It is 2.", "It is 4."]
    assert new.lines.index("end") > max(origin) - 1 and [new.source_line(n) for n in origin] == [2, 4]


def test_pictures_that_cannot_be_had_say_why(project, tmp_path, monkeypatch):
    folder = tmp_path / "project/docs/guide/img"
    (folder / "one.svg").write_text("<svg><text>a</text></svg>")
    (folder / "large.svg").write_bytes(b"<svg><text>a</text><text>b</text></svg>" + b" " * linked.MOST_SVG)
    inline = "data:image/png;base64,AAAAA"
    found = project(f"![](img/one.svg)\n\n![](img/large.svg)\n\n![]({inline})\n\n![](https://[x/a.png)")
    for x, why in zip(found, ("hardly any text", "too large to read", "it is damaged", ""), strict=True):
        assert why in x.why_not and x.why_not
    (folder / "large.png").write_bytes(image(300, 300))
    monkeypatch.setattr(linked, "MOST_BYTES", 10)
    (x,) = project("![](img/large.png)")
    assert x.why_not == "too large to send"
