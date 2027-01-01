import pytest

from docsistent import cli
from docsistent import prompts as P
from docsistent.document import Doc
from docsistent.errors import NoOdds, Unavailable
from docsistent.llm import LLMError
from docsistent.pairs import holds, pairs, statements, suspicious
from docsistent.pipeline import BILLED_CHARS, Checker, Evidence, Finding, TooLarge, merge, small_size

DOCS = [
    Doc(
        "a.md",
        [
            "# Mail server",
            "The mail server keeps deleted messages for 30 days. Users can restore them from the trash folder.",
            "Backups of the database run every night at two.",
        ],
    ),
    Doc(
        "b.md",
        [
            "The mail server keeps deleted messages for 10 days.",
            "An administrator creates new accounts in the console.",
            "Backups of the database run every night at two.",
        ],
    ),
]


class Model:
    """Says that statements with these two numbers conflict."""

    max_calls = None

    def __init__(self, odds=True, broken=(), said=()):
        self.gives_odds, self.broken, self.said = odds, broken, said
        self.rated, self.asked = [], []

    def odds(self, system, prompt):
        if any(x in prompt for x in self.broken):
            raise LLMError("boom")
        self.rated.append(prompt)
        return 5.0 if "30 days" in prompt and "10 days" in prompt else -5.0

    def ask(self, system, prompt, schema, effort="medium", stage="", model=None):
        if system == P.READ:
            return {"findings": []}
        if system == P.PLAIN:
            said = self.said if "Messages are kept" in prompt else []
            return {"contradictions": [{"sentences": s, "explanation": "because"} for s in said]}
        if system == P.JUDGE:
            return {"verdict": "contradiction", "severity": "low", "title": "t", "explanation": "e", "suggestion": "s"}
        if system == P.FORMALISE:
            return {"variables": [], "rules": []}
        if system == P.ALL:
            return {"reason": "", "all_can_be_true": "C starts before A" not in prompt}
        assert system == P.PAIRS
        self.asked.append(prompt)
        out = []
        for n, pair in enumerate(prompt.split("\n\n"), 1):
            clash = "30 days" in pair and "10 days" in pair
            out.append({"pair": n, "difference": "days", "same_subject": True, "both_can_be_true": not clash})
        return {"pairs": [*out, {"pair": 99, "difference": "", "same_subject": True, "both_can_be_true": False}]}


def test_statements_are_sentences_with_their_line():
    said = statements(DOCS[:1])
    assert [(s.line, s.text.split()[0]) for s in said] == [(2, "The"), (2, "Users"), (3, "Backups")]


def test_similar_statements_come_first_and_copies_are_left_out():
    said = statements(DOCS)
    found = [{said[a].text, said[b].text} for a, b in pairs(said)]
    assert found[0] == {
        "The mail server keeps deleted messages for 30 days.",
        "The mail server keeps deleted messages for 10 days.",
    }
    assert all(len(x) == 2 for x in found)


def test_pairs_without_statements():
    assert pairs([]) == [] and suspicious(Model(), [Doc("a.md", ["# Title"])]) == []


@pytest.mark.parametrize("odds", [True, False])
def test_the_conflicting_pair_is_found(odds):
    model = Model(odds)
    (found,) = suspicious(model, DOCS)
    assert {(found.a.doc, found.a.line), (found.b.doc, found.b.line)} == {("a.md", 2), ("b.md", 1)}
    assert bool(model.rated) is odds
    asked = sum(x.count("Pair ") for x in model.asked)
    assert asked < len(model.rated) if odds else asked == len(pairs(statements(DOCS)))


def test_small_model_mode_reports_what_only_the_pairs_show():
    res = Checker(Model(), small=True).run(DOCS)
    (f,) = res.findings
    assert {e.doc for e in f.evidence} == {"a.md", "b.md"} and not res.warnings
    assert not Checker(Model()).run(DOCS).findings


