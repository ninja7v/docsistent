"""The options of the command line, and what they mean together: which models read, and how much at once."""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

from . import __version__, chat
from .llm import (
    BACKENDS,
    BILLED_CHARS,
    DEFAULT_MODEL,
    READ_CHARS,
    SECOND_READER,
    SEES,
    SMALL,
    LLMError,
    check_limit,
    chosen,
    reading_size,
    reads_images,
)
from .prices import Price
from .report import FORMATS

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


def reading(a: argparse.Namespace) -> tuple[int, tuple[str | None, ...]]:
    """How much is read at once, and by which models."""
    usual = a.backend in ("auto", "api", "cli") and a.model in (None, DEFAULT_MODEL)
    second = a.second_reader or (SECOND_READER if usual and not small(a) else "none")
    if second == (a.model or (DEFAULT_MODEL if usual else None)):  # it would give the same answer twice
        second = "none"
    if not re.fullmatch(r"\w[\w./:@\-\[\]]*", second):  # it is passed to other programs, and can come from a repository
        raise LLMError(f"unexpected characters in the model name {second!r}")
    readers = (None,) if second == "none" or small(a) else (None, second)
    size = a.batch_chars or min(reading_size(a.backend, m or a.model, a.base_url) or READ_CHARS for m in readers)
    return max(2000, size), readers


def models(a: argparse.Namespace, readers: tuple[str | None, ...]) -> list[str | None]:
    usual = a.model or (DEFAULT_MODEL if chosen(a.backend) in ("api", "cli") else None)
    return [m or usual for m in readers]


def check_max_cost(a: argparse.Namespace, readers: tuple[str | None, ...]) -> None:
    if a.max_cost is not None:
        check_limit(chosen(a.backend), models(a, readers), a.base_url, a.price)


def no_images(a: argparse.Namespace) -> str:
    """Why --images cannot be used with this backend and model. Empty if it can."""
    if chosen(a.backend) in SEES:
        return ""
    can = reads_images(a.model)
    if can is False:
        return f"--images cannot be used with {a.model}, which does not read images"
    but = f"; {a.model} can read images, but docsistent cannot send them to it yet" if can else ""
    return f"--images does not work with --backend {chosen(a.backend)} yet, only with Claude (api and cli){but}"


def small(a: argparse.Namespace) -> bool:
    """Whether to ask many short questions. Unless the user decides, only for small models on their own computer."""
    if a.small_model is not None:
        return a.small_model
    if served := chat.llama(a.backend, a.base_url, a.model):
        return served.parameters < SMALL
    if chosen(a.backend) != "ollama" or not a.model or a.model.endswith("cloud"):
        return False
    return (chat.parameters(a.base_url, a.model) or 0) < SMALL


def images(a: argparse.Namespace) -> bool:
    return not no_images(a) if a.images is None else a.images
