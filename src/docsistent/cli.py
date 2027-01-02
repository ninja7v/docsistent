from __future__ import annotations

import argparse
import contextlib
import os
import re
import sys
import tempfile
import time
import traceback
from pathlib import Path

from . import __version__, chat, pictures
from .baseline import Baseline, BaselineError
from .config import ConfigError, options
from .document import Doc, chunk
from .formats import SUFFIXES
from .links import check_links, check_urls
from .llm import (
    BACKENDS,
    DEFAULT_MODEL,
    LLM,
    SECOND_READER,
    SEES,
    SMALL,
    LLMError,
    Unavailable,
    check_limit,
    chosen,
    price_of,
    reading_size,
    reads_images,
)
from .load import LoadError, load
from .pipeline import BILLED_CHARS, READ_CHARS, SMALL_CALLS, Checker, Result, TooLarge, chars, small_size
from .prices import Price, Usage, shown
from .report import FORMATS, is_report
from .safe import clean

OLD_CACHE = Path(".docsistent/cache")

OVERWRITE = "docsistent: error: --output would overwrite a document; choose another name or delete it first"

EPILOG = """Exit codes: 0 nothing at or above --fail-on, 1 findings, 2 could not run or incomplete.
Document text is sent to the chosen backend. Without --backend that is Claude, never another provider."""


def user_cache() -> Path | None:
    """Not in the current folder: a downloaded repository could bring answers that hide its mistakes.

    None if the user has no folder, as in some containers.
    """
    variable, usual = {"win32": ("LOCALAPPDATA", "AppData/Local"), "darwin": ("", "Library/Caches")}.get(
        sys.platform, ("XDG_CACHE_HOME", ".cache")
    )
    base = os.environ.get(variable, "")
    if Path(base).is_absolute():
        return Path(base) / "docsistent"
    try:
        return Path.home() / usual / "docsistent"
    except RuntimeError:
        return None


def _cache(a: argparse.Namespace) -> Path | None:
    """Where answers are saved, once it is sure that they can be: they are paid for."""
    if a.no_cache:
        return None
    folder = a.cache_dir or user_cache()
    try:
        if folder is None:
            raise OSError("there is no user folder")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)  # answers quote the documents
        if not a.cache_dir and os.name == "posix" and folder.stat().st_mode & 0o077:
            # It was there already. A folder that the user chose may be shared on purpose.
            with contextlib.suppress(OSError):  # it can belong to somebody else, as in some containers
                folder.chmod(0o700)
        with tempfile.TemporaryFile(dir=folder):
            pass
    except OSError as e:
        raise LLMError(f"cannot save answers: {e}. Choose a folder with --cache-dir, or use --no-cache") from e
    return folder


def dollars(text: str) -> float | None:
    if text == "none":  # switches off a limit from pyproject.toml
        return None
    value = float(text)
    if not 0 <= value < float("inf"):
        raise ValueError("not an amount")
    return value


