"""Small typed rule language compiled to Z3, and the checks run on it.

A rule is `when -> then`. The model writes both sides as Python-like expressions;
they are parsed with `ast` and never evaluated as code.
"""

from __future__ import annotations

import ast
import math
import operator
from collections.abc import Iterable
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import combinations, pairwise

import z3

TIMEOUT_MS = 3000
ORDER = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}
MAX_CONFLICTS = 12
MAX_REGIONS = 60  # with more, only single values are searched for gaps


class RuleError(ValueError):
    pass


@dataclass(frozen=True)
class Var:
    name: str
    sort: str  # bool | int | real | enum
    values: tuple[str, ...] = ()
    closed: bool = False  # the listed values are the only possible ones
    meaning: str = ""


@dataclass(frozen=True)
class Rule:
    claim: str
    when: str
    then: str


@dataclass
class Conflict:
    kind: str  # conflict | overlap | dead_rule | gap
    claims: tuple[str, ...]
    context: str = ""
    scenario: dict[str, str] = field(default_factory=dict)


@dataclass
class _Compiled:
    rule: Rule
    when: z3.BoolRef
    then: z3.BoolRef
    when_vars: frozenset[str]
    then_vars: frozenset[str]
    thresholds: frozenset[tuple[str, Fraction]]

    @property
    def formula(self):
        return z3.Implies(self.when, self.then)


@dataclass(frozen=True)
class _Region:
    """A threshold, or the values between two of them. None means no end."""

    start: Fraction | None
    end: Fraction | None
    value: Fraction  # one that is in it

    @property
    def single(self) -> bool:
        return self.start is not None and self.start == self.end


