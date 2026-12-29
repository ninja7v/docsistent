"""The benchmark scripts must not turn failed calls into good scores."""

import importlib.util
from pathlib import Path

import pytest
from test_pipeline import Fake

from docsistent import prompts as P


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
