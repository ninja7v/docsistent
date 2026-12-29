"""Reads a PDF from standard input and writes its pages as JSON. Run by pdf.py as a program of its own."""

import json
import sys

from liteparse import LiteParse, ParseError


def main() -> None:
    parser = LiteParse(
        output_format="markdown",
        ocr_enabled=False,
        image_mode="placeholder",
        keep_headers_footers=True,  # it takes similar sentences on two pages for a header and leaves out both
        include_complexity=True,
        max_pages=1_000_000,  # it stops after 1000 by default
        quiet=True,
    )
    try:
        pages = [
            {
                "number": page.page_num,
                "markdown": page.markdown,
                "text": " ".join(item.text for item in page.text_items),
                "scanned": "scanned" in page.complexity.reasons,
            }
            for page in parser.parse(sys.stdin.buffer.read()).pages
        ]
        answer = {"pages": pages}
    except ParseError as e:
        answer = {"error": str(e)}
    sys.stdout.buffer.write(json.dumps(answer).encode())


if __name__ == "__main__":
    main()
