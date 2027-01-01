"""Find suspicions, judge them, try to prove them.

Standard mode: the model reads the documents and proposes suspicions, a judge filters
them, and an independent translation of the quoted statements goes to the solver.
Deep mode adds an exhaustive route: extract every claim, group related ones,
translate each group and let the solver search it for conflicts.
"""

from __future__ import annotations

import hashlib
import math
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import NamedTuple

from . import pictures
from . import prompts as P
from .document import LONG_LINE, Chunk, Doc, chunk, locate, nearest, width, wrapped
from .excerpt import excerpt, folded
from .links import BrokenLink, check_links
from .llm import LLMError, Unavailable
from .logic import Conflict, Rule, RuleError, Theory, Var
from .pairs import TOGETHER, Statement, holds, pairs, sentences, statements, suspicious
from .related import SHARE, with_excerpts

CLAIMS_PER_GROUPING = 500
READ_CHARS = 600_000
SMALL_CALLS = 500  # with a small model, unless it runs on this computer
BILLED_CHARS = 1_000_000  # sent for reading, about 300,000 tokens: more than this can cost several dollars
MAX_GROUP = 25
VERDICTS = {"contradiction": 0, "gap": 1, "ambiguous": 2}
SEVERITIES = {"high": 0, "medium": 1, "low": 2}


class TooLarge(Exception):
    pass


@dataclass(frozen=True)
class Claim:
    id: int
    doc: str
    line: int
    end: int
    quote: str
    statement: str


@dataclass
class Evidence:
    doc: str
    line: int
    end: int
    quote: str
    rules: list[str] = field(default_factory=list)
    proved: bool = False  # part of the conflict the solver confirmed
    excerpt: list[str] = field(default_factory=list)  # the quote marked in its lines, for the reports for people
    picture: str = ""  # the caption or name of the picture that says it, and where that is
    image: str = ""  # recognises that picture, for the baseline


@dataclass
class Finding:
    evidence: list[Evidence]
    sources: set[str]  # who raised it: "reader" and/or "solver"
    reason: str
    kind: str = ""
    condition: str = ""
    scenario: dict[str, str] = field(default_factory=dict)
    smt2: str = ""
    names: dict[str, str] = field(default_factory=dict)  # what the names in the rules and the scenario stand for
    # Whether the solver confirmed it from a translation made without knowing the suspicion.
    proved: bool = False
    verdict: str = ""
    severity: str = ""
    title: str = ""
    explanation: str = ""
    suggestion: str = ""
    # For findings about a picture, after a second look at it: "confirmed", or "potential" if that did not settle it.
    seen: str = ""
    same_model: bool = False  # the second look was by the model that read the picture, so it is weaker support

    @property
    def id(self) -> str:
        """To name it on the command line. The same as long as it is about the same statements."""
        about = sorted({(e.doc, e.image or " ".join(e.quote.split())) for e in self.evidence})
        return hashlib.sha256(repr(about).encode()).hexdigest()[:6]


@dataclass
class Result:
    docs: list[Doc]
    claims: list[Claim] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    dismissed: list[Finding] = field(default_factory=list)
    links: list[BrokenLink] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    links_only: bool = False
    accepted: list[Finding] = field(default_factory=list)  # by the baseline
    accepted_links: list[BrokenLink] = field(default_factory=list)
    images: list[tuple[str, int, str]] = field(default_factory=list)  # (document, line, target), not read
    pictures: list[pictures.Picture] = field(default_factory=list)  # read and compared
    unjudged: list[Finding] = field(default_factory=list)  # suspicions that nobody could judge, with why
    stopped: bool = False  # by a limit or a refused key: the same command can finish the rest

    def doc(self, name: str) -> Doc:
        return next((d for d in self.docs if d.name == name), None) or Doc(name, [])

    def place(self, name: str, line: int) -> str:
        return self.doc(name).place(line)


