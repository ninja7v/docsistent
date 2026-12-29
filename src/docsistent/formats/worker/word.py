"""What anydoc leaves out of Word documents."""

import re

from archive import rewritten
from symbols import character


def prepared(body: bytes) -> bytes:
    """With normal characters for those from the "Insert symbol" dialog, such as ≤ and ✓."""
    symbol = re.compile(rb'<w:sym (?=[^<>]*w:char="[0-9a-fA-F]{1,4}")[^<>]*/>')
    return rewritten(body, lambda _, data: symbol.sub(_text, data))


def _text(m: re.Match) -> bytes:
    font = re.search(rb'w:font="([^"]*)"', m[0])
    code = int(re.search(rb'w:char="([0-9a-fA-F]{1,4})"', m[0])[1], 16)
    known = character(font[1].decode("utf-8", "replace") if font else "", code)
    if known:
        code = ord(known)
    elif code < 0x20 or 0xD800 <= code < 0xF900:  # not text, or known to that font only
        code = 0xFFFD
    return b"<w:t>&#%d;</w:t>" % code
