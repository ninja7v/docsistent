"""reStructuredText."""

from __future__ import annotations

import re

from .base import Format, underlined_headings

_CODE = r"\s*\.\. (?:code|code-block|sourcecode|parsed-literal|literalinclude|highlight|raw|math|prompt|doctest)::"


class ReStructuredText(Format):
    suffixes = (".rst",)
    checks_links = True

    def headings(self, lines):
        return underlined_headings(lines, enumerate(lines), r"([=\-~^\"*+#`:.'_])\1+\s*")

    def images(self, lines):
        for i, line in enumerate(lines, 1):
            for x in re.findall(r"^\s*\.\. (?:\|[^|]+\| )?(?:image|figure)::\s*(\S+)", line):
                yield i, x

    def links(self, lines):
        """Besides "link" there is "doc", a page named by a Sphinx role."""
        literal = None  # indentation of what introduced a literal block
        for i, line in enumerate(lines, 1):
            indent = len(line) - len(line.lstrip())
            if literal is not None:
                if not line.strip() or indent > literal:
                    continue
                literal = None
            directive = re.match(r"\s*\.\. ", line)
            if re.match(_CODE, line) or (not directive and line.rstrip().endswith("::")):
                literal = indent
            if "`" not in line and not directive:
                continue
            line = re.sub(r"``.*?``", "", line)
            found = [("doc", a or b) for a, b in re.findall(r":doc:`(?:[^`<]*<([^`<>]+)>|([^`<>]+))`", line)]
            found += [("link", x) for x in re.findall(r":download:`(?:[^`<]*<)?([^`<>\s]+)>?`", line)]
            found += [("link", x) for x in re.findall(r"<([^<>`\s]+)>`__?(?!\w)", line)]
            found += [("link", x) for x in re.findall(r"^\s*\.\. _(?:`[^`]+`|(?:[^:`\\]|\\.)+):\s+(\S+)\s*$", line)]
            for kind, x in dict.fromkeys(found):
                if not x.endswith("_") and "|" not in x:  # name_ refers to another target
                    yield i, kind, x


RST = ReStructuredText()
