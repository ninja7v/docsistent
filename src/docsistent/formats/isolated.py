"""Runs the conversion libraries in a process of its own: a damaged or hostile file can crash them or keep them busy."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

WORKER = Path(__file__).with_name("worker.py")
TIMEOUT = 300  # seconds; a PDF of 600 pages takes about 10


def convert(kind: str, body: bytes) -> dict:
    """What worker.py makes of a document. Raises ValueError if it cannot be read."""
    try:
        # -P: a module in the current folder, which may come with the documents, must not be loaded.
        cmd = [sys.executable, "-P", str(WORKER), kind]
        run = subprocess.run(cmd, input=body, capture_output=True, timeout=TIMEOUT)
        answer = json.loads(run.stdout)
    except subprocess.TimeoutExpired as e:
        raise ValueError(f"reading it took more than {TIMEOUT} seconds") from e
    except ValueError as e:
        why = run.stderr.decode("utf-8", "replace").strip().split("\n")[0]
        raise ValueError(f"the {kind} reader crashed: {why or f'exit code {run.returncode}'}") from e
    if "error" in answer:
        raise ValueError(answer["error"])
    return answer
