"""What model calls cost, for --max-cost. The prices of the models are in models.json."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Price:
    """US dollars for a million tokens."""

    input: float
    output: float
    cached: float | None = None  # read from the provider's cache; None: like other input
    written: float | None = None  # into that cache, which some providers do by themselves; None: like other input
    above: int = 0  # with more tokens than this in the prompt...
    long: Price | None = None  # ...everything costs this

    def of(self, used: Usage) -> float:
        if self.long and used.input > self.above:
            return self.long.of(used)
        cached = min(used.cached, used.input)
        fresh = used.input - cached
        # If it is not reported how much was written, all of it may have been.
        written = fresh if used.written is None else min(used.written, fresh)
        rates = [
            (cached, self.input if self.cached is None else self.cached),
            (written, self.input if self.written is None else self.written),
            (fresh - written, self.input),
            (used.output, self.output),
        ]
        return sum(tokens * rate for tokens, rate in rates) / 1_000_000


@dataclass(frozen=True)
class Usage:
    input: int  # all of the prompt, cached or not
    output: int  # with the tokens for thinking
    cached: int = 0
    written: int | None = None
    cost: float | None = None  # in dollars, if the provider tells
    model: str | None = None  # the one that answered, if it is told
    estimated: bool = False


FREE = Price(0, 0)


def shown(cost: float) -> str:
    return f"${cost:.2f}" if cost >= 0.01 or not cost else f"${cost:.2g}"


def number(x) -> int:
    return int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0 else 0


def dollars(x) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x >= 0 else None


def from_chat(usage) -> Usage | None:
    """What an API in the OpenAI format reports."""
    if not isinstance(usage, dict) or not number(usage.get("prompt_tokens")):
        return None
    details = usage.get("prompt_tokens_details")
    details = details if isinstance(details, dict) else {}
    cached = details.get("cached_tokens") or usage.get("prompt_cache_hit_tokens") or usage.get("cached_tokens")
    written = details.get("cache_write_tokens")
    read = number(usage["prompt_tokens"])
    # Some leave thinking out of the completion, and have it only in the total.
    output = max(number(usage.get("completion_tokens")), number(usage.get("total_tokens")) - read)
    cost, more = dollars(usage.get("cost")), usage.get("cost_details")  # OpenRouter
    if cost is not None and usage.get("is_byok") and isinstance(more, dict):  # the own key is billed elsewhere
        cost += dollars(more.get("upstream_inference_cost")) or 0
    return Usage(read, output, number(cached), None if written is None else number(written), cost)
