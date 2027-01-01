"""What each part of docsistent adds: the model alone, the search for pairs, the judge and the solver.

usage: python bench/parts.py fetch                                     choose the articles (once, free)
       python bench/parts.py dev|test --backend B --model M [--solver] [--limit N] [--saved]

Every article is checked by itself, by the same model in every row, so the rows only differ in what docsistent does:

alone             one plain question with the article, as somebody would ask it in a chat
usual             what docsistent does with large models: its long reading prompt, and a judge that sees each suspicion
                  with its surroundings
  + solver        only what Z3 confirms of that, from a translation by the same model (only with --solver)
small: suspected  what it does with small models (--small-model): the plain question, and pairs of similar sentences
                  that code finds and the model compares
  + asked again   only those whose sentences still conflict for the model when it sees nothing else
  + judge         and that the judge accepts: this is what docsistent reports
  + solver        and that Z3 confirms

The articles are from ContraDoc (Li et al. 2024, Apache-2.0), where people checked each contradiction. Only those are
used whose other half is known and still in the text: a contradiction counts as found if one finding cites both halves.
dev is for trying things out. test has other articles: run it once a design is fixed, and do not change it after that.
"""

import argparse
import hashlib
import json
import random
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from labelled import CONTRADOC, get, sentences

from docsistent import chat
from docsistent.document import Doc
from docsistent.llm import LLM, LLMError
from docsistent.pipeline import Checker, Evidence, Finding, Result

HERE = Path(__file__).parent
REAL, WORK = HERE / "real" / "parts", HERE / "work" / "parts"
EACH = 40  # of each kind in each set, or as many as there are


def plain(text: str) -> str:
    return re.sub(r"\W+", " ", text).strip().lower()


def halves(x: dict) -> tuple[list[str], int, list[int]] | None:
    """The lines of an article, the number of the false one, and of those it contradicts."""
    lines = sentences(x["text"])
    flat = [plain(line) for line in lines]
    at = [n for n, line in enumerate(flat, 1) if plain(x["evidence"]) in line]
    refs = x.get("ref sentences") or []
    other = set()
    for ref in [refs] if isinstance(refs, str) else refs:
        for part in map(plain, sentences(ref)):
            if len(part) > 15:
                other |= {n for n, s in enumerate(flat, 1) if part in s or (len(s) > 15 and s in part)}
    other -= set(at)
    return (lines, at[0], sorted(other)) if len(at) == 1 and other else None