class Theory:
    def __init__(self, variables: list[Var], rules: list[Rule]):
        self.ctx = z3.Context()
        self.vars = {v.name: v for v in variables}
        self.codes: dict[str, int] = {}
        self.unknowns = 0
        self.errors: list[tuple[Rule, str]] = []
        self.z = {}
        self.background = []
        for v in variables:
            if v.sort == "bool":
                self.z[v.name] = z3.Bool(v.name, self.ctx)
            elif v.sort == "real":
                self.z[v.name] = z3.Real(v.name, self.ctx)
            elif v.sort in ("int", "enum"):
                self.z[v.name] = z3.Int(v.name, self.ctx)
            else:
                raise RuleError(f"unknown sort {v.sort!r} for {v.name}")
            if v.sort == "enum" and v.closed and v.values:
                self.background.append(
                    z3.Or([self.z[v.name] == self._code(x) for x in v.values] + [z3.BoolVal(False, self.ctx)])
                )
        self.rules: list[_Compiled] = []
        for r in rules:
            try:
                self.rules.append(self._compile(r))
            except (ValueError, ArithmeticError, RecursionError, z3.Z3Exception) as e:
                self.errors.append((r, str(e)))

    # --- compilation -----------------------------------------------------

    def _code(self, s: str):
        return z3.IntVal(self.codes.setdefault(s, len(self.codes)), self.ctx)

    def _compile(self, r: Rule) -> _Compiled:
        wt, tt = self._parse(r.when or "True"), self._parse(r.then)
        return _Compiled(
            r, self._bool(wt), self._bool(tt), self._names(wt), self._names(tt), frozenset(self._thresholds(wt))
        )

    def parse_bool(self, text: str):
        return self._bool(self._parse(text))

    @staticmethod
    def _parse(text: str) -> ast.expr:
        try:
            return ast.parse(text.strip(), mode="eval").body
        except (SyntaxError, ValueError, RecursionError, MemoryError) as e:
            raise RuleError(f"cannot parse {text!r}: {e}") from e

    def _names(self, node) -> frozenset[str]:
        return frozenset(n.id for n in ast.walk(node) if isinstance(n, ast.Name) and n.id in self.vars)

    def meanings(self, claims: Iterable[str]) -> dict[str, str]:
        """What the names stand for that the rules of these claims use."""
        rules = [r.rule for r in self.rules if r.rule.claim in claims]
        used = {x for r in rules for text in (r.when, r.then) for x in self._names(self._parse(text))}
        return {name: " ".join(v.meaning.split()) or v.sort for name, v in self.vars.items() if name in used}

    def _thresholds(self, node):
        for c in ast.walk(node):
            if not isinstance(c, ast.Compare):
                continue
            items = [c.left, *c.comparators]
            for op, a, b in zip(c.ops, items, items[1:], strict=False):
                if isinstance(op, (ast.In, ast.NotIn)):
                    continue
                for x, y in ((a, b), (b, a)):
                    if isinstance(x, ast.Name) and x.id in self.vars and self.vars[x.id].sort in ("int", "real"):
                        k, v = self._expr(y)
                        v = z3.simplify(v) if k == "num" else None
                        if v is not None and z3.is_rational_value(v):
                            yield x.id, v.as_fraction()
                        elif v is not None and z3.is_int_value(v):
                            yield x.id, Fraction(v.as_long())

    def _bool(self, node):
        kind, e = self._expr(node)
        if kind != "bool":
            raise RuleError(f"{ast.unparse(node)!r} is not a true/false expression")
        return e

    def _expr(self, n):
        c = self.ctx
        if isinstance(n, ast.Constant):
            if isinstance(n.value, bool):
                return "bool", z3.BoolVal(n.value, c)
            if isinstance(n.value, int):
                return "num", z3.IntVal(n.value, c)
            if isinstance(n.value, float):
                if not math.isfinite(n.value):
                    raise RuleError("number too large")
                return "num", z3.RealVal(str(Fraction(str(n.value))), c)
            if isinstance(n.value, str):
                return "enum", self._code(n.value)
        elif isinstance(n, ast.Name):
            if n.id not in self.vars:
                raise RuleError(f"undeclared variable {n.id!r}")
            s = self.vars[n.id].sort
            return {"bool": "bool", "enum": "enum"}.get(s, "num"), self.z[n.id]
        elif isinstance(n, ast.BoolOp):
            parts = [self._bool(v) for v in n.values]
            return "bool", (z3.And if isinstance(n.op, ast.And) else z3.Or)(parts)
        elif isinstance(n, ast.UnaryOp):
            if isinstance(n.op, ast.Not):
                return "bool", z3.Not(self._bool(n.operand))
            k, e = self._expr(n.operand)
            if isinstance(n.op, ast.USub) and k == "num":
                return "num", -e
        elif isinstance(n, ast.BinOp):
            (ka, a), (kb, b) = self._expr(n.left), self._expr(n.right)
            if ka == kb == "num":
                if isinstance(n.op, ast.Add):
                    return "num", a + b
                if isinstance(n.op, ast.Sub):
                    return "num", a - b
                if isinstance(n.op, ast.Mult):
                    return "num", a * b
                if isinstance(n.op, ast.Div):
                    if isinstance(n.right, ast.Constant) and n.right.value == 0:
                        raise RuleError("division by zero")

                    def real(x):
                        return z3.ToReal(x) if x.is_int() else x

                    return "num", real(a) / real(b)
        elif isinstance(n, ast.Compare):
            out, left = [], n.left
            for op, right in zip(n.ops, n.comparators, strict=True):
                out.append(self._compare(left, op, right))
                left = right
            return "bool", z3.And(out) if len(out) > 1 else out[0]
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and len(n.args) == 2 and not n.keywords:
            if n.func.id == "implies":
                return "bool", z3.Implies(self._bool(n.args[0]), self._bool(n.args[1]))
            if n.func.id == "iff":
                return "bool", self._bool(n.args[0]) == self._bool(n.args[1])
        raise RuleError(f"unsupported expression {ast.unparse(n)!r}")

    def _compare(self, left, op, right):
        if isinstance(op, (ast.In, ast.NotIn)):
            if not isinstance(right, (ast.Tuple, ast.List, ast.Set)) or not right.elts:
                raise RuleError("'in' needs a list of values")
            e = z3.Or([self._compare(left, ast.Eq(), x) for x in right.elts])
            return e if isinstance(op, ast.In) else z3.Not(e)
        (ka, a), (kb, b) = self._expr(left), self._expr(right)
        if ka != kb:
            raise RuleError(f"type mismatch: {ast.unparse(left)} ({ka}) vs {ast.unparse(right)} ({kb})")
        if isinstance(op, ast.Eq):
            return a == b
        if isinstance(op, ast.NotEq):
            return a != b
        if ka == "num" and (order := ORDER.get(type(op))):
            return order(a, b)
        raise RuleError(f"cannot order {ka} values")

    # --- solving ---------------------------------------------------------

    def _solver(self, *extra):
        s = z3.Solver(ctx=self.ctx)
        s.set("timeout", TIMEOUT_MS)
        s.add(*self.background, *extra)
        return s

    def _sat(self, *extra) -> bool:
        """True unless proven unsatisfiable, so 'unknown' never becomes a finding."""
        r = self._solver(*extra).check()
        self.unknowns += r == z3.unknown
        return r != z3.unsat

    def _minimal(self, subset: list[int], hard) -> list[int]:
        core = list(subset)
        for i in list(core):
            trial = [j for j in core if j != i]
            if not self._sat(hard, *[self.rules[j].formula for j in trial]):
                core = trial
        return core

    def _conflict_sets(self, hard, known: list[frozenset[int]], limit: int):
        """Enumerate minimal conflicting rule sets not containing a known one (MARCO)."""
        flags = [z3.Bool(f"_r{i}", self.ctx) for i in range(len(self.rules))]
        pick = z3.Solver(ctx=self.ctx)
        pick.set("timeout", TIMEOUT_MS)
        for k in known:
            pick.add(z3.Not(z3.And([flags[i] for i in k])))
        found = 0
        for _ in range(60):
            if found >= limit or pick.check() != z3.sat:
                return
            m = pick.model()
            seed = [i for i, f in enumerate(flags) if not z3.is_false(m.eval(f))]
            # Grow the seed as far as the map allows, so conflicts are met early.
            for i in range(len(flags)):
                if i not in seed and not any(k <= {*seed, i} for k in known):
                    seed.append(i)
            if self._sat(hard, *[self.rules[i].formula for i in seed]):
                rest = [flags[i] for i in range(len(flags)) if i not in seed]
                if not rest:
                    return
                pick.add(z3.Or(rest))
            else:
                mus = frozenset(self._minimal(seed, hard))
                if not mus:
                    return
                known.append(mus)
                pick.add(z3.Not(z3.And([flags[i] for i in mus])))
                found += 1
                yield mus

    def _scenario(self, names, *constraints) -> dict[str, str]:
        s = self._solver(*constraints)
        if s.check() != z3.sat:
            return {}
        m, out = s.model(), {}
        back = {c: t for t, c in self.codes.items()}
        for name in sorted(names):
            v = m.eval(self.z[name], model_completion=True)
            if self.vars[name].sort == "enum":
                out[name] = back.get(v.as_long(), "(any other value)")
            else:
                out[name] = str(v).lower() if self.vars[name].sort == "bool" else str(v)
        return out

    def conflicts(self) -> list[Conflict]:
        out: list[Conflict] = []
        if not self.rules:
            return out
        true = z3.BoolVal(True, self.ctx)
        known: list[frozenset[int]] = []

        def known_in(situation) -> list[frozenset[int]]:
            """What was reported and is wrong here too. Rules that only clash elsewhere must not hide anything."""
            return [k for k in known if not self._sat(situation, *[self.rules[i].formula for i in k])]

        for mus in self._conflict_sets(true, known, MAX_CONFLICTS):
            out.append(Conflict("conflict", self._claims(mus)))

        # The rules may be jointly satisfiable only because a described situation
        # is assumed never to happen. Force each described situation in turn.
        guards = [i for i, r in enumerate(self.rules) if r.when_vars and self._sat(r.when)]
        for i in guards:
            r = self.rules[i]
            for mus in self._conflict_sets(r.when, known_in(r.when), 3):
                if len(out) >= MAX_CONFLICTS:
                    return out
                known.append(mus)
                kind = "conflict" if i in mus else "dead_rule"
                out.append(Conflict(kind, self._claims(mus | {i}), r.rule.when, self._scenario(r.when_vars, r.when)))

        for i, j in combinations(guards, 2):
            a, b = self.rules[i], self.rules[j]
            if not a.then_vars & b.then_vars or not self._sat(a.when, b.when):
                continue
            hard = z3.And(a.when, b.when)
            if self._sat(hard, a.formula, b.formula):
                continue
            pair = frozenset((i, j))
            if any(k <= pair for k in known_in(hard)):
                continue
            if len(out) >= MAX_CONFLICTS:
                return out
            known.append(pair)
            out.append(
                Conflict(
                    "overlap",
                    self._claims(pair),
                    f"({a.rule.when}) and ({b.rule.when})",
                    self._scenario(a.when_vars | b.when_vars, hard),
                )
            )
        return out

    def _claims(self, idx) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.rules[i].rule.claim for i in sorted(idx)))

    def _number(self, name: str, q: Fraction):
        """A constant of the same sort as the variable."""
        return z3.IntVal(int(q), self.ctx) if self.vars[name].sort == "int" else z3.RealVal(str(q), self.ctx)

    def _regions(self, x: str, cuts: list[Fraction]) -> list[_Region]:
        """The number line, cut at every threshold into single values and what lies between them."""
        is_int, out = self.vars[x].sort == "int", []
        for a, b in pairwise([None, *cuts, None]):
            if a is not None and (not is_int or a.denominator == 1):
                out.append(_Region(a, a, a))
            if is_int:
                first = None if a is None else Fraction(math.floor(a) + 1)
                last = None if b is None else Fraction(math.ceil(b) - 1)
                if first is not None and last is not None and first > last:
                    continue
                value = first if first is not None else last
            else:
                value = b - 1 if a is None else a + 1 if b is None else (a + b) / 2
            out.append(_Region(a, b, value))
        return out

    def _between(self, x: str, first: _Region, last: _Region) -> str:
        """The values from one region to another, as a condition."""
        a, b = first.start, last.end
        if self.vars[x].sort == "int":
            a = a if first.single else Fraction(math.floor(a) + 1)
            b = b if last.single else Fraction(math.ceil(b) - 1)
            return f"{x} == {a}" if a == b else f"{a} <= {x} <= {b}"
        if first.single and first is last:
            return f"{x} == {a}"
        return f"{a} {'<=' if first.single else '<'} {x} {'<=' if last.single else '<'} {b}"

    def gaps(self) -> list[Conflict]:
        """Values that no rule covers although those on both sides are covered."""
        out = []
        for x in sorted({name for r in self.rules for name, _ in r.thresholds}):
            # The two halves often set different variables, so first every rule whose condition mentions x counts,
            # whatever it concludes. Then those about each variable alone: a rule about something else, such as
            # logging at exactly 100, does not say what is small there. But it can be one of several steps, so the
            # halves have to say opposite things.
            about = [r for r in self.rules if x in r.when_vars]
            found = self._gaps(x, about)
            for y in sorted({name for r in about for name in r.then_vars}):
                same = [r for r in about if y in r.then_vars]
                if 1 < len(same) < len(about):
                    found += [
                        g for g in self._gaps(x, same, opposite=True) if not any(self._repeats(g, k) for k in found)
                    ]
            out += found
        return out

    def _repeats(self, gap: Conflict, known: Conflict) -> bool:
        """Whether it is about the same statements, and values that are reported already."""
        return set(gap.claims) <= set(known.claims) and self._sat(
            self.parse_bool(gap.context), self.parse_bool(known.context)
        )

    def _gaps(self, x: str, rules: list[_Compiled], opposite: bool = False) -> list[Conflict]:
        out = []
        regions = self._regions(x, sorted({c for r in rules for name, c in r.thresholds if name == x}))
        cover = z3.Or([r.when for r in rules])
        covered = [z3.substitute(cover, (self.z[x], self._number(x, r.value))) for r in regions]
        reported: set[int] = set()
        most = len(regions) - 2 if len(regions) <= MAX_REGIONS else 1
        for size in range(1, most + 1):
            for i in range(1, len(regions) - size):
                j = i + size - 1
                if reported & set(range(i, j + 1)):
                    continue
                first, last = regions[i], regions[j]
                left = [r for r in rules if (x, first.start) in r.thresholds]
                right = [r for r in rules if (x, last.end) in r.thresholds]
                involved = [r for r in rules if r in left or r in right]
                if len(involved) < 2:
                    continue
                if opposite and all(self._sat(a.then, b.then) for a in left for b in right):
                    continue
                query = [z3.Not(covered[k]) for k in range(i, j + 1)]
                query += [covered[i - 1], covered[j + 1], self.z[x] == self._number(x, first.value)]
                if not (size == 1 and first.single):
                    # Between two ranges about the same thing. Rules for port 80 and port 443 leave nothing out.
                    if not any(a is not b and a.then_vars & b.then_vars for a in left for b in right):
                        continue
                    query += [covered[i - 2]] if regions[i - 1].single else []
                    query += [covered[j + 2]] if regions[j + 1].single else []
                if self._solver(*query).check() == z3.sat:
                    reported |= set(range(i, j + 1))
                    names = frozenset().union(*(r.when_vars for r in involved))
                    claims = tuple(dict.fromkeys(r.rule.claim for r in involved))
                    context = self._between(x, first, last)
                    out.append(Conflict("gap", claims, context, self._scenario(names, *query)))
        return out

    def smt2(self, claims: tuple[str, ...], context: str = "") -> str:
        s = self._solver()
        if context:
            s.add(self.parse_bool(context))
        for r in self.rules:
            if r.rule.claim in claims:
                s.add(r.formula)
        legend = "".join(f"; {t!r} = {n}\n" for t, n in self.codes.items())
        return legend + s.to_smt2()
