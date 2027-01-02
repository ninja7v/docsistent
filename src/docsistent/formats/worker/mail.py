"""Mails as files (.eml), and as Outlook saves them (.msg). Both become

headers: pairs of name and text
body: pairs of "html", "text" or "markdown" and the text
attachments: name, media (type), id (that the body shows it with), and data, or mail for a mail like this one
"""

import base64
import email
import re
import struct
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from email.header import decode_header
from email.message import Message
from email.policy import Compat32
from html import unescape

HEADERS = ("Subject", "From", "Sender", "To", "Cc", "Bcc", "Reply-To", "Date")
OLE = b"\xd0\xcf\x11\xe0"
DEEPEST = 20  # mails in mails


class AsWritten(Compat32):
    """Without replacing letters that should have been encoded, see `header`."""

    def header_fetch_parse(self, name, value):
        return value


def read(body: bytes) -> dict:
    if body.startswith(OLE):
        return outlook(body)
    message = email.message_from_bytes(body.removeprefix(b"\xef\xbb\xbf").lstrip(), policy=AsWritten())
    if not any(message.get(x) for x in (*HEADERS, "Received", "Message-ID", "MIME-Version", "Content-Type")):
        raise ValueError("not a mail")
    return internet(message)


def text_of(data: bytes, *charsets: str | None) -> str:
    """With the first that fits. Mails often name a wrong one, or none."""
    for x in (*charsets, "utf-8"):
        try:
            return data.decode(x or "ascii")
        except (UnicodeError, LookupError):
            pass
    return data.decode("cp1252", "replace")


def web_page(data: bytes, charset: str | None) -> str:
    told = re.search(rb"""<meta[^>]+charset=["']?([\w\-]+)""", data[:4096], re.I)
    return text_of(data, charset, told[1].decode() if told else None)


def says_something(page: str) -> bool:
    text = re.sub(r"(?is)<(style|script|head)\b.*?</\1\s*>|<!--.*?-->|<[^>]*>", " ", page)
    return bool(re.search(r"\w", unescape(text)))


# --- .eml ----------------------------------------------------------------


def internet(message: Message, depth: int = 0) -> dict:
    body, attachments = _parts(message, depth)
    headers = [(x, header(v)) for x in HEADERS for v in message.get_all(x, ())]
    return {"headers": [x for x in headers if x[1]], "body": body, "attachments": attachments}


def header(value) -> str:
    raw = text_of(str(value).encode("utf-8", "surrogateescape"))
    with suppress(ValueError, LookupError):  # damaged, so it stays as it is
        raw = "".join(x if isinstance(x, str) else text_of(x, c) for x, c in decode_header(raw))
    return " ".join(raw.split())


def _parts(part: Message, depth: int) -> tuple[list, list]:
    """The body and the attachments."""
    kind = part.get_content_type()
    inner = part.get_payload() if part.is_multipart() else []
    if kind == "message/rfc822" and inner:
        if depth >= DEEPEST:
            raise ValueError("there are too many mails in each other")
        mail = inner[0]
        if (part.get("Content-Transfer-Encoding") or "").strip().lower() == "base64":  # not allowed, but common
            mail = email.message_from_bytes(_plain(mail.as_bytes()), policy=AsWritten())
        mail = internet(mail, depth + 1)
        subject = next((v for k, v in mail["headers"] if k == "Subject"), "mail")
        return [], [_attachment(header(part.get_filename() or "") or f"{_file(subject)}.eml", kind, mail=mail)]
    if kind == "message/delivery-status":
        return [("text", "\n\n".join("\n".join(f"{k}: {v}" for k, v in x.items()) for x in inner))], []
    if inner:
        found = [_parts(x, depth) for x in inner]
        attachments = [x for _, some in found for x in some]
        bodies = [body for body, _ in found if body]
        if kind == "multipart/alternative":  # the same text in several forms: what a mail program would show
            best = [body for body in bodies if any(k == "html" and says_something(x) for k, x in body)]
            best = best or [body for body in bodies if any(k != "html" for k, _ in body)] or bodies
            return best[-1] if best else [], attachments
        return [x for body in bodies for x in body], attachments
    data = part.get_payload(decode=True) or b""
    if part.get_content_maintype() == "multipart":  # its parts cannot be told apart
        return [("text", text_of(data))], []
    name = header(part.get_filename() or "")
    attached = name or part.get_content_disposition() == "attachment" or kind == "text/calendar"
    if part.get_content_maintype() == "text" and not attached:
        charset = part.get_content_charset()
        return [("html", web_page(data, charset)) if kind == "text/html" else ("text", text_of(data, charset))], []
    about = (part.get("Content-ID") or "").strip("<> \r\n\t")
    return [], [_attachment(name, kind, about, data)]


def _file(title: str) -> str:
    return re.sub(r"[/\\]", "-", title)


def _plain(data: bytes) -> bytes:
    try:
        return base64.b64decode(data)
    except ValueError:
        return data


