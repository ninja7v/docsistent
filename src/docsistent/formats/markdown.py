"""Markdown, and plain text, which often looks like it."""

from __future__ import annotations

import re

from .base import Format, prefixed_headings, underlined_headings, unfenced


class Markdown(Format):
    suffixes = (".md", ".mdx", ".markdown")
    checks_links = True

    def _prose(self, lines):
        """(index, line) outside code blocks and front matter."""
        first = 0
        if lines and lines[0].rstrip() == "---":
            first = next((i + 1 for i, x in enumerate(lines[1:], 1) if x.rstrip() in ("---", "...")), 0)
        return unfenced(lines, r"\s*(`{3,}|~{3,})(.*)", first)

    def _underlined(self, lines):
        out = []
        for i, line in self._prose(lines):
            if not i or not line.startswith(("=", "-")) or not re.fullmatch(r"(=+|--+)\s*", line):
                continue
            title, above = lines[i - 1].strip(), lines[i - 2].strip() if i > 1 else ""
            if title and not above and not re.match(r"[|\-*>]|#{1,6}\s|`{3}|~{3}", title):
                out.append((i, 1 if line[0] == "=" else 2, title))
        return out

    def headings(self, lines):
        found = prefixed_headings(self._prose(lines), "#") + self._underlined(lines)
        return sorted(found, key=lambda h: h[0])

    def images(self, lines):
        named = {}
        for _, line in self._prose(lines):
            if m := re.match(r" {0,3}\[([^\]]+)\]:\s*(?:<([^>]+)>|(\S+))", line):
                named.setdefault(m[1].strip().lower(), m[2] or m[3])
        for i, line in self._prose(lines):
            if "[" not in line and "<" not in line:
                continue
            line = re.sub(r"`[^`]*`", "", line)
            address = r"\(\s*(?:<([^>]+)>|((?:[^()\s]|\([^()\s]*\))+))|\[([^\]]*)\]"
            hits = []
            for text, a, b, name in re.findall(rf"!\[((?:[^\[\]]|\[[^\]]*\])*)\](?:{address})", line):
                name = (name or text).strip()
                hits.append(a or b or named.get(name.lower(), name))
            tail = " ".join([line, *lines[i + 1 : i + 8]])  # a tag can span several lines
            for m in re.finditer(r"<img\b[^>]*", tail, re.IGNORECASE):
                src = re.search(r"""\ssrc=["'{]*([^"'\s>}]+)""", m[0])
                if m.start() < len(line) and src and not re.search(r"""\salt=(""|'')""", m[0]):
                    hits.append(src[1])
            yield from ((i + 1, x) for x in hits)

    def links(self, lines):
        for i, line in self._prose(lines):
            if "[" not in line and "<" not in line:
                continue
            line = re.sub(r"`[^`]*`", "", line)
            found = re.findall(r"(?<!!)\[[^\]]*\]\(<?((?:[^()\s>]|\([^()\s]*\))+)", line)
            found += re.findall(r"""^ {0,3}\[(?!\^)[^\]]+\]:\s*<?([^\s>]+)>?\s*(?:["'(].*)?$""", line)
            found += re.findall(r"<(https?://[^\s<>]+)>", line)
            yield from ((i + 1, "link", x) for x in dict.fromkeys(found))

    def anchors(self, lines):
        out: set[str] = set()
        for _, _, title in self.headings(lines):
            explicit = re.search(r"\{:?[^{}]*#([\w\-.:]+)[^{}]*\}\s*$", title)
            if explicit:
                out.add(explicit[1].lower())
                title = title[: explicit.start()]
            base = s = _slug(title)
            n = 0
            while s in out:
                n += 1
                s = f"{base}-{n}"
                out.add(f"{base}_{n}")  # MkDocs style
            out.add(s)
        return out | {m.lower() for m in re.findall(r"""(?:id|name)=["']([^"']+)["']""", "\n".join(lines))}

    def plain(self, text):
        return super().plain(text.replace("~~", ""))


class PlainText(Markdown):
    suffixes = (".txt",)
    checks_links = False

    def _underlined(self, lines):
        return underlined_headings(lines, self._prose(lines), r"([=\-~^\"*+])\1{2,}\s*")


def _slug(title: str) -> str:
    title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title)
    title = re.sub(r"<[^>]+>|[`*]", "", title).strip().lower()
    return re.sub(r"[^\w\- ]", "", title).replace(" ", "-")


MARKDOWN = Markdown()
PLAIN = PlainText()
