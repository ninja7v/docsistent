"""Excluding files, the baseline, the preview and shared options."""

import json
import os
import subprocess

import pytest
from test_pipeline import DOCS, Fake

import docsistent.cli as cli
from docsistent import chat
from docsistent import prompts as P
from docsistent.baseline import Baseline
from docsistent.config import ConfigError, options
from docsistent.document import Doc
from docsistent.llm import DEFAULT_MODEL, SECOND_READER, reading_size, reads_images
from docsistent.load import LoadError, excluded, load
from docsistent.pipeline import Evidence, Finding, Result
from docsistent.prices import Price


@pytest.mark.parametrize(
    "pattern, path, hit",
    [
        ("changelog*", "sub/CHANGELOG.md", True),
        ("old", "a/old/x.md", True),
        ("old/", "old/x.md", True),
        ("old", "older/x.md", False),
        ("old/*", "old/a/x.md", True),
        ("/old", "a/old/x.md", False),
        ("**/v1/*", "v1/x.md", True),
        ("./docs/old", "old/x.md", True),  # as seen from the current folder
        ("a/x.md", "b/a/x.md", False),
    ],
)
def test_exclude_patterns(pattern, path, hit):
    assert bool(excluded([pattern], path, f"docs/{path}")) is hit


def test_exclude(run, tmp_path):
    (tmp_path / "docs" / "CHANGELOG.md").write_text("old", encoding="utf-8")
    run(Fake(), "--exclude", "changelog*", "--exclude", "typo")
    assert "2 documents" in run.err and "1 files in docs left out" in run.err and "typo matched nothing" in run.err
    assert run(Fake(), "--exclude", "*")[0] == 2


def test_exclude_applies_to_crawled_pages(monkeypatch):
    pages = {"https://x.org/d/": ["v1/a", "b"], "https://x.org/d/b": []}  # fetching v1/a would be a KeyError
    monkeypatch.setattr("docsistent.load.in_own_network", lambda u: False)
    monkeypatch.setattr("docsistent.load._fetch", lambda u, own: Doc(u, ["text"], url=u, links=pages[u]))
    assert len(load(["https://x.org/d/"], 9, exclude=["v1"])) == 2


