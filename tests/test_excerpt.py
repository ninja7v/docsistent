"""Quotes shown in their surroundings."""

import json
from itertools import pairwise

import pytest

from docsistent.document import Doc, locate
from docsistent.excerpt import WIDTH, columns, excerpt
from docsistent.load import load
from docsistent.pipeline import Checker, Evidence, Finding, Result
from docsistent.report import FORMATS


def marked(shown):
    """The text above the ^^^^."""
    out = []
    for above, below in pairwise(shown):
        if "^" in below and not below.replace("^", "").strip(" |"):
            out.append(above[below.index("^") : below.rindex("^") + 1])
    return out


def test_the_quote_is_marked_between_its_neighbours():
    doc = Doc("a.md", ["# Ports", "", "The default port is 26379 here.", "", "Change it.", "More."])
    assert excerpt(doc, 3, 3, "port is 26379") == [
        "  1 | # Ports",
        "> 3 | The default port is 26379 here.",
        "    |             ^^^^^^^^^^^^^",
        "  5 | Change it.",
    ]


def test_nothing_is_marked_when_everything_is_quoted():
    assert not marked(excerpt(Doc("a.md", ["one", "- **two**", "three"]), 2, 2, "two"))
    assert excerpt(Doc("a.md", ["one", "two", "three"]), 2, 2, "two") == ["  1 | one", "> 2 | two", "  3 | three"]


@pytest.mark.parametrize(
    "line, quote, want",
    [
        ("Use **port** `80` now", "port 80", "port** `80"),  # markup left out
        ("It\u2019s 5 \u2013 9 units", "it's 5 - 9", "It\u2019s 5 \u2013 9"),  # typography and case
        ("delay \u2265 90% of all", "\u2265 90%", "\u2265 90%"),
        ("a (b+c)* d", "(b+c)*", "(b+c)*"),
    ],
)
def test_quotes_that_differ_in_form_are_marked(line, quote, want):
    assert marked(excerpt(Doc("a.md", [line]), 1, 1, quote)) == [want]


def test_a_quote_can_go_over_lines():
    shown = excerpt(Doc("a.md", ["The limit", "is", "", "five units."]), 1, 4, "limit is five")
    assert marked(shown) == ["limit", "is", "five"]


def test_of_a_long_line_only_the_part_around_the_quote_is_shown():
    line = "word " * 200 + "the limit is five " + "word " * 200
    shown = excerpt(Doc("a.md", [line, "next " * 100]), 1, 1, "limit is five")
    assert "".join(marked(shown)).replace(" ", "") == "limitisfive"
    assert len(shown) <= 6 and all(columns(x) <= WIDTH + 20 for x in shown)
    assert "... " in shown[0] and shown[-1].endswith(" ...")


def test_marks_stay_below_wide_characters_and_control_characters_are_removed():
    above, below = excerpt(Doc("a.md", ["\u9ed8\u8ba4\u7aef\u53e3 port\x1b[31m 80"]), 1, 1, "80")
    assert columns(above[: above.index("80")]) == below.index("^") and "\x1b" not in above


def test_other_quotes_of_the_finding_are_not_repeated_as_context():
    doc = Doc("a.md", ["one", "two", "three"])
    assert excerpt(doc, 2, 2, "two", {2, 3}) == ["  1 | one", "> 2 | two"]


def test_pages_have_no_line_numbers():
    doc = Doc("a.pdf", ["first", "limit is 5"], linemap=[1, 2], unit="page")
    assert excerpt(doc, 2, 2, "limit is 5") == ["   | first", ">  | limit is 5"]


def test_no_excerpt_without_text():
    assert excerpt(Doc("a.md", []), 1, 1, "x") == [] and excerpt(Doc("a.md", ["", ""]), 1, 2, "x") == []


def test_only_reports_for_people_have_excerpts():
    doc = Doc("a.md", ["before", "```` limit is 5 now", "after"], linemap=[10, 20, 30])
    checker = Checker(None)
    checker.by_name = {"a.md": doc}
    f = Finding([Evidence("a.md", 2, 2, "limit is 5")], {"reader"}, "", verdict="gap", severity="low", title="T")
    f.evidence = [checker._shown(e, f) for e in f.evidence]
    r = Result([doc], findings=[f])
    assert "a.md:20\n      10 | before\n    > 20 | ```` limit is 5 now\n" in FORMATS["text"](r)
    assert "`````text\n  10 | before\n" in FORMATS["md"](r)  # the document cannot end the block
    assert "excerpt" not in json.loads(FORMATS["json"](r))["findings"][0]["evidence"][0]
    assert "before" not in FORMATS["sarif"](r)


def test_a_quote_is_not_marked_inside_a_longer_number():
    above, below = excerpt(Doc("a.md", ["Not port 8080 but port 80 is used"]), 1, 1, "port 80")
    assert above[below.index("^") :].startswith("port 80 is")


def test_the_text_cannot_turn_its_direction_around():
    assert excerpt(Doc("a.md", ["a\u202eb\u2066c\u2028d"]), 1, 1, "zzz") == ["> 1 | a b c d"]


def test_lines_of_web_pages_are_those_of_the_source(tmp_path):
    page = "<html><body>\n<h1>Ports</h1>\n\n<p>The port is <b>80</b> by default.</p>\n<p>Bye.</p></body></html>"
    (tmp_path / "a.html").write_text(page, encoding="utf-8")
    (doc,) = load([str(tmp_path / "a.html")])
    at = locate(doc, "port is 80")
    shown = excerpt(doc, *at, "port is 80")
    assert any(x.startswith("> 4 |") for x in shown) and len(marked(shown)) == 1
