"""Score docsistent on contradictions that were not written for it.

usage: python bench/labelled.py fetch                                  download the documents (once, free)
       python bench/labelled.py before|articles [--saved] [--run N] [docsistent options]
       python bench/labelled.py after|proof [--saved] [--run N]        with the default models

before    documentation of real projects, just before its maintainers corrected a contradiction in it
after     the same after the correction: what is still reported about it is a false alarm. Only the suspicions about the
          corrected places are judged, as the rest was judged before
articles  Wikipedia articles from ContraDoc (Li et al. 2024, Apache-2.0). A language model put a contradiction in half
          of them, and people checked every one.
proof     the statements of each correction before (they conflict) and after it (they do not)

The labels of the corrections are in fixes.json: places are given by words that occur in one line only.
Costs money, except with --saved, which only uses the answers of earlier runs.
--run 2 asks everything again and keeps its answers apart from those of run 1, to see how much the results vary.
"""

import json
import random
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import docsistent.cli as cli
from docsistent.errors import LLMError
from docsistent.llm import LLM, SECOND_READER, reading_size
from docsistent.load import load
from docsistent.pipeline import Checker, Evidence, Finding, Result, merge

HERE = Path(__file__).parent
REAL, WORK = HERE / "real" / "labelled", HERE / "work" / "labelled"
FIXES = json.loads((HERE / "fixes.json").read_text(encoding="utf-8"))
CONTRADOC = "https://raw.githubusercontent.com/ddhruvkr/CONTRADOC/main/ContraDoc.json"
ARTICLES = 25  # of each kind


def answers(run: int) -> Path:
    return WORK / ("answers" if run == 1 else f"answers-{run}")


def get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "docsistent-benchmark"})
    with urllib.request.urlopen(request, timeout=60) as r:
        return r.read()


def fetch() -> None:
    for fix in FIXES:
        for when in ("before", "after"):
            for file in fix["files"]:
                path = REAL / when / fix["id"] / file
                if not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(
                        get(f"https://raw.githubusercontent.com/{fix['repo']}/{fix[when]}/{urllib.parse.quote(file)}")
                    )
    folder = REAL / "articles"
    if (REAL / "articles.json").exists():  # written last
        return
    data, pick, used = json.loads(get(CONTRADOC)), random.Random(0), set()
    folder.mkdir(parents=True, exist_ok=True)
    articles = []
    for kind in ("pos", "neg"):
        chosen = [x for x in data[kind].values() if x["doc_type"] == "wiki"]
        pick.shuffle(chosen)
        count = 0
        for x in chosen:
            start = x["text"][:50]  # several versions of one article would contradict each other
            lines = sentences(x["text"])
            at = [n for n, line in enumerate(lines, 1) if x["evidence"].strip() in line] if kind == "pos" else [None]
            if start not in used and count < ARTICLES and len(at) == 1:
                used.add(start)
                count += 1
                articles.append((lines, at[0]))
    pick.shuffle(articles)  # the names must not tell which are which
    labels = {}
    for number, (lines, at) in enumerate(articles, 1):
        name = f"article-{number}.txt"
        (folder / name).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        labels[name] = at
    (REAL / "articles.json").write_text(json.dumps(labels, indent=1), encoding="utf-8")


def sentences(text: str) -> list[str]:
    """One in each line, as places are lines."""
    return [x.strip() for x in re.split(r"(?<=[.!?])\s+(?=[A-Z\"'])|\n+", text) if x.strip()]


def places(fix: dict, when: str) -> list[list[tuple[str, int]]]:
    """For each side of the contradiction the lines that state it."""
    out = []
    for side in fix["sides"]:
        found = []
        for words in side[when]:
            hits = [
                (f"{fix['id']}/{file}", n)
                for file in fix["files"]
                for n, line in enumerate((REAL / when / fix["id"] / file).read_text(encoding="utf-8").splitlines(), 1)
                if words in line
            ]
            if len(hits) != 1:
                raise SystemExit(f"{fix['id']}, {when}: {words!r} is in {len(hits)} lines")
            found += hits
        out.append(found)
    return out


