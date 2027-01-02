"""Turn files, folders and URLs into line-addressable documents."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, deque
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from itertools import chain, count
from pathlib import Path

from .document import Doc
from .formats import MAIL, SUFFIXES, format_of, format_of_response
from .safe import OwnNetwork, in_own_network, open_public, public_opener, same_server, which

SKIP_DIRS = {"node_modules", "__pycache__", "venv", "site-packages"}
USER_AGENT = "Mozilla/5.0 (compatible; docsistent)"


AT_ONCE = min(6, os.cpu_count() or 1)  # files that are converted; each can need much memory
MAX_PAGE = 50_000_000  # bytes
NAMED, KINDS = 10, 15  # files that are named when they are not read, and otherwise kinds of them
SYSTEM_FILES = {"desktop.ini", "thumbs.db"}  # made by Windows
TABLES = (".csv", ".tsv")
MAX_TABLE = 200_000  # bytes, in folders: larger ones are usually data, and cost much to read


class LoadError(Exception):
    def __init__(self, *args, received: int = 0):
        super().__init__(*args)
        self.received = received  # how many bytes may have been downloaded all the same


class NotADocument(LoadError):
    """The address holds no documentation text: a dead link, an image."""


def _ascii_url(url: str) -> str:
    """Percent-encode what browsers accept in a link but HTTP does not."""
    parts = urllib.parse.urlsplit(url)
    host = parts.netloc if parts.netloc.isascii() else parts.netloc.encode("idna").decode()

    def quote(x):
        return urllib.parse.quote(x, safe="%/:=&?~#+!$,;'@()*[]")

    return urllib.parse.urlunsplit((parts.scheme, host, quote(parts.path), quote(parts.query), ""))


def fetch(url: str, own: bool, limit: int) -> tuple[bytes, str, str | None, str]:
    """(content, media type, charset, final address).

    `own` says that the user named this server in their own network. Nothing else in there is read:
    any site could redirect to it, and the content would go to the AI provider.
    """
    m = re.match(r"https://github\.com/([^/]+/[^/]+)/blob/(.+)", url)
    target = f"https://raw.githubusercontent.com/{m[1]}/{m[2]}" if m else url
    received = 0
    try:
        req = urllib.request.Request(_ascii_url(target), headers={"User-Agent": USER_AGENT})
        with (public_opener(named=req.full_url) if own else open_public)(req, timeout=30) as r:
            received = limit + 1  # at most: a connection that breaks does not tell
            body, ctype, final = r.read(limit + 1), r.headers.get_content_type(), r.geturl()
            charset = r.headers.get_content_charset()
            if len(body) <= limit and r.length:  # a limited read does not complain about a cut page
                raise http.client.IncompleteRead(body, r.length)
    except urllib.error.HTTPError as e:
        raise (NotADocument if e.code in (404, 410) else LoadError)(f"cannot fetch {url}: {e}") from e
    except (OSError, ValueError, http.client.HTTPException) as e:
        why = getattr(e, "reason", e)
        if isinstance(why, OwnNetwork):
            raise LoadError(f"{url} leads into your own network: {why}. Name that address itself to read it") from e
        raise LoadError(f"cannot fetch {url}: {e!r}", received=received) from e
    if len(body) > limit:
        raise LoadError(f"{url} is too large", received=received)
    return body, ctype, charset, final


def _fetch(url: str, own: bool | None = None) -> Doc:
    own = in_own_network(url) if own is None else own
    body, ctype, charset, final = fetch(url, own, MAX_PAGE)
    kind = format_of_response(ctype, urllib.parse.urlsplit(final).path)
    if not kind:
        raise NotADocument(f"{url} is {ctype}, not a document that can be read")
    try:
        c = kind.read(body, charset)
    except ValueError as e:
        raise NotADocument(f"{url}: {e}") from e
    return Doc(url, url=final, own=own and same_server(final, url), **vars(c))


def _folder(url: str) -> tuple[str, str]:
    """(host, folder) a crawl starting at this URL stays in."""
    parts = urllib.parse.urlsplit(url)
    head, last = (parts.path or "/").rsplit("/", 1)
    if not head and last and "." not in last:  # /docs: the folder itself, not the whole site
        head = f"/{last}"
    return parts.netloc.lower(), f"{head}/"


def excluded(patterns: Iterable[str], path: str, full: str = "") -> set[str]:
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
    around = any((p / ".git").exists() for p in (folder.resolve(), *folder.resolve().parents))

    def ask(repo: Path, paths: list[Path]) -> set[Path]:
        nonlocal failed
        if repo == folder and not around:  # most folders with documents; starting Git takes longer than reading them
            return set()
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

    if not files:
        return set()
    # Git refuses questions about files in a submodule, so each repository is asked about its own files,
    # and the one around it about the folder of the inner one.
    owners: dict[Path, Path] = {folder: folder}

    def owner(directory: Path) -> Path:
        if directory not in owners:
            owners[directory] = directory if (directory / ".git").exists() else owner(directory.parent)
        return owners[directory]

    groups: dict[Path, list[Path]] = {folder: [folder]}
    for f in files:
        groups.setdefault(owner(f.parent), []).append(f)
    for repo in {x for x in owners.values() if x != folder}:
        groups.setdefault(owner(repo.parent), []).append(repo)
    ignored = set().union(*(ask(repo, paths) for repo, paths in groups.items()))
    if folder in ignored:
        return set()
    if failed and around:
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
    own = in_own_network(url)  # once: a later answer for the same name could be another one
    queue, seen, docs = deque([url]), {url}, []

    def inside(u):
        parts = urllib.parse.urlsplit(u)
        return (
            parts.scheme in ("http", "https")
            and parts.netloc.lower() == host
            and (parts.path.startswith(folder) or f"{parts.path}/" == folder)
        )

    def unwanted(u):
        path = urllib.parse.unquote(urllib.parse.urlsplit(u).path)
        hits = excluded(exclude, path.removeprefix(urllib.parse.unquote(folder)))
        if used is not None:
            used.update(hits)
        return bool(hits)

    while queue and len(docs) < limit:
        current = queue.popleft()
        try:
            doc = _fetch(current, own)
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
            own = own and same_server(final, url)
        elif not inside(final) or (final != current and (final in seen or unwanted(final))):
            continue
        seen.add(final)
        docs.append(doc)
        for href in doc.links:
            try:
                nxt = urllib.parse.urljoin(final, href.strip()).split("#")[0].split("?")[0]
                if nxt in seen or not inside(nxt) or unwanted(nxt):
                    continue
            except ValueError:  # malformed address
                continue
            if not re.search(
                r"\.(png|jpe?g|gif|svg|webp|pdf|docx|odt|pptx|odp|xlsx|xlsm|ods|csv|tsv|eml|msg|zip|gz|js|css|xml|ico)$",
                nxt,
                re.IGNORECASE,
            ):
                seen.add(nxt)
                queue.append(nxt)
    if queue:
        log(f"the crawl stopped at {limit} pages with {len(queue)} more linked; raise --crawl to include them")
    return docs


def _read(path: Path, name: str, root: Path | None = None, exclude: Iterable[str] = ()) -> Doc:
    try:
        c = format_of(path.name).read(path.read_bytes())
    except (OSError, ValueError) as e:
        raise LoadError(f"cannot read {path}: {e}") from e
    return Doc(name, path=path, root=root, exclude=tuple(exclude), **vars(c))


def _read_all(files: list[Path], folder: Path, src: str, exclude: Iterable[str]) -> list[Doc | LoadError]:
    """Several at once, as most formats are converted in a process of their own."""
    root, real = _project(folder), folder.resolve()

    def one(f: Path) -> Doc | LoadError:
        if not f.resolve().is_relative_to(real):
            # In somebody else's folder this could be any file of this computer.
            return LoadError(f"{f} is a link to a place outside {src}")
        try:
            return _read(f, f.relative_to(folder).as_posix(), root, exclude)
        except LoadError as e:
            return e

    with ThreadPoolExecutor(AT_ONCE) as pool:
        return list(pool.map(one, files))  # in here, so that Ctrl+C leaves out those that wait


def _project(folder: Path) -> Path:
    """The Git repository around a folder, and otherwise the folder itself."""
    folder, home = folder.resolve(), Path.home().resolve()
    for x in (folder, *folder.parents):
        if x == home or x in home.parents:  # some keep all their files in one
            break
        if (x / ".git").exists():
            return x
    return folder


def _unread(files: list[Path], folder: Path, src: str) -> str:
    """So that nobody takes them for checked. By name if they are few, as projects can have thousands."""
    start = f"{len(files):,} file{'s' * (len(files) != 1)} in {src} not read as documents"
    if len(files) <= NAMED:
        return f"{start}: {', '.join(f.relative_to(folder).as_posix() for f in files)}"
    kinds = Counter(f.suffix.lower() or "without ending" for f in files).most_common()
    more = sum(n for _, n in kinds[KINDS:])
    shown = [f"{n:,} {kind}" for kind, n in kinds[:KINDS]] + ([f"{more:,} others"] if more else [])
    return f"{start}: {', '.join(shown)}"


def _exports(files: list[Path]) -> list[Path]:
    """The PDFs that were probably made from another of these files."""
    other = (".pdf", *TABLES, *MAIL.suffixes)  # a PDF is hardly an export of these
    sources = {(f.parent, f.stem) for f in files if f.suffix.lower() not in other}
    return [f for f in files if f.suffix.lower() == ".pdf" and (f.parent, f.stem) in sources]


def _walk(folder: Path) -> list[Path]:
    """All files in it, sorted, without looking into what is skipped, which can be most of a project."""
    found, folders = [], [folder]
    while folders:
        here = folders.pop()
        try:
            with os.scandir(here) as entries:
                inside = [x for x in entries if not x.name.startswith(".") and x.name not in SKIP_DIRS]
        except OSError:  # no permission
            continue
        for x in inside:
            with contextlib.suppress(OSError):  # such as a link to itself
                if x.is_dir(follow_symlinks=False):
                    folders.append(here / x.name)
                elif x.is_file():
                    found.append(here / x.name)
    return sorted(found)


def _with_includes(path: Path, warnings: list[str], exclude: Iterable[str], used: set[str]) -> list[Doc]:
    """A file, and those it is composed of."""
    root = _project(path.parent)
    docs = [_read(path, path.as_posix(), root, exclude)]
    folder, seen = path.parent.resolve(), {path.resolve()}
    for doc in docs:  # grows
        for target in doc.markup.includes(doc.lines):
            file = doc.include(target)
            if file is None or file in seen or file.suffix.lower() not in doc.markup.suffixes:
                continue
            seen.add(file)
            if not file.is_relative_to(folder):  # could be any file of this computer
                warnings.append(f"a file is missing from the check: {doc.name} includes {target}, outside its folder")
                continue
            inner = file.relative_to(folder)
            hits = excluded(exclude, inner.as_posix(), (path.parent / inner).as_posix())
            used |= hits
            if hits:
                continue
            try:
                docs.append(_read(file, (path.parent / inner).as_posix(), root, exclude))
            except LoadError as e:
                warnings.append(f"a file is missing from the check: {e}")
    return docs


def _with_attachments(docs: list[Doc], log, warnings: list[str], exclude: Iterable[str], used: set[str]) -> list[Doc]:
    """Each followed by what is attached to it, and to the mails in it. Of equal files only one is read."""
    sizes: dict[int, list[Doc]] = {}
    for d in docs if any(x.attachments for x in docs) else ():
        if d.path:
            sizes.setdefault(d.path.stat().st_size, []).append(d)
    seen: dict[str, str] = {}

    def digest(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def attached(doc: Doc) -> list[Doc]:
        out, names = [doc], set()
        for x in doc.attachments:
            stem, dot, suffix = x.name.rpartition(".") if "." in x.name else (x.name, "", "")
            others = (f"{stem} ({n}){dot}{suffix}" for n in count(2))
            own = next(y for y in chain([x.name], others) if y.lower() not in names)
            names.add(own.lower())
            name = f"{doc.name}/{own}"
            hits = excluded(exclude, own, name)
            used.update(hits)
            if hits:
                log(f"{name} left out by --exclude")
                continue
            if x.content:
                out += attached(Doc(name, **vars(x.content)))
                continue
            if not x.data:
                warnings.append(f"an attachment is missing from the check: {name} is empty, or only a link to a file")
                continue
            kind = format_of(own) if Path(own).suffix.lower() in SUFFIXES else format_of_response(x.media_type, own)
            if not kind:
                warnings.append(f"an attachment is missing from the check: {name} is of a kind that cannot be read")
                continue
            if Path(own).suffix.lower() in TABLES and len(x.data) > MAX_TABLE:
                log(f"{name} left out: a table of {len(x.data):,} bytes is probably data. Save and name it to read it")
                continue
            key = digest(x.data)
            for d in sizes.pop(len(x.data), ()):
                seen.setdefault(digest(d.path.read_bytes()), d.name)
            if key in seen:
                log(f"{name} left out: the same file as {seen[key]}")
                continue
            seen[key] = name
            try:
                out += attached(Doc(name, data=x.data, **vars(kind.read(x.data))))
            except ValueError as e:
                warnings.append(f"an attachment is missing from the check: cannot read {name}: {e}")
        doc.attachments = []
        return out

    return [x for d in docs for x in attached(d)]


def _folder_docs(
    p: Path, src: str, warnings: list[str], log, exclude: Iterable[str], used: set[str], gitignore: bool
) -> list[Doc]:
    """The documents in a folder, which the user gave as `src`."""
    docs: list[Doc] = []
    # ~$ is the mark of Word and Excel for a document that is open
    present = [f for f in _walk(p) if not f.name.startswith("~$")]
    found = [f for f in present if f.suffix.lower() in SUFFIXES]
    others = []
    for f in present:
        if f.suffix.lower() not in SUFFIXES and f.name.lower() not in SYSTEM_FILES:
            hits = excluded(exclude, f.relative_to(p).as_posix(), f.as_posix())
            used |= hits
            if not hits:
                others.append(f)
    kept = []
    for f in found:
        hits = excluded(exclude, f.relative_to(p).as_posix(), f.as_posix())
        used |= hits
        if not hits:
            kept.append(f)
    ignored = _gitignored(p, others + kept, log) if gitignore else set()
    others = sorted(f for f in others if f not in ignored)
    if others:
        log(_unread(others, p, src))
    if not found:
        raise LoadError(f"no documentation files in {src}")
    ignored.intersection_update(kept)
    if len(kept) < len(found):
        log(f"{len(found) - len(kept)} files in {src} left out by --exclude")
    if ignored:
        log(f"{len(ignored)} files in {src} left out because Git ignores them (--no-gitignore reads them)")
    found = [f for f in kept if f not in ignored]
    exports = _exports(found)
    for f in exports:
        log(f"{f} left out: there is a file with the same name in another format, probably its source")
    data = [f for f in found if f.suffix.lower() in TABLES and f.stat().st_size > MAX_TABLE]
    for f in data:
        log(f"{f} left out: a table of {f.stat().st_size:,} bytes is probably data. Name the file to read it")
    left_out = {*exports, *data}
    found = [f for f in found if f not in left_out]
    if not found:
        raise LoadError(f"every documentation file in {src} is left out: excluded, ignored by Git or a large table")
    for f, doc in zip(found, _read_all(found, p, src, exclude), strict=True):
        if isinstance(doc, Doc):
            docs.append(doc)
        elif str(doc).endswith("not a mail"):  # other programs use these endings too, such as ROS for robots
            log(f"{f} left out: not a mail")
        else:
            warnings.append(f"a file is missing from the check: {doc}")
    return docs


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
            docs += _folder_docs(p, src, warnings, log, exclude, used, gitignore)
        elif p.is_file():
            docs += _with_includes(p, warnings, exclude, used)
        else:
            raise LoadError(f"no such file, folder or URL: {src}")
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
    docs = _with_attachments(docs, log, warnings, exclude, used)
    for pattern in exclude:
        if pattern not in used:
            log(f"--exclude {pattern} matched nothing")
    if not any(d.text.strip() for d in docs):
        raise LoadError("the documents are empty")
    return docs
