"""The shapes of an SVG drawing, for what the lines between them connect.

Most programs that make diagrams also store what a line connects: Graphviz in titles, Mermaid and PlantUML in names,
draw.io and Excalidraw in a copy of the diagram. Otherwise, the places of the lines tell, as in Office files.
"""

import base64
import json
import math
import re
import urllib.parse
import warnings
import zlib
from textwrap import shorten

from bs4 import BeautifulSoup, Tag, XMLParsedAsHTMLWarning
from diagrams import MOST, NOWHERE, SAME, Diagram, Matrix, Shape, at, explain, holds, outside, texts, then

PIXEL = 9525  # in the units of Office, which the distances in diagrams.py are given in
HEAD = 20  # pixels: an arrowhead that is drawn as a shape is not larger
CLOSE = 6  # pixels between an arrowhead and the end of its line
ACTOR = 12  # pixels between the middle of a participant and the end of a message
MOST_UNPACKED = 20_000_000
MOST_STATEMENTS = 300

Point = tuple[float, float]


def connected(body: bytes) -> Diagram:
    warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
    # Some programs write <svg:g>. The declaration would be taken for a text.
    body = re.sub(rb"<\?xml[^<>]*>", b"", re.sub(rb"<(/?)(?:ns\d+|svg|html):", rb"<\1", body))
    soup = BeautifulSoup(body, "html.parser")
    for read in (drawio, lambda s: excalidraw(s, body), graphviz, mermaid, mermaid_sequence, plantuml):
        try:
            found = read(soup)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, zlib.error):  # not as it should be
            continue
        if found:
            break
    else:
        found = drawn(soup)
        if len(found) > MOST:  # a map or an illustration
            return Diagram()
    out = Diagram()
    for x in [x for x in found if x.line and x.attached[0] and x.attached[0] == x.attached[1]]:
        found.remove(x)
        said = {y.said for y in found if not y.line and y.number == x.attached[0]}
        if len(said) == 1 and all(said):
            what = ("An arrow" if any(x.tips) else "A line") + (f' with the text "{x.said}"' if x.said else "")
            out.statements.append(f'{what} goes from "{min(said)}" back to itself.')
        else:
            out.unclear += 1
    if texts(found) > 1:
        explain(found, out)
    out.unclear += len(out.statements[MOST_STATEMENTS:])
    del out.statements[MOST_STATEMENTS:]
    return out


def words(*elements: Tag) -> str:
    """Diagram editors store a text twice: as HTML, and shortened for old viewers."""
    found = [
        x for e in elements for x in ([e] if e.name in ("text", "foreignobject") else e(["foreignobject", "text"]))
    ]
    html = [x for x in found if x.name == "foreignobject"]
    said = (cleaned(spaced(x)) for x in html or found)
    return cleaned(" ".join(x for x in said if not NO_TEXT.match(x)))


def spaced(x: Tag) -> str:
    """The text, with spaces where it goes on in another place, but not where only its look changes."""
    if x.name == "text":
        return x.get_text(" ")
    for y in x(["br", "p", "div", "li", "tr", "td", "h1", "h2", "h3", "h4"]):
        y.insert_before(" ")
        y.insert_after(" ")
    return x.get_text()


NO_TEXT = re.compile(r"Text is not SVG|\[Not supported by viewer\]|Viewer does not support")  # for old viewers


def cleaned(text: str) -> str:
    text = re.sub(r"</?(?:br|b|i|u|div|span|font|p)\b[^<>]*>", " ", text)  # some programs write these out
    return shorten(" ".join(re.sub("[\u200b\ufeff]", "", text).split()), 200)


def line(number_from: str | None, number_to: str | None, tips: tuple[bool, bool], said: str = "", box=NOWHERE) -> Shape:
    return Shape(box, said, None, True, False, tips, (number_from, number_to))


