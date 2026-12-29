"""Turn files, folders and URLs into line-addressable documents."""

from __future__ import annotations

import http.client
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString, Tag
from markdownify import markdownify

from .safe import which

TEXT_SUFFIXES = {".md", ".mdx", ".markdown", ".rst", ".txt", ".adoc"}
HTML_SUFFIXES = {".html", ".htm"}
SKIP_DIRS = {"node_modules", "__pycache__", "venv", "site-packages"}
USER_AGENT = "Mozilla/5.0 (compatible; docsistent)"


MAX_PAGE = 50_000_000  # bytes


class LoadError(Exception):
    pass


class NotADocument(LoadError):
    """The address holds no documentation text: a dead link, an image."""


@dataclass
class Doc:
    name: str
    lines: list[str]
    path: Path | None = None
    url: str | None = None
    links: list[str] = field(default_factory=list)
    linemap: list[int] | None = None  # source line of each line, for converted HTML

    @property
    def kind(self) -> str:
        """Markup language: md, rst, adoc, or empty if unknown."""
        if self.linemap:
            return "md"
        name = str(self.path) if self.path else urllib.parse.urlsplit(self.url).path if self.url else self.name
        suffix = Path(name).suffix.lower()
        return {".md": "md", ".mdx": "md", ".markdown": "md", ".rst": "rst", ".adoc": "adoc"}.get(suffix, "")

    def images(self) -> list[tuple[int, str]]:
        """(line, target) of the pictures, whose content is not read. Badges and decoration are left out."""
        found = []
        for i, line in unfenced(self.lines, self.kind):
            if self.kind == "rst":
                hits = re.findall(r"^\s*\.\. (?:\|[^|]+\| )?(?:image|figure)::\s*(\S+)", line)
            elif self.kind == "adoc":
                hits = re.findall(r"\bimage::?([^\s:\[]+(?::[^\s\[]+)?)\[", line)
            else:
                line = re.sub(r"`[^`]*`", "", line)
                hits = [
                    a or b for a, b in re.findall(r"!\[(?:[^\[\]]|\[[^\]]*\])*\](?:\(<?([^)\s>]+)|\[([^\]]+)\])", line)
                ]
                tail = " ".join([line, *self.lines[i + 1 : i + 8]])  # a tag can span several lines
                for m in re.finditer(r"<img\b[^>]*", tail, re.IGNORECASE):
                    src = re.search(r"""\ssrc=["'{]*([^"'\s>}]+)""", m[0])
                    if m.start() < len(line) and src and not re.search(r"""\salt=(""|'')""", m[0]):
                        hits.append(src[1])
            found += [(i + 1, x) for x in hits if not re.search(r"shields\.io|badge", x, re.IGNORECASE)]
        return found

    def source_line(self, line: int) -> int:
        return self.linemap[line - 1] if self.linemap else line

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def numbered(self, start: int = 1, end: int | None = None) -> str:
        end = min(end or len(self.lines), len(self.lines))
        start = max(1, start)
        return "\n".join(f"{n}| {self.lines[n - 1]}" for n in range(start, end + 1))

    def heading_path(self, line: int) -> list[str]:
        """Headings enclosing a 1-based line, outermost first."""
        path: list[tuple[int, str]] = []
        for n, level, title in headings(self.lines, self.kind):
            if n > line:
                break
            path = [p for p in path if p[0] < level] + [(level, title)]
        return [t for _, t in path]


def unfenced(lines: list[str], kind: str = "") -> Iterator[tuple[int, str]]:
    """(index, line) for every line outside code blocks and front matter."""
    first = 0
    if kind in ("md", "") and lines and lines[0].rstrip() == "---":
        first = next((i + 1 for i, x in enumerate(lines[1:], 1) if x.rstrip() in ("---", "...")), 0)
    pattern = {"rst": None, "adoc": r"(-{4,}|\.{4,}|\+{4,}|`{3,})(.*)"}.get(kind, r"\s*(`{3,}|~{3,})(.*)")
    fence = None
    for i in range(first, len(lines)):
        mark = re.match(pattern, lines[i]) if pattern else None
        if fence:
            if mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence) and not mark[2].strip():
                fence = None
        elif mark and not (mark[1][0] == "`" and "`" in mark[2]):  # ```x``` on one line is a code span
            fence = mark[1]
        else:
            yield i, lines[i]


