"""Calls to chat APIs that follow the OpenAI format, which most providers and local servers offer."""

from __future__ import annotations

import http.client
import json
import math
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

from . import prices
from .errors import LLMError, Lost, NoOdds, Unavailable, failure
from .safe import open_without_redirects

WAIT = 5  # seconds before the first new attempt when a server is busy
TIMEOUT = 1800
ANSWER_TOKENS = 8192  # room for thinking and the answer in a local model
LOADING = 60  # how often llama-server is asked again while it loads a model
LONGEST_THOUGHT = 4 * ANSWER_TOKENS  # with the answer; otherwise llama-server goes on until its context is full
LONGEST_ANSWER = ANSWER_TOKENS  # to simple questions: small models can repeat themselves for ever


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
    "ollama": Provider("http://127.0.0.1:11434/v1", needs_key=False),  # localhost costs 2 s per call on Windows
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


def call(
    name: str,
    base_url: str | None,
    model: str,
    system: str,
    prompt: str,
    schema: dict,
    effort: str,
    report: Callable[[prices.Usage | None], None],
) -> str:
    """The answer text. What it took is reported first, as answers that cannot be used are billed too."""
    if name == "ollama":
        return _ollama(base_url, model, system, prompt, schema, effort, report)
    p = PROVIDERS[name]
    fmt = {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}
    body = {
        "model": model,
        "stream": False,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "response_format": fmt if p.enforces_schema else {"type": "json_object"},
    }
    if llama(name, base_url, model):  # others may refuse what they do not know
        low = {"reasoning_effort": "none", "max_tokens": LONGEST_ANSWER}
        body |= low if effort == "low" else {"max_tokens": LONGEST_THOUGHT}
    data = _post(name, _request(name, base_url, "/chat/completions", body))
    try:
        choice = data["choices"][0]
        used = prices.from_chat(data.get("usage"))
        report(used)
        text, stop = choice["message"].get("content") or "", choice.get("finish_reason")
    except (LookupError, TypeError, ValueError, ArithmeticError, AttributeError) as e:
        raise LLMError(f"{name} sent an unexpected answer: {str(data)[:300]}") from e
    if stop not in ("stop", None):
        raise LLMError(f"{name} gave no usable answer (finish reason: {stop})")
    seen, sent = used.input if used else 0, len(system) + len(prompt)
    if seen and sent > 20_000 and seen < sent / 10:  # text has 3 to 5 characters per token
        raise LLMError(
            f"{name} read only {seen} tokens of a text of {sent} characters, so it was cut. "
            "Lower --batch-chars or give the model a larger context"
        )
    return text


def _request(name: str, base_url: str | None, path: str, body: dict | None = None) -> urllib.request.Request:
    p = PROVIDERS[name]
    headers = {"Content-Type": "application/json", "User-Agent": "docsistent"}
    if p.key and (key := os.environ.get(p.key)):
        headers["Authorization"] = f"Bearer {key}"
    data = None if body is None else json.dumps(body).encode()
    return urllib.request.Request((base_url or p.url).rstrip("/") + path, data, headers)


@dataclass(frozen=True)
class Llama:
    """A model in llama-server, the server of llama.cpp."""

    parameters: int
    context: int  # tokens for one question and its answer
    file: str  # the name in --model can be anything, so this tells models apart


@lru_cache
def llama(name: str, base_url: str | None, model: str | None) -> Llama | None:
    """What llama-server tells about its model. None for all other servers, or if none runs."""
    if name != "openai-compatible" or not base_url:
        return None
    for _ in range(LOADING):
        try:
            with open_without_redirects(_request(name, base_url, "/models"), timeout=10) as r:
                served = json.loads(r.read())["data"]
            named = [x for x in served if model in (x["id"], *(x.get("aliases") or ()))]
            if len(served) > 1 and not named:
                return None
            x = (named or served)[0]  # with one model, the server takes any name for it
            if x.get("owned_by") != "llamacpp":
                return None
            size = (x["id"], *(x["meta"].get(k) for k in ("n_params", "size", "ftype")))
            return Llama(int(x["meta"]["n_params"]), int(x["meta"]["n_ctx"]), " ".join(map(str, size)))
        except urllib.error.HTTPError as e:
            if e.code != 503 or b"Loading model" not in e.read():
                return None
            time.sleep(WAIT)
        except (OSError, http.client.HTTPException, ValueError, LookupError, TypeError, AttributeError, RecursionError):
            return None
    return None


