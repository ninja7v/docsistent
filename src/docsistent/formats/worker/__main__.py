"""Reads a document from standard input and writes what it holds as JSON. Run by isolated.py."""

import json
import sys
from xml.etree.ElementTree import ParseError

MOST_MEMORY = 8 << 30
MOST_DATA = 1 << 30  # of all pictures in one document, as text


def pdf(body: bytes, kind: str) -> dict:
    from liteparse import LiteParse
    from tables import corrected

    parser = LiteParse(
        output_format="markdown",
        ocr_enabled=False,
        image_mode="placeholder",
        keep_headers_footers=True,  # it takes similar sentences on two pages for a header and leaves out both
        include_complexity=True,
        extract_blocks=True,  # these are for the tables
        emit_word_boxes=True,
        extract_vector_graphics=True,
        max_pages=1_000_000,  # it stops after 1000 by default
        quiet=True,
    )
    pages = [
        {
            "number": page.page_num,
            "markdown": corrected(page),
            "text": " ".join(item.text for item in page.text_items),
            "scanned": "scanned" in page.complexity.reasons,
        }
        for page in parser.parse(body).pages
    ]
    return {"pages": pages}


def office(body: bytes, kind: str) -> dict:
    import anydoc
    import opendocument
    import presentation
    import slides
    import word
    from archive import MARK

    if kind == "docx":
        body = word.prepared(body)
    elif kind in ("odt", "odp"):
        try:
            body = opendocument.prepared(body)
        except ParseError:
            anydoc.to_document(body, kind)  # it may know better what is wrong, such as a password
            raise
    elif kind == "pptx":
        body = presentation.prepared(body)
    document = anydoc.to_document(body, kind)
    assets = [x.origin_part.rsplit("/", 1)[-1] for x in document.assets]
    counts_slides = kind in ("pptx", "odp")
    images = []  # (number of headings or slides before it, name); the Markdown only has their descriptions
    section = 0

    def look(blocks, top=False):
        nonlocal section
        for block in blocks:
            content = block.content or []
            marked = bool(content) and (content[0].text or "").startswith(MARK)
            # Markdown has no headings in tables, and none without text.
            heading = block.kind == "heading" and (top or marked) and visible(content)
            section += marked if counts_slides else heading
            inline(content)
            look(block.blocks or [])
            for item in block.list.items if block.list else []:
                look(item.blocks)
            for row in block.table.grid if block.table else []:
                for slot in row:
                    look(slot.cell.blocks if slot.cell else [])

    def inline(content):
        for x in content:
            if x.kind == "image" and x.source and x.source.kind == "asset":
                images.append((section, assets[x.source.asset_id]))
            inline(x.content or [])

    def visible(content):
        return any((x.text or x.alt or "").strip() or visible(x.content or []) for x in content)

    look(document.blocks, top=True)
    for note in document.notes:
        look(note.blocks)
    markdown = anydoc.to_markdown_bytes(body, kind)
    if kind == "odt":
        markdown = opendocument.finished(markdown)
    elif counts_slides:
        count = len(presentation.slides(body)) if kind == "pptx" else opendocument.slides(body)
        markdown = slides.finished(markdown, count)
        images = {name: (slide, name) for slide, name in reversed(images)}.values()  # a logo is on every slide
    return {"markdown": markdown, "images": list(dict.fromkeys(images))}


def only_pictures(body: bytes, kind: str) -> dict:
    import pictures

    if kind == "pdf":
        return {"pictures": pictures.pdf(body)}
    if kind == "pptx":
        import presentation

        return {"pictures": pictures.slides(body, presentation.slides(body))}
    import anydoc
    import wordshapes

    marked, drawn = wordshapes.diagrams(body)
    out = pictures.word(anydoc.to_document(marked, kind), pictures.crops(body), drawn or [])
    if drawn is None:
        out.append(pictures.found(0, "diagrams made of shapes", b"", why_not="their places in the file cannot be read"))
    return {"pictures": out + pictures.old_drawings(body)}


def drawing(body: bytes) -> dict:
    import svg

    out = svg.connected(body)
    return {"statements": out.statements, "unclear": out.unclear}


def shared(pictures: list[dict]) -> dict:
    """With the data of each picture once, and its number where it is used."""
    data: dict[str, int] = {"": 0}
    size = 0
    for x in pictures:
        if x["data"] not in data:
            size += len(x["data"])
            if size > MOST_DATA:
                x |= {"data": "", "why_not": "there are too many large pictures in this file"}
        x["data"] = data.setdefault(x["data"], len(data))
    return {"pictures": pictures, "data": list(data)}


def limit_memory() -> None:
    """A small file can need any amount. Without this, the computer would slow down until something else is ended."""
    if sys.platform == "win32":
        import memory

        memory.limit(MOST_MEMORY)
    elif sys.platform == "linux":  # macOS has no such limit
        import resource

        hard = resource.getrlimit(resource.RLIMIT_AS)[1]
        most = MOST_MEMORY if hard == resource.RLIM_INFINITY else min(MOST_MEMORY, hard)
        resource.setrlimit(resource.RLIMIT_AS, (most, hard))


def read(body: bytes, kind: str) -> dict:
    if kind.endswith("-pictures"):
        return shared(only_pictures(body, kind.removesuffix("-pictures"))["pictures"])
    if kind in ("xlsx", "ods"):
        import calc
        import workbook

        return {"sheets": workbook.sheets(body, calc.sheets if kind == "ods" else workbook.excel)}
    if kind == "mail":
        import mail

        return mail.read(body)
    if kind == "svg":
        return drawing(body)
    return (pdf if kind == "pdf" else office)(body, kind)


def answer(kind: str, body: bytes | None = None) -> bytes:
    """What the document holds, or why it cannot be read. Without `body`, this is a process for one document."""
    try:
        if body is None:
            limit_memory()
            body = sys.stdin.buffer.read()
        found = read(body, kind)
    except MemoryError:
        found = {"error": f"reading it needs more than {MOST_MEMORY >> 30} GB of memory"}
    except Exception as e:  # each library has its own
        found = {"error": str(e)}
    return json.dumps(found).encode()


if __name__ == "__main__":
    sys.stdout.buffer.write(answer(sys.argv[1]))