def test_suspicions_from_reading_are_asked_again():
    """The model suspects two things in one document, and only one of them holds without the suspicion."""
    days, bigger = "Messages are kept for 30 days.", "Nobody keeps messages longer than 10 days."
    doc = Doc("c.md", [f"{days} Users like this. {bigger}", "The console is blue."])
    model = Model(said=[[days, bigger], [days, "The console is blue."], ["Users like this."], ["not in the text"]])
    res = Checker(model, small=True).run([doc])
    (f,) = res.findings
    assert [e.quote for e in f.evidence] == [days, bigger]
    again = model.asked[-1]
    assert "because" not in again


def test_the_whole_sentence_is_compared():
    doc = Doc("c.md", ["It is off. The cache is never used on Windows, except in tests."])
    checker = Checker(Model())
    checker.by_name = {"c.md": doc}
    assert checker._passage(Evidence("c.md", 1, 1, "cache is never used")) == (
        "The cache is never used on Windows, except in tests."
    )


def test_failed_comparisons_are_reported():
    res = Checker(Model(broken=["Backups"]), small=True).run(DOCS)
    assert len(res.findings) == 1
    assert any("comparison calls failed" in w for w in res.warnings)


def test_a_large_check_with_a_key_needs_agreement():
    docs = [*DOCS, Doc("big.md", ["x" * 80] * (BILLED_CHARS // 80 + 1))]
    model = Model()
    with pytest.raises(TooLarge, match="accept-cost"):
        Checker(model, small=True, billed="SOME_KEY").run(docs)
    assert not model.asked and not model.rated


def test_dry_run_tells_what_a_small_model_gets(tmp_path, capsys):
    for d in DOCS:
        (tmp_path / d.name).write_text("\n".join(d.lines), encoding="utf-8")
    found = small_size(DOCS).pairs
    assert found
    assert cli.main([str(tmp_path), "--dry-run", "--backend", "ollama", "--model", "m"]) == 0
    assert f"2 short readings and {found} pairs" in capsys.readouterr().out
    assert cli.main([str(tmp_path), "--dry-run", "--backend", "ollama", "--model", "m", "--no-small-model"]) == 0
    assert "large call" in capsys.readouterr().out


def test_sentences_go_on_in_the_next_line():
    lines = [
        "# A title that is longer than the forty characters needed",
        "The mail server keeps all of the deleted messages for",
        "30 days. Then they",
        "are gone for everybody who used the server.",
        "- a list item that is rather long and goes on and on",
        "  in the next line",
        "- another item in the same list of things",
        "",
        "```",
        "a long line of code without an end that is here",
        "another line of code which is separate",
        "```",
        "| timeout of the client in the table | 10 s |",
        "| retries of the client in the table | 3 |",
    ]
    said = [(s.line, s.end, s.text) for s in statements([Doc("a.md", lines)])]
    assert said == [
        (1, 1, lines[0]),
        (2, 3, "The mail server keeps all of the deleted messages for 30 days."),
        (3, 4, "Then they are gone for everybody who used the server."),
        (5, 6, "- a list item that is rather long and goes on and on in the next line"),
        (7, 7, lines[6]),
        (10, 10, lines[9]),
        (11, 11, lines[10]),
        (13, 13, lines[12]),
        (14, 14, lines[13]),
    ]


def test_lists_without_bullets_are_not_joined():
    lines = [
        "2006 Bronze in the World Championship in Amsterdam",
        "2007 Gold in the National Championship",
        "2008 Gold",
    ]
    lines += ["2009 Silver in the European Championship in Wetzlar, in the heaviest class"]
    assert [s.text for s in statements([Doc("a.txt", lines)])] == [lines[0], lines[1], lines[3]]


def test_languages_without_spaces():
    docs = [
        Doc("a.md", ["服务器保留已删除的邮件三十天。用户可以恢复它们。"]),
        Doc("b.md", ["控制台的颜色是蓝色的。服务器保留已删除的邮件十天。"]),
    ]
    said = statements(docs)
    assert len(said) == 4
    a, b = pairs(said)[0]
    assert {said[a].text, said[b].text} == {"服务器保留已删除的邮件三十天。", "服务器保留已删除的邮件十天。"}


def test_copies_do_not_take_the_place_of_a_contradiction():
    texts = ["Deleted mail stays on the server for 30 days.", "Deleted mail stays on the server for 10 days."]
    said = statements([Doc(f"{n}.md", ["Deleted mail stays on the server.", texts[n % 2]]) for n in range(8)])
    assert set(texts) in [{said[a].text, said[b].text} for a, b in pairs(said)]


def test_all_pairs_are_asked_about_if_the_model_gives_no_odds():
    class Silent(Model):
        def odds(self, system, prompt):
            raise NoOdds("neither")

    model = Silent()
    assert len(suspicious(model, DOCS)) == 1
    assert sum(x.count("Pair ") for x in model.asked) == len(pairs(statements(DOCS)))


def test_more_than_two_statements_can_be_impossible_together():
    order = ["A starts before B.", "B starts before C."]
    assert holds(Model(), [*order, "C starts before A."]) and not holds(Model(), [*order, "A starts before C."])
    assert not holds(Model(), ["A starts before B."])
    late = ["One.", "Two.", "It is 30 days.", "Three.", "It is 10 days."]
    assert holds(Model(), late)


def test_suspicions_that_could_not_be_asked_about_again_are_reported():
    class Stops(Model):
        def ask(self, system, *a, **k):
            if system == P.PAIRS:
                raise Unavailable("the limit is reached")
            return super().ask(system, *a, **k)

    days, bigger = "Messages are kept for 30 days.", "Nobody keeps messages longer than 10 days."
    res = Checker(Stops(said=[[days, bigger]]), small=True).run([Doc("c.md", [days, bigger])])
    assert res.stopped and not res.findings
    assert [[e.quote for e in f.evidence] for f in res.unjudged] == [[days, bigger]]


def test_misquoted_sentences_are_found_in_the_whole_part():
    lines = [
        "Messages are kept for 30 days.",
        *["The console is blue."] * 50,
        "Nobody keeps messages longer than 10 days.",
    ]
    model = Model(said=[[lines[0], "Nobody keeps messages longer then 10 days."]])
    (f,) = Checker(model, small=True).run([Doc("c.md", lines)]).findings
    assert [(e.line, e.quote) for e in f.evidence] == [(1, lines[0]), (52, lines[-1])]


def test_two_contradictions_in_one_line_stay_apart():
    said = ["The red cat is big.", "The red cat is small.", "The blue dog is old.", "The blue dog is young."]
    checker = Checker(Model())
    checker.by_name = {"c.md": Doc("c.md", [" ".join(said)])}
    found = [Finding([Evidence("c.md", 1, 1, x) for x in said[n : n + 2]], {"reader"}, str(n)) for n in (0, 2)]
    again = Finding([Evidence("c.md", 1, 1, x) for x in ("red cat is big", said[1])], {"reader"}, "again")
    assert len(merge([*found, again], checker._said)) == 2


def test_many_calls_need_a_limit_unless_they_are_local(monkeypatch):
    monkeypatch.setattr("docsistent.pipeline.SMALL_CALLS", small_size(DOCS).calls - 1)
    model = Model(odds=False)
    with pytest.raises(TooLarge, match="max-calls"):
        Checker(model, small=True).run(DOCS)
    assert not model.asked
    model.max_calls = 5000
    assert Checker(model, small=True).run(DOCS).findings
    assert Checker(Model(), small=True).run(DOCS).findings


def test_dry_run_with_a_small_model_counts_everything_else_too(tmp_path, capsys):
    (tmp_path / "a.md").write_text("word " * 20_000, encoding="utf-8")
    args = [str(tmp_path), "--dry-run", "--backend", "ollama", "--model", "m", "--mode", "deep"]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "Deep mode adds" in out and "1 short readings" not in out