def box(x: float, y: float, wide: float, high: float) -> Matrix:
    return wide * PIXEL, 0, 0, high * PIXEL, x * PIXEL, y * PIXEL


def span(a: Point, b: Point) -> Matrix:
    return box(*a, b[0] - a[0], b[1] - a[1])


# --- what the programs store ---------------------------------------------


def inflated(data: bytes, bits: int) -> bytes:
    unpacker = zlib.decompressobj(bits)
    out = unpacker.decompress(data, MOST_UNPACKED)
    if unpacker.unconsumed_tail:
        raise ValueError("too large")
    return out


def drawio(soup: BeautifulSoup) -> list[Shape]:
    content = soup.svg.get("content", "")
    if "<mxfile" not in content and "<mxGraphModel" not in content:
        return []
    source = BeautifulSoup(content, "html.parser")
    pages = source("diagram")
    if len(pages) > 1:  # it is not known which one this is
        return []
    if pages and not pages[0].find("mxgraphmodel"):
        packed = inflated(base64.b64decode(pages[0].get_text()), -15).decode()
        source = BeautifulSoup(urllib.parse.unquote(packed), "html.parser")
    cells = {}  # by number: cell, text, style
    for x in source("mxcell"):
        around = x.parent if x.parent.name in ("object", "userobject") else None  # has the number and the text then
        number = x.get("id") or (around.get("id") if around else None)
        text = BeautifulSoup(x.get("value") or (around.get("label", "") if around else ""), "html.parser")
        text = spaced(text)
        pairs = (y.partition("=") for y in (x.get("style") or "").split(";"))
        cells[number or f"without a number {len(cells)}"] = x, cleaned(text), {k: v or "1" for k, _, v in pairs}

    def hidden(number):
        seen = set()
        while number in cells and number not in seen:
            seen.add(number)
            if cells[number][0].get("visible") == "0":
                return True
            number = cells[number][0].get("parent")
        return False

    def origin(number) -> Point:
        """Where places in this cell are counted from."""
        x = y = 0.0
        seen = set()
        while number in cells and number not in seen:
            seen.add(number)
            place = cells[number][0].find("mxgeometry")
            if place is not None and not cells[number][0].get("edge"):
                x, y = x + float(place.get("x", 0)), y + float(place.get("y", 0))
            number = cells[number][0].get("parent")
        return x, y

    out, boxes, labels = [], {}, {}
    for number, (x, said, _) in cells.items():
        if hidden(number):
            continue
        parent = cells.get(x.get("parent"))
        if parent and parent[0].get("edge"):  # the text of a line is a cell of its own
            labels.setdefault(x.get("parent"), []).append(said)
        elif x.get("vertex"):
            place = x.find("mxgeometry")
            left, top = origin(number)
            size = (float(place.get("width", 0)), float(place.get("height", 0))) if place is not None else (0, 0)
            boxes[number] = (left + size[0] / 2, top + size[1] / 2)
            out.append(Shape(box(left, top, *size), said, number))
    for number, (x, said, style) in cells.items():
        if not x.get("edge") or hidden(number):
            continue
        left, top = origin(x.get("parent"))
        ends = []
        for role in ("source", "target"):
            point = x.find("mxpoint", attrs={"as": f"{role}Point"})
            loose = (left + float(point.get("x", 0)), top + float(point.get("y", 0))) if point is not None else None
            ends.append(boxes.get(x.get(role)) or loose)
        tips = style.get("startArrow", "none") != "none", style.get("endArrow", "classic") != "none"
        place = span(*ends) if all(ends) else NOWHERE
        if place == NOWHERE and not all(x.get(role) in boxes for role in ("source", "target")):
            ends = None
        numbers = (x.get("source"), x.get("target")) if ends else ("?", "?")
        out.append(line(*numbers, tips, " ".join(filter(None, [said, *labels.get(number, [])])), place))
    return [x for x in out if not (x.line and x.attached == ("?", "?"))] + [
        line("?1", "?2", x.tips) for x in out if x.line and x.attached == ("?", "?")
    ]


