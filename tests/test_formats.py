"""What each format module understands."""

import time

import pytest

from docsistent.document import Doc
from docsistent.formats import HTML


def headings(lines, suffix="txt"):
    return Doc(f"x.{suffix}", lines).markup.headings(lines)


def page(html):
    c = HTML.read(html.encode())
    return Doc("page.html", c.lines, links=c.links, linemap=c.linemap, markup=c.markup)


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
    d = page("<nav>menu</nav><main><h2>Limits</h2><p>Max <code>max_size</code> is 5.</p></main>")
    assert "menu" not in d.text and "## Limits" in d.text and "`max_size`" in d.text


def test_html_keeps_navigation_links_for_crawling():
    d = page("<nav><a href='b.html'>B</a></nav><main><p>text</p></main>")
    assert d.links == ["b.html"]


def test_html_with_several_articles_is_read_whole():
    d = page("<body>" + "".join(f"<article>Limit number {i} is {i}.</article>" for i in range(4)) + "</body>")
    assert all(f"number {i}" in d.text for i in range(4))


def test_html_lines_map_back_to_the_source():
    html = (
        "<html>\n<head>\n<title>t</title>\n</head>\n<body>\n<nav>\nmenu\n</nav>\n<main>\n<h1>Limits</h1>\n"
        "<p>\nThe limit\nis 5.</p>\n<ul><li>one</li>\n<li>two</li></ul>\n<pre>\na = 1\n  b = 2\n</pre>\n</main>\n</body></html>"
    )
    d = page(html)
    source = html.split("\n")
    for n, line in enumerate(d.lines, 1):
        for word in ("Limits", "one", "two", "a = 1", "b = 2", "The limit"):
            if word in line:
                assert word in source[d.source_line(n) - 1]
    assert "  b = 2" in d.lines  # indentation of code survives
    assert not any("\ue000" <= c <= "\uf8ff" for c in d.text)


# --- images --------------------------------------------------------------


@pytest.mark.parametrize(
    "name, text, found",
    [
        ("a.md", "x\n![Flow](img/flow.png) and ![a [b]](two.png)", [(2, "img/flow.png"), (2, "two.png")]),
        ("a.md", "![Flow][flow]\n\n[flow]: flow.png", [(1, "flow.png")]),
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
    d = page(
        '<main><p>Intro text.</p>\n<h2>Flow <img src="a.png" alt="Limit is 5"></h2>\n<table><tr><td><img src="b c.png"></td></tr></table>\n'
        '<svg><style>x</style><text>Port</text><g><text>6380</text></g></svg>\n<img src="line.png" alt="">\n'
        '<img src="data:image/png;base64,AAAA" alt="Chart">\n<svg><path d="M0"/></svg></main>'
    )
    assert "Limit is 5" in d.text and "Port; 6380" in d.text and "AAAA" not in d.text
    assert [(d.source_line(n), t) for n, t in d.images()] == [
        (2, "a.png"),
        (3, "b%20c.png"),
        (4, "inline-svg"),
        (6, "inline-image-1"),
    ]


def test_long_lines_do_not_hang():
    start = time.time()
    for kind in ("md", "adoc", "txt"):
        headings(["# a" + " " * 50_000 + "b", "= a" + " " * 50_000 + "b"], kind)
    assert time.time() - start < 2
    assert headings(["## A title ##  ", "# C#", "#"], "md") == [(1, 2, "A title"), (2, 1, "C#")]
