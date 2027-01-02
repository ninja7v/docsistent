import json
import os
import runpy
import shutil
import sys
import threading
from pathlib import Path

import pytest

import docsistent.cli as cli
from docsistent.agents import AGENTS
from docsistent.chat import PROVIDERS
from docsistent.formats import isolated

sys.path.append(str(isolated.WORKER))  # last, as its modules have common names
WORKER = runpy.run_path(str(isolated.WORKER / "__main__.py"))
ONE = threading.Lock()  # in its own process, the worker has no threads


def pytest_xdist_auto_num_workers(config):
    """Starting the helpers takes two seconds, which is only worth it for many tests."""
    few = config.option.keyword or (config.args_source.name == "ARGS" and len(config.args) < 4)
    return 0 if few else min(8, os.cpu_count() or 1)


def directly(kind, body):
    with ONE:
        return json.loads(WORKER["answer"](kind, body))


@pytest.fixture(autouse=True)
def without_a_process(request, monkeypatch):
    """Starting the worker takes longer than most tests. Those with the mark `process` are about that, and do it."""

    if not request.node.get_closest_marker("process"):
        monkeypatch.setattr(isolated, "_ask", directly)


@pytest.fixture(autouse=True)
def no_access(monkeypatch):
    """As on a machine without AI programs and keys: a test that needs one brings a stand-in, and none costs money."""
    find, programs = shutil.which, {"claude", *(x.command for x in AGENTS.values())}

    def which(name, *args, **more):
        found = find(name, *args, **more)
        installed = name in programs and found and Path(found).is_absolute()
        return None if installed else found

    monkeypatch.setattr("docsistent.safe.shutil.which", which)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", *(x.key for x in PROVIDERS.values() if x.key)):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Runs the program on two small documents, with a stand-in for the model."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# Client\nThe default timeout is 30 seconds.", encoding="utf-8")
    (tmp_path / "docs" / "b.md").write_text(
        "# Reference\n`timeout` defaults to 60 seconds. [x](no.md)", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "user_cache", lambda: tmp_path.parent / f"{tmp_path.name}-cache")

    def go(llm, *args):
        usual = {"calls": 1, "cached": 0, "cost": 0, "tokens": [0, 0], "stage_cost": {}}
        for k, v in (usual | {"estimated": False, "unpriced": None}).items():
            setattr(llm, k, v)

        def make(backend, model, *rest):
            llm.backend, llm.model = "cli" if backend == "auto" else backend, model
            return llm

        monkeypatch.setattr(cli, "LLM", make)
        code = cli.main(["docs", *args])
        go.err = (captured := capsys.readouterr()).err
        return code, captured.out

    return go
