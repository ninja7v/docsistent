"""Checking with small models: less to read at once, and every suspicion is checked again on its own.

Small models overlook contradictions in a long text, or see them everywhere if asked for them. But they can often tell
whether two statements next to each other can both be true. So code finds statements about the same thing, and the
model compares them; and what it suspects while reading has to pass the same question, without the suspicion.
bench/parts.py measures what this brings. Better models find more in the usual way, which shows them everything at once.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterator
from heapq import nsmallest
from itertools import accumulate, combinations, takewhile
from typing import NamedTuple

from . import prompts as P
from .document import Doc
from .errors import LLMError, NoOdds
from .related import terms

NEAREST = 2  # other statements that each one is compared with
LOOKUPS = 2000  # per statement; leaves out words that are everywhere, to stay fast in large sets
TOGETHER = 6  # pairs in one call
SHARE = 0.25  # pairs per statement that are asked about in words, if the model can rank them first
MOST = 6  # statements of one suspicion that are compared with each other
WRAPPED, WIDEST = 40, 120  # characters in the lines of texts that are cut to one width
NUMBER = re.compile(r"\d[\d.,:]*")
WORD = re.compile(r"[^\W_]+")
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+")  # written without spaces, or with few
SENTENCE = re.compile(
    r"""(?<=[.!?])\s+(?=[^\W\d_a-z]|["'(\u00ab\u201c\u201e\u00bf\u00a1])|(?<=[\u3002\uff01\uff1f])\s*"""
)
FENCE = re.compile(r"\s*(```|~~~)")
BLOCK = re.compile(r"\s*([-*+\u2022]\s|\d+[.)]\s|[#|>=<:]|--|\.\. |$)")  # a list, table, title and so on, or nothing


class Statement(NamedTuple):
    doc: str
    line: int
    end: int
    text: str


class Suspicion(NamedTuple):
    a: Statement
    b: Statement
    why: str


def statements(docs: list[Doc]) -> list[Statement]:
    """Every sentence, or line of a list or table. Without titles and other scraps."""
    return [
        s
        for d in docs
        for s in sentences(d)
        if len(WORD.findall(s.text)) > 3 or (not s.text.isascii() and len("".join(CJK.findall(s.text))) > 5)
    ]


def sentences(doc: Doc) -> list[Statement]:
    """Everything in the text, also sentences that go on in the next line."""
    out = []
    for start, lines in _paragraphs(doc.lines):
        ends = list(accumulate(len(x) + 1 for x in lines))
        text, at = " ".join(lines), 0
        for s in SENTENCE.split(text):
            at = text.index(s, at)
            first, last = bisect_right(ends, at), bisect_right(ends, at + max(len(s.rstrip()) - 1, 0))
            out.append(Statement(doc.name, start + first, start + last, s.strip()))
            at += len(s)
    return out


def _paragraphs(lines: list[str]) -> Iterator[tuple[int, list[str]]]:
    """Lines that belong together, with the number of the first. Most are alone: only cut sentences are joined."""
    start, some, code, width, empty = 1, [], False, 0, True  # whether the line before is
    for n, line in enumerate(lines, 1):
        fence = bool(FENCE.match(line))
        if empty:  # the longest line up to the next empty one
            width = max(map(len, takewhile(str.strip, lines[n - 1 :])), default=0)
        if some and (code or fence or BLOCK.match(line) or not _cut(some[-1].strip(), line.strip(), width)):
            yield start, some
            some = []
        if not some:
            start = n
        some.append(line.strip() if some else line)
        code ^= fence
        empty = not line.strip()
    if some:
        yield start, some


def _cut(line: str, after: str, width: int) -> bool:
    """Whether a sentence goes on after this line. Lists without bullets look alike, but their lines had more room."""
    if not line or not after or line[-1] in ".!?:;|\u3002\uff01\uff1f" or line[0] in "#|":
        return False
    full = len(line) + 1 + len(after.split()[0]) >= width - 2  # the next word had no room
    return after[0].islower() or (full and WRAPPED <= width <= WIDEST)


def _words(text: str) -> set[str]:
    found = terms(text).union(NUMBER.findall(text))
    if not text.isascii():
        found |= {x[n : n + 2] for x in CJK.findall(text) for n in range(len(x) - 1)}
    return found


def pairs(said: list[Statement], nearest: int = NEAREST) -> list[tuple[int, int]]:
    """Places in `said` of statements about the same thing, the most alike first. Of copies only the first is used."""
    places = list({s.text: n for n, s in reversed(list(enumerate(said)))}.values())[::-1]
    bags = [_words(said[n].text) for n in places]
    count = Counter(t for bag in bags for t in bag)
    weight = {t: math.log(1 + len(bags) / n) ** 2 for t, n in count.items()}
    size = [math.sqrt(math.fsum(weight[t] for t in bag)) or 1.0 for bag in bags]
    where = defaultdict(list)
    for n, bag in enumerate(bags):
        for t in bag:
            where[t].append(n)
    found: dict[tuple[int, int], float] = {}
    for a, bag in enumerate(bags):
        alike, left = defaultdict(float), LOOKUPS
        for t in sorted(bag, key=lambda t: (count[t], t)):  # rare words first
            left -= count[t]
            if left < 0:
                break
            w = weight[t]
            for b in where[t]:
                alike[b] += w
        alike.pop(a, None)
        for _, b in nsmallest(nearest, [(-x / size[b], b) for b, x in alike.items()]):
            x, y = sorted((places[a], places[b]))
            found[x, y] = alike[b] / size[a] / size[b]
    return sorted(found, key=lambda p: (-found[p], p))


def suspicious(llm, docs: list[Doc], run=map) -> list[Suspicion]:
    """`run` is like map, and can work on several items at the same time."""
    said = statements(docs)
    todo = pairs(said)

    def rate(p: tuple[int, int]) -> float:
        return llm.odds(P.SCREEN, P.SCREEN_ASK.format(a=said[p[0]].text, b=said[p[1]].text))

    def rated(p: tuple[int, int]) -> tuple[float, tuple[int, int]]:
        try:
            return rate(p), p
        except NoOdds:
            return 0.0, p  # as likely as not, which is more than most pairs get

    if todo and llm.gives_odds and _works(rate, todo[0]):
        ranked = sorted(run(rated, todo), key=lambda x: -x[0])  # one that failed is left out, and reported
        todo = [p for _, p in ranked[: math.ceil(SHARE * len(said))]]

    def ask(some: list[tuple[int, int]]) -> list[Suspicion]:
        found = compare(llm, [(said[a].text, said[b].text) for a, b in some])
        return [Suspicion(*(said[x] for x in some[n]), why) for n, why in found]

    parts = [todo[k : k + TOGETHER] for k in range(0, len(todo), TOGETHER)]
    return [s for found in run(ask, parts) for s in found]


def _works(rate, pair: tuple[int, int]) -> bool:
    """Whether this model says yes or no, and its server how likely. Otherwise all pairs are asked about in words."""
    try:
        rate(pair)
    except NoOdds:
        return False
    except LLMError:
        pass  # something else, which is reported when it happens again
    return True


def compare(llm, some: list[tuple[str, str]]) -> list[tuple[int, str]]:
    """Which of these pairs conflict, by their place, and what differs."""
    text = "\n\n".join(f"Pair {n}\nA: {a}\nB: {b}" for n, (a, b) in enumerate(some, 1))
    return [
        (x["pair"] - 1, x["difference"])
        for x in llm.ask(P.PAIRS, text, P.PAIRS_SCHEMA, "low", "pairs")["pairs"]
        if x["same_subject"] and not x["both_can_be_true"] and 1 <= x["pair"] <= len(some)
    ]


def holds(llm, texts: list[str]) -> bool:
    """Whether the statements of a suspicion still conflict for a model that is not told about the suspicion."""
    texts = list(dict.fromkeys(texts))
    some = list(combinations(texts[:MOST], 2))
    if any(compare(llm, some[k : k + TOGETHER]) for k in range(0, len(some), TOGETHER)):
        return True
    if len(texts) < 3:
        return False
    # Each two of them can be true, but maybe not all: A before B, B before C, C before A.
    text = "\n".join(f"{n}. {x}" for n, x in enumerate(texts, 1))
    return not llm.ask(P.ALL, text, P.ALL_SCHEMA, "low", "pairs")["all_can_be_true"]
