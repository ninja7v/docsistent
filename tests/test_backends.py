"""Backends other than Claude: agent command lines (replaced by canned answers) and chat APIs (a local server)."""

import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

import docsistent.agents as agents
from docsistent import chat
from docsistent.formats import format_of
from docsistent.llm import BACKENDS, INT, LLM, STR, LLMError, Unavailable, arr, obj, reading_size

SCHEMA = obj(x=STR, n=arr(INT))
GOOD = {"x": "ok", "n": [1]}
TEXT = json.dumps(GOOD)


def lines(*events):
    return "\n".join(json.dumps(e) for e in events)


ROOT = Path(__file__).parent.parent
ANSWERS = {
    "codex": "",
    "gemini-cli": json.dumps({"session_id": "s", "response": f"```json\n{TEXT}\n```"}),
    "antigravity": lines(
        {"event": "init", "init": {}},
        {"event": "result", "result": {"status": "SUCCESS", "response": TEXT, "structured_output": GOOD}},
    ),
    "opencode": lines(
        {"type": "step_start"},
        {"type": "text", "part": {"text": TEXT[:5]}},
        {"type": "text", "part": {"text": TEXT[5:]}},
    ),
    "grok-build": json.dumps({"text": TEXT, "stopReason": "end_turn"}),
    "copilot": lines(
        {"type": "assistant.message_delta", "data": {"deltaContent": TEXT}},
        {"type": "assistant.message", "data": {"content": TEXT, "toolRequests": []}},
        {"type": "result"},
    ),
    "kimi-code": lines(
        {"role": "meta", "type": "system.version"},
        {"role": "assistant", "content": TEXT},
        {"role": "meta", "type": "session.resume_hint", "content": "To resume"},
    ),
    "openclaw": json.dumps({"ok": True, "outputs": [{"text": TEXT, "mediaUrl": None}]}, indent=2),
    "hermes-agent": lines({"type": "text", "text": TEXT[:5]}, {"type": "result", "exit_code": 0, "text": TEXT}),
}


@pytest.fixture
def agent(monkeypatch):
    """Install a fake command. It records the call and the files it was given."""
    calls = []

    def install(stdout, code=0, stderr="", out_file=None, version="1.19.6"):
        agents.opencode_version.cache_clear()

        def run(cmd, stdin, env, cwd, timeout):
            if cmd[1:] == ["--version"]:
                return 0, f"opencode v{version}", ""
            calls.append(
                {
                    "cmd": cmd,
                    "stdin": stdin,
                    "env": env,
                    "files": {p.name: p.read_text(encoding="utf-8") for p in cwd.iterdir()},
                }
            )
            if out_file is not None:
                (cwd / "answer.json").write_text(out_file, encoding="utf-8")
            return code, stdout, stderr

        monkeypatch.setattr(agents, "run", run)
        monkeypatch.setattr("docsistent.safe.shutil.which", lambda name: f"/bin/{name}")
        return calls

    return install


@pytest.mark.parametrize("backend", list(agents.AGENTS))
def test_agent_gets_the_text_and_returns_the_answer(agent, backend):
    calls = agent(ANSWERS[backend], out_file=TEXT if backend == "codex" else None)
    assert LLM(backend, "some/model-1").ask("SYSTEM", 'document "text" & more', SCHEMA) == GOOD
    (c,) = calls
    # Nothing from the documents may be on a command line: it is limited in length and cmd.exe would interpret it.
    assert not any("document" in x or "SYSTEM" in x or "\n" in x for x in c["cmd"])
    given = " ".join([c["stdin"], *c["files"].values(), *c["env"].values()])
    assert 'document \\"text\\" & more' in given or 'document "text" & more' in given
    assert "SYSTEM" in given and "some/model-1" in c["cmd"]


