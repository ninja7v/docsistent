"""What the lines between shapes connect, as Word and PowerPoint files tell it.

They store that only for some lines, and otherwise where they are. A line is then taken to connect what its ends touch.
Lines whose ends are not clear are counted, not guessed: nobody looks at these diagrams later.
"""

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"  # the same again, for old versions

TOUCHES = 12700  # a point, in the units of Office
NEAR = 72000  # 2 mm, as many lines are drawn by hand
GAP = 3 * NEAR  # which arrows are often drawn with
MOST = 500  # shapes; each is compared with all others, and a drawing with more is no diagram of boxes

# A place as Office gives it is turned, mirrored and scaled by the groups around it. (a, b, c, d, e, f) stands for
# x' = a x + c y + e and y' = b x + d y + f.
Matrix = tuple[float, float, float, float, float, float]
SAME: Matrix = (1, 0, 0, 1, 0, 0)
NOWHERE: Matrix = (0, 0, 0, 0, 0, 0)


@dataclass(eq=False)
class Shape:
    box: Matrix  # from a square with sides of 1 to its place
    said: str = ""
    number: str | None = None
    line: bool = False
    straight: bool = False  # a line without bends; of the others, only the ends are known
    tips: tuple[bool, ...] = (False, False)  # arrowheads at its start and end
    attached: tuple[str | None, ...] = (None, None)  # the numbers of the shapes that it says it connects

    @property
    def placed(self) -> bool:
        return any(self.box[:4])

    def corners(self) -> list[tuple[float, float]]:
        return [at(self.box, x, y) for x, y in ((0, 0), (1, 0), (1, 1), (0, 1))]


@dataclass
class Diagram:
    statements: list[str] = field(default_factory=list)
    unclear: int = 0  # lines
    alt: str = ""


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


def shape(x: ET.Element, properties: ET.Element | None, around: Matrix, number: str | None, said: str) -> Shape:
    """`properties` has the place and the form. `x` is a line if it is stored as one, or has the form of one."""
    xfrm = properties.find(f"{A}xfrm") if properties is not None else None
    form = properties.find(f"{A}prstGeom") if properties is not None else None
    kind = form.get("prst", "") if form is not None else ""
    ends = [next(x.iter(f"{A}{name}"), None) for name in ("stCxn", "endCxn")]
    return Shape(
        then(around, unit(xfrm)) if xfrm is not None else NOWHERE,
        said,
        number,
        bool(re.fullmatch(r"line|\w+Connector\d", kind)),
        kind in ("line", "straightConnector1"),
        tips(properties.find(f"{A}ln") if properties is not None else None),
        tuple(e.get("id") if e is not None else None for e in ends),
    )


def inside(group: ET.Element | None, around: Matrix) -> Matrix:
    """How places in a group are counted, by the properties of the group."""
    xfrm = group.find(f"{A}xfrm") if group is not None else None
    if xfrm is None:
        return around
    left, top = pair(xfrm.find(f"{A}chOff"), "x", "y")
    wide, high = (n or 1 for n in pair(xfrm.find(f"{A}chExt"), "cx", "cy"))
    return then(then(around, unit(xfrm)), (1 / wide, 0, 0, 1 / high, -left / wide, -top / high))


def texts(shapes: list[Shape]) -> int:
    return len({x.said for x in shapes if x.said and not x.line})


def explain(group: list[Shape], out: Diagram) -> None:
    """Adds what the lines connect, of shapes whose places are counted from the same point."""
    if len(group) > MOST:  # only what the file says itself
        said: dict[str | None, set[str]] = {}
        for x in group:
            if not x.line:
                said.setdefault(x.number, set()).add(x.said)
        for x in (x for x in group if x.line):
            first, last = (said.get(n, set()) if n else set() for n in x.attached)
            if len(first) == len(last) == 1 and all(first | last) and first != last:
                out.statements.append(sentence(*x.tips, *first, *last, x.said))
            else:
                out.unclear += 1
        out.statements = list(dict.fromkeys(out.statements))
        return
    solid = [x for x in group if not x.line]
    names = {id(x): label(x, solid) for x in solid}
    lines = [ended(x, group, solid, names) for x in group if x.line and (x.placed or any(x.attached))]
    told: set[int] = set()  # lines
    met: set[int] = set()
    for net in nets(lines):
        met |= {id(x) for x in net.lines}
        if said := branching(net, lines):
            out.statements.append(said)
            told |= {id(x) for x in net.lines}
    for x in lines:
        first, last = x.ends
        if id(x) in told:
            continue
        if first.said and last.said and first.said != last.said:
            out.statements.append(sentence(first.tip, last.tip, first.said, last.said, x.shape.said))
        elif id(x) in met or any(end.tip or end.said != "" for end in x.ends):  # others are only rules
            out.unclear += 1
    out.statements = list(dict.fromkeys(out.statements))


