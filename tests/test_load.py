import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from docsistent import load as load_module
from docsistent.links import check_links
from docsistent.load import Doc, LoadError, _html_to_doc, chunk, headings, load, locate


def test_locate_ignores_markup_and_wrapping():
    d = Doc("a", ["# T", "", "The **default** `timeout`", "is [30](x.md) seconds.", "other"])
    assert locate(d, "default timeout is 30 seconds") == (3, 4)
    assert locate(d, "default timeout is 60 seconds") is None


def test_locate_prefers_hint():
    d = Doc("a", ["limit is 5", "x", "limit is 5"])
    assert locate(d, "limit is 5", 3) == (3, 3)


def test_chunks_cover_every_line_once():
    lines = [x for i in range(40) for x in (f"## H{i}", "word " * 30, "")]
    cs = chunk(Doc("a", lines), 1000)
    assert len(cs) > 3
    assert [n for c in cs for n in range(c.start, c.end + 1)] == list(range(1, len(lines) + 1))
    assert all(lines[c.start - 1].startswith("## ") for c in cs)


# --- headings ------------------------------------------------------------


def test_headings_skip_code_and_read_rst():
    assert headings(["# A", "```", "# no", "```", "", "Title", "====="]) == [(1, 1, "A"), (6, 1, "Title")]


def test_rst_tilde_underlines_are_headings_not_fences():
    lines = ["Top", "===", "", "Sub", "~~~", "", "text", "", "Next", "====", "", "Sub2", "~~~~", "", "After", "====="]
    assert [(level, t) for _, level, t in headings(lines, "rst")] == [
        (1, "Top"),
        (2, "Sub"),
        (1, "Next"),
        (2, "Sub2"),
        (1, "After"),
    ]


def test_markdown_underline_may_be_shorter_than_the_title():
    assert headings(["A long title", "---", "", "Other", "="], "md") == [(1, 2, "A long title"), (4, 1, "Other")]


def test_front_matter_is_not_a_heading():
    assert headings(["---", "title: x", "---", "# A"], "md") == [(4, 1, "A")]


def test_one_line_code_span_does_not_open_a_fence():
    assert headings(["```npm i```", "", "## B"], "md") == [(3, 2, "B")]


def test_asciidoc_headings():
    lines = ["= Guide", "", "== Version 1", "----", "== not a heading", "----", "== Version 2 =="]
    assert headings(lines, "adoc") == [(1, 1, "Guide"), (3, 2, "Version 1"), (7, 2, "Version 2")]


def test_heading_path_uses_the_file_type():
    d = Doc("a.adoc", ["= G", "== V1", "x"])
    assert d.heading_path(3) == ["G", "V1"]


# --- HTML ----------------------------------------------------------------


def test_html():
    d = _html_to_doc("<nav>menu</nav><main><h2>Limits</h2><p>Max <code>max_size</code> is 5.</p></main>", "p")
    assert "menu" not in d.text and "## Limits" in d.text and "`max_size`" in d.text


def test_html_keeps_navigation_links_for_crawling():
    d = _html_to_doc("<nav><a href='b.html'>B</a></nav><main><p>text</p></main>", "p")
    assert d.links == ["b.html"]


def test_html_with_several_articles_is_read_whole():
    d = _html_to_doc(
        "<body>" + "".join(f"<article>Limit number {i} is {i}.</article>" for i in range(4)) + "</body>", "p"
    )
    assert all(f"number {i}" in d.text for i in range(4))


def test_html_lines_map_back_to_the_source():
    html = (
        "<html>\n<head>\n<title>t</title>\n</head>\n<body>\n<nav>\nmenu\n</nav>\n<main>\n<h1>Limits</h1>\n"
        "<p>\nThe limit\nis 5.</p>\n<ul><li>one</li>\n<li>two</li></ul>\n<pre>\na = 1\n  b = 2\n</pre>\n</main>\n</body></html>"
    )
    d = _html_to_doc(html, "p")
    source = html.split("\n")
    for n, line in enumerate(d.lines, 1):
        for word in ("Limits", "one", "two", "a = 1", "b = 2", "The limit"):
            if word in line:
                assert word in source[d.source_line(n) - 1]
    assert "  b = 2" in d.lines  # indentation of code survives
    assert not any("\ue000" <= c <= "\uf8ff" for c in d.text)


# --- files ---------------------------------------------------------------


def test_load_folder_and_errors(tmp_path):
    (tmp_path / "a.md").write_text("hi", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "b.md").write_text("no", encoding="utf-8")
    assert [d.name for d in load([str(tmp_path), str(tmp_path / "a.md")])] == ["a.md"]
    with pytest.raises(LoadError):
        load([str(tmp_path / "missing")])


def test_encodings(tmp_path):
    for name, codec in (("u16.md", "utf-16"), ("bom.md", "utf-8-sig"), ("win.md", "cp1252")):
        (tmp_path / name).write_bytes("# Café\r\nx".encode(codec))
        assert load([str(tmp_path / name)])[0].lines == ["# Café", "x"]
    (tmp_path / "l2.html").write_bytes('<meta charset="iso-8859-2"><p>Łódź</p>'.encode("iso-8859-2"))
    assert "Łódź" in load([str(tmp_path / "l2.html")])[0].text


