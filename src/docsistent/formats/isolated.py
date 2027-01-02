"""Runs the conversion libraries in a process of its own: a damaged or hostile file can crash them or keep them busy."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

WORKER = Path(__file__).with_name("worker")
TIMEOUT = 300  # seconds; a PDF of 600 pages takes about 10
PICTURES_TIMEOUT = 1200  # a PDF with 1000 figures takes about 5 minutes


def convert(kind: str, body: bytes) -> dict:
    """What the worker makes of a document. Raises ValueError if it cannot be read."""
    answer = _ask(kind, body)
    if "error" in answer:
        raise ValueError(answer["error"])
    for x in answer.get("pictures", ()):
        x["data"] = answer["data"][x["data"]]
    return answer


def _ask(kind: str, body: bytes) -> dict:
    limit = PICTURES_TIMEOUT if kind.endswith("-pictures") else TIMEOUT
    try:
        # -P: a module in the current folder, which may come with the documents, must not be loaded.
        cmd = [sys.executable, "-P", str(WORKER), kind]
        run = subprocess.run(cmd, input=body, capture_output=True, timeout=limit)
        return json.loads(run.stdout)
    except subprocess.TimeoutExpired as e:
        raise ValueError(f"reading it took more than {limit} seconds") from e
    except ValueError as e:
        why = run.stderr.decode("utf-8", "replace").strip().split("\n")[0]
        raise ValueError(f"the {kind} reader crashed: {why or f'exit code {run.returncode}'}") from e
