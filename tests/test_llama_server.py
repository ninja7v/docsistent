"""With a real llama-server of llama.cpp and a tiny model, whose answers are poor: only their form is checked.

CI starts the server, see .github/workflows/test.yml. To run this yourself:

    llama-server -hf ggml-org/Qwen3-0.6B-GGUF:Q4_0 -c 16384 --reasoning-budget 200 --api-key test
    DOCSISTENT_TEST_LLAMA=http://127.0.0.1:8080/v1 uv run pytest tests/test_llama_server.py
"""

import json
import os

import pytest

from docsistent import chat, cli
from docsistent.llm import INT, LLM, STR, LLMError, Unavailable, arr, fits, obj, reading_size

URL = os.environ.get("DOCSISTENT_TEST_LLAMA")
NAME = "openai-compatible"
CONTEXT = 16_384
SCHEMA = obj(colour=STR, numbers=arr(INT))
pytestmark = pytest.mark.skipif(not URL, reason="DOCSISTENT_TEST_LLAMA has no address of a llama-server")


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("DOCSISTENT_API_KEY", "test")


def model(**more):
    return LLM(NAME, "any-name", None, URL, **more)


def test_it_is_recognised():
    served = chat.llama(NAME, URL, "any-name")
    assert served.context == CONTEXT and 0 < served.parameters < 2_000_000_000
    assert reading_size(NAME, "any-name", URL) == (CONTEXT - chat.ANSWER_TOKENS) * 1.5


@pytest.mark.parametrize("effort", ["low", "medium"])  # without and with thinking
def test_answers_have_the_form_that_was_asked_for(effort):
    llm = model()
    data = llm.ask("Be brief.", "Give the colour of the sky and two numbers.", SCHEMA, effort)
    assert fits(data, SCHEMA) and all(llm.tokens)


def test_it_tells_how_likely_yes_is():
    llm = model()
    assert llm.gives_odds and isinstance(llm.odds("Answer yes or no.", "Is snow white?"), float)


def test_a_long_text_is_read_completely():
    text = "".join(f"Setting {n} has the default {n * 7} and is read at the start.\n" for n in range(400))
    llm = model()
    llm.ask("Be brief.", f"{text}\nGive a colour and two numbers.", SCHEMA, "low")
    assert llm.tokens[0] > len(text) / 6


def test_a_text_that_is_too_long_is_refused():
    with pytest.raises(LLMError, match=r"context size.*larger context"):
        model().ask("s", "The timeout is 30 seconds. " * 5000, SCHEMA)


def test_a_wrong_key_stops_the_check(monkeypatch):
    monkeypatch.setenv("DOCSISTENT_API_KEY", "wrong")
    with pytest.raises(Unavailable, match="401"):
        model().ask("s", "p", SCHEMA)


def test_a_server_that_does_not_run():
    with pytest.raises(LLMError, match="cannot reach"):
        LLM(NAME, "m", None, "http://127.0.0.1:9/v1").ask("s", "p", SCHEMA)


def test_a_whole_check(tmp_path):
    (tmp_path / "a.md").write_text("# Limits\n\nThe upload limit is 10 MB per file.\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("# Uploads\n\nThe upload limit is 50 MB per file.\n", encoding="utf-8")
    out = tmp_path / "out.json"
    options = ["--backend", NAME, "--base-url", URL, "--model", "any-name", "--no-cache", "--accept-cost"]
    assert cli.main([str(tmp_path), *options, "--format", "json", "-o", str(out)]) in (0, 1)
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["stats"]["calls"] and report["findings"] is not None and not report["warnings"]