def excalidraw(soup: BeautifulSoup, body: bytes) -> list[Shape]:
    m = re.search(rb"<!-- payload-start -->([\w+/=\s]+)<!-- payload-end -->", body)
    if not m:
        return []
    scene = json.loads(base64.b64decode(m[1]).decode("latin-1"), strict=False)
    if "encoded" in scene:
        data = scene["encoded"].encode("latin-1")
        scene = json.loads(inflated(data, 15) if scene.get("compressed") else data)
    parts = [x for x in scene["elements"] if not x.get("isDeleted")]
    inside: dict[str, list[str]] = {}
    for x in parts:
        if x["type"] == "text" and x.get("containerId"):
            inside.setdefault(x["containerId"], []).append(x["text"])
    out = []
    for x in parts:
        said = cleaned(" ".join(inside.get(x["id"], [])))
        if x["type"] == "arrow":
            numbers = ((x.get(k) or {}).get("elementId") for k in ("startBinding", "endBinding"))
            tips = tuple(x.get(k) not in (None, "bar") for k in ("startArrowhead", "endArrowhead"))
            first, last = ((x["x"] + a, x["y"] + b) for a, b in (x["points"][0], x["points"][-1]))
            out.append(line(*numbers, tips, said, span(first, last)))
        elif x["type"] == "text" and not x.get("containerId"):
            out.append(Shape(box(x["x"], x["y"], x["width"], x["height"]), cleaned(x["text"]), x["id"]))
        elif x["type"] in ("rectangle", "ellipse", "diamond", "image"):
            out.append(Shape(box(x["x"], x["y"], x["width"], x["height"]), said, x["id"]))
    return out


def graphviz(soup: BeautifulSoup) -> list[Shape]:
    out = []
    for x in soup.select("g.node"):
        name, said = x.title.get_text().strip(), words(x)
        # A table of a database has all of its columns in it, below its name.
        out.append(Shape(NOWHERE, name if len(said) > 80 and said.startswith(f"{name} ") else said, name))
    names = {x.number for x in out}
    for x in soup.select("g.edge"):
        said = x.title.get_text().strip()
        hits = [
            (a, b)
            for m in re.finditer("->|--", said)
            for a in (said[: m.start()], said[: m.start()].split(":")[0])  # a:port
            for b in (said[m.end() :], said[m.end() :].split(":")[0])
            if a in names and b in names
        ]
        hits = list(dict.fromkeys(hits))
        out.append(line(*(hits[0] if len(hits) == 1 else ("?1", "?2")), pointed(x), words(x)))
    return out if any(x.line for x in out) else []


def pointed(edge: Tag) -> tuple[bool, bool]:
    """Whether the arrowheads, which are shapes of their own, are at the start and at the end of the line."""
    points = [p for x in edge(["path", "line", "polyline"]) for p in (p for part in outline(x) for p in part)]
    out = [False, False]
    for x in edge("polygon"):
        at_head = [p for part in outline(x) for p in part]
        if at_head and points:
            far = [min(math.dist(p, end) for p in at_head) for end in (points[0], points[-1])]
            if min(far) <= CLOSE:  # others are the area of a text
                out[far[1] <= far[0]] = True
    return out[0], out[1]


def marked(x: Tag, which: str) -> str:
    """The name of the marker at the start or end of a line."""
    while isinstance(x, Tag):
        style = re.search(rf"marker-{which}\s*:\s*([^;]+)", x.get("style") or "")
        if given := x.get(f"marker-{which}") or (style[1] if style else ""):
            return "" if given.strip() == "none" else given
        x = x.parent if x.parent is not None and x.parent.name == "g" else None
    return ""


PLAIN = "number|circle|cross|dot|aggregation|composition|onlyOne|zeroOr|oneOr"  # the last ones are of databases


