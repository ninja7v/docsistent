"""AsciiDoc."""

from __future__ import annotations

import re

from .base import Format, prefixed_headings, unfenced


class AsciiDoc(Format):
    suffixes = (".adoc",)
    checks_links = True
    picture_folders = ("images", "assets/images")  # of Antora

    def _prose(self, lines):
        return unfenced(lines, r"(-{4,}|\.{4,}|\+{4,}|`{3,})(.*)")

    def headings(self, lines):
        return prefixed_headings(self._prose(lines), "=#")

    def images(self, lines):
        folder = ""
        for i, line in self._prose(lines):
            if m := re.match(r":(?:imagesdir:\s*(.*)|!imagesdir:|imagesdir!:)", line):
                folder = (m[1] or "").strip().rstrip("/")
            for x in re.findall(r"\bimage::?([^\s:\[]+(?::[^\s\[]+)?)\[", line):
                x = x.replace("{imagesdir}", folder or ".")
                fixed = re.match(r"[{/]|\w+:", x) or not folder or (folder != "." and x.startswith(f"{folder}/"))
                yield i + 1, x if fixed else f"{folder}/{x}"

    def links(self, lines):
        """Besides "link" there is "xref", which follows the rules of Antora."""
        for i, line in self._prose(lines):
            if line.startswith("//"):
                continue
            line = re.sub(r"`[^`]*`", "", line)
            found = [("link", x) for x in re.findall(r"\blink:([^\s\[\]]+)\[", line)]
            found += [("link", x) for x in re.findall(r"(?<![:\w])(https?://[^\s\[\]<>]+)\[", line)]
            found += [("xref", x) for x in re.findall(r"\bxref:([^\s\[\]]+)\[", line)]
            found += [("xref", x.strip()) for x in re.findall(r"<<([^<>,]+)(?:,[^<>]*)?>>", line)]
            yield from ((i + 1, kind, x) for kind, x in dict.fromkeys(found) if "{" not in x)


ASCIIDOC = AsciiDoc()