def _attachment(name: str, media: str, about: str = "", data: bytes = b"", mail: dict | None = None) -> dict:
    return {"name": name, "media": media, "id": about, "data": base64.b64encode(data).decode(), "mail": mail}


# --- .msg ----------------------------------------------------------------

# Properties, see [MS-OXPROPS] and [MS-OXMSG]
SUBJECT, HEAD, BODY, RTF, HTML = 0x0037, 0x007D, 0x1000, 0x1009, 0x1013
AUTHOR, AUTHOR_MAILS = 0x0042, (0x5D02, 0x0065)
SENDER, SENDER_MAILS = 0x0C1A, (0x5D01, 0x0C1F)
SUBMITTED, DELIVERED = 0x0039, 0x0E06
SHOWN_TO = ((0x0E04, "To"), (0x0E03, "Cc"), (0x0E02, "Bcc"))
NAME, MAILS, ROLE = 0x3001, (0x39FE, 0x3003), 0x0C15
DATA, SHORT_NAME, LONG_NAME, MEDIA, CONTENT_ID = 0x3701, 0x3704, 0x3707, 0x370E, 0x3712
TEXT_CODES, WEB_CODES, LANGUAGE = 0x3FFD, 0x3FDE, 0x3FF1
CODECS = {20127: "ascii", 20866: "koi8_r", 21866: "koi8_u", 28591: "latin_1", 50220: "iso2022_jp", 50221: "iso2022_jp"}
CODECS |= {51932: "euc_jp", 51949: "euc_kr", 54936: "gb18030", 65000: "utf_7", 65001: "utf_8", 10000: "mac_roman"}
CODECS |= {28590 + n: f"iso8859_{n}" for n in (2, 3, 4, 5, 6, 7, 8, 9, 13, 15)}
# What Windows uses for a language, by the lower 10 bits of its number. 1252 for all others
LANGUAGES = {0x0D: 1255, 0x08: 1253, 0x1F: 1254, 0x2A: 1258, 0x1E: 874, 0x11: 932, 0x12: 949, 0x04: 950}
LANGUAGES |= dict.fromkeys((0x02, 0x19, 0x22, 0x23, 0x2F), 1251) | dict.fromkeys((0x25, 0x26, 0x27), 1257)
LANGUAGES |= dict.fromkeys((0x05, 0x0E, 0x15, 0x18, 0x1A, 0x1B, 0x1C, 0x24), 1250)
LANGUAGES |= dict.fromkeys((0x01, 0x20, 0x29), 1256)


