"""The characters behind the codes of symbol fonts."""

# What the symbol fonts of Microsoft Office show for the codes from 0x20 and from 0xA0, as far as it matters.
SYMBOL = {
    0x20: " !∀#∃%&∋()∗+,−./0123456789:;<=>?≅ΑΒΧΔΕΦΓΗΙϑΚΛΜΝΟΠΘΡΣΤΥςΩΞΨΖ[∴]⊥_‾αβχδεφγηιϕκλμνοπθρστυϖωξψζ{|}∼",  # noqa: RUF001
    0xA0: "€ϒ′≤⁄∞ƒ♣♦♥♠↔←↑→↓°±″≥×∝∂•÷≠≡≈…⏐⎯↵ℵℑℜ℘⊗⊕∅∩∪⊃⊇⊄⊂⊆∈∉∠∇®©™∏√⋅¬∧∨⇔⇐⇑⇒⇓◊〈®©™∑",  # noqa: RUF001
}
FONTS = {
    "symbol": {start + i: x for start, row in SYMBOL.items() for i, x in enumerate(row)},
    "wingdings": dict(zip(b"\x6c\x6e\x6f\xa7\xa8\xdf\xe0\xe8\xfb\xfc\xfd\xfe", "●■☐▪☐←→→✗✓☒☑", strict=True)),
    "wingdings 2": dict(zip(b"\x4f\x50\x51\x52\x53\x54\xa3", "✗✓☒☑☒☒☐", strict=True)),
}


def character(font: str, code: int) -> str | None:
    """None if the code does not belong to one of these fonts, \ufffd if it is not known."""
    table = FONTS.get(font.lower())
    if table is None or not (code < 0x100 or code >> 8 == 0xF0):
        return None
    return table.get(code & 0xFF, "\ufffd")
