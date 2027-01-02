import base64
import json
import struct
from datetime import datetime, timedelta

import pytest

from docsistent import pictures
from docsistent.formats import format_of, format_of_response
from docsistent.load import LoadError, load
from docsistent.pipeline import Evidence, Finding, Result
from docsistent.report import FORMATS

PNG = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + struct.pack(">II", 400, 300) + b"\x08\x02\0\0\0"
HEAD = (
    "Subject: Delivery\nFrom: Ann <ann@example.com>\nTo: Bob <bob@example.com>\nDate: Mon, 2 Mar 2026 09:00:00 +0100\n"
)


def part(content, kind="text/plain", name="", encode=True, more=""):
    content = content if isinstance(content, bytes) else content.encode()
    attached = f'Content-Disposition: attachment; filename="{name}"\n' if name else ""
    if not encode:
        return f"Content-Type: {kind}\n{attached}{more}\n".encode() + content
    return f"Content-Type: {kind}\n{attached}{more}Content-Transfer-Encoding: base64\n\n".encode() + base64.encodebytes(
        content
    )


def multi(*parts, kind="mixed", head=HEAD, edge="edge"):
    inside = b"".join(b"--" + edge.encode() + b"\n" + x + b"\n" for x in parts)
    return f'{head}Content-Type: multipart/{kind}; boundary="{edge}"\n\n'.encode() + inside + f"--{edge}--\n".encode()


def read(tmp_path, body, name="a.eml", **options):
    (tmp_path / name).write_bytes(body)
    docs = load([str(tmp_path)], **options)
    assert all(len(d.lines) == len(d.linemap) for d in docs if d.linemap)
    return docs


def filled(doc):
    return [x for x in doc.lines if x]


def test_headers_and_text(tmp_path):
    [doc] = read(tmp_path, f"{HEAD}\nThe delivery is on Friday.\n> Is it?\n".encode())
    assert filled(doc) == [*HEAD.strip().split("\n"), "The delivery is on Friday.", "> Is it?"]
    assert doc.place(doc.source_line(6)) == "a.eml"


@pytest.mark.parametrize(
    "subject",
    ["=?utf-8?q?Caf=C3=A9_M=C3=BCller?=", "=?iso-8859-1?q?Caf=E9?=\n =?iso-8859-1?q?_M=FCller?=", "Café\n Müller"],
)
@pytest.mark.parametrize("codec", ["utf-8", "latin-1"])
def test_letters_in_headers(tmp_path, subject, codec):
    [doc] = read(tmp_path, f"Subject: {subject}\n\nx".encode(codec))
    assert doc.lines[0] == "Subject: Café Müller"


@pytest.mark.parametrize(
    ("charset", "codec"), [("iso-2022-jp", "iso-2022-jp"), ("us-ascii", "utf-8"), ("no-such", "cp1252"), ("", "utf-8")]
)
def test_letters_in_the_text(tmp_path, charset, codec):
    text = "納期は金曜日です" if codec == "iso-2022-jp" else "Lieferung für 5 €"
    body = part(text.encode(codec), f'text/plain; charset="{charset}"' if charset else "text/plain")
    assert text in read(tmp_path, HEAD.encode() + body)[0].lines


def test_the_form_that_a_mail_program_shows(tmp_path):
    page = '<html><body><p>The price is <b>5</b> EUR.</p><img src="cid:one"><img src="http://t.example/x" width="1">'
    inner = multi(
        part(page, "text/html"),
        part(PNG, "image/png", "plan 1.png", more="Content-ID: <one>\n"),
        kind="related",
        head="",
        edge="in",
    )
    body = multi(part("Please use another program."), inner, kind="alternative")
    [doc] = read(tmp_path, body)
    assert filled(doc)[4:] == ["The price is **5** EUR.", "![](plan_1.png)"]
    assert [x for _, x in doc.images()] == ["plan_1.png"]