def arrows(x: Tag) -> tuple[bool, bool]:
    first, last = (marked(x, end) for end in ("start", "end"))
    return tuple(bool(y) and not re.search(PLAIN, y, re.I) for y in (first, last))


def mermaid(soup: BeautifulSoup) -> list[Shape]:
    out = []
    for x in soup.select("g.node, g.cluster"):
        m = re.search(r"(?:^|-)flowchart-(.+)-\d+$", x.get("id", ""))
        number = x.get("data-id") or (m[1] if m else x.get("id", "").split("mermaid-svg-")[-1])
        label = x.select_one(".cluster-label") if "cluster" in x["class"] else None
        out.append(Shape(NOWHERE, words(label or x), number))
    names = {x.number for x in out}
    labels = {x["data-id"]: words(x) for x in soup.select(".edgeLabel [data-id]")}
    lines = soup.select("path.flowchart-link")
    for x in lines:
        kind = {y[:3]: y[3:] for y in x["class"] if y.startswith(("LS-", "LE-"))}
        name = x.get("data-id") or x.get("id", "")
        hits = [(kind["LS-"], kind["LE-"])] if len(kind) == 2 else []
        if not hits and (m := re.search(r"(?:^|-)L([_-])(.+)\1\d+$", name)):
            cuts = [n for n, y in enumerate(m[2]) if y == m[1]]  # names can have this sign too
            hits = [(m[2][:n], m[2][n + 1 :]) for n in cuts if m[2][:n] in names and m[2][n + 1 :] in names]
        out.append(line(*(hits[0] if len(hits) == 1 else ("?1", "?2")), arrows(x), labels.get(name, "")))
    return out if lines else []


def mermaid_sequence(soup: BeautifulSoup) -> list[Shape]:
    lines = soup.select(".messageLine0, .messageLine1")
    who: dict[float, list[str]] = {}
    for x in soup.select("text.actor"):
        said = who.setdefault(float(x["x"]), [])
        if words(x) not in said:  # they are at the top and at the bottom
            said.append(words(x))
    out = [Shape(NOWHERE, cleaned(" ".join(said)), str(x)) for x, said in who.items()]

    def nearest(x: float) -> str:
        best = min(who, key=lambda y: abs(x - y))
        return str(best) if abs(x - best) <= ACTOR else "?"

    for x in lines:
        said, before = [], x.find_previous_sibling()
        while before is not None and "messageText" in (before.get("class") or []):
            said.insert(0, words(before))
            before = before.find_previous_sibling()
        ends = [p for part in outline(x) for p in part]
        out.append(line(nearest(ends[0][0]), nearest(ends[-1][0]), arrows(x), cleaned(" ".join(said))))
    return out if lines else []


def plantuml(soup: BeautifulSoup) -> list[Shape]:
    out: dict[str, Shape] = {}
    for x in soup.select("g.entity, g.cluster, g.participant"):
        number = x.get("data-entity-uid") or x.get("id")
        own = [y for y in x("text") if y.find_parent("g", class_=["entity", "cluster", "participant"]) is x]
        said = [words(y) for y in own]
        name = cleaned(re.split(r"[.]|::", x.get("data-qualified-name", ""))[-1])
        # A class also lists what it has, below its name.
        out.setdefault(number, Shape(NOWHERE, name if name in said else cleaned(" ".join(said)), number))
    lines = soup.select("g.link, g.message")
    for n, x in enumerate(lines):
        ends = [x.get(f"data-entity-{k}") for k in (1, 2)]
        plain = x.get("data-link-type") in ("composition", "aggregation", "association")
        ends = ends if all(y in out for y in ends) else ["?1", "?2"]
        out[f"line {n}"] = line(*ends, (False, False) if plain else pointed(x), words(x))
    return list(out.values()) if lines else []


# --- places --------------------------------------------------------------


NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
UNSEEN = ("defs", "marker", "symbol", "clippath", "mask", "pattern", "style", "script", "title", "desc", "metadata")
ARGUMENTS = {"m": 2, "l": 2, "h": 1, "v": 1, "c": 6, "s": 4, "q": 4, "t": 2, "a": 7, "z": 0}


def numbers(text: str) -> list[float]:
    return [float(x) for x in re.findall(NUMBER, text or "")]


def outline(x: Tag) -> list[list[Point]]:
    """The corners and ends of each part. Curves are only known by their ends."""

    def given(*names):
        return [(numbers(x.get(n, "0")) or [0.0])[0] for n in names]

    if x.name == "line":
        a, b, c, d = given("x1", "y1", "x2", "y2")
        return [[(a, b), (c, d)]]
    if x.name in ("polyline", "polygon"):
        n = numbers(x.get("points", ""))
        points = list(zip(n[::2], n[1::2], strict=False))
        return [points + points[:1] if x.name == "polygon" else points] if points else []
    if x.name == "rect":
        a, b, wide, high = given("x", "y", "width", "height")
        return [[(a, b), (a + wide, b), (a + wide, b + high), (a, b + high), (a, b)]]
    if x.name in ("circle", "ellipse"):
        a, b = given("cx", "cy")
        wide, high = given("r", "r") if x.name == "circle" else given("rx", "ry")
        return [[(a - wide, b), (a, b - high), (a + wide, b), (a, b + high), (a - wide, b)]]
    parts: list[list[Point]] = []
    here = start = (0.0, 0.0)
    for command, rest in re.findall(r"([a-zA-Z])([^a-zA-Z]*(?:[eE][-+]?\d[^a-zA-Z]*)*)", x.get("d") or ""):
        kind, n = command.lower(), numbers(rest)
        if kind == "a":  # the two flags can be written without a space after them
            n = [float(y) for m in re.findall(ARC, rest) for y in m]
        if kind not in ARGUMENTS:
            break
        if kind == "z":
            if parts:
                parts[-1].append(start)
            here = start
            continue
        size = ARGUMENTS[kind]
        for i in range(0, len(n) - size + 1, size):
            base = here if command.islower() else (0.0, 0.0)
            if kind == "h":
                here = base[0] + n[i], here[1]
            elif kind == "v":
                here = here[0], base[1] + n[i]
            else:
                here = base[0] + n[i + size - 2], base[1] + n[i + size - 1]
            if kind == "m" and i == 0:
                start = here
                parts.append([here])
            elif parts:
                parts[-1].append(here)
    return [x for x in parts if len(x) > 1]


ARC = rf"({NUMBER})[\s,]*({NUMBER})[\s,]*({NUMBER})[\s,]*([01])[\s,]*([01])[\s,]*({NUMBER})[\s,]*({NUMBER})"


def moved(text: str | None) -> Matrix:
    out = SAME
    for name, given in re.findall(r"(\w+)\s*\(([^)]*)\)", text or ""):
        n = numbers(given)
        if name == "translate" and n:
            step = (1, 0, 0, 1, n[0], n[1] if len(n) > 1 else 0)
        elif name == "scale" and n:
            step = (n[0], 0, 0, n[1] if len(n) > 1 else n[0], 0, 0)
        elif name == "rotate" and n:
            cos, sin = math.cos(math.radians(n[0])), math.sin(math.radians(n[0]))
            a, b = n[1:3] if len(n) > 2 else (0, 0)
            step = (cos, sin, -sin, cos, a - a * cos + b * sin, b - a * sin - b * cos)
        elif name == "matrix" and len(n) == 6:
            step = tuple(n)
        else:
            raise ValueError("a transformation that is not known")
        out = then(out, step)
    return out


def looks(x: Tag) -> dict[str, str]:
    given = {k: x[k] for k in ("fill", "stroke", "font-size", "text-anchor") if x.get(k)}
    pairs = (y.partition(":") for y in (x.get("style") or "").split(";"))
    return given | {k.strip(): v.strip() for k, _, v in pairs if v}


