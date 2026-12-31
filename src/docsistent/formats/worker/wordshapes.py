"""The shapes of a Word document, for what the lines between them connect."""

import io
import xml.etree.ElementTree as ET
import zipfile
from xml.parsers import expat

from archive import MARK, read, rewritten
from diagrams import FALLBACK, SAME, A, Diagram, Matrix, Shape, explain, inside, live, pair, shape, texts

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
WPS = "{http://schemas.microsoft.com/office/word/2010/wordprocessingShape}"
WPG = "{http://schemas.microsoft.com/office/word/2010/wordprocessingGroup}"
WPC = "{http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas}"

PIC = "{http://schemas.openxmlformats.org/drawingml/2006/picture}"

DOCUMENT = "word/document.xml"


def diagrams(body: bytes) -> tuple[bytes, list[Diagram] | None]:
    """The file with a mark and a number where each diagram is, and the diagrams. None if they cannot be read."""
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            data = read(z, z.getinfo(DOCUMENT))
        if b"wordprocessingShape" not in data:
            return body, []
        out, marks = [], {}
        for n, paragraph in enumerate(paragraphs(ET.fromstring(data))):
            diagram = connected(paragraph)
            if diagram.statements or diagram.unclear:
                marks[n] = b"<w:r><w:t>%s%d;</w:t></w:r>" % (MARK.encode(), len(out))
                out.append(diagram)
        if not out:
            return body, []
        marked = inserted(data, marks)
    except (KeyError, zipfile.BadZipFile):
        return body, []
    except (ValueError, OverflowError, ET.ParseError, expat.ExpatError):
        return body, None
    return rewritten(body, lambda name, old: marked if name == DOCUMENT else old), out


def paragraphs(e: ET.Element):
    """Those that are not in a shape of another."""
    for x in e:
        if x.tag == f"{W}p":
            yield x
        else:
            yield from paragraphs(x)


def inserted(data: bytes, marks: dict[int, bytes]) -> bytes:
    """With the marks at the ends of these paragraphs. Writing the parsed text would lose names that Word needs."""
    parser = expat.ParserCreate(namespace_separator="}")
    paragraph, depth, count, ends = f"{W}p"[1:], 0, 0, []

    def start(name, _):
        nonlocal depth
        depth += name == paragraph

    def end(name):
        nonlocal depth, count
        if name == paragraph:
            depth -= 1
            if not depth:
                if count in marks:
                    ends.append((parser.CurrentByteIndex, marks[count]))
                count += 1

    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.Parse(data, True)
    out, last = [], 0
    for place, mark in ends:
        if not data.startswith(b"</w:p", place):  # another name or encoding
            raise ValueError("unexpected XML")
        out += [data[last:place], mark]
        last = place
    return b"".join([*out, data[last:]])


# --- shapes --------------------------------------------------------------


def drawings(e: ET.Element):
    """Those that are not in a shape of another, which have places of their own."""
    for x in e:
        if x.tag in (f"{WP}anchor", f"{WP}inline"):
            yield x
        elif x.tag != FALLBACK:
            yield from drawings(x)


def text(x: ET.Element) -> str:
    box = x.find(f"{WPS}txbx/{W}txbxContent")
    if box is None:
        return ""
    lines = ["".join(t.text or "" if t.tag == f"{W}t" else " " for t in live(p) if t.tag in SAID) for p in box]
    return " ".join(" ".join(lines).split())


SAID = (f"{W}t", f"{W}tab", f"{W}br")


def shapes(e: ET.Element, around: Matrix, number: str | None = None):
    """All shapes in a drawing, also those in groups."""
    for x in e:
        if x.tag == f"{WPS}wsp":
            about = x.find(f"{WPS}cNvPr")
            own = about.get("id") if about is not None else number  # one that is alone has its number outside
            one = shape(x, x.find(f"{WPS}spPr"), around, own, text(x))
            one.line |= x.find(f"{WPS}cNvCnPr") is not None
            yield one
        elif x.tag == f"{PIC}pic":  # without a text of its own
            yield shape(x, x.find(f"{PIC}spPr"), around, number, "")
        elif x.tag in (f"{WPG}wgp", f"{WPG}grpSp"):
            yield from shapes(x, inside(x.find(f"{WPG}grpSpPr"), around))
        elif x.tag != FALLBACK:
            yield from shapes(x, around, number)


def anchored(drawing: ET.Element) -> tuple[tuple | None, Matrix]:
    """What the place of a drawing is counted from, and the place. None if that says nothing about other drawings."""
    if drawing.tag != f"{WP}anchor" or drawing.find(f".//{WPC}wpc") is not None:
        return None, SAME
    origin, place = [], []
    for name in ("positionH", "positionV"):
        x = drawing.find(f"{WP}{name}")
        offset = x.find(f"{WP}posOffset") if x is not None else None
        if offset is None or x.get("relativeFrom") in ("character", "line"):
            return None, SAME
        origin.append(x.get("relativeFrom"))
        place.append(float(offset.text or 0))
    only = drawing.find(f"{A}graphic/{A}graphicData")
    xfrm = next((x for x in only.iter(f"{A}xfrm")), None) if only is not None else None
    if xfrm is None or float(xfrm.get("rot", 0)) % 10_800_000:  # programs differ in what they place when it is turned
        return None, SAME
    x, y = pair(xfrm.find(f"{A}off"), "x", "y")
    return tuple(origin), (1, 0, 0, 1, place[0] - x, place[1] - y)


def connected(paragraph: ET.Element) -> Diagram:
    """What is drawn at a paragraph. Shapes at different paragraphs have no known distance."""
    together: dict[object, list[Shape]] = {}
    out = Diagram()
    for n, drawing in enumerate(drawings(paragraph)):
        origin, place = anchored(drawing)
        about = drawing.find(f"{WP}docPr")
        found = list(shapes(drawing, place, about.get("id") if about is not None else None))
        together.setdefault(origin or n, []).extend(found)
        if about is not None and len(found) > 1:
            out.alt = out.alt or about.get("descr", "")
    if texts([x for group in together.values() for x in group]) < 2:
        return out
    for group in together.values():
        explain(group, out)
    return out
