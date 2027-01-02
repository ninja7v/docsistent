"""What a check finds, for everything that makes, compares or shows it."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import TYPE_CHECKING

from .document import Doc

if TYPE_CHECKING:
    from .links import BrokenLink
    from .pictures import Picture

VERDICTS = {"contradiction": 0, "gap": 1, "ambiguous": 2}
SEVERITIES = {"high": 0, "medium": 1, "low": 2}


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
    pictures: list[Picture] = field(default_factory=list)  # read and compared
    unjudged: list[Finding] = field(default_factory=list)  # suspicions that nobody could judge, with why
    stopped: bool = False  # by a limit or a refused key: the same command can finish the rest

    @cached_property
    def _by_name(self) -> dict[str, Doc]:
        return {d.name: d for d in reversed(self.docs)}  # the first, if there are several

    def doc(self, name: str) -> Doc:
        return self._by_name.get(name) or Doc(name, [])

    def place(self, name: str, line: int) -> str:
        return self.doc(name).place(line)


def lines_of(e: Evidence) -> set:
    return {(e.doc, n) for n in range(e.line, e.end + 1)}


def _same_place(f: Finding, g: Finding, spots) -> bool:
    """One shared line is not enough: a sentence can be part of two different problems."""
    a, b = (set().union(*map(spots, x.evidence)) for x in (f, g))
    return a == b or len({min(spots(e)) for e in f.evidence if spots(e) & b}) >= 2


def merge(findings: list[Finding], spots=lines_of) -> list[Finding]:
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
