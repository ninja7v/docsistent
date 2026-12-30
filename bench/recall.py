"""Does the search for related excerpts bring contradictions together? Free: it makes no calls.

usage: python bench/recall.py SET CHARS ... [--among FOLDER]
The contradictions are those in the saved answers of bench/read.py, which had read the whole set at once.
CHARS is read per call: small numbers imitate sets that are much larger than what fits in a call.
The documents in FOLDER are added, to hide the contradictions among other subjects.
"""

import json
import sys
import time

import bench
from docsistent.load import load
from docsistent.pipeline import Checker, Result, chars
from docsistent.related import with_excerpts


class Saved:
    def __init__(self, findings):
        self.findings = findings

    def ask(self, *a, **k):
        return {"findings": self.findings}


def known(docs):
    """The places of every contradiction in the saved answers about these documents."""
    checker, out = Checker(None, batch_chars=10**9, compare="all"), {}
    checker.by_name = {d.name: d for d in docs}
    names = {d.name.rsplit("/", 1)[-1] for d in docs}
    for file in (bench.HERE / "work" / "read").glob("*/*.json"):
        findings = json.loads(file.read_text(encoding="utf-8")).get("findings", [])
        if {e["document"].rsplit("/", 1)[-1] for f in findings for e in f["evidence"]} <= names:
            checker.llm = Saved(findings)
            for f in checker.read(docs, Result(docs)):
                out[tuple(sorted({(e.doc, e.line, e.end) for e in f.evidence}))] = True
    return list(out)


def measure(name, docs, limits, others=()):
    found = known(docs)
    docs = [*docs, *others]
    total = sum(len(d.text) for d in docs)
    print(f"{name}: {len(docs):,} documents, {total:,} characters, {len(found)} contradictions in saved answers")
    for limit in limits:
        start = time.time()
        calls = with_excerpts(docs, limit, chars)

        def held(call, places):
            return sum(any(c.doc.name == d and c.start <= a and b <= c.end for c in call) for d, a, b in places)

        full = [[c for c in call if not c.excerpt] for call in calls]
        split = [f for f in found if not any(held(c, f) == len(f) for c in full)]
        whole = sum(any(held(c, f) == len(f) for c in calls) for f in split)
        two = sum(any(held(c, f) > 1 for c in calls) for f in split)
        print(
            f"  {limit:,} per call: {len(calls)} calls, {sum(chars(c) for x in calls for c in x) / total:.1f} "
            f"times the text, {time.time() - start:.0f} s. Of {len(split)} spread over calls, "
            f"{whole / len(split):.0%} came together, {two / len(split):.0%} at least two places"
        )


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    name, *limits = sys.argv[1:]
    others = []
    if "--among" in limits:
        others = load([limits.pop()], 1, [], lambda m: None, [], False)
        limits.remove("--among")
    folder, _ = bench.plant(name)
    measure(name, load([str(folder)], 1, [], lambda m: None, [], False), map(int, limits), others)