def test_files_ignored_by_git_are_left_out(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("build/\n", encoding="utf-8")
    (tmp_path / "build" / "sub").mkdir(parents=True)
    for name in ("a.md", "é.md", "build/b.md", "build/sub/c.md"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    assert sorted(d.name for d in load([str(tmp_path)])) == ["a.md", "é.md"]
    assert len(load([str(tmp_path)], gitignore=False)) == 4
    assert len(load([str(tmp_path / "build")])) == 2  # asked for by name
    assert len(load([str(tmp_path / "build" / "sub")])) == 1
    (tmp_path / ".gitignore").write_text("*.md\n", encoding="utf-8")
    with pytest.raises(LoadError, match="ignored by Git"):
        load([str(tmp_path)])


def test_files_ignored_by_git_with_a_submodule(tmp_path):
    def git(where, *args):
        subprocess.run(
            [
                "git",
                "-C",
                str(where),
                "-c",
                "user.name=x",
                "-c",
                "user.email=x",
                "-c",
                "protocol.file.allow=always",
                *args,
            ],
            check=True,
            capture_output=True,
        )

    outer, inner = tmp_path / "outer", tmp_path / "inner"
    for repo in (outer, inner):
        (repo / "private").mkdir(parents=True)
        for name in ("a.md", "private/p.md"):
            (repo / name).write_text("text", encoding="utf-8")
        (repo / ".gitignore").write_text("private/\nnested/\n", encoding="utf-8")
        git(repo, "init", "-q")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "x")
    git(outer, "submodule", "add", inner.as_posix(), "sub")
    (outer / "sub" / "private").mkdir()
    (outer / "sub" / "private" / "q.md").write_text("text", encoding="utf-8")
    git(outer, "init", "-q", "nested")
    (outer / "nested" / "n.md").write_text("text", encoding="utf-8")
    assert sorted(d.name for d in load([str(outer)])) == ["a.md", "sub/a.md"]


def test_a_failing_git_is_mentioned(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()  # not a real repository
    (tmp_path / "a.md").write_text("text", encoding="utf-8")
    log = []
    assert load([str(tmp_path)], log=log.append) and "Git could not say" in log[0]


def test_baseline(run, tmp_path):
    assert run(Fake(), "--baseline", "b.json")[0] == 2  # does not exist
    code, out = run(Fake(), "--baseline", "b.json", "--update-baseline")
    assert code == 0 and "CONTRADICTION" in out and "BROKEN LINK" in out
    code, out = run(Fake(), "--baseline", "b.json", "--fail-on", "ambiguous", "-v")
    assert code == 0 and "CONTRADICTION" not in out and "2 more accepted" in out and "Accepted in the baseline" in out
    saved = (tmp_path / "b.json").read_text(encoding="utf-8")
    run(Fake(), "--baseline", "b.json", "--update-baseline")
    assert (tmp_path / "b.json").read_text(encoding="utf-8") == saved
    # Moving the text is fine, changing it is not.
    b = tmp_path / "docs" / "b.md"
    b.write_text("\n\n" + b.read_text(encoding="utf-8"), encoding="utf-8")
    assert run(Fake(), "--baseline", "b.json")[0] == 0
    b.write_text(b.read_text(encoding="utf-8").replace("60", "90"), encoding="utf-8")
    assert run(Fake(), "--baseline", "b.json")[0] == 1
    run(Fake(), "--baseline", "b.json", "--update-baseline")
    assert len(json.loads((tmp_path / "b.json").read_text(encoding="utf-8"))["findings"]) == 1


def test_single_findings_are_accepted_by_their_number(run, tmp_path):
    data = json.loads(run(Fake(), "--format", "json")[1])
    (finding,) = data["findings"]
    number = finding["id"]
    assert f"#{number}" in run(Fake())[1] and f"`#{number}`" in run(Fake(), "--format", "md")[1]
    assert run(Fake(), "--baseline", "b.json", "--accept", "ffffff")[0] == 2 and "no finding #ffffff" in run.err
    assert run(Fake(), "--baseline", "b.json", "--accept", "ffffff", "--fail-on", "never")[0] == 2
    assert f"#{number}" in run(Fake(), "--format", "sarif")[1]  # all that a pull request shows
    assert run(Fake(), "--baseline", "b.json")[0] == 1
    code, out = run(Fake(), "--baseline", "b.json", "--accept", f"#{number}")
    assert code == 0 and "CONTRADICTION" not in out and "1 more accepted" in out and "BROKEN LINK" in out
    saved = json.loads((tmp_path / "b.json").read_text(encoding="utf-8"))
    assert len(saved["findings"]) == 1 and not saved["broken_links"]
    assert run(Fake(), "--baseline", "b.json", "--accept", number)[0] == 0  # again
    assert json.loads((tmp_path / "b.json").read_text(encoding="utf-8")) == saved
    for wrong in (["--accept", number], ["--accept", number, "--baseline", "b.json", "--update-baseline"]):
        with pytest.raises(SystemExit):
            cli.main(["docs", *wrong])


def test_unusable_baseline_is_refused_before_any_call(run, tmp_path):
    for text in ("no", "[]", '{"findings": [{"evidence": []}], "broken_links": []}'):
        (tmp_path / "b.json").write_text(text, encoding="utf-8")
        llm = Fake()
        assert run(llm, "--baseline", "b.json", "--update-baseline")[0] == 2 and not llm.seen
        assert (tmp_path / "b.json").read_text(encoding="utf-8") == text


def test_read_only_baseline_is_refused_before_any_call(run, tmp_path):
    (tmp_path / "b.json").write_text('{"findings": [], "broken_links": []}', encoding="utf-8")
    (tmp_path / "b.json").chmod(0o444)
    if os.access(tmp_path / "b.json", os.W_OK):
        pytest.skip("this user can write everywhere")
    llm = Fake()
    assert run(llm, "--baseline", "b.json", "--update-baseline")[0] == 2 and not llm.seen


def result(*quotes, docs=DOCS):
    f = Finding([Evidence(d, 2, 2, q) for d, q in quotes], {"reader"}, "", verdict="gap", severity="low", title="t")
    return Result(docs, findings=[f])


def test_baseline_recognises_other_quotes_of_the_same_statement():
    line = "The timeout is 30 seconds. The port is 80."
    docs = [Doc("a.md", ["", line]), Doc("b.md", ["", line, "Third statement."])]
    base = Baseline()
    base.update(result(("a.md", "timeout is 30 seconds"), ("b.md", "timeout is 30"), docs=docs))

    def hidden(*quotes):
        base.apply(res := result(*quotes, docs=docs))
        return not res.findings

    assert hidden(("b.md", "The timeout is 30 seconds."), ("a.md", "**timeout** is"))
    assert not hidden(("a.md", "The port is 80."), ("b.md", "The port is 80."))  # same line, other problem
    assert not hidden(("a.md", "timeout is 30"))  # may be another problem
    assert not hidden(("a.md", "timeout is 30"), ("b.md", "timeout is 30"), ("b.md", "Third statement."))


def test_baseline_keeps_entries_of_documents_that_were_not_checked():
    base = Baseline()
    base.update(result(("a.md", "timeout is 30"), ("b.md", "60 seconds")))
    base.update(Result(DOCS))
    base.update(Result(DOCS[:1]))
    assert len(base.findings) == 1
    base.update(Result([Doc("a.md", ["other"])]))
    assert not base.findings


def test_dry_run_calls_nothing_and_writes_nothing(run, tmp_path, monkeypatch):
    llm = Fake()
    code, out = run(llm, "--dry-run", "-o", "new/r.md", "--baseline", "n.json", "--update-baseline", "--smt-dir", "smt")
    assert code == 0 and "a.md" in out and "2 large calls," in out and "$1.00" in out and not llm.seen
    assert sorted(x.name for x in tmp_path.iterdir()) == ["docs"]
    out = run(llm, "--dry-run", "--backend", "codex")[1]
    assert "$" not in out
    (tmp_path / "docs" / "c.md").write_text("word word\n" * 3000, encoding="utf-8")
    assert "refused" in run(llm, "--dry-run", "--batch-chars", "2000")[1]


def test_who_reads(run):
    def readers(*args):
        llm = Fake()
        run(llm, *args)
        return sorted(str(m) for s, m in zip(llm.seen, llm.models, strict=True) if s == P.READ)

    assert readers() == ["None", SECOND_READER]
    assert readers("--second-reader", "none") == ["None"]
    assert readers("--second-reader", DEFAULT_MODEL) == ["None"]  # the same model again
    assert readers("--model", "m") == ["None"]
    assert readers("--backend", "codex") == ["None"]
    assert readers("--backend", "codex", "--second-reader", "x") == ["None", "x"]


def test_second_reader_cannot_be_an_option_or_a_command(run, tmp_path):
    for bad in ("--add-dir=/", "-x", "a & calc", 'a"b', "%PATH%"):
        llm = Fake()
        assert run(llm, f"--second-reader={bad}")[0] == 2 and not llm.seen, bad
    (tmp_path / "pyproject.toml").write_text('[tool.docsistent]\nsecond-reader = "--x"', encoding="utf-8")
    llm = Fake()
    assert run(llm)[0] == 2 and not llm.seen


def test_no_claude_price_for_others(run):
    assert "$" not in run(Fake(), "--dry-run", "--backend", "codex", "--second-reader", SECOND_READER)[1]


def test_long_reading_needs_a_model_that_can(run, tmp_path):
    (tmp_path / "docs" / "c.md").write_text("word word\n" * 80_000, encoding="utf-8")

    def calls(*args):
        return int(run(Fake(), "--dry-run", *args)[1].split("Reading: ")[1].split()[0])

    assert calls() == 2 and calls("--model", SECOND_READER) == 1
    assert calls("--model", "m") > 1 and calls("--backend", "codex", "--model", SECOND_READER) > 1


def test_which_models_read_images():
    assert reads_images(DEFAULT_MODEL) and reads_images(SECOND_READER) and reads_images("z-ai/glm-5.4:free")
    assert reads_images("deepseek/deepseek-v4-pro") is False
    assert reads_images("somebody-7b") is None and reads_images(None) is None


@pytest.mark.parametrize(
    "model, why",
    [
        ("deepseek-v4-pro", "deepseek-v4-pro, which does not read images"),
        ("deepseek-flash", "deepseek-flash can read images, but docsistent cannot send them"),
        ("somebody-7b", "only with Claude"),
    ],
)
def test_images_say_why_a_model_cannot_be_used(tmp_path, monkeypatch, capsys, model, why):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "x")
    (tmp_path / "a.md").write_text("Text.", encoding="utf-8")
    options = [str(tmp_path), "--images", "--backend", "deepseek", "--model", model]
    assert cli.main(options) == 2 and why in capsys.readouterr().err  # before anything is sent
    assert cli.main([*options, "--dry-run"]) == 0 and why in capsys.readouterr().out


def test_reading_size_follows_the_model():
    assert reading_size("auto", None) == reading_size("cli", SECOND_READER) == 1_500_000
    assert reading_size("qwen", "qwen4-max") == 1_475_424  # 983,616 tokens, not the 1,000,000 of the whole context
    assert reading_size("xai", "grok-4.7") == 750_000
    assert reading_size("minimax", "MiniMax-M4") == 1_500_000
    assert reading_size("openrouter", "moonshotai/kimi-k3.1-pro:free") == 1_572_864
    assert reading_size("openrouter", "anthropic/claude-opus-5.6") == 1_500_000
    assert reading_size("kimi", "kimi-k3") is None  # not the newest
    assert reading_size("openai-compatible", "qwen4-max") is None  # the server decides
    assert reading_size("ollama", "qwen4-max") == 40_000  # an ordinary computer
    assert reading_size("antigravity", "gemini-helium") == 150_000  # it cuts longer messages
    assert reading_size("codex", "gpt-6.3-astra") is None  # the agent decides


def test_the_smaller_reader_sets_the_size(run, tmp_path, monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "x")
    (tmp_path / "docs" / "c.md").write_text("word word\n" * 80_000, encoding="utf-8")

    def calls(*args):
        out = run(Fake(), "--dry-run", "--backend", "mistral", "--model", "mistral-large-4", *args)[1]
        return int(out.split("Reading: ")[1].split()[0])

    assert calls() == 1 and calls("--second-reader", "mistral-medium-latest") > 1


def test_many_documents(run, tmp_path):
    for n in range(12):
        lines = "\n".join(f"Word{chr(97 + n)} number {k} of this page." for k in range(60))
        (tmp_path / "docs" / f"p{n}.md").write_text(lines, encoding="utf-8")
    args = ("--batch-chars", "4000", "--second-reader", "none")
    out = run(Fake(), "--dry-run", *args)[1]
    assert "most similar excerpts" in out and "Accept it with --max-batches" in out
    calls = out.split("--max-batches ")[1].split(".")[0]
    code, out = run(Fake(), *args, "--max-batches", calls)
    assert code == 1 and "CONTRADICTION" in out and "too large to compare everything with everything" in out
    assert "most similar excerpts" not in run(Fake(), "--dry-run", "--compare", "all", *args)[1]


def test_options_from_pyproject(run, tmp_path):
    def config(text):
        (tmp_path / "pyproject.toml").write_text(f"[tool.docsistent]\n{text}", encoding="utf-8")

    config('exclude = ["b.md"]\nmode = "links"\ngitignore = false\nmax_batches = 3')
    code, _ = run(Fake())
    assert code == 0 and "1 documents" in run.err and "options from pyproject.toml" in run.err
    llm = Fake()
    run(llm, "--mode", "standard")  # the command line wins
    assert P.READ in llm.seen
    for bad in (
        'backend = "codex"',
        'base-url = "http://x"',
        'output = "x"',
        "typo = 1",
        "mode = 1.5",
        "gitignore = 1",
        "passes = true",
        "broken",
    ):
        config(bad)
        assert run(Fake())[0] == 2, bad
    (tmp_path / "pyproject.toml").write_text("tool = 1", encoding="utf-8")
    assert run(Fake())[0] == 1  # no options, so the usual findings
    config('passes = "x"')
    with pytest.raises(SystemExit) as e:
        run(Fake())
    assert e.value.code == 2


def test_update_needs_a_baseline():
    with pytest.raises(SystemExit) as e:
        cli.main(["docs", "--update-baseline"])
    assert e.value.code == 2


def test_cost_limits_are_amounts():
    assert cli.parser().parse_args(["a.md", "--max-cost", "2.5"]).max_cost == 2.5
    for bad in ("-1", "nan", "inf", "two"):
        with pytest.raises(SystemExit):
            cli.parser().parse_args(["a.md", "--max-cost", bad])


def test_the_cost_limit_can_be_a_shared_option(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.docsistent]\nmax-cost = 2.5\n", encoding="utf-8")
    shared = options(tmp_path / "pyproject.toml")
    assert shared == ["--max-cost=2.5"]
    assert cli.parser().parse_args([*shared, "a.md", "--max-cost", "none"]).max_cost is None


def test_a_dry_run_does_not_promise_a_cost_limit_that_the_check_refuses(run, monkeypatch, capsys):
    assert "or --max-cost" in run(Fake(), "--dry-run", "--backend", "cli")[1]
    free = run(Fake(), "--dry-run", "--backend", "ollama", "--model", "m", "--max-cost", "1")
    assert free[0] == 0 and "costs nothing" in free[1]
    assert "--max-cost" not in run(Fake(), "--dry-run", "--backend", "ollama", "--model", "m")[1]
    unknown = ("--dry-run", "--backend", "openai", "--model", "m")
    assert "--max-cost" not in run(Fake(), *unknown)[1]
    assert run(Fake(), *unknown, "--max-cost", "1")[0] == 2 and "--price" in run.err
    for known in ((*unknown, "--price", "2/10"), ("--dry-run", "--backend", "openai", "--model", "gpt-6-luna")):
        out = run(Fake(), *known)[1]
        assert "or --max-cost" in out and "Reading the texts costs about $" in out
        assert run(Fake(), *known, "--max-cost", "1")[0] == 0
    # The second reader has to have a price too.
    assert run(Fake(), *known, "--second-reader", "m", "--max-cost", "1")[0] == 2 and "price of m" in run.err
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert run(Fake(), "--dry-run", "--max-cost", "1")[0] == 0


def test_prices_on_the_command_line(tmp_path):
    assert cli.parser().parse_args(["a.md", "--price", "0.5/2"]).price == Price(0.5, 2)
    for bad in ("2", "2/", "/2", "-1/2", "nan/1", "1/2/3", "a/b"):
        with pytest.raises(SystemExit):
            cli.parser().parse_args(["a.md", "--price", bad])
    (tmp_path / "pyproject.toml").write_text('[tool.docsistent]\nprice = "0/0"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="price"):  # it would switch off the user's own limit
        options(tmp_path / "pyproject.toml")


def test_images_need_a_backend_that_can_see(run, capsys):
    assert run(Fake(), "--images", "--backend", "ollama", "--model", "m")[0] == 2
    assert "Pictures: 0 small calls" in run(Fake(), "--images", "--dry-run")[1]
    assert run(Fake(), "--images")[0] == 1  # nothing to read here, and the rest is checked as usual


def test_a_dry_run_tells_that_it_downloads_pictures(monkeypatch, capsys):
    monkeypatch.setattr("docsistent.linked.fetch", lambda url, *a: (b"x", "image/png", None, url))
    for text, told in (("![](a.png)", True), ("No picture.", False)):
        page = Doc("x", [text], url="https://docs.example.com/x.html")
        monkeypatch.setattr(cli, "load", lambda *a, page=page: [page])
        assert cli.main(["https://docs.example.com/x.html", "--images", "--dry-run"]) == 0
        assert ("were downloaded" in capsys.readouterr().out) is told


def test_the_size_of_a_local_model_decides_how_it_is_asked(run, monkeypatch):
    sizes = {"tiny": 4_600_000_000, "large": 70_000_000_000}
    monkeypatch.setattr("docsistent.chat.parameters", lambda url, model: sizes.get(model))

    def small(*args):
        return "For a small model" in run(Fake(), "--dry-run", *args)[1]

    def ollama(model, *args):
        return small("--backend", "ollama", "--model", model, *args)

    assert ollama("tiny") and ollama("unknown") and not ollama("large") and not ollama("large:cloud")
    served = {"tiny": chat.Llama(sizes["tiny"], 32_768, "f"), "large": chat.Llama(sizes["large"], 32_768, "f")}
    monkeypatch.setattr("docsistent.chat.llama", lambda name, url, model: served.get(model))
    other = ("--backend", "openai-compatible", "--base-url", "http://127.0.0.1:1/v1", "--model")
    assert small(*other, "tiny") and not small(*other, "large") and not small(*other, "unknown")
    monkeypatch.setattr("docsistent.chat.llama", lambda name, url, model: None)
    assert ollama("large", "--small-model") and not ollama("tiny", "--no-small-model")
    assert not small() and not small("--model", "claude-haiku-5-5")
