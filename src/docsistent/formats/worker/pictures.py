"""Finds the pictures of a document, with their place and the text around them. Nothing is recognised in them here."""

import base64
import functools
import hashlib
import io
import json
import posixpath
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
import zlib

CAPTION = re.compile(
    r"\s*(?:fig(?:ure|\.)?|abb(?:ildung|\.)?|chart|diagram|image|graph|schema|plan|map)\b.{0,6}\d", re.I
)
DPI = 144
LONGEST = 2400  # pixels of a page, for drawings on large paper
CELL = 6  # points: what is closer than this belongs together
APART = 40  # points: so far, if there is no text between, as dimensions are drawn at a distance from the part


@functools.cache  # Office files show one picture on many slides
def encoded(data: bytes) -> str:
    return base64.b64encode(data).decode()


def found(part: int, name: str, data: bytes, box=None, caption="", around=(), alt="", **more) -> dict:
    """`box` is left, top, right and bottom as parts of the page. There can also be:

    same: tells whether it is the same picture elsewhere or later, if the data can differ
    visible: the part of the image that the document shows, like `box`
    statements: what it says, if that is known without looking at it
    why_not: why it cannot be read
    """
    return {
        "part": part,
        "name": name,
        "data": encoded(data),
        "box": [round(min(max(x, 0), 1), 3) for x in box] if box else None,
        "caption": " ".join(caption.split()),
        "around": [" ".join(x.split()) for x in around if x and x.strip()],
        "alt": " ".join((alt or "").split()),
        **more,
    }


# --- PDF -----------------------------------------------------------------


def pdf(body: bytes) -> list[dict]:
    from liteparse import LiteParse

    options = {"ocr_enabled": False, "quiet": True, "max_pages": 1_000_000}
    parser = LiteParse(
        output_format="markdown",
        extract_vector_graphics=True,
        extract_images=True,
        extract_blocks=True,
        include_complexity=True,
        keep_headers_footers=True,
        **options,
    )
    result = parser.parse(body)
    images: dict[int, list] = {}
    digests: dict[tuple, str] = {}
    for x in result.images:
        digests[x.page, round(x.bbox.x), round(x.bbox.y)] = hashlib.sha256(x.bytes).hexdigest()
        images.setdefault(x.page, []).append((x.bbox.x, x.bbox.y, x.bbox.x + x.bbox.width, x.bbox.y + x.bbox.height))
    figures = {}
    for page in result.pages:
        scanned = page.complexity and "scanned" in page.complexity.reasons
        whole = [(0, 0, page.width, page.height)]
        boxes = whole if scanned else regions(page, images.get(page.page_num, []))
        if boxes and turned(page):
            boxes = whole
        if boxes:
            figures[page.page_num] = (page, boxes)
    out = []
    small = []
    for x in result.images:
        box = (x.bbox.x, x.bbox.y, x.bbox.x + x.bbox.width, x.bbox.y + x.bbox.height)
        if (x.bbox.width < 40 or x.bbox.height < 30) and not any(
            within(box, figure) for figure in figures.get(x.page, (None, []))[1]
        ):
            small.append(x)
    if small:
        why = "too small to say much"
        out.append(found(small[0].page, f"{len(small)} small image{'s' * (len(small) > 1)}", b"", why_not=why))
    if not figures:
        return out
    side = max(max(page.width, page.height) for page, _ in figures.values())
    dpi = min(DPI, LONGEST * 72 / side)
    wanted = ",".join(map(str, sorted(figures)))
    shots = LiteParse(extract_screenshots=True, target_pages=wanted, dpi=dpi, **options).parse(body).screenshots
    for shot in shots:
        page, boxes = figures[shot.page_num]
        scale = shot.width / page.width
        for n, box in enumerate(boxes, 1):
            caption, around = beside(page, box)
            whole = box == (0, 0, page.width, page.height)
            data = shot.image_bytes if whole else cropped(shot.image_bytes, [round(x * scale) for x in box])
            part = (box[0] / page.width, box[1] / page.height, box[2] / page.width, box[3] / page.height)
            name = f"figure-{page.page_num}-{n}"
            out.append(found(page.page_num, name, data, part, caption, around, same=signature(page, box, digests)))
    return out