def headings(lines: list[str], kind: str = "") -> list[tuple[int, int, str]]:
    """(line, level, title) for prefixed and underlined headings."""
    out = []
    order: list[tuple[str, bool]] = []  # reStructuredText levels follow the order of first use
    prefix = {"rst": None, "adoc": r"([=#]{1,6})\s+(\S.*)"}.get(kind, r"(#{1,6})\s+(\S.*)")
    underline = {"md": r"(=+|--+)\s*", "adoc": None, "rst": r"([=\-~^\"*+#`:.'_])\1+\s*"}.get(
        kind, r"([=\-~^\"*+])\1{2,}\s*"
    )
    for i, line in unfenced(lines, kind):
        m = re.match(prefix, line) if prefix else None
        if m:
            title = m[2].rstrip()
            bare = title.rstrip(m[1][0])  # "## Title ##", but not "# C#"
            out.append((i + 1, len(m[1]), bare.rstrip() if bare[-1:].isspace() else title))
            continue
        if not i or not underline or not re.fullmatch(underline, line):
            continue
        title, above = lines[i - 1].strip(), lines[i - 2].strip() if i > 1 else ""
        if not title or title.startswith(("|", "-", "*", ">")):
            continue
        if kind == "md":
            if not above and not re.match(r"#{1,6}\s|`{3}|~{3}", title):
                out.append((i, 1 if line[0] == "=" else 2, title))
        elif len(line.strip()) >= len(title) and above in ("", line.strip()):
            style = (line[0], bool(above))
            if style not in order:
                order.append(style)
            out.append((i, order.index(style) + 1, title))
    return out


@dataclass
class Chunk:
    doc: Doc
    start: int
    end: int


def chunk(doc: Doc, max_chars: int = 9000) -> list[Chunk]:
    """Split at headings where possible, never exceeding max_chars by more than a line."""
    breaks = {n for n, _, _ in headings(doc.lines, doc.kind)}
    chunks, start, size = [], 1, 0
    last_break = None
    for n, line in enumerate(doc.lines, 1):
        if n in breaks and n > start:
            last_break = n
        if size + len(line) > max_chars and n > start:
            # Cut at the last heading unless that would leave a tiny piece.
            cut = last_break if last_break and last_break - start > (n - start) // 3 else n
            chunks.append(Chunk(doc, start, cut - 1))
            start, last_break = cut, None
            size = sum(len(x) + 1 for x in doc.lines[cut - 1 : n - 1])
        size += len(line) + 1
    if start <= len(doc.lines):
        chunks.append(Chunk(doc, start, len(doc.lines)))
    return [c for c in chunks if any(x.strip() for x in doc.lines[c.start - 1 : c.end])]


def _mark_lines(soup: BeautifulSoup) -> None:
    """Put an invisible source line number in front of every line of text."""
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


def _describe_images(soup: BeautifulSoup) -> None:
    """Replace pictures by Markdown images, so that their description and any text in a diagram are read."""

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
        if tag.get("alt") == "" or not src:  # an empty description marks decoration
            tag.decompose()
        else:
            put(
                tag,
                tag.get("alt", ""),
                "inline-image" if src.startswith("data:") else re.sub(r"\s", "%20", src.strip()),
            )


def _html_to_doc(html: str, name: str, url: str | None = None, path: Path | None = None) -> Doc:
    soup = BeautifulSoup(re.sub("[\ue000\ue001]", "", html), "html.parser")
    links = [a["href"] for a in soup.find_all("a", href=True)]  # before the navigation is removed
    _mark_lines(soup)
    for tag in soup(["script", "style", "nav", "footer", "noscript", "button", "form"]):
        tag.decompose()
    for tag in soup.select("a.headerlink, a.anchor"):
        tag.decompose()
    _describe_images(soup)

    def size(c):
        return len(re.sub(r"\ue000\d+\ue001", "", c.get_text(strip=True)))

    candidates = [soup.select_one("main")]
    if len(soup.select("article")) == 1:  # one of several articles is only part of the page
        candidates.append(soup.select_one("article"))
    candidates += [soup.select_one("[role=main]"), soup.select_one("body")]
    # Some sites have an empty <main>; fall through to something with content.
    full = size(soup) or 1
    root = next((c for c in candidates if c and size(c) > 0.2 * full), soup)
    md = markdownify(
        str(root), heading_style="ATX", escape_underscores=False, escape_asterisks=False, escape_misc=False
    )
    lines, linemap, last = [], [], 1
    for x in _lines(md.strip()):
        mark = re.search(r"\ue000(\d+)\ue001", x)
        last = int(mark[1]) if mark else last
        x = re.sub(r"\ue000\d+\ue001", "", x).rstrip()
        if x or (lines and lines[-1]):
            lines.append(x)
            linemap.append(last)
    return Doc(name, lines, url=url, path=path, links=links, linemap=linemap)


