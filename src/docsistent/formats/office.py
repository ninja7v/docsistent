"""Office documents, converted to Markdown. They have no lines, and pages only once they are laid out, so places are
sections: the number of the last heading, or 0 before the first. In presentations they are slides."""

from __future__ import annotations

import re
from itertools import pairwise

from .base import Content, Format, split_lines
from .isolated import convert
from .markdown import MARKDOWN


class Office(Format):
    converted = True

    def __init__(self, kind: str, media_type: str, unit: str = "section"):
        self.kind = kind
        self.unit = unit
        self.suffixes = (f".{kind}",)
        self.media_types = (media_type,)

    def read(self, body, charset=None):
        answer = convert(self.kind, body)
        text = split_lines(answer["markdown"])
        headings = MARKDOWN.headings(text)
        if self.unit == "slide":  # each starts with a heading of its own, above its title
            headings = [x for x in headings if x[1] == 1]
        own = {n - 1 for n, *_ in headings} if self.unit == "slide" else ()
        if not answer["images"] and not any(re.search(r"[^\W_]", x) for i, x in enumerate(text) if i not in own):
            raise ValueError("it has no text")  # empty, or damaged
        starts = [0, *(n - 1 for n, *_ in headings), len(text)]
        last = len(starts) - 2
        lines, linemap = [], []
        for section, (start, end) in enumerate(pairwise(starts)):
            part = text[start:end]
            pictures = [
                f"![]({re.sub(r'[^\w.-]', '_', name)})"
                for before, name in answer["images"]
                if min(before, last) == section
            ]
            if pictures:
                part += ["", *pictures, ""]
            lines += part
            linemap += [section] * len(part)
        return Content(lines, MARKDOWN, linemap=linemap, unit=self.unit)

    def pictures(self, body):
        return convert(f"{self.kind}-pictures", body)["pictures"] if self.kind in ("docx", "pptx") else None


DOCX = Office("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
ODT = Office("odt", "application/vnd.oasis.opendocument.text")
PPTX = Office("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation", "slide")
ODP = Office("odp", "application/vnd.oasis.opendocument.presentation", "slide")
