"""Compare ways of reading, without judging and proving: which planted errors does the reader suspect?

usage: python bench/read.py [--saved] SET MODEL:CHARS[:RUN[:short]] ...
CHARS is read at once. RUN numbers repeated tries. "short" also drops small words, such as "the" and "is".
Several setups are also scored together, as if all of them had read the documents.
Uses Claude Code; answers are kept in bench/work/read. With --saved only those are scored, so nothing is paid.
"""

import re
import sys
import time

import bench
from docsistent.document import Doc
from docsistent.errors import Unavailable
from docsistent.llm import LLM
from docsistent.load import load
from docsistent.pipeline import Checker, Result, merge

SMALL = re.compile(
    r"\b(?:the|a|an|is|are|was|were|be|been|of|that|which|this|these|it|its|will|also|for|as|to)\b ?", re.I
)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    name, *setups = sorted(sys.argv[1:], key="--saved".__eq__)
    folder, spots = bench.plant(name)
    compare(name, load([str(folder)], 1, [], lambda m: None, [], False), spots, setups)


def unpaid(*a):
    raise Unavailable("no saved answer for this")


def compare(name, docs, spots, setups):
    saved, setups = "--saved" in setups, [s for s in setups if s != "--saved"]
    real = [p for p in spots if p[0] != "D"]
    print(f"{name}: {sum(len(d.text) for d in docs):,} characters, {len(real)} errors, {len(spots) - len(real)} decoys")

    def cited(f, spot):
        doc, *lines = spot
        return any(e.doc == doc and any(e.line <= n <= e.end for n in lines) for e in f.evidence)

    def score(title, found):
        hit = [p for p in real if any(all(cited(f, s) for s in spots[p]) for f in found)]
        decoys = [p for p in spots if p[0] == "D" and any(cited(f, s) for f in found for s in spots[p])]
        other = [f for f in found if not any(cited(f, s) for x in spots.values() for s in x)]
        print(f"\n{title}\n  {len(hit)} of {len(real)}, {len(decoys)} decoys, {len(other)} other suspicions")
        print(
            f"  missed: {', '.join(p for p in real if p not in hit) or 'nothing'}; decoys: {', '.join(decoys) or '-'}"
        )

    everything, compact = [], Doc.compact
    for setup in setups:
        parts = setup.split(":")
        model, chars, run, short = parts + ["", "", "1", ""][len(parts) :]
        Doc.compact = (lambda self, a, b: SMALL.sub("", compact(self, a, b))) if short else compact
        llm = LLM("cli", model, bench.HERE / "work" / "read" / run)
        if saved:
            llm._cli = unpaid
        checker = Checker(llm, max_batches=1000, batch_chars=int(chars))
        checker.by_name = {d.name: d for d in docs}
        res, start = Result(docs), time.time()
        found = checker.read(docs, res)
        for e in (e for f in found for e in f.evidence):  # pages and such, as in the reports
            e.line, e.end = checker._source(e.doc, e.line), checker._source(e.doc, e.end)
        everything += found
        score(
            f"{setup}: {llm.calls} calls, {llm.cached} from cache, {time.time() - start:.0f} s, ${llm.cost:.2f}, "
            f"{res.stats.get('inexact_quotes', 0)} inexact quotes {' '.join(res.warnings)}",
            merge(found),
        )
    if len(setups) > 1:
        score("all together", merge(everything))


if __name__ == "__main__":
    main()
