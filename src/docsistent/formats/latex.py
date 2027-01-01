"""LaTeX. The source is shown as it is written, without what LaTeX skips: comments and switched-off parts."""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from itertools import accumulate

from .base import Content, Format, decode, split_lines

_CODE = r"(?:[a-zA-Z]*[vV]erbatim|lstlisting|minted|alltt|filecontents|[a-zA-Z]*code)\*?"
_ARG = r"\s*\{((?:[^{}\\]|\\.|\{(?:[^{}\\]|\\.|\{(?:[^{}\\]|\\.)*\})*\})*)\}"
_OPTION = r"(?:\s*\[[^\]]*\])?"

# In order of appearance, so that a % in code or in an address is not taken for a comment, nor \\% for \%.
_TOKEN = re.compile(
    rf"""
      (?P<code>  \\begin\s*\{{(?P<env>{_CODE})\}} .*? (?:\\end\s*\{{(?P=env)\}} | \Z)
               | \\(?:verb\*?|lstinline{_OPTION}|mintinline{_OPTION}\s*\{{[^{{}}]*\}})
                 (?P<bar>[^a-zA-Z\s*{{\\])[^\n]*?(?P=bar)
               | \\(?:lstinline{_OPTION}|mintinline{_OPTION}\s*\{{[^{{}}]*\}}) \{{[^{{}}]*\}}
      )
    | (?P<drop>  \\begin\s*\{{comment\}} .*? \\end\s*\{{comment\}}
               | \\iffalse(?![a-zA-Z@]) .*? \\(?:fi|else)(?![a-zA-Z@])
               | %(?!(?<=\|%)\|)[^\n]*    # manuals about LaTeX write |%|
      )
    | \\(?:url|nolinkurl|path|href)\s*\{{[^{{}}\n]*\}}
    | \\[a-zA-Z@]+
    | \\.
    """,
    re.VERBOSE | re.DOTALL,
)
_LEVELS = {
    "part": 1,
    "chapter": 2,
    "section": 3,
    "subsection": 4,
    "subsubsection": 5,
    "frametitle": 6,
    "paragraph": 6,
    "subparagraph": 7,
}
_HEADING = re.compile(
    rf"\\(?P<name>{'|'.join(_LEVELS)})\*?{_OPTION}{_ARG}|\\begin\s*\{{frame\}}(?:\s*[<\[][^>\]\n]*[>\]])*{_ARG}"
)
_IMAGE = re.compile(rf"\\(?:includegraphics|includesvg|includepdf)\*?(?:{_OPTION}){{1,2}}\s*\{{([^{{}}]+)\}}")
_INCLUDE = re.compile(
    r"\\(?P<name>input|include|subfile|subfileinclude)\s*\{(?P<file>[^{}]+)\}"
    r"|\\input\s+(?P<bare>[^\s{}\\]+)"
    r"|\\(?:sub)?(?:import|inputfrom|includefrom)\*?\s*\{(?P<folder>[^{}]*)\}\s*\{(?P<inner>[^{}]+)\}"
)
_URL = re.compile(r"\\(?:href\s*\{([^{}\n]+)\}|(?:url|nolinkurl)\s*\{(https?:[^{}\n]+)\})")
_REFERENCE = re.compile(
    r"\\(?:ref|eqref|pageref|autoref|nameref|vref|vpageref|fullref|labelcref|[cC]ref|[cC]pageref|subref|[cC]refrange\s*\{[^{}]*\}"
    rf")\*?{_OPTION}\s*\{{([^{{}}]+)\}}|\\hyperref\s*\[([^\]]+)\]"
)

_MARKS = dict(
    zip("`'^\"~=.cHkruv", "\u0300\u0301\u0302\u0308\u0303\u0304\u0307\u0327\u030b\u0328\u030a\u0306\u030c", strict=True)
)
_ACCENT = re.compile(  # \'e, \'{e}, \"{\i}, \c{c}, \c c
    r"""(?<!\\)\\(?:(?P<a>[`'^"~=.])\s*|(?P<b>[cHkruv])(?:\s+|(?=\{)))\{?(?:\\(?=[ij](?![a-zA-Z])))?(?P<letter>[a-zA-Z])\}?"""
)