def test_attachments_become_documents(tmp_path):
    inner = multi(
        part("The limit is 7."), part(b"Name,Limit\nA,5\n", "application/octet-stream", "../b.csv"), edge="in"
    )
    body = multi(
        part("See the files."),
        part("# Title\n", "text/markdown", "a.md"),
        part("# Other\n", "text/markdown", "a.md"),
        part(inner, "message/rfc822", encode=False),
        part(b"x", "application/pkcs7-signature", "smime.p7s"),
    )
    docs = read(tmp_path, body)
    assert [d.name for d in docs] == [
        "a.eml",
        "a.eml/a.md",
        "a.eml/a (2).md",
        "a.eml/Delivery.eml",
        "a.eml/Delivery.eml/b.csv",
    ]
    assert "Attachments: a.md; a.md; Delivery.eml" in docs[0].lines
    assert "The limit is 7." in docs[3].lines
    assert docs[4].place(2) == "a.eml/Delivery.eml/b.csv:2"


def test_attachments_that_are_not_read(tmp_path):
    (tmp_path / "copy.md").write_bytes(b"# The same\n")
    body = multi(
        part("# The same\n", "text/markdown", "a.md"),
        part(b"PK", "application/zip", "a.zip"),
        part(b"no", "application/pdf", "a.pdf"),
        part("secret", name="b.txt"),
        part("a,b\n" * 60_000, "text/csv", "c.csv"),
    )
    said, warnings = [], []
    docs = read(tmp_path, body, log=said.append, warnings=warnings, exclude=["b.txt"])
    assert [d.name for d in docs] == ["a.eml", "copy.md"]
    assert "a.eml/a.md left out: the same file as copy.md" in said
    assert any("a.eml/b.txt left out" in x for x in said) and any("a.eml/c.csv left out" in x for x in said)
    assert ["a.zip" in warnings[0], "a.pdf" in warnings[1], len(warnings)] == [True, True, 2]


def test_attached_pictures_can_be_compared(tmp_path):
    body = multi(part("See the plan."), part(PNG, "image/png", "plan.png"))
    docs = read(tmp_path, body)
    assert [x for _, x in docs[0].images()] == ["plan.png"]
    [found], able = pictures.find(docs)
    assert (found.name, found.data, found.why_not, able) == ("plan.png", PNG, "", ["a.eml"])


def test_damaged_mails_keep_their_text(tmp_path):
    body = f'{HEAD}Content-Type: multipart/mixed; boundary="x"\n\nThe limit is 5.\n'.encode()
    assert "The limit is 5." in read(tmp_path, body)[0].lines
    with pytest.raises(LoadError, match="not a mail"):
        (tmp_path / "b.eml").write_bytes(b"Only a text.\n")
        load([str(tmp_path / "b.eml")])


def test_mails_from_the_web():
    kind = format_of("a.msg")
    assert kind is format_of_response("message/rfc822", "/x") is format_of_response("application/vnd.ms-outlook", "/x")
    assert kind is format_of_response("text/plain", "/a.eml")


def test_no_part_of_a_page_is_left_out(tmp_path):
    page = f"<p>Old price: 5</p><article>{'New text. ' * 20}</article><form>Total: 7</form><footer>Limit: 9</footer>"
    text = read(tmp_path, HEAD.encode() + part(page, "text/html"))[0].text
    assert all(x in text for x in ("Old price: 5", "New text.", "Total: 7", "Limit: 9"))


@pytest.mark.parametrize(
    "page", ["<html><head><title>x</title></head><body>&nbsp;</body></html>", '<img src="http://t/x">']
)
def test_an_empty_page_does_not_hide_the_text(tmp_path, page):
    body = multi(part("The limit is 5."), part(page, "text/html"), kind="alternative")
    assert "The limit is 5." in read(tmp_path, body)[0].lines


def test_long_chains_of_replies(tmp_path):
    page = "<blockquote>" * 2000 + "The limit is 5." + "</blockquote>" * 2000
    assert "The limit is 5." in read(tmp_path, HEAD.encode() + part(page, "text/html"))[0].text