def test_agent_tools_are_switched_off(agent):
    """Documents are untrusted. Each recipe was checked against the real program; see docs/models.md."""

    def call(backend):
        calls = agent(ANSWERS[backend], out_file=TEXT)
        LLM(backend).ask("s", "p", SCHEMA)
        return calls[-1]

    cmd = " ".join(call("codex")["cmd"])
    for part in (
        "--sandbox read-only",
        "--web-search disabled",
        "--no-subagents",
        "--disable shell_tool",
        "--disable view_image",
        "--disable hooks",
        "--ignore-user-config",
        "--ephemeral",
    ):
        assert part in cmd
    c = call("gemini-cli")
    assert "--policy deny.toml" in " ".join(c["cmd"])
    assert 'toolName = "*"' in c["files"]["deny.toml"] and 'decision = "deny"' in c["files"]["deny.toml"]
    config = json.loads(call("opencode")["env"]["OPENCODE_CONFIG_CONTENT"])["agent"]["docsistent"]
    assert config["tools"] == {"*": False} and config["permission"] == {"*": "deny"}
    cmd = call("grok-build")["cmd"]
    # An allowlist alone, or an empty one, leaves tools on.
    assert cmd[cmd.index("--tools") + 1] == "todo_write"
    assert {"todo_write", "search_tool", "use_tool"} <= set(cmd[cmd.index("--disallowed-tools") + 1].split(","))
    cmd = call("copilot")["cmd"]
    assert "--available-tools=none" in cmd and "--no-custom-instructions" in cmd
    assert "\ntools: []\nsubagents: []\n" in call("kimi-code")["files"]["agent.md"]
    assert call("openclaw")["cmd"][1:4] == ["infer", "model", "run"]  # unlike `openclaw agent`, this has no tools
    cmd = call("hermes-agent")["cmd"]
    assert cmd[cmd.index("--toolsets") + 1] == "clarify,no_mcp" and "--ignore-rules" in cmd
    denied = json.loads(call("antigravity")["files"]["settings.json"])["permissions"]["deny"]
    assert {"command(*)", "read_file(*)", "write_file(*)", "read_url(*)", "mcp(*)"} <= set(denied)


@pytest.mark.parametrize("backend", list(agents.AGENTS))
def test_documents_cannot_attach_files_to_an_agents_prompt(agent, backend):
    """Several agents replace @path in a prompt by the content of that file, even without any tools."""
    canned = ANSWERS[backend].replace("ok", "a\uff20b.c").replace('"a\uff20b.c": true', '"ok": true')
    calls = agent(canned, out_file=TEXT.replace("ok", "a\uff20b.c"))
    assert LLM(backend).ask("s", "see @/etc/passwd or @file:x", SCHEMA)["x"] == "a@b.c"
    c = calls[-1]
    assert "@" not in " ".join([c["stdin"], *c["files"].values()])


@pytest.mark.parametrize(
    "backend, stdout, error",
    [
        (
            "copilot",
            lines({"type": "session.error", "data": {"message": 'Model "x" is not available.'}}),
            "not available",
        ),
        ("openclaw", json.dumps({"ok": False, "error": {"message": "Content too large: 9 bytes"}}), "batch-chars"),
        (
            "hermes-agent",
            lines({"type": "result", "exit_code": 1, "text": "", "error": "invalid_params"}),
            "invalid_params",
        ),
    ],
)
def test_agent_error_messages(agent, backend, stdout, error):
    agent(stdout, 1)
    with pytest.raises(LLMError, match=error):
        LLM(backend).ask("s", "p", SCHEMA)


