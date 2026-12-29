"""Checks, without AI, for links that point at missing files, headings or web pages."""

from __future__ import annotations

import http.client
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .load import HTML_SUFFIXES, TEXT_SUFFIXES, USER_AGENT, Doc, headings, unfenced

# A missing target counts as a file only with one of these; "releases/v1.2" is a route.
FILE_SUFFIXES = (
    TEXT_SUFFIXES
    | (HTML_SUFFIXES - {".html"})
    | {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".svg",
        ".webp",
        ".pdf",
        ".zip",
        ".gz",
        ".csv",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".xml",
        ".ini",
        ".cfg",
        ".conf",
        ".ipynb",
        ".py",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".sh",
        ".ps1",
        ".rb",
        ".go",
        ".rs",
        ".java",
        ".c",
        ".h",
        ".cpp",
        ".cs",
        ".php",
        ".sql",
        ".css",
    }
)


@dataclass
class BrokenLink:
    doc: str
    line: int
    target: str
    reason: str


def slug(title: str) -> str:
    title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title)
    title = re.sub(r"<[^>]+>|[`*]", "", title).strip().lower()
    return re.sub(r"[^\w\- ]", "", title).replace(" ", "-")


def _anchors(doc: Doc) -> set[str]:
    out: set[str] = set()
    for _, _, title in headings(doc.lines, doc.kind):
        explicit = re.search(r"\{:?[^{}]*#([\w\-.:]+)[^{}]*\}\s*$", title)
        if explicit:
            out.add(explicit[1].lower())
            title = title[: explicit.start()]
        base = s = slug(title)
        n = 0
        while s in out:
            n += 1
            s = f"{base}-{n}"
            out.add(f"{base}_{n}")  # MkDocs style
        out.add(s)
    out |= {m.lower() for m in re.findall(r"""(?:id|name)=["']([^"']+)["']""", doc.text)}
    return out


def checkable(doc: Doc) -> bool:
    """Rendered pages lose their anchors in conversion, so only local source files qualify."""
    return doc.path is not None and doc.path.suffix.lower() in (".md", ".markdown", ".mdx", ".rst", ".adoc")


_RST_CODE = r"\s*\.\. (?:code|code-block|sourcecode|parsed-literal|literalinclude|highlight|raw|math|prompt|doctest)::"


def _prose(doc: Doc) -> Iterator[tuple[int, str]]:
    """(line, text) outside code, without inline code."""
    literal = None  # indentation of what introduced a reStructuredText literal block
    for i, line in unfenced(doc.lines, doc.kind):
        if doc.kind == "rst":
            indent = len(line) - len(line.lstrip())
            if literal is not None:
                if not line.strip() or indent > literal:
                    continue
                literal = None
            directive = re.match(r"\s*\.\. ", line)
            if re.match(_RST_CODE, line) or (not directive and line.rstrip().endswith("::")):
                literal = indent
            line = re.sub(r"``.*?``", "", line)
        elif doc.kind == "adoc":
            if line.startswith("//"):
                continue
            line = re.sub(r"`[^`]*`", "", line)
        else:
            line = re.sub(r"`[^`]*`", "", line)
        yield i + 1, line


def targets(doc: Doc) -> Iterator[tuple[int, str, str]]:
    """(line, kind, target) of every link. The kind is "link", "doc" (a Sphinx page) or "xref" (AsciiDoc)."""
    for n, line in _prose(doc):
        if doc.kind == "rst":
            found = [("doc", a or b) for a, b in re.findall(r":doc:`(?:[^`<]*<([^`<>]+)>|([^`<>]+))`", line)]
            found += [("link", x) for x in re.findall(r":download:`(?:[^`<]*<)?([^`<>\s]+)>?`", line)]
            found += [("link", x) for x in re.findall(r"<([^<>`\s]+)>`__?(?!\w)", line)]
            found += [("link", x) for x in re.findall(r"^\s*\.\. _(?:`[^`]+`|(?:[^:`\\]|\\.)+):\s+(\S+)\s*$", line)]
            # name_ refers to another target
            found = [(k, x) for k, x in found if not x.endswith("_") and "|" not in x]
        elif doc.kind == "adoc":
            found = [("link", x) for x in re.findall(r"\blink:([^\s\[\]]+)\[", line)]
            found += [("link", x) for x in re.findall(r"(?<![:\w])(https?://[^\s\[\]<>]+)\[", line)]
            found += [("xref", x) for x in re.findall(r"\bxref:([^\s\[\]]+)\[", line)]
            found += [("xref", x.strip()) for x in re.findall(r"<<([^<>,]+)(?:,[^<>]*)?>>", line)]
            found = [(k, x) for k, x in found if "{" not in x]
        else:
            found = [("link", x) for x in re.findall(r"(?<!!)\[[^\]]*\]\(<?((?:[^()\s>]|\([^()\s]*\))+)", line)]
            found += [
                ("link", x) for x in re.findall(r"""^ {0,3}\[(?!\^)[^\]]+\]:\s*<?([^\s>]+)>?\s*(?:["'(].*)?$""", line)
            ]
            found += [("link", x) for x in re.findall(r"<(https?://[^\s<>]+)>", line)]
        for kind, target in dict.fromkeys(found):
            yield n, kind, target