class Folder:
    """A mail, a recipient or an attachment in the file, which is built like a file system."""

    def __init__(self, ole, at: tuple[str, ...], tree: dict, skip: int, codec: str | None = None):
        self.ole, self.at, self.tree, self.fixed = ole, at, tree, {}
        fixed = self.stream("__properties_version1.0")[skip:]
        for n in range(0, len(fixed) - 15, 16):
            _, number, _, value = struct.unpack("<HHI8s", fixed[n : n + 16])
            self.fixed[number] = value
        self.codec = codec or self.codes(TEXT_CODES) or self.of_language() or self.codes(WEB_CODES)

    def codes(self, number: int) -> str | None:
        n = self.number(number)
        return CODECS.get(n, f"cp{n}") if n else None

    def of_language(self) -> str | None:
        n = self.number(LANGUAGE)
        return f"cp{936 if n in (0x0804, 0x1004) else LANGUAGES.get(n & 0x3FF, 1252)}" if n else None

    def stream(self, name: str) -> bytes:
        return self.ole.openstream([*self.at, name]).read() if name in self.tree.get(self.at, ()) else b""

    def bytes(self, number: int) -> bytes:
        return self.stream(f"__substg1.0_{number:04X}0102")

    def text(self, number: int) -> str:
        wide = self.stream(f"__substg1.0_{number:04X}001F")
        found = wide.decode("utf-16-le", "replace") if wide else ""
        return (found or text_of(self.stream(f"__substg1.0_{number:04X}001E"), self.codec)).replace("\0", "")

    def number(self, number: int) -> int:
        return struct.unpack("<I", self.fixed[number][:4])[0] if number in self.fixed else 0

    def time(self, number: int) -> str:
        ticks = struct.unpack("<Q", self.fixed[number])[0] if number in self.fixed else 0
        try:
            when = datetime(1601, 1, 1, tzinfo=UTC) + timedelta(microseconds=ticks // 10)
        except OverflowError:
            return ""
        return f"{when:%a, %d %b %Y %H:%M:%S} UTC" if ticks else ""

    def person(self, name: int, mails: tuple[int, ...]) -> str:
        shown = self.text(name).strip()
        mail = next((x for n in mails if "@" in (x := self.text(n).strip())), "")  # others are names inside Exchange
        return f"{shown} <{mail}>" if shown and mail and shown != mail else shown or mail

    def inside(self, start: str) -> list[str]:
        return sorted(x for x in self.tree.get(self.at, ()) if x.startswith(start))

    def sub(self, name: str, skip: int, codec: str | None = None) -> "Folder":
        return Folder(self.ole, (*self.at, name), self.tree, skip, codec)


def outlook(body: bytes) -> dict:
    import olefile

    with olefile.OleFileIO(body) as ole:
        tree: dict[tuple, set] = {}
        for *above, name in ole.listdir(streams=True, storages=True):
            tree.setdefault(tuple(above), set()).add(name)
        if "__properties_version1.0" not in tree.get((), ()):
            raise ValueError("not a mail")
        return _mail(Folder(ole, (), tree, 32), 0)


def _mail(it: Folder, depth: int) -> dict:
    if depth > DEEPEST:
        raise ValueError("there are too many mails in each other")
    sent = email.message_from_string(it.text(HEAD))  # as it travelled, if it did: with the time zone
    author, sender = it.person(AUTHOR, AUTHOR_MAILS), it.person(SENDER, SENDER_MAILS)
    people: dict[str, list[str]] = {}
    for name in it.inside("__recip_version1.0_"):
        x = it.sub(name, 8, it.codec)
        role = {2: "Cc", 3: "Bcc"}.get(x.number(ROLE) & 0xF, "To")
        people.setdefault(role, []).append(x.person(NAME, MAILS))
    for number, role in SHOWN_TO:
        if role not in people and (shown := it.text(number)):
            people[role] = [shown]
    headers = [
        ("Subject", it.text(SUBJECT)),
        ("From", author or sender),
        ("Sender", sender if author and sender.lower() != author.lower() else ""),
        *((role, "; ".join(x for x in people.get(role, ()) if x)) for _, role in SHOWN_TO),
        ("Reply-To", header(sent.get("Reply-To", ""))),
        ("Date", header(sent.get("Date", "")) or it.time(SUBMITTED) or it.time(DELIVERED)),
    ]
    headers = [(k, " ".join(v.split())) for k, v in headers]
    attachments = [_attached(it.sub(x, 8, it.codec), depth) for x in it.inside("__attach_version1.0_")]
    return {"headers": [x for x in headers if x[1]], "body": _body(it), "attachments": attachments}


def _attached(x: Folder, depth: int) -> dict:
    name = x.text(LONG_NAME) or x.text(SHORT_NAME) or x.text(NAME)
    inner = f"__substg1.0_{DATA:04X}000D"
    if "__properties_version1.0" in x.tree.get((*x.at, inner), ()):
        mail = _mail(x.sub(inner, 24), depth + 1)
        return _attachment(f"{_file(x.text(NAME) or name or 'mail')}.msg", "message/rfc822", mail=mail)
    return _attachment(name, x.text(MEDIA).lower(), x.text(CONTENT_ID).strip("<>"), x.bytes(DATA))


def _body(it: Folder) -> list[tuple[str, str]]:
    page = web_page(it.bytes(HTML), it.codes(WEB_CODES)) or it.text(HTML)
    if says_something(page):
        return [("html", page)]
    if (text := it.text(BODY)).strip():
        return [("text", text)]
    if packed := it.bytes(RTF):
        import anydoc

        try:
            text = anydoc.to_markdown_bytes(unpacked(packed), "rtf")
        except Exception as e:  # the library has its own
            raise ValueError(f"the text of the mail is damaged: {e}") from e
        return [("markdown", re.sub(r"(?m)^\ufffd$", "", text).strip())]  # what becomes of an empty line
    return [("html", page)] if page else []  # with pictures only


# What every compressed text can refer to from the start, see [MS-OXRTFCP]
KNOWN = (
    rb"{\rtf1\ansi\mac\deff0\deftab720{\fonttbl;}{\f0\fnil \froman \fswiss \fmodern \fscript \fdecor MS Sans Serif"
    rb"SymbolArialTimes New RomanCourier{\colortbl\red0\green0\blue0"
    + b"\r\n"
    + rb"\par \pard\plain\f0\fs20\b\i\u\tab\tx"
)


def unpacked(data: bytes) -> bytes:
    """RTF as Outlook stores it."""
    _, size, kind, _ = struct.unpack("<IIII", data[:16])
    if kind == 0x414C454D:  # "MELA": not compressed
        return data[16 : 16 + size]
    window, at, out, n = bytearray(KNOWN.ljust(4096, b"\0")), len(KNOWN), bytearray(), 16
    while n < len(data) and len(out) < size:
        flags, n = data[n], n + 1
        for bit in range(8):
            if flags >> bit & 1:
                start, length = divmod(int.from_bytes(data[n : n + 2]), 16)
                n += 2
                if start == at or n > len(data):
                    return bytes(out)
                places = range(start, start + length + 2)
            else:
                window[at] = data[n] if n < len(data) else 0
                places, n = (at,), n + 1
            for x in places:
                window[at] = window[x % 4096]
                out.append(window[at])
                at = (at + 1) % 4096
    return bytes(out[:size])