def test_names_of_attachments(tmp_path):
    names = ["a.txt", "a.txt", "a (2).txt", "README", "README", "\u202efdp.txt"]
    body = multi(
        *(part(f"text {n}", name=x) for n, x in enumerate(names)),
        part(b"Subject: Invoice 1/2\n\nhi", "message/rfc822", encode=False),
        part("", name="empty.txt"),
    )
    warnings = []
    docs = read(tmp_path, body, warnings=warnings)
    assert [d.name.removeprefix("a.eml/") for d in docs[1:]] == [
        "a.txt",
        "a (2).txt",
        "a (2) (2).txt",
        "README",
        "README (2)",
        "fdp.txt",
        "Invoice 1-2.eml",
    ]
    assert len(warnings) == 1 and "empty.txt is empty" in warnings[0]


def test_pictures_named_with_escapes(tmp_path):
    image = part(PNG, "image/png", "x.png", more="Content-ID: <a@b>\n")
    [doc] = read(tmp_path, multi(part('<p>t</p><img src="cid:a%40b">', "text/html"), image))
    assert [x for _, x in doc.images()] == ["x.png"]


def test_other_files_with_the_same_ending(tmp_path):
    (tmp_path / "b.md").write_text("# Robot\n")
    (tmp_path / "z.md").write_text("# Read after it\n")
    said, warnings = [], []
    assert len(read(tmp_path, b"int32 x\nstring name\n", "Point.msg", log=said.append, warnings=warnings)) == 2
    assert "Point.msg left out: not a mail" in said[0] and not warnings


