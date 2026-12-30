"""Finds statements about the same subject in different documents, without a model.

Comparing every passage of a large set with every other one costs more with the square of its size. So a large set is
read once in parts, and each part comes with the excerpts from all the other documents that are most like it.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from heapq import nlargest

from .document import Chunk, Doc, chunk

EXCERPT = 300  # characters: a statement and little else, as it can stand on a page about something else
SHARE = 2  # characters of excerpts for each character that is read in full
CONTEXT = 0.3  # how much the words of the headings and of the file name count
LOOKUPS = 1000  # per statement; keeps large sets fast by leaving out words that are everywhere
NEAREST = 40
COPY = 0.3  # share of words in common
COPY_RANK = 10  # places that every further copy of a match is moved back
MARGIN = 40  # characters that show where an excerpt comes from
WORD = re.compile(r"[^\W\d_]+(?:[_.\-][^\W\d_]+)*")
PART = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[^\W\d_A-Za-z]+")


def terms(text: str) -> set[str]:
    """Words, and the parts of names such as max_retries or maxRetries. Not numbers: documents disagree about those."""
    out = set()
    for word in WORD.findall(text):
        parts = [x.lower() for x in PART.findall(word)]
        out.update(_stem(x) for x in parts if len(x) > 2 or not x.isascii())
        if len(parts) > 1:
            out.add("_".join(parts))
    return out


def _stem(word: str) -> str:
    """Roughly, so that connection and connections, or expire and expires, are the same."""
    return re.sub(r"(ies|ing|ed|es|s|e|y)$", "", word) if word.isascii() and len(word) > 4 else word


def excerpts(doc: Doc) -> list[tuple[Chunk, str]]:
    """The whole document in small pieces, each with its headings."""
    headings = {n: (level, title) for n, level, title in doc.markup.headings(doc.lines)}
    out, path, start, size = [], [], 0, 0

    def close(end):
        if start:
            out.append((Chunk(doc, start, end, True), " > ".join(t for _, t in path)))

    for n, line in enumerate(doc.lines, 1):
        text = bool(line.strip())
        if start and (n in headings or size + len(line) > EXCERPT or (not text and size > EXCERPT / 3)):
            close(n - 1)
            start = size = 0
        if n in headings:
            level, title = headings[n]
            path = [*(p for p in path if p[0] < level), (level, title)]
        if text:
            start, size = start or n, size + len(line)
    close(len(doc.lines))
    return out


class Index:
    def __init__(self, docs: list[Doc]):
        self.chunks: list[Chunk] = []
        self.bags: list[dict[str, float]] = []
        self.texts: list[str] = []
        self.of: dict[int, list[int]] = defaultdict(list)  # excerpts by document
        for doc in docs:
            for c, heading in excerpts(doc):
                text = " ".join(x.strip() for x in doc.lines[c.start - 1 : c.end])
                bag = dict.fromkeys(terms(text), 1.0)
                for t in terms(f"{heading} {doc.name}"):
                    bag.setdefault(t, CONTEXT)
                self.of[id(doc)].append(len(self.chunks))
                self.chunks.append(c)
                self.bags.append(bag)
                self.texts.append(text)
        self.count = Counter(t for b in self.bags for t in b)
        self.weight = {t: math.log(1 + len(self.bags) / n) for t, n in self.count.items()}
        self.size = [math.sqrt(sum((self.weight[t] * v) ** 2 for t, v in b.items())) or 1.0 for b in self.bags]
        self.where: dict[str, list[int]] = defaultdict(list)
        for n, bag in enumerate(self.bags):
            for t in bag:
                self.where[t].append(n)

    def like(self, n: int, without: set[int]) -> list[tuple[int, float, int]]:
        """(rank, likeness, excerpt), the most alike first."""
        bag, rough, left = self.bags[n], defaultdict(float), LOOKUPS
        for t in sorted(bag, key=self.count.__getitem__):  # rare words first
            left -= self.count[t]
            if left < 0:
                break
            w = self.weight[t] ** 2 * bag[t]
            for m in self.where[t]:
                rough[m] += w
        found = nlargest(
            3 * NEAREST, (m for m in rough if m not in without), key=lambda m: rough[m] / self.size[m] ** 0.5
        )
        exact = []
        for m in found:
            if self.texts[m] != self.texts[n]:  # a copy does not contradict
                other = self.bags[m]
                alike = sum(self.weight[t] ** 2 * v * other[t] for t, v in bag.items() if t in other)
                exact.append((alike / self.size[m] ** 0.5 / self.size[n], m))
        # Versions of one manual repeat everything, and would leave no room for what else is said about the subject.
        out, picked = [], []
        for alike, m in nlargest(NEAREST, exact):
            words = self.bags[m].keys()
            copies = sum(len(words & x) > COPY * len(words | x) for x in picked)
            out.append((len(picked) + COPY_RANK * copies, alike, m))
            if not copies:
                picked.append(words)
        return out


def with_excerpts(docs: list[Doc], limit: int, size: Callable[[Chunk], int]) -> list[list[Chunk]]:
    """Every document once, in calls of up to `limit` characters, with what is most like it in the other calls."""
    index, own = Index(docs), limit // (1 + SHARE)
    parts: list[list[Chunk]] = [[]]
    used = 0
    for c in (c for d in docs for c in chunk(d, own)):
        if parts[-1] and used + size(c) > own:
            parts.append([])
            used = 0
        parts[-1].append(c)
        used += size(c)
    out = []
    for part in parts:
        here = [n for c in part for n in index.of[id(c.doc)] if c.start <= index.chunks[n].start <= c.end]
        inside, best = set(here), {}
        for n in here:
            for rank, alike, m in index.like(n, inside):
                best[m] = min(best.get(m, (rank, 0)), (rank, -alike))
        used = sum(map(size, part))
        room, chosen, seen = min(limit - used, 2 * SHARE * used), [], set()
        for m in sorted(best, key=best.__getitem__):  # first the nearest of every statement, then the second nearest
            need = size(index.chunks[m]) + MARGIN
            if index.texts[m] in seen:
                continue
            if need > room:
                break
            seen.add(index.texts[m])
            chosen.append(m)
            room -= need
        out.append(part + [index.chunks[m] for m in sorted(chosen)])
    return out