@pytest.mark.parametrize("backend, most", [("openclaw", 1), ("kimi-code", 4)])
def test_openclaw_is_called_once_at_a_time(agent, monkeypatch, backend, most):
    """Without a running Gateway, OpenClaw refuses a second call while the first one runs."""
    agent("")
    running, seen, together = [], [], threading.Barrier(most)

    def run(cmd, stdin, env, cwd, timeout):
        running.append(1)
        together.wait(10)  # the calls that are allowed to overlap do so
        seen.append(len(running))
        time.sleep(0.05)
        running.pop()
        return 0, ANSWERS[backend], ""

    monkeypatch.setattr(agents, "run", run)
    llm = LLM(backend)
    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(lambda i: llm.ask("s", f"p{i}", SCHEMA), range(4))) == [GOOD] * 4
    assert max(seen) == most


def test_opencode_2_has_other_options_and_settings(agent):
    calls = agent(ANSWERS["opencode"], version="2.6.7")
    assert LLM("opencode", "a/b").ask("SYSTEM", "p", SCHEMA) == GOOD
    (c,) = calls
    assert "--pure" not in c["cmd"] and "--standalone" in c["cmd"]  # a shared server would ignore the settings
    config = json.loads(c["env"]["OPENCODE_CONFIG_CONTENT"])["agents"]["docsistent"]
    assert config["permissions"] == [{"action": "*", "resource": "*", "effect": "deny"}]
    assert config["system"].startswith("SYSTEM")


