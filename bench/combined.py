"""Contradictions that only show when several statements are combined: the model alone, and the same model with Z3.

usage: python bench/combined.py --backend B --model M [--words test] [--sizes N ...] [--each N] [--thinking]

Every text is a list of statements about a made-up system. In half of the texts, 2, 4 or 6 statements are impossible
together. The others are their twins, where one statement is changed so that everything can be true. So whoever always
sees a contradiction, or never does, is right in half of the cases.

alone     the model gets the statements, may reason in writing, and says whether they can all be true
thinking  the same with the model's own thinking switched on (only with --thinking, as it is slow)
solver    the model only translates each statement to logic, with docsistent's prompt, and Z3 decides
forms     the model only says which simple form each statement has, code writes the logic, and Z3 decides (forms.py)

The texts are generated, and made to be what a solver is good at. They show what it adds in such cases, and not how
often real documents have them: see parts.py for contradictions in real texts.
"""

import argparse
import json
import random
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise
from pathlib import Path

from forms import FORMS, FORMS_SCHEMA, theory

from docsistent import chat
from docsistent import prompts as P
from docsistent.llm import BOOL, INT, LLM, STR, LLMError, arr, obj
from docsistent.pipeline import build

WORK = Path(__file__).parent / "work" / "combined"
SIZES = (2, 4, 6)
NOISE = 6  # statements that have nothing to do with it
NAMES = "gateway scheduler indexer mailer archive monitor billing search cache importer exporter notifier".split()  # noqa: SIM905
MORE = "router balancer resolver compiler renderer sampler tracker crawler parser watcher sender reader".split()  # noqa: SIM905

ASK = (
    "You check whether the statements about a system can all be true at the same time. First reason step by step, in "
    "under 150 words. Then say whether all of them can be true together. If not, list the numbers of the statements "
    "that together are impossible."
)
ASK_SCHEMA = obj(reasoning=STR, all_can_be_true=BOOL, impossible_together=arr(INT))


# Two ways to say everything. The prompts were only tried out with the first.
ORDER = {
    "trial": ["The {} starts before the {}.", "The {} has to be running before the {} starts.",
              "Start the {} first, and only then the {}."],
    "test": ["Wait for the {} to be up, then launch the {}.", "The {} comes up earlier than the {}.",
             "Once the {} has started, the {} can start."],
}  # fmt: skip
USES = {
    "trial": ["The {} uses exactly {} GB of memory.", "{1} GB of memory are reserved for the {0}."],
    "test": ["The {} has a fixed memory size of {} GB.", "The memory of the {} is set to {} GB."],
}
LIMIT = {
    "trial": [
        "The {} never uses more than {} GB of memory.",
        "Together, the {} and the {} use at most {} GB of memory.",
    ],
    "test": [
        "The memory of the {} is limited to {} GB.",
        "No more than {2} GB of memory are available for the {0} and the {1} combined.",
    ],
}
NEEDS = {
    "trial": ["If the {} is enabled, the {} is enabled too.", "The {} cannot be enabled without the {} being enabled."],
    "test": ["The {} only works with the {} switched on.", "Switching on the {} also switches on the {}."],
}
STATE = {"trial": ["enabled", "disabled"], "test": ["switched on", "switched off"]}


def named(r: random.Random, size: int) -> list[str]:
    return r.sample(NAMES if size <= len(NAMES) else NAMES + MORE, size)


def order(r: random.Random, size: int, bad: bool, words: str) -> list[str]:
    """a before b before c ... and the last one before the first."""
    names = named(r, size)
    steps = [r.choice(ORDER[words]).format(a, b) for a, b in pairwise(names)]
    last, first = (names[-1], names[0]) if bad else (names[0], names[-1])
    return [*steps, ORDER[words][0 if words == "trial" else 1].format(last, first)]


def total(r: random.Random, size: int, bad: bool, words: str) -> list[str]:
    """Parts that need more than there is."""
    names, parts = named(r, size - 1), [r.randint(2, 9) for _ in range(size - 1)]
    need = sum(parts)
    spare = r.randint(0, 1)
    limit = need - 1 - spare if bad else need + spare
    if size == 2:
        return [USES[words][0].format(names[0], need), LIMIT[words][0].format(names[0], limit)]
    together = LIMIT[words][1].format(", the ".join(names[:-1]), names[-1], limit)
    return [*(r.choice(USES[words]).format(n, p) for n, p in zip(names, parts, strict=True)), together]


def chain(r: random.Random, size: int, bad: bool, words: str) -> list[str]:
    """If a then b, if b then c ... a holds, and the last one does not."""
    names, (on, off) = named(r, size - 1), STATE[words]
    steps = [r.choice(NEEDS[words]).format(a, b) for a, b in pairwise(names)]
    return [f"The {names[0]} is {on}.", *steps, f"The {names[-1]} is {off if bad else on}."]


KINDS = {"order": order, "total": total, "chain": chain}


def noise(r: random.Random) -> list[str]:
    say = [
        "The {} writes its log to a file of its own.", "The {} was rewritten in 20{n}.",
        "The {} listens on port 8{n}0.", "The {} keeps backups for {n} days.", "The {} has {n} configuration options.",
        "The {} is maintained by the platform team.", "The {} sends a report every {n} hours.",
        "The documentation of the {} has {n} pages.",
    ]  # fmt: skip
    return [s.format(r.choice(NAMES), n=r.randint(11, 29)) for s in r.sample(say, NOISE)]


