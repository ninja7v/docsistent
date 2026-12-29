"""Small typed rule language compiled to Z3, and the checks run on it.

A rule is `when -> then`. The model writes both sides as Python-like expressions;
they are parsed with `ast` and never evaluated as code.
"""

from __future__ import annotations

import ast
import math
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import combinations

import z3

TIMEOUT_MS = 3000
MAX_CONFLICTS = 12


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
        if ka == "num":
            for t, f in ((ast.Lt, a < b), (ast.LtE, a <= b), (ast.Gt, a > b), (ast.GtE, a >= b)):
                if isinstance(op, t):
                    return f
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
        for name in sorted(names):
            v = m.eval(self.z[name], model_completion=True)
            if self.vars[name].sort == "enum":
                back = {c: t for t, c in self.codes.items()}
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

        for mus in self._conflict_sets(true, known, MAX_CONFLICTS):
            out.append(Conflict("conflict", self._claims(mus)))

        # The rules may be jointly satisfiable only because a described situation
        # is assumed never to happen. Force each described situation in turn.
        guards = [i for i, r in enumerate(self.rules) if r.when_vars and self._sat(r.when)]
        for i in guards:
            r = self.rules[i]
            for mus in self._conflict_sets(r.when, known, 3):
                if len(out) >= MAX_CONFLICTS:
                    return out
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
            if any(k <= pair for k in known):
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

    def gaps(self) -> list[Conflict]:
        """Values exactly on a threshold that no rule covers although both neighbours are covered."""
        out = []
        for x, c in sorted({t for r in self.rules for t in r.thresholds}):
            involved = [r for r in self.rules if (x, c) in r.thresholds]
            is_int = self.vars[x].sort == "int"
            if len(involved) < 2 or (is_int and c.denominator != 1):
                continue
            step = Fraction(1) if is_int else Fraction(1, 1000)
            # The two halves often set different variables, so coverage is judged on
            # every rule whose condition mentions x, whatever it concludes.
            cover = z3.Or([r.when for r in self.rules if x in r.when_vars])
            below, on, above = (z3.substitute(cover, (self.z[x], self._number(x, q))) for q in (c - step, c, c + step))
            query = [z3.Not(on), below, above, self.z[x] == self._number(x, c)]
            if self._solver(*query).check() == z3.sat:
                names = frozenset().union(*(r.when_vars for r in involved))
                out.append(
                    Conflict(
                        "gap",
                        tuple(dict.fromkeys(r.rule.claim for r in involved)),
                        f"{x} == {c}",
                        self._scenario(names, *query),
                    )
                )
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