def tips(line) -> tuple[bool, ...]:
    """Whether a line has arrowheads at its start and end. Its style can also give it some, which is not known here."""
    ends = [line.find(f"{A}{x}") if line is not None else None for x in ("headEnd", "tailEnd")]
    return tuple(x is not None and x.get("type", "none") != "none" for x in ends)


def sentence(at_first: bool, at_last: bool, first: str, last: str, said: str = "") -> str:
    """`said` is the text of the line itself."""
    said = f' with the text "{said}"' if said else ""
    if at_first and at_last:
        return f'An arrow in both directions{said} connects "{first}" and "{last}".'
    if at_first or at_last:
        a, b = (first, last) if at_last else (last, first)
        return f'An arrow{said} goes from "{a}" to "{b}".'
    return f'A line{said} connects "{first}" and "{last}".'


# --- lines ---------------------------------------------------------------


@dataclass
class End:
    point: tuple[float, float]
    tip: bool
    said: str | None  # the text of the shape that it touches; empty if there is none, None if that is not clear


@dataclass(eq=False)
class Line:
    shape: Shape
    ends: tuple[End, End]

    def far(self, point: tuple[float, float]) -> float:
        if not self.shape.placed:
            return math.inf
        return apart(self.shape, point) if self.shape.straight else min(math.dist(x.point, point) for x in self.ends)

    def crosses(self, other: "Line") -> bool:
        def side(line, point):
            (a, b), (c, d) = (x.point for x in line.ends)
            return (c - a) * (point[1] - b) - (d - b) * (point[0] - a) > 0

        return all(side(x, y.ends[0].point) != side(x, y.ends[1].point) for x, y in ((self, other), (other, self)))


@dataclass
class Net:
    """Lines that branch off each other."""

    lines: list[Line]
    joints: list[tuple[tuple[float, float], list[Line]]]  # where they meet, and which


def ended(x: Shape, group: list[Shape], solid: list[Shape], names: dict[int, str]) -> Line:
    others = [y for y in group if y.line and y is not x and y.placed]
    ends = []
    for n, number in enumerate(x.attached):
        known = [y for y in solid if number and y.number == number]
        if len(known) == 1:
            said = names[id(known[0])] or None
        else:
            said = touched(x, n, others, solid, names) if x.placed else None
        ends.append(End(at(x.box, n, n), x.tips[n], said))
    return Line(x, tuple(ends))


def nets(lines: list[Line]) -> list[Net]:
    joints: list[tuple[tuple[float, float], list[Line]]] = []
    for x in lines:
        for end in x.ends:
            if end.said != "":
                continue
            far = [(y.far(end.point), y) for y in lines]
            here = next((h for n in (TOUCHES, NEAR) if len(h := [y for d, y in far if d <= n]) > 1), [])
            if here and not any(math.dist(end.point, p) <= (NEAR if old == here else TOUCHES) for p, old in joints):
                joints.append((end.point, here))
    owner = {id(x): id(x) for _, here in joints for x in here}
    for _, here in joints:
        old = {owner[id(x)] for x in here}
        owner = {k: min(old) if v in old else v for k, v in owner.items()}
    return [
        Net([x for x in lines if owner.get(id(x)) == n], [x for x in joints if owner[id(x[1][0])] == n])
        for n in dict.fromkeys(owner.values())
    ]


def branching(net: Net, lines: list[Line]) -> str:
    """What lines say together, if that is clear. If one of them is not, something would be missing."""

    def loose(end):
        return end.said is None or (end.said == "" and all(math.dist(end.point, p) > NEAR for p, _ in net.joints))

    if any(loose(end) for x in net.lines for end in x.ends):
        return ""
    for x in net.lines:
        met = [y for _, here in net.joints if x in here for y in here]
        for y in lines:
            if y in met or y is x:
                continue
            if x.shape.straight and y.shape.straight and x.crosses(y):
                return ""
            if y not in net.lines and any(end.said == "" and x.far(end.point) <= GAP for end in y.ends):
                return ""  # it probably belongs to them
    if sum(len(here) for _, here in net.joints) != len(net.lines) + len(net.joints) - 1:
        return ""  # they go around something, so they are a frame or a table
    ends = sorted((end for x in net.lines for end in x.ends if end.said), key=lambda x: x.point)
    texts = list(dict.fromkeys(x.said for x in ends))
    if len(texts) < 2:
        return ""
    to = [x for x in texts if any(end.tip for end in ends if end.said == x)]
    both = {x.ends[n].said for x in net.lines for n in (0, 1) if x.ends[n].tip and x.ends[1 - n].tip}
    away = [x for x in texts if x in both or any(not end.tip for end in ends if end.said == x)]
    if not to and any(end.tip for x in net.lines for end in x.ends):
        return ""  # an arrow that points at a line may only explain it
    if not away:
        return ""  # where the arrows come from is not clear
    if len(texts) == 2:
        return sentence(texts[0] in to, texts[1] in to, *texts)
    if to and away and not set(to) & set(away):
        return f"Branching arrows go from {listed(away)} to {listed(to)}."
    first, *rest = sorted(ends, key=lambda x: x.point[1])
    levels = [x.point[1] for x in rest]
    top = first.said not in {x.said for x in rest} and levels[0] - first.point[1] > max(levels[-1] - levels[0], TOUCHES)
    return f"Branching lines connect {listed(texts)}{f', with "{first.said}" at the top' if top else ''}."


