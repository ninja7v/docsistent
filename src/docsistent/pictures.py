"""Pictures as part of the documents: what a model reads in them is put at their place and checked like text."""

from __future__ import annotations

import base64
import hashlib
import re
import struct
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from textwrap import shorten

from . import linked
from . import prompts as P
from .document import Doc, locate
from .formats import HTML, Format, format_of
from .load import AT_ONCE

SMALLEST = 48  # pixels; an icon
SMALLEST_AREA = 10_000
LARGEST = 8000  # pixels a side: what Claude accepts
LOGO_AREA = 0.1  # of the page; a figure that is larger is not a logo, even if others look like it
LOGO_PIXELS = 150_000  # the same for pictures whose size on the page is not known
LOGO = 3  # the same picture in so many places says nothing about any of them


@dataclass
class Picture:
    doc: str
    part: int  # the page, slide or section, as Doc.source_line counts them
    name: str
    data: bytes
    box: tuple[float, ...] | None = None  # left, top, right and bottom, as parts of the page
    caption: str = ""
    around: list[str] = field(default_factory=list)
    alt: str = ""
    media: str = ""
    why_not: str = ""  # why its content is not checked
    statements: list[str] = field(default_factory=list)
    same: str = ""  # see `identity`
    visible: list[float] | None = None  # the part of the image that the document shows, as in `box`
    certain: bool = False  # the statements come from the file, not from looking at the picture
    line: int = 0  # of the document, if it is known where the picture belongs

    @property
    def identity(self) -> str:
        """Recognises the picture on other pages, on other computers and after changes to the rest of the document."""
        return (self.same or (self.key if self.data else hashlib.sha256(repr(self.statements).encode()).hexdigest()))[
            :16
        ]

    @property
    def key(self) -> str:
        """Two parts of one image are two pictures."""
        return hashlib.sha256(self.data + (repr(self.visible).encode() if self.visible else b"")).hexdigest()

    @property
    def label(self) -> str:
        return shorten(self.caption or self.alt or self.name, 80)

    @property
    def where(self) -> str:
        """Its place on the page, in words."""
        if not self.box:
            return ""
        x, y = (self.box[0] + self.box[2]) / 2, (self.box[1] + self.box[3]) / 2
        high = "top" if y < 0.35 else "bottom" if y > 0.65 else "middle"
        side = "left" if x < 0.35 else "right" if x > 0.65 else ""
        return f"{high} {side}".strip()


def _convertible(doc: Doc) -> Format | None:
    """Its format, if that can give pictures. Others, such as HTML, only name them."""
    kind = format_of(doc.path.name if doc.path else doc.name) if doc.path or doc.data else None
    return kind if kind and kind.converted and kind is not HTML else None


def _given(doc: Doc) -> list[dict] | str | None:
    """Its pictures, or why they cannot be read. None if it has no way to give them."""
    if doc.pictures is not None or not (kind := _convertible(doc)):
        return doc.pictures
    try:
        return kind.pictures(doc.data or doc.path.read_bytes())
    except (OSError, ValueError) as e:
        return f"cannot be read: {e}"


def find(docs: Iterable[Doc], most: int = 50) -> tuple[list[Picture], list[str]]:
    """The pictures of the documents that can give them, and the names of these documents. Nothing is sent, but those of
    web pages are downloaded, within limits that follow from how many may be read (`most`)."""
    docs = list(docs)
    able, texts = [], []
    out: list[Picture] = []
    with ThreadPoolExecutor(AT_ONCE) as pool:  # most formats are converted in a process of their own
        answers = list(pool.map(_given, docs))  # in here, so that Ctrl+C leaves out those that wait
    for doc, given in zip(docs, answers, strict=True):
        if given is None and not _convertible(doc) and doc.unit == "line":  # not an Office file from the web
            texts.append(doc)
        if isinstance(given, str):
            out.append(Picture(doc.name, doc.source_line(1), "all pictures", b"", why_not=given))
            continue
        if given is None:
            continue
        able.append(doc.name)
        seen = set()
        data = {x: base64.b64decode(x) for x in {x["data"] for x in given}}
        for x in given:
            x = x | {"doc": doc.name, "data": data[x["data"]], "certain": bool(x.get("statements"))}
            p = Picture(**x)
            same = (p.part, p.identity, p.key, p.caption)
            if same not in seen:  # Office can store a picture twice, for older versions
                seen.add(same)
                out.append(p)
    out += [Picture(**x) for x in linked.pictures(texts, max(1, most))]
    able += [x for x in dict.fromkeys(p.doc for p in out if p.line) if x not in able]
    places = Counter(same for same, _, _ in {(p.identity, p.doc, p.part) for p in out})
    once = set()
    for p in out:
        if not p.certain:
            p.media, size = kind_of(p.data)
            p.why_not = p.why_not or useless(p, size, places[p.identity])
        elif p.line and places[p.identity] >= LOGO:  # its texts would be paid for as often
            if p.identity in once:
                p.statements, p.why_not = [], f"repeated in {places[p.identity]} places and compared once"
            once.add(p.identity)
    return out, able


def useless(p: Picture, size: tuple[int, int], places: int) -> str:
    if not p.media:
        if p.data[:4] == b"\xd7\xcd\xc6\x9a" or p.data[40:44] == b" EMF":
            return "a Windows drawing (EMF or WMF), which models cannot read; as PNG it could be"
        return "a format that models cannot read"
    if size[0] and (min(size) < SMALLEST or size[0] * size[1] < SMALLEST_AREA):
        return "too small to say much"
    large = p.box and (p.box[2] - p.box[0]) * (p.box[3] - p.box[1]) > LOGO_AREA
    large = large or (p.line and size[0] * size[1] > LOGO_PIXELS)
    if places >= LOGO and not p.caption and not large:
        return f"repeated in {places} places, like a logo"
    if max(size) > LARGEST or len(p.data) > linked.MOST_BYTES:
        return "too large to send"
    return ""