def cases(each: int, words: str = "trial", sizes: tuple[int, ...] = SIZES) -> list[dict]:
    out = []
    for kind, make in KINDS.items():
        for size in sizes:
            for n in range(each):
                for bad in (True, False):
                    r = random.Random(f"{kind} {size} {n}")  # the same for both twins
                    lines = [(s, True) for s in make(r, size, bad, words)]
                    r = random.Random(f"{kind} {size} {n} rest")
                    lines += [(s, False) for s in noise(r)]
                    r.shuffle(lines)
                    out.append({"kind": kind, "size": size, "bad": bad, "lines": [s for s, _ in lines],
                                "core": [k for k, (_, c) in enumerate(lines, 1) if c]})  # fmt: skip
    return out


def alone(llm, case: dict, effort: str) -> bool | None:
    text = "\n".join(f"{n}. {s}" for n, s in enumerate(case["lines"], 1))
    return not llm.ask(ASK, text, ASK_SCHEMA, effort, "alone")["all_can_be_true"]


def forms(llm, case: dict) -> bool:
    said = [{"statement": n, **llm.ask(FORMS, s, FORMS_SCHEMA, "low", "forms")} for n, s in enumerate(case["lines"], 1)]
    case["forms"] = said
    found = [c for c in theory(said).conflicts() if len(c.claims) > 1]
    case["exact forms"] = any({int(x) for x in c.claims} == set(case["core"]) for c in found)
    return bool(found)


def solver(llm, case: dict) -> bool | None:
    """None if the translation cannot be used."""
    text = "\n\n".join(f'Claim {n}\nQuote: "{s}"' for n, s in enumerate(case["lines"], 1))
    theory, problems = build(
        llm.ask(P.FORMALISE, text, P.FORMALISE_SCHEMA, "low", "translate"), {str(n) for n in range(1, 99)}
    )
    if theory is None:
        return None
    found = [c for c in theory.conflicts() if len(c.claims) > 1]
    case["exact"] = any({int(x) for x in c.claims} == set(case["core"]) for c in found)
    return True if found else None if problems else False


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--backend", default="ollama")
    p.add_argument("--model")
    p.add_argument("--words", choices=("trial", "test"), default="trial")
    p.add_argument("--sizes", type=int, nargs="+", default=SIZES, help="impossible together, up to 24")
    p.add_argument("--no-forms", action="store_true", help="it takes one call for each statement")
    p.add_argument("--each", type=int, default=4)
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--max-calls", type=int)
    p.add_argument("--thinking", action="store_true")
    a = p.parse_args()
    if a.backend == "ollama":
        chat.LONGEST_ANSWER = 4000
    llm = LLM(a.backend, a.model, WORK / "answers", max_calls=a.max_calls)
    todo = cases(a.each, a.words, a.sizes)
    ways = {
        "alone": lambda c: alone(llm, c, "low"),
        "solver": lambda c: solver(llm, c),
        "forms": lambda c: forms(llm, c),
    }
    if a.no_forms:
        del ways["forms"]
    if a.thinking:
        ways["thinking"] = lambda c: alone(llm, c, "medium")
    right, seconds, failed = defaultdict(Counter), Counter(), []

    def one(case):
        out = {}
        for way, fn in ways.items():
            start = time.monotonic()
            try:
                out[way] = fn(case)
            except LLMError as e:
                out[way] = None
                failed.append(f"{way}: {str(e)[:120]}")
            seconds[way] += time.monotonic() - start
        return case, out

    with ThreadPoolExecutor(a.workers) as pool:
        for n, (case, out) in enumerate(pool.map(one, todo), 1):
            print(f"{n}/{len(todo)} {case['kind']} {case['size']} {'bad' if case['bad'] else 'good'}", out, flush=True)
            for way, said in out.items():
                for key in ("all", case["kind"], f"{case['size']} statements"):
                    right[way][key, "bad" if case["bad"] else "good"] += said is case["bad"]
                    right[way][key, "n"] += 0.5
                right[way]["unusable"] += said is None
            right["solver"]["exact"] += bool(case["bad"] and case.get("exact"))
            right["forms"]["exact"] += bool(case["bad"] and case.get("exact forms"))
    print(f"\n{a.backend} {a.model or ''}: impossible ones noticed, possible ones left alone")
    for key in ("all", *KINDS, *(f"{s} statements" for s in a.sizes)):
        print(f"{key:14}", *(
            f"{way} {c[key, 'bad']}/{c[key, 'n']:.0f} {c[key, 'good']}/{c[key, 'n']:.0f}   "
            for way, c in right.items() if way in ways
        ))  # fmt: skip
    print("no usable answer:", {way: c["unusable"] for way, c in right.items()},
          "; exactly the right ones:", {w: right[w]["exact"] for w in ways if w in ("solver", "forms")})  # fmt: skip
    print("seconds per text:", {w: round(s / len(todo), 1) for w, s in seconds.items()})
    print(*sorted(set(failed))[:5], sep="\n")
    (WORK / "last.json").write_text(json.dumps(todo, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