def _lines(text: str) -> list[str]:
    """Split as editors do; str.splitlines() also splits at form feeds and the like."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return lines if lines[-1] else lines[:-1]


def _decode(body: bytes, declared: str | None = None, html: bool = False) -> str:
    """Raises ValueError for data that is not text."""
    if body.startswith((b"\xff\xfe", b"\xfe\xff")):
        return body.decode("utf-16", "replace")
    if body.startswith(b"%PDF-") or b"\0" in body:
        raise ValueError("not a text file")
    if html and not declared:
        meta = re.search(rb"""<meta[^>]+charset=["']?([\w\-]+)""", body[:4096], re.IGNORECASE)
        declared = meta[1].decode() if meta else None
    for codec in ("utf-8-sig", declared):
        try:
            return body.decode(codec or "cp1252")
        except (UnicodeDecodeError, LookupError):
            pass
    return body.decode("cp1252", "replace")


def _ascii_url(url: str) -> str:
    """Percent-encode what browsers accept in a link but HTTP does not."""
    parts = urllib.parse.urlsplit(url)
    host = parts.netloc if parts.netloc.isascii() else parts.netloc.encode("idna").decode()

    def quote(x):
        return urllib.parse.quote(x, safe="%/:=&?~#+!$,;'@()*[]")

    return urllib.parse.urlunsplit((parts.scheme, host, quote(parts.path), quote(parts.query), ""))


def _fetch(url: str) -> Doc:
    m = re.match(r"https://github\.com/([^/]+/[^/]+)/blob/(.+)", url)
    target = f"https://raw.githubusercontent.com/{m[1]}/{m[2]}" if m else url
    try:
        req = urllib.request.Request(_ascii_url(target), headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as r:
            body, ctype, final = r.read(MAX_PAGE + 1), r.headers.get_content_type(), r.geturl()
            charset = r.headers.get_content_charset()
            if len(body) <= MAX_PAGE and r.length:  # a limited read does not complain about a cut page
                raise http.client.IncompleteRead(body, r.length)
    except urllib.error.HTTPError as e:
        raise (NotADocument if e.code in (404, 410) else LoadError)(f"cannot fetch {url}: {e}") from e
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise LoadError(f"cannot fetch {url}: {e!r}") from e
    if len(body) > MAX_PAGE:
        raise LoadError(f"{url} is too large")
    if not ctype.startswith("text/") and ctype not in ("application/xhtml+xml", "application/json"):
        raise NotADocument(f"{url} is {ctype}, not a text page")
    html = "html" in ctype
    try:
        text = _decode(body, charset, html)
    except ValueError as e:
        raise NotADocument(f"{url}: {e}") from e
    return _html_to_doc(text, url, url=final) if html else Doc(url, _lines(text), url=final)


def _folder(url: str) -> tuple[str, str]:
    """(host, folder) a crawl starting at this URL stays in."""
    parts = urllib.parse.urlsplit(url)
    head, last = (parts.path or "/").rsplit("/", 1)
    if not head and last and "." not in last:  # /docs: the folder itself, not the whole site
        head = f"/{last}"
    return parts.netloc.lower(), f"{head}/"


def _excluded(patterns: Iterable[str], path: str, full: str = "") -> set[str]:
    """The patterns that match a path or a folder above it, ignoring case.

    Without a slash a pattern matches a name at any depth, otherwise the path from the checked folder,
    or as `full` from the current one.
    """
    hits = set()
    for given in patterns:
        pattern = given.replace("\\", "/").lower().removeprefix("./")
        anchored = "/" in pattern.rstrip("/")
        pattern = pattern.strip("/")
        if not anchored:
            found = any(fnmatchcase(x, pattern) for x in path.lower().split("/"))
        else:
            found = False
            for whole in (path, full):
                parts = whole.lower().strip("/").split("/")
                above = ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]
                found |= any(fnmatchcase(x, p) for x in above for p in (pattern, pattern.replace("**/", "")))
        if found:
            hits.add(given)
    return hits


