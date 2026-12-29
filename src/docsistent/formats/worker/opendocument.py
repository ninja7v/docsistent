"""What anydoc gets wrong in OpenDocument files."""

import io
import re
import xml.etree.ElementTree as ET
import zipfile

from archive import MARK, read, rewritten
from slides import start

URN = "urn:oasis:names:tc:opendocument:xmlns:"
OFFICE, TEXT, DRAW, SHOW, STYLE, TABLE = (
    f"{{{URN}{x}:1.0}}" for x in ("office", "text", "drawing", "presentation", "style", "table")
)
LINK = "{http://www.w3.org/1999/xlink}href"
PAGES = f"{OFFICE}body/{OFFICE}presentation/{DRAW}page"
CHROME = ("header", "footer", "date-time", "page-number")  # classes of what is on every page
OTHER_SHAPES = {f"{DRAW}{x}" for x in ("circle", "polyline", "regular-polygon", "measure")}


def prepared(body: bytes) -> bytes:
    return rewritten(body, lambda name, data: _content(data, body) if name == "content.xml" else data)


def slides(body: bytes) -> int:
    """How many there are."""
    return len(_part(body, "content.xml").findall(PAGES))


def _part(body: bytes, name: str) -> ET.Element:
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        return ET.fromstring(read(z, z.getinfo(name)) if name in z.namelist() else b"<none/>")


def _content(data: bytes, body: bytes) -> bytes:
    root = ET.fromstring(data)
    for e in list(root.iter()):
        _remove_comments(e)
        e.text, e.tail = (x and x.replace(MARK, "") for x in (e.text, e.tail))
        if e.tag == f"{TEXT}numbered-paragraph":  # left out with its text, unlike a section
            e.tag = f"{TEXT}section"
        if e.tag.startswith(DRAW) and e.tag != f"{DRAW}text-box":
            for p in e.findall(f"{TEXT}p"):  # the text of a shape would touch the words around it
                p.text = f" {p.text or ''}"
                ET.SubElement(p, f"{TEXT}s")
        if e.tag == f"{DRAW}image" and LINK in e.attrib:
            e.set(LINK, _named(e.get(LINK)))
    for text in root.iter(f"{OFFICE}text"):
        for i, e in enumerate(text):
            if e.tag.startswith(DRAW):  # what is fixed to a page and not to a paragraph is left out
                text[i] = ET.Element(f"{TEXT}p")
                text[i].append(e)
        _mark_headings(text, False)
    pages = root.findall(PAGES)
    if pages:
        looks = _looks(root, _part(body, "styles.xml"))
        listed = set()
        for number, page in enumerate(pages, 1):
            _complete(page, number, looks, listed)
    return ET.tostring(root)


def _named(picture: str) -> str:
    """One beside the document is left out otherwise. It is only named, never opened."""
    return "file:///" + picture.lstrip("./") if picture.startswith(("../", "/")) else picture


def _remove_comments(parent: ET.Element) -> None:
    """Otherwise they stand in the middle of a sentence."""
    kept, after = [], []  # and the text that followed the comments after each kept part
    for e in parent:
        if e.tag != f"{OFFICE}annotation":
            kept.append(e)
            after.append([])
        elif kept:
            after[-1].append(e.tail or "")
        else:
            parent.text = (parent.text or "") + (e.tail or "")
    if len(kept) < len(parent):
        for e, more in zip(kept, after, strict=True):
            e.tail = "".join([e.tail or "", *more])
        parent[:] = kept


def _looks(root: ET.Element, styles: ET.Element) -> dict[tuple, tuple[bool, str | None]]:
    """For the family and name of a style, if it hides a slide and the picture it fills a slide or shape with."""
    pictures = {x.get(f"{DRAW}name"): x.get(LINK) for x in styles.iter(f"{DRAW}fill-image")}
    looks = {}
    for style in root.iter(f"{STYLE}style"):
        for x in style:
            hidden = x.get(f"{SHOW}visibility") == "hidden"
            # A picture that is repeated is only a pattern.
            filled = x.get(f"{DRAW}fill") == "bitmap" and x.get(f"{STYLE}repeat", "repeat") != "repeat"
            picture = pictures.get(x.get(f"{DRAW}fill-image-name")) if filled else None
            if hidden or picture:
                looks[style.get(f"{STYLE}family"), style.get(f"{STYLE}name")] = hidden, picture
    return looks