def turned(page) -> bool:
    """Whether the renderer has turned a page with sideways text upright. The places of its texts are not turned then,
    so they do not tell which part of the picture is which."""
    long = [x for x in page.text_items if len(x.text) >= 6]
    return sum(x.height > x.width and abs(x.rotation) < 45 for x in long) > len(long) / 2


def signature(page, box: tuple, digests: dict) -> str:
    """The same for the same figure on another page or computer, also with another page number beside it."""
    graphics = page.vector_graphics
    parts = [tuple(x.bbox) for x in graphics.shapes] if graphics else []
    parts = [
        [round(p[0] - box[0]), round(p[1] - box[1]), round(p[2]), round(p[3])]
        for p in parts
        if within((p[0], p[1], p[0] + p[2], p[1] + p[3]), box)
    ]
    inside = [d for (n, x, y), d in digests.items() if n == page.page_num and within((x, y, x, y), box)]
    told = [] if inside and not parts else sorted(x.text for x in page.text_items if within((x.x, x.y, x.x, x.y), box))
    told = [x for x in told if not x.strip().isdigit()] if len(told) < 3 else told
    return hashlib.sha256(json.dumps([sorted(parts), sorted(inside), told]).encode()).hexdigest()


def regions(page, images: list[tuple]) -> list[tuple]:
    """Where the page has a figure: images, and drawings that are more than a frame, a rule or a table."""
    drawn = []  # (box, whether tables do not have it)
    graphics = page.vector_graphics
    whole = page.width * page.height
    for x in graphics.shapes if graphics else []:
        a, b, wide, high = x.bbox
        c, d = a + wide, b + high
        invisible = not x.stroke and (not x.fill or (x.fill_color or "").lower().endswith("ffffff"))
        if not invisible and (c - a) * (d - b) < 0.8 * whole:
            drawn.append(((a, b, c, d), x.has_curve))
    for x in graphics.lines if graphics else []:
        box = (min(x.x1, x.x2), min(x.y1, x.y2), max(x.x1, x.x2), max(x.y1, x.y2))
        drawn.append((box, box[2] - box[0] > 2 and box[3] - box[1] > 2))
    groups = bridged(joined([box for box, _ in drawn] + images, page), page)
    blocks = page.blocks or []
    tables = [x.bbox for x in blocks if x.kind == "table" and x.bbox]
    out = []
    for group in groups:
        seen = max(group[0], 0), max(group[1], 0), min(group[2], page.width), min(group[3], page.height)
        if seen[2] - seen[0] < 40 or seen[3] - seen[1] < 30:  # small, or outside of the page
            continue
        inside = [(box, special) for box, special in drawn if within(box, group)]
        image = any(within(box, group) for box in images)
        special = sum(s for _, s in inside)
        table = ruled(group, [box for box, _ in inside], page) or any(
            overlap(group, (t.x, t.y, t.x + t.width, t.y + t.height)) > 0.6 for t in tables
        )
        if image or (len(inside) >= 4 and (special >= 3 or not table)):
            out.append(with_labels(seen, page))
    return joined(out, page) if len(out) > 1 else out


def ruled(group: tuple, lines: list[tuple], page) -> bool:
    """A table or a framed text: rules from side to side, and full of text, which is read as such anyway."""
    across = sum(x[3] - x[1] < 3 and x[2] - x[0] > 0.9 * (group[2] - group[0]) for x in lines)
    down = sum(x[2] - x[0] < 3 and x[3] - x[1] > 0.9 * (group[3] - group[1]) for x in lines)
    inside = [x for x in page.text_items if within((x.x, x.y, x.x + x.width, x.y + x.height), group)]
    size = (group[2] - group[0]) * (group[3] - group[1])
    return across + down >= 2 and sum(x.width * x.height for x in inside) > 0.1 * size


