"""What anydoc gets wrong in OpenDocument files."""

import re
import xml.etree.ElementTree as ET

from archive import rewritten

URN = "urn:oasis:names:tc:opendocument:xmlns:"
OFFICE, TEXT, DRAW = (f"{{{URN}{x}:1.0}}" for x in ("office", "text", "drawing"))
LINK = "{http://www.w3.org/1999/xlink}href"
MARK = "\U0010fffd"  # before the title of a heading in a list; a character for private use


def prepared(body: bytes) -> bytes:
    return rewritten(body, lambda name, data: _content(data) if name == "content.xml" else data)


def _content(data: bytes) -> bytes:
    root = ET.fromstring(data)
    for e in list(root.iter()):
        _remove_comments(e)
        if e.tag == f"{TEXT}numbered-paragraph":  # left out with its text, unlike a section
            e.tag = f"{TEXT}section"
        if e.tag.startswith(DRAW) and e.tag != f"{DRAW}text-box":
            for p in e.findall(f"{TEXT}p"):  # the text of a shape would touch the words around it
                p.text = f" {p.text or ''}"
                ET.SubElement(p, f"{TEXT}s")
        if e.tag == f"{DRAW}image" and e.get(LINK, "").startswith(("../", "/")):
            e.set(LINK, "file:///" + e.get(LINK).lstrip("./"))  # beside the document; only named, never opened
    for text in root.iter(f"{OFFICE}text"):
        for i, e in enumerate(text):
            if e.tag.startswith(DRAW):  # what is fixed to a page and not to a paragraph is left out
                text[i] = ET.Element(f"{TEXT}p")
                text[i].append(e)
        _mark_headings(text, False)
    return ET.tostring(root)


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
