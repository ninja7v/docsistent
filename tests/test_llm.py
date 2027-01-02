"""The API backend against a local stand-in server, the CLI backend, and the cache."""

import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from docsistent.llm import LLM, STR, LLMError, Unavailable, arr, obj
from docsistent.models import MODELS

SCHEMA = obj(x=STR)

pytestmark = pytest.mark.xdist_group("anthropic")  # loading that package takes longer than all these tests


@pytest.fixture
def server(monkeypatch):
    state = {"status": 200, "stop": "end_turn", "requests": [], "message": "no", "blocks": None}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            state["requests"].append((self.path, dict(self.headers), body))
            if state["status"] != 200:
                data, kind = (
                    json.dumps({"type": "error", "error": {"type": "e", "message": state["message"]}}),
                    "application/json",
                )
            else:
                usage = {"input_tokens": 1, "cache_read_input_tokens": 4, "output_tokens": 1}
                events = [
                    {
                        "type": "message_start",
                        "message": {
                            "id": "m",
                            "type": "message",
                            "role": "assistant",
                            "model": "x",
                            "content": [],
                            "stop_reason": None,
                            "stop_sequence": None,
                            "usage": usage,
                        },
                    },
                    *(
                        x
                        for i, b in enumerate(state["blocks"] or [{"type": "text", "text": '{"x": "ok"}'}])
                        for x in (
                            {"type": "content_block_start", "index": i, "content_block": b},
                            {"type": "content_block_stop", "index": i},
                        )
                    ),
                    {
                        "type": "message_delta",
                        "delta": {"stop_reason": state["stop"], "stop_sequence": None},
                        "usage": {"output_tokens": 5},
                    },
                    {"type": "message_stop"},
                ]
                data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
                kind = "text/event-stream"
            self.send_response(state["status"])
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data.encode())

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    yield state
    srv.shutdown()