def kind_of(data: bytes) -> tuple[str, tuple[int, int]]:
    """The media type and the size in pixels, (0, 0) if unknown. Empty if models do not accept it."""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        return "image/png", struct.unpack(">II", data[16:24])
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        return "image/gif", struct.unpack("<HH", data[6:10])
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", (0, 0)
    if data.startswith(b"\xff\xd8\xff"):
        at = 2
        while at + 9 < len(data) and data[at] == 0xFF:
            if 0xC0 <= data[at + 1] <= 0xCF and data[at + 1] not in (0xC4, 0xC8, 0xCC):
                high, wide = struct.unpack(">HH", data[at + 5 : at + 9])
                return "image/jpeg", (wide, high)
            at += 2 + struct.unpack(">H", data[at + 2 : at + 4])[0]
        return "image/jpeg", (0, 0)
    return "", (0, 0)


def distinct(pictures: list[Picture]) -> list[Picture]:
    """One of each that has to be sent. The one with a caption tells more."""
    out: dict[str, Picture] = {}
    for p in sorted(pictures, key=lambda p: not p.caption):
        if not p.why_not and not p.certain:
            out.setdefault(p.key, p)
    return list(out.values())


def _shown(p: Picture) -> str:
    """What the models have to be told about an image that is cropped in the document."""
    if not p.visible:
        return ""
    a, b, c, d = (round(100 * x) for x in p.visible)
    return (
        f"The document shows only a part of this image: from {a}% to {c}% of its width, counted from the left, "
        f"and from {b}% to {d}% of its height, counted from the top. Ignore everything outside of that part.\n"
    )


def left_out(pictures: list[Picture]) -> list[tuple[str, int, str]]:
    """(document, page, name and reason) of those that are not checked. Icons and logos are put together."""
    groups: dict[tuple, list[Picture]] = {}
    for n, p in enumerate(pictures):
        if p.why_not:
            minor = p.why_not.startswith(("too small", "repeated", "not downloaded"))
            groups.setdefault((p.doc, p.why_not) if minor else (p.doc, n), []).append(p)
    return [
        (g[0].doc, g[0].part, f"{g[0].label}{f' and {len(g) - 1} more' if len(g) > 1 else ''} ({g[0].why_not})")
        for g in groups.values()
    ]


def read(llm, p: Picture) -> tuple[list[str], str]:
    """What it states, and otherwise why there is nothing to compare."""
    about = [f"Caption: {p.caption}"] if p.caption else []
    about += [f"Description: {p.alt}"] if p.alt else []
    about += ["Text around it:", *p.around] if p.around else []
    a = llm.ask(
        P.PICTURE, _shown(p) + ("\n".join(about) or "(no text)"), P.PICTURE_SCHEMA, "low", "pictures", images=[p.data]
    )
    statements = [" ".join(x.split()) for x in a["statements"] if x.strip()]
    if not a["readable"]:
        return statements, "the model could read only a part of it" if statements else "the model could not read it"
    return statements, "" if statements else "the model saw nothing in it that could be compared"


def placed(doc: Doc, pictures: list[Picture]) -> tuple[Doc, dict[int, Picture]]:
    """The document with the statements of its pictures as lines, and which line comes from which picture."""
    spots: dict[int, list[Picture]] = {}
    for p in pictures:
        if p.statements:
            spots.setdefault(_spot(doc, p), []).append(p)
    lines, source, origin = [], [], {}
    for n in range(len(doc.lines) + 1):
        if n:
            lines.append(doc.lines[n - 1])
            source.append(doc.source_line(n))
        for p in spots.get(n, []):
            lines.append("")
            for x in p.statements:
                lines.append(f'[In the picture "{re.sub(r"[][]", "", p.label)}"] {x}')
                origin[len(lines)] = p
            lines.append("")
            source += [p.part] * (len(p.statements) + 2)
    return replace(doc, lines=lines, linemap=source), origin


def _spot(doc: Doc, p: Picture) -> int:
    """The line after which it belongs: its caption, the text before it, or the end of its page."""
    if p.line:
        return p.line
    own = [n for n in range(1, len(doc.lines) + 1) if doc.source_line(n) == p.part]
    if not own:
        return len(doc.lines)
    for text in (p.caption, *reversed(p.around)):
        at = locate(doc, text, own[0]) if text else None
        if at and own[0] <= at[0] and at[1] <= own[-1]:
            return at[1]
    return own[-1]


def look_again(llm, p: Picture, statements: list[str], own: set[int], texts: set[int], model: str | None) -> str:
    """Whether the picture really shows its `own` statements, and not those of the `texts`. What is in neither comes
    from another picture. The question does not tell which is which."""
    text = _shown(p) + "\n".join(f"{n}. {x}" for n, x in enumerate(statements, 1))
    more = {"model": model} if model else {}
    a = llm.ask(P.LOOK, text, P.LOOK_SCHEMA, "low", "pictures", images=[p.data], **more)
    said = {x["statement"]: x["picture"] for x in a["answers"]}
    if any(said.get(n) == "contradicts" for n in own):
        return "misread"
    if any(said.get(n) != "shows" for n in own):
        return "potential"
    if texts and len(own) + len(texts) == len(statements) and all(said.get(n) == "shows" for n in texts):
        return "agrees"  # so there is no contradiction between them
    # Without texts, pictures contradict each other, and each can only tell what is in itself.
    return "confirmed" if not texts or any(said.get(n) == "contradicts" for n in texts) else "potential"
