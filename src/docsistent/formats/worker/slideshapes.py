"""The shapes of a PowerPoint slide, for what the lines between them connect."""

import xml.etree.ElementTree as ET

from diagrams import FALLBACK, NOWHERE, SAME, A, Diagram, Matrix, Shape, explain, inside, live, shape, texts, then, unit

P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


def connected(slide: ET.Element) -> Diagram:
    out, tree = Diagram(), slide.find(f"{P}cSld/{P}spTree")
    found = list(shapes(tree, SAME)) if tree is not None else []
    if texts(found) > 1:
        explain(found, out)
    return out


def text(x: ET.Element) -> str:
    body = x.find(f"{P}txBody")
    paragraphs = body.findall(f"{A}p") if body is not None else []
    lines = ["".join(t.text or "" if t.tag == f"{A}t" else " " for t in live(p) if t.tag in SAID) for p in paragraphs]
    return " ".join(" ".join(lines).split())


SAID = (f"{A}t", f"{A}br")


def shapes(e: ET.Element, around: Matrix):
    """All that can be seen on it, also in groups. Images and tables are shapes without a text of their own."""
    for x in e:
        about = x.find(f"*/{P}cNvPr")
        if about is not None and about.get("hidden") in ("1", "true"):
            continue
        number = about.get("id") if about is not None else None
        if x.tag in (f"{P}sp", f"{P}cxnSp", f"{P}pic"):
            one = shape(x, x.find(f"{P}spPr"), around, number, text(x))
            one.line |= x.tag == f"{P}cxnSp"
            yield one
        elif x.tag == f"{P}graphicFrame":
            place = x.find(f"{P}xfrm")
            yield Shape(then(around, unit(place)) if place is not None else NOWHERE, number=number)
        elif x.tag == f"{P}grpSp":
            yield from shapes(x, inside(x.find(f"{P}grpSpPr"), around))
        elif x.tag != FALLBACK:
            yield from shapes(x, around)