def fetch() -> None:
    data, pick, used = json.loads(get(CONTRADOC)), random.Random(1), set()
    kinds = {}
    for kind in ("pos", "neg"):
        chosen = [x for x in data[kind].values() if x["doc_type"] == "wiki"]
        pick.shuffle(chosen)
        kinds[kind] = []
        for x in chosen:
            start = plain(x["text"])[:50]  # the same article can be there several times, also in the other kind
            found = halves(x) if kind == "pos" else (sentences(x["text"]), None, [])
            if start not in used and found:
                used.add(start)
                kinds[kind].append(found)
    sets = {"dev": [], "test": []}
    for found in kinds.values():
        half = min(EACH, len(found) // 2)
        sets["dev"] += found[:half]
        sets["test"] += found[half : 2 * half]
    REAL.mkdir(parents=True, exist_ok=True)
    for name, articles in sets.items():
        pick.shuffle(articles)
        out = [{"name": f"{name}-{n}.txt", "lines": a, "at": b, "other": c} for n, (a, b, c) in enumerate(articles, 1)]
        (REAL / f"{name}.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
        print(name, len(out), "articles,", sum(bool(a["at"]) for a in out), "with a contradiction")


class Quick(LLM):
    """Without long thinking, which takes minutes for each question on an ordinary computer."""

    def ask(self, system, prompt, schema, effort="medium", *a, **k):
        return super().ask(system, prompt, schema, "low", *a, **k)


class Saved(Quick):
    def ask(self, *a, **k):
        before = self.cached
        out = super().ask(*a, **k)
        if self.cached == before:
            raise SystemExit("an answer is not saved")
        return out


def check(llm, article: dict, solver: bool) -> dict:
    """Everything that any row needs, for one article."""
    doc = Doc(article["name"], article["lines"])
    checker, res = Checker(llm, workers=1, small=True), Result([doc])
    checker.by_name = {doc.name: doc}
    seconds, failed = Counter(), []

    def part(what, fn):
        start = time.monotonic()
        try:
            return fn()
        except LLMError as e:
            failed.append(f"{what}: {str(e)[:150]}")
            return []
        finally:
            seconds[what] += time.monotonic() - start

    def accepted(found):
        out = []
        for f in found:
            g = Finding([Evidence(e.doc, e.line, e.end, e.quote) for e in f.evidence], {"reader"}, f.reason)
            out += [g for g in part("judge", lambda g=g: [checker.judge(g)]) if g.verdict != "fine"]
        return out

    alone = part("alone", lambda: checker.close_read([doc], res))
    suspected = alone + part("pairs", lambda: checker.compared([doc], res))
    again = part("again", lambda: checker.cross_examined(suspected, res))
    final = accepted(again)
    usual = accepted(part("read", lambda: checker.read([doc], res)))
    rows = {
        "alone": alone,
        "usual": usual,
        "small: suspected": suspected,
        "  + asked again": again,
        "  + judge": final,
    }
    if solver:
        part("solver", lambda: checker.prove([*usual, *final], res) or [])
        proved = {"usual + solver": [f for f in usual if f.proved], "  + solver": [f for f in final if f.proved]}
        order = ["alone", "usual", "usual + solver", *list(rows)[2:], "  + solver"]
        rows = {row: (rows | proved)[row] for row in order}
    return {
        "name": article["name"],
        "rows": {row: sorted({tuple(spots(f)) for f in found}) for row, found in rows.items()},
        "seconds": seconds,
        "failed": failed + res.warnings,
    }


def spots(f: Finding) -> list[int]:
    return sorted({n for e in f.evidence for n in range(e.line, e.end + 1)})


def score(articles: list[dict], results: list[dict]) -> None:
    by_name = {a["name"]: a for a in articles}
    bad = sum(bool(a["at"]) for a in articles)
    print(f"{'':18} {'contradictions':15} {'clean articles':15} {'findings':9} {'findings':9}")
    print(f"{'':18} {'found':15} {'with a finding':15} {'in those':9} {'in all':9}")
    for row in results[0]["rows"]:
        hit = flagged = alarms = total = 0
        for r in results:
            a, found = by_name[r["name"]], r["rows"][row]
            total += len(found)
            if a["at"]:
                hit += any(a["at"] in x and any(n in x for n in a["other"]) for x in found)
            else:
                alarms += len(found)
                flagged += bool(found)
        print(f"{row:18} {f'{hit} of {bad}':15} {f'{flagged} of {len(articles) - bad}':15} {alarms:<9} {total:<9}")
    spent = sum((Counter(r["seconds"]) for r in results), Counter())
    print("seconds per article:", {k: round(v / len(results), 1) for k, v in spent.items()})
    failed = [x for r in results for x in r["failed"]]
    print(f"failed calls: {len(failed)}", *sorted(set(failed))[:5], sep="\n  ")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("set", choices=("fetch", "dev", "test"))
    p.add_argument("--backend", default="ollama")
    p.add_argument("--model")
    p.add_argument("--base-url")
    p.add_argument("--limit", type=int)
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--max-calls", type=int)
    p.add_argument("--solver", action="store_true", help="the slowest part")
    p.add_argument("--saved", action="store_true")
    a = p.parse_args()
    if a.set == "fetch":
        return fetch()
    articles = json.loads((REAL / f"{a.set}.json").read_text(encoding="utf-8"))[: a.limit]
    cache = WORK / "answers"
    llm = (Saved if a.saved else Quick)(a.backend, a.model, cache, a.base_url, a.max_calls)
    if a.backend in ("ollama", "openai-compatible"):
        chat.LONGEST_ANSWER = 2000  # the articles are short, and small models can repeat themselves
    results = []
    with ThreadPoolExecutor(a.workers) as pool:
        for n, r in enumerate(pool.map(lambda x: check(llm, x, a.solver), articles), 1):
            results.append(r)
            print(f"{n}/{len(articles)} {r['name']}", {k: len(v) for k, v in r["rows"].items()}, flush=True)
    name = hashlib.sha256(f"{a.backend} {a.model}".encode()).hexdigest()[:8]
    (WORK / f"{a.set}-{name}.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    print(f"\n{a.set}, {a.backend} {a.model or ''}")
    score(articles, results)


if __name__ == "__main__":
    main()
