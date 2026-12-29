"""PDF, converted to Markdown page by page. The text is taken as it is stored: nothing is recognised in pictures."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

from .base import Content, Format, split_lines
from .markdown import MARKDOWN

SCANNED = "![](scanned-page)"
WORKER = Path(__file__).with_name("pdf_worker.py")
TIMEOUT = 300  # seconds; 600 pages take about 10


class Pdf(Format):
    suffixes = (".pdf",)
    media_types = ("application/pdf", "application/x-pdf")
    converted = True

    def read(self, body, charset=None):
        start = body[:1024].find(b"%PDF-")
        if start < 0:  # the library would try to convert it from another format
            raise ValueError("not a PDF file")
        pages = _parse(body[start:])
        if not any(re.search(r"[^\W_]", page["text"]) for page in pages):
            raise ValueError("it has no text; a scanned document needs text recognition (OCR) first")
        texts = _without_running_lines([_lines(page) for page in pages], [page["number"] for page in pages])
        return Content(
            [x for text in texts for x in text],
            MARKDOWN,
            linemap=[page["number"] for page, text in zip(pages, texts, strict=True) for _ in text],
            unit="page",
        )


def _parse(body: bytes) -> list[dict]:
    """In a process of its own, since a damaged or hostile file can crash the library or keep it busy."""
    try:
        # -P: a module in the current folder, which may come with the documents, must not be loaded.
        run = subprocess.run([sys.executable, "-P", str(WORKER)], input=body, capture_output=True, timeout=TIMEOUT)
        answer = json.loads(run.stdout)
    except subprocess.TimeoutExpired as e:
        raise ValueError(f"reading the PDF took more than {TIMEOUT} seconds") from e
    except ValueError as e:
        why = run.stderr.decode("utf-8", "replace").strip().split("\n")[0]
        raise ValueError(f"the PDF reader crashed: {why or f'exit code {run.returncode}'}") from e
    if "error" in answer:
        raise ValueError(answer["error"])
    return answer["pages"]


def _lines(page: dict) -> list[str]:
    lines, fenced = [], False
    for x in split_lines(page["markdown"].strip()):
        fenced ^= x.startswith("```")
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
