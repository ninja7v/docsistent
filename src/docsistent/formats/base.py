"""What every format has to offer, and helpers that several of them share."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

Heading = tuple[int, int, str]  # line, level, title
Link = tuple[int, str, str]  # line, kind, target; the kinds are explained in Format.links


@dataclass
class Attachment:
    name: str
    media_type: str
    data: bytes
    content: Content | None = None  # of a mail, which is not in a file of its own


@dataclass
class Content:
    """A document as it is shown to the model."""

    lines: list[str]
    markup: Format  # the language of these lines
    links: list[str] = field(default_factory=list)  # for crawling
    linemap: list[int] | None = None  # source line of each line, for converted documents
    unit: str = "line"  # what the linemap counts, if the source has no lines: "page", "section", "slide" or "row"
    rows: list[tuple[str, int]] = field(default_factory=list)  # for "row", which counts these: sheet and row in it
    inline: dict[str, str] = field(default_factory=dict)  # pictures inside the document, see Doc
    attachments: list[Attachment] = field(default_factory=list)
    pictures: list[dict] | None = None  # as Format.pictures gives them, if they are known already


class Format:
    """A file format. Line numbers in the results count from 1.

    Markup languages are shown to the model as they are written, so that quotes and line numbers are exact.
    Other formats are converted to Markdown by `read`, and need none of the other methods.
    """

    suffixes: tuple[str, ...] = ()
    media_types: tuple[str, ...] = ()  # those that only this format has
    converted = False
    checks_links = False
    counts_from_main_file = False  # whether the paths of pictures do, also in the files that it includes
    picture_folders: tuple[str, ...] = ()  # other places for them, beside a folder "pages" that the document is in

    def read(self, body: bytes, charset: str | None = None) -> Content:
        """Raises ValueError if this is not a document of this format."""
        inline: dict[str, str] = {}

        def name(m):  # it can be larger than all of the text, and says nothing to a reader
            target = f"inline-image-{len(inline) + 1}"
            inline[target] = m[0]
            return target

        text = re.sub(r"data:image/[\w.+\-]+;base64,[A-Za-z0-9+/=]{100,}", name, decode(body, charset))
        return Content(split_lines(text), self, inline=inline)

    def headings(self, lines: list[str]) -> list[Heading]:
        return []

    def images(self, lines: list[str]) -> Iterable[tuple[int, str]]:
        """(line, target) of the pictures, whose content is not read."""
        return []

    def shared_folders(self, lines: list[str]) -> Iterable[str]:
        """Folders for the pictures of this document and of the files that it includes."""
        return []

    def pictures(self, body: bytes) -> list[dict] | None:
        """The pictures themselves, as `found` in worker/pictures.py describes them. None if that is not possible."""
        return None

    def links(self, lines: list[str]) -> Iterable[Link]:
        """The kind is "link", or one that is resolved in another way: see links.py."""
        return []

    def anchors(self, lines: list[str]) -> set[str] | None:
        """What a link can point to inside the document. None if that is not known."""
        return None

    def includes(self, lines: list[str]) -> Iterable[str]:
        """Files that are part of this document."""
        return []

    def plain(self, text: str) -> str:
        """Without the markup that a quote may have left out."""
        return re.sub(r"[*_`\\]|\[(?=[^\]]*\]\()|\]\([^)]*\)", "", text)


def split_lines(text: str) -> list[str]:
    """Split as editors do; str.splitlines() also splits at form feeds and the like."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return lines if lines[-1] else lines[:-1]


def decode(body: bytes, declared: str | None = None) -> str:
    """Raises ValueError for data that is not text."""
    if body.startswith((b"\xff\xfe", b"\xfe\xff")):
        return body.decode("utf-16", "replace")
    if body.startswith(b"%PDF-") or b"\0" in body:
        raise ValueError("not a text file")
    for codec in ("utf-8-sig", declared):
        try:
            return body.decode(codec or "cp1252")
        except (UnicodeDecodeError, LookupError):
            pass
    return body.decode("cp1252", "replace")


def unfenced(lines: list[str], fence_pattern: str, first: int = 0) -> Iterator[tuple[int, str]]:
    """(index, line) for every line outside code blocks."""
    fence, match = None, re.compile(fence_pattern).match
    for i in range(first, len(lines)):
        mark = match(lines[i])
        if fence:
            if mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence) and not mark[2].strip():
                fence = None
        elif mark and not (mark[1][0] == "`" and "`" in mark[2]):  # ```x``` on one line is a code span
            fence = mark[1]
        else:
            yield i, lines[i]


def prefixed_headings(prose: Iterable[tuple[int, str]], marks: str) -> list[Heading]:
    out, signs, match = [], tuple(marks), re.compile(rf"([{marks}]{{1,6}})\s+(\S.*)").match
    for i, line in prose:
        if line.startswith(signs) and (m := match(line)):
            title = m[2].rstrip()
            bare = title.rstrip(m[1][0])  # "## Title ##", but not "# C#"
            out.append((i + 1, len(m[1]), bare.rstrip() if bare[-1:].isspace() else title))
    return out


def underlined_headings(lines: list[str], prose: Iterable[tuple[int, str]], underline: str) -> list[Heading]:
    """Titles with a line below, and perhaps above. The levels follow the order of first use."""
    out = []
    order: list[tuple[str, bool]] = []
    drawn = re.compile(underline).fullmatch
    for i, line in prose:
        if not i or line[:1].isalnum() or not drawn(line):
            continue
        title, above = lines[i - 1].strip(), lines[i - 2].strip() if i > 1 else ""
        if not title or title.startswith(("|", "-", "*", ">")):
            continue
        if len(line.strip()) >= len(title) and above in ("", line.strip()):
            style = (line[0], bool(above))
            if style not in order:
                order.append(style)
            out.append((i, order.index(style) + 1, title))
    return out