def _gitignored(folder: Path, files: list[Path], log=lambda msg: None) -> set[Path]:
    """The files Git ignores; none without Git, outside a repository, or if the folder itself is ignored."""
    failed = False
    git = which("git")

    def ask(repo: Path, paths: list[Path]) -> set[Path]:
        nonlocal failed
        if not git:
            failed = True
            return set()
        names = {p.relative_to(repo).as_posix(): p for p in paths}
        # The folder can be somebody else's repository, whose settings could name a program to run.
        cmd = [git, "-C", str(repo), "-c", "core.fsmonitor=false", "check-ignore", "-z", "--stdin"]
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}  # set when run from a Git hook
        try:
            p = subprocess.run(
                cmd,
                input="\0".join(names).encode("utf-8", "surrogateescape"),
                capture_output=True,
                timeout=60,
                check=False,
                env=env,
            )
        except (OSError, subprocess.TimeoutExpired):
            failed = True
            return set()
        failed |= p.returncode not in (0, 1)
        return {names[x] for x in p.stdout.decode("utf-8", "surrogateescape").split("\0") if x in names}

    if not files or ask(folder, [folder]):
        return set()
    # Git refuses questions about files in a submodule, so each repository is asked about its own files,
    # and the one around it about the folder of the inner one.
    owners: dict[Path, Path] = {folder: folder}

    def owner(directory: Path) -> Path:
        if directory not in owners:
            owners[directory] = directory if (directory / ".git").exists() else owner(directory.parent)
        return owners[directory]

    groups: dict[Path, list[Path]] = {}
    for f in files:
        groups.setdefault(owner(f.parent), []).append(f)
    for repo in {x for x in owners.values() if x != folder}:
        groups.setdefault(owner(repo.parent), []).append(repo)
    ignored = set().union(*(ask(repo, paths) for repo, paths in groups.items()))
    if failed and any((p / ".git").exists() for p in (folder.resolve(), *folder.resolve().parents)):
        log(f"Git could not say which files in {folder} it ignores, so they may be included")

    def hidden(x: Path) -> bool:
        repo = owner(x.parent)
        return x in ignored or (repo != folder and hidden(repo))

    return {f for f in files if hidden(f)}


def _crawl(
    url: str, limit: int, warnings: list[str], log, exclude: Iterable[str] = (), used: set[str] | None = None
) -> list[Doc]:
    """Breadth-first fetch of pages below the starting URL's folder."""
    url = url.split("#")[0]
    host, folder = _folder(url)
    queue, seen, docs = deque([url]), {url}, []

    def inside(u):
        parts = urllib.parse.urlsplit(u)
        return (
            parts.scheme in ("http", "https")
            and parts.netloc.lower() == host
            and (parts.path.startswith(folder) or f"{parts.path}/" == folder)
        )

    def excluded(u):
        path = urllib.parse.unquote(urllib.parse.urlsplit(u).path)
        hits = _excluded(exclude, path.removeprefix(urllib.parse.unquote(folder)))
        if used is not None:
            used.update(hits)
        return bool(hits)

    while queue and len(docs) < limit:
        current = queue.popleft()
        try:
            doc = _fetch(current)
        except LoadError as e:
            if not docs:
                raise
            if isinstance(e, NotADocument):
                log(f"skipped a linked page: {e}")
            else:
                warnings.append(f"a page is missing from the check: {e}")
            continue
        final = (doc.url or current).split("#")[0]
        if not docs:  # the start may redirect, for example to www. or to a language folder
            new_host, new_folder = _folder(final)
            if new_host != host or not new_folder.startswith(folder):
                host, folder = new_host, new_folder
        elif not inside(final) or (final != current and (final in seen or excluded(final))):
            continue
        seen.add(final)
        docs.append(doc)
        for href in doc.links:
            try:
                nxt = urllib.parse.urljoin(final, href.strip()).split("#")[0].split("?")[0]
                if nxt in seen or not inside(nxt) or excluded(nxt):
                    continue
            except ValueError:  # malformed address
                continue
            if not re.search(r"\.(png|jpe?g|gif|svg|webp|pdf|zip|gz|js|css|xml|ico)$", nxt, re.IGNORECASE):
                seen.add(nxt)
                queue.append(nxt)
    if queue:
        log(f"the crawl stopped at {limit} pages with {len(queue)} more linked; raise --crawl to include them")
    return docs


def _read(path: Path, name: str) -> Doc:
    html = path.suffix.lower() in HTML_SUFFIXES
    try:
        text = _decode(path.read_bytes(), html=html)
    except OSError as e:
        raise LoadError(f"cannot read {path}: {e}") from e
    except ValueError as e:
        raise LoadError(f"cannot read {path}: {e}") from e
    return _html_to_doc(text, name, path=path) if html else Doc(name, _lines(text), path=path)