def cites(finding: dict, spots: list[tuple[str, int]]) -> bool:
    # A sentence can go on in the next line, and models may quote only its other half.
    return any(e["doc"] == doc and e["line"] - 1 <= n <= e["end"] + 1 for e in finding["evidence"] for doc, n in spots)


def report(name: str, saved: bool, options: list[str], run: int = 1) -> dict:
    out = WORK / f"{name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    usual = ["--no-gitignore", "--format", "json", "--fail-on", "never", "--cache-dir", str(answers(run))]
    cli.main([str(REAL / name), "-o", str(out), *usual, *options, *(["--max-calls", "0"] if saved else [])])
    if not out.exists() or not out.stat().st_size:  # it is created before the first call
        raise SystemExit("the check did not finish")
    data = json.loads(out.read_text(encoding="utf-8"))
    if data["warnings"]:
        raise SystemExit("some calls failed, so there is no valid score:\n" + "\n".join(data["warnings"]))
    return data


def model(saved: bool, run: int = 1) -> LLM:
    return LLM("auto", None, answers(run), max_calls=0 if saved else None)


def share(n: int, of: int) -> str:
    return f"{n} of {of} ({n / of:.0%})" if of else "none"


def score_before(data: dict) -> None:
    reported = supported = 0
    for fix in FIXES:
        sides = places(fix, "before")
        found, dismissed = (
            [f for f in data[k] if all(cites(f, side) for side in sides)] for k in ("findings", "dismissed")
        )
        reported += bool(found)
        supported += any(f["proved"] for f in found)
        state = f"reported as {found[0]['verdict']}" if found else "judged fine" if dismissed else "not suspected"
        print(f"  {fix['id']:18} {state}{', supported by the solver' if any(f['proved'] for f in found) else ''}")
    print(f"found: {share(reported, len(FIXES))}; supported by the solver: {supported}")
    print(f"findings in all: {len(data['findings'])}, dismissed: {len(data['dismissed'])}")


def score_after(saved: bool, run: int) -> None:
    llm = model(saved, run)
    docs = load([str(REAL / "after")], 1, [], lambda m: None, [], False)
    checker = Checker(llm, batch_chars=reading_size("auto", None), readers=(None, SECOND_READER))
    docs, res = checker.prepared(docs), Result(docs)
    checker.by_name = {d.name: d for d in docs}
    suspicions = merge(checker.read(docs, res))
    suspected = reported = 0
    left = [fix for fix in FIXES if all(side["after"] for side in fix["sides"])]  # not just deleted
    for fix in left:
        sides = places(fix, "after")
        about = [f for f in suspicions if all(cites({"evidence": [vars(e) for e in f.evidence]}, s) for s in sides)]
        judged = [checker.judge(f) for f in about]
        wrong = [f for f in judged if f.verdict != "fine"]
        suspected, reported = suspected + bool(about), reported + bool(wrong)
        state = "reported" if wrong else "judged fine" if about else "not suspected"
        print(f"  {fix['id']:18} {state}")
        for f in wrong:
            print(f"    {f.verdict} [{f.severity}] {f.title}: {f.explanation}")
    if res.warnings:
        raise SystemExit("\n".join(res.warnings))
    print(f"still suspected: {share(suspected, len(left))}; still reported: {share(reported, len(left))}")
    print(f"{llm.calls} calls, {llm.cached} from cache, ${llm.cost:.2f}")


