"""What is known about the newest models of each series, from models.json. To add or update a model, edit that file.

- `input_tokens` is what the model accepts. It can be less than the advertised context, which may include the answer.
- `images` says whether it can read them. docsistent only sends them to the backends in llm.SEES.
- `price` is the list price in US dollars for a million tokens, see prices.Price. It has no discounts that end or depend
  on the hour, so that --max-cost stops too early rather than too late. Regions can cost more.

Limits: documentation of the providers, December 2026. Images: the list of OpenRouter, and the documentation of some
providers, January 2027. Prices: the pages in the file, 2 January 2027.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .prices import Price


@dataclass(frozen=True)
class Model:
    input_tokens: int
    images: bool
    price: Price


def _price(data: dict) -> Price:
    return Price(**data | ({"long": _price(data["long"])} if "long" in data else {}))


def _read() -> dict[str, Model]:
    providers = json.loads(Path(__file__).with_name("models.json").read_text(encoding="utf-8"))
    return {
        name: Model(**data | {"price": _price(data["price"])})
        for provider in providers.values()
        for name, data in provider["models"].items()
    }


def plain(name: str | None) -> str:
    """Without vendor, variant and date: OpenRouter writes vendor/model:variant, and dots where Anthropic has dashes."""
    name = (name or "").rsplit("/", 1)[-1].split(":")[0].lower().replace(".", "-")
    return re.sub(r"-20\d\d-?\d\d-?\d\d$", "", name)


MODELS = _read()
_BY_NAME = {plain(name): model for name, model in MODELS.items()}


def known(name: str | None) -> Model | None:
    return _BY_NAME.get(plain(name))
