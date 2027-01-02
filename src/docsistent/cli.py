from __future__ import annotations

import argparse
import contextlib
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

from . import chat
from .arguments import check_max_cost, images, no_images, parser, reading, small, user_cache
from .baseline import Baseline, BaselineError
from .config import ConfigError, options
from .document import Doc
from .errors import TooLarge
from .findings import Result
from .formats import SUFFIXES
from .links import check_links, check_urls
from .llm import LLM, LLMError, Unavailable
from .load import LoadError, load
from .prices import shown
from .report import FORMATS, is_report
from .safe import clean, whole

OLD_CACHE = Path(".docsistent/cache")
OVERWRITE = "--output would overwrite a document; choose another name or delete it first"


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


def _error(e) -> int:
    print(clean(f"docsistent: error: {e}"), file=sys.stderr)
    return 2


def _log(message) -> None:
    print(clean(f"docsistent: {message}"), file=sys.stderr, flush=True)


def _run(a: argparse.Namespace) -> int:
    start, missing = time.time(), []
    output = a.output.resolve() if a.output else None
    try:
        if output and any(Path(s).resolve() == output for s in a.sources if "://" not in s and Path(s).is_file()):
            raise LoadError(OVERWRITE)
        docs = load(a.sources, max(1, a.crawl), missing, _log, a.exclude, a.gitignore)
        if output and _overwrites(output, docs, a.sources):
            raise LoadError(OVERWRITE)
        baseline = _baseline(a)
    except (LoadError, BaselineError, OSError) as e:
        return _error(e)
    try:  # find out before paying for the answers
        created = not a.dry_run and _prepare(a, output, baseline)
    except OSError as e:
        return _error(f"cannot write the output: {e}")
    try:
        docs = [d for d in docs if not (output and d.path and d.path.resolve() == output)]  # an earlier report
        if not docs:
            raise LoadError("there is nothing to check except the report itself")
        if a.crawl > 1 and len(docs) == 1 and docs[0].url:
            _log("the crawl found no further pages; start from a page higher up, such as the table of contents")
        _log(f"{len(docs)} documents, {sum(len(d.text) for d in docs):,} characters")
        if a.dry_run:
            from .preview import preview

            print(clean(preview(docs, a, _log)))
            for w in missing:
                _log(f"warning: {w}")
            return 0
        res = Result(docs, links=check_links(docs), links_only=True) if a.mode == "links" else _check(a, docs, start)
    except (LoadError, LLMError, TooLarge) as e:
        _error(e)
        if isinstance(e, Unavailable):
            for about in (*getattr(e, "__notes__", ()), _resume(a)):  # what it has cost so far
                _log(about)
        if created and not output.stat().st_size:  # an empty report would look like a result
            output.unlink()
        return 2
    res.warnings = missing + res.warnings
    if a.check_urls:
        res.links += check_urls(docs, _log)
    unknown = _accept(a, baseline, res) if baseline else set()
    _write(a, res)
    return _exit_code(a, res, unknown)


def _baseline(a: argparse.Namespace) -> Baseline | None:
    if not a.baseline:
        return None
    new = (a.update_baseline or a.accept) and not a.baseline.exists()
    return Baseline() if new else Baseline.read(a.baseline)


def _prepare(a: argparse.Namespace, output: Path | None, baseline: Baseline | None) -> bool:
    """Makes sure that everything can be written. Whether the report is a new file."""
    if a.smt_dir:
        a.smt_dir.mkdir(parents=True, exist_ok=True)
    if a.update_baseline or a.accept:
        a.baseline.parent.mkdir(parents=True, exist_ok=True)
        if not a.baseline.exists():
            baseline.write(a.baseline)
        a.baseline.open("a", encoding="utf-8").close()
    if not output:
        return False
    a.output.parent.mkdir(parents=True, exist_ok=True)
    created = not output.exists()
    a.output.open("a", encoding="utf-8").close()
    return created