class Latex(Format):
    suffixes = (".tex", ".ltx")
    media_types = ("application/x-tex", "application/x-latex")
    checks_links = True
    counts_from_main_file = True

    def read(self, body, charset=None):
        text = "\n".join(split_lines(decode(body, charset)))
        return Content(split_lines(_TOKEN.sub(_active, text) + "\n"), self)

    def headings(self, lines):
        prose = _Prose(lines)
        return [
            (prose.line(m), _LEVELS.get(m["name"], _LEVELS["frametitle"]), self._title(m[2] or m[3] or ""))
            for m in _HEADING.finditer(prose.text)
        ]

    def _title(self, text: str) -> str:
        text = self.plain(re.sub(r"\\(?:label|footnote|index)\s*\{[^{}]*\}", "", text))
        return re.sub(r"\s+", " ", text).strip()

    def images(self, lines):
        prose = _Prose(lines)
        for m in _IMAGE.finditer(prose.text):
            yield prose.line(m), m[1].strip()

    def shared_folders(self, lines):
        found = re.findall(r"\\graphicspath\s*\{((?:\s*\{[^{}]*\})+)\s*\}", _Prose(lines).text)
        return [x.strip() for folders in found for x in re.findall(r"\{([^{}]*)\}", folders)]

    def links(self, lines):
        """Besides "link" there are "input", another source file, and "label"."""
        prose = _Prose(lines)
        found = [
            (prose.line(m), "link", re.sub(r"\\([%#&_~])", r"\1", (m[1] or m[2]).strip()))
            for m in _URL.finditer(prose.text)
        ]
        # The others can be files of the LaTeX installation, such as glyphtounicode.
        found += [
            (prose.line(m), "input", _included(m))
            for m in _INCLUDE.finditer(prose.text)
            if m["name"] not in ("input", None) or "/" in _included(m)
        ]
        for m in _REFERENCE.finditer(prose.text):
            found += [(prose.line(m), "label", x.strip()) for x in (m[1] or m[2]).split(",") if x.strip()]
        # \name and #1 depend on macros
        return sorted(x for x in dict.fromkeys(found) if not re.search(r"[\\#]", x[2]) or x[1] == "link")

    def includes(self, lines):
        found = (_included(m) for m in _INCLUDE.finditer(_Prose(lines).text))
        return [x for x in dict.fromkeys(found) if not re.search(r"[\\#]", x)]

    def plain(self, text):
        text = _ACCENT.sub(lambda m: unicodedata.normalize("NFC", m["letter"] + _MARKS[m["a"] or m["b"]]), text)
        text = re.sub(r"\\item\s*\[([^\]]*)\]", r"\1", text)
        text = re.sub(r"\\([%&#_$])", r"\1", re.sub(r"(?<!\\)\\[,:; ]", " ", text))
        text = re.sub(r"\\[a-zA-Z@]+\*?(?:\[[^\]]*\])?|\\\\|[{}$]", "", text)
        text = text.replace("~", " ").replace("``", '"').replace("''", '"')
        return super().plain(re.sub("-{2,3}", "-", text))


def _active(m: re.Match) -> str:
    """What remains of a token. The number of lines stays the same."""
    return "\n" * m[0].count("\n") if m["drop"] else m[0]


def _blank_code(m: re.Match) -> str:
    return re.sub(r"[^\n]", " ", m[0]) if m["code"] else m[0]


def _included(m: re.Match) -> str:
    file = (m["file"] or m["bare"] or m["inner"]).strip().strip('"')
    folder = (m["folder"] or "").strip()
    return f"{folder.rstrip('/')}/{file}" if folder else file


class _Prose:
    """The text without code, and the line of a match in it. Commands can span several lines."""

    def __init__(self, lines: list[str]):
        self.text = _TOKEN.sub(_blank_code, "\n".join(lines))
        self.starts = [0, *accumulate(len(x) + 1 for x in lines)]

    def line(self, m: re.Match) -> int:
        return bisect_right(self.starts, m.start())


def undefined_labels(sources: list[str]) -> set[str]:
    """The labels that the files of one document refer to although none of them defines it."""
    used, defined, patterns = set(), set(), []
    for text in sources:
        used |= {x.strip() for m in _REFERENCE.finditer(text) for x in (m[1] or m[2]).split(",")}
        rest = _REFERENCE.sub("", text)
        # Environments and macros can define labels in their own ways, so any other mention counts.
        defined |= {x.strip() for x in re.findall(r"\{([^{}]*)\}", rest)}
        defined |= {x.strip() for x in re.findall(r"label\s*=\s*\{?([^,\]}]+)", rest)}
        for x in re.findall(r"\\label\s*\{([^{}]*[\\#][^{}]*)\}", rest):  # as \label{sec:#1} in a macro
            fixed = re.split(r"#+\d|\\[a-zA-Z@]+\s*", x)
            if any(fixed):
                patterns.append(".*".join(map(re.escape, fixed)))
    defined.add("LastPage")  # from the package of this name
    return {x for x in used - defined if not any(re.fullmatch(p, x) for p in patterns)}


LATEX = Latex()
