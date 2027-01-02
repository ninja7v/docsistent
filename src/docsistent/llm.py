"""Structured-output calls to a language model, with a disk cache. Claude is called here, others in agents and chat."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
from dataclasses import replace
from pathlib import Path

from . import agents, chat, prices
from .errors import LLMError, Lost, Unavailable
from .models import known
from .prices import Price, Usage
from .safe import which, whole

DEFAULT_MODEL = "claude-opus-5-6"
# Reads everything a second time: two models miss different things, and one long text costs less than overlapping parts.
SECOND_READER = "claude-sonnet-5-6"
# With fewer parameters a model is asked short questions, see pairs.py. Measured are only Gemma 4 E2B (4.6 billion),
# which finds more that way, and Claude Haiku 5.5, which finds less. So where this changes is a guess.
SMALL = 15_000_000_000
READ_CHARS = 600_000  # what is read at once, if nothing better is known
BILLED_CHARS = 1_000_000  # sent for reading, about 300,000 tokens: more than this can cost several dollars
OLLAMA_CHARS = 40_000  # what a small model can read on an ordinary computer
ANTIGRAVITY_CHARS = 150_000  # below agents.ANTIGRAVITY_BYTES, with room for the instructions and for accents
CHARS_PER_TOKEN = 1.5  # English has 2.5 to 4, but tables and code have fewer, and the answer needs room too
AT = "\uff20"  # a wide @, which models read as @ and programs do not
SEES = ("api", "cli")  # backends that can be sent pictures
# These tell the cost themselves, or which model it was.
TELL = ("cli", "openrouter", "opencode", "gemini-cli")
# For agents that do not tell the tokens, a guess that is rather too high: what they add, and how long the model thinks.
ADDED, THOUGHT, FEWEST_CHARS, MOST_CHARS = 2000, 8000, 2.5, 5  # the last two are characters per token
BACKENDS = ("auto", "api", "cli", *agents.AGENTS, *chat.PROVIDERS)


def _media(image: bytes) -> str:
    kinds = {b"\x89PNG": "png", b"GIF8": "gif", b"RIFF": "webp"}
    return f"image/{kinds.get(image[:4], 'jpeg')}"


def _content(prompt: str, images: list[bytes]) -> list[dict]:
    """A message for Claude."""
    return [
        {
            "type": "image",
            "source": {"type": "base64", "media_type": _media(x), "data": base64.b64encode(x).decode()},
        }
        for x in images
    ] + [{"type": "text", "text": prompt}]


def reading_size(backend: str, model: str | None, base_url: str | None = None) -> int | None:
    """How many characters the model can read at once, if that is not the usual number.

    Coding agents and local servers set limits of their own, whatever the model can do.
    """
    if backend in ("auto", "api", "cli"):
        model = model or DEFAULT_MODEL
    elif backend == "ollama":
        return OLLAMA_CHARS
    elif backend == "antigravity":
        return ANTIGRAVITY_CHARS
    elif served := chat.llama(backend, base_url, model):
        room = max(served.context - chat.ANSWER_TOKENS, served.context // 2)  # the rest is for the answer
        return min(READ_CHARS, int(room * CHARS_PER_TOKEN))
    elif backend in agents.AGENTS or backend == "openai-compatible":
        return None
    m = known(model)
    return int(m.input_tokens * CHARS_PER_TOKEN) if m else None


def reads_images(model: str | None) -> bool | None:
    """Whether the model can read images. None if that is not known."""
    m = known(model)
    return m.images if m else None


def price_of(backend: str, model: str | None, base_url: str | None = None, given: Price | None = None) -> Price | None:
    """The list price of a model, or 0 on the user's own computer. None if it is not known."""
    if given:
        return given
    own = backend == "ollama" and not (model or "").endswith("cloud")
    if own or chat.llama(backend, base_url, model):
        return prices.FREE
    m = known(model)
    return m.price if m else None


def check_limit(backend: str, models: list[str | None], base_url: str | None, given: Price | None) -> None:
    """Refuses a cost limit that would never work, which is worse than none."""
    if backend in TELL:
        return
    for model in models:
        if not price_of(backend, model, base_url, given):
            what = f"of {model}" if model else "of the model that the program chooses: name it with --model"
            raise LLMError(
                f"--max-cost needs the price {what}{',' if model else ''} or give it with --price, in dollars for "
                "a million tokens read and written, such as --price 2/10 (0/0 if it is free). "
                "Or use --max-calls, and --max-cost none if the limit comes from pyproject.toml"
            )


def obj(**props) -> dict:
    """JSON schema for an object with exactly these required properties."""
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def arr(items: dict) -> dict:
    return {"type": "array", "items": items}


STR, INT, BOOL = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
ODDS = obj(odds={"type": "number"})


