"""Checks, without AI, for links that point at missing files, headings or web pages."""

from __future__ import annotations

import http.client
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .document import Doc
from .formats import LATEX, SUFFIXES, undefined_labels
from .load import USER_AGENT
from .safe import PublicRedirects, join, public_opener

# A missing target counts as a file only with one of these; "releases/v1.2" is a route.
FILE_SUFFIXES = (SUFFIXES - {".html"}) | {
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
PAGE_SUFFIXES = FILE_SUFFIXES | {".html"}
ELSEWHERE = re.compile(r"[a-z][a-z0-9+.\-]*:|//|/|\{", re.I)  # an address, a path of the site, or a template


@dataclass
class BrokenLink:
    doc: str
    line: int
    target: str
    reason: str


def checkable(doc: Doc) -> bool:
    """Rendered pages lose their anchors in conversion, so only local source files qualify."""
    return doc.path is not None and doc.linemap is None and doc.markup.checks_links


def _page(path: Path, target: str) -> bool | None:
    """Whether the page of a Sphinx :doc: role exists. None if that cannot be told."""
    if ":" in target:  # another project
        return None
    base = path.parent
    if target.startswith("/"):
        base = next((p for p in path.parents if (p / "conf.py").exists()), None)
        if base is None:
            return None
    try:
        page = join(base, target.lstrip("/"))
    except ValueError:
        return None
    return any(Path(f"{page}{x}").exists() for x in (".rst", ".md", ".txt", ".ipynb"))


def _source(dest: Path) -> Path | None:
    """The source file of a page that is linked by its extensionless or .html route."""
    if dest.suffix.lower() in PAGE_SUFFIXES:
        pages = [dest.with_suffix(x) for x in (".md", ".rst", ".adoc")]
    else:
        pages = [Path(f"{dest}{x}") for x in (".md", ".rst", ".adoc")]
    return next((p for p in pages if p.exists()), None)


def _undefined_labels(docs: dict[Path, Doc]) -> set[tuple[str, str]]:
    """(document, label) of the LaTeX references without a label.

    They count from the whole document, so files that no main file in the set includes are not judged.
    """
    parts = {path: [(x, doc.include(x)) for x in doc.markup.includes(doc.lines)] for path, doc in docs.items()}
    included = {file for path, found in parts.items() for _, file in found if file != path}
    verdicts: dict[tuple[str, str], bool] = {}
    for main, doc in docs.items():
        if main in included or not re.search(r"^\s*\\document(?:class|style)\b(?!.*\{subfiles\})", doc.text, re.M):
            continue
        reached, complete = [main], True
        for path in reached:  # grows
            for target, file in parts[path]:
                if file in docs:
                    reached += [file] if file not in reached else []
                elif target != "glyphtounicode":  # which comes with LaTeX
                    complete = False  # not in the set, or generated
            complete &= "\\externaldocument" not in docs[path].text
        missing = undefined_labels([docs[p].text for p in reached]) if complete else set()
        for part in (docs[p] for p in reached):
            for _, kind, label in part.markup.links(part.lines):
                if kind == "label":
                    key = part.name, label
                    verdicts[key] = verdicts.get(key, True) and label in missing
    return {key for key, broken in verdicts.items() if broken}


def check_links(docs: list[Doc]) -> list[BrokenLink]:
    out = []
    local = {d.path.resolve(): d for d in docs if checkable(d)}
    anchors = {p: d.markup.anchors(d.lines) for p, d in local.items()}
    undefined = _undefined_labels({p: d for p, d in local.items() if d.markup is LATEX})
    for path, doc in local.items():
        for n, kind, target in doc.markup.links(doc.lines):
            if kind == "doc":
                if _page(path, target.strip()) is False:
                    out.append(BrokenLink(doc.name, n, target, "page does not exist"))
                continue
            if kind == "label":
                if (doc.name, target) in undefined:
                    out.append(BrokenLink(doc.name, n, target, "no such label"))
                continue
            if kind == "input":
                if doc.include(target) is None:
                    out.append(BrokenLink(doc.name, n, target, "file does not exist"))
                continue
            if ELSEWHERE.match(target):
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
                dest = join(base, file).resolve() if file else path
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
            if frag and anchors.get(dest) is not None and urllib.parse.unquote(frag).lower() not in anchors[dest]:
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


class _PublicOnly(PublicRedirects):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, newurl) if _public(newurl) else None


_open = public_opener(_PublicOnly)


def _status(url: str) -> int | str:
    """HTTP status, or why there is none."""
    result: int | str = ""
    for method in ("HEAD", "GET"):  # some servers answer HEAD wrongly
        try:
            address = urllib.parse.quote(url, safe="%/:=&?~#+!$,;'@()*[]")
            request = urllib.request.Request(address, method=method, headers={"User-Agent": USER_AGENT})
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
        for n, _, target in doc.markup.links(doc.lines):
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
