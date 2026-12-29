"""Office documents are zip archives. This changes their parts before the conversion."""

import io
import zipfile
from collections.abc import Callable
from xml.etree.ElementTree import ParseError

MARK = "\U0010fffd"  # for what has to be found again after the conversion; a character for private use

# The limits of anydoc, which refuses what is larger. A small file can unpack to gigabytes.
MAX_UNPACKED = 512 << 20
MAX_PART = 128 << 20
MAX_TAGS = 4_000_000


def read(archive: zipfile.ZipFile, part: zipfile.ZipInfo) -> bytes:
    """Raises ValueError if the part is larger than anydoc allows."""
    if part.file_size > MAX_PART:
        raise ValueError("too large")
    data = archive.read(part)
    if data.count(b"<") > MAX_TAGS:
        raise ValueError("too many tags")
    return data


def rewritten(body: bytes, change: Callable[[str, bytes], bytes]) -> bytes:
    """With every XML part as `change` returns it.

    Unsound and oversized files stay as they are: anydoc says what is wrong. Raises ParseError if `change` does.
    """
    out = io.BytesIO()
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as old, zipfile.ZipFile(out, "w") as new:
            if sum(x.file_size for x in old.infolist()) > MAX_UNPACKED:
                return body
            parts = [x for x in old.infolist() if x.filename.endswith(".xml")]
            before = {x: read(old, x) for x in parts}
            after = {x: change(x.filename, data) for x, data in before.items()}
            if after == before:
                return body
            for x in old.infolist():
                new.writestr(x.filename, after[x] if x in after else old.read(x))
    except ParseError:
        raise
    except Exception:
        return body
    return out.getvalue()