def fits(data, schema: dict) -> bool:
    """Whether data matches a schema made of the pieces above."""
    if "enum" in schema:
        return data in schema["enum"]
    kind = schema["type"]
    if kind == "object":
        props = schema["properties"]
        return isinstance(data, dict) and data.keys() == props.keys() and all(fits(data[k], props[k]) for k in props)
    if kind == "array":
        return isinstance(data, list) and all(fits(x, schema["items"]) for x in data)
    if kind == "integer":
        return isinstance(data, int) and not isinstance(data, bool)
    if kind == "number":
        return isinstance(data, (int, float)) and not isinstance(data, bool)
    return isinstance(data, {"string": str, "boolean": bool}[kind])


def parse(answer: str | dict, schema: dict) -> dict:
    """Read the JSON answer of a model that was only asked for JSON, and may have put a code fence around it."""
    if isinstance(answer, str):
        try:
            answer = json.loads(answer[answer.index("{") : answer.rindex("}") + 1])
        except (ValueError, RecursionError) as e:  # a small model can repeat a bracket without end
            raise LLMError(f"the model did not answer with JSON: {answer.strip()[:200]!r}") from e
    if not fits(answer, schema):
        raise LLMError(f"the model's answer does not have the requested form: {str(answer)[:200]}")
    return answer


def chosen(backend: str) -> str:
    """The backend that auto stands for."""
    if backend == "auto":
        has_key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
        backend = "api" if has_key else "cli"
        # Another provider is used only when asked for: this decides who gets to see the documents.
    return backend