def _ollama(base_url: str | None, model: str, system: str, prompt: str, schema: dict, effort: str, report) -> str:
    """Ollama's own format: its OpenAI format has no context size, and the usual one is only 4096 on small cards."""
    room = ANSWER_TOKENS
    while room < (len(system) + len(prompt)) / 2 + ANSWER_TOKENS:  # in few steps: a new size loads the model again
        room *= 2
    left = int(room - (len(system) + len(prompt)) / 2)
    body = {
        "model": model,
        "stream": False,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "format": schema,
        "truncate": False,  # an error is better than text that is left out without a word
        "options": {"num_ctx": room, "num_predict": min(left, LONGEST_ANSWER) if effort == "low" else left},
    }
    if effort == "low":
        body["think"] = False  # local models take minutes to think about simple questions
    data = _ask_ollama(base_url, body)
    try:
        text, stop = data["message"].get("content") or "", data.get("done_reason")
    except (KeyError, TypeError, AttributeError) as e:
        raise LLMError(f"ollama sent an unexpected answer: {str(data)[:300]}") from e
    report(
        prices.from_chat({"prompt_tokens": data.get("prompt_eval_count"), "completion_tokens": data.get("eval_count")})
    )
    if stop not in ("stop", None):
        raise LLMError(f"ollama gave no usable answer (finish reason: {stop})")
    return text


@lru_cache
def parameters(base_url: str | None, model: str) -> int | None:
    """The size of a model in Ollama. None if that is not known, or Ollama does not run."""
    url = (base_url or PROVIDERS["ollama"].url).rstrip("/").removesuffix("/v1") + "/api/show"
    headers = {"Content-Type": "application/json", "User-Agent": "docsistent"}
    req = urllib.request.Request(url, json.dumps({"model": model}).encode(), headers)
    try:
        with open_without_redirects(req, timeout=10) as r:
            return int(json.loads(r.read())["model_info"]["general.parameter_count"])
    except (OSError, http.client.HTTPException, ValueError, LookupError, TypeError, ArithmeticError, RecursionError):
        return None


def _ask_ollama(base_url: str | None, body: dict) -> dict:
    url = (base_url or PROVIDERS["ollama"].url).rstrip("/").removesuffix("/v1") + "/api/chat"
    headers = {"Content-Type": "application/json", "User-Agent": "docsistent"}
    return _post("ollama", urllib.request.Request(url, json.dumps(body).encode(), headers))


def odds(name: str, base_url: str | None, model: str, system: str, prompt: str) -> float:
    """How much likelier the model answers yes than no, as a logarithm. Takes one token instead of a whole answer."""
    body = {
        "model": model,
        "stream": False,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "logprobs": True,
        "top_logprobs": 10,
    }
    if name == "ollama":
        options = {"num_ctx": 2 * ANSWER_TOKENS, "temperature": 0, "num_predict": 1}
        data = _ask_ollama(base_url, body | {"think": False, "truncate": False, "options": options})
    else:
        body |= {"reasoning_effort": "none", "temperature": 0, "max_tokens": 1}
        data = _post(name, _request(name, base_url, "/chat/completions", body))
    try:
        tokens = data["logprobs"] if name == "ollama" else data["choices"][0]["logprobs"]["content"]
        first = tokens[0]["top_logprobs"]
        said = {"yes": 0.0, "no": 0.0}
        for x in first:
            word = x["token"].strip().lower()
            if word in said:
                said[word] += math.exp(x["logprob"])
    except (LookupError, TypeError, ValueError, ArithmeticError, AttributeError) as e:
        raise NoOdds(f"{name} sent no probabilities: update the server") from e
    if not any(said.values()):
        raise NoOdds("the model answered neither yes nor no")
    return math.log((said["yes"] + 1e-6) / (said["no"] + 1e-6))


def _post(name: str, req: urllib.request.Request) -> dict:
    for attempt in range(4):
        try:
            with open_without_redirects(req, timeout=TIMEOUT) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                raise LLMError(f"{name} {e.reason}; not followed, to protect the API key. Check --base-url") from e
            message = f"{name} API error {e.code}: {_message(e.read())}"
            if "context size" in message:  # what llama-server says
                message += ". Start the server with a larger context (-c), or lower --batch-chars for a large model"
            if e.code in (401, 402, 403):
                raise Unavailable(message) from e
            err = failure(message) if e.code == 429 else LLMError(message)
            if isinstance(err, Unavailable) or attempt == 3 or not (e.code == 429 or e.code >= 500):
                raise err from e
            after = e.headers.get("retry-after", "")
            time.sleep(min(int(after), 120) if after.isascii() and after.isdigit() else WAIT * 3**attempt)
        except (ValueError, RecursionError) as e:
            raise LLMError(f"{name} did not send JSON; check --base-url") from e
        except (TimeoutError, http.client.IncompleteRead) as e:
            raise Lost(f"{name} did not finish its answer: {e}") from e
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
    except (ValueError, AttributeError, IndexError, RecursionError):
        return text[:400]
