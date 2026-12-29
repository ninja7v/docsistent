"""Guards for running programs and fetching pages while surrounded by somebody else's files."""

from __future__ import annotations

import re
import shutil
import urllib.error
import urllib.request
from pathlib import Path


def which(command: str) -> str | None:
    """Like shutil.which, but never a program in the current folder.

    Windows looks there first, so a downloaded repository could bring its own claude.exe or git.exe.
    """
    found = shutil.which(command)
    return None if found and found.startswith(".") else found


def clean(text: str) -> str:
    """Without control characters: names and messages from outside must not control the terminal."""
    return re.sub(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", "", text)


def join(folder: Path, target: str) -> Path:
    """A path that a document gives, which has to be relative.

    Windows would log in to the server of a network path just to look at it. Raises ValueError.
    """
    if re.match(r"\s*(?:[\\/]|[a-zA-Z]:)", target):
        raise ValueError(f"not a relative path: {target}")
    return folder / target


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"redirected to {newurl}", headers, fp)


# urllib would send the API key along to wherever it is redirected.
open_without_redirects = urllib.request.build_opener(_NoRedirect).open
