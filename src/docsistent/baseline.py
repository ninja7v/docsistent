"""Findings the user has accepted, kept in a file so that only new ones are reported.

The model words and quotes the same problem differently each time, so an accepted finding is recognised
by the text it is about: every statement has to overlap one that was accepted. When that text changes,
the finding is reported again.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .load import Doc, normalise
from .pipeline import Finding, Result


class BaselineError(Exception):
    pass


class Baseline:
    def __init__(self, findings: list[dict] | None = None, links: list[dict] | None = None):
        self.findings, self.links = findings or [], links or []

    @classmethod
    def read(cls, path: Path) -> Baseline:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise BaselineError(f"cannot read the baseline {path}: {e}") from e
        try:
            for f in data["findings"]:
                if not f["evidence"] or not all(isinstance(e[k], str) for e in f["evidence"] for k in ("doc", "quote")):
                    raise TypeError
            for b in data["broken_links"]:
                if not all(isinstance(b[k], str) for k in ("doc", "target")):
                    raise TypeError
        except (KeyError, TypeError) as e:
            raise BaselineError(f"{path} is not a docsistent baseline") from e
        return cls(data["findings"], data["broken_links"])

    def write(self, path: Path) -> None:
        data = {"version": 1, "findings": self.findings, "broken_links": self.links}
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def apply(self, res: Result) -> None:
        """Move the accepted findings and links out of the result."""
        texts = _texts(res.docs)
        known = {(b["doc"], b["target"]) for b in self.links}
        res.accepted = [f for f in res.findings if any(_same(f, x, texts) for x in self.findings)]
        res.accepted_links = [b for b in res.links if (b.doc, b.target) in known]
        gone = {id(x) for x in (*res.accepted, *res.accepted_links)}
        res.findings = [f for f in res.findings if id(f) not in gone]
        res.links = [b for b in res.links if id(b) not in gone]

    def update(self, res: Result) -> None:
        """Accept what `apply` left over, and forget entries whose text is gone.

        An entry that was merely not found this time stays: runs differ.
        """
        texts = _texts(res.docs)

        def present(e):
            return e["doc"] not in texts or normalise(e["quote"]) in texts[e["doc"]]

        broken = {(b.doc, b.target) for b in res.accepted_links}
        self.findings = [x for x in self.findings if all(map(present, x["evidence"]))] + [
            _entry(f) for f in res.findings
        ]
        self.links = [b for b in self.links if b["doc"] not in texts or (b["doc"], b["target"]) in broken]
        self.links += [{"doc": d, "target": t} for d, t in dict.fromkeys((b.doc, b.target) for b in res.links)]


def _entry(f: Finding) -> dict:
    return {"title": f.title, "verdict": f.verdict, "evidence": [{"doc": e.doc, "quote": e.quote} for e in f.evidence]}


def _texts(docs: list[Doc]) -> dict[str, str]:
    return {d.name: " ".join(x for x in map(normalise, d.lines) if x) for d in docs}


def _overlap(text: str, a: str, b: str) -> bool:
    """Whether two quotes share a passage of the text. A long line can hold several unrelated statements."""

    def spans(quote):
        q = normalise(quote)
        return [(m.start(), m.start() + len(q)) for m in re.finditer(re.escape(q), text)] if q else []

    theirs = spans(b)
    return any(s < y and x < e for s, e in spans(a) for x, y in theirs)


def _same(f: Finding, entry: dict, texts: dict[str, str]) -> bool:
    hits = []
    for e in f.evidence:
        hit = {
            n
            for n, x in enumerate(entry["evidence"])
            if x["doc"] == e.doc and e.doc in texts and _overlap(texts[e.doc], e.quote, x["quote"])
        }
        if not hit:  # a statement that was never accepted
            return False
        hits.append(hit)
    # One shared statement is not enough: it can be part of a different problem.
    return len(set().union(*hits)) >= min(2, len(entry["evidence"]))
