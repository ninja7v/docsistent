import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from test_pipeline import Fake

import docsistent.cli as cli
from docsistent import __version__, chat
from docsistent import prompts as P
from docsistent.config import ConfigError, options
from docsistent.links import BrokenLink
from docsistent.llm import LLMError, Unavailable
from docsistent.report import FORMATS


def test_exit_codes(run):
    assert run(Fake())[0] == 1
    assert run(Fake(), "--fail-on", "never")[0] == 0
    assert run(Fake(verdict="fine"))[0] == 0
    assert run(Fake(verdict="fine"), "--fail-on", "gap")[0] == 1  # the broken link
    assert run(Fake(fail=(P.READ,)))[0] == 2


def test_incomplete_run_is_not_a_pass(run):
    class HalfJudge(Fake):
        def ask(self, system, prompt, *a, **k):
            if system == P.JUDGE and "made up" in prompt:
                raise LLMError("boom")
            return super().ask(system, prompt, *a, **k)

    code, out = run(HalfJudge(verdict="fine"))
    assert code == 2 and "incomplete" in out


def test_links_mode_claims_nothing_else(run):
    code, out = run(Fake(), "--mode", "links", "--fail-on", "gap")
    assert code == 1 and "no.md" in out and "contradiction" not in out


def test_sarif_paths_are_relative_to_where_the_tool_runs(run):
    data = json.loads(run(Fake(), "--format", "sarif")[1])
    uris = {r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] for r in data["runs"][0]["results"]}
    assert uris <= {"docs/a.md", "docs/b.md"}


def test_links_mode_fails_on_broken_links_by_default(run):
    assert run(Fake(), "--mode", "links")[0] == 1
    assert run(Fake(), "--mode", "links", "--fail-on", "never")[0] == 0


def test_output_folders_are_created(run):
    assert run(Fake(), "-o", "new/report.md", "--smt-dir", "new/smt")[0] == 1
    assert "timeout" in Path("new/report.md").read_text(encoding="utf-8")
    assert "check-sat" in Path("new/smt/finding-1.smt2").read_text(encoding="utf-8")


def test_unusable_output_is_refused_before_any_call(run):
    llm = Fake()
    assert run(llm, "-o", "docs")[0] == 2 and not llm.seen


def test_only_confirmed_conflicts_are_saved_as_smt(run, tmp_path):
    llm = Fake(second="timeout == 30", prove=False)
    run(llm, "--mode", "deep", "--smt-dir", "smt")
    assert not list((tmp_path / "smt").iterdir())


def test_unexpected_error_does_not_look_like_findings(run):
    class Bug(Fake):
        def ask(self, *a, **k):
            raise KeyError("bug")

    assert run(Bug())[0] == 2


def test_load_warnings_make_the_run_incomplete(run, tmp_path):
    (tmp_path / "docs" / "x.txt").write_bytes(b"a\0b")
    code, out = run(Fake(verdict="fine"), "--format", "sarif")
    assert code == 2 and "x.txt" in out and "x.txt" in run.err


def test_report_names_the_model(run):
    code, out = run(Fake(), "--format", "json", "--backend", "deepseek", "--model", "m", "--batch-chars", "5000")
    stats = json.loads(out)["stats"]
    assert code == 1 and stats["backend"] == "deepseek" and stats["model"] == "m"
    assert json.loads(run(Fake(), "--format", "json")[1])["stats"]["backend"] == "cli"  # not "auto"


def test_report_in_the_checked_folder_is_not_read_as_a_document(run):
    for _ in range(2):
        run(Fake(), "-o", "docs/report.md")
        assert "2 documents" in run.err
    code, _ = run(Fake(), "docs/a.md", "-o", "docs/a.md", "--mode", "links")
    assert code == 2 and "overwrite" in run.err


def test_resuming_is_not_promised_without_a_cache(run):
    class NoQuota(Fake):
        def ask(self, *a, **k):
            raise Unavailable("usage limit")

    assert run(NoQuota())[0] == 2 and "resume" in run.err
    assert run(NoQuota(), "--no-cache")[0] == 2 and "resume" not in run.err


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0 and __version__ in capsys.readouterr().out


def test_documents_cannot_control_the_terminal(run, tmp_path):
    (tmp_path / "docs" / "b.md").write_text("# B\n[x](\x1b[2Jno.md)", encoding="utf-8")
    out = run(Fake(), "--mode", "links")[1]
    assert "no.md" in out and "\x1b" not in out