def _save(file: Path, answer: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    ignore = file.parent / ".gitignore"  # answers quote the documents
    if not ignore.exists():
        ignore.write_text("*\n")
    tmp = file.with_suffix(f".{threading.get_ident()}.tmp")
    try:
        tmp.write_text(answer, encoding="utf-8")
        tmp.replace(file)
    finally:
        tmp.unlink(missing_ok=True)


class LLM:
    def __init__(
        self,
        backend: str = "auto",
        model: str | None = None,
        cache: Path | None = None,
        base_url: str | None = None,
        max_calls: int | None = None,
        max_cost: float | None = None,
        price: Price | None = None,
        log=lambda message: None,
    ):
        if model and model.startswith("-"):  # would be read as an option of the program that is called
            raise LLMError(f"unexpected characters in the model name {model!r}")
        backend = chosen(backend)
        claude = backend in ("api", "cli")
        self.backend, self.model, self.cache = backend, model or (DEFAULT_MODEL if claude else None), cache
        self.base_url = base_url
        self.tokens = [0, 0]  # read and written; only the APIs report them
        self.calls = self.cached = 0
        self.max_calls, self._started = max_calls, 0  # counts failed calls too, as they can cost money
        self.cost, self.max_cost = 0.0, max_cost  # at list prices
        self.price = price  # from the user, for all models
        self.estimated = False  # whether the cost includes calls whose tokens were not told
        self.unpriced: str | None = None  # a model whose price is not known, so its calls are missing from the cost
        self._running = 0.0  # what the calls that are not finished will cost at least
        self.stage_cost: dict[str, float] = {}
        self._lock = threading.Lock()
        self._log, self._unsaved = log, False
        if base_url and backend not in chat.PROVIDERS:
            raise LLMError(f"--base-url does not work with --backend {backend}")
        if backend in chat.PROVIDERS:
            chat.check(backend, model, base_url)
        elif backend in agents.AGENTS:
            self._exe = agents.find(backend, model)
        elif backend == "api":
            try:
                import anthropic
            except ImportError as e:
                raise LLMError(
                    "the API backend needs the 'anthropic' package: install docsistent with its 'api' extra"
                ) from e
            self._client = anthropic.Anthropic()
        else:
            self._exe = which("claude")
            if not self._exe:
                raise LLMError(
                    "no Claude access: set ANTHROPIC_API_KEY, or install Claude Code and log in. "
                    "To use another provider, choose it with --backend"
                )
            if self._exe.lower().endswith((".cmd", ".bat")):
                # cmd.exe would mangle the JSON and prompts passed as arguments.
                raise LLMError(
                    "the npm version of 'claude' cannot be used on Windows; "
                    "install the native version or use the API backend"
                )
        if max_cost is not None:
            check_limit(backend, [self.model], base_url, price)

    def ask(
        self,
        system: str,
        prompt: str,
        schema: dict,
        effort: str = "medium",
        stage: str = "",
        model: str | None = None,
        images: list[bytes] | None = None,
    ) -> dict:
        model, prompt = model or self.model, whole(prompt)
        parts = [model, effort, system, prompt, schema]
        parts += [hashlib.sha256(x).hexdigest() for x in images or []]
        more = {"images": images} if images else {}
        if images and self.backend not in SEES:
            raise LLMError(f"pictures cannot be sent with --backend {self.backend}")
        if self.backend not in ("api", "cli"):
            parts += [self.backend, self.base_url]
            if served := chat.llama(self.backend, self.base_url, model):
                parts.append(served.file)
        key = hashlib.sha256(json.dumps(parts).encode()).hexdigest()
        file = self.cache / f"{key}.json" if self.cache else None
        if file and file.exists():
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError, RecursionError):
                data = None
            if fits(data, schema):  # otherwise it is damaged, so ask again
                with self._lock:
                    self.cached += 1
                return data
        price = price_of(self.backend, model, self.base_url, self.price) or prices.FREE
        least = price.of(Usage(int((len(system) + len(prompt)) / MOST_CHARS), 0, written=0))
        call = {"api": self._api, "cli": self._cli}.get(self.backend, self._other)
        for attempt in (1, 2):
            with self._lock:
                if self.max_calls is not None and self._started >= self.max_calls:
                    raise Unavailable(f"the limit of {self.max_calls} model calls is reached (--max-calls)")
                if self.max_cost is not None:
                    self._check_cost(least)
                self._started += 1
                self._running += least
            try:
                if self.backend in ("api", *chat.PROVIDERS):
                    data = json.dumps(call(system, prompt, schema, effort, stage, model, **more), ensure_ascii=False)
                else:
                    # Claude Code, Grok Build, Copilot and Hermes replace @path in a prompt by that file, even with
                    # all tools off, so a document could send any local file to the provider.
                    data = call(system, prompt.replace("@", AT), schema, effort, stage, model, **more)
                    data = json.dumps(data, ensure_ascii=False).replace(AT, "@")
                data = json.loads(whole(data))
                break
            except LLMError as e:
                if isinstance(e, Lost):
                    self._charge(stage, self._guess(model, system, prompt))
                if attempt == 2 or isinstance(e, Unavailable):
                    raise
            finally:
                with self._lock:
                    self._running -= least
        with self._lock:
            self.calls += 1
        if file:
            try:
                _save(file, json.dumps(data))
            except OSError as e:  # a full disk, or a virus scanner that reads it: this run has the answer
                with self._lock:
                    first, self._unsaved = not self._unsaved, True
                if first:
                    self._log(f"some answers cannot be saved, so a later run is paid for again: {e}")
        return data

    def _check_cost(self, least: float) -> None:
        """Whether another call may start that costs at least this much. Needs the lock."""
        limit = f"the limit of {prices.shown(self.max_cost)} (--max-cost)"
        if self.unpriced:
            raise Unavailable(
                f"{limit} cannot be kept, as the price of {self.unpriced} is not known: give it with --price"
            )
        if self.cost >= self.max_cost:
            raise Unavailable(f"{limit} is reached")
        if self.cost + self._running + least > self.max_cost:
            raise Unavailable(
                f"{limit} would be passed by the next call, which costs {prices.shown(least)} or more: "
                "raise it, or lower --batch-chars"
            )

    def _guess(self, model: str | None, system: str, prompt: str, answer: str | dict = "") -> Usage:
        read = int((len(system) + len(prompt)) / FEWEST_CHARS) + ADDED
        return Usage(read, int(len(str(answer)) / FEWEST_CHARS) + THOUGHT, model=model, estimated=True)

    def _charge(self, stage: str, used: Usage) -> None:
        """Adds what a call took."""
        price = price_of(self.backend, used.model, self.base_url, self.price)
        cost = used.cost
        subscribed = self.backend == "opencode" and cost == 0 and not (used.model or "").endswith("free")
        if cost is None or (subscribed and price):  # where it says 0 too
            cost = price.of(used) if price else None
        with self._lock:
            if not used.estimated:
                self.tokens[0] += used.input
                self.tokens[1] += used.output
            if cost is None:
                self.unpriced = used.model or "the model that answered"
                return
            self.estimated |= used.estimated and cost > 0
            self.cost += cost
            self.stage_cost[stage] = self.stage_cost.get(stage, 0) + cost

    @property
    def gives_odds(self) -> bool:
        return self.backend == "ollama" or bool(chat.llama(self.backend, self.base_url, self.model))

    def odds(self, system: str, prompt: str) -> float:
        """How much likelier yes is than no. Much faster than an answer in words, but only some servers can tell."""
        return self.ask(system, prompt, ODDS, "low", "screen")["odds"]

    def _other(self, system, prompt, schema, effort, stage, model) -> dict:
        source = agents.AGENTS.get(self.backend) or chat.PROVIDERS[self.backend]
        if not source.enforces_schema:
            system += (
                "\n\nAnswer with one JSON object and nothing else. It must match this JSON schema:\n"
                f"{json.dumps(schema)}"
            )
        if schema is ODDS:
            odds = chat.odds(self.backend, self.base_url, model, system, prompt)
            self._charge(stage, replace(self._guess(model, system, prompt), output=1))
            return {"odds": odds}
        reported, answer = [], ""

        def report(used: Usage | None) -> None:
            reported.append(used)
            if used:
                self._charge(stage, replace(used, model=used.model or model))

        try:
            if self.backend in agents.AGENTS:
                answer = agents.call(self.backend, self._exe, model, system, prompt, schema, effort, report)
            else:
                answer = chat.call(self.backend, self.base_url, model, system, prompt, schema, effort, report)
        finally:
            if None in reported:
                self._charge(stage, self._guess(model, system, prompt, answer))
        return parse(answer, schema)

    def _api(self, system, prompt, schema, effort, stage, model, images=None) -> dict:
        import anthropic

        try:
            with self._client.beta.messages.stream(
                model=model,
                max_tokens=64000,
                system=system,
                messages=[{"role": "user", "content": _content(prompt, images) if images else prompt}],
                output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            ) as stream:
                msg = stream.get_final_message()
        except TypeError as e:  # the SDK reports missing credentials this way
            raise Unavailable(f"Claude API client error: {e}") from e
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
            raise Unavailable(f"Claude API refused the credentials: {e.message}") from e
        except anthropic.APIStatusError as e:
            if e.status_code == 402 or "credit balance" in str(e.message).lower():
                raise Unavailable(f"Claude API: out of credit ({e.message})") from e
            raise LLMError(f"Claude API error {e.status_code}: {e.message}") from e
        except anthropic.APITimeoutError as e:
            raise Lost(f"the Claude API did not finish its answer: {e}") from e
        except anthropic.APIConnectionError as e:
            raise LLMError(f"cannot reach the Claude API: {e}") from e
        used = msg.usage
        cached, written = used.cache_read_input_tokens or 0, used.cache_creation_input_tokens or 0
        # After a fallback another model answers. An unknown one is taken for the one that was asked.
        name = msg.model if known(msg.model) else model
        self._charge(
            stage, Usage(used.input_tokens + cached + written, used.output_tokens, cached, written, model=name)
        )
        if msg.stop_reason != "end_turn":
            raise LLMError(f"no usable answer (stop reason: {msg.stop_reason})")
        texts = [b.text for b in msg.content if b.type == "text"]
        # After a fallback, the second model either starts again or continues the first one's text.
        for answer in (texts[-1] if texts else "", "".join(texts)):
            try:
                data = json.loads(answer)
            except (ValueError, RecursionError):
                continue
            if fits(data, schema):
                return data
        return parse(texts[-1] if texts else "", schema)  # tells what is wrong with it

    def _cli(self, system, prompt, schema, effort, stage, model, images=None) -> dict:
        # No tools, no user settings, neutral folder: the documents are untrusted input.
        cmd = [
            self._exe,
            "-p",
            "--safe-mode",
            "--tools",
            "",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--model",
            model,
            "--effort",
            effort,
            "--system-prompt",
            system,
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(schema),
        ]
        if images:  # these can only be sent in the streaming format, whose last line is the usual answer
            cmd[cmd.index("--output-format") + 1] = "stream-json"
            cmd += ["--input-format", "stream-json", "--verbose"]
            message = {"role": "user", "content": _content(prompt, images)}
            prompt = json.dumps({"type": "user", "message": message}) + "\n"
        with tempfile.TemporaryDirectory(prefix="docsistent-") as cwd:
            try:
                p = subprocess.run(
                    cmd,
                    input=prompt,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    cwd=cwd,
                    # It would store every prompt for an hour at twice the price, and no two prompts here are alike.
                    env=os.environ | {"DISABLE_PROMPT_CACHING": "1"},
                    timeout=900,
                    check=False,
                )
            except subprocess.TimeoutExpired as e:
                raise Lost("the claude command timed out") from e
        try:
            out = json.loads((p.stdout.strip().splitlines() or [""])[-1] if images else p.stdout)
            if not isinstance(out, dict):
                raise ValueError("not an object")
        except (ValueError, RecursionError) as e:
            raise LLMError(f"claude failed: {(p.stderr or p.stdout).strip()[:400]}") from e
        self._charge(stage, Usage(0, 0, cost=prices.dollars(out.get("total_cost_usd")) or 0))
        if out.get("is_error") or not isinstance(out.get("structured_output"), dict):
            why = str(out.get("result"))[:400]
            stop = re.search(r"hit your .*limit|usage limit|credit balance|/login|authenticat", why, re.I)
            raise (Unavailable if out.get("is_error") and stop else LLMError)(f"claude gave no usable answer: {why}")
        return parse(out["structured_output"], schema)