def test_api_call_and_cache(server, tmp_path):
    llm = LLM(cache=tmp_path / "c")
    assert llm.backend == "api"
    assert llm.ask("sys", "hello", SCHEMA, "low") == {"x": "ok"} == llm.ask("sys", "hello", SCHEMA, "low")
    assert (llm.calls, llm.cached, len(server["requests"])) == (1, 1, 1)
    assert llm.tokens == [5, 5]  # with those that the provider had cached
    body = server["requests"][0][2]
    assert body["output_config"] == {"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}}
    llm.ask("sys", "other", SCHEMA, "low")
    assert llm.calls == 2


def test_api_failures(server):
    llm = LLM()
    server["stop"] = "max_tokens"
    with pytest.raises(LLMError, match="max_tokens"):
        llm.ask("s", "p", SCHEMA)
    server["status"], server["requests"] = 401, []
    with pytest.raises(Unavailable):
        llm.ask("s", "p", SCHEMA)
    assert len(server["requests"]) == 1


@pytest.mark.parametrize("rest", ['{"x": "ok"}', '"ok"}'])  # started again, or continued
def test_api_answer_after_a_fallback(server, rest):
    server["blocks"] = [
        {"type": "text", "text": '{"x": '},
        {"type": "fallback", "from": {"model": "a"}, "to": {"model": "b"}},
        {"type": "text", "text": rest},
    ]
    assert LLM().ask("s", "p", SCHEMA) == {"x": "ok"}


@pytest.mark.parametrize("status, message", [(402, "pay"), (400, "Your credit balance is too low")])
def test_api_without_credit_stops_at_once(server, status, message):
    server["status"], server["message"] = status, message
    with pytest.raises(Unavailable):
        LLM().ask("s", "p", SCHEMA)
    assert len(server["requests"]) == 1


@pytest.fixture
def claude(monkeypatch):
    """The claude command, replaced by a canned answer."""
    seen = []

    def install(answer):
        def run(cmd, **k):
            seen.append((cmd, k["input"]))
            assert k["env"]["DISABLE_PROMPT_CACHING"] == "1"  # stored prompts cost double
            return subprocess.CompletedProcess(
                cmd, 0, answer if isinstance(answer, str) else json.dumps(answer), "oops"
            )

        monkeypatch.setattr("docsistent.safe.shutil.which", lambda name: "claude")
        monkeypatch.setattr("docsistent.llm.subprocess.run", run)
        return seen

    return install


def test_cli_answer_and_cost(claude):
    seen = claude({"structured_output": {"x": "ok"}, "total_cost_usd": 0.5})
    llm = LLM("cli")
    assert llm.ask("sys", "document text", SCHEMA, stage="read") == {"x": "ok"}
    assert llm.cost == 0.5 and llm.stage_cost == {"read": 0.5}
    ((cmd, stdin),) = seen
    assert stdin == "document text" and "document text" not in cmd
    assert cmd[cmd.index("--tools") + 1] == ""


def test_documents_cannot_attach_files_to_the_prompt_of_claude_code(claude):
    seen = claude({"structured_output": {"x": "a\uff20b.c"}})
    assert LLM("cli").ask("sys", "see @/etc/passwd", SCHEMA) == {"x": "a@b.c"}
    assert seen[0][1] == "see \uff20/etc/passwd"


@pytest.mark.parametrize(
    "answer, error, calls",
    [
        ({"is_error": True, "result": "You've hit your 5-hour limit"}, Unavailable, 1),
        ({"is_error": False, "result": "no"}, LLMError, 2),
        ("not json", LLMError, 2),
    ],
)
def test_cli_failures(claude, answer, error, calls):
    seen = claude(answer)
    with pytest.raises(error):
        LLM("cli").ask("s", "p", SCHEMA)
    assert len(seen) == calls


BAD = [{}, {"x": 1}, {"x": None}, {"x": "ok", "y": "more"}]


@pytest.mark.parametrize("answer", BAD)
def test_an_answer_of_another_form_is_refused_and_not_saved(server, claude, tmp_path, answer):
    server["blocks"] = [{"type": "text", "text": json.dumps(answer)}]
    with pytest.raises(LLMError, match="form"):
        LLM("api", cache=tmp_path).ask("s", "p", SCHEMA)
    assert len(server["requests"]) == 2  # asked again once
    seen = claude({"structured_output": answer, "total_cost_usd": 0.5})
    llm = LLM("cli", cache=tmp_path)
    with pytest.raises(LLMError, match="form"):
        llm.ask("s", "p", SCHEMA)
    assert len(seen) == 2 and llm.cost == 1 and not list(tmp_path.glob("*.json"))


def test_a_saved_answer_of_another_form_is_not_used(claude, tmp_path):
    claude({})
    llm = LLM("cli", cache=tmp_path)
    schema = obj(findings=arr(STR))
    asked = []
    llm._cli = lambda *a: asked.append(1) or {"findings": ["x"]}
    assert llm.ask("s", "p", schema) == llm.ask("s", "p", schema) == {"findings": ["x"]} and len(asked) == 1
    (file,) = tmp_path.glob("*.json")
    for bad in ('{"findings": "x"}', "[]", "{", "null"):
        file.write_text(bad, encoding="utf-8")
        assert llm.ask("s", "p", schema) == {"findings": ["x"]}
    assert len(asked) == 5


def test_the_number_of_calls_can_be_limited(claude, tmp_path):
    claude({})
    llm = LLM("cli", cache=tmp_path, max_calls=2)

    def failing_first(*a):
        if llm._started == 1:
            raise LLMError("boom")
        return {"x": "y"}

    llm._cli = failing_first
    schema = obj(x=STR)
    assert llm.ask("s", "p", schema) == {"x": "y"}  # the failed try counts too
    with pytest.raises(Unavailable, match="limit of 2"):
        llm.ask("s", "other", schema)
    assert llm.ask("s", "p", schema) == {"x": "y"}  # saved answers are free


def test_the_cost_can_be_limited(claude, tmp_path):
    claude({})
    llm = LLM("cli", cache=tmp_path, max_cost=0.5)

    def paid(*a):
        llm.cost += 0.3
        return {"x": "y"}

    llm._cli = paid
    schema = obj(x=STR)
    llm.ask("s", "1", schema)
    llm.ask("s", "2", schema)
    with pytest.raises(Unavailable, match=r"limit of \$0.50"):
        llm.ask("s", "3", schema)
    assert llm.ask("s", "1", schema) == {"x": "y"}  # saved answers are free


def test_the_api_counts_its_cost(server):
    llm = LLM("api", max_cost=1)
    llm.ask("s", "p", SCHEMA, stage="read")
    price = MODELS["claude-opus-5-6"].price
    assert price.input * 5e-6 < llm.cost <= (price.written * 5 + price.output * 5) / 1e6
    assert llm.stage_cost == {"read": llm.cost} and not llm.estimated


def test_pictures_are_sent_to_claude_code_as_a_stream(claude, tmp_path):
    last = json.dumps({"structured_output": {"x": "ok"}, "total_cost_usd": 0.5})
    seen = claude('{"type": "system"}\n' + last + "\n")
    llm = LLM("cli", cache=tmp_path)
    image = b"\x89PNG..."
    assert llm.ask("sys", "a@b", SCHEMA, images=[image]) == {"x": "ok"} and llm.cost == 0.5
    ((cmd, stdin),) = seen
    assert cmd[cmd.index("--tools") + 1] == "" and cmd[cmd.index("--input-format") + 1] == "stream-json"
    assert cmd.count("--output-format") == 1 and cmd[cmd.index("--output-format") + 1] == "stream-json"
    picture, text = json.loads(stdin)["message"]["content"]
    assert picture["source"] == {"type": "base64", "media_type": "image/png", "data": "iVBORy4uLg=="}
    assert text["text"] == "a\uff20b"  # no file can be named
    llm.ask("sys", "a@b", SCHEMA, images=[image])
    assert len(seen) == 1
    llm.ask("sys", "a@b", SCHEMA, images=[b"GIF89a"])  # another picture is another question
    assert len(seen) == 2


def test_pictures_are_refused_by_backends_that_cannot_send_them(tmp_path):
    llm = LLM("ollama", "m")
    with pytest.raises(LLMError, match="pictures cannot be sent"):
        llm.ask("s", "p", SCHEMA, images=[b"x"])


def test_half_a_character_in_an_answer_is_replaced(monkeypatch, tmp_path):
    """Else the report could not be written, after everything was paid for."""
    sent = []
    monkeypatch.setattr(LLM, "_other", lambda self, system, prompt, *a: sent.append(prompt) or {"x": "a\ud800b"})
    llm = LLM("openai-compatible", "m", tmp_path, "http://127.0.0.1:1/v1")
    for _ in range(2):
        assert llm.ask("s", "file \udcff.md", SCHEMA) == {"x": "a\ufffdb"}
    assert sent == ["file \ufffd.md"] and llm.cached == 1


def test_an_answer_that_cannot_be_saved_is_still_used(monkeypatch, tmp_path):
    def refuse(self, target):
        raise PermissionError("another program reads it")

    monkeypatch.setattr(LLM, "_other", lambda *a: {"x": "ok"})
    monkeypatch.setattr("pathlib.Path.replace", refuse)
    said = []
    llm = LLM("openai-compatible", "m", tmp_path, "http://127.0.0.1:1/v1", log=said.append)
    assert llm.ask("s", "p", SCHEMA) == llm.ask("s", "q", SCHEMA) == {"x": "ok"}
    assert [x.name for x in tmp_path.iterdir()] == [".gitignore"]
    (message,) = said  # once, as a later run pays for these answers again
    assert "another program reads it" in message and "paid for again" in message


@pytest.mark.parametrize("saved", ["", "{", "[]", '{"x": 1}', "null"])
def test_a_damaged_saved_answer_is_asked_for_again(monkeypatch, tmp_path, saved):
    asked = []
    monkeypatch.setattr(LLM, "_other", lambda *a: asked.append(1) or {"x": "ok"})
    llm = LLM("openai-compatible", "m", tmp_path, "http://127.0.0.1:1/v1")
    llm.ask("s", "p", SCHEMA)
    (file,) = tmp_path.glob("*.json")
    file.write_text(saved, encoding="utf-8")
    assert llm.ask("s", "p", SCHEMA) == {"x": "ok"} and len(asked) == 2
    assert json.loads(file.read_text(encoding="utf-8")) == {"x": "ok"}


def test_the_claude_command_that_never_ends(monkeypatch):
    monkeypatch.setattr("docsistent.safe.shutil.which", lambda name: "/bin/claude")

    def run(cmd, **more):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr("docsistent.llm.subprocess.run", run)
    llm = LLM("cli")
    with pytest.raises(LLMError, match="timed out"):
        llm.ask("s", "p", SCHEMA)
    assert llm.estimated  # it may have cost something
