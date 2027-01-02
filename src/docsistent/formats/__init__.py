"""The file formats that can be read: one module for each, see base.Format."""

from __future__ import annotations

from pathlib import PurePath

from .asciidoc import ASCIIDOC
from .base import Attachment, Content, Format, Heading
from .html import HTML
from .latex import LATEX, undefined_labels
from .mail import MAIL
from .markdown import MARKDOWN, PLAIN
from .office import DOCX, ODP, ODT, PPTX
from .pdf import PDF
from .rst import RST
from .spreadsheet import CSV, EXCEL, ODS, TSV

FORMATS = (MARKDOWN, PLAIN, RST, ASCIIDOC, LATEX, HTML, PDF, DOCX, ODT, PPTX, ODP, EXCEL, ODS, CSV, TSV, MAIL)
_BY_SUFFIX = {suffix: f for f in FORMATS for suffix in f.suffixes}
SUFFIXES = frozenset(_BY_SUFFIX)


def format_of(name: str) -> Format:
    """By the file name; plain text if that says nothing."""
    return _BY_SUFFIX.get(PurePath(name).suffix.lower(), PLAIN)


def markup_of(name: str) -> Format:
    """The same for text that is shown as it is."""
    return PLAIN if format_of(name).converted else format_of(name)


def format_of_response(media_type: str, name: str) -> Format | None:
    """The format of something from the web, or None if it is not a document."""
    for f in FORMATS:
        if media_type in f.media_types:
            return f
    if format_of(name) in (CSV, TSV, MAIL) and media_type in ("text/plain", "application/vnd.ms-excel"):  # also common
        return format_of(name)
    if media_type.startswith("text/") or media_type == "application/json":
        return markup_of(name)
    if media_type == "application/octet-stream" and format_of(name).converted:  # as code hosts send any file
        return format_of(name)
    return None


__all__ = [
    "FORMATS",
    "HTML",
    "LATEX",
    "MAIL",
    "SUFFIXES",
    "Attachment",
    "Content",
    "Format",
    "Heading",
    "format_of",
    "format_of_response",
    "markup_of",
    "undefined_labels",
]