def bridged(groups: list[tuple], page) -> list[tuple]:
    """With parts of one drawing together. Headings, captions and longer texts separate what is around them."""
    if len(groups) > 200:
        return groups
    texts = [
        (x.bbox.x + x.bbox.width / 2, x.bbox.y + x.bbox.height / 2)
        for x in page.blocks or []
        if x.bbox and x.text and (x.kind == "heading" or len(x.text) > 40 or CAPTION.match(x.text))
    ]

    def holds(box, at):
        return box[0] <= at[0] <= box[2] and box[1] <= at[1] <= box[3]

    def union(a, b):
        return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])

    groups, again = list(groups), True
    while again:
        again = False
        for i, a in enumerate(groups):
            for j in range(i + 1, len(groups)):
                b = groups[j]
                gap = max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])
                both = union(a, b)
                if gap < APART and not any(holds(both, t) and not holds(a, t) and not holds(b, t) for t in texts):
                    groups[i], again = both, True
                    del groups[j]
                    break
            if again:
                break
    return groups


def joined(boxes: list[tuple], page) -> list[tuple]:
    """Boxes around everything that touches or nearly does, found on a coarse grid as there can be many thousands."""
    wide, high = int(page.width // CELL) + 2, int(page.height // CELL) + 2

    def cells(box):
        a, b, c, d = (int(x // CELL) for x in box)
        return max(a, 0), max(b, 0), min(c, wide - 1), min(d, high - 1)

    spans = {}
    for box in boxes:
        spans.setdefault(cells(box), []).append(box)
    grid: dict[tuple[int, int], int] = {}
    owner = list(range(len(spans)))

    def root(n):
        while owner[n] != n:
            owner[n] = owner[owner[n]]
            n = owner[n]
        return n

    for n, (a, b, c, d) in enumerate(spans):
        for x in range(a, c + 1):
            for y in range(b, d + 1):
                for near in ((x, y), (x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                    if grid.get(near, n) != n:
                        owner[root(grid[near])] = root(n)
                grid[x, y] = n
    groups: dict[int, list] = {}
    for n, members in enumerate(spans.values()):
        groups.setdefault(root(n), []).extend(members)
    found = [
        (min(x[0] for x in g), min(x[1] for x in g), max(x[2] for x in g), max(x[3] for x in g))
        for g in groups.values()
    ]
    return sorted(found, key=lambda x: (x[1], x[0]))


def within(inner, outer) -> bool:
    a, b, c, d = inner  # written out, as it is asked millions of times
    return a >= outer[0] - 1 and b >= outer[1] - 1 and c <= outer[2] + 1 and d <= outer[3] + 1


def overlap(a, b) -> float:
    """The part of a that b covers."""
    wide, high = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    return max(wide, 0) * max(high, 0) / max((a[2] - a[0]) * (a[3] - a[1]), 1)


def with_labels(box, page) -> tuple:
    """Together with short texts at its edge, such as the numbers and names of the axes."""
    texts = [x for x in page.text_items if x.text.strip() and len(x.text) <= 40 and not CAPTION.match(x.text)]
    for _ in range(3):
        a, b, c, d = box
        near = [x for x in texts if x.x < c + 9 and x.x + x.width > a - 9 and x.y < d + 9 and x.y + x.height > b - 9]
        box = (
            min([a, *(x.x for x in near)]),
            min([b, *(x.y for x in near)]),
            max([c, *(x.x + x.width for x in near)]),
            max([d, *(x.y + x.height for x in near)]),
        )
    return max(box[0] - 4, 0), max(box[1] - 4, 0), min(box[2] + 4, page.width), min(box[3] + 4, page.height)


def beside(page, box) -> tuple[str, list[str]]:
    """The caption, and the paragraphs before and after."""
    above, below = [], []
    for x in page.blocks or []:
        if not x.bbox or not (x.text or "").strip():
            continue
        middle = x.bbox.y + x.bbox.height / 2
        if middle < box[1]:
            above.append((box[1] - middle, x.text))
        elif middle > box[3]:
            below.append((middle - box[3], x.text))
    above.sort(key=lambda x: x[0])
    below.sort(key=lambda x: x[0])
    caption = next((t for far, t in [*below[:2], *above[:2]] if far < 120 and CAPTION.match(t)), "")
    if not caption:  # its paragraph can start with something else, such as the numbers of an axis
        lines = [
            (x.y - box[3] if x.y > box[3] - 9 else box[1] - x.y, x) for x in page.text_items if CAPTION.match(x.text)
        ]
        far, first = min(lines, key=lambda x: x[0], default=(999, None))
        if first and far < 120:
            row = [x for x in page.text_items if abs(x.y - first.y) < 3 and x.x >= first.x]
            caption = " ".join(x.text for x in sorted(row, key=lambda x: x.x))
    texts = [t for _, t in [*reversed(above[:2]), *below[:3]] if t != caption]
    return caption, texts


# --- PNG -----------------------------------------------------------------


def cropped(png: bytes, box: list[int]) -> bytes:
    """Part of a PNG with 8 bits per colour, as the renderer writes them. This saves an image library."""
    at, packed = 8, b""
    while at < len(png):
        (size,), kind = struct.unpack(">I", png[at : at + 4]), png[at + 4 : at + 8]
        if kind == b"IHDR":
            width, height, depth, colour, *_ = struct.unpack(">IIBBBBB", png[at + 8 : at + 21])
        elif kind == b"IDAT":
            packed += png[at + 8 : at + 8 + size]
        at += size + 12
    step = {0: 1, 2: 3, 4: 2, 6: 4}[colour]
    if depth != 8:
        raise ValueError("unexpected kind of PNG")
    a, b, c, d = max(box[0], 0), max(box[1], 0), min(box[2], width), min(box[3], height)
    row, above, rows = width * step, bytearray(width * step), []
    unpacker = zlib.decompressobj()
    raw = unpacker.decompress(packed, d * (row + 1))
    for y in range(d):
        start = y * (row + 1)
        above = unfiltered(raw[start], bytearray(raw[start + 1 : start + 1 + row]), above, step)
        if y >= b:
            rows.append(b"\0" + above[a * step : c * step])

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", c - a, d - b, 8, colour, 0, 0, 0)
    return png[:8] + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b"")


def unfiltered(kind: int, line: bytearray, above: bytearray, step: int) -> bytearray:
    if kind == 4 and not any(line) and not above.translate(None, above[:1]):
        return above  # the same colour as the row above, as most of a page is
    if kind == 1:
        for i in range(step, len(line)):
            line[i] = (line[i] + line[i - step]) & 255
    elif kind == 2:
        # All bytes at once, as two large numbers: the highest bit of each is added apart, so that nothing carries over.
        low = int.from_bytes(b"\x7f" * len(line))
        a, b = int.from_bytes(line), int.from_bytes(above)
        line = bytearray((((a & low) + (b & low)) ^ ((a ^ b) & ~low)).to_bytes(len(line)))
    elif kind == 3:
        for i in range(len(line)):
            left = line[i - step] if i >= step else 0
            line[i] = (line[i] + (left + above[i]) // 2) & 255
    elif kind == 4:
        for first in range(step):  # each colour by itself
            left = corner = 0
            for i in range(first, len(line), step):
                up = above[i]
                if up == corner:
                    near = left
                elif left == corner:
                    near = up
                else:
                    p, q, r = abs(up - corner), abs(left - corner), abs(left + up - 2 * corner)
                    near = left if p <= q and p <= r else up if q <= r else corner
                line[i] = left = (line[i] + near) & 255
                corner = up
    return line


# --- Office --------------------------------------------------------------


def crop(picture) -> list | None:
    """The part of an image that is shown, if it is not all of it."""
    cut = picture.find(f".//{A}srcRect")
    if cut is None:
        return None
    a, b, c, d = (max(int(re.sub(r"\D.*", "", cut.get(k, "0")) or 0), 0) / 100_000 for k in "ltrb")
    return [a, b, 1 - c, 1 - d] if a + b + c + d > 0.02 and a + c < 1 and b + d < 1 else None


def crops(body: bytes) -> dict[str, list]:
    """What is shown of the images in a Word file, by name, in the order of the text."""
    from archive import read

    out: dict[str, list] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            links = ET.fromstring(read(z, z.getinfo("word/_rels/document.xml.rels")))
            targets = {x.get("Id"): x.get("Target", "").rsplit("/", 1)[-1] for x in links}
            for fill in ET.fromstring(read(z, z.getinfo("word/document.xml"))).iter():
                if fill.tag.endswith("}blipFill") and (blip := fill.find(f"{A}blip")) is not None:
                    out.setdefault(targets.get(blip.get(f"{R}embed"), ""), []).append(crop(fill))
    except (KeyError, ValueError, ET.ParseError, zipfile.BadZipFile):
        return {}
    return out


def unclear(part: int, lines: int, where: str) -> dict:
    many = lines > 1
    why = f"it is not clear what {'they connect' if many else 'it connects'}"
    return found(part, f"{lines} line{'s' * many} {where}", b"", why_not=why)


def smart_art(part: int, count: int) -> list[dict]:
    """Its texts are read elsewhere, if the file has them where they can be found, but not how they belong together."""
    name = f"{count} SmartArt diagram{'s' * (count > 1)}"
    return [found(part, name, b"", why_not="of SmartArt, at most the texts are compared")] if count else []


def old_drawings(body: bytes) -> list[dict]:
    """SmartArt, and drawings as Word 2007 stores them. Where they are in the text is not known here."""
    from archive import read
    from diagrams import live

    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            data = read(z, z.getinfo("word/document.xml"))
        if b"relIds" not in data and b"urn:schemas-microsoft-com:vml" not in data:
            return []
        parts = list(live(ET.fromstring(data)))
    except (KeyError, ValueError, ET.ParseError, zipfile.BadZipFile):
        return []
    lines = sum(x.tag == f"{VML}line" or x.get(f"{VML_OFFICE}connectortype") is not None for x in parts)
    out = smart_art(0, sum(x.tag == f"{DGM}relIds" for x in parts))
    if lines:
        why = "drawings in the format of Word 2007 cannot be read; saving the file with a newer Word converts them"
        out.append(found(0, f"old drawings with {lines} line{'s' * (lines > 1)}", b"", why_not=why))
    return out


def word(document, shown: dict[str, list], drawn=()) -> list[dict]:
    """The images and diagrams of a Word text, with the paragraphs around them. In the document, the diagrams `drawn`
    are marks with their number."""
    from archive import MARK

    mark = re.compile(f"{MARK}([0-9]{{1,6}});")
    out, texts, section, diagrams = [], [], 0, []

    def plain(content):
        return "".join((x.text or "") + plain(x.content or []) for x in content)

    def images(content):
        for x in content:
            if x.kind == "image" and x.source and x.source.kind == "asset":
                yield x
            yield from images(x.content or [])

    def look(blocks, top=False):
        nonlocal section
        for block in blocks:
            content = block.content or []
            said = plain(content)
            here = [drawn[int(n)] for n in mark.findall(said) if int(n) < len(drawn)]
            said = mark.sub("", said).strip()
            if block.kind == "heading" and top and said:
                section += 1
            diagrams.extend((section, x, len(texts) + bool(said)) for x in here)
            for x in images(content):
                out.append((section, document.assets[x.source.asset_id], x.alt, len(texts)))
            if said:
                texts.append(said)
            look(block.blocks or [])
            for item in block.list.items if block.list else []:
                look(item.blocks)
            for row in block.table.grid if block.table else []:
                for slot in row:
                    look(slot.cell.blocks if slot.cell else [])

    look(document.blocks, top=True)
    names = [asset.origin_part.rsplit("/", 1)[-1] for _, asset, _, _ in out]
    # Only their order tells which use of an image is which, so the number has to agree.
    shown = {name: list(x) for name, x in shown.items() if len(x) == names.count(name)}

    def near(at):
        before, after = texts[max(at - 2, 0) : at], texts[at : at + 3]
        caption = next((x for x in [*after[:1], *before[-1:]] if CAPTION.match(x)), "")
        return caption, [x for x in before + after if x != caption]

    pictures = []
    for part, asset, alt, at in out:
        caption, around = near(at)
        name = asset.origin_part.rsplit("/", 1)[-1]
        visible = shown[name].pop(0) if shown.get(name) else None
        pictures.append(found(part, name, asset.data, None, caption, around, alt, visible=visible))
    for n, (part, x, at) in enumerate(diagrams, 1):
        caption, around = near(at)
        if x.statements:
            pictures.append(found(part, f"diagram {n}", b"", None, caption, around, x.alt, statements=x.statements))
        if x.unclear:
            pictures.append(unclear(part, x.unclear, f"of diagram {n}"))
    return pictures


A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
DGM = "{http://schemas.openxmlformats.org/drawingml/2006/diagram}"
VML = "{urn:schemas-microsoft-com:vml}"
VML_OFFICE = "{urn:schemas-microsoft-com:office:office}"


def slides(body: bytes, names: list[str]) -> list[dict]:
    """The pictures on the slides, with their position and the other texts of the slide."""
    import slideshapes
    from archive import read

    out = []
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        parts = set(z.namelist())
        show = ET.fromstring(read(z, z.getinfo("ppt/presentation.xml")))
        size = show.find(f"{P}sldSz")
        wide, high = (int(size.get("cx")), int(size.get("cy"))) if size is not None else (12192000, 6858000)
        for n, name in enumerate(names, 1):
            folder, file = posixpath.split(name)
            links = f"{folder}/_rels/{file}.rels"
            if name not in parts or links not in parts:
                continue
            targets = {x.get("Id"): x.get("Target", "") for x in ET.fromstring(read(z, z.getinfo(links)))}
            slide = ET.fromstring(read(z, z.getinfo(name)))
            texts = ["".join(t.text or "" for t in p.iter(f"{A}t")) for p in slide.iter(f"{A}p")]
            texts = [x for x in texts if x.strip()]
            # Moved and resized in a group, a position means nothing on the slide.
            free = {id(x) for x in slide.iterfind(f"{P}cSld/{P}spTree/{P}pic")}
            captions = []
            for shape in slide.iterfind(f"{P}cSld/{P}spTree/{P}sp"):
                said = "".join(t.text or "" for t in shape.iter(f"{A}t"))
                if CAPTION.match(said):
                    captions.append((placed(shape, wide, high), said))
            here = []
            for pic in slide.iter(f"{P}pic"):
                blip = pic.find(f"{P}blipFill/{A}blip")
                target = targets.get(blip.get(f"{R}embed")) if blip is not None else None
                path = posixpath.normpath(posixpath.join(folder, target)).lstrip("/") if target else ""
                if path not in parts:
                    continue
                about = pic.find(f"{P}nvPicPr/{P}cNvPr")
                alt = about.get("descr", "") if about is not None else ""
                data = z.read(path) if z.getinfo(path).file_size < 32 << 20 else b""
                here.append((placed(pic, wide, high) if id(pic) in free else None, path, data, alt, crop(pic)))
            names_of: dict[int, str] = {}
            for at, said in captions:  # each belongs to the nearest picture
                if here:
                    names_of.setdefault(min(range(len(here)), key=lambda i, at=at: distance(here[i][0], at)), said)
            around = [x for x in texts if not CAPTION.match(x)][:12]
            for i, (box, path, data, alt, visible) in enumerate(here):
                name = path.rsplit("/", 1)[-1]
                out.append(found(n, name, data, box, names_of.get(i, ""), around, alt, visible=visible))
            out += smart_art(n, sum(1 for _ in slide.iter(f"{DGM}relIds")))
            try:
                diagram = slideshapes.connected(slide)
            except (ValueError, OverflowError):
                why = "its places in the file cannot be read"
                out.append(found(n, f"diagram on slide {n}", b"", why_not=why))
                continue
            if diagram.statements:
                caption = "" if here or not captions else captions[0][1]
                out.append(found(n, f"diagram on slide {n}", b"", None, caption, statements=diagram.statements))
            if diagram.unclear:
                out.append(unclear(n, diagram.unclear, f"on slide {n}"))
    return out


def placed(shape, wide: int, high: int) -> tuple | None:
    """Left, top, right and bottom as parts of the slide. None if it takes its place from the layout."""
    off, ext = shape.find(f"{P}spPr/{A}xfrm/{A}off"), shape.find(f"{P}spPr/{A}xfrm/{A}ext")
    if off is None or ext is None:
        return None
    x, y = int(off.get("x")), int(off.get("y"))
    return x / wide, y / high, (x + int(ext.get("cx"))) / wide, (y + int(ext.get("cy"))) / high


def distance(a: tuple | None, b: tuple | None) -> float:
    if not a or not b:
        return 1
    return max(a[0] - b[2], b[0] - a[2], 0) + max(a[1] - b[3], b[1] - a[3], 0)
