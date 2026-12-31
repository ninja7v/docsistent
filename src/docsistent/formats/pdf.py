"""PDF, converted to Markdown page by page. The text is taken as it is stored: nothing is recognised in pictures."""

from __future__ import annotations

import re
from collections import Counter

from .base import Content, Format, split_lines
from .isolated import convert
from .markdown import MARKDOWN

SCANNED = "![](scanned-page)"


class Pdf(Format):
    suffixes = (".pdf",)
    media_types = ("application/pdf", "application/x-pdf")
    converted = True

    def read(self, body, charset=None):
        start = body[:1024].find(b"%PDF-")
        if start < 0:  # the library would try to convert it from another format
            raise ValueError("not a PDF file")
        pages = convert("pdf", body[start:])["pages"]
        if not any(re.search(r"[^\W_]", page["text"]) for page in pages):
            raise ValueError("it has no text; a scanned document needs text recognition (OCR) first")
        texts = _without_running_lines([_lines(page) for page in pages], [page["number"] for page in pages])
        return Content(
            [x for text in texts for x in text],
            MARKDOWN,
            linemap=[page["number"] for page, text in zip(pages, texts, strict=True) for _ in text],
            unit="page",
        )

    def pictures(self, body):
        return convert("pdf-pictures", body[max(body[:1024].find(b"%PDF-"), 0) :])["pictures"]


# The dots between a title and its page in a table of contents. They were 6% of a manual, and are paid for like text.
LEADERS = re.compile(r"\s?(?:\.\s?){5,}")


def _lines(page: dict) -> list[str]:
    lines, fenced = [], False
    for x in split_lines(page["markdown"].strip()):
        fenced ^= x.startswith("```")
        x = LEADERS.sub(" … ", x)
        if fenced or not re.fullmatch(r"-{3,}", x):  # a rule stands for a gap in the layout
            lines.append(x)
    if page["scanned"]:  # it may still have a stamp or a page number as text
        lines.append(SCANNED)
    return [*lines, ""]


def _without_running_lines(texts: list[list[str]], numbers: list[int]) -> list[list[str]]:
    """Leave out headers and footers, which would cut the sentences that go on on the next page.

    Only a line that is the same on three pages or more, apart from the page number, and never the first of them.
    """
    edges = []  # (page, line, what is the same)
    for p, (text, number) in enumerate(zip(texts, numbers, strict=True)):
        filled = [i for i, x in enumerate(text) if x.strip()]
        for at in (0, -1) if len(filled) > 1 else ():
            line = text[filled[at]]
            if line[0] not in "#|`!":  # headings, tables, code and pictures are content
                # Page numbers may start anywhere, but then go up with the pages.
                same = re.sub(r"^\d{1,6}\b|\b\d{1,6}$", lambda m, n=number: f"<{int(m[0]) - n}>", line)
                edges.append((p, filled[at], (at, same)))
    count, seen, drop = Counter(same for *_, same in edges), set(), set()
    for p, i, same in edges:
        if count[same] >= 3 and same in seen:
            drop.add((p, i))
        seen.add(same)
    return [[x for i, x in enumerate(text) if (p, i) not in drop] for p, text in enumerate(texts)]


PDF = Pdf()
