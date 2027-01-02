import json

import pytest

from docsistent import prompts as P
from docsistent.document import Doc, locate
from docsistent.llm import LLMError, Unavailable
from docsistent.logic import Conflict, Rule, Theory, Var
from docsistent.pipeline import Checker, Claim, Evidence, Finding, Result, TooLarge, merge
from docsistent.related import Index
from docsistent.report import FORMATS, basis, markdown, text

DOCS = [
    Doc("a.md", ["# Client", "The default timeout is 30 seconds."]),
    Doc("b.md", ["# Reference", "`timeout` defaults to 60 seconds."]),
]


class Fake:
    """Answers by prompt type; `fail` names prompts that raise."""

    gives_odds = False

    def __init__(self, second="timeout == 60", verdict="contradiction", fail=(), prove=True):
        self.second, self.verdict, self.fail, self.prove, self.seen = second, verdict, fail, prove, []
        self.models = []

    def ask(self, system, prompt, schema, effort="medium", stage="", model=None):
        self.seen.append(system)
        self.models.append(model)
        if system in self.fail:
            raise LLMError("boom")
        if system == P.EXTRACT:
            a = "a.md" in prompt
            return {
                "claims": [
                    {
                        "line": 2,
                        "quote": "default timeout is 30 seconds" if a else "timeout defaults to 60 seconds",
                        "statement": "s",
                    },
                    {"line": 2, "quote": "invented words", "statement": "x"},
                ]
            }
        if system == P.GROUP:
            return {"groups": [{"topic": "timeout", "claims": [1, 2, 99]}]}
        if system == P.FORMALISE:
            if "Passage:" in prompt and not self.prove:
                return {"variables": [], "rules": []}
            then = "timeout = 60" if "previous translation" not in prompt else "timeout == 60"
            return {
                "variables": [{"name": "timeout", "sort": "int", "values": [], "closed": False, "meaning": "s"}],
                "rules": [
                    {"claim": 1, "when": "True", "then": "timeout == 30"},
                    {"claim": 2, "when": "True", "then": then},
                ],
            }
        if system == P.RETRANSLATE:
            return {
                "rules": [
                    {"claim": 1, "when": "True", "then": "timeout == 30"},
                    {"claim": 2, "when": "True", "then": self.second},
                ]
            }
        if system == P.READ:
            return {
                "findings": [
                    {
                        "explanation": "differ",
                        "evidence": [
                            {"document": "a.md", "line": 2, "quote": "timeout is 30 seconds"},
                            {"document": "b.md", "line": 2, "quote": "defaults to 60 seconds"},
                        ],
                    },
                    {"explanation": "made up", "evidence": [{"document": "a.md", "line": 1, "quote": "Client"}]},
                ]
            }
        if system == P.SAME:
            return {"duplicates": [[1, 2, 7]]}
        return {"verdict": self.verdict, "severity": "medium", "title": "t", "explanation": "e", "suggestion": "s"}


def test_standard_mode_reads_then_proves():
    llm = Fake()
    (f,) = Checker(llm).run(DOCS).findings
    assert f.sources == {"reader"} and P.EXTRACT not in llm.seen
    assert [(e.doc, e.line) for e in f.evidence] == [("a.md", 2), ("b.md", 2)]


def test_proof_translation_does_not_reveal_the_suspicion():
    prompts = []

    class Spy(Fake):
        def ask(self, system, prompt, schema, *a, **k):
            prompts.append((system, prompt))
            if system == P.FORMALISE:
                return {
                    "variables": [
                        {"name": "t", "sort": "int", "values": [], "closed": False, "meaning": "wait in ```\nseconds"}
                    ],
                    "rules": [
                        {"claim": 1, "when": "True", "then": "t == 30"},
                        {"claim": 2, "when": "True", "then": "t == 60"},
                    ],
                }
            return super().ask(system, prompt, schema, *a, **k)

    result = Checker(Spy()).run(DOCS)
    (f,) = result.findings
    assert f.proved and f.smt2 and f.evidence[1].rules == ["True -> t == 60"]
    assert f.names == {"t": "wait in ``` seconds"} and "t: wait in" in text(result, verbose=True)
    assert "````text\nstatement 1: True -> t == 30\nstatement 2: True -> t == 60\n\nt: wait in" in markdown(result)
    assert not any("differ" in p for s, p in prompts if s == P.FORMALISE)