def price(text: str) -> Price:
    read, _, written = text.partition("/")
    values = float(read), float(written)
    if not all(0 <= x < float("inf") for x in values):
        raise ValueError("not a price")
    return Price(*values)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="docsistent",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Find contradictions and gaps in documentation.",
    )
    p.add_argument("sources", nargs="+", help="files, folders or URLs; all are checked against each other")
    p.add_argument("--version", action="version", version=f"docsistent {__version__}")
    p.add_argument(
        "--crawl",
        type=int,
        default=1,
        metavar="N",
        help="for a URL, also follow links to pages in the same folder or deeper, up to N pages",
    )
    p.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATTERN",
        help="leave out matching files and folders, such as 'changelog*' or 'old/*'; can be repeated",
    )
    p.add_argument(
        "--gitignore", action=argparse.BooleanOptionalAction, default=True, help="leave out files that Git ignores"
    )
    p.add_argument(
        "--dry-run", action="store_true", help="only show what would be read and roughly what it costs, without AI"
    )
    p.add_argument("--baseline", type=Path, metavar="FILE", help="do not report the findings accepted in this file")
    p.add_argument(
        "--update-baseline", action="store_true", help="accept everything found now by adding it to the --baseline file"
    )
    p.add_argument(
        "--accept",
        action="append",
        default=[],
        metavar="ID",
        help="accept only this finding, by the #number in the report, and add it to the --baseline file; "
        "can be repeated",
    )
    p.add_argument(
        "--check-urls",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="also request the web addresses that local files link to",
    )
    p.add_argument(
        "--mode",
        choices=["standard", "deep", "links"],
        default="standard",
        help="deep also searches every extracted claim with the solver (often 10x the cost); "
        "links only checks links, without AI",
    )
    p.add_argument("--passes", type=int, default=1, help="independent reading passes; more find more")
    p.add_argument(
        "--max-batches",
        type=int,
        default=10,
        metavar="N",
        help="refuse to start if reading needs more large calls than this (default 10)",
    )
    p.add_argument(
        "--accept-cost",
        action="store_true",
        help="allow a large check with an API key, which is billed to its owner; without this, more than "
        f"{BILLED_CHARS:,} characters are refused",
    )
    p.add_argument(
        "--small-model",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="ask many short questions instead of a few long ones: read in short parts, compare similar statements "
        "two by two, and ask again about every suspicion (default: with the smaller models in Ollama and llama.cpp)",
    )
    p.add_argument(
        "--images",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="also read the pictures and compare them with the text, for one small call each "
        "(default: with Claude, as it only works there so far)",
    )
    p.add_argument(
        "--max-images",
        type=int,
        default=50,
        metavar="N",
        help="read at most this many different pictures (default 50); with --images, refuse to start if there are "
        "more; "
        "also limits how many are downloaded for web pages, to 20 times as many",
    )
    p.add_argument(
        "--max-calls",
        type=int,
        metavar="N",
        help="stop after this many model calls of any size, not counting cached answers (default: no limit); "
        "the same command then continues where it stopped",
    )
    p.add_argument(
        "--max-cost",
        type=dollars,
        metavar="USD",
        help="start no more model calls once they cost this much at API list prices; those already running still "
        "finish. 'none' for no limit",
    )
    p.add_argument(
        "--price",
        type=price,
        metavar="IN/OUT",
        help="what the model costs, in dollars for a million tokens read and written, such as 2/10; "
        "needed for --max-cost if docsistent does not know it",
    )
    p.add_argument("--format", choices=list(FORMATS), default="text")
    p.add_argument("-o", "--output", type=Path, help="write the report here instead of the terminal")
    p.add_argument("--smt-dir", type=Path, help="save an SMT-LIB file per solver finding, to replay in any solver")
    p.add_argument(
        "--fail-on",
        choices=["contradiction", "gap", "ambiguous", "never"],
        help="least serious verdict that makes the exit code 1; broken links count as gaps "
        "(default: contradiction, or gap with --mode links)",
    )
    p.add_argument(
        "--backend",
        choices=BACKENDS,
        default="auto",
        metavar="NAME",
        help=f"who reads the documents: {', '.join(BACKENDS)}. "
        "api is the Claude API, cli is Claude Code, auto is whichever of these two is set up",
    )
    p.add_argument("--model", help=f"model name; for Claude the default is {DEFAULT_MODEL}, for other agents their own")
    p.add_argument("--base-url", metavar="URL", help="address of an OpenAI-compatible API, up to and including /v1")
    p.add_argument(
        "--batch-chars",
        type=int,
        metavar="N",
        help=f"characters read at once (default {READ_CHARS}, more for models known to manage it, less for local); "
        "lower it for models with a small context",
    )
    p.add_argument(
        "--compare",
        choices=("auto", "all", "related"),
        default="auto",
        help="how a set that is too large for one call is read: 'all' brings every pair of passages together, "
        "'related' reads each document once with the most similar excerpts from all others; "
        "'auto' takes the one that sends less",
    )
    p.add_argument(
        "--second-reader",
        metavar="MODEL",
        help="another model of the same backend that also reads everything, or 'none'; it finds other things "
        f"(default {SECOND_READER} with the default Claude model, otherwise none)",
    )
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--no-cache", action="store_true", help="neither use nor save answers")
    p.add_argument(
        "--cache-dir",
        type=Path,
        metavar="DIR",
        help=f"where answers are saved and looked up (default {str(user_cache()).replace('%', '%%')})",
    )
    p.add_argument("-v", "--verbose", action="store_true", help="show the logic and the dismissed suspicions")
    return p


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    try:
        shared = options()
    except ConfigError as e:
        print(clean(f"docsistent: error: {e}"), file=sys.stderr)
        return 2
    a = parser().parse_args(shared + argv)
    if a.update_baseline and not a.baseline:
        parser().error("--update-baseline needs --baseline FILE")
    if a.accept and (not a.baseline or a.update_baseline):
        parser().error("--accept needs --baseline FILE, and --update-baseline already accepts everything")
    if shared:
        print(f"docsistent: options from pyproject.toml: {clean(' '.join(shared))}", file=sys.stderr)
    try:
        return _run(a)
    except Exception:  # Python would exit with 1, which means "findings" here
        traceback.print_exc()
        return 2