def _check(a: argparse.Namespace, docs: list[Doc], start: float) -> Result:
    """The check with a model."""
    from .pipeline import Checker  # with the solver, which takes time to load

    if a.images and (why := no_images(a)):
        raise LLMError(why)
    size, readers = reading(a)
    cache, short = _cache(a), small(a)
    if cache and not a.cache_dir and OLD_CACHE.is_dir():
        _log(f"the answers in {OLD_CACHE} are not used; if they are your own, add --cache-dir {OLD_CACHE}")
    if short:
        unused = {
            "--passes": a.passes > 1,
            "--second-reader": a.second_reader not in (None, "none"),
            "--compare": a.compare != "auto",
            "--batch-chars": a.batch_chars,
        }
        if any(unused.values()):
            _log(f"{', '.join(k for k, v in unused.items() if v)} not used: small models read in short parts")
        if a.small_model is None:
            _log(f"{a.model} is taken for a small model, so it is asked short questions (--no-small-model)")
    check_max_cost(a, readers)
    llm = LLM(a.backend, a.model, cache, a.base_url, a.max_calls, a.max_cost, a.price, _log)
    try:
        res = Checker(
            llm,
            a.mode,
            max(1, a.passes),
            max(1, a.workers),
            a.max_batches,
            _log,
            size,
            readers,
            a.compare,
            max(1, a.max_images) * images(a),
            "" if a.accept_cost else chat.billed(llm.backend),
            short,
            bool(a.images),
        ).run(docs)
    except Unavailable as e:
        if llm.calls:
            e.add_note(_spent(llm, start))
        raise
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
    _log(_spent(llm, start))
    return res


def _accept(a: argparse.Namespace, baseline: Baseline, res: Result) -> set[str]:
    """Leaves out what was accepted, and accepts more if asked to. Gives the numbers that no finding has."""
    baseline.apply(res)
    if a.update_baseline:
        baseline.update(res)
        baseline.write(a.baseline)
        _log(f"{len(res.findings) + len(res.links)} new findings and broken links accepted in {a.baseline}")
    if not a.accept:
        return set()
    ids = {x.lstrip("#").lower() for x in a.accept}
    unknown = ids - {f.id for f in res.findings + res.accepted}
    if accepted := baseline.accept(res, ids):
        baseline.write(a.baseline)
    _log(f"{len(accepted)} findings accepted in {a.baseline}")
    if unknown:
        _log(f"there is no finding {', '.join(f'#{x}' for x in sorted(unknown))} in this report")
    return unknown


def _write(a: argparse.Namespace, res: Result) -> None:
    if a.smt_dir:
        for i, f in enumerate(res.findings, 1):
            if f.proved and f.smt2:
                (a.smt_dir / f"finding-{i}.smt2").write_text(whole(f.smt2), encoding="utf-8")
    report = FORMATS[a.format](res, a.verbose)
    if a.output:
        a.output.write_text(whole(report), encoding="utf-8")
        _log(f"report written to {a.output}")
    else:
        print(report)
    if a.output or a.format != "text":
        for w in res.warnings:
            _log(f"warning: {w}")
    if res.stopped:
        _log(f"this report is incomplete. {_resume(a)}")


def _exit_code(a: argparse.Namespace, res: Result, unknown: set[str]) -> int:
    fail_on = a.fail_on or ("gap" if a.mode == "links" else "contradiction")
    if unknown:
        return 2
    if fail_on == "never":
        return 0
    order = ["contradiction", "gap", "ambiguous"]
    serious = order[: order.index(fail_on) + 1]
    # After --update-baseline, what is reported has just been accepted.
    if not a.update_baseline and (any(f.verdict in serious for f in res.findings) or (res.links and "gap" in serious)):
        return 1
    return 2 if res.warnings else 0  # an incomplete check must not look like a pass


if __name__ == "__main__":
    sys.exit(main())
