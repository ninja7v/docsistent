"""The pictures that a document links to, as text formats do: files beside it, or addresses if it comes from the web.

What is found here is sent to the AI provider, and somebody else may have written the document. So files have to be in
the same project, and pages from the internet cannot name pictures in the user's own network.
"""

from __future__ import annotations

import base64
import binascii
import re
import threading
import urllib.parse
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from pathlib import Path
from textwrap import shorten

from .document import Doc
from .formats.isolated import convert
from .load import LoadError, excluded, fetch
from .safe import join

MOST_BYTES = 3_500_000  # what models accept, as it is a third more when sent as text
# What is downloaded for each picture that may be read. Most are icons, but that only shows afterwards.
DOWNLOADS_EACH = 20
BYTES_EACH = 10_000_000
MOST_SVG = 3_000_000
SITE_FOLDERS = ("", "static", "public")  # where the generators of sites look for /images/a.png
SUFFIXES = ("", ".png", ".jpg", ".jpeg")  # LaTeX leaves them out


class Missing(Exception):
    """Why there is no picture."""


def pictures(docs: Iterable[Doc], most: int) -> list[dict]:
    """The arguments of a `Picture` for each. Those that cannot be had tell why. `most` of them may be read, which also
    limits the downloads."""
    found = [(doc, n, target) for doc in docs for n, target in doc.markup.images(doc.lines) if not doc.badge(target)]
    urls = {}
    for doc, _, target in found:
        if doc.url and (url := _address(doc, target)):
            urls.setdefault(url, doc)
    answers = _downloads(urls, most)
    shared = _shared_folders(docs)
    out = []
    kept: dict[bytes, bytes] = {}  # one copy of each, however often it is linked
    for doc, n, target in found:
        name = "inline image" if target.startswith("data:") else unescape(target)
        x = {"doc": doc.name, "part": doc.source_line(n), "line": n, "name": name, "data": b""}
        x |= {"alt": _description(doc.lines[n - 1], target), "around": _around(doc, n)}
        try:
            url = _address(doc, target) if doc.url else None
            data = answers[url] if url else _local(doc, target, shared)
            if isinstance(data, Missing):
                raise data
            data = x["data"] = kept.setdefault(data, data)
            if _is_svg(data) and len(data) > MOST_SVG:
                raise Missing("too large to read")
            if _is_svg(data):
                x |= _labels(data)
        except Missing as e:
            x["why_not"] = str(e)
        out.append(x)
    _add_connections([x for x in out if x.get("certain")])
    return out


def _address(doc: Doc, target: str) -> str | None:
    if target == "inline-svg" or target.startswith("data:") or target in doc.inline:
        return None
    try:
        url = urllib.parse.urljoin(doc.url, unescape(target)).split("#")[0]
        return url if urllib.parse.urlsplit(url).scheme in ("http", "https") else None
    except ValueError:
        return None


def _downloads(urls: dict[str, Doc], most: int) -> dict[str, bytes | Missing]:
    left, running, change = most * BYTES_EACH, 0, threading.Condition()
    over = Missing("not downloaded: too many or too large pictures; a higher --max-images allows more")

    def one(url: str) -> bytes | Missing:
        nonlocal left, running
        with change:  # sets aside the most that it can take, as others download at the same time
            change.wait_for(lambda: left > MOST_BYTES or not running)
            if left <= 0:
                return over
            aside = used = min(left, MOST_BYTES + 1)
            left -= aside
            running += 1
        try:
            data, used = _download(url, urls[url], aside - 1)
            return over if isinstance(data, Missing) and used >= aside <= MOST_BYTES else data
        finally:
            with change:
                left += aside - used
                running -= 1
                change.notify_all()

    first = list(urls)[: most * DOWNLOADS_EACH]
    with ThreadPoolExecutor(8) as pool:
        return dict.fromkeys(urls, over) | dict(zip(first, pool.map(one, first), strict=True))


def _download(url: str, doc: Doc, limit: int) -> tuple[bytes | Missing, int]:
    """The picture, and how many bytes were downloaded for it. That is one more than the limit if it is too large."""
    # Only a server that the user named themselves may be in the own network, not what its pages lead to.
    own = doc.own and urllib.parse.urlsplit(url).netloc == urllib.parse.urlsplit(doc.url).netloc
    try:
        data = fetch(url, own, limit)[0]
        return data, len(data)
    except LoadError as e:
        return Missing(f"it cannot be downloaded: {e}"), e.received


def _local(doc: Doc, target: str, shared: list[Path]) -> bytes:
    """The content of a picture that is a file, or in the document itself."""
    data = doc.inline.get(target, target)
    if data.startswith("data:"):
        head, _, body = data.partition(",")
        try:
            body = urllib.parse.unquote_to_bytes(body)
            return base64.b64decode(b"".join(body.split())) if head.endswith(";base64") else body
        except binascii.Error as e:
            raise Missing("it is damaged") from e
    if target == "inline-svg":
        raise Missing("a drawing in the page, of which only the texts are compared")
    if target.startswith("{"):
        raise Missing("its address is only filled in when the site is built")
    if not doc.path or re.match(r"[a-z][a-z0-9+.\-]+:|//", target, re.I):
        raise Missing("it is on the web, and only looked at for documents that are there too")
    file = _file(doc, urllib.parse.unquote(re.split(r"[?#]", unescape(target))[0]), shared)
    try:
        if file.stat().st_size > MOST_BYTES:
            raise Missing("too large to send")
        return file.read_bytes()
    except OSError as e:
        raise Missing("it cannot be read") from e


