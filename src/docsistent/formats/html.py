"""HTML, converted to Markdown."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .base import Content, Format, decode, split_lines
from .markdown import MARKDOWN

if TYPE_CHECKING:  # loaded when a page is read, as it takes longer than all the rest
    from bs4 import BeautifulSoup


class Html(Format):
    suffixes = (".html", ".htm")
    media_types = ("text/html", "application/xhtml+xml")
    converted = True

    def read(self, body, charset=None):
        if not charset:
            meta = re.search(rb"""<meta[^>]+charset=["']?([\w\-]+)""", body[:4096], re.IGNORECASE)
            charset = meta[1].decode() if meta else None
        return convert(decode(body, charset))


def _mark_lines(soup: BeautifulSoup) -> None:
    """Put an invisible source line number in front of every line of text."""
    from bs4 import NavigableString, Tag

    line = 1
    for node in list(soup.descendants):
        if isinstance(node, Tag):
            line = node.sourceline or line
            continue
        if (
            type(node) is NavigableString
            and node.strip()
            and not (
                node.parent.name == "a" and node.strip() == node.parent.get("href")  # would stop being an autolink
            )
        ):
            marked = [
                re.sub(r"\S", lambda m, n=n: f"\ue000{n}\ue001{m[0]}", x, count=1)
                for n, x in enumerate(node.split("\n"), line)
            ]
            node.replace_with(NavigableString("\n".join(marked)))
        line += node.count("\n")


def _describe_images(soup: BeautifulSoup) -> dict[str, str]:
    """Replace pictures by Markdown images, so that their description and any text in a diagram are read.

    Returns those that are in the page itself.
    """
    from bs4 import NavigableString

    inline = {}

    def put(tag, text, target):
        text = re.sub(r"\s+", " ", text).strip().replace("[", "(").replace("]", ")")
        tag.replace_with(NavigableString(f"\ue000{tag.sourceline or 1}\ue001![{text}]({target})"))

    for tag in soup.find_all("svg"):
        labels = [re.sub(r"\ue000\d+\ue001", "", x.get_text(" ", strip=True)) for x in tag(["text", "foreignobject"])]
        if any(labels):
            put(tag, "; ".join(x for x in labels if x), "inline-svg")
        else:
            tag.decompose()  # an icon
    for tag in soup.find_all("img"):
        src = tag.get("data-src") or tag.get("src") or ""
        dot = {tag.get("width"), tag.get("height")} & {"0", "1"}  # it only tells the sender that a mail was opened
        if tag.get("alt") == "" or not src or dot:  # an empty description marks decoration
            tag.decompose()
        else:
            target = re.sub(r"\s", "%20", src.strip())
            if src.startswith("data:"):
                target = f"inline-image-{len(inline) + 1}"
                inline[target] = src
            put(tag, tag.get("alt", ""), target)
    return inline


def convert(html: str, whole: bool = False) -> Content:
    """`whole` is for mails: there, nothing is navigation or belongs to the site around the text."""
    from bs4 import BeautifulSoup
    from markdownify import markdownify

    soup = BeautifulSoup(re.sub("[\ue000\ue001]", "", html), "html.parser")
    links = [a["href"] for a in soup.find_all("a", href=True)]  # before the navigation is removed
    _mark_lines(soup)
    for tag in soup(
        ["script", "style"] if whole else ["script", "style", "nav", "footer", "noscript", "button", "form"]
    ):
        tag.decompose()
    for tag in soup.select("a.headerlink, a.anchor"):
        tag.decompose()
    inline = _describe_images(soup)

    def size(c):
        return len(re.sub(r"\ue000\d+\ue001", "", c.get_text(strip=True)))

    candidates = [soup.select_one("main")]
    if len(soup.select("article")) == 1:  # one of several articles is only part of the page
        candidates.append(soup.select_one("article"))
    candidates += [soup.select_one("[role=main]"), soup.select_one("body")]
    # Some sites have an empty <main>; fall through to something with content.
    full = size(soup) or 1
    root = soup if whole else next((c for c in candidates if c and size(c) > 0.2 * full), soup)
    try:
        md = markdownify(
            str(root), heading_style="ATX", escape_underscores=False, escape_asterisks=False, escape_misc=False
        )
    except RecursionError:  # elements in each other hundreds of times, as in long chains of replies
        md = root.get_text("\n")
    lines, linemap, last = [], [], 1
    for x in split_lines(md.strip()):
        mark = re.search(r"\ue000(\d+)\ue001", x)
        last = int(mark[1]) if mark else last
        x = re.sub(r"\ue000\d+\ue001", "", x).rstrip()
        if x or (lines and lines[-1]):
            lines.append(x)
            linemap.append(last)
    return Content(lines, MARKDOWN, links, linemap, inline=inline)


HTML = Html()