class Checker:
    def __init__(
        self,
        llm,
        mode: str = "standard",
        passes: int = 1,
        workers: int = 6,
        max_batches: int = 10,
        log=lambda msg: None,
        batch_chars: int | None = None,
        readers: tuple[str | None, ...] = (None,),
        compare: str = "auto",
        max_images: int = 0,
        billed: str = "",
        small: bool = False,
        all_images: bool = True,
    ):
        self.llm, self.mode, self.passes, self.workers = llm, mode, passes, workers
        self.max_batches, self.log, self.batch_chars = max_batches, log, batch_chars or READ_CHARS
        self.readers = readers  # models; None is the one that does everything else
        self.compare, self.max_images = compare, max_images
        self.all_images = all_images  # refuse to start if there are more, instead of leaving some out
        self.small = small  # the model is a small one, see pairs.py
        self.sentences: dict[str, list[Statement]] = {}  # by document
        self.billed = billed  # the name of the API key that pays, until its owner has agreed to a large check
        self.origin: dict[str, dict[int, pictures.Picture]] = {}  # by document and line, for lines read from pictures

    def _map(self, fn, items, what: str, result: Result, required: bool = True, failed: list | None = None) -> list:
        """Run fn over items in parallel. A failed item is reported, never silently dropped.

        If everything fails, or quota runs out, a required step raises. `failed` collects the failed items.
        """
        items = list(items)
        out, errors, stop = [], [], []

        def safe(x):
            if stop:
                return None, stop[0]
            try:
                return fn(x), None
            except LLMError as e:
                if isinstance(e, Unavailable):
                    stop.append(e)
                return None, e

        with ThreadPoolExecutor(self.workers) as pool:
            for item, (value, err) in zip(items, pool.map(safe, items), strict=True):
                if err:
                    errors.append(err)
                    if failed is not None:
                        failed.append(item)
                else:
                    out.append(value)
        if stop and required:
            raise stop[0]
        result.stopped |= bool(stop)
        if errors and required and len(errors) == len(items):
            raise errors[0]
        if errors:
            result.warnings.append(
                f"{len(errors)} of {len(items)} {what} calls failed, so the result is incomplete ({errors[0]})"
            )
        return out

    def run(self, docs: list[Doc]) -> Result:
        res = Result(
            docs,
            links=check_links(docs),
            images=[(d.name, d.source_line(n), target) for d in docs for n, target in d.images()],
        )
        docs = self.prepared(docs)
        if self.max_images:
            docs = self.with_pictures(docs, res)
        self.by_name = {d.name: d for d in docs}
        candidates = self.close_read(docs, res) if self.small else self.read(docs, res)
        self.log(f"{len(candidates)} suspicions from reading")
        # From here on, what was found has been paid for: a failure must not lose it.
        if self.small:
            found = self.compared(docs, res)
            self.log(f"{len(found)} suspicions from comparing similar statements")
            candidates = self.cross_examined(candidates + found, res)
            self.log(f"{len(candidates)} of them remain after asking again")
        if self.mode == "deep":
            try:
                res.claims = self.extract(docs, res)
                groups = self.group(res.claims, res)
                self.log(f"{len(res.claims)} claims in {len(groups)} related groups")
                found = self.solve(groups, res)
                self.log(f"{len(found)} suspicions from the solver")
                candidates += found
            except LLMError as e:
                if not candidates:
                    raise
                res.stopped |= isinstance(e, Unavailable)
                res.warnings.append(f"the search with the solver failed, so the result is incomplete ({e})")
        merged = merge(candidates, self._said if self.small else _lines)
        self.log(f"judging {len(merged)} distinct suspicions")
        judged = self._map(self.judge, merged, "judging", res, required=False, failed=res.unjudged)
        for f in judged:
            if f.proved and f.kind == "gap" and f.verdict != "gap":
                f.proved = False  # a boundary gap says nothing about a contradiction
                f.evidence = [replace(e, proved=False) for e in f.evidence]
        self.look_again(judged, res)
        self.prove([f for f in judged if f.verdict != "fine" and not f.proved], res)
        judged = self.deduplicate(judged, res)
        judged.sort(
            key=lambda f: (VERDICTS.get(f.verdict, 3), SEVERITIES[f.severity], f.evidence[0].doc, f.evidence[0].line)
        )
        for f in judged + res.unjudged:
            f.evidence = [self._shown(e, f) for e in f.evidence]
        res.claims = [replace(c, line=self._source(c.doc, c.line), end=self._source(c.doc, c.end)) for c in res.claims]
        res.findings = [f for f in judged if f.verdict != "fine"]
        res.dismissed = [f for f in judged if f.verdict == "fine"]
        return res

    # --- pictures --------------------------------------------------------

    def with_pictures(self, docs: list[Doc], res: Result) -> list[Doc]:
        """The documents with what their pictures state. Every picture that is not compared stays listed, with why."""
        found, able = pictures.find(docs, self.max_images)
        jobs = pictures.distinct(found)
        if found:
            self.log(f"{len(found)} pictures in {len(able)} documents, {len(jobs)} to read")
        if not self.all_images:
            extra = {p.key for p in jobs[self.max_images :]}
            jobs = jobs[: self.max_images]
            for p in found:
                if p.key in extra and not p.certain:
                    p.why_not = p.why_not or f"over the limit of {self.max_images} pictures, see --max-images"
        if len(jobs) > self.max_images:
            raise TooLarge(
                f"there are {len(jobs)} different pictures to read (limit {self.max_images}). "
                f"Accept that with --max-images {len(jobs)}, or leave --images out"
            )
        self._small_limited(docs) if self.small else self._limited(
            self.batches(docs)
        )  # find out before paying for the pictures
        answers = self._map(lambda p: (p.key, pictures.read(self.llm, p)), jobs, "picture", res, required=False)
        read = dict(answers)
        for p in found:
            if not p.why_not and not p.certain:
                p.statements, p.why_not = read.get(p.key, ([], "the call failed"))
        res.pictures = [p for p in found if p.statements]
        told = {p.doc for p in found} | set(able)
        res.images = [x for x in res.images if x[0] not in told]
        res.images += pictures.left_out(found)
        out = []
        for d in docs:
            new, self.origin[d.name] = pictures.placed(d, [p for p in res.pictures if p.doc == d.name])
            out.append(new if self.origin[d.name] else d)
        return out

    def _rules(self, system: str) -> str:
        return system + P.WITH_PICTURES if any(self.origin.values()) else system

    def _picture(self, e: Evidence) -> pictures.Picture | None:
        lines = self.origin.get(e.doc, {})
        return next((lines[n] for n in range(e.line, e.end + 1) if n in lines), None)

    def look_again(self, judged: list[Finding], res: Result) -> None:
        """A picture can be misread, so it is looked at again before a finding is based on it.

        Another model does that, if there is one.
        """
        about = [
            f
            for f in judged
            if f.verdict != "fine" and any((p := self._picture(e)) and not p.certain for e in f.evidence)
        ]

        def one(f):
            statements = [" ".join(self._statement(e).split()) for e in f.evidence]
            shown = {}
            for n, e in enumerate(f.evidence, 1):
                if p := self._picture(e):
                    shown.setdefault(p.identity, (p, set()))[1].add(n)
            texts = {n for n, e in enumerate(f.evidence, 1) if not self._picture(e)}
            return f, [
                "confirmed" if p.certain else pictures.look_again(self.llm, p, statements, own, texts, self.readers[-1])
                for p, own in shown.values()
            ]

        for f in about:
            f.seen, f.same_model = "potential", self.readers[-1] is None
        for f, answers in self._map(one, about, "picture", res, required=False):
            # What is unclear or missing can be so although the picture shows all of it.
            if "misread" in answers or ("agrees" in answers and f.verdict == "contradiction"):
                why = "did not agree with the first" if "misread" in answers else "found that it shows all of this"
                f.verdict, f.seen, f.same_model = "fine", "", False
                f.explanation = f"A second look at the picture {why}. {f.explanation}"
            elif all(x == "confirmed" for x in answers):
                f.seen = "confirmed"

    def _statement(self, e: Evidence) -> str:
        """Without the mark for pictures, which would tell where it comes from."""
        if not self._picture(e):
            return e.quote
        return re.sub(r"^\[In the picture .*?\] ", "", " ".join(self.by_name[e.doc].lines[e.line - 1 : e.end]))

    def _shown(self, e: Evidence, f: Finding) -> Evidence:
        """As the reports need it: with its excerpt, and its place in the original file."""
        others = {n for x in f.evidence if x.doc == e.doc for n in range(x.line, x.end + 1)}
        lines = excerpt(self.by_name[e.doc], e.line, e.end, e.quote, others)
        p = self._picture(e)
        if p:
            lines = folded(self._statement(e))
        about = f"{p.label}{f' ({p.where})' if p.where else ''}" if p else ""
        places = {"line": self._source(e.doc, e.line), "end": self._source(e.doc, e.end)}
        return replace(e, **places, excerpt=lines, picture=about, image=p.identity if p else "")

    def _source(self, doc: str, line: int) -> int:
        """Converted pages are read by converted line but reported by the line in the original file."""
        return self.by_name[doc].source_line(line)

    # --- claims ----------------------------------------------------------

    def extract(self, docs: list[Doc], res: Result) -> list[Claim]:
        def one(c):
            path = " > ".join(c.doc.heading_path(c.start))
            prompt = f"Document: {c.doc.name}\nSection: {path or '(top)'}\n\n{c.doc.numbered(c.start, c.end)}"
            return c, self.llm.ask(P.EXTRACT, prompt, P.EXTRACT_SCHEMA, "low", "extract")["claims"]

        claims, seen, lost = [], set(), 0
        for c, items in self._map(one, [c for d in docs for c in chunk(d)], "extraction", res):
            for it in items:
                at = locate(c.doc, it["quote"], it["line"])
                if not at:
                    lost += 1
                    continue
                key = (c.doc.name, at, it["statement"])
                if key not in seen:
                    seen.add(key)
                    claims.append(Claim(len(claims) + 1, c.doc.name, *at, it["quote"], it["statement"]))
        res.stats["claims_without_exact_quote"] = lost
        return claims

    def group(self, claims: list[Claim], res: Result) -> list[list[Claim]]:
        if len(claims) < 2:
            return []
        batches = _batches(claims, CLAIMS_PER_GROUPING)
        by_id = {c.id: c for c in claims}

        def one(batch):
            text = "\n".join(f"{c.id}. [{c.doc}:{c.line}] {c.statement}" for c in batch)
            return self.llm.ask(P.GROUP, text, P.GROUP_SCHEMA, "medium", "group")["groups"]

        sets: list[frozenset[int]] = []
        for groups in self._map(one, batches, "grouping", res):
            for g in groups:
                ids = list(dict.fromkeys(i for i in g["claims"] if i in by_id))
                sets += [frozenset(ids[k : k + MAX_GROUP]) for k in range(0, len(ids), MAX_GROUP)]
        sets = [s for s in dict.fromkeys(sets) if len(s) > 1]
        sets = [s for s in sets if not any(s < t for t in sets)]
        return [[by_id[i] for i in sorted(s)] for s in sets]

    # --- solver route ----------------------------------------------------

    def solve(self, groups: list[list[Claim]], res: Result) -> list[Finding]:
        def translate(group):
            text = "\n\n".join(self._claim_text(c) for c in group)
            return group, *build(*self._formalise(text, {str(c.id) for c in group}, "translate"))

        found, translated, bad, unknown = [], set(), 0, 0
        for group, theory, problems in self._map(translate, groups, "translation", res):
            bad += len(problems)
            if theory is None:
                continue
            translated |= {r.rule.claim for r in theory.rules}
            # A rejected rule may be the one that covers the boundary.
            for c in theory.conflicts() + ([] if problems else theory.gaps()):
                found.append((group, theory, c))
            unknown += theory.unknowns
        res.stats |= {
            "groups": len(groups),
            "claims_translated": len(translated),
            "rules_rejected": bad,
            "solver_unknown": unknown,
        }
        findings = []

        # Second translations are requested in parallel, but Z3 objects stay on this thread.
        def second(f):
            try:
                return f, self._retranslate(*f)
            except Unavailable:
                raise
            except LLMError:
                return f, []  # stays a suspicion, only unproved

        again = self._map(second, found, "second translation", res)
        for (group, theory, conflict), rules in again:
            findings.append(self._finding(group, theory, conflict, rules))
        return findings

    def _formalise(self, text: str, ids: set[str], stage: str) -> tuple[dict, set[str]]:
        """Translate to logic, with one chance to correct rules that do not compile."""
        data = self.llm.ask(P.FORMALISE, text, P.FORMALISE_SCHEMA, "low", stage)
        _, problems = build(data, ids)
        if problems:
            fix = (
                f"{text}\n\nYour previous translation had errors. Return the whole corrected translation.\n"
                f"Previous: {data}\nErrors:\n" + "\n".join(problems)
            )
            data = self.llm.ask(P.FORMALISE, fix, P.FORMALISE_SCHEMA, "low", stage)
        return data, ids

    def _claim_text(self, c: Claim) -> str:
        where = " > ".join(self.by_name[c.doc].heading_path(c.line))
        return f"Claim {c.id} [{c.doc}, section: {where or '(top)'}]\nQuote: {c.quote}\nMeaning: {c.statement}"

    def _retranslate(self, group, theory: Theory, conflict: Conflict) -> list[Rule]:
        wanted = [c for c in group if str(c.id) in conflict.claims]
        vocab = "\n".join(f"- {v.name}: {v.sort} {list(v.values) or ''} {v.meaning}" for v in theory.vars.values())
        passages = "\n\n".join(
            f'Claim {c.id}: "{c.quote}"\nPassage:\n{self.by_name[c.doc].numbered(c.line - 5, c.end + 3)}'
            for c in wanted
        )
        data = self.llm.ask(P.RETRANSLATE, f"Variables:\n{vocab}\n\n{passages}", P.RETRANSLATE_SCHEMA, "low", "recheck")
        return [Rule(str(r["claim"]), r["when"], r["then"]) for r in data["rules"]]

    def _finding(self, group, theory: Theory, c: Conflict, second: list[Rule]) -> Finding:
        by_id = {str(x.id): x for x in group}
        check = Theory(list(theory.vars.values()), [r for r in second if r.claim in c.claims])
        if c.kind == "gap":
            again = not check.errors and any(g.context == c.context for g in check.gaps())
        else:
            again = any(set(x.claims) == set(c.claims) for x in check.conflicts())
        evidence = []
        for cid in c.claims:
            x = by_id[cid]
            rules = [f"{r.rule.when} -> {r.rule.then}" for r in theory.rules if r.rule.claim == cid]
            evidence.append(Evidence(x.doc, x.line, x.end, x.quote, rules, again))
        reason = {
            "conflict": "These statements cannot all hold",
            "overlap": "These rules give incompatible results when both conditions apply",
            "dead_rule": "The situation described by one statement is impossible according to the others",
            "gap": "These statements split cases but no rule covers the boundary",
        }[c.kind]
        if c.context:
            reason += f", in the case {c.context}"
        smt2 = theory.smt2(c.claims, c.context) if c.kind != "gap" else ""
        return Finding(
            evidence, {"solver"}, reason + ".", c.kind, c.context, c.scenario, smt2, theory.meanings(c.claims), again
        )

    # --- reader route ----------------------------------------------------

    def prepared(self, docs: list[Doc]) -> list[Doc]:
        """Without lines that are too long to keep the calls within their size."""
        return [wrapped(d, min(LONG_LINE, self.batch_chars // 4)) for d in docs]

    def batches(self, docs: list[Doc]) -> list[list[Chunk]]:
        """What is read together in one call, per pass."""
        pieces = [c for d in docs for c in chunk(d, self.batch_chars // 2)]
        blocks = _blocks(pieces, self.batch_chars, chars)
        # Reading every pair of blocks sends each of them len(blocks) - 1 times.
        related = self.compare == "related" or (self.compare == "auto" and len(blocks) - 1 > 1 + SHARE)
        if related and len(blocks) > 1:
            self.log("looking for related excerpts in all documents, on this computer")
            return with_excerpts(docs, self.batch_chars, chars)
        return _batches(pieces, self.batch_chars, chars)

    def _limited(self, batches: list) -> None:
        times = self.passes * len(self.readers)
        calls, sent = len(batches) * times, sum(chars(c) for b in batches for c in b) * times
        self._agreed(sent)
        if calls > self.max_batches:
            raise TooLarge(
                f"this needs {calls} large reading calls (limit {self.max_batches}). "
                f"See the cost with --dry-run, then accept it with --max-batches {calls}, or check a smaller folder"
            )

    def _agreed(self, sent: int) -> None:
        if self.billed and sent > BILLED_CHARS:
            raise TooLarge(
                f"this sends {sent:,} characters or more, which is billed to the owner of {self.billed}. "
                "If you are the owner, look at --dry-run and then add --accept-cost. "
                "A program that runs this for somebody has to ask that person first"
            )

    def read(self, docs: list[Doc], res: Result) -> list[Finding]:
        def show(part):
            text = [
                f'<document name="{c.doc.name}">\n{c.doc.compact(c.start, c.end)}\n</document>'
                for c in part
                if not c.excerpt
            ]
            others: dict[str, list[Chunk]] = {}
            for c in part:
                if c.excerpt:
                    others.setdefault(c.doc.name, []).append(c)
            return "\n\n".join(text + ([P.EXCERPTS] if others else []) + [_excerpts(x) for x in others.values()])

        batches = self.batches(docs)
        if len(batches) > 1:
            related = any(c.excerpt for b in batches for c in b)
            res.stats["compared"] = "related excerpts" if related else "everything"
            self.log(
                f"documents are read in {len(batches)} parts, each with related excerpts from the others"
                if related
                else f"documents are read in {len(batches)} overlapping batches"
            )
        self._limited(batches)
        # Later passes see the documents in another order, which shifts what gets noticed.
        jobs = [
            (n, b[n % len(b) :] + b[: n % len(b)], model)
            for n in range(self.passes)
            for b in batches
            for model in self.readers
        ]

        def one(job):
            n, batch, model = job
            more = {"model": model} if model else {}
            text = show(batch) + (f"\n\nThis is review pass {n + 1}." if n else "")
            return self.llm.ask(self._rules(P.READ), text, P.READ_SCHEMA, "medium", "read", **more)["findings"]

        out, dropped = [], 0
        for items in self._map(one, jobs, "reading", res):
            for it in items:
                evidence = [self._evidence(e, res) for e in it["evidence"]]
                if evidence and all(evidence):
                    out.append(Finding(evidence, {"reader"}, it["explanation"]))
                else:
                    dropped += 1
        if dropped:
            self.log(f"{dropped} suspicions left out, because what they quote is not in the documents")
        return out

    # --- reading with small models ---------------------------------------

    def close_read(self, docs: list[Doc], res: Result) -> list[Finding]:
        """Every document by itself, in short parts. What conflicts between documents is left to `compared`."""
        self._small_limited(docs)
        lost = []

        def one(c: Chunk) -> list[Finding]:
            part = replace(c.doc, lines=c.doc.lines[c.start - 1 : c.end], linemap=None)
            out = []
            for x in self.llm.ask(P.PLAIN, f"{P.PLAIN_ASK}\n\n{part.text}", P.PLAIN_SCHEMA, "low", "read")[
                "contradictions"
            ]:
                evidence = []
                for q in x["sentences"]:
                    if at := locate(part, q):
                        evidence.append(Evidence(c.doc.name, at[0] + c.start - 1, at[1] + c.start - 1, q))
                    elif n := nearest(part, q, 1, len(part.lines)):
                        evidence.append(
                            Evidence(c.doc.name, n + c.start - 1, n + c.start - 1, part.lines[n - 1].strip())
                        )
                if len(evidence) > 1:
                    out.append(Finding(evidence, {"reader"}, x["explanation"]))
                elif len(x["sentences"]) > 1:
                    lost.append(x)
            return out

        found = self._map(one, [c for d in docs for c in chunk(d)], "reading", res)
        if lost:
            self.log(f"{len(lost)} suspicions left out, because what they quote is not in the documents")
        return [f for some in found for f in some]

    def _small_limited(self, docs: list[Doc]) -> None:
        """Find out before anything is paid for. Models on this computer cost nothing."""
        size = small_size(docs)
        self._agreed(size.sent)
        if size.calls > SMALL_CALLS and not self.llm.gives_odds and self.llm.max_calls is None:
            raise TooLarge(
                f"this needs {size.calls:,} small calls or more (limit {SMALL_CALLS}). See the size with --dry-run, "
                "then accept it with a limit of your own (--max-calls), or check a smaller folder"
            )

    def cross_examined(self, findings: list[Finding], res: Result) -> list[Finding]:
        """Those whose statements still conflict when the model sees nothing else, and is not told what is suspected."""

        def one(f: Finding) -> tuple[Finding, bool]:
            return f, holds(self.llm, [self._passage(e) for e in f.evidence])

        return [f for f, ok in self._map(one, findings, "comparison", res, False, res.unjudged) if ok]

    def _passage(self, e: Evidence) -> str:
        """The whole sentence, as a part of one can mean something else. A line can hold a whole paragraph."""
        doc = self.by_name[e.doc]
        if doc.name not in self.sentences:
            self.sentences[doc.name] = sentences(doc)
        said = doc.plain(e.quote)
        near = [s.text for s in self.sentences[doc.name] if s.line <= e.end and s.end >= e.line]
        return next((s for s in near if said and said in doc.plain(s)), e.quote)

    def _said(self, e: Evidence) -> set:
        """What `merge` compares: a line can hold a whole paragraph, with two different contradictions."""
        return {(e.doc, self._passage(e))}

    def compared(self, docs: list[Doc], res: Result) -> list[Finding]:
        """Suspicions about statements that code put next to each other."""

        def run(fn, items):
            return self._map(fn, items, "comparison", res, required=False)

        return [
            Finding([Evidence(x.doc, x.line, x.end, x.text) for x in (s.a, s.b)], {"reader"}, s.why)
            for s in suspicious(self.llm, docs, run)
        ]

    def _evidence(self, e: dict, res: Result) -> Evidence | None:
        """Only text that is really in the document may be shown as a quote."""
        doc = self.by_name.get(e["document"])
        at = doc and locate(doc, e["quote"], e["line"])
        if not at and (other := self._elsewhere(e)) and (there := locate(other, e["quote"], e["line"])):
            doc, at = other, there
        if at:
            return Evidence(doc.name, *at, e["quote"])
        res.stats["inexact_quotes"] = res.stats.get("inexact_quotes", 0) + 1
        line = nearest(doc, e["quote"], e["line"]) if doc else None
        return Evidence(doc.name, line, line, doc.lines[line - 1].strip()) if line else None

    def _elsewhere(self, e: dict) -> Doc | None:
        """The document that a quote really comes from: models mix up folders, and files with similar names."""
        wanted = [(d, d.plain(e["quote"])) for d in self.by_name.values()]
        found = [d for d, want in wanted if len(want) >= 12 and want in d.plain_text]  # shorter could be anywhere
        same = [d for d in found if d.name.rsplit("/", 1)[-1] == e["document"].rsplit("/", 1)[-1]]
        return same[0] if len(same) == 1 else found[0] if len(found) == 1 else None

    # --- proving ---------------------------------------------------------

    def prove(self, findings: list[Finding], res: Result) -> None:
        """Translate each finding's statements, without revealing the suspicion, and ask the solver."""

        def translate(f):
            text = "\n\n".join(
                f"Claim {n} [{e.doc}, section: {' > '.join(self.by_name[e.doc].heading_path(e.line)) or '(top)'}]\n"
                f"Quote: {e.quote}\nPassage:\n{self.by_name[e.doc].numbered(e.line - 5, e.end + 3)}"
                for n, e in enumerate(f.evidence, 1)
            )
            return f, *self._formalise(text, {str(n) for n in range(1, len(f.evidence) + 1)}, "prove")

        for f, data, ids in self._map(translate, findings, "proof", res, required=False):
            theory, problems = build(data, ids)  # again, to keep Z3 objects on this thread
            # The proof has to be about the problem that was reported: a boundary gap does not
            # support a contradiction, nor does one statement clashing with itself.
            found = theory.conflicts() if theory else []
            if len(f.evidence) > 1:
                found = [c for c in found if len(c.claims) > 1]
            if theory and f.verdict == "gap" and not problems:  # a rejected rule may cover the boundary
                found = theory.gaps() + found
            if not found:
                continue
            strength = {"conflict": 3, "gap": 2, "dead_rule": 1, "overlap": 0}
            c = max(found, key=lambda c: (c.kind == "gap", strength[c.kind], len(c.claims)))
            f.proved, f.kind, f.condition, f.scenario = True, c.kind, c.context, c.scenario
            f.smt2 = theory.smt2(c.claims, c.context) if c.kind != "gap" else ""
            f.names = theory.meanings(c.claims)
            for n, e in enumerate(f.evidence, 1):
                e.proved = str(n) in c.claims
                e.rules = [
                    f"{r.rule.when} -> {r.rule.then}"
                    for r in theory.rules
                    if r.rule.claim == str(n) and str(n) in c.claims
                ]

    # --- judging ---------------------------------------------------------

    def judge(self, f: Finding) -> Finding:
        parts = []
        for n, e in enumerate(f.evidence, 1):
            doc = self.by_name[e.doc]
            where = " > ".join(doc.heading_path(e.line))
            parts.append(
                f'Statement {n} [{e.doc}, line {e.line}, section: {where or "(top)"}]: "{e.quote}"\n'
                f"Surroundings:\n{doc.numbered(e.line - 12, e.end + 12)}"
            )
        prompt = "\n\n".join(parts) + f"\n\nSuspicion: {f.reason}"
        a = self.llm.ask(self._rules(P.JUDGE), prompt, P.JUDGE_SCHEMA, "medium", "judge")
        f.verdict, f.severity, f.title = a["verdict"], a["severity"], a["title"]
        f.explanation, f.suggestion = a["explanation"], a["suggestion"]
        return f

    def deduplicate(self, judged: list[Finding], res: Result) -> list[Finding]:
        """Both routes can describe one mistake through different sentences.

        Keep the most serious copy, then the best supported.
        """
        kept = [f for f in judged if f.verdict != "fine"]
        if len(kept) < 2:
            return judged
        text = "\n\n".join(
            f"{n}. {f.title}\nPlaces: "
            + "; ".join(f'{e.doc}:{e.line} "{e.quote}"' for e in f.evidence)
            + f"\n{f.explanation}"
            for n, f in enumerate(kept, 1)
        )
        try:
            groups = self.llm.ask(P.SAME, text, P.SAME_SCHEMA, "low", "judge")["duplicates"]
        except LLMError as e:
            res.warnings.append(f"duplicate findings were not merged ({e})")
            return judged
        drop: set[int] = set()
        for g in groups:
            ids = [n for n in dict.fromkeys(g) if 1 <= n <= len(kept) and n not in drop]
            if len(ids) < 2:
                continue
            best = min(
                ids,
                key=lambda n: (
                    VERDICTS[kept[n - 1].verdict],
                    SEVERITIES.get(kept[n - 1].severity, 3),
                    not kept[n - 1].proved,
                    -len(kept[n - 1].evidence),
                ),
            )
            for n in ids:
                if n != best:
                    kept[best - 1].sources |= kept[n - 1].sources
                    drop.add(n)
        gone = {id(kept[n - 1]) for n in drop}
        return [f for f in judged if id(f) not in gone]


class Size(NamedTuple):
    parts: int
    pairs: int
    calls: int
    sent: int  # characters, with the instructions, which are repeated in every call


def small_size(docs: list[Doc]) -> Size:
    """What a check with a small model takes at least, before it asks again about what it found."""
    said = statements(docs)
    found = pairs(said)
    parts, groups = [c for d in docs for c in chunk(d)], math.ceil(len(found) / TOGETHER)
    sent = sum(map(chars, parts)) + sum(width(said[n].text) for p in found for n in p)
    sent += len(parts) * len(P.PLAIN + P.PLAIN_ASK) + groups * len(P.PAIRS)
    return Size(len(parts), len(found), len(parts) + groups, sent)


def chars(c: Chunk) -> int:
    return sum(map(width, c.doc.lines[c.start - 1 : c.end]))


def _excerpts(chunks: list[Chunk]) -> str:
    """Pieces of one document, with the headings they are under and joined where nothing is left out."""
    doc, out, last, where = chunks[0].doc, [], 0, None
    chunks = sorted(chunks, key=lambda c: c.start)
    joined: list[Chunk] = []
    for c in chunks:
        if joined and not any(x.strip() for x in doc.lines[last : c.start - 1]):
            joined[-1] = replace(joined[-1], end=c.end)
        else:
            joined.append(c)
        last = c.end
    for c in joined:
        path = " > ".join(doc.heading_path(c.start))
        title = f"[section: {path or '(top)'}]\n" if path != where else ""
        out.append(title + doc.compact(c.start, c.end).strip())
        where = path
    return f'<document name="{doc.name}" excerpts="yes">\n' + "\n[...]\n".join(out) + "\n</document>"


def _batches(items: list, limit: int, size=lambda x: 1) -> list[list]:
    """Everything together if it fits. Otherwise half-size blocks, with every pair of blocks
    seen together, so that no two items are never compared."""
    blocks = _blocks(items, limit, size)
    if len(blocks) == 1:
        return blocks
    return [a + b for i, a in enumerate(blocks) for b in blocks[i + 1 :]]


def _blocks(items: list, limit: int, size) -> list[list]:
    """Everything, or parts of half the limit."""
    if sum(map(size, items)) <= limit:
        return [items]
    blocks, current, used = [], [], 0
    for x in items:
        if current and used + size(x) > limit // 2:
            blocks.append(current)
            current, used = [], 0
        current.append(x)
        used += size(x)
    return [*blocks, current]


def build(data: dict, ids: set[str]) -> tuple[Theory | None, list[str]]:
    problems, variables = [], {}
    for v in data["variables"]:
        if not re.fullmatch(r"[A-Za-z_]\w*", v["name"]) or v["name"] in ("True", "False", "implies", "iff"):
            problems.append(f"bad variable name {v['name']!r}")
        elif v["name"] in variables:
            problems.append(f"variable {v['name']!r} declared twice")
        else:
            variables[v["name"]] = Var(v["name"], v["sort"], tuple(v["values"]), v["closed"], v["meaning"])
    rules = [Rule(str(r["claim"]), r["when"], r["then"]) for r in data["rules"] if str(r["claim"]) in ids]
    try:
        theory = Theory(list(variables.values()), rules)
    except RuleError as e:
        return None, [*problems, str(e)]
    return theory, problems + [f"claim {r.claim}: {msg}" for r, msg in theory.errors]


def _lines(e: Evidence) -> set:
    return {(e.doc, n) for n in range(e.line, e.end + 1)}


def _same_place(f: Finding, g: Finding, spots) -> bool:
    """One shared line is not enough: a sentence can be part of two different problems."""
    a, b = (set().union(*map(spots, x.evidence)) for x in (f, g))
    return a == b or len({min(spots(e)) for e in f.evidence if spots(e) & b}) >= 2


def merge(findings: list[Finding], spots=_lines) -> list[Finding]:
    """Combine suspicions about the same places. Every reason is kept for the judge."""
    out: list[Finding] = []
    for f in sorted(findings, key=lambda f: ("solver" not in f.sources, not f.proved, len(f.evidence))):
        for g in out:
            if _same_place(f, g, spots):
                g.sources |= f.sources
                if f.reason not in g.reason:
                    g.reason += f"\nAlso: {f.reason}"
                for e in f.evidence:
                    if not any(spots(e) & spots(x) for x in g.evidence):
                        g.evidence.append(replace(e, proved=False, rules=[]))  # not in g's proof, nor in its words
                break
        else:
            out.append(f)
    return out
