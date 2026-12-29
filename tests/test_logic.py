import pytest

from docsistent.logic import Rule, Theory, Var

T = Var("timeout", "int")
PLAN = Var("plan", "enum", ("free", "pro"))


def kinds(vars, *rules):
    t = Theory(vars, [Rule(f"c{i}", w, th) for i, (w, th) in enumerate(rules)])
    assert not t.errors, t.errors
    return [(c.kind, c.claims) for c in t.conflicts()]


def test_direct_contradiction():
    assert kinds([T], ("True", "timeout == 30"), ("True", "timeout == 60")) == [("conflict", ("c0", "c1"))]


def test_consistent():
    assert kinds([T], ("True", "timeout == 30"), ("True", "timeout < 60")) == []


def test_conditional_conflict_is_not_hidden_by_assuming_case_away():
    # Jointly satisfiable with plan != free, yet contradictory for free users.
    assert kinds([T, PLAN], ("plan == 'free'", "timeout == 10"), ("True", "timeout == 20")) == [
        ("conflict", ("c0", "c1"))
    ]


def test_distinct_cases_do_not_conflict():
    assert kinds([T, PLAN], ("plan == 'free'", "timeout == 10"), ("plan == 'pro'", "timeout == 20")) == []


def test_three_way_conflict_is_minimal():
    vs = [Var(n, "int") for n in "abc"]
    got = kinds(vs, ("True", "a == 10"), ("True", "b == 2 * a"), ("True", "b < 15"), ("True", "c == 1"))
    assert got == [("conflict", ("c0", "c1", "c2"))]


def test_independent_conflicts_all_found():
    vs = [Var("a", "int"), Var("b", "bool")]
    got = kinds(vs, ("True", "a == 1"), ("True", "a == 2"), ("True", "b"), ("True", "not b"))
    assert {c for _, c in got} == {("c0", "c1"), ("c2", "c3")}


def test_overlap_and_dead_rule():
    vs = [T, Var("eu", "bool"), Var("beta", "bool")]
    assert kinds(vs, ("eu", "timeout == 1"), ("beta", "timeout == 2")) == [("overlap", ("c0", "c1"))]
    assert kinds([T, Var("n", "int")], ("n > 100", "timeout == 1"), ("True", "n <= 50")) == [
        ("dead_rule", ("c0", "c1"))
    ]


def test_boundary_overlap():
    n = Var("n", "int")
    assert kinds([T, n], ("n <= 100", "timeout == 1"), ("n >= 100", "timeout == 2")) == [("overlap", ("c0", "c1"))]


@pytest.mark.parametrize("sort", ["int", "real"])
def test_gap(sort):
    vs = [Var("n", sort), Var("small", "bool")]
    t = Theory(vs, [Rule("a", "n < 100", "small"), Rule("b", "n > 100", "not small")])
    assert t.conflicts() == []
    (g,) = t.gaps()
    assert g.claims == ("a", "b") and g.context == "n == 100"
    assert Theory(vs, [Rule("a", "n < 100", "small"), Rule("b", "n >= 100", "not small")]).gaps() == []


def test_closed_enum():
    vs = [Var("m", "enum", ("a", "b"), closed=True)]
    assert kinds(vs, ("True", "m != 'a'"), ("True", "m != 'b'"))
    assert not kinds([Var("m", "enum", ("a", "b"))], ("True", "m != 'a'"), ("True", "m != 'b'"))


@pytest.mark.parametrize(
    "bad",
    [
        "__import__('os').system('x')",
        "timeout == '30'",
        "nope == 1",
        "timeout",
        "plan > 'a'",
        "timeout ==",
        "[x for x in (1,)]",
        "timeout == 1/0",
    ],
)
def test_bad_rules_are_rejected_not_run(bad):
    t = Theory([T, PLAN], [Rule("a", "True", bad)])
    assert len(t.errors) == 1 and not t.rules


def test_smt2_replays_unsat():
    import z3

    t = Theory([T, PLAN], [Rule("a", "plan == 'free'", "timeout == 1"), Rule("b", "True", "timeout == 2")])
    c = t.conflicts()[0]
    s = z3.Solver()
    s.from_string(t.smt2(c.claims, c.context))
    assert s.check() == z3.unsat


def test_gap_when_halves_set_different_variables_in_one_claim():
    vs = [Var("n", "int"), Var("mem", "bool"), Var("disk", "bool")]
    (g,) = Theory(vs, [Rule("a", "n < 64", "mem"), Rule("a", "n > 64", "disk")]).gaps()
    assert g.claims == ("a",)


def test_numeric_membership_in_a_condition():
    vs = [Var("n", "int"), Var("b", "bool")]
    assert kinds(vs, ("n in [80, 443]", "b"), ("n not in [1, 2]", "not b")) == [("conflict", ("c0", "c1"))]


def test_overflowing_number_rejects_only_that_rule():
    t = Theory([T], [Rule("a", "True", "timeout < 1e999"), Rule("b", "True", "timeout == 1")])
    assert [r.claim for r, _ in t.errors] == ["a"] and len(t.rules) == 1