@pytest.mark.parametrize("fmt", ["text", "md", "json", "sarif"])
def test_a_report_replaces_a_report_but_never_a_document(run, tmp_path, fmt):
    for args in (["--format", fmt], ["--format", fmt, "--mode", "links"], ["--format", fmt, "-v"]):
        for _ in range(2):
            assert run(Fake(), "-o", "docs/report.md", *args)[0] == 1, args
    text = (tmp_path / "docs" / "a.md").read_text(encoding="utf-8")
    (tmp_path / "docs" / "broken.pdf").write_bytes(b"not a PDF")  # is not among the loaded documents
    for args in (["docs/a.md"], ["docs/a.md", "--exclude", "a.md"], ["docs/broken.pdf"]):
        llm = Fake()
        assert run(llm, "--format", fmt, "-o", *args)[0] == 2 and "overwrite" in run.err and not llm.seen
    assert (tmp_path / "docs" / "a.md").read_text(encoding="utf-8") == text


def test_an_included_file_is_not_overwritten(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("main.tex").write_text(r"\input{part}", encoding="utf-8")
    Path("part.tex").write_text("Text.", encoding="utf-8")
    assert cli.main(["main.tex", "-o", "part.tex", "--mode", "links"]) == 2
    assert Path("part.tex").read_text(encoding="utf-8") == "Text."


def test_answers_that_come_with_a_repository_are_not_used(run, tmp_path, monkeypatch):
    used = []
    (tmp_path / ".docsistent" / "cache").mkdir(parents=True)
    run(Fake())
    assert "are not used" in run.err
    monkeypatch.setattr(cli, "LLM", lambda backend, model, cache, *a: used.append(cache) or 1 / 0)
    cli.main(["docs"])
    cli.main(["docs", "--cache-dir", "mine"])
    cli.main(["docs", "--no-cache"])
    assert tmp_path not in used[0].parents and used[1:] == [Path("mine"), None]


def test_dry_run_of_deep_mode_counts_the_extraction(run):
    out = run(Fake(), "--dry-run", "--mode", "deep", "--max-calls", "9")[1]
    assert "Deep mode adds 2 to extract" in out and "stop at 9" in out
    assert "No more start after $2.50." in run(Fake(), "--dry-run", "--backend", "cli", "--max-cost", "2.5")[1]


def test_an_unusable_cache_is_noticed_before_any_call(run, tmp_path, monkeypatch):
    (tmp_path / "file").write_text("x", encoding="utf-8")
    llm = Fake()
    assert run(llm, "--cache-dir", "file/sub")[0] == 2 and "--no-cache" in run.err and not llm.seen
    monkeypatch.setattr(cli, "user_cache", lambda: None)
    assert run(llm)[0] == 2 and "--cache-dir" in run.err and not llm.seen
    assert run(llm, "--no-cache")[0] == 1


@pytest.mark.skipif(os.name != "posix", reason="Windows has no such permissions")
def test_others_cannot_read_the_saved_answers(run, tmp_path, monkeypatch):
    usual, own = tmp_path.parent / f"{tmp_path.name}-cache", tmp_path / "shared"
    for folder in (usual, own):
        folder.mkdir()
        folder.chmod(0o755)
    run(Fake())
    run(Fake(), "--cache-dir", str(own))
    assert usual.stat().st_mode & 0o777 == 0o700
    assert own.stat().st_mode & 0o777 == 0o755  # somebody may share it on purpose

    def refuse(*a, **k):
        raise PermissionError("not the owner")

    usual.chmod(0o755)
    monkeypatch.setattr(cli.Path, "chmod", refuse)
    assert run(Fake())[0] == 1  # the folder can still be used


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_the_program_starts_without_a_user_folder(monkeypatch, platform):
    def nobody():
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(cli.sys, "platform", platform)
    monkeypatch.setattr(cli.Path, "home", nobody)
    for name in ("LOCALAPPDATA", "XDG_CACHE_HOME"):
        monkeypatch.delenv(name, raising=False)
    assert cli.user_cache() is None and cli.parser().parse_args(["docs"])


def test_a_failed_check_leaves_no_empty_report(run, tmp_path):
    class NoQuota(Fake):
        def ask(self, *a, **k):
            raise Unavailable("usage limit")

    assert run(NoQuota(), "-o", "r.md")[0] == 2 and not (tmp_path / "r.md").exists()
    assert "ask them before" in run.err  # also read by programs that would try the next API key
    (tmp_path / "r.md").write_text("old", encoding="utf-8")
    assert run(NoQuota(), "-o", "r.md")[0] == 2 and (tmp_path / "r.md").read_text(encoding="utf-8") == "old"


def test_a_check_that_was_stopped_still_gives_a_report(run, tmp_path):
    class Stopped(Fake):
        def ask(self, system, *a, **k):
            if system == P.JUDGE:
                raise Unavailable("usage limit")
            return super().ask(system, *a, **k)

    assert run(Stopped(), "-o", "r.md")[0] == 2
    assert "not judged" in (tmp_path / "r.md").read_text(encoding="utf-8")
    assert "report is incomplete" in run.err and "resume" in run.err


def test_consent_to_a_bill_is_not_taken_from_a_shared_file(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.docsistent]\naccept-cost = true", encoding="utf-8")
    with pytest.raises(ConfigError, match="only on the command line"):
        options(tmp_path / "pyproject.toml")


def test_who_pays(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.delenv("DOCSISTENT_API_KEY", raising=False)
    for x in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(x, raising=False)
    names = ("api", "openai", "cli", "opencode", "ollama", "openai-compatible")
    assert [chat.billed(x) for x in names] == ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "", "", "", ""]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert chat.billed("cli") == "ANTHROPIC_API_KEY"


class Silent:
    """A model that finds nothing."""

    gives_odds, max_calls = False, None

    def ask(self, system, prompt, schema, *rest, **more):
        return {k: [] if v.get("type") == "array" else "" for k, v in schema["properties"].items()}


def test_options_that_a_small_model_does_not_use_are_named(run):
    code, _ = run(Silent(), "--small-model", "--model", "m", "--passes", "2", "--batch-chars", "5000")
    assert code == 0 and "--passes, --batch-chars not used" in run.err
    run(Silent(), "--model", "qwen:7b", "--backend", "ollama")
    assert "taken for a small model" in run.err


def test_what_a_check_has_cost():
    llm = SimpleNamespace(calls=3, cached=1, cost=0.5, estimated=False, unpriced=None, tokens=[0, 0])
    assert cli._spent(llm, time.time()) == "3 model calls, 1 from cache, 0 s, $0.50 at API list prices"
    llm.estimated, llm.unpriced, llm.tokens = True, "m", [1200, 7]
    said = cli._spent(llm, time.time())
    assert "1,200 tokens read and 7 written, about $0.50" in said and "without the calls to m, whose price" in said


def test_only_its_own_report_is_there(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    Path("d").mkdir()
    Path("d/a.md").write_text("[x](no.md)")
    assert cli.main(["d", "--mode", "links", "--format", "md", "-o", "d/report.md"]) == 1
    Path("d/a.md").unlink()
    assert cli.main(["d", "--mode", "links", "--format", "md", "-o", "d/report.md"]) == 2
    assert "nothing to check except the report itself" in capsys.readouterr().err


def test_a_dry_run_tells_what_is_missing_and_what_links_cost(run, tmp_path):
    (tmp_path / "docs" / "c.pdf").write_bytes(b"damaged")
    code, out = run(Silent(), "--dry-run", "--mode", "links")
    assert code == 0 and "no model calls" in out and "missing from the check" in run.err


def test_a_half_character_cannot_stop_the_report(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("a.md").write_text("[x](no.md)")
    monkeypatch.setattr(cli, "check_links", lambda docs: [BrokenLink("a.md", 1, "\ud800.md", "no\ud800")])
    for fmt in FORMATS:
        assert cli.main(["a.md", "--mode", "links", "--format", fmt, "-o", f"new.{fmt}.out"]) == 1
        assert Path(f"new.{fmt}.out").read_text(encoding="utf-8")


def test_a_file_name_that_is_no_text_is_reported_and_accepted(tmp_path, monkeypatch, capsys):
    """As Linux gives a name in an old encoding."""
    monkeypatch.chdir(tmp_path)
    name = "b\udcff.md"
    try:
        Path(name).write_text("[x](no.md)")
    except (OSError, UnicodeError):
        pytest.skip("this system has no such names")
    for fmt in FORMATS:
        assert cli.main([".", "--mode", "links", "--format", fmt]) == 1
    assert quote(os.fsencode(name)) in capsys.readouterr().out
    cli.main([".", "--mode", "links", "--baseline", "b.json", "--update-baseline"])
    assert cli.main([".", "--mode", "links", "--baseline", "b.json"]) == 0


def test_web_addresses_are_requested_only_if_asked(run, monkeypatch):
    asked = []
    monkeypatch.setattr(cli, "check_urls", lambda docs, log: asked.append(len(docs)) or [])
    run(Silent(), "--mode", "links")
    run(Silent(), "--mode", "links", "--check-urls")
    assert asked == [2]
