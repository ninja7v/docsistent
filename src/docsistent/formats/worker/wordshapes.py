"""What the lines between the shapes of a Word document connect.

Word stores that only for some lines, and otherwise where they are. A line is then taken to connect what its ends touch.
Lines whose ends are not clear are counted, not guessed: nobody looks at these diagrams later.
"""

import io
import math
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from xml.parsers import expat

from archive import MARK, read, rewritten
from pictures import A, sentence

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
WPS = "{http://schemas.microsoft.com/office/word/2010/wordprocessingShape}"
WPG = "{http://schemas.microsoft.com/office/word/2010/wordprocessingGroup}"
WPC = "{http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas}"
FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"  # the same again, for old versions

DOCUMENT = "word/document.xml"
TOUCHES = 12700  # a point, in the units of Office
NEAR = 72000  # 2 mm, as many lines are drawn by hand

# A place as Office gives it is turned, mirrored and scaled by the groups around it. (a, b, c, d, e, f) stands for
# x' = a x + c y + e and y' = b x + d y + f.
Matrix = tuple[float, float, float, float, float, float]
SAME: Matrix = (1, 0, 0, 1, 0, 0)


@dataclass
class Shape:
    box: Matrix  # from a square with sides of 1 to its place
    said: str
    number: str | None
    line: ET.Element | None = None  # if it is one

    def corners(self) -> list[tuple[float, float]]:
        return [at(self.box, x, y) for x, y in ((0, 0), (1, 0), (1, 1), (0, 1))]


@dataclass
class Diagram:
    statements: list[str] = field(default_factory=list)
    unclear: int = 0  # lines
    alt: str = ""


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


# --- places --------------------------------------------------------------


def then(outer: Matrix, inner: Matrix) -> Matrix:
    a, b, c, d, e, f = inner
    x, y = at(outer, e, f)
    p, q, r, s, _, _ = outer
    return p * a + r * b, q * a + s * b, p * c + r * d, q * c + s * d, x, y


def at(m: Matrix, x: float, y: float) -> tuple[float, float]:
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


def pair(e: ET.Element | None, a: str, b: str) -> tuple[float, float]:
    return (float(e.get(a, 0)), float(e.get(b, 0))) if e is not None else (0, 0)


def unit(xfrm: ET.Element) -> Matrix:
    """From a square with sides of 1 to the place of a shape in what is around it."""
    x, y = pair(xfrm.find(f"{A}off"), "x", "y")
    wide, high = pair(xfrm.find(f"{A}ext"), "cx", "cy")
    turn = math.radians(float(xfrm.get("rot", 0)) / 60000)
    cos, sin = math.cos(turn), math.sin(turn)
    a = -wide if xfrm.get("flipH") in ("1", "true") else wide
    d = -high if xfrm.get("flipV") in ("1", "true") else high
    m = (a * cos, a * sin, -d * sin, d * cos, 0, 0)
    middle = at(m, 0.5, 0.5)
    return *m[:4], x + wide / 2 - middle[0], y + high / 2 - middle[1]


def outside(shape: Shape, point: tuple[float, float]) -> float:
    """How far a point is from the edge of a shape. Less than 0 if it is inside."""
    a, b, c, d, e, f = shape.box
    wide, high = math.hypot(a, b), math.hypot(c, d)
    if not wide or not high:
        return math.inf
    x, y = point[0] - e, point[1] - f
    along, down = (x * a + y * b) / wide, (x * c + y * d) / high
    over = max(-along, along - wide), max(-down, down - high)
    return max(over) if max(over) <= 0 else math.hypot(max(over[0], 0), max(over[1], 0))


# --- shapes --------------------------------------------------------------


def live(e: ET.Element):
    for x in e:
        if x.tag != FALLBACK:
            yield x
            yield from live(x)


def drawings(e: ET.Element):
    """Those that are not in a shape of another, which have places of their own."""
    for x in e:
        if x.tag in (f"{WP}anchor", f"{WP}inline"):
            yield x
        elif x.tag != FALLBACK:
            yield from drawings(x)


def text(shape: ET.Element) -> str:
    box = shape.find(f"{WPS}txbx/{W}txbxContent")
    if box is None:
        return ""
    lines = ["".join(t.text or "" if t.tag == f"{W}t" else " " for t in live(p) if t.tag in SAID) for p in box]
    return " ".join(" ".join(lines).split())


SAID = (f"{W}t", f"{W}tab", f"{W}br")


