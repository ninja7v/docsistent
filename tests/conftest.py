import pytest

import docsistent.cli as cli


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
        for k, v in {"calls": 1, "cached": 0, "cost": 0, "tokens": [0, 0], "stage_cost": {}}.items():
            setattr(llm, k, v)

        def make(backend, model, *rest):
            llm.backend, llm.model = "cli" if backend == "auto" else backend, model
            return llm

        monkeypatch.setattr(cli, "LLM", make)
        code = cli.main(["docs", *args])
        go.err = (captured := capsys.readouterr()).err
        return code, captured.out

    return go
