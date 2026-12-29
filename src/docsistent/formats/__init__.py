"""The file formats that can be read: one module for each, see base.Format."""

from __future__ import annotations

from pathlib import PurePath

from .asciidoc import ASCIIDOC
from .base import Content, Format
from .html import HTML
from .latex import LATEX, undefined_labels
from .markdown import MARKDOWN, PLAIN
from .rst import RST

FORMATS = (MARKDOWN, PLAIN, RST, ASCIIDOC, LATEX, HTML)
_BY_SUFFIX = {suffix: f for f in FORMATS for suffix in f.suffixes}
SUFFIXES = frozenset(_BY_SUFFIX)


def format_of(name: str) -> Format:
    """By the file name; plain text if that says nothing."""
    return _BY_SUFFIX.get(PurePath(name).suffix.lower(), PLAIN)


def markup_of(name: str) -> Format:
    """The same for text that is not going to be converted."""
    return PLAIN if format_of(name) is HTML else format_of(name)


__all__ = ["FORMATS", "HTML", "LATEX", "SUFFIXES", "Content", "Format", "format_of", "markup_of", "undefined_labels"]
