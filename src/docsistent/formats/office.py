"""Office documents, converted to Markdown. They have no lines, and pages only once they are laid out, so places are
sections: the number of the last heading, or 0 before the first."""

from __future__ import annotations

import re
from itertools import pairwise

from .base import Content, Format, split_lines
from .isolated import convert
from .markdown import MARKDOWN


class Office(Format):
    converted = True

    def __init__(self, kind: str, media_type: str):
        self.kind = kind
        self.suffixes = (f".{kind}",)
        self.media_types = (media_type,)

    def read(self, body, charset=None):
        answer = convert(self.kind, body)
        if not answer["images"] and not re.search(r"[^\W_]", answer["markdown"]):
            raise ValueError("it has no text")  # empty, or damaged
        text = split_lines(answer["markdown"])
        starts = [0, *(n - 1 for n, *_ in MARKDOWN.headings(text)), len(text)]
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
        return Content(lines, MARKDOWN, linemap=linemap, unit="section")


DOCX = Office("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
ODT = Office("odt", "application/vnd.oasis.opendocument.text")
