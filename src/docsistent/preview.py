"""What --dry-run shows: what would be read, and roughly what that costs."""

from __future__ import annotations

import argparse

from . import chat, pictures
from .arguments import check_max_cost, images, models, no_images, reading, small
from .document import Doc, chunk
from .llm import BILLED_CHARS, DEFAULT_MODEL, SECOND_READER, LLMError, check_limit, chosen, price_of
from .pipeline import SMALL_CALLS, Checker, chars, small_size
from .prices import Usage, shown


def _costs(a: argparse.Namespace, readers: tuple[str | None, ...]) -> bool:
    """Whether --max-cost would work, and calls cost something at all."""
    backend, used = chosen(a.backend), models(a, readers)
    try:
        check_limit(backend, used, a.base_url, a.price)
    except LLMError:
        return False
    return not all((p := price_of(backend, m, a.base_url, a.price)) and p.input == p.output == 0 for m in used)


def _reading_cost(a: argparse.Namespace, readers: tuple[str | None, ...], sent: int, calls: int) -> str:
    known = [price_of(chosen(a.backend), m, a.base_url, a.price) for m in models(a, readers)]
    if not all(known):
        return "There are no measurements to estimate a cost from for these options."
    if not any(p.input or p.output for p in known):
        return "The model runs on your own computer, or is free, so it costs nothing."
    each = Usage(int(sent / 4 / max(1, calls)), 0)  # English has about 4 characters per token
    cost = sum(p.of(each) for p in known) * calls / len(known)
    return (
        f"Reading the texts costs about {shown(cost)} at API list prices. The answers, which include thinking, and "
        "judging and proving come on top, and often cost more than that."
    )


def preview(docs: list[Doc], a: argparse.Namespace, log=lambda m: None) -> str:
    out = [f"{len(d.text):>12,}  {d.name}" for d in docs]
    out.append(f"{sum(len(d.text) for d in docs):>12,}  characters in {len(docs)} documents")
    if a.mode == "links":
        return "\n".join([*out, "", "Checking links makes no model calls."])
    passes = max(1, a.passes)
    size, readers = reading(a)
    checker = Checker(None, batch_chars=size, compare=a.compare, log=log)
    docs = checker.prepared(docs)
    sizes, calls, batches = small_size(docs) if small(a) else None, 0, []
    if sizes:
        sent = sizes.sent
        out += [
            "",
            f"For a small model: {sizes.parts:,} short readings and {sizes.pairs:,} pairs of statements to compare, "
            f"{sizes.calls:,} small calls or more, {sent:,} characters in total.",
        ]
        own = chosen(a.backend) == "ollama" or chat.llama(a.backend, a.base_url, a.model)
        if sizes.calls > SMALL_CALLS and a.max_calls is None and not own:
            out.append(f"That is over the limit of {SMALL_CALLS}, so the check needs a limit of your own: --max-calls.")
    else:
        batches = checker.batches(docs)
        times = passes * len(readers)
        calls, sent = len(batches) * times, sum(chars(c) for b in batches for c in b) * times
        out += ["", f"Reading: {calls} large call{'s' * (calls != 1)}, {sent:,} characters in total."]
    if any(c.excerpt for b in batches for c in b):
        out.append("Every document is read once, together with the most similar excerpts from all the others.")
    if len(readers) > 1 and len(batches) > 1:
        out.append("Two models read everything; --second-reader none leaves one out, which costs less but finds less.")
    pictured = 0
    found, able = pictures.find(docs, a.max_images) if images(a) else ([], [])
    if found or a.images:
        send = pictures.distinct(found)
        pictured = len(send) if a.images else min(len(send), a.max_images)
        out.append(
            f"Pictures: {pictured} small calls. {len(found)} found in {len(able)} documents, "
            f"{sum(bool(p.why_not) and not p.statements for p in found)} of them left out."
        )
        web = {d.name for d in docs if d.url}
        if any(p.data and p.doc in web for p in found):
            out.append("To count them, the pictures of the web pages were downloaded.")
        if why := no_images(a):
            out.append(why)
        if len(send) > pictured:
            out.append(f"{len(send) - pictured} more are over the limit. To read all: --max-images {len(send)}.")
        elif len(send) > a.max_images:
            out.append(f"That is over the limit of {a.max_images}. Accept it with --max-images {len(send)}.")
    if calls > a.max_batches:
        out.append(
            f"That is over the limit of {a.max_batches}, so the check would be refused. "
            f"Accept it with --max-batches {calls}."
        )
    check_max_cost(a, readers)
    key = chat.billed(chosen(a.backend))
    if key and sent > BILLED_CHARS and not a.accept_cost:
        out.append(f"This is billed to the owner of {key}, so it needs --accept-cost. Ask, if that is not you.")
    limits = "--max-calls or --max-cost" if _costs(a, readers) else "--max-calls"
    out.append(
        ("Asking again, judging and proving add small" if sizes else "Judging and proving add smaller")
        + " calls for every suspicion"
        + (
            f". Deep mode adds {sum(len(chunk(d)) for d in docs):,} to extract the claims, and then more to group and "
            "translate them, which depends on how many there are."
            if a.mode == "deep"
            else "."
        )
        + (f" All together stop at {a.max_calls:,}." if a.max_calls is not None else "")
        + (f" No more start after {shown(a.max_cost)}." if a.max_cost is not None else "")
        + (f" Limit them with {limits}." if a.max_calls is None and a.max_cost is None else "")
    )
    claude = a.backend in ("auto", "api", "cli") and a.model in (None, DEFAULT_MODEL)
    if claude and readers == (None, SECOND_READER) and a.mode == "standard":
        # Reading a million characters with both models cost $2.50. Judging and proving a suspicion costs up to $0.10,
        # and there were from 1.5 to 10 of them in 100,000 characters of manuals.
        price = 0.13 * sent / 100_000 + 0.03 * pictured
        size = sum(len(d.text) for d in docs) / 100_000
        low, high = price + max(0.1, 0.1 * size), price + max(1, size)
        out.append(
            f"Very rough cost: ${low:.2f} to ${high:.2f} at API list prices, judging by a few measured runs. "
            "It depends on how much is found."
        )
    else:
        out.append(_reading_cost(a, readers, sent, sizes.calls if sizes else calls))
    return "\n".join([*out, "Answers that are already cached cost nothing."])