def test_binary_file_is_refused(tmp_path):
    (tmp_path / "m.pdf").write_bytes(b"%PDF-1.7\nhello")
    (tmp_path / "x.md").write_bytes(b"ab\0\0cd")
    for name in ("m.pdf", "x.md"):
        with pytest.raises(LoadError, match="not a text file"):
            load([str(tmp_path / name)])


def test_binary_file_in_a_folder_is_reported_and_skipped(tmp_path):
    (tmp_path / "a.md").write_text("hi", encoding="utf-8")
    (tmp_path / "x.txt").write_bytes(b"ab\0\0cd")
    warnings = []
    assert [d.name for d in load([str(tmp_path)], warnings=warnings)] == ["a.md"]
    assert len(warnings) == 1 and "x.txt" in warnings[0]


def test_names_are_unique(tmp_path, monkeypatch):
    for p in ("packages/docs", "docs"):
        (tmp_path / p).mkdir(parents=True)
        (tmp_path / p / "README.md").write_text(p, encoding="utf-8")
    (tmp_path / "README.md").write_text("root", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    names = [d.name for d in load(["packages", "docs", "README.md"])]
    assert len(names) == len(set(names)) == 3


# --- links ---------------------------------------------------------------


def broken(tmp_path, **files):
    for name, text in files.items():
        (tmp_path / f"{name}.md").write_text(text, encoding="utf-8")
    return [(b.target, b.reason) for b in check_links(load([str(tmp_path)]))]


def test_links(tmp_path):
    assert broken(
        tmp_path,
        a="# One\n[ok](b.md#two-words) [bad](b.md#nope) [gone](c.md) [self](#one) [web](https://x.y/z)\n`[code](d.md)`",
        b="## Two words",
    ) == [("b.md#nope", "no such heading"), ("c.md", "file does not exist")]


@pytest.mark.parametrize(
    "text",
    [
        "````\n```\n[x](no.md)\n```\n````",
        "[x](releases/v1.2)",
        "## Title { #custom }\n[x](#custom)",
        "## Title {: #custom .wide }\n[x](#custom)",
        "A long title\n---\n\n[x](#a-long-title)",
    ],
)
def test_correct_links_are_not_reported(tmp_path, text):
    assert broken(tmp_path, a=text) == []


def test_links_after_a_one_line_code_span_are_checked(tmp_path):
    assert broken(tmp_path, a="```npm i```\n\n[x](no.md)") == [("no.md", "file does not exist")]


# --- web -----------------------------------------------------------------


@pytest.fixture
def web(monkeypatch):
    """A fake web: {url: links, or an exception, or (final url, links)}."""

    def install(pages):
        got = []

        def fetch(url):
            got.append(url)
            page = pages[url]
            if isinstance(page, Exception):
                raise page
            final, links = page if isinstance(page, tuple) else (url, page)
            return Doc(url, ["text"], url=final, links=links)

        monkeypatch.setattr(load_module, "_fetch", fetch)
        return got

    return install


@pytest.mark.parametrize("start", ["https://e.com", "https://e.com/"])
def test_crawl_of_a_bare_host_stays_on_it(web, start):
    got = web({start: ["https://other.org/a", "https://e.com.evil.org/", "//other.org/b", "/b"], "https://e.com/b": []})
    load([start], 9)
    assert got == [start, "https://e.com/b"]


def test_crawl_treats_a_top_level_path_as_a_folder(web):
    got = web({"https://e.com/docs": ["/blog", "/docs/a", "/docsother/a"], "https://e.com/docs/a": []})
    load(["https://e.com/docs"], 9)
    assert got == ["https://e.com/docs", "https://e.com/docs/a"]


def test_crawl_covers_siblings_of_a_page(web):
    got = web({"https://e.com/docs/a.html": ["b.html", "../c.html"], "https://e.com/docs/b.html": []})
    load(["https://e.com/docs/a.html"], 9)
    assert got == ["https://e.com/docs/a.html", "https://e.com/docs/b.html"]


def test_crawl_follows_a_redirected_start_and_drops_pages_that_leave(web):
    web(
        {
            "http://e.com/docs/": ("https://www.e.com/docs/", ["a", "b"]),
            "https://www.e.com/docs/a": [],
            "https://www.e.com/docs/b": ("https://login.org/", []),
        }
    )
    assert [d.url for d in load(["http://e.com/docs/"], 9)] == ["https://www.e.com/docs/", "https://www.e.com/docs/a"]


def test_crawl_reports_pages_it_could_not_read(web):
    web({"https://e.com/d/": ["a", "b"], "https://e.com/d/a": LoadError("503"), "https://e.com/d/b": []})
    warnings = []
    assert len(load(["https://e.com/d/"], 9, warnings)) == 2
    assert len(warnings) == 1 and "503" in warnings[0]


def test_crawl_does_not_call_a_dead_link_an_incomplete_check(web):
    web({"https://e.com/d/": ["a"], "https://e.com/d/a": load_module.NotADocument("404")})
    warnings, notes = [], []
    load(["https://e.com/d/"], 9, warnings, notes.append)
    assert not warnings and "404" in notes[0]


@pytest.fixture
def site():
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            code = 404 if "gone" in self.path else 503 if "busy" in self.path else 200
            self.send_response(code)
            self.send_header("content-type", "text/plain; charset=" + ("nonsense" if "odd" in self.path else "utf-8"))
            self.send_header("content-length", "99" if "cut" in self.path else "4")
            self.end_headers()
            self.wfile.write(b"text")

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    srv.server_close()


def test_fetch_copes_with_odd_pages(site):
    for path in ("/my page.html", "/caf\u00e9", "/a%20b", "/odd"):
        assert load_module._fetch(site + path).lines == ["text"]
    for path in ("/cut", "/busy"):
        with pytest.raises(LoadError) as e:
            load_module._fetch(site + path)
        assert not isinstance(e.value, load_module.NotADocument)
    with pytest.raises(load_module.NotADocument):
        load_module._fetch(site + "/gone")


def test_huge_pages_are_refused(site, monkeypatch):
    monkeypatch.setattr(load_module, "MAX_PAGE", 3)
    with pytest.raises(LoadError, match="too large"):
        load_module._fetch(site)


# --- images --------------------------------------------------------------


@pytest.mark.parametrize(
    "name, text, found",
    [
        ("a.md", "x\n![Flow](img/flow.png) and ![a [b]](two.png)", [(2, "img/flow.png"), (2, "two.png")]),
        ("a.md", "![Flow][flow]\n\n[flow]: flow.png", [(1, "flow")]),
        ("a.md", "<img\n  src='flow.png'\n  alt='Flow'>", [(1, "flow.png")]),
        ("a.md", "```mermaid\nA-->B\n```\n`![x](y.png)`\n```\n![x](y.png)\n```", []),
        ("a.md", "![build](https://img.shields.io/x.svg) <img src='line.png' alt=''>", []),
        (
            "a.rst",
            ".. image:: a.png\n   :alt: A\n\n.. |b| image:: b.png\n\n  .. figure:: c.png",
            [(1, "a.png"), (4, "b.png"), (6, "c.png")],
        ),
        ("a.adoc", "image::a.png[A]\ntext image:b.png[B]", [(1, "a.png"), (2, "b.png")]),
    ],
)
def test_images_are_listed(name, text, found):
    assert Doc(name, text.split("\n")).images() == found


def test_html_image_descriptions_and_diagram_text_are_kept():
    d = _html_to_doc(
        '<main><p>Intro text.</p>\n<h2>Flow <img src="a.png" alt="Limit is 5"></h2>\n<table><tr><td><img src="b c.png"></td></tr></table>\n'
        '<svg><style>x</style><text>Port</text><g><text>6380</text></g></svg>\n<img src="line.png" alt="">\n'
        '<img src="data:image/png;base64,AAAA" alt="Chart">\n<svg><path d="M0"/></svg></main>',
        "p",
    )
    assert "Limit is 5" in d.text and "Port; 6380" in d.text and "AAAA" not in d.text
    assert [(d.source_line(n), t) for n, t in d.images()] == [
        (2, "a.png"),
        (3, "b%20c.png"),
        (4, "inline-svg"),
        (6, "inline-image"),
    ]


def test_long_lines_do_not_hang():
    start = time.time()
    for kind in ("md", "adoc", ""):
        headings(["# a" + " " * 50_000 + "b", "= a" + " " * 50_000 + "b"], kind)
    assert time.time() - start < 2
    assert headings(["## A title ##  ", "# C#", "#"], "md") == [(1, 2, "A title"), (2, 1, "C#")]


def test_links_out_of_the_folder_are_not_followed(tmp_path):
    """Somebody else's folder could otherwise send any file of this computer to the model."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "secret").write_text("key", encoding="utf-8")
    (tmp_path / "docs" / "a.md").write_text("# A", encoding="utf-8")
    try:
        (tmp_path / "docs" / "b.md").symlink_to(tmp_path / "secret")
        (tmp_path / "docs" / "c.md").symlink_to(tmp_path / "docs" / "a.md")
    except OSError:
        pytest.skip("symbolic links need extra rights on Windows")
    warnings = []
    assert [d.text for d in load([str(tmp_path / "docs")], warnings=warnings)] == ["# A"]
    assert len(warnings) == 1 and "b.md" in warnings[0]


@pytest.mark.parametrize("target", ["%00.md", "a" * 400 + ".md"])
def test_impossible_link_targets(tmp_path, target):
    (tmp_path / "a.md").write_text(f"[x]({target})", encoding="utf-8")
    assert [b.reason for b in check_links(load([str(tmp_path / "a.md")]))] == ["file does not exist"]