def _reading(a: argparse.Namespace) -> tuple[int, tuple[str | None, ...]]:
    """How much is read at once, and by which models."""
    usual = a.backend in ("auto", "api", "cli") and a.model in (None, DEFAULT_MODEL)
    second = a.second_reader or (SECOND_READER if usual and not _small(a) else "none")
    if second == (a.model or (DEFAULT_MODEL if usual else None)):  # it would give the same answer twice
        second = "none"
    if not re.fullmatch(r"\w[\w./:@\-\[\]]*", second):  # it is passed to other programs, and can come from a repository
        raise LLMError(f"unexpected characters in the model name {second!r}")
    readers = (None,) if second == "none" or _small(a) else (None, second)
    size = a.batch_chars or min(reading_size(a.backend, m or a.model, a.base_url) or READ_CHARS for m in readers)
    return max(2000, size), readers


def _models(a: argparse.Namespace, readers: tuple[str | None, ...]) -> list[str | None]:
    usual = a.model or (DEFAULT_MODEL if chosen(a.backend) in ("api", "cli") else None)
    return [m or usual for m in readers]


def _check_limit(a: argparse.Namespace, readers: tuple[str | None, ...]) -> None:
    if a.max_cost is not None:
        check_limit(chosen(a.backend), _models(a, readers), a.base_url, a.price)


def _costs(a: argparse.Namespace, readers: tuple[str | None, ...]) -> bool:
    """Whether --max-cost would work, and calls cost something at all."""
    backend, models = chosen(a.backend), _models(a, readers)
    try:
        check_limit(backend, models, a.base_url, a.price)
    except LLMError:
        return False
    return not all((p := price_of(backend, m, a.base_url, a.price)) and p.input == p.output == 0 for m in models)


def _reading_cost(a: argparse.Namespace, readers: tuple[str | None, ...], sent: int, calls: int) -> str:
    known = [price_of(chosen(a.backend), m, a.base_url, a.price) for m in _models(a, readers)]
    if not all(known):
        return "There are no measurements to estimate a cost from for these options."
    if not any(p.input or p.output for p in known):
        return "The model runs on your own computer, or is free, so it costs nothing."
    each = Usage(int(sent / 4 / max(1, calls)), 0)  # English has about 4 characters per token
    cost = sum(p.of(each) for p in known) * calls / len(known)
    return (
        f"Reading the texts costs about {shown(cost)} at API list prices. The answers, which include thinking, and "
        "judging and proving come on top, and often cost more than that."
    )


def _no_images(a: argparse.Namespace) -> str:
    """Why --images cannot be used with this backend and model. Empty if it can."""
    if chosen(a.backend) in SEES:
        return ""
    can = reads_images(a.model)
    if can is False:
        return f"--images cannot be used with {a.model}, which does not read images"
    but = f"; {a.model} can read images, but docsistent cannot send them to it yet" if can else ""
    return f"--images does not work with --backend {chosen(a.backend)} yet, only with Claude (api and cli){but}"


def _small(a: argparse.Namespace) -> bool:
    """Whether to ask many short questions. Unless the user decides, only for small models on their own computer."""
    if a.small_model is not None:
        return a.small_model
    if served := chat.llama(a.backend, a.base_url, a.model):
        return served.parameters < SMALL
    if chosen(a.backend) != "ollama" or not a.model or a.model.endswith("cloud"):
        return False
    return (chat.parameters(a.base_url, a.model) or 0) < SMALL


def _images(a: argparse.Namespace) -> bool:
    return not _no_images(a) if a.images is None else a.images


