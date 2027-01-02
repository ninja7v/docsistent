"""Shared options from [tool.docsistent] in the pyproject.toml of the current folder."""

from __future__ import annotations

import tomllib
from pathlib import Path

ALLOWED = (
    "baseline",
    "batch-chars",
    "check-urls",
    "compare",
    "crawl",
    "exclude",
    "fail-on",
    "format",
    "gitignore",
    "images",
    "max-batches",
    "max-calls",
    "max-cost",
    "max-images",
    "mode",
    "model",
    "passes",
    "second-reader",
    "small-model",
    "workers",
)
# The file can come with somebody else's repository, so it must not decide who receives the documents
# and the API key, what is spent or counted as spent, which files are written, nor which saved answers are believed.
REFUSED = ("accept-cost", "backend", "base-url", "cache-dir", "output", "price", "smt-dir")


SWITCHES = ("check-urls", "gitignore", "images", "small-model")


class ConfigError(Exception):
    pass


def options(path: Path = Path("pyproject.toml")) -> list[str]:
    """The settings as command line arguments, so that they are validated and overridden like those."""
    try:
        tool = tomllib.loads(path.read_text(encoding="utf-8")).get("tool", {})
    except FileNotFoundError:
        return []
    except (OSError, ValueError, RecursionError) as e:
        raise ConfigError(f"cannot read {path}: {e}") from e
    table = tool.get("docsistent", {}) if isinstance(tool, dict) else {}
    if not isinstance(table, dict):
        raise ConfigError(f"[tool.docsistent] in {path} is not a table")
    out = []
    for key, value in table.items():
        key = key.replace("_", "-")
        if key in REFUSED:
            raise ConfigError(f"{key!r} is not accepted in {path}, only on the command line")
        if key not in ALLOWED:
            raise ConfigError(f"unknown option {key!r} in {path}; possible are {', '.join(ALLOWED)}")
        if isinstance(value, bool) != (key in SWITCHES):
            raise ConfigError(f"wrong kind of value for {key!r} in {path}")
        if isinstance(value, bool):
            out.append(f"--{key}" if value else f"--no-{key}")
            continue
        values = value if key == "exclude" and isinstance(value, list) else [value]
        kinds = (str, int, float) if key == "max-cost" else (str, int)
        if not all(isinstance(v, kinds) for v in values):
            raise ConfigError(f"wrong kind of value for {key!r} in {path}")
        out += [f"--{key}={v}" for v in values]
    return out