def _shared_folders(docs: list[Doc]) -> list[Path]:
    """Where the files of a LaTeX text look for pictures: often only the main file tells."""
    return [join(d.path.parent, x) for d in docs if d.path for x in d.markup.shared_folders(d.lines) if _relative(x)]


def _relative(target: str) -> bool:
    try:
        return bool(join(Path(), target))
    except ValueError:
        return False


def _file(doc: Doc, target: str, shared: list[Path]) -> Path:
    root = (doc.root or doc.path.parent).resolve()
    folders = [doc.path.parent]
    above = [x for x in doc.path.resolve().parents if x.is_relative_to(root)]
    if doc.markup.counts_from_main_file:  # which is in one of the folders above
        folders += [*shared, *above]
    folders += [x.parent / y for x in above if x.name == "pages" for y in doc.markup.picture_folders]
    if target.startswith("/"):  # counted from the folder of the site, which is one of those above
        folders = [x / y for x in above for y in SITE_FOLDERS]
        target = target.lstrip("/")
    outside = False
    for folder in folders:
        for suffix in SUFFIXES:
            try:
                file = join(folder, target + suffix).resolve()
                if not file.is_relative_to(root):
                    outside = True
                elif file.is_file():
                    parts = file.relative_to(root).parts  # the patterns count from a folder that is not known here
                    if any(excluded(doc.exclude, "/".join(parts[n:])) for n in range(len(parts))):
                        raise Missing("left out by --exclude")
                    return file
            except (OSError, ValueError):  # not relative, or a name that no file can have
                continue
    raise Missing(f"it is outside of {root}" if outside else "there is no such file")


def _description(line: str, target: str) -> str:
    for m in re.finditer(r"(?=(!\[((?:[^\[\]]|\[[^\]]*\])*)\]\(<?))", line):  # also one within another
        if line.startswith(target, m.end(1)):
            return m[2]
    named = re.findall(r"!\[((?:[^\[\]]|\[[^\]]*\])*)\](?!\()", line)
    if target not in line and len(named) == 1:
        return named[0]
    tag = next((x for x in re.findall(r"<img\b[^>]*", line, re.I) if target in x), "")
    m = re.search(r"""\salt=(?:"([^"]*)"|'([^']*)')""", tag)
    return unescape(m[1] or m[2] or "") if m else ""


def _around(doc: Doc, n: int) -> list[str]:
    before = [x for x in doc.lines[max(n - 12, 0) : n] if x.strip()][-3:]
    after = [x for x in doc.lines[n : n + 12] if x.strip()][:3]
    title = " > ".join(doc.heading_path(n))
    texts = [re.sub(r"\(data:[^)]*\)", "", x) for x in before + after]
    return [x for x in [title, *(shorten(x, 500) for x in texts)] if x]


# --- SVG -----------------------------------------------------------------


def _is_svg(data: bytes) -> bool:
    return bool(re.match(rb"\s*(?:\xef\xbb\xbf)?\s*<(?:svg|\?xml|!)", data)) and b"<svg" in data[:5000]


def _labels(data: bytes) -> dict:
    """Models cannot look at an SVG file, but its texts can be compared."""
    from bs4 import BeautifulSoup

    data = re.sub(rb"<(/?)(?:ns\d+|svg|html):", rb"<\1", data)  # some programs write <svg:text>
    soup = BeautifulSoup(re.sub(rb"<\?xml[^<>]*>", b"", data), "html.parser")
    for x in soup(["style", "script", "title", "desc", "metadata", "defs"]):
        x.decompose()
    full = bool(soup("foreignobject"))  # diagram editors store each text again for old viewers, but shortened
    for x in soup(["br", "p", "div", "li", "tr", "td", "tspan"]):  # others only change the look, also inside a word
        x.insert_before(" ")
        x.insert_after(" ")
    texts = [" ".join(re.sub("[\u200b\ufeff]", "", x.get_text()).split()) for x in soup(["text", "foreignobject"])]
    texts = [x for x in dict.fromkeys(texts) if re.search(r"\w", x) and not (full and x.endswith("..."))]
    texts = [
        x for x in texts if not re.match(r"Text is not SVG|\[Not supported by viewer\]|Viewer does not support", x)
    ]
    if len(texts) < 2:
        return {"why_not": "an SVG drawing with hardly any text, which models cannot read"}
    rows, size = [[]], 0
    for x in texts[:300]:
        if size > 600:
            rows, size = [*rows, []], 0
        rows[-1].append(f'"{shorten(x, 300)}"')
        size += len(x)
    return {
        "statements": [f"It has the texts {', '.join(row)}." for row in rows if row],
        "certain": True,
        "why_not": "an SVG drawing, of which only the texts are compared",
    }


def _add_connections(drawings: list[dict]) -> None:
    """Adds what the lines connect, where that is clear."""

    def read(data: bytes) -> dict:
        try:
            return convert("svg", data)
        except ValueError:  # its texts are still of use
            return {"statements": [], "unclear": 0}

    different = list(
        {x["data"]: None for x in drawings if re.search(rb"<(?:\w+:)?(?:path|line|polyline)\b", x["data"])}
    )
    with ThreadPoolExecutor(4) as pool:
        found = dict(zip(different, pool.map(read, different), strict=True))
    for x in drawings:
        answer = found.get(x["data"])
        if not answer:
            continue
        x["statements"] = x["statements"] + answer["statements"]
        if n := answer["unclear"]:
            lines = f"{n} of its lines connect" if n > 1 else "one of its lines connects"
            x["why_not"] = f"an SVG drawing, of which it is not clear what {lines}"
        elif answer["statements"]:
            x["why_not"] = ""
