"""What anydoc leaves out of Word documents."""

import re

from archive import rewritten

# What Word's symbol fonts show for the codes from 0x20 and from 0xA0, as far as it can matter to the meaning.
SYMBOL = {
    0x20: " !∀#∃%&∋()∗+,−./0123456789:;<=>?≅ΑΒΧΔΕΦΓΗΙϑΚΛΜΝΟΠΘΡΣΤΥςΩΞΨΖ[∴]⊥_‾αβχδεφγηιϕκλμνοπθρστυϖωξψζ{|}∼",  # noqa: RUF001
    0xA0: "€ϒ′≤⁄∞ƒ♣♦♥♠↔←↑→↓°±″≥×∝∂•÷≠≡≈…⏐⎯↵ℵℑℜ℘⊗⊕∅∩∪⊃⊇⊄⊂⊆∈∉∠∇®©™∏√⋅¬∧∨⇔⇐⇑⇒⇓◊〈®©™∑",  # noqa: RUF001
}
FONTS = {
    "symbol": {start + i: x for start, row in SYMBOL.items() for i, x in enumerate(row)},
    "wingdings": dict(zip(b"\x6c\x6e\x6f\xa7\xa8\xdf\xe0\xe8\xfb\xfc\xfd\xfe", "●■☐▪☐←→→✗✓☒☑", strict=True)),
    "wingdings 2": dict(zip(b"\x4f\x50\x51\x52\x53\x54\xa3", "✗✓☒☑☒☒☐", strict=True)),
}


def prepared(body: bytes) -> bytes:
    """With normal characters for those from the "Insert symbol" dialog, such as ≤ and ✓."""
    symbol = re.compile(rb'<w:sym (?=[^<>]*w:char="[0-9a-fA-F]{1,4}")[^<>]*/>')
    return rewritten(body, lambda _, data: symbol.sub(_character, data))


def _character(m: re.Match) -> bytes:
    font = re.search(rb'w:font="([^"]*)"', m[0])
    code = int(re.search(rb'w:char="([0-9a-fA-F]{1,4})"', m[0])[1], 16)
    table = FONTS.get(font[1].decode("utf-8", "replace").lower() if font else "")
    if table and (code < 0x100 or code >> 8 == 0xF0):
        code = ord(table.get(code & 0xFF, "\ufffd"))
    elif code < 0x20 or 0xD800 <= code < 0xF900:  # not text, or known to that font only
        code = 0xFFFD
    return b"<w:t>&#%d;</w:t>" % code