def _preview(docs: list[Doc], a: argparse.Namespace, log=lambda m: None) -> str:
    out = [f"{len(d.text):>12,}  {d.name}" for d in docs]
    out.append(f"{sum(len(d.text) for d in docs):>12,}  characters in {len(docs)} documents")
    if a.mode == "links":
        return "\n".join([*out, "", "Checking links makes no model calls."])
    passes = max(1, a.passes)
    size, readers = _reading(a)
    checker = Checker(None, batch_chars=size, compare=a.compare, log=log)
    docs = checker.prepared(docs)
    small, calls, batches = small_size(docs) if _small(a) else None, 0, []
    if small:
        sent = small.sent
        out += [
            "",
            f"For a small model: {small.parts:,} short readings and {small.pairs:,} pairs of statements to compare, "
            f"{small.calls:,} small calls or more, {sent:,} characters in total.",
        ]
        own = chosen(a.backend) == "ollama" or chat.llama(a.backend, a.base_url, a.model)
        if small.calls > SMALL_CALLS and a.max_calls is None and not own:
            out.append(f"That is over the limit of {SMALL_CALLS}, so the check needs a limit of your own: --max-calls.")
    else:
        batches = checker.batches(docs)
        times = passes * len(readers)
        calls, sent = len(batches) * times, sum(chars(c) for b in batches for c in b) * times
        out += ["", f"Reading: {calls} large call{'s' * (calls != 1)}, {sent:,} characters in total."]
    if any(c.excerpt for b in batches for c in b):
        out.append("Every document is read once, together with the most similar excerpts from all the others.")
    if len(readers) > 1 and len(batches) > 1:
        out.append("Two models read everything; --second-reader none leaves one out, which costs less but finds less.")
    pictured = 0
    found, able = pictures.find(docs, a.max_images) if _images(a) else ([], [])
    if found or a.images:
        send = pictures.distinct(found)
        pictured = len(send) if a.images else min(len(send), a.max_images)
        out.append(
            f"Pictures: {pictured} small calls. {len(found)} found in {len(able)} documents, "
            f"{sum(bool(p.why_not) and not p.statements for p in found)} of them left out."
        )
        web = {d.name for d in docs if d.url}
        if any(p.data and p.doc in web for p in found):
            out.append("To count them, the pictures of the web pages were downloaded.")
        if why := _no_images(a):
            out.append(why)
        if len(send) > pictured:
            out.append(f"{len(send) - pictured} more are over the limit. To read all: --max-images {len(send)}.")
        elif len(send) > a.max_images:
            out.append(f"That is over the limit of {a.max_images}. Accept it with --max-images {len(send)}.")
    if calls > a.max_batches:
        out.append(
            f"That is over the limit of {a.max_batches}, so the check would be refused. "
            f"Accept it with --max-batches {calls}."
        )
    _check_limit(a, readers)
    key = chat.billed(chosen(a.backend))
    if key and sent > BILLED_CHARS and not a.accept_cost:
        out.append(f"This is billed to the owner of {key}, so it needs --accept-cost. Ask, if that is not you.")
    limits = "--max-calls or --max-cost" if _costs(a, readers) else "--max-calls"
    out.append(
        ("Asking again, judging and proving add small" if small else "Judging and proving add smaller")
        + " calls for every suspicion"
        + (
            f". Deep mode adds {sum(len(chunk(d)) for d in docs):,} to extract the claims, and then more to group and "
            "translate them, which depends on how many there are."
            if a.mode == "deep"
            else "."
        )
        + (f" All together stop at {a.max_calls:,}." if a.max_calls is not None else "")
        + (f" No more start after {shown(a.max_cost)}." if a.max_cost is not None else "")
        + (f" Limit them with {limits}." if a.max_calls is None and a.max_cost is None else "")
    )
    claude = a.backend in ("auto", "api", "cli") and a.model in (None, DEFAULT_MODEL)
    if claude and readers == (None, SECOND_READER) and a.mode == "standard":
        # Reading a million characters with both models cost $2.50. Judging and proving a suspicion costs up to $0.10,
        # and there were from 1.5 to 10 of them in 100,000 characters of manuals.
        price = 0.13 * sent / 100_000 + 0.03 * pictured
        size = sum(len(d.text) for d in docs) / 100_000
        low, high = price + max(0.1, 0.1 * size), price + max(1, size)
        out.append(
            f"Very rough cost: ${low:.2f} to ${high:.2f} at API list prices, judging by a few measured runs. "
            "It depends on how much is found."
        )
    else:
        out.append(_reading_cost(a, readers, sent, small.calls if small else calls))
    return "\n".join([*out, "Answers that are already cached cost nothing."])