def test_unproved_finding_is_kept_and_labelled():
    (f,) = Checker(Fake(prove=False)).run(DOCS).findings
    assert not f.proved and "not confirmed" in FORMATS["text"](Checker(Fake(prove=False)).run(DOCS))


def test_deep_mode_merges_routes_and_repairs_bad_rules():
    res = Checker(Fake(), "deep").run(DOCS)
    (f,) = res.findings
    assert f.sources == {"solver", "reader"} and f.proved
    assert res.stats["claims_without_exact_quote"] == 2 and res.stats["rules_rejected"] == 0


def test_misquoted_evidence_shows_the_real_line():
    class Misquote(Fake):
        def ask(self, system, prompt, *a, **k):
            if system == P.READ:
                return {
                    "findings": [
                        {"explanation": "x", "evidence": [{"document": "a.md", "line": 2, "quote": near}]},
                        {"explanation": "w", "evidence": [{"document": "a.md", "line": 2, "quote": "wrong words"}]},
                        {"explanation": "y", "evidence": [{"document": "a.md", "line": 99, "quote": "wrong words"}]},
                        {"explanation": "z", "evidence": [{"document": "zzz", "line": 1, "quote": "wrong words"}]},
                    ]
                }
            return super().ask(system, prompt, *a, **k)

    near, notes = "the default timeout was 30 seconds", []
    (f,) = Checker(Misquote(), log=notes.append).run(DOCS).findings
    assert f.evidence[0].quote == "The default timeout is 30 seconds." and f.reason == "x"
    assert any(x.startswith("3 suspicions left out") for x in notes)


def test_misquoted_evidence_is_searched_around_the_line():
    lines = ["Intro.", "", "The limit is 5 files per user.", "Other text entirely.", "", "The end of it."]
    c = Checker(Fake())
    c.by_name = {"a.md": Doc("a.md", lines)}
    e = {"document": "a.md", "line": 6, "quote": "limit is 5 files for each user"}  # numbers are estimated
    assert c._evidence(e, Result([])).line == 3


def test_a_quote_is_found_although_the_document_is_named_wrongly():
    c = Checker(Fake())
    c.by_name = {
        "x/a.md": Doc("x/a.md", ["Nothing.", "The limit is 5 files."]),
        "x/b.md": Doc("x/b.md", ["The limit is 9 files.", "On both pages."]),
        "y/b.md": Doc("y/b.md", ["On both pages."]),
    }

    def place(document, quote):
        e = c._evidence({"document": document, "line": 1, "quote": quote}, Result([]))
        return e and (e.doc, e.line)

    assert place("y/a.md", "The limit is 5 files.") == ("x/a.md", 2)  # wrong folder
    assert place("y/b.md", "The limit is 9 files.") == ("x/b.md", 1)  # the folder of another file
    assert place("z/c.md", "On both pages.") is None  # which one?
    assert place("z/c.md", "5 files.") is None  # too short to be sure


def test_a_quote_that_is_nowhere_does_not_get_another_line_as_evidence():
    c = Checker(Fake())
    long = [f"word number {n}" for n in range(20)]  # more lines than a quote may have
    c.by_name = {"a.md": Doc("a.md", ["The limit is 5 files."]), "b.md": Doc("b.md", long)}
    for quote in (" ".join(long), "-" * 20):
        assert c._evidence({"document": "a.md", "line": 1, "quote": quote}, Result([])) is None


def test_reading_text_is_short_but_keeps_every_word():
    lines = [
        "# T",
        "",
        "",
        "a   b",
        "  code  x",
        "Contents . . . . . . . . 12",
        "=" * 60,
        *(f"line {n}" for n in range(12)),
    ]
    doc = Doc("a.md", lines)
    text = doc.compact(1, len(lines))
    assert text.startswith("1| # T\n\na b\n  code x\nContents ... 12\n===\nline 0")
    assert "\n13| line 5\n" in text and text.count("| ") == 2  # every tenth line that has text
    assert locate(doc, "Contents ... 12") == (6, 6) and locate(doc, "a b") == (4, 4)


