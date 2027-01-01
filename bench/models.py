"""Compare the table of models in llm.py with the public list of OpenRouter. Free, and needs no key.

usage: python bench/models.py

The list is a hint, not the truth: limits can differ at the provider itself, and some models are not in it.
Look at the documentation of the provider before changing the table. docs/benchmarks.md says when to do this.
"""

import json
import re
import sys
import urllib.request

from docsistent.llm import MODELS, Model

LIST = "https://openrouter.ai/api/v1/models"
NEWER = 10  # of the models that are not in the table, how many to show


def plain(name: str) -> str:
    """claude-opus-5-6 for anthropic/claude-opus-5.6, as providers and the list write names differently."""
    return re.sub(r"[._]", "-", name.split("/")[-1].split(":")[0].lower())


def compare(table: dict[str, Model], listed: list[dict]) -> list[str]:
    known = {plain(x["id"]): x for x in listed}
    out = []
    for name, model in table.items():
        if not (x := known.get(plain(name))):
            out.append(f"{name}: not in the list")
            continue
        images = "image" in x["architecture"]["input_modalities"]
        if images != model.images:
            out.append(f"{name}: images {model.images} here, {images} in the list")
        if model.input_tokens > x["context_length"]:
            out.append(f"{name}: {model.input_tokens:,} tokens here, only {x['context_length']:,} in the list")
    makers = {known[plain(x)]["id"].split("/")[0] for x in table if plain(x) in known}
    ours = {plain(x) for x in table}
    new = [x for x in listed if x["id"].split("/")[0] in makers and plain(x["id"]) not in ours and ":" not in x["id"]]
    new.sort(key=lambda x: -x["created"])
    return out + [f"not in the table: {x['id']}, {x['context_length']:,} tokens" for x in new[:NEWER]]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    request = urllib.request.Request(LIST, headers={"User-Agent": "model-table-check"})
    with urllib.request.urlopen(request, timeout=60) as r:
        listed = json.load(r)["data"]
    print("\n".join(compare(MODELS, listed)) or "no differences")


if __name__ == "__main__":
    main()
