"""Calls to coding agents through their command lines, with every tool of theirs switched off.

The documents are untrusted, and an agent with a shell could be talked into using it. The options that look
right do not always work: `grok --tools ""` and Gemini's `tools.core: []` leave everything on. The ones below
were checked by looking at the requests the real programs send (Codex 0.180, Gemini CLI 0.74, OpenCode 1.19
and 2.7, Grok Build 1.0, Copilot 1.0, Kimi Code 2.11, OpenClaw 2026.12, Hermes 1.1). Antigravity 1.6 still offers
its tools to the model; its own records show that it denied a command and the reading of a file. Codex still offers
apply_patch, which the read-only sandbox blocks, and some tools that reach no files.
Check again when changing them. File references (@path) are handled in llm.

Text never goes on the command line, which is limited in length and interpreted by cmd.exe for npm programs.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import tempfile
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path

from .errors import LLMError, Lost, failure
from .prices import Usage, dollars, number
from .safe import which

TIMEOUT = 1800
ANTIGRAVITY_BYTES = 190_000  # it cuts a message after 192,000 without an error, seen in version 1.6.7


@dataclass
class Call:
    args: list[str]
    stdin: str = ""
    files: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Agent:
    command: str
    prepare: Callable[[str, str, dict, str], Call]  # system, prompt, schema, effort
    read: Callable[[str, Path], str | dict]  # output, folder -> answer
    enforces_schema: bool = False
    usage: Callable[[str], list[Usage]] = lambda out: []  # what the output tells about tokens and cost
    # A real lock for a program that cannot run twice at the same time.
    lock: AbstractContextManager = field(default_factory=nullcontext)


def _codex(system, prompt, schema, effort):
    off = ("shell_tool", "view_image", "goals", "apps", "hooks", "memories", "plugins")
    return Call(
        [
            "exec",
            "-",
            "--json",  # tells the tokens; the answer is in the file
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--web-search",
            "disabled",
            "--no-subagents",
            *(x for name in off for x in ("--disable", name)),
            "--effort",
            effort,
            "-c",
            "model_instructions_file=system.md",
            "-c",
            "project_doc_max_bytes=0",
            "--output-schema",
            "schema.json",
            "-o",
            "answer.json",
        ],
        prompt,
        {"system.md": system, "schema.json": json.dumps(schema)},
    )


def _usage(x, all_input: bool, **more) -> list[Usage]:
    """From the names that most agents use. `all_input`: whether their input includes what came from the cache."""
    if not isinstance(x, dict):
        return []

    def first(*names):
        return next((number(x[n]) for n in names if number(x.get(n))), 0)

    read = first("input_tokens", "inputTokens", "input", "prompt")
    cached = first("cached_input_tokens", "cache_read_input_tokens", "cache_read_tokens", "cacheRead", "cached")
    names = ("cache_write_input_tokens", "cache_creation_input_tokens", "cacheWrite")
    written = first(*names)
    output = first("output_tokens", "outputTokens", "output")
    total = read if all_input else read + cached + written
    return [Usage(total, output, cached, written if any(n in x for n in names) else None, **more)] if total else []


def _usage_codex(out):
    return [u for e in _events(out) if e.get("type") == "turn.completed" for u in _usage(e.get("usage"), True)]


def _read_codex(out, folder):
    for e in _events(out):
        if e.get("type") == "turn.failed":
            error = e.get("error")
            raise failure(str(error.get("message") if isinstance(error, dict) else error))
    file = folder / "answer.json"
    return file.read_text(encoding="utf-8") if file.exists() else ""


def _gemini(system, prompt, schema, effort):
    deny = '[[rule]]\ntoolName = "*"\ndecision = "deny"\npriority = 999\n'
    return Call(
        [
            "--output-format",
            "json",
            "--skip-trust",
            "--extensions",
            "none",
            "--allowed-mcp-server-names",
            "none",
            "--policy",
            "deny.toml",
        ],
        prompt,
        {"system.md": system, "deny.toml": deny},
        {"GEMINI_SYSTEM_MD": "system.md"},
    )


def _read_gemini(out, folder):
    data = json.loads(out[out.index("{") :])  # notices can come first
    if data.get("error"):
        raise failure(str(data["error"].get("message", data["error"])))
    return data["response"]


def _usage_gemini(out):
    models = json.loads(out[out.index("{") :])["stats"]["models"]  # it can use a second one for small tasks
    return [
        replace(u, model=name, output=number(x["tokens"].get("candidates")) + number(x["tokens"].get("thoughts")))
        for name, x in models.items()
        for u in _usage(x["tokens"] | {"input": 0}, True)  # its "input" is only what was not cached
    ]


def _antigravity(system, prompt, schema, effort):
    rules = [f"{x}(*)" for x in ("command", "unsandboxed", "read_file", "write_file", "read_url", "execute_url", "mcp")]
    text = f"{system}\n\n{prompt}"
    if (size := len(text.encode())) > ANTIGRAVITY_BYTES:
        raise LLMError(f"Antigravity would cut this text of {size:,} bytes; lower --batch-chars")
    message = {"event": "user", "message": {"content": text}}
    return Call(
        [
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--json-schema",
            "schema.json",
            "--settings",
            "settings.json",
            "--sandbox",
            "--disable-slash-commands",
        ],
        json.dumps(message) + "\n",
        {"schema.json": json.dumps(schema), "settings.json": json.dumps({"permissions": {"deny": rules}})},
    )


def _read_antigravity(out, folder):
    result = {}
    for e in _events(out):
        step = e.get("step_update") or {}
        if step.get("step_type") == "tool":
            _refuse(step.get("tool_name"))
        result = e.get("result") or result
    if result.get("status") != "SUCCESS":
        raise failure(str(result.get("error") or "no result"))
    return result.get("structured_output") or result["response"]


def _usage_antigravity(out):
    results = [e["result"] for e in _events(out) if e.get("result")]
    return _usage(results[-1].get("usage"), True) if results else []


def _opencode(system, prompt, schema, effort):
    agent = {"mode": "primary", "prompt": system, "tools": {"*": False}, "permission": {"*": "deny"}}
    config = {"share": "disabled", "agent": {"docsistent": agent}}
    return Call(
        ["run", "--pure", "--format", "json", "--agent", "docsistent", "--title", "docsistent"],
        prompt,
        env={"OPENCODE_CONFIG_CONTENT": json.dumps(config), "OPENCODE_DISABLE_AUTOUPDATE": "1"},
    )


def _opencode2(system, prompt, schema, effort):
    deny = [{"action": "*", "resource": "*", "effect": "deny"}]
    config = {"agents": {"docsistent": {"mode": "primary", "system": system, "permissions": deny}}}
    # Without --standalone a server that is already running would answer, and not know these settings.
    return Call(
        ["run", "--standalone", "--archived", "--format", "json", "--agent", "docsistent", "--title", "docsistent"],
        prompt,
        env={"OPENCODE_CONFIG_CONTENT": json.dumps(config)},
    )


@cache
def opencode_version(exe: str) -> int:
    _, out, err = run([exe, "--version"], "", {}, Path(tempfile.gettempdir()), 60)
    m = re.search(r"(\d+)\.\d+\.\d+", out + err)
    if not m:
        raise LLMError(f"cannot tell the version of opencode: {(out + err).strip()[:200]}")
    return int(m[1])


def _read_opencode(out, folder):
    text = ""
    for e in _events(out):
        if e.get("type") == "error":
            raise failure(json.dumps(e.get("error"))[:400])
        if e.get("type") == "text":
            text += e["part"]["text"]
    return text


def _usage_opencode(out):
    used = []
    for e in _events(out):
        if e.get("type") == "step_finish":
            tokens, cost = e["part"].get("tokens") or {}, dollars(e["part"].get("cost"))
            cache = tokens.get("cache") or {}
            cached, written = number(cache.get("read")), number(cache.get("write"))
            output = number(tokens.get("output")) + number(tokens.get("reasoning"))
            used.append(Usage(number(tokens.get("input")) + cached + written, output, cached, written, cost))
    return used


def _grok(system, prompt, schema, effort):
    return Call(
        [
            "--prompt-file",
            "prompt.txt",
            "--verbatim",
            "--output-format",
            "json",
            "--system-prompt-file",
            "system.md",
            "--tools",
            "todo_write",
            "--disallowed-tools",
            "todo_write,search_tool,use_tool,Agent",
            "--no-subagents",
            "--disable-web-search",
            "--no-memory",
            "--no-plan",
        ],
        files={"prompt.txt": prompt, "system.md": system},
        env={"GROK_MEMORY": "0", "GROK_DISABLE_AUTOUPDATER": "1"},
    )


def _read_grok(out, folder):
    data = json.loads(out[out.index("{") :])
    if data.get("type") == "error":
        raise failure(str(data.get("message")))
    return data["text"]


def _usage_grok(out):
    data = json.loads(out[out.index("{") :])
    return _usage(data.get("usage"), False, cost=dollars(data.get("total_cost_usd")))


def _copilot(system, prompt, schema, effort):
    # "none" is not the name of a tool, so nothing is left. Copilot keeps its own system prompt.
    return Call(
        [
            "--output-format",
            "json",
            "--available-tools=none",
            "--disable-builtin-mcps",
            "--no-custom-instructions",
            "--no-ask-user",
        ],
        f"{system}\n\n{prompt}",
        env={"COPILOT_AUTO_UPDATE": "false"},
    )


def _read_copilot(out, folder):
    text = ""
    for e in _events(out):
        if e.get("type") == "session.error":
            raise failure(str(e["data"].get("message")))
        if e.get("type") == "assistant.message":
            if e["data"].get("toolRequests"):
                _refuse(e["data"]["toolRequests"])
            text = e["data"]["content"]
    return text


def _kimi(system, prompt, schema, effort):
    agent = f"---\nname: docsistent\ndescription: Reviews documents\ntools: []\nsubagents: []\n---\n{system}\n"
    return Call(
        ["--prompt", "--stdin", "--output-format", "stream-json", "--agent-file", "agent.md"],
        prompt,
        {"agent.md": agent},
    )


def _read_kimi(out, folder):
    text = ""
    for e in _events(out):
        if e.get("tool_calls"):
            _refuse(e["tool_calls"])
        if e.get("role") == "assistant":
            text = e["content"]
    return text


def _openclaw(system, prompt, schema, effort):
    # Sends one prompt to the model. `openclaw agent` would add tools, memory and personal files.
    return Call(["infer", "model", "run", "--prompt-stdin", "--json"], f"{system}\n\n{prompt}")


def _read_openclaw(out, folder):
    data = json.loads(out[out.index("{") :])
    if not data["ok"]:
        message = str(data["error"]["message"])
        raise failure(message + ("; lower --batch-chars" if "too large" in message else ""))
    return data["outputs"][0]["text"]


def _usage_openclaw(out):
    """Its documentation does not give the names in `usage`. If they are others, the cost is estimated."""
    return _usage(json.loads(out[out.index("{") :]).get("usage"), False)


def _hermes(system, prompt, schema, effort):
    # Hermes answers from a background process that keeps its first environment, so the system prompt goes in the text.
    # "no_mcp" alone counts as an empty list, which turns the MCP servers on. "clarify" asks the user a question.
    return Call(
        ["chat", "--query-file", "-", "--format", "stream-json", "--ignore-rules", "--toolsets", "clarify,no_mcp"],
        f"{system}\n\n{prompt}",
    )


def _read_hermes(out, folder):
    result = {}
    for e in _events(out):
        if e.get("type") == "tool_use":
            _refuse(e.get("name"))
        if e.get("type") == "result":
            result = e
    if result.get("error"):
        raise failure(str(result["error"]))
    return result.get("text", "")


AGENTS = {
    "codex": Agent("codex", _codex, _read_codex, True, _usage_codex),
    "gemini-cli": Agent("gemini", _gemini, _read_gemini, usage=_usage_gemini),
    "antigravity": Agent("agy", _antigravity, _read_antigravity, True, _usage_antigravity),
    "opencode": Agent("opencode", _opencode, _read_opencode, usage=_usage_opencode),
    "grok-build": Agent("grok", _grok, _read_grok, usage=_usage_grok),
    "copilot": Agent("copilot", _copilot, _read_copilot),
    "kimi-code": Agent("kimi", _kimi, _read_kimi),
    "openclaw": Agent("openclaw", _openclaw, _read_openclaw, usage=_usage_openclaw, lock=threading.Lock()),
    "hermes-agent": Agent("hermes", _hermes, _read_hermes),
}


def find(name: str, model: str | None) -> str:
    exe = which(AGENTS[name].command)
    if not exe:
        raise LLMError(f"--backend {name} needs the '{AGENTS[name].command}' command: install it and log in")
    if model and not re.fullmatch(r"\w[\w./:@\-]*", model):
        raise LLMError(f"unexpected characters in the model name {model!r}")
    return exe


def call(
    name: str,
    exe: str,
    model: str | None,
    system: str,
    prompt: str,
    schema: dict,
    effort: str,
    report: Callable[[Usage | None], None],
) -> str | dict:
    """The answer. What it took is reported first, as answers that cannot be used are billed too."""
    agent = AGENTS[name]
    if name == "opencode" and opencode_version(exe) >= 2:
        agent = replace(agent, prepare=_opencode2)
    c = agent.prepare(system, prompt, schema, effort)
    with tempfile.TemporaryDirectory(prefix="docsistent-", ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp)
        for file, content in c.files.items():
            (folder / file).write_text(content, encoding="utf-8", newline="\n")
        cmd = [exe, *c.args, *(["--model", model] if model else [])]
        with agent.lock:
            code, out, err = run(cmd, c.stdin, c.env, folder, TIMEOUT)
        try:
            used = agent.usage(out)
        except (ValueError, LookupError, TypeError, AttributeError, RecursionError):
            used = []  # other versions may report it in another way
        for u in used:
            report(u)
        problem = f"{agent.command} failed: {(err.strip() or out.strip())[-400:]}"
        try:
            answer = agent.read(out, folder)
        except (ValueError, LookupError, TypeError, AttributeError, RecursionError) as e:
            raise failure(problem) from e
        if code or not answer:
            raise failure(problem)
        if not used:
            report(None)
        return answer


def run(cmd: list[str], stdin: str, env: dict[str, str], cwd: Path, timeout: float) -> tuple[int, str, str]:
    """Like subprocess.run, but a timeout also stops the programs that the command has started."""
    windows = os.name == "nt"
    p = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=os.environ | env,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=not windows,
    )
    try:
        out, err = p.communicate(stdin, timeout=timeout)
    except BaseException as e:
        if windows:
            subprocess.run(
                [os.path.join(os.environ["SYSTEMROOT"], "System32", "taskkill.exe"), "/T", "/F", "/PID", str(p.pid)],
                capture_output=True,
                check=False,
            )
        else:
            os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        if isinstance(e, subprocess.TimeoutExpired):
            raise Lost(f"{Path(cmd[0]).stem} timed out") from e
        raise
    return p.returncode, out, err


def _refuse(tool) -> None:
    raise LLMError(f"the agent tried to use a tool ({str(tool)[:200]}), so its answer is not used")


def _events(out: str) -> list[dict]:
    return [e for e in (json.loads(x) for x in out.splitlines() if x.startswith("{")) if isinstance(e, dict)]