def drawn(soup: BeautifulSoup) -> list[Shape]:
    """Closed outlines with the texts in them, and the lines. Empty if it cannot be told."""
    closed: list[list[Point]] = []
    open_: list[tuple[list[Point], tuple[bool, bool]]] = []
    said: list[tuple[Point, str]] = []

    def look(e: Tag, around: Matrix, style: dict[str, str]):
        for x in e.find_all(recursive=False):
            own = style | looks(x)
            if x.name in UNSEEN or own.get("display") == "none" or own.get("visibility") == "hidden":
                continue
            own.pop("display", None)
            place = then(around, moved(x.get("transform")))
            if x.name == "switch" or x.name == "text":  # the first is for a text in two forms
                text = words(x)
                if x.name == "switch" and (x := x.find("text")):
                    own, place = own | looks(x), then(place, moved(x.get("transform")))
                if text and x:
                    size = (numbers(own.get("font-size", "")) or [12])[0]
                    first = x if x.get("x") else x.find("tspan") or x
                    left, top = ((numbers(first.get(k, "")) or [0])[0] for k in "xy")
                    shift = {"middle": 0, "end": -0.25}.get(own.get("text-anchor", ""), 0.25) * size * len(text)
                    said.append((at(place, left + shift, top - size / 3), text))
            elif x.name in ("rect", "circle", "ellipse", "polygon", "polyline", "line", "path"):
                if own.get("stroke", "none") == "none" and own.get("fill") == "none":
                    continue
                for part in outline(x):
                    points = [at(place, *p) for p in part]
                    if math.dist(points[0], points[-1]) < 0.01 and len(points) > 3:
                        closed.append(points)
                    else:
                        open_.append((points, arrows(x)))
            else:
                look(x, place, own)

    try:
        look(soup.svg, SAME, {})
    except (ValueError, RecursionError):
        return []
    if len(closed) + len(open_) > 4 * MOST:
        return []

    def size(points):
        across, down = zip(*points, strict=True)
        return max(across) - min(across), max(down) - min(down)

    def head(points):
        return len(points) <= 7 and max(size(points)) <= HEAD

    heads = [x for x in closed if head(x)] + [x for x, _ in open_ if len(x) == 3 and head(x)]
    solid = []
    for points in closed:
        wide, high = size(points)
        if wide > HEAD or high > HEAD:
            solid.append(Shape(box(min(p[0] for p in points), min(p[1] for p in points), wide, high)))
    solid = list({x.box: x for x in solid}.values())  # often one for the area and one for the edge
    area = {id(x): x.box[0] * x.box[3] for x in solid}
    inside: dict[int, list[str]] = {}
    for (x, y), text in said:
        around = [s for s in solid if outside(s, (x * PIXEL, y * PIXEL)) <= 0]
        if around:
            texts_in = inside.setdefault(id(min(around, key=lambda s: area[id(s)])), [])
            texts_in += [text] * (text not in texts_in)  # of stacked shapes, only the one on top is seen
    for x in solid:
        found = inside.get(id(x), [])
        if len(found) == 1 or not any(y is not x and holds(x, y) for y in solid):
            x.said = cleaned(" ".join(found))  # around other shapes, several texts are not its name
    lines = []
    for points, tips in open_:
        if len(points) == 3 and any(points is x for x in heads):
            continue
        ends, tips = [points[0], points[-1]], list(tips)
        for n in (0, 1):
            near = [h for h in heads if min(math.dist(p, ends[n]) for p in h) <= CLOSE]
            if near and not tips[n]:
                # Its tip is as far as possible from where the line comes from.
                before = points[1] if n == 0 else points[-2]
                tips[n] = True
                ends[n] = max((p for h in near for p in h), key=lambda p: math.dist(p, before))
        lines.append(Shape(span(*ends), "", None, True, len(points) == 2, tuple(tips)))
    return solid + lines
