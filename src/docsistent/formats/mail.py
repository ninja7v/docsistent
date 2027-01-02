"""Mails. They have no places that everybody sees alike, so the quotes have to tell where something is. Attachments
become documents of their own, see load.py."""

from __future__ import annotations

import base64
import posixpath
import re
from urllib.parse import unquote

from .base import Attachment, Content, Format, split_lines
from .html import convert as web_page
from .isolated import convert
from .markdown import MARKDOWN, PLAIN

SIGNATURES = ("application/pkcs7-signature", "application/x-pkcs7-signature", "application/pgp-signature")


class Mail(Format):
    suffixes = (".eml", ".msg")
    media_types = ("message/rfc822", "application/vnd.ms-outlook", "multipart/signed")
    converted = True

    def read(self, body, charset=None):
        return content(convert("mail", body))


def content(mail: dict) -> Content:
    """From what worker/mail.py makes of it."""
    attachments, pictures, shown = [], [], {}
    for n, x in enumerate(mail["attachments"], 1):
        if x["media"] in SIGNATURES:
            continue
        name = _name(x["name"]) or f"attachment-{n}"
        if x["media"].startswith("image/") or re.search(r"\.(png|jpe?g|gif|webp|bmp|tiff?|heic|svg)$", name, re.I):
            target = re.sub(r"[^\w.-]", "_", name)
            pictures.append({"part": 0, "name": name, "data": x["data"]})
            shown[x["id"] or f" {n}"] = target
        else:
            inner = content(x["mail"]) if x["mail"] else None
            attachments.append(Attachment(name, x["media"], base64.b64decode(x["data"]), inner))
    lines = [f"{k}: {v}" for k, v in mail["headers"]]
    if attachments:
        lines.append(f"Attachments: {'; '.join(x.name for x in attachments)}")
    used = set()

    def named(m):
        about = unquote(m[1])
        used.add(about)
        return shown.get(about, m[0])

    for kind, text in mail["body"]:
        if kind == "html":
            page = web_page(re.sub(r"""\bcid:([^"'\s>)]+)""", named, text), whole=True).lines
        else:
            page = split_lines(text)
        lines += ["", *(x.rstrip() for x in page)]
    for about, target in shown.items():
        if about not in used:
            lines += ["", f"![]({target})"]
    lines = [re.sub("[\ud800-\udfff]", "\ufffd", x) for x in lines]  # half of a character, which cannot be sent
    markup = PLAIN if all(kind == "text" for kind, _ in mail["body"]) else MARKDOWN
    found = Content(lines, markup, linemap=[0] * len(lines), unit="section")
    found.attachments, found.pictures = attachments, pictures
    return found


def _name(given: str) -> str:
    """Without folders, which the sender could choose, and signs that turn the text around and so hide the ending."""
    return re.sub(
        r"[\x00-\x1f\x7f<>|\"\u200e\u200f\u202a-\u202e\u2066-\u2069]+",
        " ",
        posixpath.basename(given.replace("\\", "/")),
    ).strip(" .")


MAIL = Mail()