def test_large_sets_are_read_so_every_pair_meets(monkeypatch):
    import docsistent.pipeline as pl

    monkeypatch.setattr(pl, "READ_CHARS", 1000)
    seen = []

    class R(Fake):
        def ask(self, system, prompt, *a, **k):
            seen.append(prompt)
            return {"findings": []}

    docs = [Doc(f"d{i}", ["x" * 90] * 4) for i in range(5)] + [Doc("big", [f"{n} " + "y" * 88 for n in range(20)])]
    Checker(R(), max_batches=99, compare="all").run(docs)
    names = [d.name for d in docs]
    assert all(any(f'"{a}"' in p and f'"{b}"' in p for p in seen) for a in names for b in names)
    # Every line of the oversized document is read.
    assert all(any(f"{n} yy" in p for p in seen) for n in range(20))


def test_a_huge_set_is_read_once_with_related_excerpts():
    colours = ["red", "green", "blue", "amber", "violet", "teal", "olive", "coral"]
    docs = [
        Doc(
            f"{c}/guide.md",
            [
                f"# The {c} engine",
                *(f"Text {c} {c}{n} about nothing else." for n in range(12)),
                "",
                "## Other",
                "",
                f"The {colours[i - 1]} engine retries {i} times before it stops.",
            ],
        )
        for i, c in enumerate(colours)
    ]
    seen = []

    class R(Fake):
        def ask(self, system, prompt, *a, **k):
            seen.append(prompt)
            return {"findings": []}

    size = 2000
    res = Checker(R(), max_batches=99, batch_chars=size).run(docs)
    assert res.stats["compared"] == "related excerpts"
    for i, c in enumerate(colours):
        (own,) = [p for p in seen if f'<document name="{c}/guide.md">' in p]  # read in full only once
        before, excerpts = own.split(P.EXCERPTS)
        assert f"{c}11 about" in before
        # What another document says about this engine comes along, with its line and its place.
        other = colours[(i + 1) % 8]
        assert f'<document name="{other}/guide.md" excerpts="yes">' in excerpts
        assert f"[section: The {other} engine > Other]" in excerpts and f"\nThe {c} engine retries" in excerpts
    assert all(len(p) < size * 2 for p in seen)


def test_the_cheaper_way_to_compare_is_chosen():
    def related(count, compare="auto"):
        docs = [Doc(f"{n}.md", [f"word{chr(97 + n)} text"] * 45) for n in range(count)]
        batches = Checker(None, batch_chars=1100, compare=compare).batches(docs)
        assert {c.doc.name for b in batches for c in b if not c.excerpt} == {d.name for d in docs}
        return any(c.excerpt for b in batches for c in b)

    assert not related(1) and not related(1, "related") and not related(4)
    assert related(8) and related(4, "related") and not related(8, "all")


