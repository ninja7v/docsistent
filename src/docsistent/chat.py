"""Calls to chat APIs that follow the OpenAI format, which most providers and local servers offer."""

from __future__ import annotations

import http.client
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from .errors import LLMError, Unavailable, failure
from .safe import open_without_redirects

WAIT = 5  # seconds before the first new attempt when a server is busy
TIMEOUT = 1800
ANSWER_TOKENS = 8192  # room for thinking and the answer in a local model


@dataclass(frozen=True)
class Provider:
    url: str
    key: str = ""  # environment variable with the API key
    enforces_schema: bool = True
    needs_key: bool = True
    example: str = "http://localhost:8000/v1"  # shown when an address is needed


PROVIDERS = {
    "openai": Provider("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "deepseek": Provider("https://api.deepseek.com", "DEEPSEEK_API_KEY", enforces_schema=False),
    "gemini": Provider("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "kimi": Provider("https://api.moonshot.ai/v1", "MOONSHOT_API_KEY", enforces_schema=False),
    "meta": Provider("https://api.meta.ai/v1", "MODEL_API_KEY"),
    "minimax": Provider("https://api.minimax.io/v1", "MINIMAX_API_KEY", enforces_schema=False),
    # Every customer has an address of their own, which also depends on the region.
    "qwen": Provider(
        "",
        "DASHSCOPE_API_KEY",
        example="https://YOUR_WORKSPACE_ID.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
    ),
    "stepfun": Provider("https://api.stepfun.ai/v1", "STEPFUN_API_KEY"),
    "xiaomi": Provider("https://api.xiaomimimo.com/v1", "MIMO_API_KEY", enforces_schema=False),
    "zai": Provider("https://api.z.ai/api/paas/v4", "ZAI_API_KEY", enforces_schema=False),
    "xai": Provider("https://api.x.ai/v1", "XAI_API_KEY"),
    "mistral": Provider("https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
    "openrouter": Provider("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "ollama": Provider("http://localhost:11434/v1", needs_key=False),
    "openai-compatible": Provider("", "DOCSISTENT_API_KEY", needs_key=False),
}


def billed(name: str) -> str:
    """The variable with the key whose owner pays for the answers, if there is one."""
    if name in ("api", "cli"):  # Claude Code prefers a key over the subscription, if there is one
        keys = [x for x in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN") if os.environ.get(x)]
        return keys[0] if keys else "ANTHROPIC_API_KEY" if name == "api" else ""
    key = PROVIDERS[name].key if name in PROVIDERS else ""
    return key if key and os.environ.get(key) else ""


def check(name: str, model: str | None, base_url: str | None) -> None:
    p = PROVIDERS[name]
    if not (base_url or p.url):
        raise LLMError(f"--backend {name} needs --base-url, for example {p.example}")
    if p.needs_key and not os.environ.get(p.key):
        raise LLMError(f"--backend {name} needs the environment variable {p.key}")
    if not model:
        raise LLMError(f"--backend {name} needs --model")


def call(name: str, base_url: str | None, model: str, system: str, prompt: str, schema: dict) -> tuple[str, dict]:
    """The answer text and the token usage."""
    if name == "ollama":
        return _ollama(base_url, model, system, prompt, schema)
    p = PROVIDERS[name]
    fmt = {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}
    body = {
        "model": model,
        "stream": False,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "response_format": fmt if p.enforces_schema else {"type": "json_object"},
    }
    headers = {"Content-Type": "application/json", "User-Agent": "docsistent"}
    key = os.environ.get(p.key) if p.key else None
    if key:
        headers["Authorization"] = f"Bearer {key}"
    url = f"{(base_url or p.url).rstrip('/')}/chat/completions"
    data = _post(name, urllib.request.Request(url, json.dumps(body).encode(), headers))
    try:
        choice = data["choices"][0]
        text, stop = choice["message"].get("content") or "", choice.get("finish_reason")
    except (KeyError, IndexError, TypeError) as e:
        raise LLMError(f"{name} sent an unexpected answer: {str(data)[:300]}") from e
    if stop not in ("stop", None):
        raise LLMError(f"{name} gave no usable answer (finish reason: {stop})")
    usage = data.get("usage") or {}
    seen, sent = usage.get("prompt_tokens") or 0, len(system) + len(prompt)
    if seen and sent > 20_000 and seen < sent / 10:  # text has 3 to 5 characters per token
        raise LLMError(
            f"{name} read only {seen} tokens of a text of {sent} characters, so it was cut. "
            "Lower --batch-chars or give the model a larger context"
        )
    return text, usage


def _ollama(base_url: str | None, model: str, system: str, prompt: str, schema: dict) -> tuple[str, dict]:
    """Ollama's own format: its OpenAI format has no context size, and the usual one is only 4096 on small cards."""
    room = ANSWER_TOKENS
    while room < (len(system) + len(prompt)) / 2 + ANSWER_TOKENS:  # in few steps: a new size loads the model again
        room *= 2
    body = {
        "model": model,
        "stream": False,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "format": schema,
        "truncate": False,  # an error is better than text that is left out without a word
        "options": {"num_ctx": room},
    }
    url = (base_url or PROVIDERS["ollama"].url).rstrip("/").removesuffix("/v1") + "/api/chat"
    headers = {"Content-Type": "application/json", "User-Agent": "docsistent"}
    data = _post("ollama", urllib.request.Request(url, json.dumps(body).encode(), headers))
    try:
        text, stop = data["message"].get("content") or "", data.get("done_reason")
    except (KeyError, TypeError, AttributeError) as e:
        raise LLMError(f"ollama sent an unexpected answer: {str(data)[:300]}") from e
    if stop not in ("stop", None):
        raise LLMError(f"ollama gave no usable answer (finish reason: {stop})")
    return text, {"prompt_tokens": data.get("prompt_eval_count"), "completion_tokens": data.get("eval_count")}


def _post(name: str, req: urllib.request.Request) -> dict:
    for attempt in range(4):
        try:
            with open_without_redirects(req, timeout=TIMEOUT) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                raise LLMError(f"{name} {e.reason}; not followed, to protect the API key. Check --base-url") from e
            message = f"{name} API error {e.code}: {_message(e.read())}"
            if e.code in (401, 402, 403):
                raise Unavailable(message) from e
            err = failure(message) if e.code == 429 else LLMError(message)
            if isinstance(err, Unavailable) or attempt == 3 or not (e.code == 429 or e.code >= 500):
                raise err from e
            after = e.headers.get("retry-after", "")
            time.sleep(min(int(after), 120) if after.isdigit() else WAIT * 3**attempt)
        except ValueError as e:
            raise LLMError(f"{name} did not send JSON; check --base-url") from e
        except (OSError, http.client.HTTPException) as e:
            raise LLMError(f"cannot reach {name} at {req.full_url}: {e}") from e
    raise AssertionError


def _message(body: bytes) -> str:
    text = body.decode("utf-8", "replace")
    try:
        data = json.loads(text)
        data = data[0] if isinstance(data, list) else data
        error = data.get("error", data)
        return str(error.get("message", error) if isinstance(error, dict) else error)[:400]
    except (ValueError, AttributeError, IndexError):
        return text[:400]