def _complete(page: ET.Element, number: int, looks: dict, listed: set[str]) -> None:
    """Make anydoc tell where the slide starts and read all of its shapes. `listed` has the pictures already added."""
    hidden, picture = looks.get(("drawing-page", page.get(f"{DRAW}style-name")), (False, None))
    pictures = [picture]
    groups = [page]
    while groups:
        for e in groups.pop():
            if e.tag in (f"{DRAW}g", f"{DRAW}a"):  # a link around shapes
                e.tag = f"{DRAW}g"
                groups.append(e)
            elif e.tag in OTHER_SHAPES:
                e.tag = f"{DRAW}custom-shape"
            elif e.tag == f"{DRAW}frame":
                if e.get(f"{SHOW}class") == "title":
                    for box in e.findall(f"{DRAW}text-box"):
                        box[:] = _paragraphs(box)
                if e.find(f"{TABLE}table") is not None:
                    e[:] = [x for x in e if x.tag != f"{DRAW}image"]  # a picture of the table
            elif e.tag == f"{SHOW}notes":
                _complete_notes(e)
            for family, name in (("graphic", f"{DRAW}style-name"), ("presentation", f"{SHOW}style-name")):
                pictures.append(looks.get((family, e.get(name)), (False, None))[1])
    for x in dict.fromkeys(pictures):
        if x and x not in listed:
            listed.add(x)
            ET.SubElement(ET.SubElement(page, f"{DRAW}frame"), f"{DRAW}image", {LINK: _named(x)})
    title = ET.Element(f"{DRAW}frame", {f"{SHOW}class": "title"})  # anydoc puts titles first
    ET.SubElement(ET.SubElement(title, f"{DRAW}text-box"), f"{TEXT}p").text = start(number, hidden)
    page.insert(0, title)


def _complete_notes(notes: ET.Element) -> None:
    """In notes, anydoc reads every text box, and no other shape."""
    groups = [notes]
    while groups:
        for e in groups.pop():
            if e.tag in (f"{DRAW}g", f"{DRAW}a"):
                groups.append(e)
            elif e.get(f"{SHOW}class") in CHROME:
                e[:] = []
            elif e.tag.startswith(DRAW) and e.tag != f"{DRAW}frame":
                text = ET.Element(f"{DRAW}text-box")
                text[:] = e
                e.tag, e[:] = f"{DRAW}frame", [text]


def _paragraphs(parent: ET.Element) -> list[ET.Element]:
    """Also from lists and headings, which are left out of titles."""
    found = []
    for e in parent:
        if e.tag in (f"{TEXT}p", f"{TEXT}h"):
            e.tag = f"{TEXT}p"
            found.append(e)
        else:
            found += _paragraphs(e)
    return found


def _mark_headings(parent: ET.Element, in_list: bool) -> None:
    for e in parent:
        if e.tag == f"{TEXT}h" and in_list:
            e.text = MARK + (e.text or "")
        elif e.tag in (f"{TEXT}list", f"{TEXT}list-item", f"{TEXT}list-header", f"{TEXT}section"):
            _mark_headings(e, in_list or e.tag == f"{TEXT}list")


def finished(markdown: str) -> str:
    """With the headings that numbering has put in a list as headings: "- Appendix A # 8 Title"."""
    return "\n".join(_heading(x) if MARK in x else x for x in markdown.split("\n"))


def _heading(line: str) -> str:
    before, _, title = line.partition(MARK)
    m = re.fullmatch(r"(.*?)(#{1,6}) (.*?)([*_~]*)", before)
    if not m:
        return before + title
    label = re.split(r"(?:^|\s)-\s+", m[1])[-1].strip()  # the innermost list knows the number
    return " ".join(f"{m[2]} {label or m[3]} {m[4]}{title}".split())
