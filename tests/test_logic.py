import random
from itertools import combinations, product

import pytest

from docsistent.logic import MAX_CONFLICTS, Rule, RuleError, Theory, Var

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


@pytest.mark.parametrize(
    "sort, a, b, context",
    [
        ("int", "n < 10", "n > 12", "10 <= n <= 12"),
        ("int", "n <= 9", "n >= 11", "n == 10"),
        ("int", "n <= 9", "n >= 10", None),
        ("real", "n <= 9", "n >= 10", "9 < n < 10"),
        ("real", "n < 0.5", "n >= 0.75", "1/2 <= n < 3/4"),
        ("real", "n < 0.0001", "n > 0.0001", "n == 1/10000"),
        ("real", "n <= 0.0001", "n > 0.0002", "1/10000 < n <= 1/5000"),
        ("int", "n == 80", "n == 443", None),  # two cases, not a range with a hole
        ("int", "n < 10", "n > 5", None),
    ],
)
def test_gap_between_ranges(sort, a, b, context):
    vs = [Var("n", sort), Var("small", "bool")]
    found = Theory(vs, [Rule("a", a, "small"), Rule("b", b, "not small")]).gaps()
    assert [g.context for g in found] == ([context] if context else [])
    other = Theory([*vs, Var("x", "bool")], [Rule("a", a, "small"), Rule("b", b, "x")]).gaps()
    assert all(" == " in g.context for g in other)  # only a single value, if the rules are about different things


def test_gaps_agree_with_trying_every_value():
    """Every hole between two ranges, for random ranges that all say something about the same variable."""
    pick = random.Random(1)
    for _ in range(60):
        rules, covered = [], set()
        for n in range(pick.randint(2, 4)):
            a = pick.randint(-9, 9)
            b = a + pick.randint(1, 6)
            low, high = (n == 0), (n == 1)
            rules.append(Rule(str(n), f"n <= {b}" if low else f"n >= {a}" if high else f"{a} <= n <= {b}", "x == 1"))
            covered |= set(range(-30 if low else a, 31 if high else b + 1))
        holes, start = set(), None
        for v in range(-30, 31):
            if v not in covered and start is None:
                start = v
            if v in covered and start is not None:
                holes.add(f"n == {start}" if start == v - 1 else f"{start} <= n <= {v - 1}")
                start = None
        found = Theory([Var("n", "int"), Var("x", "int")], rules).gaps()
        assert {g.context for g in found} == holes, [r.when for r in rules]


def test_a_rule_about_something_else_does_not_cover_a_gap():
    vs = [Var("n", "int"), Var("small", "bool"), Var("logged", "bool"), Var("kept", "bool")]
    halves = [Rule("a", "n < 100", "small"), Rule("b", "n > 100", "not small")]
    (g,) = Theory(vs, [*halves, Rule("c", "n == 100", "logged")]).gaps()
    assert g.claims == ("a", "b") and g.context == "n == 100" and g.scenario == {"n": "100"}
    (g,) = Theory(vs, [*halves, Rule("c", "n > 50", "logged")]).gaps()
    assert g.claims == ("a", "b") and g.context == "n == 100"
    assert not Theory(vs, [*halves, Rule("c", "n == 100", "logged and not small")]).gaps()
    # Once, although it is a gap for everything together and for each of them.
    more = [Rule("c", "n < 100", "logged"), Rule("d", "n > 100", "not logged"), Rule("e", "n > 7", "kept")]
    assert [g.claims for g in Theory(vs, [*halves, *more[:2]]).gaps()] == [("a", "b", "c", "d")]
    assert {g.claims for g in Theory(vs, [*halves, *more]).gaps()} == {("a", "b"), ("c", "d")}


def test_steps_that_set_different_variables_leave_no_gap():
    vs = [Var("n", "int"), Var("cached", "bool"), Var("moved", "bool")]
    steps = [Rule("a", "200 <= n <= 299", "cached"), Rule("b", "300 <= n <= 399", "moved")]
    assert not Theory(vs, [*steps, Rule("c", "400 <= n <= 499", "cached")]).gaps()


def test_a_clash_in_one_situation_does_not_hide_another():
    vs = [Var("tls", "bool"), Var("production", "bool"), Var("port", "int")]
    got = kinds(vs, ("tls", "port == 443"), ("True", "not tls"), ("production", "tls"))
    assert got == [("dead_rule", ("c0", "c1")), ("conflict", ("c1", "c2"))]