def _overwrites(output: Path, docs: list[Doc], sources: list[str]) -> bool:
    """Whether a document would be lost, also one that was left out or could not be read. Earlier reports may go."""
    if not output.is_file():
        return False
    folders = [Path(s).resolve() for s in sources if "://" not in s and Path(s).is_dir()]
    if not (
        any(d.path and d.path.resolve() == output for d in docs)
        or (output.suffix.lower() in SUFFIXES and any(output.is_relative_to(x) for x in folders))
    ):
        return False
    content = output.read_bytes()
    return bool(content.strip()) and not is_report(content.decode("utf-8", "replace").replace("\r\n", "\n"))


def _spent(llm: LLM, start: float) -> str:
    spent = f", {shown(llm.cost)} at API list prices" if llm.cost else ""
    if llm.cost and llm.estimated:
        spent = f", about {shown(llm.cost)} at API list prices (partly estimated, as not all tokens were told)"
    if llm.unpriced:
        spent += f", without the calls to {llm.unpriced}, whose price is not known (--price)" if llm.cost else ""
    if any(llm.tokens):
        spent = f", {llm.tokens[0]:,} tokens read and {llm.tokens[1]:,} written{spent}"
    return f"{llm.calls} model calls, {llm.cached} from cache, {round(time.time() - start)} s{spent}"


def _resume(a: argparse.Namespace) -> str:
    """What to do when a limit is reached. Programs that run this read it too, and another backend is another bill."""
    resume = "" if a.no_cache else "Finished answers are cached; run the same command again later to resume. "
    return f"{resume}Another --backend starts anew and can be billed to somebody: ask them before you change it."