def load(
    sources: list[str],
    crawl: int = 1,
    warnings: list[str] | None = None,
    log=lambda msg: None,
    exclude: Iterable[str] = (),
    gitignore: bool = True,
) -> list[Doc]:
    """`warnings` collects what is missing from the check, `log` gets remarks that do not matter to the result."""
    warnings = [] if warnings is None else warnings
    docs: list[Doc] = []
    used: set[str] = set()  # patterns that matched something
    for src in sources:
        if src.startswith(("http://", "https://")):
            docs += _crawl(src, crawl, warnings, log, exclude, used) if crawl > 1 else [_fetch(src)]
            continue
        p = Path(src)
        if p.is_dir():
            found = sorted(
                f
                for f in p.rglob("*")
                if f.is_file()
                and f.suffix.lower() in TEXT_SUFFIXES | HTML_SUFFIXES
                and not any(x.startswith(".") or x in SKIP_DIRS for x in f.relative_to(p).parts)
            )
            if not found:
                raise LoadError(f"no documentation files in {src}")
            kept = []
            for f in found:
                hits = _excluded(exclude, f.relative_to(p).as_posix(), f.as_posix())
                used |= hits
                if not hits:
                    kept.append(f)
            ignored = _gitignored(p, kept, log) if gitignore else set()
            if len(kept) < len(found):
                log(f"{len(found) - len(kept)} files in {src} left out by --exclude")
            if ignored:
                log(f"{len(ignored)} files in {src} left out because Git ignores them (--no-gitignore reads them)")
            found = [f for f in kept if f not in ignored]
            if not found:
                raise LoadError(f"every documentation file in {src} is excluded or ignored by Git")
            for f in found:
                if not f.resolve().is_relative_to(p.resolve()):
                    # In somebody else's folder this could be any file of this computer.
                    warnings.append(f"a file is missing from the check: {f} is a link to a place outside {src}")
                    continue
                try:
                    docs.append(_read(f, f.relative_to(p).as_posix()))
                except LoadError as e:
                    warnings.append(f"a file is missing from the check: {e}")
        elif p.is_file():
            docs.append(_read(p, p.as_posix()))
        else:
            raise LoadError(f"no such file, folder or URL: {src}")
    for pattern in exclude:
        if pattern not in used:
            log(f"--exclude {pattern} matched nothing")
    unique: dict[object, Doc] = {}
    for d in docs:
        unique.setdefault(d.path.resolve() if d.path else d.url or d.name, d)
    docs = list(unique.values())
    # Two folders can hold the same relative name, and a longer name can be taken too.
    for longer in (Path.as_posix, lambda p: p.resolve().as_posix()):
        count = Counter(d.name for d in docs)
        for d in docs:
            if count[d.name] > 1 and d.path:
                d.name = longer(d.path)
    if not any(d.text.strip() for d in docs):
        raise LoadError("the documents are empty")
    return docs


_DROP = re.compile(r"[*_`\\]|\[(?=[^\]]*\]\()|\]\([^)]*\)")


def normalise(text: str) -> str:
    text = _DROP.sub("", text)
    for a, b in (
        ("\u2019", "'"),
        ("\u2018", "'"),
        ("\u201c", '"'),
        ("\u201d", '"'),
        ("\u2013", "-"),
        ("\u2014", "-"),
        ("\u00a0", " "),
    ):
        text = text.replace(a, b)
    return re.sub(r"\s+", " ", text).strip().lower()


def locate(doc: Doc, quote: str, hint: int = 1) -> tuple[int, int] | None:
    """Find a quote's line range, preferring the match nearest `hint`. None if absent."""
    want = normalise(quote)
    if len(want) < 3:
        return None
    best = None
    norm = [normalise(x) for x in doc.lines]
    for i in range(len(norm)):
        if not norm[i]:
            continue
        acc = ""
        for j in range(i, min(i + 12, len(norm))):
            acc = f"{acc} {norm[j]}".strip()
            if want in acc:
                # Tighten: skip if the quote does not actually start on line i.
                rest = " ".join(x for x in norm[i + 1 : j + 1] if x)
                if j > i and want in rest:
                    break
                if best is None or abs(i + 1 - hint) < abs(best[0] - hint):
                    best = (i + 1, j + 1)
                break
    return best