def listed(texts: list[str]) -> str:
    quoted = [f'"{x}"' for x in texts]
    return " and ".join([", ".join(quoted[:-1]), quoted[-1]] if len(quoted) > 1 else quoted)


def label(shape: Shape, solid: list[Shape]) -> str:
    """Its text, or that of the only text box in it."""
    if shape.said:
        return shape.said
    inside = {x.said for x in solid if x is not shape and x.said and holds(shape, x)}
    return inside.pop() if len(inside) == 1 else ""


def holds(outer: Shape, inner: Shape) -> bool:
    return inner.placed and all(outside(outer, x) <= TOUCHES for x in inner.corners())


def leaves(line: Shape, shape: Shape, end: tuple[float, float], other: tuple[float, float]) -> bool:
    """Whether a line leads away from a shape, and does not run along its edge like a rule."""
    long = math.dist(end, other)
    if not line.straight or not long or outside(shape, end) < -TOUCHES:
        return True
    step = min(NEAR, long / 2)
    further = end[0] + (other[0] - end[0]) * step / long, end[1] + (other[1] - end[1]) * step / long
    return outside(shape, further) - outside(shape, end) > step / 10  # 6 degrees


def apart(line: Shape, point: tuple[float, float]) -> float:
    (a, b), (c, d) = at(line.box, 0, 0), at(line.box, 1, 1)
    long = (c - a) ** 2 + (d - b) ** 2
    part = min(max(((point[0] - a) * (c - a) + (point[1] - b) * (d - b)) / long, 0), 1) if long else 0
    return math.dist(point, (a + part * (c - a), b + part * (d - b)))


def touched(line: Shape, n: int, others: list[Shape], solid: list[Shape], names: dict[int, str]) -> str | None:
    """The text of the shape that an end of a line touches or points at. Empty if there is none, or another line.
    None if there are several, or one without a text."""
    point, other = at(line.box, n, n), at(line.box, 1 - n, 1 - n)
    far = [(outside(x, point), x) for x in solid if x.placed and leaves(line, x, point, other)]

    def close(limit):
        return {names[id(x)] for d, x in far if abs(d) <= limit}

    if found := close(TOUCHES):
        return (found.pop() or None) if len(found) == 1 else None
    here = [(x, m) for x in others for m in (0, 1) if math.dist(point, at(x.box, m, m)) <= TOUCHES]
    if any(x.straight and apart(x, point) <= TOUCHES and not any(x is y for y, _ in here) for x in others):
        return ""  # it branches off another line, whatever is close to it
    if found := close(NEAR):
        # Lines can meet just before a shape. Without an arrowhead, it can be either that or a bend.
        if here and not line.tips[n] and not any(x.tips[m] for x, m in here):
            return None
        return (found.pop() or None) if len(found) == 1 else None
    if not here:
        # The edge of a rhomboid, for example, is inside of its box. A shape around others is only their background.
        within = [x for d, x in far if d < 0]
        if len(within) == 1 and not any(holds(within[0], x) for x in solid if x is not within[0]):
            return names[id(within[0])] or None
    return aimed([(line, n), *here], others, far, names)


def aimed(ends: list[tuple[Shape, int]], others: list[Shape], far: list, names: dict[int, str]) -> str:
    """The text of the shape that arrows stop shortly before or start shortly after, if nothing else is as close."""
    line, n = ends[0]
    point = at(line.box, n, n)
    near = sorted(((d, names[id(x)], x) for d, x in far if d > 0), key=lambda x: x[0])
    if not near or near[0][0] > GAP or not any(any(x.tips) for x, _ in ends):
        return ""
    gap, said, shape = near[0]
    if any(d < 2 * gap and text != said for d, text, _ in near):
        return ""
    for x in others:  # it may belong to these, unless they are arrows to or from the same place
        ends_here = any(math.dist(point, at(x.box, m, m)) <= gap and x.tips[m] == line.tips[n] for m in (0, 1))
        if not ends_here and x.straight and apart(x, point) <= gap:
            return ""
    hits = 0
    for x, m in ends:
        (a, b), (c, d) = at(x.box, m, m), at(x.box, 1 - m, 1 - m)
        long = math.dist((a, b), (c, d))
        ahead = [gap * k / 4 / long for k in range(4, 9)] if long > gap and x.straight else []
        hits += any(outside(shape, (a + (a - c) * k, b + (b - d) * k)) <= TOUCHES for k in ahead)
    # Of several arrows from one place, two are enough. The two parts of a bend do not both point at the same shape.
    return said if hits >= min(2, len(ends)) else ""