def score_articles(data: dict) -> None:
    labels = json.loads((REAL / "articles.json").read_text(encoding="utf-8"))
    wrong = {doc: n for doc, n in labels.items() if n}

    def about(findings, doc):
        return [f for f in findings if any(e["doc"] == doc for e in f["evidence"])]

    def right(f):
        return any(e["doc"] in wrong and e["line"] <= wrong[e["doc"]] <= e["end"] for e in f["evidence"])

    hit = {doc for doc in wrong if any(right(f) for f in about(data["findings"], doc))}
    lost = {doc for doc in set(wrong) - hit if any(right(f) for f in about(data["dismissed"], doc))}
    alarms = [f for f in data["findings"] if not any(e["doc"] in wrong for e in f["evidence"])]
    other = [f for f in data["findings"] if not right(f) and f not in alarms]
    clean = {doc for doc, n in labels.items() if not n and about(data["findings"], doc)}
    good = [f for f in data["findings"] if right(f)]
    print(f"contradictions found: {share(len(hit), len(wrong))}")
    print(f"  suspected, but judged fine: {len(lost)}; never suspected: {len(wrong) - len(hit) - len(lost)}")
    print(f"articles without one that got a finding: {share(len(clean), len(labels) - len(wrong))}")
    print(f"findings about the known contradiction: {share(len(good), len(data['findings']))}")
    for title, some in (("found contradictions", good), ("other findings", alarms + other)):
        print(f"supported by the solver, {title}: {share(sum(f['proved'] for f in some), len(some))}")
    for doc in sorted(set(wrong) - hit):
        line = (REAL / "articles" / doc).read_text(encoding="utf-8").splitlines()[wrong[doc] - 1]
        print(f"  missed ({'judged fine' if doc in lost else 'not suspected'}) {doc}:{wrong[doc]} {line[:150]}")
    for f in alarms + other:
        where = ", ".join(f"{e['doc']}:{e['line']}" for e in f["evidence"])
        print(f"  other: {f['verdict']} [{f['severity']}] {f['title']} ({where})")


def score_proof(saved: bool, run: int) -> None:
    """The statements go to the solver as if the judge had let them pass."""
    llm = model(saved, run)
    for when in ("before", "after"):
        docs = load([str(REAL / when)], 1, [], lambda m: None, [], False)
        checker, res = Checker(llm), Result(docs)
        checker.by_name = {d.name: d for d in docs}
        fixes = [fix for fix in FIXES if all(side[when] for side in fix["sides"])]
        findings = []
        for fix in fixes:
            spots = [side[0] for side in places(fix, when)]
            evidence = [Evidence(doc, n, n, checker.by_name[doc].lines[n - 1].strip()) for doc, n in spots]
            findings.append(Finding(evidence, {"reader"}, "", verdict="contradiction"))
        checker.prove(findings, res)
        if res.warnings:
            raise SystemExit("\n".join(res.warnings))
        weak = sum(f.proved and f.kind == "overlap" for f in findings)
        print(f"{when}: confirmed {share(sum(f.proved for f in findings), len(fixes))}, {weak} only as an overlap")
        for fix, f in zip(fixes, findings, strict=True):
            print(
                f"  {fix['id']:18} {f.kind if f.proved else '-':10}", [e.rules for e in f.evidence] if f.proved else ""
            )
    print(f"{llm.calls} calls, {llm.cached} from cache, ${llm.cost:.2f}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    name, *options = sys.argv[1:] or [""]
    if name not in ("fetch", "before", "after", "articles", "proof"):
        raise SystemExit(__doc__)
    if name == "fetch":
        return fetch()
    if not (REAL / "articles.json").exists():
        raise SystemExit("run this first: python bench/labelled.py fetch")
    saved = "--saved" in options
    options = [x for x in options if x != "--saved"]
    run = 1
    if "--run" in options:
        at = options.index("--run")
        number = "".join(options[at + 1 : at + 2])
        if not re.fullmatch("[1-9][0-9]?", number):
            raise SystemExit("--run needs a number from 1 to 99")
        run = int(number)
        del options[at : at + 2]
    if name in ("after", "proof"):
        if options:  # ignoring them would pay for something else than what was asked
            raise SystemExit(f"{name} takes no options except --saved and --run")
        try:
            return (score_after if name == "after" else score_proof)(saved, run)
        except LLMError as e:
            raise SystemExit(f"no score: {e}") from e
    data = report(name, saved, options, run)
    if name == "articles":
        score_articles(data)
    else:
        score_before(data)
    stats = data["stats"]
    print({k: stats.get(k) for k in ("model", "second_reader", "calls", "cached_calls", "seconds", "cost_by_stage")})


if __name__ == "__main__":
    main()
