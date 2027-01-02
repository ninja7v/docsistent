"""The benchmark scripts must not turn failed calls into good scores."""

import importlib.util
import re
from pathlib import Path

import pytest
from test_pipeline import Fake

from docsistent import prompts as P
from docsistent.errors import LLMError
from docsistent.prices import Price


def script(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parent.parent / "bench" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_proof_check_stops_when_calls_fail():
    with pytest.raises(SystemExit, match="failed"):
        script("proof_check").main(Fake(fail=(P.FORMALISE,)))


def test_every_set_in_the_readme_exists():
    assert {"httpx", "redis", "big"} <= set(script("bench").SETS)


def test_labels_of_the_corrections_are_complete():
    fixes = script("labelled").FIXES
    assert len({f["id"] for f in fixes}) == len(fixes) >= 17
    for f in fixes:
        assert all(re.fullmatch("[0-9a-f]{40}", f[when]) for when in ("before", "after")) and f["before"] != f["after"]
        assert f["files"] and len(f["sides"]) == 2 and all(side["before"] for side in f["sides"]), f["id"]


def test_a_contradiction_counts_only_with_both_sides():
    cites = script("labelled").cites
    f = {"evidence": [{"doc": "a.md", "line": 4, "end": 5}, {"doc": "b.md", "line": 9, "end": 9}]}
    assert cites(f, [("a.md", 5)]) and cites(f, [("x.md", 1), ("b.md", 9)])
    assert cites(f, [("a.md", 6)]) and not cites(f, [("a.md", 7)])  # the next line can hold the other half
    assert not cites(f, [("b.md", 5)]) and not cites(f, [])


def test_articles_are_split_into_sentences():
    text = 'One is 3.5 km. Two!\n\n"Three" is e.g. small. Four'
    assert script("labelled").sentences(text) == ["One is 3.5 km.", "Two!", '"Three" is e.g. small.', "Four"]


def test_saved_answers_never_lead_to_a_paid_call(tmp_path, monkeypatch):
    labelled = script("labelled")
    monkeypatch.setattr(labelled, "WORK", tmp_path)
    monkeypatch.setattr("docsistent.safe.shutil.which", lambda name: "claude")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    with pytest.raises(LLMError, match="limit of 0"):
        labelled.model(saved=True).ask("s", "p", {"type": "string"})
    asked = []
    monkeypatch.setattr(labelled.cli, "main", asked.append)
    with pytest.raises(SystemExit):
        labelled.report("before", True, ["--backend", "codex", "--max-calls", "9"])
    assert asked[0][-2:] == ["--max-calls", "0"]  # the last one counts


def test_repeated_runs_keep_their_answers_apart(tmp_path, monkeypatch):
    labelled = script("labelled")
    monkeypatch.setattr(labelled, "WORK", tmp_path)
    monkeypatch.setattr("docsistent.safe.shutil.which", lambda name: "claude")
    asked = []
    monkeypatch.setattr(labelled.cli, "main", asked.append)
    for run in (1, 2):
        with pytest.raises(SystemExit):
            labelled.report("before", True, [], run)
        assert labelled.model(True, run).cache == labelled.answers(run)
    folders = [x[x.index("--cache-dir") + 1] for x in asked]
    assert folders == [str(tmp_path / "answers"), str(tmp_path / "answers-2")]


def test_the_table_of_models_is_compared_with_the_list():
    models = script("models")
    table = {
        "a-1-5": models.Model(100, True, Price(1, 2)),
        "b": models.Model(200, False, Price(1, 3)),
        "gone": models.Model(1, True, Price(1, 2)),
    }

    def listed(name, tokens, *kinds, created=0):
        return {
            "id": name,
            "context_length": tokens,
            "created": created,
            "architecture": {"input_modalities": ["text", *kinds]},
            "pricing": {"prompt": "0.000001", "completion": "0.000002"},
        }

    found = models.compare(
        table,
        [listed("x/a-1.5", 100, "image"), listed("x/b", 150, "image"), listed("x/c", 9), listed("other/d", 9)],
    )
    assert found == [
        "b: images False here, True in the list",
        "b: 200 tokens here, only 150 in the list",
        "b: $1/3 here, $1/2 in the list",
        "gone: not in the list",
        "not in the table: x/c, 9 tokens",
    ]


def test_options_that_would_be_ignored_are_refused(tmp_path, monkeypatch):
    labelled = script("labelled")
    monkeypatch.setattr(labelled, "REAL", tmp_path)
    (tmp_path / "articles.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(labelled.sys, "argv", ["labelled.py", "after", "--backend", "codex"])
    monkeypatch.setattr(labelled.sys.stdout, "reconfigure", lambda **k: None, raising=False)
    with pytest.raises(SystemExit, match="no options"):
        labelled.main()