def test_versions_of_a_document_do_not_hide_the_others():
    line = "The upload limit of the archive server is {} files per user and day, for every kind of account."
    versions = [Doc(f"v{n}.md", ["# Limits", line.format(5 + n // 3)]) for n in range(6)]
    other = Doc("faq.md", ["# Questions", "How many files can a user send to the archive server? The limit is 9."])
    index = Index([*versions, other])
    found = sorted(index.like(0, {0}))
    names = [index.chunks[m].doc.name for _, _, m in found]
    assert not {"v1.md", "v2.md"} & set(names)  # say the same, so they cannot contradict
    assert names[0] in ("v3.md", "v4.md", "v5.md") and names[1] == "faq.md"  # one version, then something else


def test_partial_failure_is_reported_and_total_failure_raises():
    class Half(Fake):
        def ask(self, system, prompt, *a, **k):
            if system == P.EXTRACT and "b.md" in prompt:
                raise LLMError("boom")
            return super().ask(system, prompt, *a, **k)

    assert "1 of 2 extraction" in Checker(Half(), "deep").run(DOCS).warnings[0]
    with pytest.raises(LLMError):
        Checker(Fake(fail=(P.READ,))).run(DOCS)


def test_grouping_large_sets_covers_every_pair(monkeypatch):
    import docsistent.pipeline as pl

    monkeypatch.setattr(pl, "CLAIMS_PER_GROUPING", 4)
    batches = []

    class G:
        def ask(self, system, prompt, *a, **k):
            batches.append({int(x.split(".")[0]) for x in prompt.splitlines()})
            return {"groups": []}

    claims = [pl.Claim(i, "a", i, i, "q", "s") for i in range(1, 8)]
    Checker(G()).group(claims, pl.Result([]))
    assert all(any({i, j} <= b for b in batches) for i in range(1, 8) for j in range(1, 8))


def ev(*lines):
    return [Evidence("a", n, n, "q") for n in lines]


def test_merged_findings_do_not_mix_their_logic():
    def found(rule, meaning, *lines):
        evidence = [Evidence("a", n, n, "q", [rule], True) for n in lines]
        return Finding(evidence, {"solver"}, rule, proved=True, names={"t": meaning})

    (f,) = merge([found("t == 1", "timeout", 1, 2), found("t == 5", "number of threads", 1, 2, 9)])
    assert f.names == {"t": "timeout"} and [e.rules for e in f.evidence] == [["t == 1"], ["t == 1"], []]


def test_deduplicate_keeps_the_proved_copy():
    import docsistent.pipeline as pl

    a, b, c = (
        Finding(ev(n), {s}, "", verdict="gap", proved=s == "solver")
        for n, s in ((1, "reader"), (2, "solver"), (3, "reader"))
    )
    assert Checker(Fake()).deduplicate([a, b, c], pl.Result([])) == [b, c]
    assert b.sources == {"solver", "reader"}


def test_merge_keeps_separate_problems_apart():
    got = merge(
        [Finding(ev(1, 2), {"reader"}, "x"), Finding(ev(1, 2, 3), {"solver"}, "y"), Finding(ev(1, 9), {"reader"}, "z")]
    )
    assert sorted(len(f.evidence) for f in got) == [2, 3]


@pytest.mark.parametrize("fmt", list(FORMATS))
def test_reports_render(fmt):
    out = FORMATS[fmt](Checker(Fake(), "deep").run(DOCS), True)
    assert "b.md" in out
    if fmt in ("json", "sarif"):
        json.loads(out)


def test_out_of_quota_stops_at_once():
    calls = []

    class Out:
        def ask(self, *a, **k):
            calls.append(1)
            raise Unavailable("limit")

    docs = [Doc(f"{i}.md", ["text"]) for i in range(50)]
    with pytest.raises(Unavailable):
        Checker(Out(), workers=2).extract(docs, Result(docs))
    assert len(calls) <= 4


def test_merge_keeps_every_reason_and_needs_two_shared_lines():
    (g,) = merge([Finding(ev(1, 2), {"reader"}, "first"), Finding(ev(1, 2), {"reader"}, "second")])
    assert "first" in g.reason and "second" in g.reason
    assert len(merge([Finding(ev(1), {"reader"}, "x"), Finding(ev(1, 2), {"reader"}, "y")])) == 2
    assert len(merge([Finding(ev(1, 1), {"reader"}, "x"), Finding(ev(1, 2), {"reader"}, "y")])) == 2


def test_failed_proof_keeps_the_finding():
    res = Checker(Fake(fail=(P.FORMALISE,))).run(DOCS)
    assert len(res.findings) == 1 and not res.findings[0].proved and "proof" in res.warnings[0]


@pytest.mark.parametrize(
    "rules",
    [
        [(1, "True", "t < 1 and t > 1")],  # a statement clashing with itself
        [(1, "t < 5", "a"), (2, "t > 5", "not a")],  # only a boundary gap
    ],
)
def test_unrelated_solver_results_do_not_prove_a_contradiction(rules):
    class L(Fake):
        def ask(self, system, prompt, *a, **k):
            if system == P.FORMALISE:

                def v(n, s):
                    return {"name": n, "sort": s, "values": [], "closed": False, "meaning": ""}

                return {
                    "variables": [v("t", "int"), v("a", "bool")],
                    "rules": [{"claim": c, "when": w, "then": t} for c, w, t in rules],
                }
            return {"duplicates": []} if system == P.SAME else super().ask(system, prompt, *a, **k)

    (f,) = [f for f in Checker(L()).run(DOCS).findings if len(f.evidence) == 2]
    assert not f.proved


def test_too_many_batches_is_refused_before_any_call(monkeypatch):
    llm = Fake()
    with pytest.raises(TooLarge):
        Checker(llm, passes=3, max_batches=2).run(DOCS)
    assert not llm.seen


def var(name, sort="int"):
    return {"name": name, "sort": sort, "values": [], "closed": False, "meaning": ""}


def test_deduplicate_keeps_the_most_serious_verdict():
    a = Finding(ev(1), {"reader"}, "", verdict="contradiction", severity="high")
    b = Finding(ev(2), {"solver"}, "", verdict="ambiguous", severity="low", proved=True)
    assert Checker(Fake()).deduplicate([a, b], Result([])) == [a]


def test_gap_is_not_proved_when_a_rule_was_rejected():
    class Gap(Fake):
        def ask(self, system, prompt, *a, **k):
            if system == P.FORMALISE:
                return {
                    "variables": [var("n"), var("b", "bool")],
                    "rules": [
                        {"claim": 1, "when": "n < 100", "then": "b"},
                        {"claim": 2, "when": "n > 100", "then": "not b"},
                        {"claim": 2, "when": "n = 100", "then": "b"},
                    ],
                }
            return super().ask(system, prompt, *a, **k)

    findings = Checker(Gap(verdict="gap")).run(DOCS).findings
    assert not any(f.proved for f in findings)


def test_rejected_rules_are_repaired_when_proving():
    assert Checker(Fake()).run(DOCS).findings[0].proved  # the first translation has a syntax error


def test_proof_names_only_the_statements_the_solver_saw():
    f = Finding([Evidence("a", n, n, "q", proved=True) for n in (1, 2)], {"solver"}, "s", kind="conflict", proved=True)
    (g,) = merge([f, Finding(ev(1, 2, 3), {"reader"}, "r")])
    assert [e.proved for e in g.evidence] == [True, True, False]
    assert "statements 1 and 2 of 3" in basis(g)


def test_overlap_is_not_presented_as_a_confirmed_conflict():
    f = Finding(ev(1, 2), {"reader"}, "", kind="overlap", proved=True)
    assert "only if" in basis(f)


def test_second_translation_must_confirm_the_same_statements():
    x = Theory([Var("t", "int")], [Rule("1", "True", "t == 1"), Rule("2", "True", "t == 2")])
    group = [Claim(i, "a", i, i, "q", "s") for i in (1, 2)]
    conflict = Conflict("conflict", ("1", "2"))
    clash = [Rule("1", "True", "t == 1"), Rule("1", "True", "t == 3")]
    assert not Checker(Fake())._finding(group, x, conflict, clash).proved
    assert Checker(Fake())._finding(group, x, conflict, [r.rule for r in x.rules]).proved


def test_unjudged_suspicions_are_listed():
    class NoJudge(Fake):
        def ask(self, system, prompt, *a, **k):
            if system == P.JUDGE and "differ" in prompt:
                raise LLMError("boom")
            return super().ask(system, prompt, *a, **k)

    res = Checker(NoJudge()).run(DOCS)
    assert [[e.doc for e in f.evidence] for f in res.unjudged] == [["a.md", "b.md"]] and res.warnings
    for fmt in ("text", "md", "json", "sarif"):
        out = FORMATS[fmt](res)
        assert "not_judged" in out or "ot judged" in out
        assert res.unjudged[0].reason in out


@pytest.mark.parametrize("mode", ["standard", "deep"])
def test_a_limit_after_reading_does_not_lose_what_was_found(mode):
    class Stopped(Fake):
        def ask(self, system, *a, **k):
            if system != P.READ:
                raise Unavailable("your key was refused")
            return super().ask(system, *a, **k)

    res = Checker(Stopped(), mode).run(DOCS)
    assert res.stopped and res.unjudged and not res.findings
    assert any("your key was refused" in w for w in res.warnings)


def test_a_large_check_with_a_key_needs_the_consent_of_its_owner(monkeypatch):
    docs = [Doc("a.md", ["The limit is 5."] * 30)]
    asked = Fake()
    monkeypatch.setattr("docsistent.pipeline.BILLED_CHARS", 100)
    with pytest.raises(TooLarge, match=r"owner of OPENAI_API_KEY.*--accept-cost"):
        Checker(asked, billed="OPENAI_API_KEY").run(docs)
    assert asked.seen == []
    Checker(asked).run(docs)
    assert asked.seen


def test_a_long_report_starts_with_an_overview():
    finding = Finding(ev(1, 2), {"reader"}, "x", verdict="gap", severity="low", title="A | B")
    assert "| Finding |" not in FORMATS["md"](Result([], findings=[finding] * 10))
    out = FORMATS["md"](Result([], findings=[finding] * 11))
    assert "| 11 " in out and r"A \| B" in out and out.index("| 11 ") < out.index("## 1.")


def test_solver_gap_does_not_confirm_a_contradiction():
    class Deep(Fake):
        def ask(self, system, prompt, *a, **k):
            if system == P.FORMALISE and "Passage:" in prompt:
                return {"variables": [], "rules": []}
            if system in (P.FORMALISE, P.RETRANSLATE):
                return {
                    "variables": [var("n"), var("b", "bool")],
                    "rules": [
                        {"claim": 1, "when": "n < 5", "then": "b"},
                        {"claim": 2, "when": "n > 5", "then": "not b"},
                    ],
                }
            return super().ask(system, prompt, *a, **k)

    assert Checker(Deep(verdict="gap"), "deep").run(DOCS).findings[0].proved
    (f,) = Checker(Deep(), "deep").run(DOCS).findings
    assert f.verdict == "contradiction" and not f.proved


def test_html_findings_report_source_lines():
    docs = [Doc("a.md", DOCS[0].lines, linemap=[7, 9]), DOCS[1]]
    (f,) = Checker(Fake()).run(docs).findings
    assert [(e.line, e.end) for e in f.evidence] == [(9, 9), (2, 2)]


def test_sarif_marks_an_incomplete_run():
    for warnings in ([], ["half failed"]):
        run = json.loads(FORMATS["sarif"](Result(DOCS, warnings=warnings)))["runs"][0]
        (inv,) = run["invocations"]
        assert inv["executionSuccessful"] is not bool(warnings)
        assert [n["message"]["text"] for n in inv["toolExecutionNotifications"]] == warnings


def test_verbose_markdown_shows_dismissed_suspicions():
    res = Checker(Fake(verdict="fine")).run(DOCS)
    assert "Dismissed" in FORMATS["md"](res, True) and "Dismissed" not in FORMATS["md"](res)


def test_unread_images_are_reported_without_failing_the_check():
    docs = [Doc("a.md", [*DOCS[0].lines, "![Flow](flow.png)"]), DOCS[1]]
    res = Checker(Fake(verdict="fine")).run(docs)
    assert not res.warnings
    for fmt in FORMATS:
        out = FORMATS[fmt](res)
        assert "flow.png" in out and "1 image" in out, fmt
        assert "0 images" not in FORMATS[fmt](Checker(Fake()).run(DOCS))
    run = json.loads(FORMATS["sarif"](res))["runs"][0]
    assert run["invocations"][0]["executionSuccessful"]


def test_long_image_list_is_shortened_in_the_terminal_only():
    res = Result(DOCS, images=[("a.md", n, f"i{n}.png") for n in range(1, 31)])
    assert "i30.png" not in FORMATS["text"](res) and "20 more" in FORMATS["text"](res)
    assert "i30.png" in FORMATS["text"](res, True) and "i30.png" in FORMATS["md"](res)


def test_batch_size_can_be_lowered_for_small_models():
    llm = Fake()
    docs = [Doc(f"d{i}.md", ["x" * 90] * 4) for i in range(6)]
    Checker(llm, max_batches=99, batch_chars=1000).run(docs)
    assert llm.seen.count(P.READ) > 1


def test_reports_for_people_have_icons_and_the_others_do_not():
    def finding(verdict, severity, **kw):
        return Finding(
            [Evidence("a.md", 1, 1, "x")], {"reader"}, "", verdict=verdict, severity=severity, title="T", **kw
        )

    docs = [Doc("a.md", ["x"])]
    found = [
        finding("contradiction", "high", proved=True, kind="conflict"),
        finding("gap", "medium", proved=True, kind="overlap"),
        finding("ambiguous", "low"),
    ]
    text = FORMATS["text"](Result(docs, findings=found))
    assert "❌ CONTRADICTION [🔴 high] T" in text and "🧩 GAP [🟠 medium]" in text and "❓ AMBIGUOUS [🟡 low]" in text
    assert text.count("✅ Basis") == 1 and text.count("👀 Basis") == 2  # weak support is not a check mark
    assert "✅ 1 documents" not in text
    assert "❌ **Contradiction**, 🔴 high severity" in FORMATS["md"](Result(docs, findings=found))
    assert all(FORMATS[x](Result(docs, findings=found)).isascii() for x in ("json", "sarif"))
    assert "✅ 1 documents" in FORMATS["text"](Result(docs))
    assert "✅" not in FORMATS["text"](Result(docs, warnings=["incomplete"]))


def test_words_are_in_the_same_order_in_every_run():
    """Else the sums differ in the last digit, other excerpts are chosen, and saved answers are not found again."""
    index = Index([Doc("limits.md", ["# Upload limits", "", "Every customer can upload twenty large files a day."])])
    for bag in index.bags:
        own = [t for t, v in bag.items() if v == 1]
        assert own == sorted(own) and len(own) > 3
