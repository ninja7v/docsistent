"""Findings the user has accepted, kept in a file so that only new ones are reported.

The model words and quotes the same problem differently each time, so an accepted finding is recognised
by the text it is about: every statement has to overlap one that was accepted. When that text changes,
the finding is reported again.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .document import Doc
from .findings import Evidence, Finding, Result


class BaselineError(Exception):
    pass


class Baseline:
    def __init__(self, findings: list[dict] | None = None, links: list[dict] | None = None):
        self.findings, self.links = findings or [], links or []

    @classmethod
    def read(cls, path: Path) -> Baseline:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as e:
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
        out = json.dumps(data, indent=2, ensure_ascii=False)
        # Halves of characters, as in some file names, have to be the same when they are read again.
        out = re.sub("[\ud800-\udfff]", lambda m: f"\\u{ord(m[0]):04x}", out)
        path.write_text(out + "\n", encoding="utf-8")

    def apply(self, res: Result) -> None:
        """Move the accepted findings and links out of the result."""
        docs = {d.name: d for d in res.docs}
        known = {(b["doc"], b["target"]) for b in self.links}
        res.accepted = [f for f in res.findings if any(_same(f, x, docs) for x in self.findings)]
        res.accepted_links = [b for b in res.links if (b.doc, b.target) in known]
        gone = {id(x) for x in (*res.accepted, *res.accepted_links)}
        res.findings = [f for f in res.findings if id(f) not in gone]
        res.links = [b for b in res.links if id(b) not in gone]

    def update(self, res: Result) -> None:
        """Accept what `apply` left over, and forget entries whose text is gone.

        An entry that was merely not found this time stays: runs differ.
        """
        docs = {d.name: d for d in res.docs}

        shown = {p.identity for p in res.pictures}
        unread = {doc for doc, _, _ in res.images}

        def present(e):
            if e.get("image"):  # unknown if not all pictures were read this time
                return e["image"] in shown or not shown or e["doc"] in unread
            return e["doc"] not in docs or docs[e["doc"]].plain(e["quote"]) in docs[e["doc"]].plain_text

        broken = {(b.doc, b.target) for b in res.accepted_links}
        self.findings = [x for x in self.findings if all(map(present, x["evidence"]))] + [
            _entry(f) for f in res.findings
        ]
        self.links = [b for b in self.links if b["doc"] not in docs or (b["doc"], b["target"]) in broken]
        self.links += [{"doc": d, "target": t} for d, t in dict.fromkeys((b.doc, b.target) for b in res.links)]

    def accept(self, res: Result, ids: set[str]) -> list[Finding]:
        """Accept only these of what `apply` left over."""
        chosen = [f for f in res.findings if f.id in ids]
        self.findings = self.findings + [_entry(f) for f in chosen]
        res.accepted += chosen
        res.findings = [f for f in res.findings if f.id not in ids]
        return chosen


def _entry(f: Finding) -> dict:
    return {"title": f.title, "verdict": f.verdict, "evidence": list(map(_place, f.evidence))}


def _place(e: Evidence) -> dict:
    return {"doc": e.doc, "quote": e.quote} | ({"image": e.image} if e.image else {})


def _overlap(doc: Doc, a: str, b: str) -> bool:
    """Whether two quotes share a passage of the document. A long line can hold several unrelated statements."""

    def spans(quote):
        q = doc.plain(quote)
        return [(m.start(), m.start() + len(q)) for m in re.finditer(re.escape(q), doc.plain_text)] if q else []

    theirs = spans(b)
    return any(s < y and x < e for s, e in spans(a) for x, y in theirs)


def _same(f: Finding, entry: dict, docs: dict[str, Doc]) -> bool:
    hits = []
    for e in f.evidence:
        hit = {
            n
            for n, x in enumerate(entry["evidence"])
            if x["doc"] == e.doc
            and x.get("image", "") == e.image  # a model describes the same picture in other words each time
            and (e.image or (e.doc in docs and _overlap(docs[e.doc], e.quote, x["quote"])))
        }
        if not hit:  # a statement that was never accepted
            return False
        hits.append(hit)
    # One shared statement is not enough: it can be part of a different problem.
    return len(set().union(*hits)) >= min(2, len(entry["evidence"]))