@pytest.mark.parametrize("seed", range(4))
def test_conflicts_agree_with_trying_every_value(seed):
    pick, numbers = random.Random(seed), range(4)
    vs = [Var("n", "int"), Var("t", "int"), Var("b", "bool"), Var("p", "enum", ("x", "y"), closed=True)]
    worlds = [dict(zip("ntbp", w, strict=True)) for w in product(numbers, numbers, (False, True), "xy")]

    def simple():
        number = f"{pick.choice('nt')} {pick.choice(['==', '!=', '<', '<=', '>', '>='])} {pick.randint(0, 3)}"
        return pick.choice([number, number, "b", "not b", f"p == '{pick.choice('xy')}'"])

    def condition():
        a, b = simple(), simple()
        return pick.choice([a, a, a, f"{a} and {b}", f"({a}) or ({b})", f"not ({a})"])

    def true(text):  # these texts are made above; what a model writes is never evaluated
        code = compile(text, "rule", "eval")
        return [bool(eval(code, {}, dict(w))) for w in worlds]

    for _ in range(25):
        rules = [(pick.choice(["True", condition()]), condition()) for _ in range(pick.randint(2, 5))]
        when = [true(a) for a, _ in rules]
        holds = [[not a or b for a, b in zip(w, true(t), strict=True)] for w, (_, t) in zip(when, rules, strict=True)]
        everywhere = [True] * len(worlds)

        def clash(some, situation, holds=holds):
            return not any(s and all(holds[i][k] for i in some) for k, s in enumerate(situation))

        minimal = []
        for size in range(1, len(rules) + 1):
            for some in map(set, combinations(range(len(rules)), size)):
                if clash(some, everywhere) and not any(m <= some for m in minimal):
                    minimal.append(some)
        theory = Theory(vs, [Rule(str(i), *r) for i, r in enumerate(rules)])
        theory.background += [theory.parse_bool("0 <= n <= 3"), theory.parse_bool("0 <= t <= 3")]
        found = [({int(c) for c in f.claims}, f) for f in theory.conflicts()]
        plain = [claims for claims, f in found if not f.context]
        assert len(plain) == len(minimal) and all(m in plain for m in minimal), rules
        for claims, f in found:
            if f.context:  # no false alarm, and about something that can happen
                assert any(true(f.context)) and clash(claims, true(f.context)), rules
        for i, situation in enumerate(when):  # none missed
            if rules[i][0] != "True" and any(situation) and clash(range(len(rules)), situation):
                assert any(clash(claims, situation) for claims, _ in found), (rules, i)


def test_calculations_and_connectives():
    vs = [Var("n", "int"), Var("x", "real"), Var("a", "bool"), Var("b", "bool")]
    assert kinds(vs, ("True", "n + 1 == 3"), ("True", "n * 2 - 1 == 5")) == [("conflict", ("c0", "c1"))]
    assert not kinds(vs, ("True", "n / 2 == 1.5"), ("True", "n == 3"), ("True", "x / 2 == 0.5"), ("True", "x == 1"))
    assert kinds(vs, ("True", "implies(a, b)"), ("True", "a"), ("True", "not b")) == [("conflict", ("c0", "c1", "c2"))]
    assert kinds(vs, ("True", "iff(a, b)"), ("True", "a"), ("True", "not b")) == [("conflict", ("c0", "c1", "c2"))]
    assert not kinds(vs, ("True", "iff(a, b)"), ("True", "a"), ("True", "b"))
    theory = Theory(vs, [])
    for text in (
        "n in 3",
        "n in []",
        "xor(a, b)",
        "implies(a)",
        "implies(a, b, c=1)",
        "a.b",
        "n[0]",
        "n ** 9 ** 9 == 1",
    ):
        with pytest.raises(RuleError):
            theory.parse_bool(text)
    with pytest.raises(RuleError, match="unknown sort"):
        Theory([Var("n", "text")], [])


def test_the_number_of_conflicts_is_limited():
    vs = [Var(f"v{n}", "int") for n in range(MAX_CONFLICTS + 5)]
    rules = [Rule(f"{n}{x}", "True", f"v{n} == {x}") for n in range(len(vs)) for x in (1, 2)]
    assert len(Theory(vs, rules).conflicts()) == MAX_CONFLICTS