def test_reports_for_github_point_to_the_mail(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    docs = read(tmp_path, multi(part("x"), part("Limit,5\n", name="my list.csv")), "my mail.eml")
    finding = Finding([Evidence(docs[1].name, 1, 1, "5")], {"reader"}, "", verdict="contradiction", severity="high")
    [found] = json.loads(FORMATS["sarif"](Result(docs, findings=[finding])))["runs"][0]["results"]
    [place] = found["locations"]
    assert place["physicalLocation"]["artifactLocation"]["uri"] == "my%20mail.eml"
    assert place["message"]["text"] == "my mail.eml/my list.csv:1" and "my list.csv:1" in found["message"]["text"]


# --- Outlook -------------------------------------------------------------


def ole(tree):
    """A compound file: a folder is a dict. Every stream is small, so all are in the stream for small ones."""
    entries, small, chains = [], b"", []

    def add(name, content):
        nonlocal small
        n = len(entries)
        entries.append(None)
        child, start, size = -1, 0, 0
        if isinstance(content, dict):
            children = [add(k, v) for k, v in content.items()]
            for a, b in zip(children, [*children[1:], -1], strict=True):
                entries[a][2] = b
            child = children[0] if children else -1
        elif content:
            start, size = len(small) // 64, len(content)
            small += content.ljust(-(-size // 64) * 64, b"\0")
            chains.extend([*range(start + 1, len(small) // 64), -2])
        entries[n] = [name, 1 if isinstance(content, dict) else 2, -1, child, start, size]
        return n

    add("Root Entry", tree)

    def sectors(data):
        return data.ljust(-(-len(data) // 512) * 512, b"\xff")

    small_table = sectors(struct.pack(f"<{len(chains)}i", *chains))
    entries[0][1], entries[0][4], entries[0][5] = 5, 1, len(small)
    parts = [sectors(small), small_table]
    first = [1, 1 + len(parts[0]) // 512]
    directory_at = first[1] + len(small_table) // 512
    entries[0][4] = first[0]
    directory = b""
    for name, kind, right, child, start, size in entries:
        wide = (name + "\0").encode("utf-16-le")
        directory += wide.ljust(64, b"\0") + struct.pack("<HBBiii", len(wide), kind, 1, -1, right, child)
        directory += b"\0" * 36 + struct.pack("<iQ", start, size)
    parts.append(directory.ljust(-(-len(directory) // 512) * 512, b"\0"))
    table = [-3]
    for x in parts:
        count = len(x) // 512
        table += [*range(len(table) + 1, len(table) + count), -2]
    assert len(table) <= 128
    head = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 16 + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\0" * 6
    head += struct.pack("<iiiiiiiii", 0, 1, directory_at, 0, 4096, first[1], len(small_table) // 512, -2, 0)
    head += struct.pack("<109i", 0, *[-1] * 108)
    return head + struct.pack("<128i", *table, *[-1] * (128 - len(table))) + b"".join(parts)


def folder(skip, numbers=(), **streams):
    """Numbers are (property, value), and streams are named like _0037001F."""
    fixed = b"".join(struct.pack("<HHIQ", 3, n, 6, v) for n, v in numbers)
    found = {"__properties_version1.0": b"\0" * skip + fixed}
    for k, v in streams.items():
        found[f"__substg1.0{k}"] = v if isinstance(v, (bytes, dict)) else v.encode("utf-16-le")
    return found


def person(name, mail, role=1):
    return folder(8, [(0x0C15, role)], _3001001F=name, _39FE001F=mail)


SENT = (0x0039, (datetime(2026, 3, 2, 9) - datetime(1601, 1, 1)) // timedelta(microseconds=1) * 10)


def test_outlook(tmp_path):
    inner = folder(24, _0037001F="Inner", _1000001F="The limit is 7.")
    mail = folder(
        32,
        [SENT],
        _0037001F="Lieferung für Ann",
        _0042001F="Bob",
        _5D02001F="bob@example.com",
        _1000001F="Text\r\nLimit: 5",
    )
    mail["__recip_version1.0_#00000000"] = person("Ann", "ann@example.com")
    mail["__recip_version1.0_#00000001"] = person("Cy", "cy@example.com", 2)
    mail["__recip_version1.0_#00000002"] = person("Di", "di@example.com", 3)
    mail["__attach_version1.0_#00000000"] = folder(8, _3707001F="a.csv", _37010102=b"Limit,5\n")
    mail["__attach_version1.0_#00000001"] = folder(8, _3001001F="Inner", _3701000D=inner)
    docs = read(tmp_path, ole(mail), "a.msg")
    assert filled(docs[0]) == [
        "Subject: Lieferung für Ann",
        "From: Bob <bob@example.com>",
        "To: Ann <ann@example.com>",
        "Cc: Cy <cy@example.com>",
        "Bcc: Di <di@example.com>",
        "Date: Mon, 02 Mar 2026 09:00:00 UTC",
        "Attachments: a.csv; Inner.msg",
        "Text",
        "Limit: 5",
    ]
    assert [d.name for d in docs] == ["a.msg", "a.msg/a.csv", "a.msg/Inner.msg"]
    assert "The limit is 7." in docs[2].lines


def test_outlook_dates_as_they_travelled(tmp_path):
    mail = folder(32, [SENT], _0037001F="x", _007D001F="Received: by x\r\nDate: Mon, 2 Mar 2026 10:00:00 +0100\r\n")
    assert "Date: Mon, 2 Mar 2026 10:00:00 +0100" in read(tmp_path, ole(mail), "a.msg")[0].lines


def test_outlook_old_encodings(tmp_path):
    subject, page = "納期".encode("cp932"), "<p>für</p>".encode("cp1252")
    mail = folder(32, [(0x3FF1, 1041), (0x3FDE, 1252)], _0037001E=subject, _10130102=page)
    assert filled(read(tmp_path, ole(mail), "a.msg")[0]) == ["Subject: 納期", "für"]


def test_outlook_rich_text(tmp_path):
    rtf = rb"{\rtf1\ansi The limit is 5.\par }"
    packed = struct.pack("<IIII", len(rtf) + 12, len(rtf), 0x414C454D, 0) + rtf
    assert "The limit is 5." in read(tmp_path, ole(folder(32, _0037001F="x", _10090102=packed)), "a.msg")[0].lines


@pytest.mark.parametrize(
    ("address", "name"), [("cid:one", "s.png"), ("http://t.example/x.png", "http://t.example/x.png")]
)
def test_outlook_mails_with_only_a_picture(tmp_path, address, name):
    mail = folder(32, _0037001F="x", _10130102=f'<img src="{address}">'.encode())
    if name == "s.png":
        mail["__attach_version1.0_#00000000"] = folder(
            8, _3707001F=name, _370E001F="image/png", _3712001F="one", _37010102=PNG
        )
    assert [x for _, x in read(tmp_path, ole(mail), "a.msg")[0].images()] == [name]


def test_outlook_damaged_text(tmp_path):
    (tmp_path / "a.msg").write_bytes(ole(folder(32, _0037001F="x", _10090102=b"abc")))
    with pytest.raises(LoadError, match="text of the mail is damaged"):
        load([str(tmp_path / "a.msg")])


def test_outlook_compressed_text(monkeypatch):
    """The two examples of [MS-OXRTFCP]."""
    monkeypatch.syspath_prepend("src/docsistent/formats/worker")
    from mail import unpacked

    simple = "2d0000002b0000004c5a4675f1c5c7a703000a00726370673132354232 0af32068656c090020627705b06c647d0a800fa0"
    assert unpacked(bytes.fromhex(simple.replace(" ", ""))) == b"{\\rtf1\\ansi\\ansicpg1252\\pard hello world}\r\n"
    repeated = "1a0000001c0000004c5a4675e2d44b51410004205758595a0d6e7d010eb0"
    assert unpacked(bytes.fromhex(repeated)) == b"{\\rtf1 WXYZWXYZWXYZWXYZWXYZ}"


def test_other_compound_files_are_no_mails(tmp_path):
    (tmp_path / "a.msg").write_bytes(ole({"WordDocument": b"x"}))
    with pytest.raises(LoadError, match="not a mail"):
        load([str(tmp_path / "a.msg")])


def test_mails_in_mails(tmp_path):
    inner = f"{HEAD}\nThe limit is 7.\n".encode()
    docs = read(tmp_path, multi(part("Outer"), part(inner, "message/rfc822")))  # base64 is not allowed, but common
    assert "The limit is 7." in docs[1].lines
    status = b"Content-Type: message/delivery-status\n\nReporting-MTA: dns; x\n\nAction: failed\nStatus: 5.1.1\n"
    (doc,) = read(tmp_path, multi(part("Not sent"), status, kind="report"))
    assert "Status: 5.1.1" in doc.text
    body = inner
    for n in range(25):
        body = multi(part(body, "message/rfc822", encode=False), edge=f"edge-{n}-")
    (tmp_path / "a.eml").write_bytes(body)
    with pytest.raises(LoadError, match="too many mails in each other"):
        load([str(tmp_path / "a.eml")])


@pytest.mark.parametrize("ticks", [1, 2**63, 2**64 - 1])
def test_outlook_impossible_dates(tmp_path, ticks):
    [doc] = read(tmp_path, ole(folder(32, [(0x0039, ticks)], _0037001F="x", _1000001F="The limit is 5.")), "a.msg")
    assert "The limit is 5." in doc.lines


@pytest.mark.parametrize(
    "body",
    [
        b"Subject: =?utf-8?B?!!!?= =?no-such?Q?x?=\nContent-Type: text/plain; charset=no-such\n\ntext",
        b"Subject: x\nContent-Type: multipart/mixed\n\ntext",  # without a boundary
        b"Subject: x\nContent-Type: multipart/mixed; boundary=a\n\n--a\n\ntext",  # cut off
        b"Subject: x\nContent-Type: ;;;\nContent-Transfer-Encoding: no-such\n\ntext",
        b"Subject: x\nContent-Transfer-Encoding: base64\n\nA",
    ],
)
def test_malformed_mails_are_read_as_far_as_possible(tmp_path, body):
    [doc] = read(tmp_path, body)
    assert doc.lines[0].startswith("Subject: ") and ("text" in doc.text or b"base64" in body)