def shapes(e: ET.Element, around: Matrix, number: str | None = None):
    """All shapes in a drawing, also those in groups."""
    for x in e:
        if x.tag == f"{WPS}wsp":
            xfrm = x.find(f"{WPS}spPr/{A}xfrm")
            about = x.find(f"{WPS}cNvPr")
            own = about.get("id") if about is not None else number  # one that is alone has its number outside
            box = then(around, unit(xfrm)) if xfrm is not None else (0, 0, 0, 0, 0, 0)
            kind = x.find(f"{WPS}spPr/{A}prstGeom")
            line = x.find(f"{WPS}cNvCnPr") is not None or (
                kind is not None and re.fullmatch(r"line|\w+Connector\d", kind.get("prst", ""))
            )
            yield Shape(box, text(x), own, x if line else None)
        elif x.tag in (f"{WPG}wgp", f"{WPG}grpSp"):
            xfrm = x.find(f"{WPG}grpSpPr/{A}xfrm")
            inner = around
            if xfrm is not None:
                left, top = pair(xfrm.find(f"{A}chOff"), "x", "y")
                wide, high = (n or 1 for n in pair(xfrm.find(f"{A}chExt"), "cx", "cy"))
                inner = then(then(around, unit(xfrm)), (1 / wide, 0, 0, 1 / high, -left / wide, -top / high))
            yield from shapes(x, inner)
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
    everything = [x for group in together.values() for x in group]
    if len({x.said for x in everything if x.said and x.line is None}) < 2:
        return out
    for group in together.values():
        solid = [x for x in group if x.line is None]
        names = {id(x): label(x, solid) for x in solid}
        lines = [x for x in group if straight(x)]
        for x in group:
            if x.line is None:
                continue
            first, last = at(x.box, 0, 0), at(x.box, 1, 1)
            others = [y for y in lines if y is not x]
            ends = [
                stored(x.line, name, group)
                or touched(end, [y for y in solid if leaves(x, y, end, other)], names, others)
                for name, end, other in (("stCxn", first, last), ("endCxn", last, first))
            ]
            if all(ends) and ends[0] != ends[1]:
                out.statements.append(sentence(x.line.find(f"{WPS}spPr/{A}ln"), *ends))
            else:
                out.unclear += 1
    out.statements = list(dict.fromkeys(out.statements))
    return out


def label(shape: Shape, solid: list[Shape]) -> str:
    """Its text, or that of the only text box in it."""
    if shape.said:
        return shape.said
    inside = {x.said for x in solid if x is not shape and x.said and holds(shape, x)}
    return inside.pop() if len(inside) == 1 else ""


def holds(outer: Shape, inner: Shape) -> bool:
    return all(outside(outer, x) <= TOUCHES for x in inner.corners())


def stored(line: ET.Element, end: str, group: list[Shape]) -> str:
    """The text of the shape that Word says it is attached to."""
    x = line.find(f"{WPS}cNvCnPr/{A}{end}")
    found = [s.said for s in group if s.number == x.get("id")] if x is not None else []
    return found[0] if len(found) == 1 else ""


def straight(shape: Shape) -> bool:
    """Whether it is a line without bends. Of the others, only the ends are known."""
    kind = shape.line.find(f"{WPS}spPr/{A}prstGeom") if shape.line is not None else None
    return kind is not None and kind.get("prst") in ("line", "straightConnector1")


def leaves(line: Shape, shape: Shape, end: tuple[float, float], other: tuple[float, float]) -> bool:
    """Whether a line leads away from a shape, and does not run along its edge like a rule."""
    long = math.dist(end, other)
    if not straight(line) or not long or outside(shape, end) < -TOUCHES:
        return True
    step = min(NEAR, long / 2)
    further = end[0] + (other[0] - end[0]) * step / long, end[1] + (other[1] - end[1]) * step / long
    return outside(shape, further) - outside(shape, end) > step / 10  # 6 degrees


def apart(line: Shape, point: tuple[float, float]) -> float:
    (a, b), (c, d) = at(line.box, 0, 0), at(line.box, 1, 1)
    long = (c - a) ** 2 + (d - b) ** 2
    part = min(max(((point[0] - a) * (c - a) + (point[1] - b) * (d - b)) / long, 0), 1) if long else 0
    return math.dist(point, (a + part * (c - a), b + part * (d - b)))


def touched(point: tuple[float, float], solid: list[Shape], names: dict[int, str], lines: list[Shape]) -> str:
    """The text of the shape with this point at its edge, if it is only one, or else in it."""
    far = [(outside(x, point), x) for x in solid]
    for limit in (TOUCHES, NEAR):
        if found := {names[id(x)] for d, x in far if abs(d) <= limit}:
            return found.pop() if len(found) == 1 else ""
        if any(apart(x, point) <= TOUCHES for x in lines):
            return ""  # it branches off another line, whatever is close to it
    # The edge of a rhomboid, for example, is inside of its box. A shape around others is only their background.
    within = [x for d, x in far if d < 0]
    if len(within) == 1 and not any(holds(within[0], x) for x in solid if x is not within[0]):
        return names[id(within[0])]
    return ""
