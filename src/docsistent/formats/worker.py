"""Reads a document from standard input and writes what it holds as JSON. Run by isolated.py."""

import io
import json
import re
import sys
import zipfile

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
MAX_UNPACKED = 512 << 20  # as in anydoc


def pdf(body: bytes, kind: str) -> dict:
    from liteparse import LiteParse

    parser = LiteParse(
        output_format="markdown",
        ocr_enabled=False,
        image_mode="placeholder",
        keep_headers_footers=True,  # it takes similar sentences on two pages for a header and leaves out both
        include_complexity=True,
        max_pages=1_000_000,  # it stops after 1000 by default
        quiet=True,
    )
    pages = [
        {
            "number": page.page_num,
            "markdown": page.markdown,
            "text": " ".join(item.text for item in page.text_items),
            "scanned": "scanned" in page.complexity.reasons,
        }
        for page in parser.parse(body).pages
    ]
    return {"pages": pages}


def office(body: bytes, kind: str) -> dict:
    import anydoc

    if kind == "docx":
        body = with_symbols(body)
    document = anydoc.to_document(body, kind)
    assets = [x.origin_part.rsplit("/", 1)[-1] for x in document.assets]
    images = []  # (number of headings before it, name); the Markdown only has their descriptions
    headings = 0

    def look(blocks):
        for block in blocks:
            inline(block.content or [])
            look(block.blocks or [])
            for item in block.list.items if block.list else []:
                look(item.blocks)
            for row in block.table.grid if block.table else []:
                for slot in row:
                    look(slot.cell.blocks if slot.cell else [])

    def inline(content):
        for x in content:
            if x.kind == "image" and x.source and x.source.kind == "asset":
                images.append((headings, assets[x.source.asset_id]))
            inline(x.content or [])

    def visible(content):
        return any((x.text or x.alt or "").strip() or visible(x.content or []) for x in content)

    for block in document.blocks:
        # Markdown has no headings in tables, and none without text.
        headings += block.kind == "heading" and visible(block.content or [])
        look([block])
    for note in document.notes:
        look(note.blocks)
    return {"markdown": anydoc.to_markdown_bytes(body, kind), "images": list(dict.fromkeys(images))}


def with_symbols(body: bytes) -> bytes:
    """With normal characters for those from the "Insert symbol" dialog, such as ≤ and ✓, which anydoc leaves out."""

    def character(m):
        font = re.search(rb'w:font="([^"]*)"', m[0])
        code = int(re.search(rb'w:char="([0-9a-fA-F]{1,4})"', m[0])[1], 16)
        table = FONTS.get(font[1].decode("utf-8", "replace").lower() if font else "")
        if table and (code < 0x100 or code >> 8 == 0xF0):
            code = ord(table.get(code & 0xFF, "\ufffd"))
        elif code < 0x20 or 0xD800 <= code < 0xF900:  # not text, or known to that font only
            code = 0xFFFD
        return b"<w:t>&#%d;</w:t>" % code

    out = io.BytesIO()
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as old, zipfile.ZipFile(out, "w") as new:
            if sum(x.file_size for x in old.infolist()) > MAX_UNPACKED:
                return body
            texts = {x: old.read(x) for x in old.infolist() if x.filename.endswith(".xml")}
            if not any(b"<w:sym " in data for data in texts.values()):
                return body
            symbol = re.compile(rb'<w:sym (?=[^<>]*w:char="[0-9a-fA-F]{1,4}")[^<>]*/>')
            for x in old.infolist():
                new.writestr(x.filename, symbol.sub(character, texts[x]) if x in texts else old.read(x))
    except Exception:  # not a sound file: anydoc says why
        return body
    return out.getvalue()


if __name__ == "__main__":
    kind = sys.argv[1]
    try:
        answer = (pdf if kind == "pdf" else office)(sys.stdin.buffer.read(), kind)
    except Exception as e:  # each library has its own
        answer = {"error": str(e)}
    sys.stdout.buffer.write(json.dumps(answer).encode())