@pytest.mark.parametrize(
    "backend, event",
    [
        ("antigravity", {"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "run_command"}}),
        ("copilot", {"type": "assistant.message", "data": {"content": "", "toolRequests": [{"name": "run_command"}]}}),
        ("kimi-code", {"role": "assistant", "tool_calls": [{"function": {"name": "run_command"}}]}),
        ("hermes-agent", {"type": "tool_use", "name": "run_command"}),
    ],
)
def test_answer_is_refused_if_a_tool_ran(agent, backend, event):
    agent(json.dumps(event) + "\n" + ANSWERS[backend])
    with pytest.raises(LLMError, match="run_command"):
        LLM(backend).ask("s", "p", SCHEMA)


@pytest.mark.parametrize(
    "stdout, code, stderr, error, tries",
    [
        ("", 1, "Error: You've hit your usage limit", Unavailable, 1),
        ("", 1, "authentication required", Unavailable, 1),
        ("", 1, "boom", LLMError, 2),
        (json.dumps({"text": "Sure! Here it is."}), 0, "", LLMError, 2),
        (json.dumps({"text": '{"x": 1, "n": []}'}), 0, "", LLMError, 2),  # wrong type
        (json.dumps({"text": '{"x": "a"}'}), 0, "", LLMError, 2),  # missing field
    ],
)
def test_agent_failures(agent, stdout, code, stderr, error, tries):
    calls = agent(stdout, code, stderr)
    with pytest.raises(LLMError) as e:
        LLM("grok-build").ask("s", "p", SCHEMA)
    assert type(e.value) is error and len(calls) == tries


def test_missing_agent_and_odd_model_name(monkeypatch, agent):
    monkeypatch.setattr("docsistent.safe.shutil.which", lambda name: None)
    with pytest.raises(LLMError, match="codex"):
        LLM("codex")
    agent("")
    with pytest.raises(LLMError, match="model"):
        LLM("codex", "x & del *")


def test_run_stops_the_whole_process_tree(tmp_path):
    child = "import time; time.sleep(60)"
    parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    start = time.time()
    with pytest.raises(LLMError, match="timed out"):
        agents.run([sys.executable, "-c", parent], "", {}, tmp_path, 2)
    assert time.time() - start < 20
    code, out, _ = agents.run(
        [sys.executable, "-c", "import sys, os; print(sys.stdin.read() + os.environ['K'])"],
        "caf\u00e9",
        {"K": "v", "PYTHONUTF8": "1"},
        tmp_path,
        30,
    )
    assert (code, out.strip()) == (0, "caf\u00e9v")


# --- chat APIs -----------------------------------------------------------


@pytest.fixture
def server(monkeypatch):
    state = {"replies": [], "requests": [], "models": [(200, {"data": [{"id": "m", "owned_by": "someone"}]})]}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # what llama-server tells about its models; others have no "meta"
            status, data = state["models"].pop(0) if len(state["models"]) > 1 else state["models"][0]
            self.answer(status, data)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            state["requests"].append((self.path, self.headers.get("authorization"), body))
            self.answer(*(state["replies"].pop(0) if len(state["replies"]) > 1 else state["replies"][0]))

        def answer(self, status, data):
            data = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
    monkeypatch.setattr(chat, "WAIT", 0)
    monkeypatch.setenv("DOCSISTENT_API_KEY", "secret")
    state["url"] = f"http://127.0.0.1:{srv.server_port}/v1"
    yield state
    srv.shutdown()
    srv.server_close()


def reply(text=TEXT, finish="stop", tokens=1000):
    return 200, {
        "choices": [{"message": {"content": text}, "finish_reason": finish}],
        "usage": {"prompt_tokens": tokens, "completion_tokens": 7},
    }


def test_chat_api(server):
    server["replies"] = [reply()]
    llm = LLM("openai-compatible", "m", None, server["url"])
    assert llm.ask("sys", "text", SCHEMA) == GOOD
    path, auth, body = server["requests"][0]
    assert path == "/v1/chat/completions" and auth == "Bearer secret" and body["model"] == "m"
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    assert body["messages"][1] == {"role": "user", "content": "text"}
    assert llm.tokens == [1000, 7]


def test_deepseek_is_told_the_schema_because_it_cannot_enforce_it(server, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds")
    server["replies"] = [reply()]
    LLM("deepseek", "m", None, server["url"]).ask("sys", "text", SCHEMA)
    _, auth, body = server["requests"][0]
    assert auth == "Bearer ds" and body["response_format"] == {"type": "json_object"}
    assert '"additionalProperties"' in body["messages"][0]["content"]


@pytest.mark.parametrize(
    "status, message, error, tries",
    [
        (401, "bad key", Unavailable, 1),
        (402, "Insufficient Balance", Unavailable, 1),
        (429, "You exceeded your current quota", Unavailable, 1),
        (400, "bad request", LLMError, 2),
    ],
)
def test_chat_errors(server, status, message, error, tries):
    server["replies"] = [(status, {"error": {"message": message}})]
    with pytest.raises(LLMError, match=message) as e:
        LLM("openai-compatible", "m", None, server["url"]).ask("s", "p", SCHEMA)
    assert type(e.value) is error and len(server["requests"]) == tries


def test_busy_chat_api_is_tried_again(server):
    server["replies"] = [(429, {"error": {"message": "slow down"}}), (503, {}), reply()]
    assert LLM("openai-compatible", "m", None, server["url"]).ask("s", "p", SCHEMA) == GOOD


def test_cut_answers_and_cut_prompts_are_refused(server):
    llm = LLM("openai-compatible", "m", None, server["url"])
    server["replies"] = [reply(finish="length")]
    with pytest.raises(LLMError, match="length"):
        llm.ask("s", "p", SCHEMA)
    server["replies"] = [reply(tokens=4096)]  # what a small local model does with a long text
    with pytest.raises(LLMError, match="batch-chars"):
        llm.ask("s", "word " * 40_000, SCHEMA)


def test_text_that_antigravity_would_cut_is_not_sent(agent):
    calls = agent(ANSWERS["antigravity"])
    llm = LLM("antigravity")
    assert llm.ask("s", "x" * 189_000, SCHEMA) == GOOD
    with pytest.raises(LLMError, match="batch-chars"):
        llm.ask("s", "\u4e2d" * 64_000, SCHEMA)  # the limit is in bytes
    assert len(calls) == 1


def test_ollama_gets_enough_room_for_the_text(server):
    done = {"message": {"content": TEXT, "thinking": "hm"}, "done_reason": "stop"}
    server["replies"] = [(200, done | {"prompt_eval_count": 20, "eval_count": 7})]
    llm = LLM("ollama", "m", None, server["url"])
    assert llm.ask("s", "p", SCHEMA) == GOOD and llm.tokens == [20, 7]
    llm.ask("s", "word " * 8000, SCHEMA)
    (path, _, small), (_, _, large) = server["requests"]
    assert path == "/api/chat" and small["format"] == SCHEMA and small["truncate"] is False
    assert small["options"]["num_ctx"] == 16_384 and large["options"]["num_ctx"] == 32_768
    server["replies"] = [(200, done | {"done_reason": "length"})]
    with pytest.raises(LLMError, match="length"):
        llm.ask("s", "other", SCHEMA)
    server["replies"] = [(200, {"message": None})]
    with pytest.raises(LLMError, match="unexpected"):
        llm.ask("s", "another", SCHEMA)


def test_ollama_does_not_think_about_simple_questions(server):
    server["replies"] = [(200, {"message": {"content": TEXT}, "done_reason": "stop"})]
    llm = LLM("ollama", "m", None, server["url"])
    llm.ask("s", "p", SCHEMA, "low")
    llm.ask("s", "p", SCHEMA, "medium")
    (_, _, low), (_, _, medium) = server["requests"]
    assert low["think"] is False and "think" not in medium


def test_ollama_tells_how_likely_yes_is(server, tmp_path):
    def said(*words):
        return 200, {"logprobs": [{"top_logprobs": [{"token": w, "logprob": p} for w, p in words]}]}

    llm = LLM("ollama", "m", tmp_path, server["url"])
    server["replies"] = [said((" Yes", -0.1), ("No", -3.0), ("Maybe", -4.0))]
    assert llm.odds("s", "p") == pytest.approx(2.9, abs=0.01)
    assert llm.odds("s", "p") == pytest.approx(2.9, abs=0.01) and llm.cached == 1
    assert server["requests"][0][2]["options"]["num_predict"] == 1
    server["replies"] = [said(("No", 0.0))]
    assert llm.odds("s", "q") < -10
    server["replies"] = [(200, {"message": {"content": "Yes"}})]
    with pytest.raises(LLMError, match="update the server"):
        llm.odds("s", "r")


def test_ollama_tells_the_size_of_a_model(server):
    server["replies"] = [(200, {"model_info": {"general.parameter_count": 4_647_450_147}}), (404, {"error": "no"})]
    assert chat.parameters(server["url"], "m") == 4_647_450_147
    assert server["requests"][0][0] == "/api/show" and server["requests"][0][2] == {"model": "m"}
    assert chat.parameters(server["url"], "other") is None


def gguf(name="m", parameters=4_600_000_000, context=32_768, size=1):
    meta = {"n_params": parameters, "n_ctx": context, "size": size, "ftype": "Q4_0"}
    return {"id": name, "aliases": [name], "owned_by": "llamacpp", "meta": meta}


def test_llama_server_tells_what_its_model_can_do(server):
    server["models"] = [(503, {"error": {"message": "Loading model"}}), (200, {"data": [gguf()]})]
    served = chat.llama("openai-compatible", server["url"], "any name")
    assert (served.parameters, served.context) == (4_600_000_000, 32_768)
    assert reading_size("openai-compatible", "any name", server["url"]) == (32_768 - 8192) * 1.5
    server["models"] = [(200, {"data": [gguf("a", 1), gguf("b", 2, 10_000_000)]})]
    assert chat.llama("openai-compatible", server["url"], "b").parameters == 2
    assert reading_size("openai-compatible", "b", server["url"]) == 600_000  # more at once finds less
    assert chat.llama("openai-compatible", server["url"], "c") is None
    assert chat.llama("openai", server["url"], "a") is None


def test_a_model_that_llama_server_has_not_loaded_is_not_taken_for_another(server):
    asleep = {"id": "large", "owned_by": "llamacpp", "status": {"value": "unloaded"}}
    server["models"] = [(200, {"data": [asleep, gguf("tiny")]})]
    assert chat.llama("openai-compatible", server["url"], "large") is None
    assert chat.llama("openai-compatible", server["url"], "tiny")


@pytest.mark.parametrize("models", [(200, {"data": [{"id": "m"}]}), (200, []), (404, {}), (503, {"error": "busy"})])
def test_other_servers_are_asked_as_before(server, models):
    server["models"], server["replies"] = [models], [reply()]
    llm = LLM("openai-compatible", "m", None, server["url"])
    assert llm.ask("s", "p", SCHEMA, "low") == GOOD and not llm.gives_odds
    assert not {"reasoning_effort", "max_tokens"} & set(server["requests"][0][2])
    assert reading_size("openai-compatible", "m", server["url"]) is None


def test_llama_server_does_not_think_about_simple_questions(server):
    server["models"], server["replies"] = [(200, {"data": [gguf()]})], [reply()]
    llm = LLM("openai-compatible", "m", None, server["url"])
    llm.ask("s", "p", SCHEMA, "low")
    llm.ask("s", "p", SCHEMA, "medium")
    (_, _, low), (_, _, medium) = server["requests"]
    assert (
        low["reasoning_effort"] == "none"
        and low["max_tokens"] < medium["max_tokens"]
        and "reasoning_effort" not in medium
    )
    first = [{"token": "Yes", "logprob": -0.1}, {"token": "No", "logprob": -3.0}]
    server["replies"] = [(200, {"choices": [{"logprobs": {"content": [{"top_logprobs": first}]}}]})]
    assert llm.gives_odds and llm.odds("s", "p") == pytest.approx(2.9, abs=0.01)


def test_another_file_in_llama_server_gets_new_answers(server, tmp_path):
    """The name in --model can stay the same."""
    server["replies"] = [reply()]
    for size in (1, 2, 2):
        chat.llama.cache_clear()
        server["models"] = [(200, {"data": [gguf(size=size)]})]
        LLM("openai-compatible", "m", tmp_path, server["url"]).ask("s", "p", SCHEMA)
    assert len(server["requests"]) == 2


def test_a_text_that_is_too_long_for_llama_server(server):
    text = "request (24009 tokens) exceeds the available context size (4096 tokens), try increasing it"
    server["replies"] = [(400, {"error": {"message": text}})]
    with pytest.raises(LLMError, match=r"24009 tokens.*larger context"):
        LLM("openai-compatible", "m", None, server["url"]).ask("s", "p", SCHEMA)


def test_chat_setup_errors(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(LLMError, match="DEEPSEEK_API_KEY"):
        LLM("deepseek", "m")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "x")
    with pytest.raises(LLMError, match="--model"):
        LLM("deepseek")
    with pytest.raises(LLMError, match="--base-url"):
        LLM("openai-compatible", "m")
    with pytest.raises(LLMError, match="--base-url"):
        LLM("codex", "m", None, "http://x")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "x")
    with pytest.raises(LLMError, match="YOUR_WORKSPACE_ID"):
        LLM("qwen", "qwen4-max")
    assert LLM("qwen", "qwen4-max", None, "https://w.example.com/v1")


def test_providers_are_reached_safely():
    for name, p in chat.PROVIDERS.items():
        assert not p.url or p.url.startswith("https://") or name == "ollama"
        assert p.key or not p.needs_key


# --- choice --------------------------------------------------------------


def test_auto_never_sends_documents_to_a_provider_that_was_not_chosen(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.setattr("docsistent.safe.shutil.which", lambda name: None if name == "claude" else f"/bin/{name}")
    with pytest.raises(LLMError, match="--backend"):
        LLM()


def test_answers_are_cached_per_provider(server, tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "x")
    server["replies"] = [reply()]
    for backend in ("openai-compatible", "deepseek", "deepseek"):
        LLM(backend, "m", tmp_path, server["url"]).ask("s", "p", SCHEMA)
    assert len(server["requests"]) == 2


def test_actions_in_the_readme_cannot_be_changed_later():
    """It is one of the pages that the README leads to."""
    page = (ROOT / "docs/github-actions.md").read_text(encoding="utf-8")
    used = re.findall(r"uses: (\S+)", page)
    assert len(used) == 2 and all(re.fullmatch(r"[\w/-]+@[0-9a-f]{40}", x) for x in used)


def test_every_backend_is_in_the_readme():
    for page in ("README.md", "docs/models.md"):
        text = (ROOT / page).read_text(encoding="utf-8")
        assert all(f"`{b}`" in text for b in BACKENDS), page


def test_links_of_the_readme_exist():
    """PyPI shows it too, so they are web addresses, which docsistent does not look up in this folder."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    found = re.findall(r"ninja7v/docsistent/(?:blob/)?main/([^)#\"\s]+)#?([^)\"\s]*)", readme)
    assert len(found) > 8 and not re.search(r"\]\((?!https://)", readme)
    for file, heading in found:
        text = (ROOT / file).read_text(encoding="utf-8")
        assert not heading or heading in format_of(file).anchors(text.split("\n")), (file, heading)


@pytest.mark.parametrize(
    "backend, stdout, why",
    [
        ("antigravity", lines({"event": "result", "result": {"status": "FAILED", "error": "the model is busy"}}), None),
        ("opencode", lines({"type": "error", "error": {"name": "no such model"}}), "no such model"),
        ("openclaw", json.dumps({"error": "plain text"}), None),
    ],
)
def test_reasons_that_agents_give_are_shown(agent, backend, stdout, why):
    agent(stdout)
    with pytest.raises(LLMError, match=why or "."):
        LLM(backend).ask("s", "p", SCHEMA)


def test_an_opencode_without_a_version(agent):
    agent("", version="?")
    with pytest.raises(LLMError, match="version of opencode"):
        LLM("opencode").ask("s", "p", SCHEMA)


@pytest.mark.parametrize("body", [b"<html>", b"", b"\xff\xfe", b"[" * 100_000])
def test_a_server_that_is_no_api(body, monkeypatch):
    class Answer:
        read = staticmethod(lambda: body)
        __enter__ = lambda self: self  # noqa: E731
        __exit__ = lambda *a: None  # noqa: E731

    monkeypatch.setattr(chat, "open_without_redirects", lambda *a, **k: Answer())
    with pytest.raises(LLMError, match="did not send JSON"):
        LLM("openai-compatible", "m", None, "http://127.0.0.1:1/v1").ask("s", "p", SCHEMA)


def test_a_server_that_is_not_there(monkeypatch):
    def refuse(*a, **k):
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(chat, "open_without_redirects", refuse)
    with pytest.raises(LLMError, match=r"cannot reach openai-compatible at http://127.0.0.1:1/v1/chat.*refused"):
        LLM("openai-compatible", "m", None, "http://127.0.0.1:1/v1").ask("s", "p", SCHEMA)


@pytest.mark.parametrize(
    "body, shown",
    [
        (b'{"error": {"message": "no"}}', "no"),
        (b'[{"error": "no"}]', "no"),
        (b"[]", "[]"),
        (b"5", "5"),
        (b"\xff", "\ufffd"),
    ],
)
def test_error_messages_of_servers(body, shown):
    assert chat._message(body) == shown


def test_neither_yes_nor_no_is_no_answer(server):
    first = {"top_logprobs": [{"token": "maybe", "logprob": -0.1}]}
    server["replies"] = [(200, {"choices": [{"message": {"content": "x"}, "logprobs": {"content": [first]}}]})]
    with pytest.raises(LLMError, match="neither yes nor no"):
        LLM("openai-compatible", "m", None, server["url"]).odds("s", "p")