def _page(path: Path, target: str) -> bool | None:
    """Whether the page of a Sphinx :doc: role exists. None if that cannot be told."""
    if ":" in target:  # another project
        return None
    base = path.parent
    if target.startswith("/"):
        base = next((p for p in path.parents if (p / "conf.py").exists()), None)
        if base is None:
            return None
    page = base / target.lstrip("/")
    return any(Path(f"{page}{x}").exists() for x in (*TEXT_SUFFIXES, ".ipynb"))


def _source(dest: Path) -> Path | None:
    """The source file of a page that is linked by its extensionless or .html route."""
    if dest.suffix.lower() in HTML_SUFFIXES or dest.suffix.lower() in FILE_SUFFIXES:
        pages = [dest.with_suffix(x) for x in (".md", ".rst", ".adoc")]
    else:
        pages = [Path(f"{dest}{x}") for x in (".md", ".rst", ".adoc")]
    return next((p for p in pages if p.exists()), None)


def check_links(docs: list[Doc]) -> list[BrokenLink]:
    out = []
    local = {d.path.resolve(): d for d in docs if checkable(d)}
    anchors = {p: _anchors(d) for p, d in local.items() if d.kind == "md"}
    for path, doc in local.items():
        for n, kind, target in targets(doc):
            if kind == "doc":
                if _page(path, target.strip()) is False:
                    out.append(BrokenLink(doc.name, n, target, "page does not exist"))
                continue
            if re.match(r"[a-z][a-z0-9+.\-]*:|//|/|\{", target, re.I):
                continue
            file, _, frag = target.partition("#")
            file = urllib.parse.unquote(file.split("?")[0])
            base = path.parent
            if kind == "xref":
                if Path(file).suffix.lower() not in FILE_SUFFIXES or re.search(r"[:@$]", file):
                    continue  # an anchor, or a page of another Antora component
                # Antora counts from the pages folder of the module, unless the path starts with a dot.
                module = next((p for p in path.parents if p.parent.name == "modules"), None)
                if module and (module / "pages").is_dir() and not file.startswith("."):
                    base = module / "pages"
            try:
                dest = (base / file).resolve() if file else path
                exists = dest.exists()
            except (OSError, ValueError):  # a name that no file can have
                out.append(BrokenLink(doc.name, n, target, "file does not exist"))
                continue
            if not exists:
                source = _source(dest)
                if source:
                    dest = source
                elif dest.suffix.lower() in FILE_SUFFIXES:
                    out.append(BrokenLink(doc.name, n, target, "file does not exist"))
                    continue
                else:
                    continue
            if frag and dest in anchors and urllib.parse.unquote(frag).lower() not in anchors[dest]:
                out.append(BrokenLink(doc.name, n, target, "no such heading"))
    return out


def _public(url: str) -> bool:
    """Leaves out examples, templates, and addresses in the user's own network."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or parts.username is not None or re.search(r"[{}<>$|\\]", url):
        return False
    if "." not in host or re.fullmatch(r"[\d.]+", host) or ":" in host:
        return False
    return not re.search(r"(^|\.)(example\.(com|org|net)|example|test|invalid|local|localhost|internal|lan)$", host)


class _PublicOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, newurl) if _public(newurl) else None


_open = urllib.request.build_opener(_PublicOnly).open


def _status(url: str) -> int | str:
    """HTTP status, or why there is none."""
    result: int | str = ""
    for method in ("HEAD", "GET"):  # some servers answer HEAD wrongly
        request = urllib.request.Request(
            urllib.parse.quote(url, safe="%/:=&?~#+!$,;'@()*[]"), method=method, headers={"User-Agent": USER_AGENT}
        )
        try:
            with _open(request, timeout=15) as r:
                return r.status
        except urllib.error.HTTPError as e:
            result = e.code
            e.close()
        except (OSError, ValueError, http.client.HTTPException) as e:
            result = str(getattr(e, "reason", "") or e) or type(e).__name__
    return result


def check_urls(docs: list[Doc], log=lambda msg: None) -> list[BrokenLink]:
    """Request the linked web addresses. Only 404 and 410 count as broken: sites also refuse programs."""
    places: dict[str, list[tuple[str, int, str]]] = {}
    for doc in filter(checkable, docs):
        for n, _, target in targets(doc):
            if _public(target):
                places.setdefault(target.split("#")[0].replace("&amp;", "&"), []).append((doc.name, n, target))
    log(f"requesting {len(places)} web addresses")
    out = []
    with ThreadPoolExecutor(8) as pool:
        for url, status in zip(places, pool.map(_status, places), strict=True):
            if status in (404, 410):
                out += [BrokenLink(*place, f"the site answers {status}") for place in places[url]]
            elif not isinstance(status, int) or status >= 400:
                log(f"could not check {url} ({status})")
    return out