def _run(a: argparse.Namespace) -> int:
    fail_on = a.fail_on or ("gap" if a.mode == "links" else "contradiction")

    def log(m):
        print(clean(f"docsistent: {m}"), file=sys.stderr, flush=True)

    start = time.time()
    output = a.output.resolve() if a.output else None
    if output and any(Path(s).resolve() == output for s in a.sources if "://" not in s and Path(s).is_file()):
        print(OVERWRITE, file=sys.stderr)
        return 2
    missing: list[str] = []
    created, llm = False, None

    def failed(e) -> int:
        """Without an empty report left behind, which would look like a result."""
        print(clean(f"docsistent: error: {e}"), file=sys.stderr)
        if created and not output.stat().st_size:
            output.unlink()
        return 2

    try:
        docs = load(a.sources, max(1, a.crawl), missing, log, a.exclude, a.gitignore)
        if output and _overwrites(output, docs, a.sources):
            print(OVERWRITE, file=sys.stderr)
            return 2
    except (LoadError, OSError) as e:
        print(clean(f"docsistent: error: {e}"), file=sys.stderr)
        return 2
    baseline = None
    if a.baseline:
        try:
            new = (a.update_baseline or a.accept) and not a.baseline.exists()
            baseline = Baseline() if new else Baseline.read(a.baseline)
        except BaselineError as e:
            print(clean(f"docsistent: error: {e}"), file=sys.stderr)
            return 2
    try:  # find out before paying for the answers
        if a.smt_dir and not a.dry_run:
            a.smt_dir.mkdir(parents=True, exist_ok=True)
        if (a.update_baseline or a.accept) and not a.dry_run:
            a.baseline.parent.mkdir(parents=True, exist_ok=True)
            if not a.baseline.exists():
                baseline.write(a.baseline)
            a.baseline.open("a", encoding="utf-8").close()
        if a.output and not a.dry_run:
            a.output.parent.mkdir(parents=True, exist_ok=True)
            created = not output.exists()
            a.output.open("a", encoding="utf-8").close()
    except OSError as e:
        print(f"docsistent: error: cannot write the output: {e}", file=sys.stderr)
        return 2
    try:
        docs = [d for d in docs if not (output and d.path and d.path.resolve() == output)]  # an earlier report
        if not docs:
            raise LoadError("there is nothing to check except the report itself")
        if a.crawl > 1 and len(docs) == 1 and docs[0].url:
            log("the crawl found no further pages; start from a page higher up, such as the table of contents")
        log(f"{len(docs)} documents, {sum(len(d.text) for d in docs):,} characters")
        if a.dry_run:
            print(clean(_preview(docs, a, log)))
            for w in missing:
                log(f"warning: {w}")
            return 0
        if a.images and a.mode != "links" and (why := _no_images(a)):
            raise LLMError(why)
        if a.mode == "links":
            res = Result(docs, links=check_links(docs), links_only=True)
        else:
            size, readers = _reading(a)
            cache = _cache(a)
            if cache and not a.cache_dir and OLD_CACHE.is_dir():
                log(f"the answers in {OLD_CACHE} are not used; if they are your own, add --cache-dir {OLD_CACHE}")
            unused = {
                "--passes": a.passes > 1,
                "--second-reader": a.second_reader not in (None, "none"),
                "--compare": a.compare != "auto",
                "--batch-chars": a.batch_chars,
            }
            if _small(a) and any(unused.values()):
                log(f"{', '.join(k for k, v in unused.items() if v)} not used: small models read in short parts")
            if _small(a) and a.small_model is None:
                log(f"{a.model} is taken for a small model, so it is asked short questions (--no-small-model)")
            _check_limit(a, readers)
            llm = LLM(a.backend, a.model, cache, a.base_url, a.max_calls, a.max_cost, a.price)
            res = Checker(
                llm,
                a.mode,
                max(1, a.passes),
                max(1, a.workers),
                a.max_batches,
                log,
                size,
                readers,
                a.compare,
                max(1, a.max_images) * _images(a),
                "" if a.accept_cost else chat.billed(llm.backend),
                _small(a),
                bool(a.images),
            ).run(docs)
            res.stats |= {
                "calls": llm.calls,
                "cached_calls": llm.cached,
                "seconds": round(time.time() - start),
                "backend": llm.backend,
                "model": llm.model or "default",
                "second_reader": readers[1] if len(readers) > 1 else None,
                "tokens": llm.tokens,
                "cost": round(llm.cost, 4),
                "cost_by_stage": {k: round(v, 4) for k, v in llm.stage_cost.items()},
            }
            log(_spent(llm, start))
    except Unavailable as e:
        failed(e)
        if llm and llm.calls:
            log(_spent(llm, start))
        log(_resume(a))
        return 2
    except (LoadError, LLMError, TooLarge) as e:
        return failed(e)
    res.warnings = missing + res.warnings
    if a.check_urls:
        res.links += check_urls(docs, log)
    unknown: set[str] = set()
    if baseline:
        baseline.apply(res)
        if a.update_baseline:
            baseline.update(res)
            baseline.write(a.baseline)
            log(f"{len(res.findings) + len(res.links)} new findings and broken links accepted in {a.baseline}")
        elif a.accept:
            ids = {x.lstrip("#").lower() for x in a.accept}
            unknown = ids - {f.id for f in res.findings + res.accepted}
            if chosen := baseline.accept(res, ids):
                baseline.write(a.baseline)
            log(f"{len(chosen)} findings accepted in {a.baseline}")
            if unknown:
                log(f"there is no finding {', '.join(f'#{x}' for x in sorted(unknown))} in this report")
    if a.smt_dir:
        for i, f in enumerate(res.findings, 1):
            if f.proved and f.smt2:
                (a.smt_dir / f"finding-{i}.smt2").write_text(f.smt2, encoding="utf-8")
    report = FORMATS[a.format](res, a.verbose)
    if a.output:
        a.output.write_text(report, encoding="utf-8")
        log(f"report written to {a.output}")
    else:
        print(report)
    if a.output or a.format != "text":
        for w in res.warnings:
            log(f"warning: {w}")
    if res.stopped:
        log(f"this report is incomplete. {_resume(a)}")
    order = ["contradiction", "gap", "ambiguous"]
    if unknown:
        return 2
    if fail_on == "never":
        return 0
    serious = order[: order.index(fail_on) + 1]
    if a.update_baseline:  # what is reported has just been accepted
        return 2 if res.warnings else 0
    if any(f.verdict in serious for f in res.findings) or (res.links and "gap" in serious):
        return 1
    return 2 if res.warnings else 0  # an incomplete check must not look like a pass


if __name__ == "__main__":
    sys.exit(main())
