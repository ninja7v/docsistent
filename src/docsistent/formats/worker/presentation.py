"""What anydoc leaves out of presentations: where a slide starts, and some symbols and pictures."""

import io
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable
from xml.sax.saxutils import escape

from archive import MARK, read, rewritten
from symbols import character

NAMES = (
    b'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
    b'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    b'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
)
START = (
    b'<p:sp %s><p:txBody><a:p><a:pPr><a:buNone/></a:pPr><a:r><a:rPr b="0" i="0"/><a:t>%s</a:t></a:r></a:p>'
    b"</p:txBody></p:sp>"
)
OWN_MARK = b"%s|&#(?:0*%d|x0*(?i:%x));" % (MARK.encode(), ord(MARK), ord(MARK))
PICTURE = b'<p:pic %s><p:blipFill><a:blip r:embed="%s"/></p:blipFill></p:pic>'


def prepared(body: bytes) -> bytes:
    numbers = {name: n for n, name in enumerate(_slides(body), 1)}

    def change(name: str, data: bytes) -> bytes:
        data = re.sub(OWN_MARK, b" ", data)  # the text of a slide must not look like the start of one
        if name not in numbers:
            return data
        data = _each(b"a:r", data, _with_symbols)
        data = _each(b"p:sp", data, lambda shape: shape + _filling(shape, b"p:spPr"))
        hidden = re.search(rb"<p:sld\b[^<>]*\sshow=\"(?:0|false)\"", data)
        title = f"{MARK}Slide {numbers[name]}{' (hidden)' if hidden else ''}".encode()
        start = START % (NAMES, title) + _filling(data, b"p:bg")
        return re.sub(rb"<p:spTree\b[^<>]*(?<!/)>", lambda m: m[0] + start, data, count=1)

    return rewritten(body, change)


def _slides(body: bytes) -> list[str]:
    """The parts with the slides, in order."""
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            slides = read(z, z.getinfo("ppt/presentation.xml"))
            links = ET.fromstring(read(z, z.getinfo("ppt/_rels/presentation.xml.rels")))
    except Exception:  # not a sound file: anydoc says why
        return []
    ids = re.findall(rb'<p:sldId\b[^<>]*\sr:id="([^"]*)"', slides)
    targets = {x.get("Id", "").encode(): x.get("Target", "") for x in links}
    return [posixpath.normpath(posixpath.join("/ppt", targets.get(x, "")))[1:] for x in ids]


def _each(tag: bytes, data: bytes, change: Callable[[bytes], bytes]) -> bytes:
    """With every element of this name as `change` returns it. A pattern could take minutes or gigabytes."""
    before, *parts = re.split(rb"(?=<%s[\s>])" % tag, data)
    out = [before]
    for part in parts:
        inside, end, after = part.partition(b"</%s>" % tag)
        element = inside + end
        out += [change(element) if end else element, after]
    return b"".join(out)


def _with_symbols(run: bytes) -> bytes:
    """An arrow is often a letter in a symbol font. The font can also be left over in a run of normal text."""
    font = re.search(rb'<a:(?:sym|latin)\b[^<>]*\stypeface="((?:Symbol|Wingdings)[^"]*)"', run)
    text = re.search(rb"<a:t>([^<]*)</a:t>", run)
    if not font or not text or re.search(rb"[!-~]", text[1]):
        return run
    old, name = text[1].decode("utf-8", "replace"), font[1].decode("utf-8", "replace")
    new = {ord(x): character(name, ord(x)) for x in set(old) if not x.isspace()}
    if not all(new.values()):
        return run
    return run[: text.start(1)] + escape(old.translate(new)).encode() + run[text.end(1) :]


def _filling(element: bytes, look: bytes) -> bytes:
    """The picture that fills a shape or the background, if any. A tile is only a pattern."""
    inside = element.partition(b"<%s" % look)[2].partition(b"</%s>" % look)[0]
    picture = b"<a:tile" not in inside and re.search(rb'<a:blip\b[^<>]*\sr:embed="([^"<>]*)"', inside)
    return PICTURE % (NAMES, picture[1]) if picture else b""


def finished(markdown: str, body: bytes) -> str:
    """With a heading at the start of each slide, above its title. Raises ValueError if a slide is missing."""
    lines = markdown.split("\n")
    starts = [i for i, x in enumerate(lines) if x.startswith(MARK)]
    for i in starts:
        lines[i] = f"# {lines[i][1:]}"
    found = [lines[i].split()[2] for i in starts]
    expected = [str(n) for n in range(1, len(_slides(body)) + 1)]
    if missing := sorted(set(expected) - set(found), key=int):
        raise ValueError(f"slide {missing[0]} cannot be read")
    if not found or found != expected:
        raise ValueError("its slides cannot be told apart")
    return "\n".join(lines)
